from pathlib import Path
from typing import get_args

from agent_bridge.agents.ledger import StopLedger, StopMark
from agent_bridge.agents.models import RemoteControl, StartedAgent
from agent_bridge.app import build_services
from agent_bridge.herdr import Herdr
from agent_bridge.restore.run import Restorer
from agent_bridge.saved.models import SavedAgent
from agent_bridge.saved.store import SavedAgentsStore
from agent_bridge.settings import Settings
from fakes import FakeRunner

TOKEN = "t" * 32


def saved(
    terminal_id: str, session_id: str | None = None, *, restore_failed: bool = False
) -> SavedAgent:
    return SavedAgent(
        name=None,
        cwd="/tmp",
        config_dir=None,
        args=[],
        session_id=session_id,
        pane_id="w1:p1",
        terminal_id=terminal_id,
        restore_failed=restore_failed,
    )


def test_begin_stop_marks_the_terminal_and_only_a_new_session() -> None:
    ledger = StopLedger()

    first = ledger.begin_stop("t1", "s1")
    again = ledger.begin_stop("t2", "s1")
    no_ids = ledger.begin_stop(None, None)
    empty = ledger.begin_stop("", "")

    assert first == StopMark("t1", "s1")
    # The session was stopped already: this stop didn't add it.
    assert again == StopMark("t2", None)
    assert no_ids == StopMark(None, None)
    assert empty == StopMark("", None)
    assert ledger.stopped == {"t1", "t2"}
    assert ledger.stopped_sessions == {"s1"}
    assert ledger.unforgotten_sessions == set()


def test_undo_stop_takes_back_what_the_stop_marked() -> None:
    ledger = StopLedger()
    ledger.begin_stop("t1", "s1")
    ledger.undo_stop(ledger.begin_stop("t2", "s1"))

    # s1 was the first stop's: the second one's undo leaves it.
    assert ledger.stopped == {"t1"}
    assert ledger.stopped_sessions == {"s1"}

    ledger.undo_stop(StopMark("t1", "s1"))
    assert ledger.stopped == set()
    assert ledger.stopped_sessions == set()

    # A terminal marked earlier goes too, as today's discard takes it.
    ledger.mark_stopped("t3")
    ledger.undo_stop(ledger.begin_stop("t3", None))
    assert ledger.stopped == set()


def test_forget_failed_marks_the_session_unforgotten() -> None:
    ledger = StopLedger()

    ledger.forget_failed(None)
    ledger.forget_failed("")
    assert ledger.unforgotten_sessions == set()

    ledger.forget_failed("s1")
    assert ledger.unforgotten_sessions == {"s1"}
    assert ledger.stopped == set()
    assert ledger.stopped_sessions == set()


def test_a_write_leaves_out_terminals_stopped_before_it_reads_seen() -> None:
    ledger = StopLedger()
    ledger.mark_stopped("t1")
    write = ledger.for_write([saved("t1"), saved("t2"), saved("t3")])
    # Stopped after the write began, before it read the running agents: left out too.
    ledger.mark_stopped("t2")

    seen_now = write.seen_now()
    # After the read: in the file as seen.
    ledger.mark_stopped("t3")

    assert [agent.terminal_id for agent in seen_now] == ["t3"]
    kept = write.keep([saved("t1"), saved("t2"), saved("t3"), saved("t4")], seen_now)
    assert [agent.terminal_id for agent in kept] == ["t3", "t4"]


def test_a_write_drops_ended_sessions_that_run_again() -> None:
    ledger = StopLedger()
    ledger.begin_stop("t-a", "s-again")
    ledger.begin_stop("t-b", "s-ended")
    ledger.begin_stop("t-c", "s-kept")
    ledger.forget_failed("s-again")
    ledger.forget_failed("s-ended")
    write = ledger.for_write([saved("t-new", "s-again")])

    seen_now = write.seen_now()
    kept = write.keep(
        [
            saved("t-old-a", "s-again"),
            saved("t-old-b", "s-ended"),
            saved("t-old-c", "s-kept"),
            saved("t-old-d", "s-kept", restore_failed=True),
        ],
        seen_now,
    )

    # s-ended's stop couldn't forget its entry; s-kept's entry was written since, on purpose,
    # but not a restore-failed one, which a restore kept.
    assert [agent.terminal_id for agent in kept] == ["t-old-a", "t-old-c"]
    # Running again: no longer stopped.
    assert ledger.stopped_sessions == {"s-ended", "s-kept"}
    # s-ended's stale entry is gone now; any written later is on purpose.
    assert ledger.unforgotten_sessions == set()


def test_services_share_one_roster_policy_and_ledger(tmp_path: Path) -> None:
    settings = Settings(token=TOKEN, allowed_roots=(tmp_path.resolve(),))

    services = build_services(settings, Herdr(runner=FakeRunner({})), "b1")

    roster, lifecycle = services.roster, services.lifecycle
    assert lifecycle.roster is roster
    assert services.prompter.roster is roster
    assert lifecycle.accounts is services.accounts is roster.accounts
    assert roster.access is services.access
    assert lifecycle.projects is services.projects
    assert services.projects.access is services.access
    assert lifecycle.trust is services.trust
    assert isinstance(lifecycle.ledger, StopLedger)


def test_the_restore_reads_the_lifecycles_ledger_live(tmp_path: Path) -> None:
    settings = Settings(token=TOKEN, allowed_roots=(tmp_path.resolve(),))
    herdr = Herdr(runner=FakeRunner({}))
    services = build_services(settings, herdr, "b1")
    lifecycle = services.lifecycle
    restorer = Restorer(
        herdr, lifecycle, services.accounts, SavedAgentsStore(tmp_path / "agents.json")
    )
    # Taken before any change: the views are the ledger's own sets, not copies.
    stopped = restorer.ledger.stopped
    stopped_sessions = restorer.ledger.stopped_sessions
    unforgotten = restorer.ledger.unforgotten_sessions

    # A stop through the lifecycle, which couldn't forget its entry...
    lifecycle.ledger.begin_stop("t1", "s1")
    lifecycle.ledger.forget_failed("s1")
    # ...and a restore that couldn't rewrite one.
    restorer.ledger.mark_stopped("t2")

    assert stopped == lifecycle.ledger.stopped == {"t1", "t2"}
    assert stopped_sessions == {"s1"}
    assert unforgotten == {"s1"}


def test_remote_control_values_are_the_wires() -> None:
    wire = StartedAgent.model_fields["remote_control"].annotation

    assert [state.value for state in RemoteControl] == list(get_args(wire))
