import asyncio
from pathlib import Path

import pytest

from agent_bridge.agents.errors import AgentError
from agent_bridge.agents.policy.access import Access
from agent_bridge.agents.policy.accounts import Accounts
from agent_bridge.agents.roster import Roster
from agent_bridge.api.errors import status_of
from agent_bridge.app import build_services
from agent_bridge.herdr import Herdr
from agent_bridge.herdr.models import HerdrAgent
from agent_bridge.host import host_name
from agent_bridge.screen import SNAPSHOT_LINES
from agent_bridge.settings import Settings
from fakes import FakeRunner, err, ok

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
