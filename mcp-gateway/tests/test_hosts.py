"""The gateway with several agent hosts: ids, list_agents, start_agent, versions, and the
registry changing while it runs."""

import asyncio
import json
import logging
import threading
import time
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from mcp_gateway import tools
from mcp_gateway.bridge import WAIT_MARGIN_S, AgentBridge, BridgeError
from mcp_gateway.config import Settings
from mcp_gateway.hosts import Hosts
from mcp_gateway.registry import Registry
from mcp_gateway.server import create_app
from mcp_gateway.tools import listing

# Test modules can't import each other under the root run's importlib mode, so these
# repeat test_server.py's.
MCP_TOKEN = "g" * 32
HOST = "mcp.example.com"
# Requests come through the local cloudflared; only it reaches /mcp.
CLOUDFLARED = ("127.0.0.1", 50000)
SETTINGS = Settings(
    token=MCP_TOKEN,
    oauth_passphrase="p" * 24,
    state_dir=Path("/nonexistent"),
    public_host=HOST,
)
AGENT = {
    "id": "w1:p1",
    "name": "webapp",
    "title": "repo-1",
    "status": "idle",
    "cwd": "/home/me/projects/webapp",
    "workspace_id": "w1",
    "project": "webapp",
}
INFO = {
    "api_version": 2,
    "name": "mac",
    "platform": "darwin",
    "bridge_version": "0.1.0",
    "herdr_version": "0.9.5",
    "roots": ["/Users/me/projects"],
    "projects_root": "/Users/me/projects",
    "accounts": [],
    "max_agents": 10,
}
TOKEN = "b" * 32


class FakeAgentBridge:
    """Stands in for agent-bridge; records requests and answers from a route table."""

    def __init__(self, routes: dict):
        self.routes = routes
        self.requests: list[httpx.Request] = []
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        self.requests.append(request)
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        response = self.routes[(request.method, request.url.path)]
        if isinstance(response, Exception):
            raise response
        return response(request) if callable(response) else response


def rpc(client: TestClient, method: str, params: dict) -> httpx.Response:
    headers = {
        "Authorization": f"Bearer {MCP_TOKEN}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Host": HOST,
    }
    return client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
    )


