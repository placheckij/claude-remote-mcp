"""The restore's decisions for one saved agent, and the lines it logs: from what the restore
found in herdr (a `RunView`), what the StopLedger says, and what the Restorer read for the
agent. Asks nothing and changes nothing: the Restorer makes every herdr call, probe, close
and write, in its order, and asks here at each point where it decides.

An action that settles the agent carries its line's text up to where its close's note goes;
the Restorer closes that pane first, then logs `line(action, close_note)`. The decisions
for a pane found running the agent's conversation are `restore.resumed_plan`'s."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from agent_bridge.agents.errors import AgentError, FolderNotTrusted
from agent_bridge.agents.ledger import StopLedger
from agent_bridge.herdr.models import HerdrPane
from agent_bridge.restore.state import RunView
from agent_bridge.saved.models import SavedAgent

# What a close's note says the pane held.
SHELL_LEFT = "the shell left"
HERDRS_OWN_RESUME = "herdr's own resume"


@dataclass(frozen=True)
class Leave:
    """Settled: the entry stays as it is."""

    text: str
    failed: bool = False


@dataclass(frozen=True)
class Forget:
    """Settled: once `close`, if any, is closed, the entry goes for good."""

    text: str
    failed: bool = False
    close: HerdrPane | None = None


@dataclass(frozen=True)
class KeepFailed:
    """Settled: once `close`, if any, is closed, the entry is kept for the next restart.
    Always a failure."""

    text: str
    close: HerdrPane | None = None


@dataclass(frozen=True)
class Adopt:
    """Settled: `pane`, which runs the entry's conversation, is the agent's pane from now
    on."""

    pane: HerdrPane
    text: str
    failed: bool = False


@dataclass(frozen=True)
class GoOn:
    """A resumed pane didn't settle the entry: once `close`, if any, is closed, the start
    goes ahead with `note` in its line."""

    note: str = ""
    close: HerdrPane | None = None


@dataclass(frozen=True)
class Restart:
    """The start: `resume` goes before the agent's arguments, and `how` says so in its
    line."""

    resume: tuple[str, ...]
    how: str


Settled = Leave | Forget | KeepFailed | Adopt
RestoreAction = Settled | GoOn | Restart


def line(action: Settled, close_note: str = "", earlier: str = "") -> tuple[str, bool]:
    """The line logged for a settled entry, and whether it says something failed: its text,
    the note of its close, then `earlier`, the note so far of the start a pane found late
    settled."""
    failed = True if isinstance(action, KeepFailed) else action.failed
    return action.text + close_note + earlier, failed


def go_on(action: GoOn, close_note: str = "", earlier: str = "") -> str:
    """The note the start goes ahead with: the note so far, its close's, then its own."""
    return earlier + close_note + action.note


def close_note(what: str, pane_id: str, error: Exception | None) -> str:
    """The note for a line on closing `what` herdr left in `pane_id`, closed or not (with
    `error`), so the log says which pane went and why."""
    if error is not None:
        return f" (couldn't close {what} in {pane_id}: {error})"
    return f" (closed {what} in {pane_id})"


def write_failed(entry: SavedAgent, error: Exception) -> tuple[str, bool]:
    """The line for an entry whose agents.json couldn't be read or written."""
    return f"{label(entry)}: agents.json not updated: {error}", True


def label(entry: SavedAgent) -> str:
    return entry.name or entry.cwd


def hook_names_session(pane: HerdrPane) -> bool:
    """Whether herdr's hook says which conversation the pane runs, by id or otherwise."""
    return pane.agent_session is not None and pane.agent_session.value is not None


def session_in(pane: HerdrPane, view: RunView) -> str | None:
    """The conversation a Claude pane runs, as a save would record it: herdr's hook says,
    else its command line (a conversation resumed in a config without the hook)."""
    running = view.live.get(pane.pane_id)
    if running is not None:
        return running.session_id
    return pane.session_id()


def _conversation_stopped(
    entry: SavedAgent, ledger: StopLedger, stopped_before: frozenset[str]
) -> bool:
    """Whether `entry`'s conversation was stopped through the bridge, so the entry would bring
    it back: kept by a restore, left behind by a stop that couldn't take it out, or read
    before a stop during this restore took it out of the file. `stopped_before`: those
    stopped before this restore began; their stops took their entries out, so an entry for
    one still in the file was written since, on purpose (save-agents)."""
    session = entry.session_id
    return (
        bool(session)
        and session in ledger.stopped_sessions
        and (
            entry.restore_failed
            or session in ledger.unforgotten_sessions
            or session not in stopped_before
        )
    )


