"""The operations package on its own: run against a stand-in fleet, with no MCP in it."""

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from mcp_gateway import operations
from mcp_gateway.bridge import BridgeError, BridgeTimeout, Output
from mcp_gateway.fleet import API_VERSION, NoHosts
from mcp_gateway.operations import (
    AgentDetails,
    AnswerAgent,
    Effect,
    EmergencyBroadcast,
    ListAgents,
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
from mcp_gateway.tools.adapter import HINTS, READ_ONLY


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
        self.bridge = bridge


class _Fleet:
    """Just what the operations under test ask of a Fleet."""

    def __init__(self, host: _Host | None = None):
        self.host = host

    def all(self) -> list[_Host]:
        return [self.host] if self.host else []

    async def info(self, host: _Host) -> SimpleNamespace:
        return SimpleNamespace(api_version=API_VERSION)

    async def route(self, agent_id: str) -> tuple[_Host, str]:
        assert self.host is not None
        return self.host, agent_id

    def host_of(self, agent_id: str) -> tuple[_Host | None, str]:
        return self.host, agent_id

    def show(self, host: _Host | None, agent_id: str) -> str:
        return agent_id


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


def test_every_effect_has_its_hints() -> None:
    assert set(HINTS) == set(Effect)
    for operation in (ListAgents, AgentDetails, ReadOutput):
        assert operation.effect is Effect.READ_ONLY
    assert HINTS[Effect.READ_ONLY] is READ_ONLY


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
        registry = SimpleNamespace(names=lambda: ["mac", "pc"])

        def all(self) -> list[_Host]:
            return [self.host, self.host] if self.host else []

    two_hosts = _TwoHosts(_Host(_Bridge(Output(text="", truncated=False))))
    with pytest.raises(Refusal) as raised:
        asyncio.run(StartAgent(two_hosts).run("/srv/app"))
    assert str(raised.value) == "Say which host has /srv/app: hosts mac and pc."


def test_lifecycle_operations_keep_their_effects() -> None:
    assert StartAgent.effect is Effect.ACTION
    assert RenameAgent.effect is Effect.RENAME
    assert StopAgent.effect is Effect.STOP


def test_operations_import_nothing_from_mcp_or_tools() -> None:
    folder = Path(operations.__file__).parent
    for source in folder.glob("*.py"):
        found = re.findall(
            r"^(?:from|import) (?:mcp\b|mcp_gateway\.tools\b).*$",
            source.read_text(),
            flags=re.MULTILINE,
        )
        assert not found, f"{source.name}: {found}"
