"""The operations package on its own: each run on a real Fleet whose hosts are fake
agent-bridges, with no MCP in it."""

import re
from pathlib import Path

import httpx
import pytest

from fake_bridge import Hosts, agents, refusal, refused, result, run
from mcp_gateway import operations
from mcp_gateway.bridge import BridgeError, BridgeTimeout
from mcp_gateway.fleet import Fleet, NoHosts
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

LATE = httpx.ReadTimeout("read timed out")


def test_an_operation_runs_on_a_fleet_alone(fleet: Fleet, hosts: Hosts) -> None:
    hosts.route(
        "mac",
        "GET",
        "/agents/w1:p1/output",
        httpx.Response(200, json={"text": "Done.", "truncated": True}),
    )
    reply = run(ReadOutput(fleet).run("w1:p1", 5))
    assert isinstance(reply, Reply)
    assert reply == "(earlier output cut)\nDone."
    assert hosts.fakes["mac"].requests[-1].url.params["lines"] == "5"


def test_a_bridge_error_is_a_refusal_with_its_text(fleet: Fleet, hosts: Hosts) -> None:
    hosts.route(
        "mac",
        "GET",
        "/agents/w1:p1/output",
        refusal(404, "agent_not_found", "No agent w1:p1."),
    )
    with pytest.raises(Refusal) as raised:
        run(ReadOutput(fleet).run("w1:p1"))
    assert str(raised.value) == "No agent w1:p1."
    assert isinstance(raised.value.__cause__, BridgeError)


@pytest.mark.parametrize(
    "call",
    [
        lambda fleet: ListAgents(fleet).run(),
        lambda fleet: EmergencyBroadcast(fleet).run("hi", "owner"),
    ],
)
def test_asking_every_host_without_hosts_is_refused(hosts: Hosts, call) -> None:
    with pytest.raises(NoHosts):
        run(call(hosts.fleet()))


def test_list_agents_asks_each_host_on_the_real_fleet(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.add("pc")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    hosts.route("pc", "GET", "/agents", agents())
    assert run(ListAgents(fleet).run()) == (
        "1 agent on 2 hosts.\nmac, 1 agent:\nmac/w1:p1 · webapp · idle · webapp\nNo agents on pc."
    )


def test_emergency_broadcast_reaches_the_agents_on_the_real_fleet(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "GET", "/agents", agents("w1:p1", "w2:p1"))
    for agent_id in ("w1:p1", "w2:p1"):
        hosts.route("mac", "POST", f"/agents/{agent_id}/prompt", result("working"))
    reply = run(EmergencyBroadcast(fleet).run("stop now", "owner"))
    assert reply == "Sent to 2 agents."
    assert hosts.fakes["mac"].paths()[-2:] == [
        "/agents/w1:p1/prompt",
        "/agents/w2:p1/prompt",
    ]


async def _raise(error: Exception) -> None:
    raise error


async def _value() -> str:
    return "done"


def _act(fleet: Fleet, call, **kwargs):
    phrases = {"happened": "it may have", "check_with": "list_agents", "retry": "it"}
    return run(StopAgent(fleet)._act(call, **phrases, **kwargs))


def test_an_acting_call_that_timed_out_says_it_may_have_gone_through(
    fleet: Fleet,
) -> None:
    outcome = _act(fleet, _raise(BridgeTimeout("No answer in time.")))
    assert isinstance(outcome, Unconfirmed)
    assert (
        outcome
        == "No answer in time; it may have. Check with list_agents before it again."
    )


def test_an_acting_call_answered_passes_its_answer_through(fleet: Fleet) -> None:
    assert _act(fleet, _value()) == "done"


def test_an_acting_call_refused_is_a_refusal_with_its_text(fleet: Fleet) -> None:
    with pytest.raises(Refusal) as raised:
        _act(fleet, _raise(BridgeError("No such agent.", status=404)))
    assert str(raised.value) == "No such agent."
    with pytest.raises(Refusal) as raised:
        _act(
            fleet,
            _raise(BridgeError("No.", status=409)),
            refusal=lambda _: "Said otherwise.",
        )
    assert str(raised.value) == "Said otherwise."


def test_a_prompt_that_timed_out_is_unconfirmed_not_refused(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", LATE)
    outcome = run(SendPrompt(fleet).run("w1:p1", "hi", "owner"))
    assert isinstance(outcome, Unconfirmed)
    assert outcome == (
        "The agent host didn't answer in time; the prompt may have been sent. Check with "
        "wait_for_agent before sending it again."
    )


def test_keys_that_timed_out_are_unconfirmed_not_refused(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/keys", LATE)
    outcome = run(AnswerAgent(fleet).run("w1:p1", ["Down", "Enter"]))
    assert isinstance(outcome, Unconfirmed)
    assert outcome == (
        "The agent host didn't answer in time; Down Enter may have been sent to w1:p1. "
        "Check with agent_details before answering again."
    )


def test_a_prompt_to_a_blocked_agent_is_refused_with_what_to_do(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        refusal(409, "agent_blocked", "Blocked."),
    )
    assert refused(SendPrompt(fleet).run("w1:p1", "hi", "owner")) == "Blocked."
    assert refused(SendPrompt(fleet).run("w1:p1", "hi", "w2:p2")) == (
        "Not sent: the agent is waiting for an approval; read it with read_output."
    )


def test_prompting_operations_keep_their_effects() -> None:
    assert SendPrompt.effect is Effect.ACTION
    assert EmergencyBroadcast.effect is Effect.ACTION
    assert WaitForAgent.effect is Effect.READ_ONLY
    assert AnswerAgent.effect is Effect.DESTRUCTIVE


def test_a_start_that_timed_out_is_unconfirmed_not_refused(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "POST", "/agents", LATE)
    outcome = run(StartAgent(fleet).run("webapp"))
    assert isinstance(outcome, Unconfirmed)
    assert outcome == (
        "The agent host didn't answer in time; the agent may still be starting. Check with "
        "list_agents before starting it again."
    )


def test_a_stop_that_timed_out_is_unconfirmed_not_refused(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "DELETE", "/agents/w1:p1", LATE)
    outcome = run(StopAgent(fleet).run("w1:p1"))
    assert isinstance(outcome, Unconfirmed)
    assert outcome == (
        "The agent host didn't answer in time; w1:p1 may still stop. Check with list_agents "
        "before stopping it again."
    )


def test_an_absolute_path_on_several_hosts_is_refused_with_which_to_name(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.add("pc")
    assert refused(StartAgent(fleet).run("/srv/app")) == (
        "Say which host has /srv/app: hosts mac and pc."
    )
    assert hosts.fakes["mac"].requests == hosts.fakes["pc"].requests == []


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
