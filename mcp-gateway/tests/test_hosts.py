"""Several agent hosts: list_agents, agent ids, prompts from agents, start_agent,
emergency_broadcast and odd answers, run on a real Fleet over fake agent-bridges; and,
through the whole gateway, argument checks, versions at startup and the registry changing
while it runs."""

import asyncio
import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from fake_bridge import (
    AGENT,
    TOKEN,
    Hosts,
    agents,
    info,
    refusal,
    refused,
    result,
    run,
    url,
)
from gateway_client import (
    CLOUDFLARED,
    HOST,
    SETTINGS,
    call_tool,
    gateway,
    rpc,
    tools,
)
from mcp_gateway.app import create_app
from mcp_gateway.bridge import AgentBridge, BridgeError
from mcp_gateway.fleet import Fleet
from mcp_gateway.infra import time_budget
from mcp_gateway.infra.time_budget import MAX_WAIT_SECONDS, WAIT_MARGIN_S
from mcp_gateway.operations import (
    AgentDetails,
    EmergencyBroadcast,
    ListAgents,
    SendPrompt,
    StartAgent,
    StopAgent,
    WaitForAgent,
)
from mcp_gateway.state.registry import Registry

UNREACHABLE = (
    "The agent host is not reachable (ConnectError). It may be asleep or offline."
)


@pytest.fixture
def fleet_of(hosts: Hosts) -> Iterator[Callable[..., Fleet]]:
    """A real Fleet over `hosts` once the hosts named are listed, in order."""
    fleets: list[Fleet] = []

    def fleet_of(*names: str) -> Fleet:
        hosts.add(*names)
        fleets.append(hosts.fleet())
        return fleets[-1]

    yield fleet_of
    for fleet in fleets:
        run(fleet.aclose())


async def too_slow(request: httpx.Request) -> httpx.Response:
    await asyncio.sleep(5)
    return httpx.Response(200, json=[])


# --- list_agents ----------------------------------------------------------------------


def test_list_agents_groups_by_host_and_names_the_ones_that_failed(
    fleet_of, hosts: Hosts, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(time_budget, "LIST_TIMEOUT_S", 0.5)
    fleet = fleet_of("mac", "linux", "pc", "slow", "down", "broken")
    hosts.route("mac", "GET", "/agents", agents("w1:p1", "w2:p1"))
    hosts.route("linux", "GET", "/agents", agents("w1:p1"))
    hosts.route("pc", "GET", "/agents", agents())
    hosts.route("slow", "GET", "/agents", too_slow)
    hosts.fakes["down"].down = True
    hosts.route(
        "broken",
        "GET",
        "/agents",
        httpx.Response(500, json={"detail": "herdr crashed"}),
    )
    assert run(ListAgents(fleet).run()) == (
        "3 agents on 6 hosts.\n"
        "mac, 2 agents:\n"
        "mac/w1:p1 · webapp · idle · webapp\n"
        "mac/w2:p1 · webapp · idle · webapp\n"
        "linux, 1 agent:\n"
        "linux/w1:p1 · webapp · idle · webapp\n"
        "No agents on pc.\n"
        "slow didn't answer: It didn't answer within 0.5 s.\n"
        f"down didn't answer: {UNREACHABLE}\n"
        "broken didn't answer: herdr crashed"
    )


def test_list_agents_on_one_host_asks_only_it(fleet_of, hosts: Hosts) -> None:
    fleet = fleet_of("mac", "linux")
    hosts.route("linux", "GET", "/agents", agents("w1:p1"))
    assert run(ListAgents(fleet).run(host="linux")) == (
        "1 agent on linux:\nlinux/w1:p1 · webapp · idle · webapp"
    )
    assert hosts.fakes["mac"].paths() == []


def test_list_agents_on_one_host_that_is_down_fails(
    fleet_of, hosts: Hosts, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Named by the user: waited for past the several-host limit, and an error if it's down.
    monkeypatch.setattr(time_budget, "LIST_TIMEOUT_S", 0.1)

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.3)
        return agents("w1:p1")

    fleet = fleet_of("mac", "linux")
    hosts.route("linux", "GET", "/agents", slow)
    assert run(ListAgents(fleet).run(host="linux")) == (
        "1 agent on linux:\nlinux/w1:p1 · webapp · idle · webapp"
    )
    hosts.fakes["linux"].down = True
    assert refused(ListAgents(fleet).run(host="linux")) == UNREACHABLE


def test_list_agents_on_a_host_with_none_names_it(fleet_of, hosts: Hosts) -> None:
    # Not "No agents are running.": the other hosts weren't asked.
    fleet = fleet_of("mac", "linux")
    hosts.route("linux", "GET", "/agents", agents())
    says(hosts, "linux", info("linux", platform="linux"))
    assert run(ListAgents(fleet).run(host="linux")) == "No agents on linux."
    assert (
        run(ListAgents(fleet).run(platform="linux", project="webapp"))
        == "No agents in webapp on linux."
    )


def test_list_agents_on_an_unknown_host_names_the_hosts(fleet_of) -> None:
    fleet = fleet_of("mac", "linux")
    assert refused(ListAgents(fleet).run(host="pc")) == (
        "No host named pc; hosts: mac, linux."
    )


def never_answered(hosts: Hosts, name: str) -> None:
    """The host recorded as never having answered /info."""
    hosts.registry.update_info(hosts.bridge_id(name), None)


def says(hosts: Hosts, name: str, answer: dict) -> None:
    """The host recorded as having said `answer` about itself, and saying it again."""
    hosts.registry.update_info(hosts.bridge_id(name), answer)
    hosts.route(name, "GET", "/info", httpx.Response(200, json=answer))


def test_list_agents_by_platform_asks_only_hosts_that_run_it(
    fleet_of, hosts: Hosts
) -> None:
    fleet = fleet_of("mac", "linux", "box")
    for name in ("linux", "box"):
        says(hosts, name, info(name, platform="linux"))
    hosts.route("linux", "GET", "/agents", agents("w1:p1"))
    hosts.route("box", "GET", "/agents", agents())
    assert run(ListAgents(fleet).run(platform="linux")) == (
        "1 agent on 2 hosts.\n"
        "linux, 1 agent:\n"
        "linux/w1:p1 · webapp · idle · webapp\n"
        "No agents on box."
    )
    assert hosts.fakes["mac"].paths() == []


def test_list_agents_by_platform_with_only_a_down_host_left_doesnt_fail(
    fleet_of, hosts: Hosts
) -> None:
    # Two were asked; the one that may run it is down, which never fails the call.
    # The other never answered before either; now it says it runs macOS, so it is left out.
    fleet = fleet_of("mac", "pc")
    never_answered(hosts, "mac")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    never_answered(hosts, "pc")
    hosts.fakes["pc"].down = True
    assert run(ListAgents(fleet).run(platform="linux")) == (
        f"0 agents on 1 host.\npc didn't answer: {UNREACHABLE}"
    )


def test_list_agents_by_platform_names_the_one_host_left_when_it_is_down(
    fleet_of, hosts: Hosts, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Not named by the user: it's waited for as among several, and named as down.
    monkeypatch.setattr(time_budget, "LIST_TIMEOUT_S", 0.5)
    fleet = fleet_of("mac", "linux")
    says(hosts, "linux", info("linux", platform="linux"))
    hosts.route("linux", "GET", "/info", too_slow)
    assert run(ListAgents(fleet).run(platform="linux")) == (
        "0 agents on 1 host.\nlinux didn't answer: It didn't answer within 0.5 s."
    )


def test_list_agents_by_platform_on_a_host_that_never_answered(
    fleet_of, hosts: Hosts
) -> None:
    # Asked, and left out by its answer.
    fleet = fleet_of("mac", "box")
    never_answered(hosts, "box")
    hosts.route("box", "GET", "/agents", agents("w1:p1"))
    assert (
        run(ListAgents(fleet).run(host="box", platform="linux"))
        == "box doesn't run Linux."
    )
    assert "/agents" in hosts.fakes["box"].paths()


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        ("linux", "1 agent on box:\nbox/w1:p1 · webapp · idle · webapp"),
        ("macos", "No agents on mac."),
    ],
)
def test_list_agents_by_platform_goes_by_what_a_host_says_when_asked(
    fleet_of, hosts: Hosts, platform: str, expected: str
) -> None:
    # Never answered before: asked, then kept or left out by its answer.
    fleet = fleet_of("mac", "box")
    never_answered(hosts, "box")
    hosts.route("mac", "GET", "/agents", agents())
    hosts.route(
        "box", "GET", "/info", httpx.Response(200, json=info("box", platform="linux"))
    )
    hosts.route("box", "GET", "/agents", agents("w1:p1"))
    assert run(ListAgents(fleet).run(platform=platform)) == expected
    assert "/agents" in hosts.fakes["box"].paths()


