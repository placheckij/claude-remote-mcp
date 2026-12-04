import asyncio
from pathlib import Path

from agent_bridge.agents.models import AgentSummary, Delivery, MessageType, Output
from agent_bridge.agents.prompter import Prompter
from agent_bridge.api.schemas import PromptResult
from agent_bridge.app import build_services
from agent_bridge.herdr import Herdr
from agent_bridge.settings import Settings
from fakes import FakeRunner, ok

TOKEN = "t" * 32


def agent(pane_id: str = "w1:p1", status: str = "idle", cwd: str = "/tmp") -> dict:
    return {
        "agent": "claude",
        "agent_status": status,
        "cwd": cwd,
        "foreground_cwd": cwd,
        "name": "probe",
        "pane_id": pane_id,
        "terminal_title_stripped": "repo-1",
        "workspace_id": pane_id.split(":")[0],
    }


def prompter_for(root: Path, runner) -> Prompter:
    settings = Settings(
        token=TOKEN, allowed_roots=(root.resolve(),), trust_root=root / "none"
    )
    return build_services(settings, Herdr(runner=runner)).prompter


def test_delivery_names_the_wire_values() -> None:
    assert [member.value for member in Delivery] == ["waited", "queued", "sent"]
    assert Delivery.WAITED == "waited"
    assert Delivery.QUEUED == "queued"
    assert Delivery.SENT == "sent"
    result = PromptResult(
        agent=agent_summary(),
        output=Output(text="", truncated=False),
        delivery=Delivery.SENT,
    )
    assert '"delivery":"sent"' in result.model_dump_json()


def agent_summary() -> AgentSummary:
    return AgentSummary(
        id="w1:p1", name="probe", title=None, status="idle", cwd=None, workspace_id="w1"
    )


def test_prompts_to_two_agents_dont_wait_for_each_other(tmp_path: Path) -> None:
    typing, release = asyncio.Event(), asyncio.Event()

    async def runner(argv) -> tuple[int, str, str]:
        args = list(argv[1:])
        if args[:2] == ["agent", "get"]:
            return ok({"agent": agent(args[2], cwd=str(tmp_path))})
        if args[:2] == ["agent", "prompt"]:
            if args[2] == "w1:p1":
                typing.set()
                await release.wait()
            return ok({"agent": agent(args[2], cwd=str(tmp_path))})
        if args[:2] == ["agent", "read"]:
            return ok({"read": {"text": ""}})
        raise AssertionError(f"unexpected herdr call: {args}")

    prompter = prompter_for(tmp_path, runner)

    async def scenario() -> None:
        held = asyncio.create_task(prompter.prompt("w1:p1", "one", 30, 5))
        await typing.wait()
        other = await asyncio.wait_for(prompter.prompt("w2:p1", "two", 30, 5), 2)
        assert other.agent.id == "w2:p1"
        release.set()
        await held

    asyncio.run(scenario())


def test_a_broadcast_without_sender_comes_from_the_owner(tmp_path: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent(cwd=str(tmp_path))}),
            ("agent", "prompt"): ok({}),
            ("agent", "wait"): ok({"agent": agent(status="working")}),
        }
    )
    prompter = prompter_for(tmp_path, runner)

    result = asyncio.run(
        prompter.prompt(
            "w1:p1", "hi", None, 5, message_type=MessageType.EMERGENCY_BROADCAST
        )
    )

    assert result.delivery == "sent"
    assert runner.called("agent", "prompt")[0][3] == "[broadcast from owner] hi"


def test_a_wait_whose_change_window_uses_the_budget_reports_the_state_now(
    tmp_path: Path,
) -> None:
    runner = FakeRunner(
        {
            ("agent", "wait"): ok({"agent": agent(status="working")}),
            ("agent", "get"): ok({"agent": agent(cwd=str(tmp_path))}),
            ("agent", "read"): ok({"read": {"text": ""}}),
        }
    )
    prompter = prompter_for(tmp_path, runner)

    result = asyncio.run(prompter.wait("w1:p1", 5, 5, True))

    assert result.timed_out is False
    assert len(runner.called("agent", "wait")) == 1
    assert runner.called("agent", "wait")[0][3:5] == ["--until", "working"]
    assert len(runner.called("agent", "get")) >= 1