def call_tool(client: TestClient, name: str, **arguments) -> tuple[bool, str]:
    response = rpc(client, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    return result.get("isError", False), result["content"][0]["text"]


def info(name: str, api_version: int = 2) -> dict:
    return {**INFO, "name": name, "api_version": api_version}


def url(name: str) -> str:
    return f"http://{name}.lan:8765"


class Gateway:
    """The gateway with a fake agent-bridge per host, added to its registry in order."""

    def __init__(
        self, tmp_path: Path, names: list[str], check_hosts: bool = False, **settings
    ):
        self.state_dir = tmp_path
        self.fakes = {
            name: FakeAgentBridge(
                {("GET", "/info"): httpx.Response(200, json=info(name))}
            )
            for name in names
        }
        self.registry = Registry(tmp_path / "bridges.json")
        for name in names:
            self.registry.add(name, url(name), TOKEN, info(name))
        self.connected: list[str] = []
        settings = SETTINGS.model_copy(update={"state_dir": tmp_path, **settings})
        # Off unless a test is about it: its /info requests would come at any time.
        app = create_app(settings, self.connect, check_hosts=check_hosts)
        self.client = TestClient(app, base_url=f"https://{HOST}", client=CLOUDFLARED)

    def connect(self, bridge_url: str, token: str) -> AgentBridge:
        self.connected.append(bridge_url)
        fake = self.fake(bridge_url.removeprefix("http://").split(".")[0])
        return AgentBridge(
            httpx.AsyncClient(
                base_url=bridge_url,
                transport=httpx.MockTransport(fake),
                headers={"Authorization": f"Bearer {token}"},
            )
        )

    def fake(self, name: str) -> FakeAgentBridge:
        """The host's fake agent-bridge, also for a host added while the gateway runs."""
        return self.fakes.setdefault(
            name,
            FakeAgentBridge({("GET", "/info"): httpx.Response(200, json=info(name))}),
        )

    def route(self, name: str, method: str, path: str, response) -> None:
        self.fake(name).routes[(method, path)] = response

    def paths(self, name: str) -> list[str]:
        return [request.url.path for request in self.fakes[name].requests]

    def call(self, tool: str, **arguments) -> tuple[bool, str]:
        return call_tool(self.client, tool, **arguments)


@pytest.fixture
def make(tmp_path: Path):
    gateways = []

    def make(names: list[str], **settings) -> Gateway:
        gateway = Gateway(tmp_path, names, **settings)
        gateway.client.__enter__()
        gateways.append(gateway)
        return gateway

    yield make
    for gateway in gateways:
        gateway.client.__exit__(None, None, None)


def agents(*ids: str) -> httpx.Response:
    return httpx.Response(200, json=[{**AGENT, "id": agent_id} for agent_id in ids])


async def too_slow(request: httpx.Request) -> httpx.Response:
    await asyncio.sleep(5)
    return httpx.Response(200, json=[])


# --- list_agents ----------------------------------------------------------------------


def test_list_agents_groups_by_host_and_names_the_ones_that_failed(
    make, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(listing, "LIST_TIMEOUT_S", 0.5)
    gateway = make(["mac", "linux", "pc", "slow", "down", "broken"])
    gateway.route("mac", "GET", "/agents", agents("w1:p1", "w2:p1"))
    gateway.route("linux", "GET", "/agents", agents("w1:p1"))
    gateway.route("pc", "GET", "/agents", agents())
    gateway.route("slow", "GET", "/agents", too_slow)
    gateway.fakes["down"].down = True
    gateway.route(
        "broken",
        "GET",
        "/agents",
        httpx.Response(500, json={"detail": "herdr crashed"}),
    )
    assert gateway.call("list_agents") == (
        False,
        (
            "3 agents on 6 hosts.\n"
            "mac, 2 agents:\n"
            "mac/w1:p1 · webapp · idle · webapp\n"
            "mac/w2:p1 · webapp · idle · webapp\n"
            "linux, 1 agent:\n"
            "linux/w1:p1 · webapp · idle · webapp\n"
            "No agents on pc.\n"
            "slow didn't answer: It didn't answer within 0.5 s.\n"
            "down didn't answer: The agent host is not reachable (ConnectError). It may be asleep or offline.\n"
            "broken didn't answer: herdr crashed"
        ),
    )


def test_list_agents_on_one_host_asks_only_it(make) -> None:
    gateway = make(["mac", "linux"])
    gateway.route("linux", "GET", "/agents", agents("w1:p1"))
    assert gateway.call("list_agents", host="linux") == (
        False,
        "1 agent on linux:\nlinux/w1:p1 · webapp · idle · webapp",
    )
    assert gateway.paths("mac") == []


def test_list_agents_on_one_host_that_is_down_fails(
    make, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Named by the user: waited for past the several-host limit, and an error if it's down.
    monkeypatch.setattr(listing, "LIST_TIMEOUT_S", 0.1)

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.3)
        return agents("w1:p1")

    gateway = make(["mac", "linux"])
    gateway.route("linux", "GET", "/agents", slow)
    assert gateway.call("list_agents", host="linux") == (
        False,
        "1 agent on linux:\nlinux/w1:p1 · webapp · idle · webapp",
    )
    gateway.fakes["linux"].down = True
    is_error, text = gateway.call("list_agents", host="linux")
    assert is_error and "not reachable" in text


def test_list_agents_on_a_host_with_none_names_it(make) -> None:
    # Not "No agents are running.": the other hosts weren't asked.
    gateway = make(["mac", "linux"])
    gateway.route("linux", "GET", "/agents", agents())
    says(gateway, "linux", {**info("linux"), "platform": "linux"})
    assert gateway.call("list_agents", host="linux") == (False, "No agents on linux.")
    assert gateway.call("list_agents", platform="linux", project="webapp") == (
        False,
        "No agents in webapp on linux.",
    )


def test_list_agents_on_an_unknown_host_names_the_hosts(make) -> None:
    is_error, text = make(["mac", "linux"]).call("list_agents", host="pc")
    assert is_error and text.endswith("No host named pc; hosts: mac, linux.")


def unplatformed(name: str) -> dict:
    """An answer about itself without the platform."""
    return {key: value for key, value in info(name).items() if key != "platform"}


def says(gateway: Gateway, name: str, answer: dict) -> None:
    """The host recorded as having said `answer` about itself, and saying it again."""
    bridge_id = next(
        record.bridge_id for record in gateway.registry.bridges if record.name == name
    )
    gateway.registry.update_info(bridge_id, answer)
    gateway.route(
        name,
        "GET",
        "/info",
        httpx.Response(200, json=answer),
    )


def test_list_agents_by_platform_asks_only_hosts_that_run_it(make) -> None:
    gateway = make(["mac", "linux", "box", "old"])
    for name in ("linux", "box"):
        says(gateway, name, {**info(name), "platform": "linux"})
    gateway.route("linux", "GET", "/agents", agents("w1:p1"))
    gateway.route("box", "GET", "/agents", agents())
    # A bridge that can't say its platform: it's asked, left out and named.
    says(gateway, "old", unplatformed("old"))
    gateway.route("old", "GET", "/agents", agents("w1:p1"))
    assert gateway.call("list_agents", platform="linux") == (
        False,
        (
            "1 agent on 2 hosts.\n"
            "linux, 1 agent:\n"
            "linux/w1:p1 · webapp · idle · webapp\n"
            "No agents on box.\n"
            "old can't say which system it runs: update its agent-bridge."
        ),
    )
    assert gateway.paths("mac") == []


def test_list_agents_by_platform_with_only_a_down_host_left_doesnt_fail(make) -> None:
    # Two were asked; the one that may run it is down, which never fails the call.
    gateway = make(["old", "pc"])
    says(gateway, "old", unplatformed("old"))
    gateway.route("old", "GET", "/agents", agents("w1:p1"))
    says(gateway, "pc", unplatformed("pc"))
    gateway.fakes["pc"].down = True
    assert gateway.call("list_agents", platform="linux") == (
        False,
        (
            "0 agents on 1 host.\n"
            "pc didn't answer: The agent host is not reachable (ConnectError). It may be asleep or offline.\n"
            "old can't say which system it runs: update its agent-bridge."
        ),
    )


def test_list_agents_by_platform_names_the_one_host_left_when_it_is_down(
    make, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Not named by the user: it's waited for as among several, and named as down.
    monkeypatch.setattr(listing, "LIST_TIMEOUT_S", 0.5)
    gateway = make(["mac", "linux"])
    says(gateway, "linux", {**info("linux"), "platform": "linux"})
    gateway.route("linux", "GET", "/info", too_slow)
    assert gateway.call("list_agents", platform="linux") == (
        False,
        "0 agents on 1 host.\nlinux didn't answer: It didn't answer within 0.5 s.",
    )


def test_list_agents_by_platform_on_a_host_that_cant_say(make) -> None:
    gateway = make(["mac", "old"])
    says(gateway, "old", unplatformed("old"))
    gateway.route("old", "GET", "/agents", agents("w1:p1"))
    assert gateway.call("list_agents", host="old", platform="linux") == (
        False,
        "old can't say which system it runs: update its agent-bridge.",
    )


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        ("linux", "1 agent on box:\nbox/w1:p1 · webapp · idle · webapp"),
        ("macos", "No agents on mac."),
    ],
)
def test_list_agents_by_platform_goes_by_what_a_host_says_when_asked(
    make, platform: str, expected: str
) -> None:
    # Recorded before it could say (updated since): asked, then kept or left out by its answer.
    gateway = make(["mac", "box"])
    box = next(r.bridge_id for r in gateway.registry.bridges if r.name == "box")
    gateway.registry.update_info(box, unplatformed("box"))
    gateway.route("mac", "GET", "/agents", agents())
    gateway.route(
        "box",
        "GET",
        "/info",
        httpx.Response(200, json={**info("box"), "platform": "linux"}),
    )
    gateway.route("box", "GET", "/agents", agents("w1:p1"))
    assert gateway.call("list_agents", platform=platform) == (False, expected)
    assert "/agents" in gateway.paths("box")


def test_list_agents_by_platform_no_host_runs(make) -> None:
    assert make(["mac"]).call("list_agents", platform="windows") == (
        False,
        "No agent host runs Windows.",
    )


def test_list_agents_on_a_host_that_doesnt_run_the_platform(make) -> None:
    gateway = make(["mac", "linux"])
    says(gateway, "linux", {**info("linux"), "platform": "linux"})
    assert gateway.call("list_agents", host="mac", platform="linux") == (
        False,
        "mac doesn't run Linux.",
    )


def test_list_agents_by_platform_names_a_host_that_never_said_and_is_down(make) -> None:
    # It may run the platform, so it isn't left out silently.
    gateway = make(["mac", "pc"])
    gateway.route("mac", "GET", "/agents", agents("w1:p1"))
    says(gateway, "pc", unplatformed("pc"))
    gateway.fakes["pc"].down = True
    is_error, text = gateway.call("list_agents", platform="macos")
    assert not is_error
    assert text.startswith(
        "1 agent on 2 hosts.\nmac, 1 agent:\nmac/w1:p1 · webapp · idle · webapp\n"
    )
    assert text.endswith(
        "pc didn't answer: The agent host is not reachable (ConnectError). It may be asleep or offline."
    )


def test_list_agents_by_account_on_several_hosts_says_why_some_cant_have_it(
    make,
) -> None:
    gateway = make(["mac", "linux", "pc"])
    says(gateway, "linux", {**info("linux"), "accounts": ["work"]})
    gateway.route(
        "mac", "GET", "/agents", agents("w1:p1")
    )  # an agent-bridge before accounts
    gateway.route(
        "linux",
        "GET",
        "/agents",
        httpx.Response(200, json=[{**AGENT, "account": "work"}]),
    )
    gateway.route(
        "pc", "GET", "/agents", httpx.Response(200, json=[{**AGENT, "account": None}])
    )
    assert gateway.call("list_agents", account="work") == (
        False,
        (
            "1 agent on the work account on 3 hosts.\n"
            "linux, 1 agent:\n"
            "linux/w1:p1 · webapp · idle · webapp · work account\n"
            "No agents on the work account on mac and pc.\n"
            "mac can't tell agents' accounts: update its agent-bridge.\n"
            "pc has no work account."
        ),
    )


def test_list_agents_by_project_on_several_hosts(make) -> None:
    gateway = make(["mac", "linux"])
    gateway.route(
        "mac",
        "GET",
        "/agents",
        httpx.Response(200, json=[AGENT, {**AGENT, "id": "w2:p1", "project": "notes"}]),
    )
    gateway.route(
        "linux",
        "GET",
        "/agents",
        httpx.Response(200, json=[{**AGENT, "project": "notes"}]),
    )
    assert gateway.call("list_agents", project="webapp") == (
        False,
        (
            "1 agent in webapp on 2 hosts.\n"
            "mac, 1 agent:\n"
            "mac/w1:p1 · webapp · idle · webapp\n"
            "No agents in webapp on linux."
        ),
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
    make, api_version: int, says: str
) -> None:
    gateway = make(["mac", "old"])
    gateway.route("mac", "GET", "/agents", agents("w1:p1"))
    gateway.route(
        "old", "GET", "/info", httpx.Response(200, json=info("old", api_version))
    )
    is_error, text = gateway.call("list_agents")
    assert not is_error and text.endswith(f"\n{says}")
    assert gateway.paths("old") == ["/info"]


def test_list_agents_with_one_host_out_of_range_says_it_needs_an_update(make) -> None:
    gateway = make(["mac"])
    gateway.route("mac", "GET", "/info", httpx.Response(200, json=info("mac", 3)))
    is_error, text = gateway.call("list_agents")
    assert is_error and text.endswith(
        "mac needs an update: its agent-bridge is newer than this gateway, so update the gateway."
    )
    assert gateway.paths("mac") == ["/info"]


def test_list_agents_with_one_host_waits_past_the_several_host_limit(
    make, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nothing else to list, so it waits as long as before there were several hosts.
    monkeypatch.setattr(listing, "LIST_TIMEOUT_S", 0.1)

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.3)
        return agents("w1:p1")

    gateway = make(["mac"])
    gateway.route("mac", "GET", "/agents", slow)
    assert gateway.call("list_agents") == (
        False,
        "1 agent:\nw1:p1 · webapp · idle · webapp",
    )


def test_list_agents_names_a_host_without_info_and_doesnt_call_it(make) -> None:
    gateway = make(["mac", "old"])
    gateway.route("mac", "GET", "/agents", agents("w1:p1"))
    gateway.route(
        "old", "GET", "/info", httpx.Response(404, json={"detail": "Not Found"})
    )
    is_error, text = gateway.call("list_agents")
    assert not is_error and text.endswith(
        "\nold didn't answer: The agent host has no /info: update its agent-bridge."
    )
    assert gateway.paths("old") == ["/info"]


def test_list_agents_with_no_hosts_says_how_to_add_one(make) -> None:
    is_error, text = make([]).call("list_agents")
    assert is_error and text.endswith(
        "Add one on the gateway host with `sudo mcp-gateway bridges add <url>`."
    )


# --- Agent ids ------------------------------------------------------------------------


def test_a_qualified_id_reaches_its_host_with_the_bare_id(make) -> None:
    gateway = make(["mac", "linux"])
    gateway.route(
        "linux",
        "GET",
        "/agents/w1:p1",
        httpx.Response(200, json={**AGENT, "context": None}),
    )
    assert gateway.call("agent_details", agent_id="linux/w1:p1") == (
        False,
        "linux/w1:p1 · webapp · idle · webapp\n  context unknown",
    )
    assert gateway.paths("mac") == []


def test_a_bare_id_needs_its_host_when_there_are_several(make) -> None:
    gateway = make(["mac", "linux"])
    is_error, text = gateway.call("stop_agent", agent_id="w1:p1")
    assert is_error and text.endswith(
        'Several hosts are set up; give the agent id with its host, like "mac/w1:p1". Hosts: mac, linux.'
    )
    assert gateway.paths("mac") == gateway.paths("linux") == []


def test_an_unknown_host_lists_the_hosts(make) -> None:
    is_error, text = make(["mac", "linux"]).call("stop_agent", agent_id="pi/w1:p1")
    assert is_error and text.endswith("No host named pi; hosts: mac, linux.")


def test_with_one_host_bare_and_qualified_ids_both_work(make) -> None:
    gateway = make(["mac"])
    gateway.route("mac", "DELETE", "/agents/w1:p1", httpx.Response(204))
    assert gateway.call("stop_agent", agent_id="w1:p1") == (False, "Stopped w1:p1.")
    assert gateway.call("stop_agent", agent_id="mac/w1:p1") == (
        False,
        "Stopped mac/w1:p1.",
    )
    assert gateway.paths("mac") == ["/agents/w1:p1", "/agents/w1:p1"]


@pytest.mark.parametrize(
    "agent_id", ["Mac/w1:p1", "mac/linux/w1:p1", "/w1:p1", "mac/", "1mac/w1:p1"]
)
def test_refuses_ids_with_a_malformed_host(make, agent_id: str) -> None:
    is_error, text = make(["mac", "linux"]).call("stop_agent", agent_id=agent_id)
    assert is_error and text.endswith(
        'agent_id must be an id from list_agents, like "w1:p1".'
    )


def test_replies_qualify_the_agent_id(make) -> None:
    gateway = make(["mac", "linux"])
    gateway.route(
        "linux",
        "POST",
        "/agents/w1:p1/wait",
        httpx.Response(
            200,
            json={
                "agent": AGENT,
                "output": {"text": "done", "truncated": False},
                "timed_out": False,
            },
        ),
    )
    assert (
        "\nlinux/w1:p1 · webapp · idle · webapp\n"
        in gateway.call("wait_for_agent", agent_id="linux/w1:p1")[1]
    )


def test_a_host_out_of_range_is_refused_unless_it_was_updated(make) -> None:
    gateway = make(["mac", "old"])
    gateway.route("old", "GET", "/info", httpx.Response(200, json=info("old", 1)))
    gateway.call("list_agents")
    is_error, text = gateway.call("stop_agent", agent_id="old/w1:p1")
    assert is_error and text.endswith(
        "old needs an update: its agent-bridge is too old for this gateway."
    )
    # Updated since: asked again before refusing.
    gateway.route("old", "GET", "/info", httpx.Response(200, json=info("old")))
    gateway.route("old", "DELETE", "/agents/w1:p1", httpx.Response(204))
    assert gateway.call("stop_agent", agent_id="old/w1:p1") == (
        False,
        "Stopped old/w1:p1.",
    )


def test_a_host_without_info_is_refused_as_needing_an_update(make) -> None:
    # Recorded at API 1 by an older gateway: asked again, and its 404 refuses it.
    gateway = make(["mac", "old"])
    old = next(r.bridge_id for r in gateway.registry.bridges if r.name == "old")
    gateway.registry.update_info(old, {"api_version": 1})
    gateway.route(
        "old", "GET", "/info", httpx.Response(404, json={"detail": "Not Found"})
    )
    is_error, text = gateway.call("stop_agent", agent_id="old/w1:p1")
    assert is_error and text.endswith(
        "The agent host has no /info: update its agent-bridge."
    )
    assert gateway.paths("old") == ["/info"]


def test_an_outdated_host_that_is_down_says_so(make) -> None:
    gateway = make(["mac", "old"])
    gateway.route("old", "GET", "/info", httpx.Response(200, json=info("old", 1)))
    gateway.call("list_agents")
    gateway.fakes["old"].down = True
    is_error, text = gateway.call("stop_agent", agent_id="old/w1:p1")
    assert is_error and text.endswith(
        "The agent host is not reachable (ConnectError). It may be asleep or offline."
    )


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


def handed_over(delivery: str, status: str = "working") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "agent": {**AGENT, "status": status},
            "output": {"text": "", "truncated": False},
            "timed_out": False,
            "delivery": delivery,
        },
    )