def test_list_agents_by_platform_no_host_runs(fleet: Fleet) -> None:
    assert run(ListAgents(fleet).run(platform="windows")) == (
        "No agent host runs Windows."
    )


def test_list_agents_on_a_host_that_doesnt_run_the_platform(
    fleet_of, hosts: Hosts
) -> None:
    fleet = fleet_of("mac", "linux")
    says(hosts, "linux", info("linux", platform="linux"))
    assert (
        run(ListAgents(fleet).run(host="mac", platform="linux"))
        == "mac doesn't run Linux."
    )


def test_list_agents_by_platform_names_a_host_that_never_said_and_is_down(
    fleet_of, hosts: Hosts
) -> None:
    # It may run the platform, so it isn't left out silently.
    fleet = fleet_of("mac", "pc")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    never_answered(hosts, "pc")
    hosts.fakes["pc"].down = True
    assert run(ListAgents(fleet).run(platform="macos")) == (
        "1 agent on 2 hosts.\nmac, 1 agent:\nmac/w1:p1 · webapp · idle · webapp\n"
        f"pc didn't answer: {UNREACHABLE}"
    )


def test_list_agents_by_account_on_several_hosts_says_why_some_cant_have_it(
    fleet_of, hosts: Hosts
) -> None:
    fleet = fleet_of("mac", "linux", "pc")
    says(hosts, "mac", info("mac", accounts=["work"]))
    says(hosts, "linux", info("linux", accounts=["work"]))
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    hosts.route("linux", "GET", "/agents", agents("w1:p1", account="work"))
    hosts.route("pc", "GET", "/agents", agents("w1:p1", account=None))
    assert run(ListAgents(fleet).run(account="work")) == (
        "1 agent on the work account on 3 hosts.\n"
        "linux, 1 agent:\n"
        "linux/w1:p1 · webapp · idle · webapp · work account\n"
        "No agents on the work account on mac and pc.\n"
        "mac has 1 agent not known to be on any account.\n"
        "pc has no work account."
    )


def test_list_agents_by_project_on_several_hosts(fleet_of, hosts: Hosts) -> None:
    fleet = fleet_of("mac", "linux")
    hosts.route(
        "mac",
        "GET",
        "/agents",
        httpx.Response(200, json=[AGENT, {**AGENT, "id": "w2:p1", "project": "notes"}]),
    )
    hosts.route("linux", "GET", "/agents", agents("w1:p1", project="notes"))
    assert run(ListAgents(fleet).run(project="webapp")) == (
        "1 agent in webapp on 2 hosts.\n"
        "mac, 1 agent:\n"
        "mac/w1:p1 · webapp · idle · webapp\n"
        "No agents in webapp on linux."
    )


@pytest.mark.parametrize(
    ("api_version", "says"),
    [
        (1, "old needs an update: its agent-bridge is too old for this gateway."),
        (
            3,
            "old needs an update: its agent-bridge is newer than this gateway, so update the gateway.",
        ),
    ],
)
def test_list_agents_names_a_host_out_of_range_and_doesnt_call_it(
    fleet_of, hosts: Hosts, api_version: int, says: str
) -> None:
    fleet = fleet_of("mac", "old")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    hosts.route(
        "old", "GET", "/info", httpx.Response(200, json=info("old", api_version))
    )
    assert run(ListAgents(fleet).run()).endswith(f"\n{says}")
    assert hosts.fakes["old"].paths() == ["/info"]


def test_list_agents_with_one_host_out_of_range_says_it_needs_an_update(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "GET", "/info", httpx.Response(200, json=info("mac", 3)))
    assert refused(ListAgents(fleet).run()) == (
        "mac needs an update: its agent-bridge is newer than this gateway, so update the gateway."
    )
    assert hosts.fakes["mac"].paths() == ["/info"]


