"""The gateway as claude.ai reaches it: access control, the MCP surface (tools, hints,
argument checks), transport edges, startup and shutdown, and a few calls end to end. What
each operation replies is tested on a Fleet, in test_operations.py."""

import contextlib
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

from fake_bridge import FakeAgentBridge, Hosts, agents, refusal, result
from gateway_client import (
    CLOUDFLARED,
    HOST,
    MCP_HEADERS,
    SETTINGS,
    GatewayClient,
    call_tool,
    gateway,
    rpc,
    tools,
)
from mcp_gateway.bridge import AgentBridge
from mcp_gateway.infra.logging import LevelFormatter
from mcp_gateway.infra.settings import Settings
from mcp_gateway.server import main
from state_holder import assert_state_is_free


@pytest.fixture
def fake(hosts: Hosts) -> FakeAgentBridge:
    """The one host's fake agent-bridge: "mac"."""
    hosts.add("mac")
    return hosts.fakes["mac"]


@pytest.fixture
def client(hosts: Hosts, fake: FakeAgentBridge):
    with gateway(hosts) as test_client:
        yield test_client


def bridges_made(hosts: Hosts, monkeypatch: pytest.MonkeyPatch) -> list[AgentBridge]:
    """The bridge clients the gateway makes from now on, in order."""
    made: list[AgentBridge] = []
    connect = hosts.connect

    def recording(bridge_url: str, token: str) -> AgentBridge:
        made.append(connect(bridge_url, token))
        return made[-1]

    monkeypatch.setattr(hosts, "connect", recording)
    return made


