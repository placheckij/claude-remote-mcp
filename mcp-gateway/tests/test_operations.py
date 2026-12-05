"""The operations package on its own: run against a stand-in fleet, with no MCP in it."""

import asyncio
import re
from pathlib import Path

import pytest

from mcp_gateway import operations
from mcp_gateway.bridge import BridgeError, BridgeTimeout, Output
from mcp_gateway.fleet import AgentHandle, Host, NoHosts
from mcp_gateway.operations import (
    AgentDetails,
    AnswerAgent,
    Effect,
    EmergencyBroadcast,
    ListAgents,
    Operation,
    ReadOutput,
    Refusal,
    RenameAgent,
    Reply,
    SendPrompt,
    StartAgent,
    StopAgent,
    Unconfirmed,
    WaitForAgent,
)


class _Bridge:
    """Answers every call with `output`, or raises it if it is an exception."""

    def __init__(self, output: Output | Exception):
        self.output = output

    async def _answer(self, *args, **kwargs):
        if isinstance(self.output, Exception):
            raise self.output
        return self.output

    read_output = prompt = send_keys = start_agent = stop_agent = _answer


class _Host:
    name = "mac"

    def __init__(self, bridge: _Bridge):
        self._bridge = bridge

    def show(self, bare: str) -> str:
        return bare

    def agent(self, bare: str) -> AgentHandle:
        return AgentHandle(self, bare)  # type: ignore[arg-type]

    start_agent = Host.start_agent


class _Fleet:
    """Just what the operations under test ask of a Fleet."""

    def __init__(self, host: _Host | None = None):
        self.host = host

    def all(self) -> list[_Host]:
        return [self.host] if self.host else []

    def asked(self, name: str | None) -> list[_Host]:
        if not self.all():
            raise NoHosts()
        return self.all()

    async def usable_now(self, host: _Host) -> None:
        pass

    async def route(self, agent_id: str) -> AgentHandle:
        return self.locate(agent_id)

    def locate(self, agent_id: str) -> AgentHandle:
        assert self.host is not None
        return self.host.agent(agent_id)


def test_an_operation_runs_on_a_fleet_alone() -> None:
    bridge = _Bridge(Output(text="Done.", truncated=True))
    read_output = ReadOutput(_Fleet(_Host(bridge)))
    reply = asyncio.run(read_output.run("w1:p1", 5))
    assert isinstance(reply, Reply)
    assert reply == "(earlier output cut)\nDone."


def test_a_bridge_error_is_a_refusal_with_its_text() -> None:
    error = BridgeError("No agent w1:p1.", status=404)
    read_output = ReadOutput(_Fleet(_Host(_Bridge(error))))
    with pytest.raises(Refusal) as raised:
        asyncio.run(read_output.run("w1:p1"))
    assert str(raised.value) == "No agent w1:p1."
    assert raised.value.__cause__ is error


def test_list_agents_without_hosts_is_refused() -> None:
    with pytest.raises(NoHosts):
        asyncio.run(ListAgents(_Fleet()).run())


async def _raise(error: Exception) -> None:
    raise error


async def _value() -> str:
    return "done"


def _act(call, **kwargs):
    phrases = {"happened": "it may have", "check_with": "list_agents", "retry": "it"}
    return asyncio.run(StopAgent(_Fleet())._act(call, **phrases, **kwargs))


def test_an_acting_call_that_timed_out_says_it_may_have_gone_through() -> None:
    outcome = _act(_raise(BridgeTimeout("No answer in time.")))
    assert isinstance(outcome, Unconfirmed)
    assert (
        outcome
        == "No answer in time; it may have. Check with list_agents before it again."
    )


def test_an_acting_call_answered_passes_its_answer_through() -> None:
    assert _act(_value()) == "done"


def test_an_acting_call_refused_is_a_refusal_with_its_text() -> None:
    with pytest.raises(Refusal) as raised:
        _act(_raise(BridgeError("No such agent.", status=404)))
    assert str(raised.value) == "No such agent."
    with pytest.raises(Refusal) as raised:
        _act(
            _raise(BridgeError("No.", status=409)), refusal=lambda _: "Said otherwise."
        )
    assert str(raised.value) == "Said otherwise."


def test_a_prompt_that_timed_out_is_unconfirmed_not_refused() -> None:
    timeout = BridgeTimeout("The agent host didn't answer in time.")
    send_prompt = SendPrompt(_Fleet(_Host(_Bridge(timeout))))
    outcome = asyncio.run(send_prompt.run("w1:p1", "hi", "owner"))
    assert isinstance(outcome, Unconfirmed)
    assert outcome == (
        "The agent host didn't answer in time; the prompt may have been sent. Check with "
        "wait_for_agent before sending it again."
    )