def conversation(entry: SavedAgent) -> str | None:
    """The conversation looked for in herdr's panes and on disk: none for an entry without
    one."""
    return entry.session_id or None


def first_look(
    entry: SavedAgent,
    view: RunView,
    ledger: StopLedger,
    stopped_before: frozenset[str],
) -> Forget | Leave | None:
    """Settled before anything is read: stopped, or still running."""
    name = label(entry)
    if entry.terminal_id in ledger.stopped or _conversation_stopped(
        entry, ledger, stopped_before
    ):
        # Stopped through the bridge, whose forget couldn't take it out of agents.json; or its
        # conversation was, in another pane (herdr's resume).
        return Forget(
            f"{name}: not restored, and forgotten: it was stopped through the bridge"
        )
    for pane in view.panes:
        if pane.terminal_id == entry.terminal_id:
            return Leave(f"{name}: still running in {pane.pane_id}, left as it is")
    return None


@dataclass(frozen=True)
class LeftBehind:
    """The panes not closed in this restore; those herdr brought back where the agent was;
    and among them the shell to look at, if any."""

    open_panes: tuple[HerdrPane, ...]
    back: tuple[HerdrPane, ...]
    shell: HerdrPane | None


def left_behind(entry: SavedAgent, view: RunView) -> LeftBehind:
    open_panes = tuple(pane for pane in view.panes if pane.pane_id not in view.closed)
    # herdr brings an agent's pane back under its pane id, in its folder. The folder matters
    # too: a herdr server that lost its session numbers panes afresh, and a pane of the
    # user's elsewhere can have the saved id.
    # Not for an entry whose restore failed: its leftover was dealt with then, and it keeps
    # its old pane id on purpose, so a pane there now is someone else's.
    back = (
        ()
        if entry.restore_failed
        else tuple(
            pane
            for pane in view.panes
            if pane.pane_id == entry.pane_id
            and pane.cwd
            and Path(pane.cwd) == Path(entry.cwd)
        )
    )
    shell = next(
        (pane for pane in back if pane.pane_id not in view.closed and not pane.agent),
        None,
    )
    return LeftBehind(open_panes, back, shell)


def shell_after(
    shell: HerdrPane | None, idle: bool | None
) -> tuple[HerdrPane | None, HerdrPane | None]:
    """The shell herdr left, kept to be closed only when it's idle; and the shell, when a
    Claude Code stopped with ctrl-Z in it may run the agent's conversation. `idle` is what
    the shell was read to be."""
    stopped_claude = shell if idle is None else None
    # Something runs in it (an editor, a dev server): the user's, not a leftover.
    return (shell if idle else None), stopped_claude


def before_resume(
    entry: SavedAgent,
    view: RunView,
    back: Sequence[HerdrPane],
    shell: HerdrPane | None,
) -> Forget | None:
    name = label(entry)
    if entry.session_id in view.sessions:
        # Two panes ran one conversation; a second copy of it would answer as the first.
        return Forget(
            f"{name}: not restored, and forgotten: its conversation {entry.session_id} already runs",
            close=shell,
        )
    if entry.misses > 0 and not back:
        # It had already disappeared while this herdr server ran, and herdr didn't bring its
        # pane back: stopped or closed, not lost. Forgotten now rather than left to age out,
        # so its stale pane id can't match a pane a later server hands out.
        return Forget(
            f"{name}: not restored, and forgotten: it had already gone before the restart"
        )
    return None


def listed_resume(
    entry: SavedAgent, open_panes: Sequence[HerdrPane], view: RunView
) -> HerdrPane | None:
    """A listed pane herdr's resume runs `entry`'s conversation in."""
    return next(
        (
            # A restored shell still carries the session id it last ran: only a pane with an
            # agent in it is herdr's own resume.
            pane
            for pane in open_panes
            if entry.session_id
            and pane.agent
            and pane.terminal_id not in view.claimed
            and session_in(pane, view) == entry.session_id
        ),
        None,
    )


def _unsure_text(entry: SavedAgent, unsure: HerdrPane) -> str:
    return (
        f"{label(entry)}: not restored, kept for the next restart: {unsure.pane_id}, a Claude agent "
        "in its folder whose process couldn't be read, may run its conversation"
    )


