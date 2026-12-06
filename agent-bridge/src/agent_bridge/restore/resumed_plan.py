"""The restore's decisions for a pane found running the agent's conversation (`resumed`):
kept as the agent's pane, or closed so the agent is started. `shell` is what herdr left where
the agent was, closed when the start is held off. As `restore.plan`, whose actions these
are, it asks nothing and changes nothing."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from agent_bridge.agents.ledger import StopLedger
from agent_bridge.herdr.models import FINISHED, HerdrPane
from agent_bridge.restore.plan import Adopt, Forget, GoOn, KeepFailed, label
from agent_bridge.restore.state import NO_AGENT, RunView
from agent_bridge.saved.models import SavedAgent


class Ask(Enum):
    """Whether Claude Code has exited from a resumed pane is to be read from the pane."""

    EXITED = "ask"


def _stopped_resume(entry: SavedAgent, resumed: HerdrPane) -> Forget:
    return Forget(
        f"{label(entry)}: not restored, and forgotten: {resumed.pane_id}, which ran its conversation, "
        "was stopped through the bridge"
    )


def _busy(entry: SavedAgent, resumed: HerdrPane) -> Adopt:
    return Adopt(
        resumed,
        f"{label(entry)}: busy in {resumed.pane_id}, which runs its conversation, left as it is",
    )


def _kept_unless_replaced(
    entry: SavedAgent, view: RunView, shell: HerdrPane | None, note: str, why: str
) -> GoOn | KeepFailed:
    """Left as it is, and the agent kept for the next restart (`why` in its line), once the
    shell herdr left is closed; but started all the same (`note` in its line) when its
    conversation ran in the pane just closed to be replaced."""
    if entry.terminal_id in view.replaced:
        return GoOn(f" ({note}, left as it is)", close=shell)
    return KeepFailed(
        f"{label(entry)}: not restored, kept for the next restart: {why}, left as it is",
        close=shell,
    )


def resumed_stopped(
    entry: SavedAgent, resumed: HerdrPane, ledger: StopLedger
) -> Forget | None:
    """Stopped through the bridge since the panes were listed."""
    if resumed.terminal_id in ledger.stopped:
        return _stopped_resume(entry, resumed)
    return None


@dataclass(frozen=True)
class ResumedFacts:
    """What's known of a resumed pane before anything more is read of it. `exited`: whether
    Claude Code has exited from it; None when that can't be told; `Ask.EXITED` when it's to
    be read from the pane."""

    running: SavedAgent | None
    reread_failed: bool
    as_it_was: bool
    busy: bool
    unreadable: bool
    exited: bool | Ask | None


def resumed_facts(
    entry: SavedAgent,
    resumed: HerdrPane,
    view: RunView,
    config_dir_of: Callable[[SavedAgent], Path | None],
) -> ResumedFacts:
    running = view.live.get(resumed.pane_id)
    reread_failed = resumed.pane_id in view.unread
    # By the config each starts on (for a saved agent whose account couldn't be read, its
    # folder's). The running one's own account is never guessed.
    as_it_was = (
        running is not None
        and not reread_failed
        and not running.config_dir_unknown
        and running.args == entry.args
        and (config_dir_of(running) == config_dir_of(entry))
    )
    # Busy: someone resumed it and is in the middle of a turn (working, or blocked on an
    # approval), likely by hand, since setup turns herdr's own resume off. Closing it
    # would end that turn. Whatever herdr doesn't know to be idle counts: "unknown" may
    # be mid-turn too.
    busy = resumed.agent_status not in FINISHED
    # Its process couldn't be read, so whether it runs as it was can't be told: left, as
    # a shell that can't be read is. So is one with the agent's arguments whose
    # environment, so its account, couldn't be read.
    unreadable = (
        running is None
        or reread_failed
        or (running.config_dir_unknown and running.args == entry.args)
    )
    # Not read before, but read now without Claude Code among its processes: it has exited
    # (herdr's listing lags), which isn't one that can't be read.
    exited: bool | Ask | None
    if running is None and not busy:
        # Nothing ever read of it: listed late and its read failed, it can't be told either.
        exited = None if reread_failed else Ask.EXITED
    else:
        exited = False
    return ResumedFacts(running, reread_failed, as_it_was, busy, unreadable, exited)


def unreadable_resume(
    entry: SavedAgent,
    resumed: HerdrPane,
    exited: bool | None,
    view: RunView,
    shell: HerdrPane | None,
) -> GoOn | KeepFailed | None:
    """When nothing was read of it, and whether Claude Code still runs in it can't be told
    now. Left; tied to it, the entry would age out if it had exited, so the agent is kept for
    the next restart instead. If it runs the conversation, the saves keep it from there,
    and the next restart drops this entry as a second copy."""
    if exited is not None:
        return None
    return _kept_unless_replaced(
        entry,
        view,
        shell,
        f"{resumed.pane_id}, whose process couldn't be read",
        f"{resumed.pane_id} shows its conversation but its process couldn't be read",
    )


def keep_resumed(
    entry: SavedAgent, resumed: HerdrPane, facts: ResumedFacts, exited: bool | None
) -> Adopt | None:
    if exited or not (facts.as_it_was or facts.busy or facts.unreadable):
        return None
    name = label(entry)
    if facts.as_it_was:
        return Adopt(
            resumed,
            f"{name}: herdr resumed it in {resumed.pane_id} as it was, left as it is",
        )
    if not resumed.agent:
        return Adopt(
            resumed,
            f"{name}: {resumed.pane_id} runs its conversation, though herdr doesn't know it "
            "as an agent yet, left as it is",
        )
    if facts.busy:
        return _busy(entry, resumed)
    what = "process" if facts.running is None or facts.reread_failed else "account"
    return Adopt(
        resumed,
        f"{name}: {resumed.pane_id} runs its conversation but its {what} couldn't be read, "
        "left as it is",
    )


def shown_after_exit(
    entry: SavedAgent,
    resumed: HerdrPane,
    exited: bool | None,
    status: str | None,
    view: RunView,
    shell: HerdrPane | None,
) -> GoOn | KeepFailed | None:
    """When only the shell runs in it, but herdr, its `status` read again, can't say now
    (None), or still calls it busy: left, and the agent kept for the next restart. Tied to
    the pane, which no save lists, the entry would age out. As when a start is held off,
    the shell herdr left goes."""
    if not exited or status in FINISHED or status == NO_AGENT:
        return None
    why = (
        "herdr can't say what it runs now"
        if status is None
        else "herdr still calls it busy"
    )
    return _kept_unless_replaced(
        entry,
        view,
        shell,
        f"{resumed.pane_id}, where Claude Code no longer runs but {why}",
        f"Claude Code no longer runs in {resumed.pane_id}, which ran its conversation, "
        f"but {why}",
    )


def status_after(exited: bool | None, status: str | None) -> str | None:
    """The status to go on with: herdr's, read again (None: herdr can't say). herdr's own
    resume runs plain `claude --resume <id>`: without the account's CLAUDE_CONFIG_DIR or the
    agent's arguments. Its status is read again first: the listed one may be stale, as
    earlier agents' starts take seconds each, and the user may have prompted it since."""
    if exited and status in FINISHED:
        # herdr still shows the agent it no longer runs: its listing lags.
        return NO_AGENT
    return status