def test_list_agents_with_one_host_waits_past_the_several_host_limit(
    fleet: Fleet, hosts: Hosts, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nothing else to list, so it waits as long as before there were several hosts.
    monkeypatch.setattr(time_budget, "LIST_TIMEOUT_S", 0.1)

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.3)
        return agents("w1:p1")

    hosts.route("mac", "GET", "/agents", slow)
    assert run(ListAgents(fleet).run()) == "1 agent:\nw1:p1 · webapp · idle · webapp"


def test_list_agents_names_a_host_without_info_and_doesnt_call_it(
    fleet_of, hosts: Hosts
) -> None:
    fleet = fleet_of("mac", "old")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    hosts.route(
        "old", "GET", "/info", httpx.Response(404, json={"detail": "Not Found"})
    )
    assert run(ListAgents(fleet).run()).endswith(
        "\nold didn't answer: The agent host has no /info: update its agent-bridge."
    )
    assert hosts.fakes["old"].paths() == ["/info"]


def test_list_agents_with_no_hosts_says_how_to_add_one(fleet_of) -> None:
    assert refused(ListAgents(fleet_of()).run()) == (
        "No agent hosts are set up. Add one on the gateway host with "
        "`sudo mcp-gateway bridges add <url>`."
    )


# --- Agent ids ------------------------------------------------------------------------


def test_a_qualified_id_reaches_its_host_with_the_bare_id(
    fleet_of, hosts: Hosts
) -> None:
    fleet = fleet_of("mac", "linux")
    hosts.route(
        "linux",
        "GET",
        "/agents/w1:p1",
        httpx.Response(200, json={**AGENT, "context": None}),
    )
    assert run(AgentDetails(fleet).run("linux/w1:p1")) == (
        "linux/w1:p1 · webapp · idle · webapp\n  context unknown"
    )
    assert hosts.fakes["mac"].paths() == []


def test_a_bare_id_needs_its_host_when_there_are_several(
    fleet_of, hosts: Hosts
) -> None:
    fleet = fleet_of("mac", "linux")
    assert refused(StopAgent(fleet).run("w1:p1")) == (
        'Several hosts are set up; give the agent id with its host, like "mac/w1:p1". Hosts: mac, linux.'
    )
    assert hosts.fakes["mac"].paths() == hosts.fakes["linux"].paths() == []


def test_an_unknown_host_lists_the_hosts(fleet_of) -> None:
    fleet = fleet_of("mac", "linux")
    assert refused(StopAgent(fleet).run("pi/w1:p1")) == (
        "No host named pi; hosts: mac, linux."
    )


def test_with_one_host_bare_and_qualified_ids_both_work(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "DELETE", "/agents/w1:p1", httpx.Response(204))
    assert run(StopAgent(fleet).run("w1:p1")) == "Stopped w1:p1."
    assert run(StopAgent(fleet).run("mac/w1:p1")) == "Stopped mac/w1:p1."
    assert hosts.fakes["mac"].paths() == ["/agents/w1:p1", "/agents/w1:p1"]


@pytest.mark.parametrize(
    "agent_id", ["Mac/w1:p1", "mac/linux/w1:p1", "/w1:p1", "mac/", "1mac/w1:p1"]
)
def test_refuses_ids_with_a_malformed_host(hosts: Hosts, agent_id: str) -> None:
    hosts.add("mac", "linux")
    with gateway(hosts) as client:
        is_error, text = call_tool(client, "stop_agent", agent_id=agent_id)
    assert is_error and text.endswith(
        'agent_id must be an id from list_agents, like "w1:p1".'
    )


def test_replies_qualify_the_agent_id(fleet_of, hosts: Hosts) -> None:
    fleet = fleet_of("mac", "linux")
    hosts.route(
        "linux", "POST", "/agents/w1:p1/wait", result("idle", "done", delivery="waited")
    )
    assert "\nlinux/w1:p1 · webapp · idle · webapp\n" in run(
        WaitForAgent(fleet).run("linux/w1:p1")
    )


def test_a_host_out_of_range_is_refused_unless_it_was_updated(
    fleet_of, hosts: Hosts
) -> None:
    fleet = fleet_of("mac", "old")
    hosts.route("old", "GET", "/info", httpx.Response(200, json=info("old", 1)))
    run(ListAgents(fleet).run())
    assert refused(StopAgent(fleet).run("old/w1:p1")) == (
        "old needs an update: its agent-bridge is too old for this gateway."
    )
    # Updated since: asked again before refusing.
    hosts.route("old", "GET", "/info", httpx.Response(200, json=info("old")))
    hosts.route("old", "DELETE", "/agents/w1:p1", httpx.Response(204))
    assert run(StopAgent(fleet).run("old/w1:p1")) == "Stopped old/w1:p1."


def test_a_host_without_info_is_refused_as_needing_an_update(
    fleet_of, hosts: Hosts
) -> None:
    # Recorded at API 1 by an older gateway: asked again, and its 404 refuses it.
    fleet = fleet_of("mac", "old")
    hosts.registry.update_info(hosts.bridge_id("old"), {"api_version": 1})
    hosts.route(
        "old", "GET", "/info", httpx.Response(404, json={"detail": "Not Found"})
    )
    assert refused(StopAgent(fleet).run("old/w1:p1")) == (
        "The agent host has no /info: update its agent-bridge."
    )
    assert hosts.fakes["old"].paths() == ["/info"]


def test_an_outdated_host_that_is_down_says_so(fleet_of, hosts: Hosts) -> None:
    fleet = fleet_of("mac", "old")
    hosts.route("old", "GET", "/info", httpx.Response(200, json=info("old", 1)))
    run(ListAgents(fleet).run())
    hosts.fakes["old"].down = True
    assert refused(StopAgent(fleet).run("old/w1:p1")) == UNREACHABLE


# --- Prompts from agents --------------------------------------------------------------


APPROVAL = {
    "question": "Bash command\ncurl -sI https://example.com\nDo you want to proceed?",
    "options": [{"key": "1", "label": "Yes"}, {"key": "2", "label": "No"}],
}
BLOCKED_MESSAGE = (
    "The agent is waiting for an answer to a question, so the prompt was not sent. Read the "
    "question with read_output and answer it with answer_agent first."
)


