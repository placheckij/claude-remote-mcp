import asyncio
import json
import time
from pathlib import Path

import pytest

from agent_bridge.agents.errors import AgentError
from agent_bridge.agents.policy.access import Access
from agent_bridge.agents.policy.accounts import Accounts
from agent_bridge.agents.roster import TURN_POLL_S, TURN_WAIT_S, Roster
from agent_bridge.api.errors import status_of
from agent_bridge.app import build_services
from agent_bridge.herdr import Herdr
from agent_bridge.herdr.models import HerdrAgent
from agent_bridge.host import host_name
from agent_bridge.screen import SNAPSHOT_LINES
from agent_bridge.settings import Settings
from agent_bridge.turns import hook
from fakes import FakeClock, FakeRunner, err, ok

TOKEN = "t" * 32


def agent(cwd: str, status: str = "idle") -> dict:
    return {
        "agent": "claude",
        "agent_status": status,
        "cwd": cwd,
        "foreground_cwd": cwd,
        "name": "probe",
        "pane_id": "w1:p1",
        "terminal_title_stripped": "repo-1",
        "workspace_id": "w1",
    }


def roster_for(
    root: Path, runner: FakeRunner, bridge_id: str | None = None, **overrides
) -> Roster:
    settings = Settings(token=TOKEN, allowed_roots=(root.resolve(),), **overrides)
    return Roster(
        settings,
        Herdr(runner=runner),
        Access(settings.allowed_roots),
        Accounts.from_settings(settings),
        bridge_id,
    )


def test_roster_answers_info_from_settings_policy_and_herdr(tmp_path: Path) -> None:
    runner = FakeRunner({("--version",): (0, "herdr 0.9.5\n", "")})
    roster = roster_for(
        tmp_path,
        runner,
        "bridge-1",
        accounts={"work": {"config_dir": tmp_path / ".claude-work"}},
        max_agents=3,
    )

    info = asyncio.run(roster.info())

    assert info.bridge_id == "bridge-1"
    assert info.name == host_name()
    assert info.accounts == ["work"]
    assert info.roots == [str(tmp_path.resolve())]
    assert info.max_agents == 3
    assert info.herdr_version == "0.9.5"

    named = roster_for(
        tmp_path, FakeRunner({("--version",): err("cli_failed")}), name="x"
    )
    answered = asyncio.run(named.info())
    assert answered.name == "x"
    assert answered.herdr_version is None


def test_roster_asks_no_process_info_without_accounts(tmp_path: Path) -> None:
    runner = FakeRunner({})
    roster = roster_for(tmp_path, runner)
    found = roster.summary(HerdrAgent.model_validate(agent(str(tmp_path))))

    assert asyncio.run(roster.account_of(found)) is None
    assert runner.called("pane", "process-info") == []


@pytest.mark.parametrize(
    ("config", "account"),
    [
        ("{tmp}/.claude-work", "work"),
        ("{tmp}/.claude-other", None),  # no account has it
        # Relative to wherever that claude started, unknown here: not the work account's
        # folder, though it would be from the test's working folder.
        (".claude-work", None),
        (None, None),  # the environment couldn't be read
    ],
)
def test_roster_reads_the_account_from_the_agents_claude_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config: str | None,
    account: str | None,
) -> None:
    info = {"process_info": {"foreground_processes": [{"name": "claude", "pid": 1}]}}
    runner = FakeRunner({("pane", "process-info"): ok(info)})
    roster = roster_for(
        tmp_path, runner, accounts={"work": {"config_dir": tmp_path / ".claude-work"}}
    )
    read = []

    def environ(process_info: object) -> dict[str, str] | None:
        read.append(process_info)
        if config is None:
            return None
        return {"CLAUDE_CONFIG_DIR": config.format(tmp=tmp_path)}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("agent_bridge.agents.roster.claude_environ", environ)
    found = roster.summary(HerdrAgent.model_validate(agent(str(tmp_path))))

    assert asyncio.run(roster.account_of(found)) == account
    assert [call[2:] for call in runner.called("pane", "process-info")] == [
        ["--pane", "w1:p1"]
    ]
    assert len(read) == 1


def test_roster_has_no_account_for_a_pane_herdr_cant_describe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = FakeRunner({("pane", "process-info"): err("pane_not_found")})
    roster = roster_for(
        tmp_path, runner, accounts={"work": {"config_dir": tmp_path / ".claude-work"}}
    )

    def environ(process_info: object) -> dict[str, str] | None:
        raise AssertionError("no process to read")

    monkeypatch.setattr("agent_bridge.agents.roster.claude_environ", environ)
    found = roster.summary(HerdrAgent.model_validate(agent(str(tmp_path))))

    assert asyncio.run(roster.account_of(found)) is None