def test_keys_that_timed_out_are_unconfirmed_not_refused() -> None:
    timeout = BridgeTimeout("The agent host didn't answer in time.")
    answer_agent = AnswerAgent(_Fleet(_Host(_Bridge(timeout))))
    outcome = asyncio.run(answer_agent.run("w1:p1", ["Down", "Enter"]))
    assert isinstance(outcome, Unconfirmed)
    assert outcome == (
        "The agent host didn't answer in time; Down Enter may have been sent to w1:p1. "
        "Check with agent_details before answering again."
    )


def test_a_prompt_to_a_blocked_agent_is_refused_with_what_to_do() -> None:
    error = BridgeError("Blocked.", status=409, code="agent_blocked")
    send_prompt = SendPrompt(_Fleet(_Host(_Bridge(error))))
    with pytest.raises(Refusal) as raised:
        asyncio.run(send_prompt.run("w1:p1", "hi", "owner"))
    assert str(raised.value) == "Blocked."
    with pytest.raises(Refusal) as raised:
        asyncio.run(send_prompt.run("w1:p1", "hi", "w2:p2"))
    assert str(raised.value) == (
        "Not sent: the agent is waiting for an approval; read it with read_output."
    )


def test_prompting_operations_keep_their_effects() -> None:
    assert SendPrompt.effect is Effect.ACTION
    assert EmergencyBroadcast.effect is Effect.ACTION
    assert WaitForAgent.effect is Effect.READ_ONLY
    assert AnswerAgent.effect is Effect.DESTRUCTIVE


def test_a_start_that_timed_out_is_unconfirmed_not_refused() -> None:
    timeout = BridgeTimeout("The agent host didn't answer in time.")
    start_agent = StartAgent(_Fleet(_Host(_Bridge(timeout))))
    outcome = asyncio.run(start_agent.run("webapp"))
    assert isinstance(outcome, Unconfirmed)
    assert outcome == (
        "The agent host didn't answer in time; the agent may still be starting. Check with "
        "list_agents before starting it again."
    )


def test_a_stop_that_timed_out_is_unconfirmed_not_refused() -> None:
    timeout = BridgeTimeout("The agent host didn't answer in time.")
    stop_agent = StopAgent(_Fleet(_Host(_Bridge(timeout))))
    outcome = asyncio.run(stop_agent.run("w1:p1"))
    assert isinstance(outcome, Unconfirmed)
    assert outcome == (
        "The agent host didn't answer in time; w1:p1 may still stop. Check with list_agents "
        "before stopping it again."
    )


def test_an_absolute_path_on_several_hosts_is_refused_with_which_to_name() -> None:
    class _TwoHosts(_Fleet):
        def all(self) -> list[_Host]:
            assert self.host is not None
            pc = _Host(self.host._bridge)
            pc.name = "pc"
            return [self.host, pc]

    two_hosts = _TwoHosts(_Host(_Bridge(Output(text="", truncated=False))))
    with pytest.raises(Refusal) as raised:
        asyncio.run(StartAgent(two_hosts).run("/srv/app"))
    assert str(raised.value) == "Say which host has /srv/app: hosts mac and pc."


def test_lifecycle_operations_keep_their_effects() -> None:
    assert StartAgent.effect is Effect.ACTION
    assert RenameAgent.effect is Effect.RENAME
    assert StopAgent.effect is Effect.STOP


def test_every_tool_is_an_operation() -> None:
    tools = [
        ListAgents,
        AgentDetails,
        ReadOutput,
        SendPrompt,
        EmergencyBroadcast,
        WaitForAgent,
        AnswerAgent,
        StartAgent,
        RenameAgent,
        StopAgent,
    ]
    assert all(issubclass(tool, Operation) for tool in tools)


def test_an_operation_without_a_name_effect_or_description_fails_to_load() -> None:
    with pytest.raises(TypeError, match="sets no tool name"):

        class NoName(Operation):
            effect = Effect.READ_ONLY

            async def run(self) -> Reply:
                """Described."""
                return Reply("")

    with pytest.raises(TypeError, match="sets no Effect"):

        class NoEffect(Operation):
            name = "no_effect"

            async def run(self) -> Reply:
                """Described."""
                return Reply("")

    with pytest.raises(TypeError, match="has no docstring"):

        class NoDescription(Operation):
            name = "no_description"
            effect = Effect.READ_ONLY

            async def run(self) -> Reply:
                return Reply("")


def test_an_operation_without_run_fails_to_load() -> None:
    with pytest.raises(TypeError, match="has no run"):

        class NoRun(Operation):
            name = "no_run"
            effect = Effect.READ_ONLY


def test_operations_import_nothing_from_mcp_or_tools() -> None:
    folder = Path(operations.__file__).parent
    for source in folder.glob("*.py"):
        found = re.findall(
            r"^(?:from|import) (?:mcp\b|mcp_gateway\.tools\b).*$",
            source.read_text(),
            flags=re.MULTILINE,
        )
        assert not found, f"{source.name}: {found}"
