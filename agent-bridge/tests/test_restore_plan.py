"""The restore's decisions, without herdr: what's done with each saved agent, and the line
logged for it."""

import ast
from pathlib import Path

import pytest

from agent_bridge.agents.errors import AgentError, FolderNotTrusted
from agent_bridge.agents.ledger import StopLedger
from agent_bridge.herdr.models import HerdrPane
from agent_bridge.restore import plan, resumed_plan, state
from agent_bridge.restore.plan import Forget, GoOn, KeepFailed, Leave, Restart
from agent_bridge.restore.state import RunState
from agent_bridge.saved.models import SavedAgent

UUID = "11111111-2222-3333-4444-555555555555"
CLOSED = " (closed the shell left in w1:p1)"


class HerdrFailed(AgentError):
    """A refusal other than an untrusted folder, with a code of its own."""

    code = "herdr_error"


def entry(terminal_id: str = "t-old", **fields) -> SavedAgent:
    values = {
        "name": "webapp",
        "cwd": "/work/webapp",
        "config_dir": None,
        "args": ["--permission-mode", "auto"],
        "session_id": None,
        "pane_id": "w1:p1",
        "terminal_id": terminal_id,
        **fields,
    }
    return SavedAgent(**values)


def pane(pane_id: str = "w1:p1", terminal_id: str = "t-new", **fields) -> HerdrPane:
    return HerdrPane(pane_id=pane_id, terminal_id=terminal_id, **fields)


def run_state(*panes: HerdrPane, sessions: set[str] | None = None) -> RunState:
    return RunState(
        panes=list(panes), live={}, claimed=set(), sessions=sessions or set()
    )


