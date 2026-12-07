import asyncio
import json
import time
from pathlib import Path

import pytest

from agent_bridge.agents.models import AgentSummary, Delivery, MessageType, Output
from agent_bridge.agents.prompter import Prompter
from agent_bridge.api.schemas import PromptResult
from agent_bridge.app import build_services
from agent_bridge.herdr import Herdr
from agent_bridge.settings import Settings
from agent_bridge.turns import hook
from fakes import FakeClock, FakeRunner, ok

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


def prompter_for(root: Path, runner, **overrides) -> Prompter:
    settings = Settings(
        token=TOKEN,
        allowed_roots=(root.resolve(),),
        trust_root=root / "none",
        **overrides,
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
    # After the look at whether a turn is under way.
    calls = runner.calls[1:]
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
            ("agent", "get"): ok({"agent": agent(cwd=str(tmp_path))}),
            ("agent", "wait"): ok({"agent": agent(cwd=str(tmp_path))}),
            ("agent", "read"): (0, "done\n", ""),
        }
    )
    prompter = prompter_for(tmp_path, runner)

    result = asyncio.run(prompter.wait("w1:p1", 30, 5, True))

    assert (result.timed_out, result.output.text) == (False, "done")
    # After the look at whether a turn is under way.
    calls = runner.calls[1:]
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
    # Checked, then typed and waited on, then read: never read before the turn settles.
    assert calls[0][:2] == ["agent", "get"]
    assert calls[1] == [
        "agent",
        "prompt",
        "w1:p1",
        "hi",
        "--wait",
        "--timeout",
        "30000",
    ]
    assert calls[2:] and all(call[:2] == ["agent", "read"] for call in calls[2:])


# --- Replies from the Stop hook ---------------------------------------------------------

HOOKS = Path(__file__).parent / "hooks"
STOP = (HOOKS / "stop.json").read_bytes()
PROMPT = (HOOKS / "user_prompt_submit.json").read_bytes()
SESSION = json.loads(STOP)["session_id"]


def hooked(cwd: Path, status: str = "idle") -> dict:
    """An agent whose herdr hook names its conversation, as Claude Code's does."""
    return {
        **agent(status=status, cwd=str(cwd)),
        "agent_session": {"kind": "id", "value": SESSION},
    }


def stop(reply: str) -> bytes:
    return json.dumps({**json.loads(STOP), "last_assistant_message": reply}).encode()


def hooked_prompter(
    root: Path, during_prompt: bytes | None, earlier: str = "Earlier reply."
) -> tuple[Prompter, list]:
    """A prompter whose agent's hook saves `during_prompt` (if any) while herdr types the
    prompt in, after a turn that ended long before with `earlier`; and herdr's calls."""
    config = root / ".claude-agents"
    hook.record(stop(earlier), config, "w1:p1", 100.0)
    calls = []

    async def runner(argv) -> tuple[int, str, str]:
        args = list(argv[1:])
        calls.append(args)
        if args[:2] == ["agent", "get"]:
            return ok({"agent": hooked(root)})
        if args[:2] == ["agent", "prompt"]:
            if during_prompt is not None:
                hook.record(during_prompt, config, "w1:p1", time.time())
            return ok({"agent": hooked(root)})
        if args[:2] == ["agent", "read"]:
            return 0, "on screen\n", ""
        raise AssertionError(f"unexpected herdr call: {args}")

    return prompter_for(root, runner, claude_config_dir=config), calls


def test_a_prompts_result_is_the_reply_written_after_it_was_sent(
    tmp_path: Path,
) -> None:
    prompter, calls = hooked_prompter(tmp_path, stop("Fixed.\n\nShall I commit it?"))

    result = asyncio.run(prompter.prompt("w1:p1", "fix it", 30, 40))

    assert (result.output.text, result.output.source) == (
        "Fixed.\n\nShall I commit it?",
        "reply",
    )
    assert result.agent.question == "Shall I commit it?"
    assert [call for call in calls if call[:2] == ["agent", "read"]] == []