def test_controllable_reads_the_agent_once_and_refuses_outside_the_roots(
    tmp_path: Path,
) -> None:
    runner = FakeRunner({("agent", "get"): ok({"agent": agent(str(tmp_path))})})
    roster = roster_for(tmp_path, runner)

    assert asyncio.run(roster.controllable("w1:p1")).id == "w1:p1"
    assert len(runner.called("agent", "get")) == 1
    assert runner.called("agent", "read") == []

    outside = FakeRunner({("agent", "get"): ok({"agent": agent("/elsewhere/work")})})
    with pytest.raises(AgentError) as error:
        asyncio.run(roster_for(tmp_path, outside).controllable("w1:p1"))
    assert status_of(error.value) == 403
    assert error.value.code == "agent_not_allowed"
    assert str(error.value.message) == (
        "Agent w1:p1 works in /elsewhere/work, outside the allowed folders, so it can "
        "be read but not prompted, answered, renamed or stopped."
    )
    assert len(outside.called("agent", "get")) == 1
    assert outside.called("agent", "read") == []


def test_tail_reads_history_only_for_lines_the_screen_lacks(tmp_path: Path) -> None:
    screen = "one\ntwo\nthree\n"
    visible = ("agent", "read", "w1:p1", "--lines", str(SNAPSHOT_LINES), "--source")
    runner = FakeRunner(
        {
            (*visible, "visible"): (0, screen, ""),
            ("agent", "read", "w1:p1", "--lines", "8", "--source", "recent"): (
                0,
                "zero\n" + screen,
                "",
            ),
        }
    )
    roster = roster_for(tmp_path, runner)

    assert asyncio.run(roster.tail("w1:p1", 2)) == "two\nthree"
    assert len(runner.called("agent", "read")) == 1

    assert asyncio.run(roster.tail("w1:p1", 5)) == "zero\none\ntwo\nthree"
    reads = runner.called("agent", "read")
    assert len(reads) == 3
    assert reads[2][4] == str(min(3 + 5, SNAPSHOT_LINES))
    assert reads[2][6] == "recent"


def test_build_services_shares_one_roster(tmp_path: Path) -> None:
    settings = Settings(token=TOKEN, allowed_roots=(tmp_path.resolve(),))

    services = build_services(settings, Herdr(runner=FakeRunner({})), "b1")

    assert services.lifecycle.roster is services.roster
    assert services.roster.bridge_id == "b1"


# --- Replies from the Stop hook ---------------------------------------------------------

HOOKS = Path(__file__).parent / "hooks"
STOP = (HOOKS / "stop.json").read_bytes()
PROMPT = (HOOKS / "user_prompt_submit.json").read_bytes()
SESSION = json.loads(STOP)["session_id"]
REPLY = json.loads(STOP)["last_assistant_message"]
ASKED = "⏺ The fix is ready.\n  Do you want me to commit it?\n✻ Baked for 3s\n"


def hooked(cwd: Path, status: str = "idle") -> dict:
    """An agent whose herdr hook names its conversation, as Claude Code's does."""
    return {
        **agent(str(cwd), status),
        "agent_session": {"kind": "id", "value": SESSION},
    }


def found(cwd: Path, status: str = "idle") -> HerdrAgent:
    return HerdrAgent.model_validate(hooked(cwd, status))


def config(root: Path) -> Path:
    return root / ".claude-agents"


def hooked_roster(root: Path, runner: FakeRunner) -> Roster:
    return roster_for(root, runner, claude_config_dir=config(root))


def on_screen() -> FakeRunner:
    return FakeRunner({("agent", "read"): (0, "on screen\n", "")})


def stopped(root: Path, at: float, **fields: object) -> None:
    """The Stop hook's save, at `at`, of the fixture's turn with `fields` changed."""
    data = json.dumps({**json.loads(STOP), **fields}).encode()
    hook.record(data, config(root), "w1:p1", at)


def test_a_finished_agents_output_is_its_reply_with_no_screen_read(
    tmp_path: Path,
) -> None:
    stopped(tmp_path, 100.0)
    runner = FakeRunner({})

    output = asyncio.run(hooked_roster(tmp_path, runner).output(found(tmp_path), 40))

    assert (output.text, output.truncated, output.source) == (REPLY, False, "reply")
    assert runner.called("agent", "read") == []


def test_a_long_reply_keeps_its_end(tmp_path: Path) -> None:
    stopped(tmp_path, 100.0, last_assistant_message="a" * 1000 + "b" * 8000)
    roster = hooked_roster(tmp_path, FakeRunner({}))

    output = asyncio.run(roster.output(found(tmp_path), 40))

    assert (output.text, output.truncated, output.source) == ("b" * 8000, True, "reply")


def test_a_named_source_reads_the_screen_as_before(tmp_path: Path) -> None:
    stopped(tmp_path, 100.0)
    runner = on_screen()

    output = asyncio.run(
        hooked_roster(tmp_path, runner).output(found(tmp_path), 40, source="recent")
    )

    assert (output.text, output.source) == ("on screen", "screen")
    assert [call[6] for call in runner.called("agent", "read")] == ["visible", "recent"]


def test_a_working_agents_output_is_the_screen(tmp_path: Path) -> None:
    stopped(tmp_path, 100.0)
    roster = hooked_roster(tmp_path, on_screen())

    output = asyncio.run(roster.output(found(tmp_path, "working"), 40))

    assert (output.text, output.source) == ("on screen", "screen")