def imports(module: object) -> set[str]:
    tree = ast.parse(Path(str(getattr(module, "__file__", ""))).read_text("utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            found.add(node.module or "")
    return found


def test_plan_imports_nothing_that_does_io() -> None:
    pure = {
        "dataclasses",
        "pathlib",
        "collections.abc",
        "typing",
        "agent_bridge.herdr.models",
        "agent_bridge.saved.models",
    }
    decisions = pure | {
        "agent_bridge.agents.ledger",
        "agent_bridge.agents.errors",
        "agent_bridge.restore.state",
    }
    assert imports(plan) <= decisions
    assert imports(resumed_plan) <= decisions | {"enum", "agent_bridge.restore.plan"}
    # The view of the run it decides from is as plain.
    assert imports(state) <= pure


def test_a_stop_comes_before_a_survivor() -> None:
    saved = entry(terminal_id="t-old")
    found = run_state(pane(terminal_id="t-old"))
    ledger = StopLedger()

    assert plan.first_look(saved, found, ledger, frozenset()) == Leave(
        "webapp: still running in w1:p1, left as it is"
    )
    ledger.mark_stopped("t-old")
    assert plan.first_look(saved, found, ledger, frozenset()) == Forget(
        "webapp: not restored, and forgotten: it was stopped through the bridge"
    )


OTHER = entry(terminal_id="t-other")


@pytest.mark.parametrize(
    ("saved", "others", "on_disk", "expected", "asked"),
    [
        (
            entry(session_id=UUID),
            [],
            False,
            Restart(
                ("--session-id", UUID),
                f"starting fresh as {UUID}: it had no conversation yet",
            ),
            0,
        ),
        (
            entry(session_id=UUID),
            [OTHER],
            True,
            Restart(("--resume", UUID), f"resuming {UUID}"),
            0,
        ),
        (
            entry(),
            [],
            None,
            Restart(("--continue",), "continuing its folder's last conversation"),
            0,
        ),
        (
            entry(),
            [OTHER],
            None,
            Restart(
                (),
                "fresh conversation: another saved agent shares /work/webapp and its account",
            ),
            2,
        ),
    ],
    ids=["no conversation yet", "on disk", "alone", "sharing"],
)
def test_resume_args(
    saved: SavedAgent,
    others: list[SavedAgent],
    on_disk: bool | None,
    expected: Restart,
    asked: int,
) -> None:
    configs: list[SavedAgent] = []

    def config_dir_of(agent: SavedAgent) -> Path | None:
        configs.append(agent)
        return None

    assert plan.resume_args(saved, [saved, *others], on_disk, config_dir_of) == expected
    # Asked only to tell whether --continue would pick another agent's conversation.
    assert len(configs) == asked


@pytest.mark.parametrize(
    ("error", "kind", "text"),
    [
        (
            FolderNotTrusted("Trust it first."),
            Forget,
            "webapp: not restored, and forgotten: Trust it first.",
        ),
        (
            HerdrFailed("herdr failed."),
            KeepFailed,
            "webapp: not restored (herdr_error: herdr failed.), kept for the next restart",
        ),
        (
            TimeoutError("start timed out"),
            KeepFailed,
            "webapp: not restored (start timed out), kept for the next restart",
        ),
    ],
    ids=["untrusted", "bridge error", "other"],
)
def test_start_failures_give_todays_lines(
    error: Exception, kind: type, text: str
) -> None:
    action = plan.start_failed(entry(), error, CLOSED)

    assert type(action) is kind
    assert plan.line(action, "") == (text + CLOSED, True)


def test_a_settled_line_ends_with_the_close_note() -> None:
    shell = pane(agent=None)
    saved = entry(session_id=UUID)
    action = plan.before_resume(saved, run_state(sessions={UUID}), [shell], shell)

    assert action == Forget(
        f"webapp: not restored, and forgotten: its conversation {UUID} already runs",
        close=shell,
    )
    assert plan.line(action, CLOSED) == (
        f"webapp: not restored, and forgotten: its conversation {UUID} already runs"
        + CLOSED,
        False,
    )


def test_keep_failed_always_fails() -> None:
    assert plan.line(KeepFailed("webapp: kept"), "") == ("webapp: kept", True)
    unsure = pane("w2:p1", "t-u", agent="claude")
    kept = plan.unsure_kept(entry(session_id=UUID), None, unsure, pane(agent=None))

    assert isinstance(kept, KeepFailed)
    assert plan.line(kept, CLOSED)[1] is True


RESUMED = pane("w2:p1", "t-r", agent="claude")
SHELL = pane(agent=None)


def replaced_state() -> RunState:
    found = run_state()
    found.replacing("t-old")
    return found


def test_an_unreadable_resume_is_left_and_the_agent_kept() -> None:
    assert (
        resumed_plan.unreadable_resume(entry(), RESUMED, False, run_state(), SHELL)
        is None
    )
    assert resumed_plan.unreadable_resume(
        entry(), RESUMED, None, run_state(), SHELL
    ) == KeepFailed(
        "webapp: not restored, kept for the next restart: w2:p1 shows its conversation but "
        "its process couldn't be read, left as it is",
        close=SHELL,
    )
    assert resumed_plan.unreadable_resume(
        entry(), RESUMED, None, replaced_state(), SHELL
    ) == GoOn(" (w2:p1, whose process couldn't be read, left as it is)", close=SHELL)


@pytest.mark.parametrize(
    ("status", "why"),
    [
        (None, "herdr can't say what it runs now"),
        ("working", "herdr still calls it busy"),
    ],
    ids=["unknown", "busy"],
)
def test_a_resume_claude_exited_from_but_herdr_shows_is_left(
    status: str | None, why: str
) -> None:
    assert resumed_plan.shown_after_exit(
        entry(), RESUMED, True, status, run_state(), SHELL
    ) == KeepFailed(
        "webapp: not restored, kept for the next restart: Claude Code no longer runs in "
        f"w2:p1, which ran its conversation, but {why}, left as it is",
        close=SHELL,
    )
    assert resumed_plan.shown_after_exit(
        entry(), RESUMED, True, status, replaced_state(), SHELL
    ) == GoOn(
        f" (w2:p1, where Claude Code no longer runs but {why}, left as it is)",
        close=SHELL,
    )


def test_the_status_to_go_on_with() -> None:
    # herdr's listing lags: it still shows the agent Claude Code has exited from.
    assert resumed_plan.exited_now(resumed_plan.status_after(True, "idle"))
    for status in ("idle", "working", None):
        assert resumed_plan.status_after(False, status) == status
        assert (
            resumed_plan.shown_after_exit(
                entry(), RESUMED, False, status, run_state(), SHELL
            )
            is None
        )
    assert (
        resumed_plan.shown_after_exit(
            entry(), RESUMED, True, "idle", run_state(), SHELL
        )
        is None
    )


def test_a_pane_not_known_to_be_an_idle_shell_is_left() -> None:
    assert resumed_plan.not_idle_kept(
        entry(), RESUMED, run_state(), SHELL
    ) == KeepFailed(
        "webapp: not restored, kept for the next restart: herdr no longer shows an agent in "
        "w2:p1, which ran its conversation, and it isn't known to be an idle shell, left as "
        "it is",
        close=SHELL,
    )
    assert resumed_plan.not_idle_kept(
        entry(), RESUMED, replaced_state(), SHELL
    ) == GoOn(
        " (w2:p1, no longer an agent nor known to be an idle shell, left as it is)",
        close=SHELL,
    )


def test_a_resume_gone_after_its_close() -> None:
    ledger = StopLedger()
    assert resumed_plan.stopped_after_close(
        entry(), RESUMED, False, CLOSED, ledger
    ) == GoOn(CLOSED)
    ledger.mark_stopped("t-r")
    assert resumed_plan.stopped_after_close(
        entry(), RESUMED, True, CLOSED, ledger
    ) == GoOn(CLOSED)
    assert resumed_plan.stopped_after_close(
        entry(), RESUMED, False, CLOSED, ledger
    ) == Forget(
        "webapp: not restored, and forgotten: w2:p1, which ran its conversation, was "
        "stopped through the bridge"
    )