def prompt_bodies(gateway: Gateway, name: str) -> list[dict]:
    return [
        json.loads(r.content)
        for r in gateway.fakes[name].requests
        if r.url.path.endswith("/prompt")
    ]


def test_an_agents_prompt_to_a_busy_agent_is_queued(make) -> None:
    gateway = make(["mac", "linux"])
    gateway.route("linux", "POST", "/agents/w1:p1/prompt", handed_over("queued"))
    is_error, text = gateway.call(
        "send_prompt", agent_id="linux/w1:p1", text="status?", sender="mac/w2:p1"
    )
    assert not is_error
    assert text.startswith(
        "Queued: the agent is busy and takes the message in at its next step."
    )
    assert "\nlinux/w1:p1 · webapp · working · webapp" in text
    assert prompt_bodies(gateway, "linux") == [
        {"text": "status?", "timeout_s": 20, "lines": 20, "sender": "mac/w2:p1"}
    ]


def test_an_agents_prompt_to_an_idle_agent_is_not_waited_for(make) -> None:
    gateway = make(["mac", "linux"])
    gateway.route("linux", "POST", "/agents/w1:p1/prompt", handed_over("sent", "idle"))
    text = gateway.call(
        "send_prompt", agent_id="linux/w1:p1", text="go", sender="mac/w2:p1"
    )[1]
    assert text.startswith("Sent: the agent was idle and is starting on it.")
    assert "wait_for_agent" in text


