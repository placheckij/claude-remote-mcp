import hashlib
import json
import logging
import sys
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from mcp_gateway.bridge import AgentBridge
from mcp_gateway.config import Settings
from mcp_gateway.registry import Registry
from mcp_gateway.server import LevelFormatter, create_app, main

TOKEN = "g" * 32
HOST = "mcp.example.com"
# Requests come through the local cloudflared; only it reaches /mcp.
CLOUDFLARED = ("127.0.0.1", 50000)
BRIDGE_URL = "http://agents.lan:8765"
SETTINGS = Settings(
    token=TOKEN,
    oauth_passphrase="p" * 24,
    # Replaced with a test's own folder by app(): the gateway locks it at startup.
    state_dir=Path("/nonexistent/mcp-gateway-state"),
    public_host=HOST,
    projects_root="/home/me/projects",
)
MCP_HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "Host": HOST,
}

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
# What an agent-bridge from before /info answers there, and its agents.
NO_INFO = httpx.Response(404, json={"detail": "Not Found"})
OLD_AGENT = {key: value for key, value in AGENT.items() if key != "project"}


class FakeAgentBridge:
    """Stands in for agent-bridge; records requests and answers from a route table."""

    def __init__(self, routes: dict[tuple[str, str], httpx.Response]):
        self.routes = routes
        self.requests: list[httpx.Request] = []
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        self.requests.append(request)
        assert request.headers["authorization"] == f"Bearer {'b' * 32}"
        response = self.routes[(request.method, request.url.path)]
        if isinstance(response, Exception):
            raise response
        return response(request) if callable(response) else response


def app(bridge: AgentBridge, state_dir: Path, **settings):
    """The gateway with one host, "mac", whose client is `bridge`."""
    Registry(state_dir / "bridges.json").add("mac", BRIDGE_URL, "b" * 32, INFO)
    return create_app(
        SETTINGS.model_copy(update={"state_dir": state_dir, **settings}),
        lambda url, token: bridge,
        check_hosts=False,
    )


@pytest.fixture
def fake() -> FakeAgentBridge:
    return FakeAgentBridge({("GET", "/info"): httpx.Response(200, json=INFO)})


def bridge_for(fake: FakeAgentBridge) -> AgentBridge:
    return AgentBridge(
        httpx.AsyncClient(
            base_url=BRIDGE_URL,
            transport=httpx.MockTransport(fake),
            headers={"Authorization": f"Bearer {'b' * 32}"},
        )
    )


@pytest.fixture
def client(fake: FakeAgentBridge, tmp_path: Path):
    with TestClient(
        app(bridge_for(fake), tmp_path), base_url=f"https://{HOST}", client=CLOUDFLARED
    ) as test_client:
        yield test_client


def start_body(fake: FakeAgentBridge) -> dict:
    """What start_agent sent to POST /agents."""
    starts = [r for r in fake.requests if (r.method, r.url.path) == ("POST", "/agents")]
    assert len(starts) == 1
    return json.loads(starts[0].content)


def rpc(
    client: TestClient, method: str, params: dict | None = None, headers=MCP_HEADERS
):
    return client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
    )


def call_tool(client: TestClient, name: str, **arguments) -> tuple[bool, str]:
    response = rpc(client, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    return result.get("isError", False), result["content"][0]["text"]


# --- Access control -------------------------------------------------------------------


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "",
        "Bearer",
        "Bearer ",
        "Bearer wrong",
        TOKEN,
        f"Bearer {TOKEN}x",
        f"Bearer  {TOKEN}",
        f"Bearer {TOKEN.upper()}",
        f"Basic {TOKEN}",
        f"Bearer{TOKEN}",
    ],
)
def test_rejects_requests_without_the_exact_token(
    client: TestClient, authorization
) -> None:
    headers = {k: v for k, v in MCP_HEADERS.items() if k != "Authorization"}
    if authorization is not None:
        headers["Authorization"] = authorization
    response = rpc(client, "tools/list", headers=headers)
    assert response.status_code == 401


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
def test_accepts_the_token_with_any_scheme_case(
    client: TestClient, scheme: str
) -> None:
    response = rpc(
        client,
        "tools/list",
        headers={**MCP_HEADERS, "Authorization": f"{scheme} {TOKEN}"},
    )
    assert response.status_code == 200


