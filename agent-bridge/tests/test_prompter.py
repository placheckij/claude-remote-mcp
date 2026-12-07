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
            ("agent", "read"): (0, "", ""),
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
    calls = runner.calls
    # Only the 5 s change window, which uses up the 5 s budget...
    assert calls[0] == [
        "agent",
        "wait",
        "w1:p1",
        "--until",
        "working",
        "--timeout",
        "5000",
    ]
    # ...then the state now, read after it, and no settled wait.
    assert calls[1] == ["agent", "get", "w1:p1"]
    assert len(runner.called("agent", "wait")) == 1


def test_a_wait_for_a_change_gives_5_s_to_start_then_waits_the_rest(
    tmp_path: Path,
) -> None:
    runner = FakeRunner(
        {
            ("agent", "wait"): ok({"agent": agent(cwd=str(tmp_path))}),
            ("agent", "read"): (0, "done\n", ""),
        }
    )
    prompter = prompter_for(tmp_path, runner)

    result = asyncio.run(prompter.wait("w1:p1", 30, 5, True))

    assert (result.timed_out, result.output.text) == (False, "done")
    calls = runner.calls
    assert calls[0] == [
        "agent",
        "wait",
        "w1:p1",
        "--until",
        "working",
        "--timeout",
        "5000",
    ]
    # The settled wait has what the window left of the 30 s.
    assert calls[1] == ["agent", "wait", "w1:p1", "--timeout", "25000"]
    # The output is read only once the agent settled.
    assert calls[2:] and all(call[:2] == ["agent", "read"] for call in calls[2:])


def test_the_owners_prompt_reads_the_output_after_its_wait(tmp_path: Path) -> None:
    runner = FakeRunner(
        {
            ("agent", "get"): ok({"agent": agent(cwd=str(tmp_path))}),
            ("agent", "prompt"): ok({"agent": agent(cwd=str(tmp_path))}),
            ("agent", "read"): (0, "done\n", ""),
        }
    )
    prompter = prompter_for(tmp_path, runner)

    result = asyncio.run(prompter.prompt("w1:p1", "hi", 30, 5))

    assert result.output.text == "done"
    calls = runner.calls
    # Checked (status, then the screen for a dialog), then typed and waited on, then read:
    # never read for output before the turn settles.
    assert calls[0][:2] == ["agent", "get"]
    assert calls[1][:2] == ["agent", "read"]
    assert calls[2] == [
        "agent",
        "prompt",
        "w1:p1",
        "hi",
        "--wait",
        "--timeout",
        "30000",
    ]
    assert calls[3:] and all(call[:2] == ["agent", "read"] for call in calls[3:])