def blocked(approval: dict | None = APPROVAL) -> httpx.Response:
    error = {"code": "agent_blocked", "message": BLOCKED_MESSAGE}
    return httpx.Response(
        409, json={"error": {**error, "approval": approval} if approval else error}
    )


def handed_over(delivery: str, status: str = "working", **changes) -> httpx.Response:
    """A prompt answer for an agent's prompt: handed over, not waited for."""
    return result(status, delivery=delivery, **changes)


def prompt_bodies(hosts: Hosts, name: str) -> list[dict]:
    return [
        json.loads(r.content)
        for r in hosts.fakes[name].requests
        if r.url.path.endswith("/prompt")
    ]


def test_an_agents_prompt_to_a_busy_agent_is_queued(fleet_of, hosts: Hosts) -> None:
    fleet = fleet_of("mac", "linux")
    hosts.route("linux", "POST", "/agents/w1:p1/prompt", handed_over("queued"))
    text = run(SendPrompt(fleet).run("linux/w1:p1", "status?", "mac/w2:p1"))
    assert text.startswith(
        "Queued: the agent is busy and takes the message in at its next step."
    )
    assert "\nlinux/w1:p1 · webapp · working · webapp" in text
    assert prompt_bodies(hosts, "linux") == [
        {"text": "status?", "timeout_s": 20, "lines": 20, "sender": "mac/w2:p1"}
    ]


def test_an_agents_prompt_to_an_idle_agent_is_not_waited_for(
    fleet_of, hosts: Hosts
) -> None:
    fleet = fleet_of("mac", "linux")
    hosts.route("linux", "POST", "/agents/w1:p1/prompt", handed_over("sent", "idle"))
    text = run(SendPrompt(fleet).run("linux/w1:p1", "go", "mac/w2:p1"))
    assert text.startswith("Sent: the agent was idle and is starting on it.")
    assert "wait_for_agent" in text


def test_an_agents_prompt_not_seen_to_start_says_not_to_send_it_again(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        handed_over("sent", "idle", unconfirmed=True),
    )
    text = run(SendPrompt(fleet).run("w1:p1", "go", "w2:p1"))
    assert text.startswith(
        "Typed, but the agent hasn't started on it yet. Don't send it again: see whether "
        "it arrived with read_output terminal=true, or check later with wait_for_agent."
    )