def test_an_agents_prompt_not_seen_to_start_says_not_to_send_it_again(make) -> None:
    gateway = make(["mac"])
    response = handed_over("sent", "idle")
    gateway.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        httpx.Response(200, json={**response.json(), "unconfirmed": True}),
    )
    text = gateway.call("send_prompt", agent_id="w1:p1", text="go", sender="w2:p1")[1]
    assert text.startswith(
        "Typed, but the agent hasn't started on it yet. Don't send it again: check later with wait_for_agent."
    )


def test_an_agents_prompt_that_leads_to_an_approval_says_so(make) -> None:
    gateway = make(["mac"])
    gateway.route("mac", "POST", "/agents/w1:p1/prompt", handed_over("sent", "blocked"))
    text = gateway.call("send_prompt", agent_id="w1:p1", text="go", sender="w2:p1")[1]
    assert text.startswith(
        "Sent, and the agent now waits for an approval: read it with read_output."
    )
    assert "skill" not in text


def test_an_agents_prompt_that_leads_to_an_approval_says_what_it_asks(make) -> None:
    gateway = make(["mac"])
    response = handed_over("sent", "blocked")
    gateway.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        httpx.Response(200, json={**response.json(), "approval": APPROVAL}),
    )
    text = gateway.call("send_prompt", agent_id="w1:p1", text="go", sender="w2:p1")[1]
    assert text.startswith(
        "Sent, and the agent now waits for an approval.\nBash command\ncurl -sI https://example.com\n"
        "Do you want to proceed?\n1. Yes\n2. No"
    )
    assert "skill" not in text and "read_output" not in text


def test_the_owners_prompt_is_sent_without_a_sender(make) -> None:
    gateway = make(["mac", "linux"])
    gateway.route(
        "linux",
        "POST",
        "/agents/w1:p1/prompt",
        httpx.Response(
            200,
            json={
                "agent": AGENT,
                "output": {"text": "OK", "truncated": False},
                "timed_out": False,
            },
        ),
    )
    assert gateway.call(
        "send_prompt", agent_id="linux/w1:p1", text="hi", sender="owner"
    )[1].startswith("Agent is idle.")
    assert prompt_bodies(gateway, "linux") == [
        {"text": "hi", "timeout_s": 20, "lines": 20}
    ]


def test_a_sender_on_an_unknown_host_lists_the_hosts(make) -> None:
    gateway = make(["mac", "linux"])
    is_error, text = gateway.call(
        "send_prompt", agent_id="linux/w1:p1", text="hi", sender="pi/w2:p1"
    )
    assert is_error and text.endswith("No host named pi; hosts: mac, linux.")
    assert prompt_bodies(gateway, "linux") == []


def test_a_bare_sender_needs_its_host_when_there_are_several(make) -> None:
    gateway = make(["mac", "linux"])
    is_error, text = gateway.call(
        "send_prompt", agent_id="linux/w1:p1", text="hi", sender="w2:p1"
    )
    assert is_error and 'like "mac/w2:p1"' in text
    assert prompt_bodies(gateway, "linux") == []


def test_with_one_host_a_sender_is_passed_on_as_shown(make) -> None:
    gateway = make(["mac"])
    gateway.route("mac", "POST", "/agents/w1:p1/prompt", handed_over("queued"))
    gateway.call("send_prompt", agent_id="w1:p1", text="hi", sender="mac/w2:p1")
    assert prompt_bodies(gateway, "mac")[0]["sender"] == "w2:p1"


@pytest.mark.parametrize(
    "sender", ["", "me", "Owner", "w2", "Mac/w2:p1", "mac/w2:p1/x"]
)
def test_a_malformed_sender_is_refused(make, sender: str) -> None:
    gateway = make(["mac"])
    is_error, text = gateway.call(
        "send_prompt", agent_id="w1:p1", text="hi", sender=sender
    )
    assert is_error and text.endswith(
        'sender must be "owner" or your own agent id, like "mac/w1:p1".'
    )
    assert prompt_bodies(gateway, "mac") == []


def test_send_prompt_needs_a_sender(make) -> None:
    is_error, text = make(["mac"]).call("send_prompt", agent_id="w1:p1", text="hi")
    assert is_error and text.endswith("sender is missing.")


def test_an_agents_prompt_to_a_bridge_that_cant_queue_says_so(make) -> None:
    # A bridge from before senders ignores the field: it waits, as for the owner, and types
    # the text without the sender's id.
    gateway = make(["mac"])
    gateway.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        httpx.Response(
            200,
            json={
                "agent": {**AGENT, "status": "done"},
                "output": {"text": "OK", "truncated": False},
                "timed_out": False,
            },
        ),
    )
    text = gateway.call("send_prompt", agent_id="w1:p1", text="hi", sender="w2:p1")[1]
    assert text.startswith("Agent is done.")
    assert text.endswith(OLD_BRIDGE_NOTE.format(host="mac"))


def test_a_busy_agent_on_a_bridge_that_cant_queue_says_so(make) -> None:
    gateway = make(["mac"])
    gateway.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        httpx.Response(
            409,
            json={
                "error": {
                    "code": "agent_busy",
                    "message": "The agent is still working on an earlier request.",
                },
            },
        ),
    )
    is_error, text = gateway.call(
        "send_prompt", agent_id="w1:p1", text="hi", sender="w2:p1"
    )
    assert is_error and text.endswith(
        "earlier request. mac's agent-bridge is too old to queue prompts from agents or say who "
        "sent them. Update its agent-bridge."
    )


def test_the_owners_busy_agent_says_nothing_about_the_bridge(make) -> None:
    gateway = make(["mac"])
    gateway.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        httpx.Response(
            409,
            json={
                "error": {
                    "code": "agent_busy",
                    "message": "The agent is still working on an earlier request.",
                },
            },
        ),
    )
    is_error, text = gateway.call(
        "send_prompt", agent_id="w1:p1", text="hi", sender="owner"
    )
    assert is_error and "update" not in text


def test_an_agents_prompt_gets_the_longest_wait_whatever_it_asks(make) -> None:
    # Not waited for, but the bridge may take a while: behind another sender's prompt, and
    # until the agent starts on it.
    gateway = make(["mac"])
    gateway.route("mac", "POST", "/agents/w1:p1/prompt", handed_over("queued"))
    gateway.call(
        "send_prompt", agent_id="w1:p1", text="hi", sender="w2:p1", wait_seconds=5
    )
    assert prompt_bodies(gateway, "mac")[0]["timeout_s"] == tools.MAX_WAIT_SECONDS


OLD_BRIDGE_NOTE = (
    "{host}'s agent-bridge is too old to queue prompts from agents or say who sent them: the "
    "agent got the text without your id. Update its agent-bridge."
)


def test_send_prompt_tells_agents_how_to_name_themselves(make) -> None:
    tools_listed = rpc(make(["mac"]).client, "tools/list", {}).json()["result"]["tools"]
    sender = next(t for t in tools_listed if t["name"] == "send_prompt")["inputSchema"][
        "properties"
    ]["sender"]
    assert "owner" in sender["description"] and "HERDR_PANE_ID" in sender["description"]
    # With one host, list_agents shows no host name to copy; a bare id is taken then.
    assert "$HERDR_PANE_ID alone" in sender["description"]