def test_without_a_turn_file_the_screen_is_read_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_sleep(seconds: float) -> None:
        raise AssertionError("an agent without hooks waits for nothing")

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    roster = hooked_roster(tmp_path, on_screen())

    output = asyncio.run(roster.output(found(tmp_path), 40, since=time.time()))

    assert (output.text, output.source) == ("on screen", "screen")


def test_a_pane_herdr_names_no_session_for_reads_the_screen(tmp_path: Path) -> None:
    stopped(tmp_path, 100.0)
    roster = hooked_roster(tmp_path, on_screen())
    unnamed = HerdrAgent.model_validate(agent(str(tmp_path)))

    output = asyncio.run(roster.output(unnamed, 40))

    assert (output.text, output.source) == ("on screen", "screen")


def test_a_reply_from_before_the_prompt_isnt_this_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stopped(tmp_path, 100.0)
    clock = FakeClock(monkeypatch)
    roster = hooked_roster(tmp_path, on_screen())

    output = asyncio.run(roster.output(found(tmp_path), 40, since=200.0))

    assert (output.text, output.source) == ("on screen", "screen")
    # Looked again every TURN_POLL_S until TURN_WAIT_S was up.
    assert sum(clock.slept) == pytest.approx(TURN_WAIT_S)
    assert max(clock.slept) == TURN_POLL_S


def test_a_reply_that_lands_during_the_wait_is_returned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stopped(tmp_path, 100.0)
    clock = FakeClock(
        monkeypatch,
        then=lambda: stopped(tmp_path, 300.0, last_assistant_message="Second done."),
    )
    runner = FakeRunner({})

    output = asyncio.run(
        hooked_roster(tmp_path, runner).output(found(tmp_path), 40, since=200.0)
    )

    assert (output.text, output.source) == ("Second done.", "reply")
    assert clock.slept == [TURN_POLL_S]
    assert runner.called("agent", "read") == []


def test_a_listed_agents_question_comes_from_its_reply(tmp_path: Path) -> None:
    stopped(tmp_path, 100.0, last_assistant_message="Fixed it.\n\nShall I commit it?")
    runner = FakeRunner({("agent", "list"): ok({"agents": [hooked(tmp_path)]})})

    agents = asyncio.run(hooked_roster(tmp_path, runner).list_agents())

    assert agents[0].question == "Shall I commit it?"
    assert runner.called("agent", "read") == []


def test_a_listed_agent_without_a_reply_is_asked_on_screen(tmp_path: Path) -> None:
    # The prompt was taken in and no Stop came after it: the turn was interrupted.
    stopped(tmp_path, 100.0, last_assistant_message="Shall I commit it?")
    hook.record(PROMPT, config(tmp_path), "w1:p1", 200.0)
    runner = FakeRunner(
        {
            ("agent", "list"): ok({"agents": [hooked(tmp_path)]}),
            ("agent", "read"): (0, ASKED, ""),
        }
    )

    agents = asyncio.run(hooked_roster(tmp_path, runner).list_agents())

    assert agents[0].question == "Do you want me to commit it?"
    assert len(runner.called("agent", "read")) == 1


def test_a_turn_that_ended_without_a_reply_is_not_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stopped(tmp_path, 300.0, last_assistant_message=None)
    clock = FakeClock(monkeypatch)
    roster = hooked_roster(tmp_path, on_screen())

    output = asyncio.run(roster.output(found(tmp_path), 40, since=200.0))

    assert (output.text, output.source) == ("on screen", "screen")
    assert clock.slept == []


DENIED = "Banner\n❯ old prompt\n⏺ Old answer\n❯ Write x\n⏺ Write(x)\n  ⎿  Rejected\n"


def test_a_turn_that_ended_without_a_reply_gives_its_own_lines_on_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A denied approval: the prompt was taken in and no Stop came after it.
    hook.record(PROMPT, config(tmp_path), "w1:p1", 200.0)
    FakeClock(monkeypatch)
    runner = FakeRunner({("agent", "read"): (0, DENIED, "")})

    output = asyncio.run(
        hooked_roster(tmp_path, runner).output(found(tmp_path), 40, since=200.0)
    )

    assert (output.text, output.source) == ("⏺ Write(x)\n  ⎿  Rejected", "screen")
    assert len(runner.called("agent", "read")) == 1


def test_a_turn_not_on_screen_falls_back_to_the_tail_reading_the_screen_once(
    tmp_path: Path,
) -> None:
    runner = on_screen()

    output = asyncio.run(
        hooked_roster(tmp_path, runner).output(
            HerdrAgent.model_validate(agent(str(tmp_path))), 40, since=200.0
        )
    )

    assert (output.text, output.source) == ("on screen", "screen")
    assert [call[6] for call in runner.called("agent", "read")] == ["visible", "recent"]


def test_a_read_not_waiting_on_a_turn_keeps_the_whole_tail(tmp_path: Path) -> None:
    runner = FakeRunner({("agent", "read"): (0, DENIED, "")})

    output = asyncio.run(hooked_roster(tmp_path, runner).output(found(tmp_path), 40))

    assert output.text == DENIED.strip()