def test_an_agents_prompt_that_leads_to_an_approval_says_so(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", handed_over("sent", "blocked"))
    text = run(SendPrompt(fleet).run("w1:p1", "go", "w2:p1"))
    assert text.startswith(
        "Sent, and the agent now waits for an approval: read it with read_output."
    )
    assert "skill" not in text


def test_an_agents_prompt_that_leads_to_an_approval_says_what_it_asks(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        handed_over("sent", "blocked", approval=APPROVAL),
    )
    text = run(SendPrompt(fleet).run("w1:p1", "go", "w2:p1"))
    assert text.startswith(
        "Sent, and the agent now waits for an approval.\nBash command\ncurl -sI https://example.com\n"
        "Do you want to proceed?\n1. Yes\n2. No"
    )
    assert "skill" not in text and "read_output" not in text


def test_the_owners_prompt_is_sent_without_a_sender(fleet_of, hosts: Hosts) -> None:
    fleet = fleet_of("mac", "linux")
    hosts.route("linux", "POST", "/agents/w1:p1/prompt", result("idle", "OK"))
    assert run(SendPrompt(fleet).run("linux/w1:p1", "hi", "owner")).startswith(
        "Agent is idle."
    )
    assert prompt_bodies(hosts, "linux") == [
        {"text": "hi", "timeout_s": 20, "lines": 20}
    ]


def test_a_sender_on_an_unknown_host_lists_the_hosts(fleet_of, hosts: Hosts) -> None:
    fleet = fleet_of("mac", "linux")
    assert refused(SendPrompt(fleet).run("linux/w1:p1", "hi", "pi/w2:p1")) == (
        "No host named pi; hosts: mac, linux."
    )
    assert prompt_bodies(hosts, "linux") == []


def test_a_bare_sender_needs_its_host_when_there_are_several(
    fleet_of, hosts: Hosts
) -> None:
    fleet = fleet_of("mac", "linux")
    assert refused(SendPrompt(fleet).run("linux/w1:p1", "hi", "w2:p1")) == (
        'Several hosts are set up; give the agent id with its host, like "mac/w2:p1". Hosts: mac, linux.'
    )
    assert prompt_bodies(hosts, "linux") == []


def test_with_one_host_a_sender_is_passed_on_as_shown(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", handed_over("queued"))
    run(SendPrompt(fleet).run("w1:p1", "hi", "mac/w2:p1"))
    assert prompt_bodies(hosts, "mac")[0]["sender"] == "w2:p1"


@pytest.mark.parametrize(
    "sender", ["", "me", "Owner", "w2", "Mac/w2:p1", "mac/w2:p1/x"]
)
def test_a_malformed_sender_is_refused(hosts: Hosts, sender: str) -> None:
    hosts.add("mac")
    with gateway(hosts) as client:
        is_error, text = call_tool(
            client, "send_prompt", agent_id="w1:p1", text="hi", sender=sender
        )
    assert is_error and text.endswith(
        'sender must be "owner" or your own agent id, like "mac/w1:p1".'
    )
    assert prompt_bodies(hosts, "mac") == []


def test_send_prompt_needs_a_sender(hosts: Hosts) -> None:
    hosts.add("mac")
    with gateway(hosts) as client:
        is_error, text = call_tool(client, "send_prompt", agent_id="w1:p1", text="hi")
    assert is_error and text.endswith("sender is missing.")


def test_the_owners_busy_agent_says_nothing_about_the_bridge(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        refusal(409, "agent_busy", "The agent is still working on an earlier request."),
    )
    text = refused(SendPrompt(fleet).run("w1:p1", "hi", "owner"))
    assert text == "The agent is still working on an earlier request."
    assert "update" not in text


def test_an_agents_prompt_gets_the_longest_wait_whatever_it_asks(
    fleet: Fleet, hosts: Hosts
) -> None:
    # Not waited for, but the bridge may take a while: behind another sender's prompt, and
    # until the agent starts on it.
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", handed_over("queued"))
    run(SendPrompt(fleet).run("w1:p1", "hi", "w2:p1", wait_seconds=5))
    assert prompt_bodies(hosts, "mac")[0]["timeout_s"] == MAX_WAIT_SECONDS


def test_send_prompt_tells_agents_how_to_name_themselves(hosts: Hosts) -> None:
    hosts.add("mac")
    with gateway(hosts) as client:
        sender = tools(client)["send_prompt"]["inputSchema"]["properties"]["sender"]
    assert "owner" in sender["description"] and "HERDR_PANE_ID" in sender["description"]
    # With one host, list_agents shows no host name to copy; a bare id is taken then.
    assert "$HERDR_PANE_ID alone" in sender["description"]


def test_with_one_host_a_bare_sender_is_taken(fleet: Fleet, hosts: Hosts) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", handed_over("queued"))
    assert run(SendPrompt(fleet).run("w1:p1", "hi", "w2:p1")).startswith("Queued:")
    assert prompt_bodies(hosts, "mac")[0]["sender"] == "w2:p1"


# --- start_agent ----------------------------------------------------------------------


def started(name: str = "webapp") -> httpx.Response:
    return httpx.Response(
        201, json={**AGENT, "id": "w9:p1", "name": name, "remote_control": "on"}
    )


def project(cwd: str | None) -> httpx.Response:
    if cwd is None:
        return refusal(404, "project_not_found", "no")
    return httpx.Response(200, json={"cwd": cwd})


def test_start_agent_starts_on_the_one_host_that_has_the_project(
    fleet_of, hosts: Hosts
) -> None:
    fleet = fleet_of("mac", "linux", "down")
    hosts.route("mac", "GET", "/projects/webapp", project(None))
    hosts.route("linux", "GET", "/projects/webapp", project("/home/me/webapp"))
    hosts.route("linux", "POST", "/agents", started())
    hosts.fakes["down"].down = True
    # Starts on the one host found, and says which it couldn't ask: it may have webapp too.
    assert run(StartAgent(fleet).run("webapp")) == (
        "Started linux/w9:p1 · webapp · idle · webapp\nCouldn't ask down, which may have webapp too."
    )
    assert "/agents" not in hosts.fakes["mac"].paths()


def test_start_agent_asks_which_host_when_several_have_the_project(
    fleet_of, hosts: Hosts
) -> None:
    fleet = fleet_of("mac", "linux", "pc")
    for name in ("mac", "linux", "pc"):
        hosts.route(name, "GET", "/projects/webapp", project("/somewhere/webapp"))
    assert run(StartAgent(fleet).run("webapp")) == (
        "webapp is on mac, linux and pc; which one? Start it again with that host."
    )
    assert not any(
        "/agents" in hosts.fakes[name].paths() for name in ("mac", "linux", "pc")
    )


def test_start_agent_says_when_no_host_has_the_project(fleet_of, hosts: Hosts) -> None:
    fleet = fleet_of("mac", "linux", "down")
    hosts.route("mac", "GET", "/projects/webapp", project(None))
    hosts.route("linux", "GET", "/projects/webapp", project(None))
    hosts.fakes["down"].down = True
    assert refused(StartAgent(fleet).run("webapp")) == (
        "No host has a folder webapp. Couldn't ask down."
    )


@pytest.mark.parametrize("api_version", [1, 3])
def test_start_agent_refuses_a_host_out_of_range(
    fleet_of, hosts: Hosts, api_version: int
) -> None:
    fleet = fleet_of("mac", "old")
    hosts.route(
        "old", "GET", "/info", httpx.Response(200, json=info("old", api_version))
    )
    assert refused(StartAgent(fleet).run("webapp", host="old")).startswith(
        "old needs an update"
    )
    assert hosts.fakes["old"].paths() == ["/info"]


def test_start_agent_names_the_hosts_it_couldnt_ask_for_the_project(
    fleet_of, hosts: Hosts
) -> None:
    # One needs an update; one has no /info.
    fleet = fleet_of("mac", "new", "old")
    hosts.route("mac", "GET", "/projects/webapp", project(None))
    hosts.route("new", "GET", "/info", httpx.Response(200, json=info("new", 3)))
    hosts.route(
        "old", "GET", "/info", httpx.Response(404, json={"detail": "Not Found"})
    )
    assert refused(StartAgent(fleet).run("webapp")) == (
        "No host has a folder webapp. Couldn't ask new and old."
    )
    assert hosts.fakes["new"].paths() == hosts.fakes["old"].paths() == ["/info"]


def test_start_agent_on_a_named_host_asks_no_other(fleet_of, hosts: Hosts) -> None:
    fleet = fleet_of("mac", "linux")
    hosts.route("mac", "POST", "/agents", started())
    assert run(StartAgent(fleet).run("webapp", host="mac")) == (
        "Started mac/w9:p1 · webapp · idle · webapp"
    )
    assert hosts.fakes["linux"].paths() == []
    assert refused(StartAgent(fleet).run("webapp", host="pi")) == (
        "No host named pi; hosts: mac, linux."
    )


@pytest.mark.parametrize(
    "path", ["/srv/webapp", "C:\\work\\webapp", "\\\\server\\share\\webapp"]
)
def test_an_absolute_path_needs_a_host_when_there_are_several(
    fleet_of, hosts: Hosts, path: str
) -> None:
    fleet = fleet_of("mac", "linux")
    assert refused(StartAgent(fleet).run(path)) == (
        f"Say which host has {path}: hosts mac and linux."
    )
    hosts.route("linux", "POST", "/agents", started())
    assert run(StartAgent(fleet).run(path, host="linux")).startswith(
        "Started linux/w9:p1"
    )


def test_an_absolute_path_needs_no_host_when_there_is_one(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "POST", "/agents", started())
    assert run(StartAgent(fleet).run("/srv/webapp")) == (
        "Started w9:p1 · webapp · idle · webapp"
    )


def test_project_names_are_sent_as_one_path_segment(fleet_of, hosts: Hosts) -> None:
    fleet = fleet_of("mac", "linux")
    hosts.route("mac", "GET", "/projects/a/b", project(None))
    hosts.route("linux", "GET", "/projects/a/b", project(None))
    refused(StartAgent(fleet).run("a/b"))
    (request,) = [
        r for r in hosts.fakes["mac"].requests if r.url.path.startswith("/projects")
    ]
    assert request.url.raw_path == b"/projects/a%2Fb"


# --- The registry while the gateway runs ----------------------------------------------


def test_takes_in_hosts_added_renamed_and_removed_while_running(hosts: Hosts) -> None:
    hosts.add("mac")
    hosts.route("mac", "DELETE", "/agents/w1:p1", httpx.Response(204))
    hosts.route("linux", "DELETE", "/agents/w1:p1", httpx.Response(204))
    with gateway(hosts) as client:
        cli = Registry(hosts.registry.path)
        cli.add("linux", url("linux"), TOKEN, info("linux"))
        assert call_tool(client, "stop_agent", agent_id="linux/w1:p1") == (
            False,
            "Stopped linux/w1:p1.",
        )
        cli.rename(cli.id_of("linux"), "box")
        assert call_tool(client, "stop_agent", agent_id="box/w1:p1") == (
            False,
            "Stopped box/w1:p1.",
        )
        # A rename keeps its client; only a new URL or token makes a new one.
        assert hosts.connected == [url("mac"), url("linux")]
        cli.remove(cli.id_of("box"))
        assert call_tool(client, "stop_agent", agent_id="w1:p1") == (
            False,
            "Stopped w1:p1.",
        )


def test_the_instructions_name_the_hosts(hosts: Hosts) -> None:
    hosts.add("mac")
    initialize = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"},
    }
    cli = Registry(hosts.registry.path)

    with gateway(hosts) as client:

        def instructions() -> str:
            return rpc(client, "initialize", initialize).json()["result"][
                "instructions"
            ]

        assert instructions().endswith("Agent hosts: mac.\n")
        cli.remove(cli.id_of("mac"))
        assert instructions().endswith("No agent hosts are set up yet.\n")
        cli.add("mac", url("mac"), TOKEN, info("mac"))
        cli.add("linux", url("linux"), TOKEN, info("linux"))
        assert instructions().endswith("Agent hosts: mac, linux.\n")


def eventually(condition, seconds: float = 5) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


def test_the_gateway_asks_every_host_about_itself_at_startup(
    tmp_path: Path, hosts: Hosts, caplog: pytest.LogCaptureFixture
) -> None:
    # E.g. after an upgrade, `bridges list` shows each host's version without a tool call.
    def bridge_version(name: str) -> str:
        return next(
            b["info"]["bridge_version"] for b in saved(tmp_path) if b["name"] == name
        )

    hosts.add("mac", "linux", "windows")
    hosts.route(
        "mac",
        "GET",
        "/info",
        httpx.Response(200, json=info("mac", bridge_version="0.2.0")),
    )
    hosts.route(
        "windows",
        "GET",
        "/info",
        httpx.Response(200, json=info("windows", bridge_version="0.2.0")),
    )
    hosts.fakes["linux"].down = True
    with caplog.at_level(logging.WARNING), gateway(hosts, check_hosts=True) as client:
        assert eventually(
            lambda: bridge_version("mac") == bridge_version("windows") == "0.2.0"
        )
        # One host down doesn't stop the gateway either.
        hosts.route("mac", "GET", "/agents", agents("w1:p1"))
        assert call_tool(client, "list_agents", host="mac")[0] is False
        assert eventually(
            lambda: "linux didn't answer at the gateway's start" in caplog.text
        )
    assert bridge_version("linux") == "0.1.0"


def test_a_shutdown_stops_the_startup_check_of_a_host_that_hangs(
    tmp_path: Path,
) -> None:
    Registry(tmp_path / "bridges.json").add("mac", url("mac"), TOKEN, info("mac"))
    asked = threading.Event()
    clients: list[httpx.AsyncClient] = []
    # Stopped before the clients close, so it doesn't go on to use one that is closed.
    stopped_while_open: list[bool] = []

    async def hang(request: httpx.Request) -> httpx.Response:
        asked.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            stopped_while_open.append(not clients[0].is_closed)
            raise
        return httpx.Response(200, json=info("mac"))

    def connect(bridge_url: str, token: str) -> AgentBridge:
        clients.append(
            httpx.AsyncClient(base_url=bridge_url, transport=httpx.MockTransport(hang))
        )
        return AgentBridge(clients[-1])

    app = create_app(SETTINGS.model_copy(update={"state_dir": tmp_path}), connect)
    started = time.monotonic()
    with TestClient(app, base_url=f"https://{HOST}", client=CLOUDFLARED):
        assert asked.wait(5)
    assert time.monotonic() - started < 3
    assert stopped_while_open == [True] and all(client.is_closed for client in clients)


def test_a_broken_registry_file_stops_startup(tmp_path: Path) -> None:
    (tmp_path / "bridges.json").write_text("{")
    with pytest.raises(RuntimeError, match="Can't read the agent hosts"):
        create_app(SETTINGS.model_copy(update={"state_dir": tmp_path}))


def saved(tmp_path: Path) -> list[dict]:
    return json.loads((tmp_path / "bridges.json").read_text())["bridges"]


# --- Odd answers ----------------------------------------------------------------------


@pytest.mark.parametrize("answer", [{}, {"cwd": 5}, ["/srv/webapp"]])
def test_a_projects_answer_without_a_folder_is_a_host_failing(
    hosts: Hosts, answer
) -> None:
    hosts.route("mac", "GET", "/projects/webapp", httpx.Response(200, json=answer))
    bridge = hosts.connect(url("mac"), TOKEN)
    with pytest.raises(BridgeError, match="answered /projects without a folder"):
        run(bridge.find_project("webapp"))
    run(bridge.aclose())


def test_an_odd_answer_from_one_host_fails_that_host_only(
    fleet_of, hosts: Hosts
) -> None:
    fleet = fleet_of("mac", "odd", "linux")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    hosts.route("odd", "GET", "/agents", httpx.Response(200, json={"agents": []}))
    hosts.route("linux", "GET", "/agents", agents())
    text = run(ListAgents(fleet).run())
    assert "mac/w1:p1 · webapp" in text
    assert text.endswith(
        "odd didn't answer: The agent host answered /agents with something other than a list of agents."
    )
    # The same for the project lookup: the host with an odd answer counts as not asked.
    hosts.route("mac", "GET", "/projects/webapp", httpx.Response(200, json={}))
    hosts.route("odd", "GET", "/projects/webapp", project(None))
    hosts.route("linux", "GET", "/projects/webapp", project("/home/me/webapp"))
    hosts.route("linux", "POST", "/agents", started())
    assert run(StartAgent(fleet).run("webapp")) == (
        "Started linux/w9:p1 · webapp · idle · webapp\nCouldn't ask mac, which may have webapp too."
    )


UNUSABLE = "The agent host's answer couldn't be used; update its agent-bridge."


def test_an_agent_without_a_field_fails_its_host_only(fleet_of, hosts: Hosts) -> None:
    # A current agent-bridge always sends every field, some as null.
    fleet = fleet_of("mac", "odd")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    without_status = {key: value for key, value in AGENT.items() if key != "status"}
    hosts.route("odd", "GET", "/agents", httpx.Response(200, json=[without_status]))
    text = run(ListAgents(fleet).run())
    assert "mac/w1:p1 · webapp" in text
    assert text.endswith(f"odd didn't answer: {UNUSABLE}")


def test_an_answer_without_a_field_refuses_the_action(
    fleet: Fleet, hosts: Hosts
) -> None:
    response = handed_over("queued").json()
    del response["delivery"]
    hosts.route(
        "mac", "POST", "/agents/w1:p1/prompt", httpx.Response(200, json=response)
    )
    assert refused(SendPrompt(fleet).run("w1:p1", "hi", "w2:p1")) == UNUSABLE


def test_an_unexpected_failure_fails_its_host_only(
    fleet_of, hosts: Hosts, caplog: pytest.LogCaptureFixture
) -> None:
    # Anything other than a BridgeError while asking one host: logged whole as a bug.
    fleet = fleet_of("mac", "odd")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    hosts.route("odd", "GET", "/agents", AttributeError("a bug"))
    with caplog.at_level(logging.ERROR):
        text = run(ListAgents(fleet).run(project="webapp"))
    assert "mac/w1:p1 · webapp" in text
    assert text.endswith(
        "odd didn't answer: Its answer couldn't be used (AttributeError)."
    )
    assert "Asking odd failed unexpectedly" in caplog.text


def test_an_info_without_api_version_or_json_is_a_host_failing(
    fleet_of, hosts: Hosts
) -> None:
    fleet = fleet_of("mac", "odd", "garbled")
    hosts.route("mac", "GET", "/agents", agents())
    hosts.route("odd", "GET", "/info", httpx.Response(200, json={"name": "odd"}))
    hosts.route("garbled", "GET", "/info", httpx.Response(200, text="<html>"))
    assert run(ListAgents(fleet).run()).endswith(
        "odd didn't answer: The agent host answered /info without an API version.\n"
        "garbled didn't answer: The agent host answered with something other than JSON."
    )


# --- Blocked agents -------------------------------------------------------------------


def test_a_blocked_agent_tells_the_owner_what_it_asks(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", blocked())
    assert refused(SendPrompt(fleet).run("w1:p1", "hi", "owner")) == (
        "Not sent: the agent is waiting for an approval.\nBash command\ncurl -sI https://example.com\n"
        "Do you want to proceed?\n1. Yes\n2. No"
    )


def test_a_blocked_agent_tells_a_sender_only_what_it_asks(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", blocked())
    text = refused(SendPrompt(fleet).run("w1:p1", "hi", "w2:p1"))
    assert text == (
        "Not sent: the agent is waiting for an approval.\nBash command\ncurl -sI https://example.com\n"
        "Do you want to proceed?\n1. Yes\n2. No"
    )
    assert "answer_agent" not in text and "read_output" not in text


def test_a_blocked_agent_whose_screen_wasnt_read_says_so(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        blocked({"question": "line 1\nline 2", "options": []}),
    )
    assert refused(SendPrompt(fleet).run("w1:p1", "hi", "owner")) == (
        "Not sent: the agent is waiting for an approval.\nIts screen shows:\nline 1\nline 2"
    )


def test_an_unread_question_to_a_sender_says_where_to_read_it(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", blocked(None))
    text = refused(SendPrompt(fleet).run("w1:p1", "hi", "w2:p1"))
    assert text == (
        "Not sent: the agent is waiting for an approval; read it with read_output."
    )
    assert "answer_agent" not in text


def test_an_unread_question_to_the_owner_is_the_bridges_refusal(
    fleet: Fleet, hosts: Hosts
) -> None:
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", blocked(None))
    assert refused(SendPrompt(fleet).run("w1:p1", "hi", "owner")) == BLOCKED_MESSAGE


# --- emergency_broadcast --------------------------------------------------------------


def broadcast_bodies(hosts: Hosts, name: str) -> dict[str, dict]:
    """The prompts a host's fake got, by agent id."""
    return {
        r.url.path.split("/")[2]: json.loads(r.content)
        for r in hosts.fakes[name].requests
        if r.url.path.endswith("/prompt")
    }


def test_emergency_broadcast_reaches_every_agent(fleet_of, hosts: Hosts) -> None:
    fleet = fleet_of("mac", "linux")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    hosts.route("linux", "GET", "/agents", agents("w1:p1", "w2:p1"))
    for name, agent_id in [("mac", "w1:p1"), ("linux", "w1:p1"), ("linux", "w2:p1")]:
        hosts.route(name, "POST", f"/agents/{agent_id}/prompt", handed_over("queued"))
    assert run(EmergencyBroadcast(fleet).run("stop", "owner")) == "Sent to 3 agents."
    bodies = [
        *broadcast_bodies(hosts, "mac").values(),
        *broadcast_bodies(hosts, "linux").values(),
    ]
    assert len(bodies) == 3
    for body in bodies:
        assert body["text"] == "stop" and body["message_type"] == "emergency_broadcast"
        assert "sender" not in body
        # Each request may take WAIT_MARGIN_S beyond it, all within the call's time.
        assert (
            body["timeout_s"] >= 1
            and body["timeout_s"] + WAIT_MARGIN_S <= MAX_WAIT_SECONDS
        )


def test_emergency_broadcast_names_the_agents_that_missed_it(
    fleet_of, hosts: Hosts
) -> None:
    fleet = fleet_of("mac", "linux")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    hosts.route("linux", "GET", "/agents", agents("w1:p1", "w2:p1"))
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", httpx.ReadTimeout("slow"))
    hosts.route("linux", "POST", "/agents/w1:p1/prompt", handed_over("queued"))
    # An agent-bridge from before message types takes it as the owner's prompt: refused while working.
    hosts.route(
        "linux",
        "POST",
        "/agents/w2:p1/prompt",
        refusal(409, "agent_busy", "The agent is still working on an earlier request."),
    )
    # A send that timed out may still have been typed: sending again could duplicate it.
    assert run(EmergencyBroadcast(fleet).run("stop", "owner")) == (
        "Sent to 1 agent.\nNot received by 1 agent: linux/w2:p1.\nNot confirmed by 1 agent: mac/w1:p1."
    )


def test_emergency_broadcast_skips_the_sender(fleet_of, hosts: Hosts) -> None:
    fleet = fleet_of("mac", "linux")
    hosts.route("mac", "GET", "/agents", agents("w1:p1", "w2:p1"))
    hosts.route("linux", "GET", "/agents", agents())
    hosts.route("mac", "POST", "/agents/w2:p1/prompt", handed_over("queued"))
    assert run(EmergencyBroadcast(fleet).run("stop", "mac/w1:p1")) == (
        "Sent to 1 agent."
    )
    bodies = broadcast_bodies(hosts, "mac")
    assert list(bodies) == ["w2:p1"]
    assert bodies["w2:p1"]["sender"] == "mac/w1:p1"


def test_emergency_broadcast_by_project_and_host(fleet_of, hosts: Hosts) -> None:
    fleet = fleet_of("mac", "linux")
    api = {**AGENT, "id": "w2:p1", "cwd": "/home/me/projects/api", "project": "api"}
    hosts.route("linux", "GET", "/agents", httpx.Response(200, json=[AGENT, api]))
    hosts.route("linux", "POST", "/agents/w1:p1/prompt", handed_over("queued"))
    assert (
        run(
            EmergencyBroadcast(fleet).run(
                "stop", "owner", project="webapp", host="linux"
            )
        )
        == "Sent to 1 agent."
    )
    assert list(broadcast_bodies(hosts, "linux")) == ["w1:p1"]
    assert "/agents" not in hosts.fakes["mac"].paths()


def test_emergency_broadcast_names_hosts_it_couldnt_reach(
    fleet_of, hosts: Hosts
) -> None:
    fleet = fleet_of("mac", "linux")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", handed_over("sent", "idle"))
    hosts.fakes["linux"].down = True
    assert run(EmergencyBroadcast(fleet).run("stop", "owner")) == (
        "Sent to 1 agent.\nCouldn't reach linux."
    )


@pytest.mark.parametrize("api_version", [1, 3])
def test_emergency_broadcast_names_a_host_out_of_range_and_doesnt_call_it(
    fleet_of, hosts: Hosts, api_version: int
) -> None:
    fleet = fleet_of("mac", "old")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    hosts.route("mac", "POST", "/agents/w1:p1/prompt", handed_over("queued"))
    hosts.route(
        "old", "GET", "/info", httpx.Response(200, json=info("old", api_version))
    )
    assert run(EmergencyBroadcast(fleet).run("stop", "owner")) == (
        "Sent to 1 agent.\nCouldn't reach old."
    )
    assert hosts.fakes["old"].paths() == ["/info"]


@pytest.mark.parametrize("sender", ["w1:p1", "mac/w1:p1"])
def test_emergency_broadcast_with_one_host_skips_the_sender_either_way(
    fleet: Fleet, hosts: Hosts, sender: str
) -> None:
    # With one host, ids are shown without it; the sender may still give it.
    hosts.route("mac", "GET", "/agents", agents("w1:p1", "w2:p1"))
    hosts.route("mac", "POST", "/agents/w2:p1/prompt", handed_over("queued"))
    assert run(EmergencyBroadcast(fleet).run("stop", sender)) == "Sent to 1 agent."
    bodies = broadcast_bodies(hosts, "mac")
    assert list(bodies) == ["w2:p1"]
    assert bodies["w2:p1"]["sender"] == "w1:p1"


def test_emergency_broadcast_with_no_agents(fleet_of, hosts: Hosts) -> None:
    fleet = fleet_of("mac", "linux")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    hosts.route("linux", "GET", "/agents", agents())
    assert (
        run(EmergencyBroadcast(fleet).run("stop", "owner", project="nothing-here"))
        == "No agents in nothing-here."
    )
    assert broadcast_bodies(hosts, "mac") == {}


@pytest.mark.parametrize(
    "project, expected",
    [(None, "No other agents are running."), ("webapp", "No other agents in webapp.")],
)
def test_emergency_broadcast_with_only_the_sender(
    fleet_of, hosts: Hosts, project: str | None, expected: str
) -> None:
    # The sender itself runs: "No agents" would be false.
    fleet = fleet_of("mac", "linux")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    hosts.route("linux", "GET", "/agents", agents())
    assert (
        run(EmergencyBroadcast(fleet).run("stop", "mac/w1:p1", project=project))
        == expected
    )


# --- Through the whole gateway --------------------------------------------------------


def test_emergency_broadcast_says_it_is_not_for_one_agent(hosts: Hosts) -> None:
    hosts.add("mac")
    with gateway(hosts) as client:
        description = tools(client)["emergency_broadcast"]["description"]
    assert "Not for one-to-one messages" in description


def test_every_tool_offers_a_sender(hosts: Hosts) -> None:
    hosts.add("mac")
    with gateway(hosts) as client:
        listed = tools(client).values()
    assert {
        t["name"] for t in listed if "sender" in t["inputSchema"]["properties"]
    } == {t["name"] for t in listed}


@pytest.mark.parametrize("sender", ["owner", "mac/w1:p1", "Claude", "", 42, None])
def test_a_sender_never_changes_or_fails_a_call(hosts: Hosts, sender) -> None:
    hosts.add("mac")
    hosts.route("mac", "GET", "/agents", agents("w1:p1"))
    with gateway(hosts) as client:
        assert call_tool(client, "list_agents", sender=sender) == call_tool(
            client, "list_agents"
        )