def test_with_one_host_a_bare_sender_is_taken(make) -> None:
    gateway = make(["mac"])
    gateway.route("mac", "POST", "/agents/w1:p1/prompt", handed_over("queued"))
    assert not gateway.call("send_prompt", agent_id="w1:p1", text="hi", sender="w2:p1")[
        0
    ]
    assert prompt_bodies(gateway, "mac")[0]["sender"] == "w2:p1"


# --- start_agent ----------------------------------------------------------------------


def started(name: str = "webapp") -> httpx.Response:
    return httpx.Response(
        201, json={**AGENT, "id": "w9:p1", "name": name, "remote_control": "on"}
    )


def project(cwd: str | None) -> httpx.Response:
    if cwd is None:
        return httpx.Response(
            404, json={"error": {"code": "project_not_found", "message": "no"}}
        )
    return httpx.Response(200, json={"cwd": cwd})


def test_start_agent_starts_on_the_one_host_that_has_the_project(make) -> None:
    gateway = make(["mac", "linux", "down"])
    gateway.route("mac", "GET", "/projects/webapp", project(None))
    gateway.route("linux", "GET", "/projects/webapp", project("/home/me/webapp"))
    gateway.route("linux", "POST", "/agents", started())
    gateway.fakes["down"].down = True
    # Starts on the one host found, and says which it couldn't ask: it may have webapp too.
    assert gateway.call("start_agent", project="webapp") == (
        False,
        "Started linux/w9:p1 · webapp · idle · webapp\nCouldn't ask down, which may have webapp too.",
    )
    assert "/agents" not in gateway.paths("mac")


def test_start_agent_asks_which_host_when_several_have_the_project(make) -> None:
    gateway = make(["mac", "linux", "pc"])
    for name in ("mac", "linux", "pc"):
        gateway.route(name, "GET", "/projects/webapp", project("/somewhere/webapp"))
    assert gateway.call("start_agent", project="webapp") == (
        False,
        "webapp is on mac, linux and pc; which one? Start it again with that host.",
    )
    assert not any("/agents" in gateway.paths(name) for name in ("mac", "linux", "pc"))


def test_start_agent_says_when_no_host_has_the_project(make) -> None:
    gateway = make(["mac", "linux", "down"])
    gateway.route("mac", "GET", "/projects/webapp", project(None))
    gateway.route("linux", "GET", "/projects/webapp", project(None))
    gateway.fakes["down"].down = True
    is_error, text = gateway.call("start_agent", project="webapp")
    assert is_error and text.endswith("No host has a folder webapp. Couldn't ask down.")


@pytest.mark.parametrize("api_version", [1, 3])
def test_start_agent_refuses_a_host_out_of_range(make, api_version: int) -> None:
    gateway = make(["mac", "old"])
    gateway.route(
        "old", "GET", "/info", httpx.Response(200, json=info("old", api_version))
    )
    is_error, text = gateway.call("start_agent", project="webapp", host="old")
    assert is_error and "old needs an update" in text
    assert gateway.paths("old") == ["/info"]


def test_start_agent_names_the_hosts_it_couldnt_ask_for_the_project(make) -> None:
    # One needs an update; one has no /info.
    gateway = make(["mac", "new", "old"])
    gateway.route("mac", "GET", "/projects/webapp", project(None))
    gateway.route("new", "GET", "/info", httpx.Response(200, json=info("new", 3)))
    gateway.route(
        "old", "GET", "/info", httpx.Response(404, json={"detail": "Not Found"})
    )
    is_error, text = gateway.call("start_agent", project="webapp")
    assert is_error and text.endswith(
        "No host has a folder webapp. Couldn't ask new and old."
    )
    assert gateway.paths("new") == gateway.paths("old") == ["/info"]


def test_start_agent_on_a_named_host_asks_no_other(make) -> None:
    gateway = make(["mac", "linux"])
    gateway.route("mac", "POST", "/agents", started())
    assert gateway.call("start_agent", project="webapp", host="mac") == (
        False,
        "Started mac/w9:p1 · webapp · idle · webapp",
    )
    assert gateway.paths("linux") == []
    is_error, text = gateway.call("start_agent", project="webapp", host="pi")
    assert is_error and text.endswith("No host named pi; hosts: mac, linux.")


@pytest.mark.parametrize(
    "path", ["/srv/webapp", "C:\\work\\webapp", "\\\\server\\share\\webapp"]
)
def test_an_absolute_path_needs_a_host_when_there_are_several(make, path: str) -> None:
    gateway = make(["mac", "linux"])
    is_error, text = gateway.call("start_agent", project=path)
    assert is_error and text.endswith(
        f"Say which host has {path}: hosts mac and linux."
    )
    gateway.route("linux", "POST", "/agents", started())
    assert not gateway.call("start_agent", project=path, host="linux")[0]


def test_an_absolute_path_needs_no_host_when_there_is_one(make) -> None:
    gateway = make(["mac"])
    gateway.route("mac", "POST", "/agents", started())
    assert gateway.call("start_agent", project="/srv/webapp") == (
        False,
        "Started w9:p1 · webapp · idle · webapp",
    )


def test_project_names_are_sent_as_one_path_segment(make) -> None:
    gateway = make(["mac", "linux"])
    gateway.route("mac", "GET", "/projects/a/b", project(None))
    gateway.route("linux", "GET", "/projects/a/b", project(None))
    gateway.call("start_agent", project="a/b")
    (request,) = [
        r for r in gateway.fakes["mac"].requests if r.url.path.startswith("/projects")
    ]
    assert request.url.raw_path == b"/projects/a%2Fb"


# --- The registry while the gateway runs ----------------------------------------------


def test_takes_in_hosts_added_renamed_and_removed_while_running(make) -> None:
    gateway = make(["mac"])
    gateway.route("mac", "DELETE", "/agents/w1:p1", httpx.Response(204))
    cli = Registry(gateway.state_dir / "bridges.json")
    cli.add("linux", url("linux"), TOKEN, info("linux"))
    gateway.route("linux", "DELETE", "/agents/w1:p1", httpx.Response(204))
    assert gateway.call("stop_agent", agent_id="linux/w1:p1") == (
        False,
        "Stopped linux/w1:p1.",
    )
    cli.rename("linux", "box")
    assert gateway.call("stop_agent", agent_id="box/w1:p1") == (
        False,
        "Stopped box/w1:p1.",
    )
    # A rename keeps its client; only a new URL or token makes a new one.
    assert gateway.connected == [url("mac"), url("linux")]
    cli.remove("box")
    assert gateway.call("stop_agent", agent_id="w1:p1") == (False, "Stopped w1:p1.")


def test_the_instructions_name_the_hosts(make) -> None:
    gateway = make(["mac"])
    initialize = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"},
    }

    def instructions() -> str:
        return rpc(gateway.client, "initialize", initialize).json()["result"][
            "instructions"
        ]

    assert instructions().endswith("Agent hosts: mac.\n")
    Registry(gateway.state_dir / "bridges.json").remove("mac")
    assert instructions().endswith("No agent hosts are set up yet.\n")
    Registry(gateway.state_dir / "bridges.json").add(
        "mac", url("mac"), TOKEN, info("mac")
    )
    Registry(gateway.state_dir / "bridges.json").add(
        "linux", url("linux"), TOKEN, info("linux")
    )
    assert instructions().endswith("Agent hosts: mac, linux.\n")


def eventually(condition, seconds: float = 5) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