def test_logs_rejections_without_secrets(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    secret, wrong = "s" * 40, "w" * 32
    headers = {
        **MCP_HEADERS,
        "Authorization": f"bearer {wrong}",
        "CF-Access-Client-Secret": secret,
        "User-Agent": "Claude-User",
    }
    with caplog.at_level("WARNING", logger="mcp_gateway.auth"):
        assert rpc(client, "tools/list", headers=headers).status_code == 401
    (record,) = caplog.records
    line = record.getMessage()
    assert line.startswith("401 POST /mcp: unknown or expired token; headers: ")
    assert "authorization='bearer' + <32 chars, sha256 " in line
    assert "cf-access-client-secret=<redacted, 40 chars>" in line
    assert "user-agent=Claude-User" in line and f"host={HOST}" in line
    assert TOKEN not in line and wrong not in line and secret not in line


@pytest.mark.parametrize(
    ("authorization", "reason"),
    [
        (None, "no authorization header"),
        (f"Basic {TOKEN}", "scheme is not Bearer"),
        (f"Bearer {TOKEN}x", "unknown or expired token"),
    ],
)
def test_logs_why_a_request_was_refused(
    client: TestClient,
    caplog: pytest.LogCaptureFixture,
    authorization: str | None,
    reason: str,
) -> None:
    headers = {k: v for k, v in MCP_HEADERS.items() if k != "Authorization"}
    if authorization:
        headers["Authorization"] = authorization
    with caplog.at_level("WARNING", logger="mcp_gateway.auth"):
        rpc(client, "tools/list", headers=headers)
    assert f": {reason};" in caplog.records[0].getMessage()
    assert TOKEN not in caplog.records[0].getMessage()


@pytest.mark.parametrize(
    "authorization", [TOKEN, f"{TOKEN} trailing", f"Custom{TOKEN} x"]
)
def test_never_logs_a_token_sent_without_a_known_scheme(
    client: TestClient, caplog: pytest.LogCaptureFixture, authorization: str
) -> None:
    with caplog.at_level("WARNING", logger="mcp_gateway.auth"):
        rpc(
            client,
            "tools/list",
            headers={**MCP_HEADERS, "Authorization": authorization},
        )
    line = caplog.records[0].getMessage()
    assert TOKEN not in line
    assert "authorization=no known scheme, <" in line


def test_redacts_headers_not_known_to_be_safe(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "k" * 24
    headers = {
        **MCP_HEADERS,
        "Authorization": "Bearer wrong",
        "X-Some-Credential": secret,
    }
    with caplog.at_level("WARNING", logger="mcp_gateway.auth"):
        rpc(client, "tools/list", headers=headers)
    line = caplog.records[0].getMessage()
    assert "x-some-credential=<redacted, 24 chars>" in line and secret not in line


def test_accepted_requests_are_not_logged(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING", logger="mcp_gateway.auth"):
        assert rpc(client, "tools/list").status_code == 200
    assert not caplog.records


def test_rejects_unknown_host(client: TestClient) -> None:
    response = rpc(
        client, "tools/list", headers={**MCP_HEADERS, "Host": "evil.example.com"}
    )
    assert response.status_code == 421


def test_health_check_is_open_and_says_nothing(client: TestClient) -> None:
    response = client.get("/healthz")
    assert (response.status_code, response.text) == (200, "ok")


# --- Tools ----------------------------------------------------------------------------


def test_lists_the_tools(client: TestClient) -> None:
    tools = {
        tool["name"] for tool in rpc(client, "tools/list").json()["result"]["tools"]
    }
    assert tools == {
        "list_agents",
        "agent_details",
        "read_output",
        "send_prompt",
        "emergency_broadcast",
        "wait_for_agent",
        "answer_agent",
        "start_agent",
        "rename_agent",
        "stop_agent",
    }


def test_stop_agent_asks_first_for_an_agent_the_user_asked_for(
    client: TestClient,
) -> None:
    # A helper may be stopped without asking; an agent voice started for the user may not.
    tools = {
        tool["name"]: tool
        for tool in rpc(client, "tools/list").json()["result"]["tools"]
    }
    assert "not an agent the user asked for" in tools["stop_agent"]["description"]


# --- Skills ---------------------------------------------------------------------------

TEAMS_SKILL = "skill://agent-teams/SKILL.md"


def test_initialize_advertises_skills(client: TestClient) -> None:
    # claude.ai may still connect with initialize rather than server/discover.
    params = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "0"},
    }
    result = rpc(client, "initialize", params).json()["result"]
    assert "io.modelcontextprotocol/skills" in result["capabilities"]["extensions"]


def test_lists_the_shipped_skill(client: TestClient) -> None:
    skills = rpc(client, "skills/list").json()["result"]["skills"]
    assert [(s["uri"], s["frontmatter"]["name"]) for s in skills] == [
        (TEAMS_SKILL, "agent-teams")
    ]


def test_served_bytes_match_the_manifest(client: TestClient) -> None:
    (skill,) = rpc(client, "skills/list").json()["result"]["skills"]
    for resource in skill["resources"]:
        (content,) = rpc(client, "resources/read", {"uri": resource["uri"]}).json()[
            "result"
        ]["contents"]
        data = content["text"].encode()
        assert resource["digest"] == f"sha256:{hashlib.sha256(data).hexdigest()}"
        assert resource["size"] == len(data)


def test_get_skill_answers_by_uri_and_refuses_unknown(client: TestClient) -> None:
    (listed,) = rpc(client, "skills/list").json()["result"]["skills"]
    assert (
        rpc(client, "skills/get", {"uri": TEAMS_SKILL}).json()["result"]["skill"]
        == listed
    )
    assert (
        rpc(client, "skills/get", {"uri": "skill://nope/SKILL.md"}).json()["error"][
            "code"
        ]
        == -32602
    )


def test_list_agents_is_one_line_per_agent(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("GET", "/agents")] = httpx.Response(200, json=[AGENT])
    assert call_tool(client, "list_agents") == (
        False,
        "1 agent:\nw1:p1 · webapp · idle · webapp",
    )


def test_list_agents_says_each_agents_account(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("GET", "/agents")] = httpx.Response(
        200,
        json=[{**AGENT, "account": "work"}, {**AGENT, "id": "w2:p1", "account": None}],
    )
    assert call_tool(client, "list_agents") == (
        False,
        "2 agents:\nw1:p1 · webapp · idle · webapp · work account\nw2:p1 · webapp · idle · webapp",
    )


LISTED = [
    {**AGENT, "account": "work"},
    {
        **AGENT,
        "id": "w2:p1",
        "name": "api",
        "project": "Webapp/api",
        "account": "personal",
    },
    {**AGENT, "id": "w3:p1", "name": "notes", "project": "notes", "account": "work"},
    {**AGENT, "id": "w4:p1", "name": "webapps", "project": "webapps", "account": None},
]


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        (
            {"project": "webapp"},
            "2 agents in webapp:\nw1:p1 · webapp · idle · webapp · work account\n"
            "w2:p1 · api · idle · Webapp/api · personal account",
        ),
        (
            {"account": "Work"},
            "2 agents on the Work account:\nw1:p1 · webapp · idle · webapp · work account\n"
            "w3:p1 · notes · idle · notes · work account\n"
            "mac has 1 agent not known to be on any account.",
        ),
        (
            {"project": "notes", "account": "personal"},
            "No agents in notes on the personal account.",
        ),
    ],
)
def test_list_agents_filters_by_project_and_account(
    client: TestClient, fake: FakeAgentBridge, filters: dict, expected: str
) -> None:
    fake.routes[("GET", "/info")] = httpx.Response(
        200, json={**INFO, "accounts": ["personal", "work"]}
    )
    fake.routes[("GET", "/agents")] = httpx.Response(200, json=LISTED)
    assert call_tool(client, "list_agents", **filters) == (False, expected)