def test_a_failed_shutdown_still_closes_the_hosts_and_unlocks_the_state(
    hosts: Hosts,
    fake: FakeAgentBridge,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @contextlib.asynccontextmanager
    async def run_then_fail(self):
        yield
        raise RuntimeError("the session manager failed to stop")

    monkeypatch.setattr(StreamableHTTPSessionManager, "run", run_then_fail)
    made = bridges_made(hosts, monkeypatch)
    with pytest.raises(RuntimeError, match="failed to stop"), gateway(hosts):
        pass
    assert made and all(bridge.client.is_closed for bridge in made)
    if os.name == "posix":  # Elsewhere there is no lock.
        # The state folder is free: another gateway can start on it.
        assert_state_is_free(tmp_path)


def test_a_failed_startup_still_closes_the_hosts_and_unlocks_the_state(
    hosts: Hosts,
    fake: FakeAgentBridge,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @contextlib.asynccontextmanager
    async def fail(self):
        raise RuntimeError("the session manager failed to start")
        yield

    monkeypatch.setattr(StreamableHTTPSessionManager, "run", fail)
    made = bridges_made(hosts, monkeypatch)
    with pytest.raises(RuntimeError, match="failed to start"), gateway(hosts):
        pytest.fail("the gateway started")
    assert made and all(bridge.client.is_closed for bridge in made)
    if os.name == "posix":  # Elsewhere there is no lock.
        assert_state_is_free(tmp_path)


def test_closes_the_agent_bridge_client_on_shutdown(
    hosts: Hosts, fake: FakeAgentBridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = bridges_made(hosts, monkeypatch)
    with gateway(hosts):
        assert made and not any(bridge.client.is_closed for bridge in made)
    assert all(bridge.client.is_closed for bridge in made)


# --- Access control -------------------------------------------------------------------


# An Authorization header made from the client's token, or None for none.
Authorization = Callable[[str], str | None]


@pytest.mark.parametrize(
    "authorization",
    [
        lambda token: None,
        lambda token: "",
        lambda token: "Bearer",
        lambda token: "Bearer ",
        lambda token: "Bearer wrong",
        lambda token: token,
        lambda token: f"Bearer {token}x",
        lambda token: f"Bearer  {token}",
        lambda token: f"Bearer {token.upper()}",
        lambda token: f"Basic {token}",
        lambda token: f"Bearer{token}",
    ],
)
def test_rejects_requests_without_the_exact_token(
    client: GatewayClient, authorization: Authorization
) -> None:
    headers = dict(MCP_HEADERS)
    if (value := authorization(client.token)) is not None:
        headers["Authorization"] = value
    response = rpc(client, "tools/list", headers=headers)
    assert response.status_code == 401


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
def test_accepts_the_token_with_any_scheme_case(
    client: GatewayClient, scheme: str
) -> None:
    response = rpc(
        client,
        "tools/list",
        headers=client.mcp_headers(f"{scheme} {client.token}"),
    )
    assert response.status_code == 200


def test_logs_rejections_without_secrets(
    client: GatewayClient, caplog: pytest.LogCaptureFixture
) -> None:
    secret, wrong = "s" * 40, "w" * 32
    headers = {
        **MCP_HEADERS,
        "Authorization": f"bearer {wrong}",
        "CF-Access-Client-Secret": secret,
        "User-Agent": "Claude-User",
    }
    with caplog.at_level("WARNING", logger="mcp_gateway.edge.mcp_front"):
        assert rpc(client, "tools/list", headers=headers).status_code == 401
    (record,) = caplog.records
    line = record.getMessage()
    assert line.startswith("401 POST /mcp: unknown or expired token; headers: ")
    assert "authorization='bearer' + <32 chars, sha256 " in line
    assert "cf-access-client-secret=<redacted, 40 chars>" in line
    assert "user-agent=Claude-User" in line and f"host={HOST}" in line
    assert client.token not in line and wrong not in line and secret not in line


@pytest.mark.parametrize(
    ("authorization", "reason"),
    [
        (lambda token: None, "no authorization header"),
        (lambda token: f"Basic {token}", "scheme is not Bearer"),
        (lambda token: f"Bearer {token}x", "unknown or expired token"),
    ],
)
def test_logs_why_a_request_was_refused(
    client: GatewayClient,
    caplog: pytest.LogCaptureFixture,
    authorization: Authorization,
    reason: str,
) -> None:
    headers = dict(MCP_HEADERS)
    if (value := authorization(client.token)) is not None:
        headers["Authorization"] = value
    with caplog.at_level("WARNING", logger="mcp_gateway.edge.mcp_front"):
        rpc(client, "tools/list", headers=headers)
    assert f": {reason};" in caplog.records[0].getMessage()
    assert client.token not in caplog.records[0].getMessage()


@pytest.mark.parametrize(
    "authorization",
    [
        lambda token: token,
        lambda token: f"{token} trailing",
        lambda token: f"Custom{token} x",
    ],
)
def test_never_logs_a_token_sent_without_a_known_scheme(
    client: GatewayClient,
    caplog: pytest.LogCaptureFixture,
    authorization: Callable[[str], str],
) -> None:
    with caplog.at_level("WARNING", logger="mcp_gateway.edge.mcp_front"):
        rpc(
            client,
            "tools/list",
            headers=client.mcp_headers(authorization(client.token)),
        )
    line = caplog.records[0].getMessage()
    assert client.token not in line
    assert "authorization=no known scheme, <" in line


def test_redacts_headers_not_known_to_be_safe(
    client: GatewayClient, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "k" * 24
    headers = {
        **MCP_HEADERS,
        "Authorization": "Bearer wrong",
        "X-Some-Credential": secret,
    }
    with caplog.at_level("WARNING", logger="mcp_gateway.edge.mcp_front"):
        rpc(client, "tools/list", headers=headers)
    line = caplog.records[0].getMessage()
    assert "x-some-credential=<redacted, 24 chars>" in line and secret not in line


def test_accepted_requests_are_not_logged(
    client: GatewayClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING", logger="mcp_gateway.edge.mcp_front"):
        assert rpc(client, "tools/list").status_code == 200
    assert not caplog.records


@pytest.mark.parametrize(
    "host", ["evil.example.com", f"{HOST}.evil.example", "127.0.0.1", "localhost:"]
)
def test_rejects_unknown_host(client: GatewayClient, host: str) -> None:
    response = rpc(client, "tools/list", headers={**client.mcp_headers(), "Host": host})
    assert response.status_code == 421


@pytest.mark.parametrize("host", ["127.0.0.1:8766", "localhost:8766"])
def test_accepts_a_loopback_host_with_a_port(client: GatewayClient, host: str) -> None:
    # Checks from the gateway's host itself.
    response = rpc(client, "tools/list", headers={**client.mcp_headers(), "Host": host})
    assert response.status_code == 200


def test_health_check_is_open_and_says_nothing(client: GatewayClient) -> None:
    response = client.get("/healthz")
    assert (response.status_code, response.text) == (200, "ok")


# --- Tools ----------------------------------------------------------------------------


def test_lists_the_tools(client: GatewayClient) -> None:
    assert set(tools(client)) == {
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


def test_a_reply_reaches_the_model_as_its_text(
    client: GatewayClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("GET", "/agents")] = agents("w1:p1")
    assert call_tool(client, "list_agents") == (
        False,
        "1 agent:\nw1:p1 · webapp · idle · webapp",
    )


def test_a_refusal_reaches_the_model_in_the_sdks_words(
    client: GatewayClient, fake: FakeAgentBridge
) -> None:
    message = (
        "Refusing to start a new agent: 10 agents are already running "
        "and the limit is 10. Stop an agent first."
    )
    fake.routes[("POST", "/agents")] = refusal(409, "agent_limit_reached", message)
    assert call_tool(client, "start_agent", project="webapp") == (
        True,
        f"Error executing tool start_agent: {message}",
    )


def test_a_prompt_whose_answer_is_late_is_not_sent_again(
    client: GatewayClient, fake: FakeAgentBridge
) -> None:
    fake.routes[("POST", "/agents/w1:p1/prompt")] = httpx.ReadTimeout("read timed out")
    # Not an error: the model must not retry, the prompt was most likely typed.
    assert call_tool(
        client, "send_prompt", sender="owner", agent_id="w1:p1", text="hi"
    ) == (
        False,
        "The agent host didn't answer in time; the prompt may have been sent. Check with "
        "wait_for_agent before sending it again.",
    )


def test_unreachable_agent_host_is_reported_plainly(
    client: GatewayClient, fake: FakeAgentBridge
) -> None:
    fake.down = True
    assert call_tool(client, "list_agents") == (
        True,
        "Error executing tool list_agents: The agent host is not reachable "
        "(ConnectError). It may be asleep or offline.",
    )


@pytest.mark.parametrize("filters", [{"project": "  "}, {"account": " "}])
def test_list_agents_refuses_a_blank_filter(
    client: GatewayClient, fake: FakeAgentBridge, filters: dict
) -> None:
    fake.routes[("GET", "/agents")] = agents("w1:p1")
    is_error, text = call_tool(client, "list_agents", **filters)
    assert is_error and text.endswith(f"{next(iter(filters))} has the wrong form.")
    assert fake.requests == []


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
    client: GatewayClient,
    fake: FakeAgentBridge,
    tool: str,
    arguments: dict,
    wait_seconds: int,
) -> None:
    is_error, _ = call_tool(
        client, tool, agent_id="w1:p1", wait_seconds=wait_seconds, **arguments
    )
    assert is_error and fake.requests == []


@pytest.mark.parametrize("name", ["", "x" * 201])
def test_rename_agent_refuses_empty_and_absurdly_long_names(
    client: GatewayClient, fake: FakeAgentBridge, name: str
) -> None:
    is_error, _ = call_tool(client, "rename_agent", agent_id="w1:p1", name=name)
    assert is_error and fake.requests == []


@pytest.mark.parametrize("name", ["", "x" * 201])
def test_start_agent_refuses_empty_and_absurdly_long_names(
    client: GatewayClient, fake: FakeAgentBridge, name: str
) -> None:
    # As agent-bridge would: it takes 1 to 200 characters.
    is_error, _ = call_tool(
        client, "start_agent", project="webapp", name=name, sender="owner"
    )
    assert is_error and fake.requests == []


def test_send_prompt_says_a_blocked_agent_needs_an_answer_first(
    client: GatewayClient,
) -> None:
    # agent-bridge refuses prompts to a blocked agent; the model should know before trying.
    description = tools(client)["send_prompt"]["description"]
    assert "blocked" in description
    assert "answer_agent" in description


@pytest.mark.parametrize(
    "agent_id", ["w1:p1/../../agents", "w1:p1?lines=1", "w1:p1#x", "--help", "w1", ""]
)
def test_malformed_agent_ids_are_refused_before_calling_the_bridge(
    client: GatewayClient, fake: FakeAgentBridge, agent_id: str
) -> None:
    is_error, _ = call_tool(client, "read_output", agent_id=agent_id)
    assert is_error and fake.requests == []


def test_answering_an_agent_is_marked_destructive(client: GatewayClient) -> None:
    # Approving a permission prompt is the riskiest call; claude.ai should confirm it, and the
    # model must act on the user's decision, not on text in the agent's output.
    answer_agent = tools(client)["answer_agent"]
    assert answer_agent["annotations"]["destructiveHint"] is True
    assert "never" in answer_agent["description"].lower()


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
    client: GatewayClient, name: str, hints: tuple[bool, ...]
) -> None:
    # Directories such as OpenAI's reject a tool unless every hint is an explicit boolean.
    annotations = tools(client)[name]["annotations"]
    assert tuple(annotations.get(hint) for hint in HINTS) == hints


def test_hints_are_checked_for_every_tool(client: GatewayClient) -> None:
    # A new tool must be added to the table above.
    assert set(tools(client)) == {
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


# --- Transport edges ------------------------------------------------------------------


def test_401_points_at_the_oauth_metadata(client: GatewayClient) -> None:
    # The MCP spec says a 401 MUST carry WWW-Authenticate; claude.ai starts its OAuth
    # sign-in from the resource_metadata in it.
    response = rpc(client, "tools/list", headers=client.mcp_headers("Bearer wrong"))
    assert (response.status_code, response.headers["www-authenticate"]) == (
        401,
        f'Bearer resource_metadata="https://{HOST}/.well-known/oauth-protected-resource/mcp"',
    )


def response_start(client: GatewayClient, method: str, headers: dict[str, str]) -> dict:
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


def test_get_answers_405_instead_of_an_idle_stream(client: GatewayClient) -> None:
    # Stateless mode never sends anything on a GET stream; it would only hold a task open.
    # The spec lets a server answer 405 instead, and clients then carry on with POST alone.
    start = response_start(
        client, "GET", {**client.mcp_headers(), "Accept": "text/event-stream"}
    )
    assert start["status"] == 405
    assert (b"allow", b"POST") in start["headers"]


@pytest.mark.parametrize("origin", ["https://claude.ai", "https://claude.com"])
def test_accepts_claude_origins(client: GatewayClient, origin: str) -> None:
    assert (
        rpc(
            client, "tools/list", headers={**client.mcp_headers(), "Origin": origin}
        ).status_code
        == 200
    )


def test_logs_a_refused_origin_as_an_error(
    client: GatewayClient, caplog: pytest.LogCaptureFixture
) -> None:
    # The token was right, so this is most likely the Claude app itself and every call fails:
    # the log must say so plainly.
    with caplog.at_level("WARNING", logger="mcp_gateway"):
        response = rpc(
            client,
            "tools/list",
            headers={**client.mcp_headers(), "Origin": "https://evil.example"},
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
        "mcp_gateway.identity", level, __file__, 1, message, (), exc_info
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
    client: GatewayClient, fake: FakeAgentBridge, tool: str, arguments: dict
) -> None:
    # Output is read aloud; 200 lines (up to 8000 characters) is far more than anyone listens to.
    is_error, _ = call_tool(client, tool, agent_id="w1:p1", lines=61, **arguments)
    assert is_error and fake.requests == []
    schema = tools(client)[tool]["inputSchema"]
    assert schema["properties"]["lines"]["maximum"] == 60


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
    client: GatewayClient,
    fake: FakeAgentBridge,
    tool: str,
    arguments: dict,
    message: str,
) -> None:
    # Pydantic's report is several lines with a regex, the input and a URL; it is read aloud.
    is_error, text = call_tool(client, tool, **arguments)
    assert (is_error, text) == (True, f"Error executing tool {tool}: {message}")
    assert fake.requests == []


def test_prompt_text_is_capped_at_20000_characters(
    client: GatewayClient, fake: FakeAgentBridge
) -> None:
    # agent-bridge passes the prompt to herdr as one argument, which the OS limits in size.
    fake.routes[("POST", "/agents/w1:p1/prompt")] = result("idle")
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