def test_the_gateway_asks_every_host_about_itself_at_startup(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # E.g. after an upgrade, `bridges list` shows each host's version without a tool call.
    def bridge_version(name: str) -> str:
        return next(
            b["info"]["bridge_version"] for b in saved(tmp_path) if b["name"] == name
        )

    gateway = Gateway(tmp_path, ["mac", "linux", "windows"], check_hosts=True)
    gateway.route(
        "mac",
        "GET",
        "/info",
        httpx.Response(200, json={**info("mac"), "bridge_version": "0.2.0"}),
    )
    gateway.route(
        "windows",
        "GET",
        "/info",
        httpx.Response(200, json={**info("windows"), "bridge_version": "0.2.0"}),
    )
    gateway.fake("linux").down = True
    with caplog.at_level(logging.WARNING), gateway.client:
        assert eventually(
            lambda: bridge_version("mac") == bridge_version("windows") == "0.2.0"
        )
        # One host down doesn't stop the gateway either.
        gateway.route("mac", "GET", "/agents", agents("w1:p1"))
        assert gateway.call("list_agents", host="mac")[0] is False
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


# --- Legacy import --------------------------------------------------------------------


def legacy_gateway(tmp_path: Path, fake: FakeAgentBridge) -> TestClient:
    settings = SETTINGS.model_copy(
        update={"state_dir": tmp_path, "bridge_url": url("mac"), "bridge_token": TOKEN}
    )

    def connect(bridge_url: str, token: str) -> AgentBridge:
        return AgentBridge(
            httpx.AsyncClient(
                base_url=bridge_url,
                transport=httpx.MockTransport(fake),
                headers={"Authorization": f"Bearer {token}"},
            )
        )

    return TestClient(
        create_app(settings, connect, check_hosts=False),
        base_url=f"https://{HOST}",
        client=CLOUDFLARED,
    )


def saved(tmp_path: Path) -> list[dict]:
    return json.loads((tmp_path / "bridges.json").read_text())["bridges"]


def test_the_first_start_imports_the_legacy_bridge_by_its_name(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeAgentBridge(
        {
            ("GET", "/info"): httpx.Response(200, json=INFO),
            ("GET", "/agents"): agents("w1:p1"),
        }
    )
    with caplog.at_level(logging.WARNING), legacy_gateway(tmp_path, fake) as client:
        # Imported at startup, before any request, so `bridges list` shows it at once.
        (bridge,) = saved(tmp_path)
        assert (bridge["name"], bridge["url"], bridge["token"], bridge["info"]) == (
            "mac",
            url("mac"),
            TOKEN,
            INFO,
        )
        # Bare ids, as before.
        assert call_tool(client, "list_agents") == (
            False,
            "1 agent:\nw1:p1 · webapp · idle · webapp",
        )
    assert (
        "MCP_GATEWAY_BRIDGE_URL and MCP_GATEWAY_BRIDGE_TOKEN are no longer needed"
        in caplog.text
    )


def test_a_legacy_bridge_that_cant_say_its_name_is_imported_as_host(
    tmp_path: Path,
) -> None:
    fake = FakeAgentBridge({("GET", "/info"): httpx.ConnectError("refused")})
    with legacy_gateway(tmp_path, fake):
        (bridge,) = saved(tmp_path)
    assert (bridge["name"], bridge["info"]) == ("host", None)


@pytest.mark.parametrize("status", [401, 403, 500])
def test_a_legacy_bridge_that_refuses_isnt_imported(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, status: int
) -> None:
    # A wrong token would make every call fail; left in the settings, setup.sh reports it.
    fake = FakeAgentBridge(
        {("GET", "/info"): httpx.Response(status, json={"detail": "Invalid token."})}
    )
    with caplog.at_level(logging.ERROR), legacy_gateway(tmp_path, fake) as client:
        is_error, text = call_tool(client, "list_agents")
    assert not (tmp_path / "bridges.json").exists()
    assert is_error and text.endswith(
        "Add one on the gateway host with `sudo mcp-gateway bridges add <url>`."
    )
    assert "refused the import (Invalid token.)" in caplog.text


def test_the_legacy_bridge_is_ignored_once_there_are_hosts(tmp_path: Path) -> None:
    Registry(tmp_path / "bridges.json").add("linux", url("linux"), TOKEN, info("linux"))
    fake = FakeAgentBridge({})
    with legacy_gateway(tmp_path, fake):
        assert [bridge["name"] for bridge in saved(tmp_path)] == ["linux"]
    assert fake.requests == []


def test_a_legacy_import_that_cant_be_saved_leaves_the_gateway_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def full_disk(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Registry, "add", full_disk)
    fake = FakeAgentBridge({("GET", "/info"): httpx.Response(200, json=INFO)})
    with caplog.at_level(logging.ERROR), legacy_gateway(tmp_path, fake) as client:
        is_error, text = call_tool(client, "list_agents")
    assert is_error and text.endswith(
        "Add one on the gateway host with `sudo mcp-gateway bridges add <url>`."
    )
    assert "Couldn't import MCP_GATEWAY_BRIDGE_URL" in caplog.text


def test_an_unexpected_failure_at_the_legacy_import_still_serves_mcp(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Raised during the lifespan startup, it would leave /mcp unserved; logged instead.
    def broken(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("unforeseen")

    fake = FakeAgentBridge({("GET", "/info"): broken})
    with caplog.at_level(logging.ERROR), legacy_gateway(tmp_path, fake) as client:
        is_error, text = call_tool(client, "list_agents")
    assert is_error and text.endswith(
        "Add one on the gateway host with `sudo mcp-gateway bridges add <url>`."
    )
    assert "Couldn't import MCP_GATEWAY_BRIDGE_URL" in caplog.text


@pytest.mark.parametrize("answer", [{}, {"cwd": 5}, ["/srv/webapp"]])
def test_a_projects_answer_without_a_folder_is_a_host_failing(answer) -> None:
    fake = FakeAgentBridge(
        {("GET", "/projects/webapp"): httpx.Response(200, json=answer)}
    )
    bridge = AgentBridge(
        httpx.AsyncClient(
            base_url=url("mac"),
            transport=httpx.MockTransport(fake),
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    )
    with pytest.raises(BridgeError, match="answered /projects without a folder"):
        asyncio.run(bridge.find_project("webapp"))


def test_the_legacy_bridge_stays_removed(tmp_path: Path) -> None:
    # Once imported, removing it empties the registry; a restart with the old settings
    # still set must not bring it back.
    registry = Registry(tmp_path / "bridges.json")
    registry.add("mac", url("mac"), TOKEN, INFO)
    registry.remove("mac")
    fake = FakeAgentBridge({})
    with legacy_gateway(tmp_path, fake):
        assert saved(tmp_path) == []
    assert fake.requests == []


# --- Clients --------------------------------------------------------------------------


def hosts_on(tmp_path: Path) -> tuple[Hosts, Registry, dict[str, AgentBridge]]:
    """Hosts over a registry with mac, and the clients it made by URL."""
    clients: dict[str, AgentBridge] = {}

    def connect(bridge_url: str, token: str) -> AgentBridge:
        clients[bridge_url] = AgentBridge(httpx.AsyncClient(base_url=bridge_url))
        return clients[bridge_url]

    registry = Registry(tmp_path / "bridges.json")
    registry.add("mac", url("mac"), TOKEN, info("mac"))
    return Hosts(registry, connect), registry, clients


def test_a_change_taken_in_by_the_gateways_own_save_gets_a_client(
    tmp_path: Path,
) -> None:
    # The CLI adds a host just before the gateway saves what mac said about itself; that
    # save starts from the file, so it takes linux in without a reload.
    hosts, registry, _ = hosts_on(tmp_path)
    Registry(tmp_path / "bridges.json").add("linux", url("linux"), TOKEN, info("linux"))
    registry.update_info(registry.bridges[0].bridge_id, info("mac", 1))
    assert [host.name for host in hosts.all()] == ["mac", "linux"]


@pytest.mark.parametrize(
    ("field", "value"), [("url", url("studio")), ("token", "n" * 32)]
)
def test_a_new_url_or_token_gets_a_new_client(
    tmp_path: Path, field: str, value: str
) -> None:
    hosts, _, _ = hosts_on(tmp_path)
    old = hosts.all()[0].bridge
    path = tmp_path / "bridges.json"
    data = json.loads(path.read_text())
    data["bridges"][0][field] = value
    path.write_text(json.dumps(data))
    asyncio.run(hosts.refresh())
    (host,) = hosts.all()
    assert (
        host.bridge is not old
        and (host.record.url, host.record.token)[field == "token"] == value
    )
    assert str(host.bridge.client.base_url).rstrip("/") == host.record.url
    # The old one may still be in use by a request; closed at shutdown.
    assert not old.client.is_closed
    asyncio.run(hosts.aclose())
    assert old.client.is_closed and host.bridge.client.is_closed


def test_a_new_url_taken_in_by_the_gateways_own_save_gets_a_new_client(
    tmp_path: Path,
) -> None:
    # The edit arrives through seen()'s save rather than a reload; the host's record then
    # already shows the new URL when the clients are compared.
    hosts, registry, _ = hosts_on(tmp_path)
    (host,) = hosts.all()
    old = host.bridge
    path = tmp_path / "bridges.json"
    data = json.loads(path.read_text())
    data["bridges"][0]["url"] = url("studio")
    path.write_text(json.dumps(data))
    registry.update_info(host.record.bridge_id, info("mac", 1))
    host.record = registry.bridges[0]
    (host,) = hosts.all()
    assert host.bridge is not old
    assert str(host.bridge.client.base_url).rstrip("/") == url("studio")


def test_a_removed_hosts_client_is_closed_only_at_shutdown(tmp_path: Path) -> None:
    # A request that looked it up before the removal may still be using it.
    hosts, _, clients = hosts_on(tmp_path)
    Registry(tmp_path / "bridges.json").remove("mac")
    asyncio.run(hosts.refresh())
    assert hosts.all() == [] and not clients[url("mac")].client.is_closed
    asyncio.run(hosts.aclose())
    assert clients[url("mac")].client.is_closed


def test_an_odd_answer_from_one_host_fails_that_host_only(make) -> None:
    gateway = make(["mac", "odd", "linux"])
    gateway.route("mac", "GET", "/agents", agents("w1:p1"))
    gateway.route("odd", "GET", "/agents", httpx.Response(200, json={"agents": []}))
    gateway.route("linux", "GET", "/agents", agents())
    is_error, text = gateway.call("list_agents")
    assert not is_error and "mac/w1:p1 · webapp" in text
    assert text.endswith(
        "odd didn't answer: The agent host answered /agents with something other than a list of agents."
    )
    # The same for the project lookup: the host with an odd answer counts as not asked.
    gateway.route("mac", "GET", "/projects/webapp", httpx.Response(200, json={}))
    gateway.route("odd", "GET", "/projects/webapp", project(None))
    gateway.route("linux", "GET", "/projects/webapp", project("/home/me/webapp"))
    gateway.route("linux", "POST", "/agents", started())
    assert gateway.call("start_agent", project="webapp") == (
        False,
        "Started linux/w9:p1 · webapp · idle · webapp\nCouldn't ask mac, which may have webapp too.",
    )


def test_an_agent_that_cant_be_described_fails_its_host_only(
    make, caplog: pytest.LogCaptureFixture
) -> None:
    # An answer nothing checks for, e.g. an agent without a status: logged whole as a bug.
    gateway = make(["mac", "odd"])
    gateway.route("mac", "GET", "/agents", agents("w1:p1"))
    gateway.route("odd", "GET", "/agents", httpx.Response(200, json=[{"id": "w1:p1"}]))
    with caplog.at_level(logging.ERROR):
        is_error, text = gateway.call("list_agents")
    assert not is_error and "mac/w1:p1 · webapp" in text
    assert text.endswith("odd didn't answer: Its answer couldn't be used (KeyError).")
    assert "Asking odd failed unexpectedly" in caplog.text


def test_an_info_without_api_version_or_json_is_a_host_failing(make) -> None:
    gateway = make(["mac", "odd", "garbled"])
    gateway.route("mac", "GET", "/agents", agents())
    gateway.route("odd", "GET", "/info", httpx.Response(200, json={"name": "odd"}))
    gateway.route("garbled", "GET", "/info", httpx.Response(200, text="<html>"))
    is_error, text = gateway.call("list_agents")
    assert not is_error and text.endswith(
        "odd didn't answer: The agent host answered /info without an API version.\n"
        "garbled didn't answer: The agent host answered with something other than JSON."
    )


def test_a_blocked_agent_tells_the_owner_what_it_asks(make) -> None:
    gateway = make(["mac"])
    gateway.route("mac", "POST", "/agents/w1:p1/prompt", blocked())
    is_error, text = gateway.call(
        "send_prompt", agent_id="w1:p1", text="hi", sender="owner"
    )
    assert is_error
    assert text.endswith(
        "Not sent: the agent is waiting for an approval.\nBash command\ncurl -sI https://example.com\n"
        "Do you want to proceed?\n1. Yes\n2. No"
    )


def test_a_blocked_agent_tells_a_sender_only_what_it_asks(make) -> None:
    gateway = make(["mac"])
    gateway.route("mac", "POST", "/agents/w1:p1/prompt", blocked())
    is_error, text = gateway.call(
        "send_prompt", agent_id="w1:p1", text="hi", sender="w2:p1"
    )
    assert is_error
    assert "Not sent: the agent is waiting for an approval.\nBash command" in text
    assert text.endswith("Do you want to proceed?\n1. Yes\n2. No")
    assert "answer_agent" not in text and "read_output" not in text


def test_a_blocked_agent_whose_screen_wasnt_read_says_so(make) -> None:
    gateway = make(["mac"])
    gateway.route(
        "mac",
        "POST",
        "/agents/w1:p1/prompt",
        blocked({"question": "line 1\nline 2", "options": []}),
    )
    text = gateway.call("send_prompt", agent_id="w1:p1", text="hi", sender="owner")[1]
    assert text.endswith(
        "Not sent: the agent is waiting for an approval.\nIts screen shows:\nline 1\nline 2"
    )


def test_an_old_bridges_refusal_to_a_sender_says_where_to_read_it(make) -> None:
    gateway = make(["mac"])
    gateway.route("mac", "POST", "/agents/w1:p1/prompt", blocked(None))
    is_error, text = gateway.call(
        "send_prompt", agent_id="w1:p1", text="hi", sender="w2:p1"
    )
    assert is_error
    assert text.endswith(
        "Not sent: the agent is waiting for an approval; read it with read_output."
    )
    assert "answer_agent" not in text


def test_an_old_bridges_refusal_to_the_owner_is_unchanged(make) -> None:
    gateway = make(["mac"])
    gateway.route("mac", "POST", "/agents/w1:p1/prompt", blocked(None))
    is_error, text = gateway.call(
        "send_prompt", agent_id="w1:p1", text="hi", sender="owner"
    )
    assert is_error and text.endswith(BLOCKED_MESSAGE)


def broadcast_bodies(gateway: Gateway, name: str) -> dict[str, dict]:
    """The prompts a host's fake got, by agent id."""
    return {
        r.url.path.split("/")[2]: json.loads(r.content)
        for r in gateway.fakes[name].requests
        if r.url.path.endswith("/prompt")
    }


def test_emergency_broadcast_reaches_every_agent(make) -> None:
    gateway = make(["mac", "linux"])
    gateway.route("mac", "GET", "/agents", agents("w1:p1"))
    gateway.route("linux", "GET", "/agents", agents("w1:p1", "w2:p1"))
    for name, agent_id in [("mac", "w1:p1"), ("linux", "w1:p1"), ("linux", "w2:p1")]:
        gateway.route(name, "POST", f"/agents/{agent_id}/prompt", handed_over("queued"))
    is_error, text = gateway.call("emergency_broadcast", text="stop", sender="owner")
    assert not is_error
    assert text == "Sent to 3 agents."
    bodies = [
        *broadcast_bodies(gateway, "mac").values(),
        *broadcast_bodies(gateway, "linux").values(),
    ]
    assert len(bodies) == 3
    for body in bodies:
        assert body["text"] == "stop" and body["message_type"] == "emergency_broadcast"
        assert "sender" not in body
        # Each request may take WAIT_MARGIN_S beyond it, all within the call's time.
        assert (
            body["timeout_s"] >= 1
            and body["timeout_s"] + WAIT_MARGIN_S <= tools.MAX_WAIT_SECONDS
        )


def test_emergency_broadcast_names_the_agents_that_missed_it(make) -> None:
    gateway = make(["mac", "linux"])
    gateway.route("mac", "GET", "/agents", agents("w1:p1"))
    gateway.route("linux", "GET", "/agents", agents("w1:p1", "w2:p1"))
    gateway.route("mac", "POST", "/agents/w1:p1/prompt", httpx.ReadTimeout("slow"))
    gateway.route("linux", "POST", "/agents/w1:p1/prompt", handed_over("queued"))
    # An agent-bridge from before message types takes it as the owner's prompt: refused while working.
    gateway.route(
        "linux",
        "POST",
        "/agents/w2:p1/prompt",
        httpx.Response(
            409,
            json={
                "error": {
                    "code": "agent_busy",
                    "message": "The agent is still working on an earlier request.",
                },
            },
        ),
    )
    text = gateway.call("emergency_broadcast", text="stop", sender="owner")[1]
    # A send that timed out may still have been typed: sending again could duplicate it.
    assert text == (
        "Sent to 1 agent.\nNot received by 1 agent: linux/w2:p1.\nNot confirmed by 1 agent: mac/w1:p1."
    )


def test_emergency_broadcast_skips_the_sender(make) -> None:
    gateway = make(["mac", "linux"])
    gateway.route("mac", "GET", "/agents", agents("w1:p1", "w2:p1"))
    gateway.route("linux", "GET", "/agents", agents())
    gateway.route("mac", "POST", "/agents/w2:p1/prompt", handed_over("queued"))
    text = gateway.call("emergency_broadcast", text="stop", sender="mac/w1:p1")[1]
    assert text == "Sent to 1 agent."
    bodies = broadcast_bodies(gateway, "mac")
    assert list(bodies) == ["w2:p1"]
    assert bodies["w2:p1"]["sender"] == "mac/w1:p1"


def test_emergency_broadcast_by_project_and_host(make) -> None:
    gateway = make(["mac", "linux"])
    api = {**AGENT, "id": "w2:p1", "cwd": "/home/me/projects/api", "project": "api"}
    gateway.route("linux", "GET", "/agents", httpx.Response(200, json=[AGENT, api]))
    gateway.route("linux", "POST", "/agents/w1:p1/prompt", handed_over("queued"))
    text = gateway.call(
        "emergency_broadcast",
        text="stop",
        sender="owner",
        project="webapp",
        host="linux",
    )[1]
    assert text == "Sent to 1 agent."
    assert list(broadcast_bodies(gateway, "linux")) == ["w1:p1"]
    assert "/agents" not in gateway.paths("mac")


def test_emergency_broadcast_names_hosts_it_couldnt_reach(make) -> None:
    gateway = make(["mac", "linux"])
    gateway.route("mac", "GET", "/agents", agents("w1:p1"))
    gateway.route("mac", "POST", "/agents/w1:p1/prompt", handed_over("sent", "idle"))
    gateway.fakes["linux"].down = True
    text = gateway.call("emergency_broadcast", text="stop", sender="owner")[1]
    assert text == "Sent to 1 agent.\nCouldn't reach linux."


@pytest.mark.parametrize("api_version", [1, 3])
def test_emergency_broadcast_names_a_host_out_of_range_and_doesnt_call_it(
    make, api_version: int
) -> None:
    gateway = make(["mac", "old"])
    gateway.route("mac", "GET", "/agents", agents("w1:p1"))
    gateway.route("mac", "POST", "/agents/w1:p1/prompt", handed_over("queued"))
    gateway.route(
        "old", "GET", "/info", httpx.Response(200, json=info("old", api_version))
    )
    text = gateway.call("emergency_broadcast", text="stop", sender="owner")[1]
    assert text == "Sent to 1 agent.\nCouldn't reach old."
    assert gateway.paths("old") == ["/info"]


@pytest.mark.parametrize("sender", ["w1:p1", "mac/w1:p1"])
def test_emergency_broadcast_with_one_host_skips_the_sender_either_way(
    make, sender: str
) -> None:
    # With one host, ids are shown without it; the sender may still give it.
    gateway = make(["mac"])
    gateway.route("mac", "GET", "/agents", agents("w1:p1", "w2:p1"))
    gateway.route("mac", "POST", "/agents/w2:p1/prompt", handed_over("queued"))
    text = gateway.call("emergency_broadcast", text="stop", sender=sender)[1]
    assert text == "Sent to 1 agent."
    bodies = broadcast_bodies(gateway, "mac")
    assert list(bodies) == ["w2:p1"]
    assert bodies["w2:p1"]["sender"] == "w1:p1"


def test_emergency_broadcast_with_no_agents(make) -> None:
    gateway = make(["mac", "linux"])
    gateway.route("mac", "GET", "/agents", agents("w1:p1"))
    gateway.route("linux", "GET", "/agents", agents())
    text = gateway.call(
        "emergency_broadcast", text="stop", sender="owner", project="nothing-here"
    )[1]
    assert text == "No agents in nothing-here."
    assert broadcast_bodies(gateway, "mac") == {}


@pytest.mark.parametrize(
    "project, expected",
    [(None, "No other agents are running."), ("webapp", "No other agents in webapp.")],
)
def test_emergency_broadcast_with_only_the_sender(
    make, project: str | None, expected: str
) -> None:
    # The sender itself runs: "No agents" would be false.
    gateway = make(["mac", "linux"])
    gateway.route("mac", "GET", "/agents", agents("w1:p1"))
    gateway.route("linux", "GET", "/agents", agents())
    text = gateway.call(
        "emergency_broadcast", text="stop", sender="mac/w1:p1", project=project
    )[1]
    assert text == expected


def test_emergency_broadcast_says_it_is_not_for_one_agent(make) -> None:
    gateway = make(["mac"])
    response = rpc(gateway.client, "tools/list", {})
    (tool,) = [
        t
        for t in response.json()["result"]["tools"]
        if t["name"] == "emergency_broadcast"
    ]
    assert "Not for one-to-one messages" in tool["description"]


def test_every_tool_offers_a_sender(make) -> None:
    gateway = make(["mac"])
    tools = rpc(gateway.client, "tools/list", {}).json()["result"]["tools"]
    assert {t["name"] for t in tools if "sender" in t["inputSchema"]["properties"]} == {
        t["name"] for t in tools
    }


@pytest.mark.parametrize("sender", ["owner", "mac/w1:p1", "Claude", "", 42, None])
def test_a_sender_never_changes_or_fails_a_call(make, sender) -> None:
    gateway = make(["mac"])
    gateway.route("mac", "GET", "/agents", agents("w1:p1"))
    assert gateway.call("list_agents", sender=sender) == gateway.call("list_agents")