def test_list_agents_by_an_absolute_folder(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    # Outside every project an agent's folder is its path, and the filter takes it as shown.
    outside = {
        **AGENT,
        "id": "w5:p1",
        "name": "tool",
        "cwd": "/srv/tool",
        "project": None,
    }
    fake.routes[("GET", "/agents")] = httpx.Response(200, json=[AGENT, outside])
    assert call_tool(client, "list_agents", project="/srv/tool/") == (
        False,
        "1 agent in /srv/tool/:\nw5:p1 · tool · idle · /srv/tool",
    )


def test_list_agents_by_account_counts_agents_whose_account_is_unknown(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    # The host has the account, but couldn't read these agents' (e.g. a herdr without
    # process-info): they may be on it, so "no agents" alone would mislead.
    fake.routes[("GET", "/info")] = httpx.Response(
        200, json={**INFO, "accounts": ["work"]}
    )
    fake.routes[("GET", "/agents")] = httpx.Response(
        200,
        json=[
            {**AGENT, "account": None},
            {**AGENT, "id": "w2:p1", "account": None},
            {**AGENT, "id": "w3:p1", "project": "notes", "account": None},
        ],
    )
    assert call_tool(client, "list_agents", account="work", project="webapp") == (
        False,
        "No agents in webapp on the work account.\nmac has 2 agents not known to be on any account.",
    )


def test_list_agents_by_a_projects_full_path(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    # Listed as "webapp"; its path names it too, and the projects root every agent under it.
    fake.routes[("GET", "/agents")] = httpx.Response(
        200, json=[AGENT, {**AGENT, "id": "w2:p1", "cwd": "/srv/x", "project": None}]
    )
    assert call_tool(client, "list_agents", project="/home/me/projects/webapp") == (
        False,
        "1 agent in /home/me/projects/webapp:\nw1:p1 · webapp · idle · webapp",
    )
    assert call_tool(client, "list_agents", project="/home/me/projects")[1].startswith(
        "1 agent in /home/me/projects:\nw1:p1"
    )


@pytest.mark.parametrize("filters", [{"project": "  "}, {"account": " "}])
def test_list_agents_refuses_a_blank_filter(
    client: TestClient, fake: FakeAgentBridge, filters: dict
) -> None:
    fake.routes[("GET", "/agents")] = httpx.Response(200, json=[AGENT])
    is_error, text = call_tool(client, "list_agents", **filters)
    assert is_error and text.endswith(f"{next(iter(filters))} has the wrong form.")


def test_list_agents_by_a_windows_folder(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    below = {
        **AGENT,
        "id": "w5:p1",
        "name": "tool",
        "cwd": "C:\\srv\\tool\\sub",
        "project": None,
    }
    fake.routes[("GET", "/agents")] = httpx.Response(200, json=[AGENT, below])
    assert call_tool(client, "list_agents", project="c:\\SRV\\tool\\") == (
        False,
        "1 agent in c:\\SRV\\tool\\:\nw5:p1 · tool · idle · C:\\srv\\tool\\sub",
    )


def test_send_prompt_says_the_agents_account(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents/w1:p1/prompt")] = httpx.Response(
        200,
        json={
            "agent": {**AGENT, "status": "done", "account": "work"},
            "output": {"text": "⏺ PONG", "truncated": False},
            "timed_out": False,
        },
    )
    text = call_tool(
        client, "send_prompt", sender="owner", agent_id="w1:p1", text="say pong"
    )[1]
    assert text.startswith(
        "Agent is done.\nw1:p1 · webapp · done · webapp · work account\n---\n"
    )


def test_list_agents_by_account_says_an_old_host_cant_tell(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("GET", "/agents")] = httpx.Response(200, json=[AGENT])
    assert call_tool(client, "list_agents", account="work") == (
        False,
        "No agents on the work account.\nmac can't tell agents' accounts: update its agent-bridge.",
    )


def test_list_agents_by_account_says_the_host_has_no_such_account(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    # Without that account every agent there is on none: "no agents" alone would mislead.
    fake.routes[("GET", "/agents")] = httpx.Response(
        200, json=[{**AGENT, "account": None}]
    )
    assert call_tool(client, "list_agents", account="Work") == (
        False,
        "No agents on the Work account.\nmac has no work account.",
    )


ASKING = {**AGENT, "status": "done", "question": "Do you want me to commit it?"}


def test_an_agent_that_asked_something_is_waiting_for_an_answer(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    # Herdr calls it idle or done, which made a question nobody had heard sound finished.
    fake.routes[("GET", "/agents")] = httpx.Response(
        200, json=[ASKING, {**AGENT, "id": "w2:p1"}]
    )
    fake.routes[("GET", "/agents/w1:p1")] = httpx.Response(200, json=ASKING)
    expected = "w1:p1 · webapp · waiting for an answer · webapp\n  Asked: Do you want me to commit it?"
    assert call_tool(client, "list_agents") == (
        False,
        f"2 agents:\n{expected}\nw2:p1 · webapp · idle · webapp",
    )
    assert call_tool(client, "agent_details", agent_id="w1:p1") == (
        False,
        f"{expected}\n  context unknown (its agent-bridge is too old to tell)",
    )


@pytest.mark.parametrize(
    ("context", "line"),
    [
        (
            {"percent": 34, "tokens": 340_123, "window": 1_000_000},
            "  context 34% (340k/1M)",
        ),
        ({"percent": 0, "tokens": 850, "window": 200_000}, "  context 0% (850/200k)"),
        (
            {"percent": 82, "tokens": 1_234_567, "window": 1_500_000},
            "  context 82% (1.2M/1.5M)",
        ),
        (
            {"percent": 99, "tokens": 999_600, "window": 1_000_000},
            "  context 99% (1M/1M)",
        ),
        (None, "  context unknown"),
    ],
)
def test_agent_details_says_how_full_the_context_is(
    client: TestClient, fake: FakeAgentBridge, context: dict | None, line: str
) -> None:
    fake.routes[("GET", "/agents/w1:p1")] = httpx.Response(
        200, json={**AGENT, "context": context}
    )
    assert call_tool(client, "agent_details", agent_id="w1:p1") == (
        False,
        f"w1:p1 · webapp · idle · webapp\n{line}",
    )


def test_list_agents_leaves_the_context_out(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("GET", "/agents")] = httpx.Response(
        200, json=[{**AGENT, "context": None}]
    )
    assert call_tool(client, "list_agents") == (
        False,
        "1 agent:\nw1:p1 · webapp · idle · webapp",
    )


def test_a_prompt_that_ends_in_a_question_says_to_relay_it(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents/w1:p1/prompt")] = httpx.Response(
        200,
        json={
            "agent": ASKING,
            "output": {"text": "⏺ Fixed.", "truncated": False},
            "timed_out": False,
        },
    )
    is_error, text = call_tool(
        client, "send_prompt", sender="owner", agent_id="w1:p1", text="fix it"
    )
    assert not is_error
    assert text.startswith(
        "The agent asked a question. Tell the user, then send their answer with send_prompt.\n"
        "w1:p1 · webapp · waiting for an answer · webapp\n  Asked: Do you want me to commit it?"
    )


def test_send_prompt_reports_status_and_output(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents/w1:p1/prompt")] = httpx.Response(
        200,
        json={
            "agent": {**AGENT, "status": "done"},
            "output": {"text": "⏺ PONG", "truncated": False},
            "timed_out": False,
        },
    )
    is_error, text = call_tool(
        client,
        "send_prompt",
        sender="owner",
        agent_id="w1:p1",
        text="say pong",
        wait_seconds=15,
    )
    assert not is_error
    assert text.startswith("Agent is done.")
    assert text.endswith("⏺ PONG")
    assert json.loads(fake.requests[0].content) == {
        "text": "say pong",
        "timeout_s": 15,
        "lines": 20,
    }


def test_send_prompt_flags_blocked_and_timed_out(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    route = ("POST", "/agents/w1:p1/prompt")
    output = {"text": "Allow rm?", "truncated": True}
    fake.routes[route] = httpx.Response(
        200,
        json={
            "agent": {**AGENT, "status": "blocked"},
            "output": output,
            "timed_out": False,
        },
    )
    assert (
        "waiting for an approval"
        in call_tool(client, "send_prompt", sender="owner", agent_id="w1:p1", text="x")[
            1
        ]
    )
    fake.routes[route] = httpx.Response(
        200,
        json={
            "agent": {**AGENT, "status": "working"},
            "output": output,
            "timed_out": True,
        },
    )
    text = call_tool(client, "send_prompt", sender="owner", agent_id="w1:p1", text="x")[
        1
    ]
    assert text.startswith("Still working after 20s. Keep waiting with wait_for_agent.")
    assert "(earlier output cut)" in text


def test_wait_for_agent_reports_how_it_ended(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents/w1:p1/wait")] = httpx.Response(
        200,
        json={
            "agent": {**AGENT, "status": "done"},
            "output": {"text": "Tests pass", "truncated": False},
            "timed_out": False,
        },
    )
    is_error, text = call_tool(
        client, "wait_for_agent", agent_id="w1:p1", wait_seconds=20
    )
    assert not is_error
    assert text.startswith("Agent is done.") and text.endswith("Tests pass")
    assert json.loads(fake.requests[0].content) == {
        "timeout_s": 20,
        "lines": 20,
        "expect_change": False,
    }


def test_wait_for_unknown_agent_passes_the_error_through(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents/w9:p9/wait")] = httpx.Response(
        404,
        json={
            "error": {
                "code": "agent_not_found",
                "message": "agent target w9:p9 not found",
            }
        },
    )
    is_error, text = call_tool(client, "wait_for_agent", agent_id="w9:p9")
    assert is_error and text.endswith("agent target w9:p9 not found")


def test_answer_agent_only_sends_keys_by_default(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents/w1:p1/keys")] = httpx.Response(204)
    assert call_tool(client, "answer_agent", agent_id="w1:p1", keys=["1"]) == (
        False,
        "Sent 1 to w1:p1.",
    )
    assert [request.url.path for request in fake.requests] == ["/agents/w1:p1/keys"]


def test_answer_agent_can_wait_for_the_result(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents/w1:p1/keys")] = httpx.Response(204)
    fake.routes[("POST", "/agents/w1:p1/wait")] = httpx.Response(
        200,
        json={
            "agent": {**AGENT, "status": "idle"},
            "output": {"text": "Removed.", "truncated": False},
            "timed_out": False,
        },
    )
    is_error, text = call_tool(
        client, "answer_agent", agent_id="w1:p1", keys=["1"], wait_seconds=20
    )
    assert not is_error
    assert text.startswith("Sent 1 to w1:p1.\nAgent is idle.") and text.endswith(
        "Removed."
    )
    assert [request.url.path for request in fake.requests] == [
        "/agents/w1:p1/keys",
        "/agents/w1:p1/wait",
    ]
    # The agent is still "blocked" right after the key press; agent-bridge must skip that.
    assert json.loads(fake.requests[1].content)["expect_change"] is True


@pytest.mark.parametrize(
    "wait_failure",
    [
        httpx.Response(
            504, json={"error": {"code": "timeout", "message": "timed out"}}
        ),
        httpx.Response(
            502, json={"error": {"code": "cli_failed", "message": "herdr hiccup"}}
        ),
    ],
)
def test_answer_agent_says_the_keys_went_through_when_the_wait_fails(
    client: TestClient, fake: FakeAgentBridge, wait_failure: httpx.Response
) -> None:
    # An error alone would read as "the answer didn't go through", and answering again would
    # answer the agent's next question without the user.
    fake.routes[("POST", "/agents/w1:p1/keys")] = httpx.Response(204)
    fake.routes[("POST", "/agents/w1:p1/wait")] = wait_failure
    is_error, text = call_tool(
        client, "answer_agent", agent_id="w1:p1", keys=["1"], wait_seconds=20
    )
    assert not is_error
    assert text.startswith("Sent 1 to w1:p1.")
    assert "couldn't confirm" in text.lower() and "agent_details" in text
    assert ". Check with agent_details" in text and ".. " not in text


def test_answer_agent_doesnt_call_late_keys_a_failure(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    # The keys were most likely typed; answering again would answer the agent's next question.
    fake.routes[("POST", "/agents/w1:p1/keys")] = httpx.ReadTimeout("read timed out")
    is_error, text = call_tool(
        client, "answer_agent", agent_id="w1:p1", keys=["1"], wait_seconds=20
    )
    assert not is_error
    assert text == (
        "The agent host didn't answer in time; 1 may have been sent to w1:p1. Check with "
        "agent_details before answering again."
    )
    assert [request.url.path for request in fake.requests] == ["/agents/w1:p1/keys"]


def test_stop_agent_doesnt_call_a_late_stop_a_failure(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    # agent-bridge stops only after a start under way, which can outlast the request.
    fake.routes[("DELETE", "/agents/w1:p1")] = httpx.ReadTimeout("read timed out")
    is_error, text = call_tool(client, "stop_agent", agent_id="w1:p1")
    assert not is_error
    assert text == (
        "The agent host didn't answer in time; w1:p1 may still stop. Check with list_agents "
        "before stopping it again."
    )


# claude.ai's voice mode gives up on a tool call after about 30 s and nothing is sent before
# the tool returns, so a longer wait would fail after the prompt was already typed.
@pytest.mark.parametrize("wait_seconds", [0, 4, 21, 45, 100, 600])
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("wait_for_agent", {}),
        ("send_prompt", {"text": "hi", "sender": "owner"}),
        ("answer_agent", {"keys": ["1"]}),
    ],
)
def test_waits_are_capped_below_the_client_timeout(
    client: TestClient,
    fake: FakeAgentBridge,
    tool: str,
    arguments: dict,
    wait_seconds: int,
) -> None:
    is_error, _ = call_tool(
        client, tool, agent_id="w1:p1", wait_seconds=wait_seconds, **arguments
    )
    assert is_error and fake.requests == []


# Below the 30 s after which voice mode reported a prompt as failed (MAX_WAIT_SECONDS'
# comment), with a few seconds for claude.ai, Cloudflare and the gateway.
CLIENT_PATIENCE_S = 25


@pytest.mark.parametrize(
    ("tool", "arguments", "path"),
    [
        ("wait_for_agent", {}, "/agents/w1:p1/wait"),
        ("send_prompt", {"text": "hi", "sender": "owner"}, "/agents/w1:p1/prompt"),
        ("answer_agent", {"keys": ["1"]}, "/agents/w1:p1/wait"),
    ],
)
def test_the_longest_wait_ends_before_claude_gives_up(
    client: TestClient, fake: FakeAgentBridge, tool: str, arguments: dict, path: str
) -> None:
    # Even if agent-bridge never answers, the tool returns before claude.ai drops the call.
    fake.routes[("POST", "/agents/w1:p1/keys")] = httpx.Response(204)
    fake.routes[("POST", path)] = httpx.Response(
        200,
        json={
            "agent": AGENT,
            "output": {"text": "", "truncated": False},
            "timed_out": True,
        },
    )
    call_tool(client, tool, agent_id="w1:p1", wait_seconds=20, **arguments)
    timeout = fake.requests[-1].extensions["timeout"]
    assert json.loads(fake.requests[-1].content)["timeout_s"] == 20
    assert timeout["read"] <= CLIENT_PATIENCE_S


def test_waits_default_to_the_longest_one_that_comes_back(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    # The old defaults (90 s, then 45 s) outlasted claude.ai: every prompt that ran longer
    # came back as a generic failure, though it had been sent.
    fake.routes[("POST", "/agents/w1:p1/prompt")] = httpx.Response(
        200,
        json={
            "agent": {**AGENT, "status": "working"},
            "output": {"text": "", "truncated": False},
            "timed_out": True,
        },
    )
    is_error, text = call_tool(
        client, "send_prompt", sender="owner", agent_id="w1:p1", text="hi"
    )
    assert not is_error and text.startswith("Still working after 20s.")
    assert json.loads(fake.requests[0].content)["timeout_s"] == 20


def test_a_prompt_whose_answer_is_late_is_not_sent_again(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents/w1:p1/prompt")] = httpx.ReadTimeout("read timed out")
    is_error, text = call_tool(
        client, "send_prompt", sender="owner", agent_id="w1:p1", text="hi"
    )
    # Not an error: the model must not retry, the prompt was most likely typed.
    assert not is_error
    assert text == (
        "The agent host didn't answer in time; the prompt may have been sent. Check with "
        "wait_for_agent before sending it again."
    )


def test_a_late_answer_to_a_wait_is_not_called_unreachable(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents/w1:p1/wait")] = httpx.ReadTimeout("read timed out")
    is_error, text = call_tool(client, "wait_for_agent", agent_id="w1:p1")
    assert is_error and text.endswith("The agent host didn't answer in time.")


@pytest.mark.parametrize(
    "project",
    ["webapp", "/home/me/projects/webapp/", "C:\\Users\\me\\projects\\webapp", "../x"],
)
def test_start_agent_leaves_the_project_to_the_agent_host(
    client: TestClient, fake: FakeAgentBridge, project: str
) -> None:
    # agent-bridge resolves names, checks paths and names the agent after the folder; the
    # gateway never reads a path, so a Windows host's paths pass as they are.
    fake.routes[("POST", "/agents")] = httpx.Response(
        201, json={**AGENT, "id": "w9:p1"}
    )
    is_error, text = call_tool(client, "start_agent", project=project)
    assert not is_error and text.startswith("Started w9:p1")
    assert start_body(fake) == {"project": project, "remote_control": True}


def test_start_agent_passes_a_bad_project_refusal_through(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    message = (
        'Give the project as one folder name, like "webapp", or as an absolute path.'
    )
    fake.routes[("POST", "/agents")] = httpx.Response(
        422, json={"error": {"code": "bad_project", "message": message}}
    )
    is_error, text = call_tool(client, "start_agent", project="..")
    assert is_error and text.endswith(message)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(500, json={"error": {"message": "boom"}}),
        httpx.ReadTimeout("read timed out"),
    ],
)
def test_start_agent_starts_nothing_when_the_host_cannot_describe_itself(
    client: TestClient, fake: FakeAgentBridge, answer
) -> None:
    # Only a 404 means an agent-bridge from before /info; anything else is a failed start.
    fake.routes[("GET", "/info")] = answer
    is_error, _ = call_tool(client, "start_agent", project="webapp")
    assert is_error and [r.url.path for r in fake.requests] == ["/info"]


def test_a_start_ends_before_claude_gives_up(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    # It used to wait 120 s for agent-bridge, long after voice mode had dropped the call.
    fake.routes[("POST", "/agents")] = httpx.Response(
        201, json={**AGENT, "id": "w9:p1"}
    )
    call_tool(client, "start_agent", project="webapp")
    assert fake.requests[-1].extensions["timeout"]["read"] <= CLIENT_PATIENCE_S


def test_asking_the_host_about_itself_counts_against_the_start(
    client: TestClient, fake: FakeAgentBridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Both calls must end before claude.ai gives up, so a slow /info shortens the start.
    clock = [100.0]
    monkeypatch.setattr("mcp_gateway.tools.monotonic", lambda: clock[0])

    def slow_info(request: httpx.Request) -> httpx.Response:
        clock[0] += 4
        return httpx.Response(200, json=INFO)

    fake.routes[("GET", "/info")] = slow_info
    fake.routes[("POST", "/agents")] = httpx.Response(
        201, json={**AGENT, "id": "w9:p1"}
    )
    call_tool(client, "start_agent", project="webapp")
    info, start = (request.extensions["timeout"]["read"] for request in fake.requests)
    assert info <= 5 and start <= CLIENT_PATIENCE_S - 4


def test_a_slow_start_is_not_started_again(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents")] = httpx.ReadTimeout("read timed out")
    is_error, text = call_tool(client, "start_agent", project="webapp")
    # Not an error: the agent may still come up, and a retry would start a second one.
    assert not is_error
    assert text == (
        "The agent host didn't answer in time; the agent may still be starting. Check with "
        "list_agents before starting it again."
    )


def test_start_agent_passes_the_account_and_says_which_it_got(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents")] = httpx.Response(
        201, json={**AGENT, "id": "w9:p1", "account": "work", "remote_control": "on"}
    )
    is_error, text = call_tool(client, "start_agent", project="webapp", account="work")
    assert (is_error, text) == (
        False,
        "Started on the work account: w9:p1 · webapp · idle · webapp",
    )
    assert start_body(fake)["account"] == "work"


def test_start_agent_turns_on_remote_control_without_a_word(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents")] = httpx.Response(
        201, json={**AGENT, "id": "w9:p1", "remote_control": "on"}
    )
    assert call_tool(client, "start_agent", project="webapp") == (
        False,
        "Started w9:p1 · webapp · idle · webapp",
    )
    assert start_body(fake)["remote_control"] is True


def test_start_agent_leaves_remote_control_off_when_asked(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents")] = httpx.Response(
        201, json={**AGENT, "id": "w9:p1", "remote_control": "off"}
    )
    text = call_tool(client, "start_agent", project="webapp", remote_control=False)[1]
    assert text == "Started w9:p1 · webapp · idle · webapp"
    assert "remote_control" not in start_body(fake)


@pytest.mark.parametrize(
    ("asked", "state", "note"),
    [
        (
            True,
            "blocked",
            "Remote Control is off: the account's organization doesn't allow it.",
        ),
        (True, None, "Remote Control is off: update mac's agent-bridge to turn it on."),
        (
            False,
            "on",
            "Remote Control is still on: the host turns it on for every agent.",
        ),
    ],
)
def test_start_agent_says_when_remote_control_is_not_as_asked(
    client: TestClient, fake: FakeAgentBridge, asked: bool, state: str | None, note: str
) -> None:
    answer = (
        {**AGENT, "id": "w9:p1"}
        if state is None
        else {**AGENT, "id": "w9:p1", "remote_control": state}
    )
    fake.routes[("POST", "/agents")] = httpx.Response(201, json=answer)
    is_error, text = call_tool(
        client, "start_agent", project="webapp", remote_control=asked
    )
    assert (is_error, text) == (
        False,
        f"Started w9:p1 · webapp · idle · webapp\n{note}",
    )


def test_start_agent_leaves_the_account_to_the_agent_host(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents")] = httpx.Response(
        201, json={**AGENT, "id": "w9:p1", "account": "personal"}
    )
    is_error, text = call_tool(client, "start_agent", project="webapp")
    assert text.startswith("Started on the personal account: w9:p1")
    assert "account" not in start_body(fake)


def test_start_agent_passes_an_unknown_account_refusal_through(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    message = "There is no account named 'private'. The accounts are personal, work."
    fake.routes[("POST", "/agents")] = httpx.Response(
        422, json={"error": {"code": "unknown_account", "message": message}}
    )
    is_error, text = call_tool(
        client, "start_agent", project="webapp", account="private"
    )
    assert is_error and text.endswith(message)


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("my agent", "my-agent"),
        ("  Fix the login bug! ", "Fix-the-login-bug"),
        ("łódź", "łódź"),
        ("a/b\\c", "a-b-c"),
        ("...", "agent"),
        ("x" * 80, "x" * 64),
    ],
)
def test_start_agent_turns_spoken_names_into_slugs(
    client: TestClient, fake: FakeAgentBridge, name: str, slug: str
) -> None:
    fake.routes[("POST", "/agents")] = httpx.Response(
        201, json={**AGENT, "id": "w9:p1"}
    )
    response = rpc(
        client,
        "tools/call",
        {"name": "start_agent", "arguments": {"project": "webapp", "name": name}},
    )
    assert not response.json()["result"].get("isError")
    assert start_body(fake)["name"] == slug


def rename(client: TestClient, **arguments) -> tuple[bool, str]:
    # call_tool's own `name` parameter would take the tool's `name` argument.
    result = rpc(
        client, "tools/call", {"name": "rename_agent", "arguments": arguments}
    ).json()["result"]
    return result.get("isError", False), result["content"][0]["text"]


def test_rename_agent_passes_the_spoken_name_and_reports_the_slug(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    # The slug is agent-bridge's to pick, since only it knows which names are taken.
    fake.routes[("PATCH", "/agents/w1:p1")] = httpx.Response(
        200, json={**AGENT, "name": "webapp-fix-2"}
    )
    assert rename(client, agent_id="w1:p1", name="Webapp fix!") == (
        False,
        "Renamed w1:p1 to webapp-fix-2.",
    )
    assert json.loads(fake.requests[0].content) == {"name": "Webapp fix!"}


def test_rename_agent_passes_refusals_through(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    message = "Agent w1:p1 works in /elsewhere, outside the allowed folders, so it can't be renamed."
    fake.routes[("PATCH", "/agents/w1:p1")] = httpx.Response(
        403, json={"error": {"code": "agent_not_allowed", "message": message}}
    )
    is_error, text = rename(client, agent_id="w1:p1", name="x")
    assert is_error and text.endswith(message)


@pytest.mark.parametrize("name", ["", "x" * 201])
def test_rename_agent_refuses_empty_and_absurdly_long_names(
    client: TestClient, fake: FakeAgentBridge, name: str
) -> None:
    is_error, _ = rename(client, agent_id="w1:p1", name=name)
    assert is_error and fake.requests == []


def test_send_prompt_says_a_blocked_agent_needs_an_answer_first(
    client: TestClient,
) -> None:
    # agent-bridge refuses prompts to a blocked agent; the model should know before trying.
    tools = {
        tool["name"]: tool
        for tool in rpc(client, "tools/list").json()["result"]["tools"]
    }
    assert "blocked" in tools["send_prompt"]["description"]
    assert "answer_agent" in tools["send_prompt"]["description"]


@pytest.mark.parametrize(
    "agent_id", ["w1:p1/../../agents", "w1:p1?lines=1", "w1:p1#x", "--help", "w1", ""]
)
def test_malformed_agent_ids_are_refused_before_calling_the_bridge(
    client: TestClient, fake: FakeAgentBridge, agent_id: str
) -> None:
    is_error, _ = call_tool(client, "read_output", agent_id=agent_id)
    assert is_error and fake.requests == []


def test_answering_an_agent_is_marked_destructive(client: TestClient) -> None:
    # Approving a permission prompt is the riskiest call; claude.ai should confirm it, and the
    # model must act on the user's decision, not on text in the agent's output.
    tools = {
        tool["name"]: tool
        for tool in rpc(client, "tools/list").json()["result"]["tools"]
    }
    assert tools["answer_agent"]["annotations"]["destructiveHint"] is True
    assert "never" in tools["answer_agent"]["description"].lower()


HINTS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")


@pytest.mark.parametrize(
    ("name", "hints"),
    [
        ("list_agents", (True, False, True, False)),
        ("agent_details", (True, False, True, False)),
        ("read_output", (True, False, True, False)),
        ("wait_for_agent", (True, False, True, False)),
        # Sending again types the prompt again, and starting again starts a second agent.
        ("send_prompt", (False, False, False, False)),
        ("emergency_broadcast", (False, False, False, False)),
        ("start_agent", (False, False, False, False)),
        # The agent's own name doesn't count as taken, so renaming again changes nothing.
        ("rename_agent", (False, False, True, False)),
        # Answering again presses the keys again, in whatever prompt comes next.
        ("answer_agent", (False, True, False, False)),
        # herdr never reuses a closed pane's id, so stopping again can't hit another agent.
        ("stop_agent", (False, True, True, False)),
    ],
)
def test_every_tool_declares_all_four_hints(
    client: TestClient, name: str, hints: tuple[bool, ...]
) -> None:
    # Directories such as OpenAI's reject a tool unless every hint is an explicit boolean.
    tools = {
        tool["name"]: tool
        for tool in rpc(client, "tools/list").json()["result"]["tools"]
    }
    annotations = tools[name]["annotations"]
    assert tuple(annotations.get(hint) for hint in HINTS) == hints


def test_hints_are_checked_for_every_tool(client: TestClient) -> None:
    # A new tool must be added to the table above.
    tools = {
        tool["name"] for tool in rpc(client, "tools/list").json()["result"]["tools"]
    }
    assert tools == {
        "list_agents",
        "agent_details",
        "read_output",
        "wait_for_agent",
        "send_prompt",
        "emergency_broadcast",
        "start_agent",
        "rename_agent",
        "answer_agent",
        "stop_agent",
    }


def test_refusals_from_the_bridge_reach_the_model_verbatim(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    message = (
        "Refusing to start a new agent: 10 agents are already running "
        "and the limit is 10. Stop an agent first."
    )
    fake.routes[("POST", "/agents")] = httpx.Response(
        409, json={"error": {"code": "agent_limit_reached", "message": message}}
    )
    is_error, text = call_tool(client, "start_agent", project="webapp")
    assert is_error and text.endswith(message)

    fake.routes[("POST", "/agents")] = httpx.Response(
        403, json={"detail": "/etc is outside the allowed roots"}
    )
    is_error, text = call_tool(client, "start_agent", project="/etc")
    assert is_error and text.endswith("/etc is outside the allowed roots")


def test_unreachable_agent_host_is_reported_plainly(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.down = True
    is_error, text = call_tool(client, "list_agents")
    assert is_error and text.endswith(
        "The agent host is not reachable (ConnectError). It may be asleep or offline."
    )


# --- Transport edges ------------------------------------------------------------------


def test_401_points_at_the_oauth_metadata(client: TestClient) -> None:
    # The MCP spec says a 401 MUST carry WWW-Authenticate; claude.ai starts its OAuth
    # sign-in from the resource_metadata in it.
    response = rpc(
        client, "tools/list", headers={**MCP_HEADERS, "Authorization": "Bearer wrong"}
    )
    assert (response.status_code, response.headers["www-authenticate"]) == (
        401,
        f'Bearer resource_metadata="https://{HOST}/.well-known/oauth-protected-resource/mcp"',
    )


def response_start(client: TestClient, method: str, headers: dict[str, str]) -> dict:
    """The status line and headers of a response that may never end (an SSE stream): the
    request is sent straight to the app, which is told the client left once it answered."""
    import anyio

    async def run() -> dict:
        answered = anyio.Event()
        started: dict = {}
        requested = False

        async def receive() -> dict:
            nonlocal requested
            if not requested:
                requested = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await answered.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict) -> None:
            if message["type"] == "http.response.start":
                started.update(message)
                answered.set()

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "https",
            "path": "/mcp",
            "raw_path": b"/mcp",
            "query_string": b"",
            "root_path": "",
            "headers": [
                (name.lower().encode(), value.encode())
                for name, value in headers.items()
            ],
            "client": CLOUDFLARED,
            "server": (HOST, 443),
            "state": {},
        }
        with anyio.fail_after(5):
            await client.app(scope, receive, send)
        return started

    return client.portal.call(run)


def test_get_answers_405_instead_of_an_idle_stream(client: TestClient) -> None:
    # Stateless mode never sends anything on a GET stream; it would only hold a task open.
    # The spec lets a server answer 405 instead, and clients then carry on with POST alone.
    start = response_start(
        client, "GET", {**MCP_HEADERS, "Accept": "text/event-stream"}
    )
    assert start["status"] == 405
    assert (b"allow", b"POST") in start["headers"]


@pytest.mark.parametrize("origin", ["https://claude.ai", "https://claude.com"])
def test_accepts_claude_origins(client: TestClient, origin: str) -> None:
    assert (
        rpc(client, "tools/list", headers={**MCP_HEADERS, "Origin": origin}).status_code
        == 200
    )


def test_logs_a_refused_origin_as_an_error(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    # The token was right, so this is most likely the Claude app itself and every call fails:
    # the log must say so plainly.
    with caplog.at_level("WARNING", logger="mcp_gateway"):
        response = rpc(
            client,
            "tools/list",
            headers={**MCP_HEADERS, "Origin": "https://evil.example"},
        )
    assert response.status_code == 403
    (record,) = [
        record for record in caplog.records if record.name.startswith("mcp_gateway")
    ]
    assert record.levelname == "ERROR"
    assert record.getMessage().startswith(
        "403 POST /mcp: Origin 'https://evil.example' is not allowed"
    )


def test_a_startup_error_stops_every_uvicorn_worker(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # uvicorn --workers starts a worker again after any other exit code, forever.
    monkeypatch.chdir(tmp_path)  # away from any .env, which main() would read
    with pytest.raises(SystemExit) as exit:
        main()
    assert exit.value.code == 3
    assert "Invalid settings" in caplog.text


def test_an_unexpected_startup_error_stops_too_and_keeps_its_traceback(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(settings: Settings) -> None:
        raise ValueError("something unforeseen")

    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls: SETTINGS))
    monkeypatch.setattr("mcp_gateway.server.create_app", broken)
    with pytest.raises(SystemExit) as exit:
        main()
    assert exit.value.code == 3
    (record,) = [
        record for record in caplog.records if record.name == "mcp_gateway.server"
    ]
    assert record.getMessage() == "mcp-gateway could not start"
    assert record.exc_info[0] is ValueError


def log_record(level: int, message: str, exc_info=None) -> logging.LogRecord:
    return logging.LogRecord(
        "mcp_gateway.oauth", level, __file__, 1, message, (), exc_info
    )


def test_log_lines_say_their_level() -> None:
    # The MCP SDK's own setup would print the bare message: a warning and an error alike.
    assert (
        LevelFormatter(journald=False).format(log_record(logging.WARNING, "Saved it"))
        == "WARNING:  Saved it"
    )
    assert (
        LevelFormatter(journald=False).format(log_record(logging.ERROR, "Lost it"))
        == "ERROR:    Lost it"
    )


def test_under_systemd_every_line_carries_the_journal_priority() -> None:
    # journald files each line by its own prefix, so `journalctl -p err` finds errors.
    try:
        raise ValueError("boom")
    except ValueError:
        record = log_record(
            logging.ERROR, "mcp-gateway could not start", sys.exc_info()
        )
    lines = LevelFormatter(journald=True).format(record).splitlines()
    assert lines[0] == "<3>ERROR:    mcp-gateway could not start"
    assert all(line.startswith("<3>") for line in lines)
    assert lines[-1] == "<3>ValueError: boom"
    assert (
        LevelFormatter(journald=True).format(log_record(logging.WARNING, "Saved it"))
        == "<4>WARNING:  Saved it"
    )


def test_closes_the_agent_bridge_client_on_shutdown(tmp_path: Path) -> None:
    http = httpx.AsyncClient(
        base_url=BRIDGE_URL, transport=httpx.MockTransport(FakeAgentBridge({}))
    )
    with TestClient(
        app(AgentBridge(http), tmp_path), base_url=f"https://{HOST}", client=CLOUDFLARED
    ):
        assert not http.is_closed
    assert http.is_closed


def test_folders_are_named_by_their_project(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    # Read aloud, "/home/me/projects/webapp" after every agent is noise; the project is
    # what the user said when starting it. Folders outside every project keep their path.
    fake.routes[("GET", "/agents")] = httpx.Response(
        200,
        json=[
            {**AGENT, "cwd": "/home/me/projects/webapp/api", "project": "webapp/api"},
            {
                **AGENT,
                "id": "w2:p1",
                "name": "notes",
                "cwd": "C:\\Users\\me\\notes",
                "project": None,
            },
            {**AGENT, "id": "w3:p1", "name": "lost", "cwd": None, "project": None},
        ],
    )
    assert call_tool(client, "list_agents") == (
        False,
        "3 agents:\n"
        "w1:p1 · webapp · idle · webapp/api\n"
        "w2:p1 · notes · idle · C:\\Users\\me\\notes\n"
        "w3:p1 · lost · idle · ?",
    )


# --- An agent-bridge from before /info ------------------------------------------------


@pytest.mark.parametrize(
    "project",
    ["..", "../../../etc", ".", "./", "~/foo", "~", "webapp/../..", "a/b", "x..y"],
)
def test_start_agent_refuses_project_names_that_leave_the_projects_root(
    client: TestClient, fake: FakeAgentBridge, project: str
) -> None:
    # Relative names are documented as "a name under the projects root": ".." would climb
    # out of it, "." would start an agent over every project, and "~" is not expanded.
    fake.routes[("GET", "/info")] = NO_INFO
    is_error, text = call_tool(client, "start_agent", project=project)
    assert is_error and [r.url.path for r in fake.requests] == ["/info"]
    assert text.endswith(
        'Give the project as one folder name, like "webapp", or as an absolute path.'
    )


@pytest.mark.parametrize(
    ("project", "cwd", "name"),
    [
        ("/home/me/projects/webapp", "/home/me/projects/webapp", "webapp"),
        ("/srv/work/app/", "/srv/work/app", "app"),
        ("my-app.v2", "/home/me/projects/my-app.v2", "my-app.v2"),
        # Such a bridge needs a name; it refuses the folder itself.
        ("/", "/", "agent"),
    ],
)
def test_start_agent_passes_absolute_paths_and_plain_names(
    client: TestClient, fake: FakeAgentBridge, project: str, cwd: str, name: str
) -> None:
    # agent-bridge checks absolute paths against its own allowlist.
    fake.routes[("GET", "/info")] = NO_INFO
    fake.routes[("POST", "/agents")] = httpx.Response(
        201, json={**AGENT, "id": "w9:p1"}
    )
    assert not call_tool(client, "start_agent", project=project)[0]
    assert start_body(fake) == {"cwd": cwd, "name": name, "remote_control": True}


def test_without_a_projects_root_only_absolute_paths_start(
    fake: FakeAgentBridge, tmp_path: Path
) -> None:
    fake.routes[("GET", "/info")] = NO_INFO
    fake.routes[("POST", "/agents")] = httpx.Response(
        201, json={**AGENT, "id": "w9:p1"}
    )
    gateway = app(bridge_for(fake), tmp_path, projects_root=None)
    with TestClient(gateway, base_url=f"https://{HOST}", client=CLOUDFLARED) as c:
        is_error, text = call_tool(c, "start_agent", project="webapp")
        assert is_error and text.endswith(
            "This agent host can't look up project names; give the project as an absolute path."
        )
        assert not call_tool(c, "start_agent", project="/srv/webapp")[0]
    assert start_body(fake) == {
        "cwd": "/srv/webapp",
        "name": "webapp",
        "remote_control": True,
    }


def test_folders_are_named_relative_to_the_projects_root(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    # Agents from an agent-bridge before /info say nothing of their project.
    fake.routes[("GET", "/agents")] = httpx.Response(
        200,
        json=[
            {**OLD_AGENT, "cwd": "/home/me/projects/webapp/api"},
            {
                **OLD_AGENT,
                "id": "w2:p1",
                "name": "notes",
                "cwd": "/home/me/projects-old/notes",
            },
            {**OLD_AGENT, "id": "w3:p1", "name": "root", "cwd": "/home/me/projects"},
        ],
    )
    assert call_tool(client, "list_agents") == (
        False,
        "3 agents:\n"
        "w1:p1 · webapp · idle · webapp/api\n"
        "w2:p1 · notes · idle · /home/me/projects-old/notes\n"
        "w3:p1 · root · idle · /home/me/projects",
    )
    fake.routes[("POST", "/agents/w1:p1/wait")] = httpx.Response(
        200,
        json={
            "agent": OLD_AGENT,
            "output": {"text": "", "truncated": False},
            "timed_out": False,
        },
    )
    assert (
        "\nw1:p1 · webapp · idle · webapp\n"
        in call_tool(client, "wait_for_agent", agent_id="w1:p1")[1]
    )


def test_without_a_projects_root_old_agents_show_their_folder(
    fake: FakeAgentBridge, tmp_path: Path
) -> None:
    fake.routes[("GET", "/agents")] = httpx.Response(200, json=[OLD_AGENT])
    gateway = app(bridge_for(fake), tmp_path, projects_root=None)
    with TestClient(gateway, base_url=f"https://{HOST}", client=CLOUDFLARED) as c:
        assert call_tool(c, "list_agents")[1].endswith("· /home/me/projects/webapp")


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("read_output", {}),
        ("send_prompt", {"text": "hi", "sender": "owner"}),
        ("wait_for_agent", {}),
        ("answer_agent", {"keys": ["1"], "wait_seconds": 30}),
    ],
)
def test_output_is_capped_at_60_lines(
    client: TestClient, fake: FakeAgentBridge, tool: str, arguments: dict
) -> None:
    # Output is read aloud; 200 lines (up to 8000 characters) is far more than anyone listens to.
    is_error, _ = call_tool(client, tool, agent_id="w1:p1", lines=61, **arguments)
    assert is_error and fake.requests == []
    tools = {
        tool["name"]: tool
        for tool in rpc(client, "tools/list").json()["result"]["tools"]
    }
    assert tools[tool]["inputSchema"]["properties"]["lines"]["maximum"] == 60


def test_a_sleeping_agent_host_is_reported_within_seconds(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    # A host that is asleep drops packets, so only the connect timeout decides how long the
    # user waits; the long read timeout of a prompt must not apply to connecting.
    fake.routes[("POST", "/agents/w1:p1/prompt")] = httpx.Response(
        200,
        json={
            "agent": AGENT,
            "output": {"text": "", "truncated": False},
            "timed_out": False,
        },
    )
    fake.routes[("GET", "/agents")] = httpx.Response(200, json=[])
    call_tool(
        client,
        "send_prompt",
        sender="owner",
        agent_id="w1:p1",
        text="hi",
        wait_seconds=20,
    )
    call_tool(client, "list_agents")
    timeouts = {
        request.url.path: request.extensions["timeout"] for request in fake.requests
    }
    prompt_timeout, list_timeout = timeouts["/agents/w1:p1/prompt"], timeouts["/agents"]
    assert prompt_timeout["connect"] <= 5 and prompt_timeout["read"] == 25
    assert list_timeout["connect"] <= 5 and list_timeout["read"] == 30
    assert AgentBridge.connect(BRIDGE_URL, "b" * 32).client.timeout.connect <= 5


def test_a_connect_timeout_says_the_host_may_be_asleep(tmp_path: Path) -> None:
    def asleep(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    bridge = AgentBridge(
        httpx.AsyncClient(base_url=BRIDGE_URL, transport=httpx.MockTransport(asleep))
    )
    with TestClient(
        app(bridge, tmp_path), base_url=f"https://{HOST}", client=CLOUDFLARED
    ) as test_client:
        is_error, text = call_tool(test_client, "list_agents")
    assert is_error
    assert text.endswith(
        "The agent host is not reachable (ConnectTimeout). It may be asleep or offline."
    )


def test_an_unconfirmed_prompt_tells_the_model_not_to_send_it_again(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents/w1:p1/prompt")] = httpx.Response(
        200,
        json={
            "agent": {**AGENT, "status": "idle"},
            "output": {"text": "> hi", "truncated": False},
            "timed_out": False,
            "unconfirmed": True,
        },
    )
    is_error, text = call_tool(
        client, "send_prompt", sender="owner", agent_id="w1:p1", text="hi"
    )
    assert not is_error
    assert "hasn't started" in text and "don't send it again" in text.lower()


@pytest.mark.parametrize(
    ("tool", "arguments", "message"),
    [
        (
            "read_output",
            {"agent_id": "--help"},
            'agent_id must be an id from list_agents, like "w1:p1".',
        ),
        (
            "read_output",
            {"agent_id": "w1:p1", "lines": 0},
            "lines: input should be greater than or equal to 1.",
        ),
        ("send_prompt", {"sender": "owner", "agent_id": "w1:p1"}, "text is missing."),
        (
            "send_prompt",
            {"sender": "owner", "agent_id": "w1:p1", "text": "a\x00b"},
            "text must not contain NUL characters.",
        ),
        (
            "send_prompt",
            {"sender": "owner", "agent_id": "w1", "text": ""},
            'agent_id must be an id from list_agents, like "w1:p1"; text: string should have at least 1 character.',
        ),
    ],
)
def test_invalid_arguments_are_one_plain_sentence(
    client: TestClient, fake: FakeAgentBridge, tool: str, arguments: dict, message: str
) -> None:
    # Pydantic's report is several lines with a regex, the input and a URL; it is read aloud.
    is_error, text = call_tool(client, tool, **arguments)
    assert (is_error, text) == (True, f"Error executing tool {tool}: {message}")
    assert fake.requests == []


def test_prompt_text_is_capped_at_20000_characters(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    # agent-bridge passes the prompt to herdr as one argument, which the OS limits in size.
    fake.routes[("POST", "/agents/w1:p1/prompt")] = httpx.Response(
        200,
        json={
            "agent": AGENT,
            "output": {"text": "", "truncated": False},
            "timed_out": False,
        },
    )
    assert not call_tool(
        client, "send_prompt", sender="owner", agent_id="w1:p1", text="x" * 20_000
    )[0]
    is_error, text = call_tool(
        client, "send_prompt", sender="owner", agent_id="w1:p1", text="x" * 20_001
    )
    assert is_error and text.endswith(
        "text: string should have at most 20000 characters."
    )
    assert len(fake.requests) == 1


def test_validation_errors_from_the_bridge_are_one_sentence(
    client: TestClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents/w1:p1/keys")] = httpx.Response(
        422,
        json={
            "detail": [
                {
                    "type": "value_error",
                    "loc": ["body", "keys", 0],
                    "msg": "Value error, must not contain NUL characters",
                    "input": "1\x00",
                },
            ]
        },
    )
    is_error, text = call_tool(client, "answer_agent", agent_id="w1:p1", keys=["1\x00"])
    assert is_error and text.endswith(
        "agent-bridge refused the request: keys.0 must not contain NUL characters."
    )