def test_an_interrupted_turn_shows_the_screen_not_the_last_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The prompt was taken in, then interrupted: no Stop came, so the file says working.
    prompter, calls = hooked_prompter(tmp_path, PROMPT)
    FakeClock(monkeypatch)

    result = asyncio.run(prompter.prompt("w1:p1", "fix it", 30, 40))

    assert (result.output.text, result.output.source) == ("on screen", "screen")
    assert [call for call in calls if call[:2] == ["agent", "read"]] != []


def test_a_prompts_question_never_comes_from_an_earlier_turns_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The hook saved nothing for this prompt: the file still holds the earlier turn's end.
    prompter, _ = hooked_prompter(tmp_path, None, earlier="Shall I commit it?")
    FakeClock(monkeypatch)

    result = asyncio.run(prompter.prompt("w1:p1", "fix it", 30, 40))

    assert result.output.source == "screen"
    # The screen asks nothing.
    assert result.agent.question is None


def waited_on(root: Path, before: str = "idle") -> FakeRunner:
    """herdr for a wait that sees the agent's turn over at once, with "on screen" shown;
    `before` is the agent's status when the wait began."""
    return FakeRunner(
        {
            ("agent", "get"): ok({"agent": hooked(root, before)}),
            ("agent", "wait"): ok({"agent": hooked(root)}),
            ("agent", "read"): (0, "on screen\n", ""),
        }
    )


def test_a_wait_returns_the_reply_that_lands_just_after_the_turn_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # herdr saw the turn end before the Stop hook saved it: the file still says working.
    config = tmp_path / ".claude-agents"
    hook.record(PROMPT, config, "w1:p1", 100.0)
    FakeClock(
        monkeypatch, then=lambda: hook.record(stop("Done."), config, "w1:p1", 200.0)
    )
    runner = waited_on(tmp_path)
    prompter = prompter_for(tmp_path, runner, claude_config_dir=config)

    result = asyncio.run(prompter.wait("w1:p1", 30, 40, False))

    assert (result.output.text, result.output.source) == ("Done.", "reply")
    assert runner.called("agent", "read") == []


def test_a_wait_on_an_agent_without_a_turn_file_reads_the_screen_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock(monkeypatch)
    prompter = prompter_for(
        tmp_path, waited_on(tmp_path), claude_config_dir=tmp_path / ".claude-agents"
    )

    result = asyncio.run(prompter.wait("w1:p1", 30, 40, False))

    assert (result.output.text, result.output.source) == ("on screen", "screen")
    assert clock.slept == []


def test_a_wait_on_a_running_turn_never_returns_an_earlier_turns_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The turn began without a UserPromptSubmit, so the file still holds the earlier end,
    # and herdr saw this turn end before its Stop hook saved anything.
    config = tmp_path / ".claude-agents"
    hook.record(stop("Shall I commit it?"), config, "w1:p1", 100.0)
    clock = FakeClock(monkeypatch)
    prompter = prompter_for(
        tmp_path, waited_on(tmp_path, before="working"), claude_config_dir=config
    )

    result = asyncio.run(prompter.wait("w1:p1", 30, 40, False))

    assert (result.output.text, result.output.source) == ("on screen", "screen")
    assert result.agent.question is None
    assert clock.slept != []


def test_a_wait_on_a_running_turn_returns_the_reply_its_stop_hook_saves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / ".claude-agents"
    hook.record(stop("Earlier reply."), config, "w1:p1", 100.0)
    FakeClock(
        monkeypatch,
        then=lambda: hook.record(stop("Done."), config, "w1:p1", time.time()),
    )
    runner = waited_on(tmp_path, before="working")
    prompter = prompter_for(tmp_path, runner, claude_config_dir=config)

    result = asyncio.run(prompter.wait("w1:p1", 30, 40, False))

    assert (result.output.text, result.output.source) == ("Done.", "reply")
    assert runner.called("agent", "read") == []


def test_a_wait_returns_an_earlier_reply_at_once_when_nothing_ran_since(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / ".claude-agents"
    hook.record(stop("Done long ago."), config, "w1:p1", 100.0)
    clock = FakeClock(monkeypatch)
    prompter = prompter_for(tmp_path, waited_on(tmp_path), claude_config_dir=config)

    result = asyncio.run(prompter.wait("w1:p1", 30, 40, False))

    assert (result.output.text, result.output.source) == ("Done long ago.", "reply")
    assert clock.slept == []