def exited_now(status: str | None) -> bool:
    """Whether Claude Code in it has exited since the panes were listed (herdr's own resume
    doesn't find a conversation kept in another account's config), leaving a shell. Adopted,
    the entry would point at a pane no save lists, and age out unrestored. A leftover shell
    is closed, and the agent starts even if it couldn't be."""
    return status == NO_AGENT


def not_idle_kept(
    entry: SavedAgent, resumed: HerdrPane, view: RunView, shell: HerdrPane | None
) -> GoOn | KeepFailed:
    """Something runs in the pane Claude Code exited from, or what does can't be read: left,
    and the agent kept for the next restart. As when a start is held off, the shell herdr
    left goes."""
    return _kept_unless_replaced(
        entry,
        view,
        shell,
        f"{resumed.pane_id}, no longer an agent nor known to be an idle shell",
        f"herdr no longer shows an agent in {resumed.pane_id}, which ran its conversation, "
        "and it isn't known to be an idle shell",
    )


def busy_now(entry: SavedAgent, resumed: HerdrPane, status: str | None) -> Adopt | None:
    if status is not None and status not in FINISHED:
        return _busy(entry, resumed)
    return None


def status_unread_note(resumed: HerdrPane, status: str | None) -> str | None:
    """The note when its status couldn't be read again, and it isn't closed; None: herdr's
    own resume is closed for the start."""
    if status is None:
        return (
            f" (the status of herdr's own resume in {resumed.pane_id} couldn't be "
            "read again)"
        )
    return None


def still_running(
    entry: SavedAgent, resumed: HerdrPane, status: str | None, note: str
) -> Adopt:
    """Not closed, and still running its conversation: a second copy would answer as the
    first."""
    what = "couldn't be closed" if status is not None else "wasn't closed"
    return Adopt(
        resumed,
        f"{label(entry)}: {resumed.pane_id} runs its conversation but {what}{note}, left as it is",
        failed=True,
    )


def stopped_after_close(
    entry: SavedAgent,
    resumed: HerdrPane,
    closed: bool,
    note: str,
    ledger: StopLedger,
) -> Forget | GoOn:
    if not closed and resumed.terminal_id in ledger.stopped:
        # Gone because it was stopped through the bridge meanwhile, which made the read
        # or the close fail.
        return _stopped_resume(entry, resumed)
    return GoOn(note)