def unsure_kept(
    entry: SavedAgent,
    found: HerdrPane | None,
    unsure: HerdrPane | None,
    shell: HerdrPane | None,
) -> KeepFailed | None:
    """When no listed pane runs its conversation but one may (`unsure`): a second copy would
    answer as the first. Kept for the next restart: should the pane run its conversation,
    the snapshots save it from there. The shell herdr left goes now: later restores skip
    the old pane id of an entry marked failed."""
    if found is not None or unsure is None:
        return None
    return KeepFailed(_unsure_text(entry, unsure), close=shell)


def unsure_kept_late(
    entry: SavedAgent,
    view: RunView,
    found: HerdrPane | None,
    unsure: HerdrPane | None,
    note: str,
) -> KeepFailed | None:
    """As `unsure_kept`, for such a pane seen before the start; `note` is the start's so
    far. Not when its conversation's pane was closed to be replaced: it ran there, so the
    start goes ahead."""
    if found is not None or unsure is None or entry.terminal_id in view.replaced:
        return None
    return KeepFailed(_unsure_text(entry, unsure) + note)


def stopped_claude_kept(
    entry: SavedAgent, stopped_claude: HerdrPane | None, shell: HerdrPane | None
) -> KeepFailed | GoOn:
    """With no pane running its conversation: kept for the next restart when a Claude Code
    stopped with ctrl-Z where it was may run it, else started once the shell herdr left is
    closed."""
    if stopped_claude is not None:
        # A second copy would answer as the first, once it's brought back with fg.
        return KeepFailed(
            f"{label(entry)}: not restored, kept for the next restart: {stopped_claude.pane_id}, where it "
            "was, has a Claude Code stopped with ctrl-Z, which may run its conversation, left as it is"
        )
    return GoOn(close=shell)


def resume_args(
    entry: SavedAgent,
    entries: Sequence[SavedAgent],
    has_conversation: bool | None,
    config_dir_of: Callable[[SavedAgent], Path | None],
) -> Restart:
    """How the agent starts again: `has_conversation`, whether Claude Code has its
    conversation on disk (None for an agent without one)."""
    if entry.session_id and not has_conversation:
        # Never prompted: Claude Code writes no conversation until the first prompt, and
        # refuses to --resume one it doesn't have. The same id keeps the entry's identity.
        return Restart(
            ("--session-id", entry.session_id),
            f"starting fresh as {entry.session_id}: it had no conversation yet",
        )
    if entry.session_id:
        return Restart(("--resume", entry.session_id), f"resuming {entry.session_id}")
    if not any(
        # By the config each starts on, which for an unknown one is its folder's account.
        other is not entry
        and Path(other.cwd) == Path(entry.cwd)
        and config_dir_of(other) == config_dir_of(entry)
        for other in entries
    ):
        return Restart(("--continue",), "continuing its folder's last conversation")
    # --continue would pick the same conversation for both of them.
    return Restart(
        (),
        f"fresh conversation: another saved agent shares {entry.cwd} and its account",
    )


def stopped_meanwhile(
    entry: SavedAgent, ledger: StopLedger, stopped_before: frozenset[str], note: str
) -> Forget | None:
    """Its conversation was stopped through the bridge while this restore ran."""
    if _conversation_stopped(entry, ledger, stopped_before):
        return Forget(
            f"{label(entry)}: not restored, and forgotten: its conversation was stopped through the bridge{note}"
        )
    return None


def start_failed(entry: SavedAgent, error: Exception, note: str) -> Forget | KeepFailed:
    """The start failed with `error`. Any failure but an untrusted folder is likely passing
    (herdr busy, a slow start): tried again next time."""
    name = label(entry)
    if isinstance(error, AgentError):
        if isinstance(error, FolderNotTrusted):
            return Forget(
                f"{name}: not restored, and forgotten: {error.message}{note}",
                failed=True,
            )
        return KeepFailed(
            f"{name}: not restored ({error.code}: {error.message}), kept for the next restart{note}"
        )
    return KeepFailed(
        f"{name}: not restored ({error}), kept for the next restart{note}"
    )


def restored_line(
    entry: SavedAgent,
    pane_id: str,
    how: str,
    note: str,
    write_error: Exception | None,
) -> tuple[str, bool]:
    """The line for an agent started in `pane_id`, whose entry was rewritten unless
    `write_error`."""
    name = label(entry)
    if write_error is not None:
        return (
            f"{name}: restored in {pane_id}, {how}{note}, but agents.json not updated: {write_error}",
            True,
        )
    return f"{name}: restored in {pane_id}, {how}{note}", False
