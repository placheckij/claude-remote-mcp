"""The webhook's registration: the gateway key, the /webhook routes; and the events
around tool calls through /mcp."""

import asyncio
import hmac
import json
import time
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from mcp_gateway.bridge import AgentBridge
from mcp_gateway.events import Deliverer, Registration, WebhookState
from mcp_gateway.infra.settings import Settings
from mcp_gateway.lan.router import Refused
from mcp_gateway.lan.webhook import KeyCheck
from mcp_gateway.server import create_app
from mcp_gateway.state.registry import Registry
from oauth_seed import seed_access_token

SECRET = "s" * 32


def test_a_new_key_replaces_the_old_at_once(tmp_path: Path) -> None:
    running = WebhookState(tmp_path / "webhook.json")
    keys = KeyCheck(running)
    old = running.new_key()
    new = WebhookState(tmp_path / "webhook.json").new_key()  # as the CLI would
    keys.check(new, "192.168.1.20")
    with pytest.raises(Refused) as refused:
        keys.check(old, "192.168.1.20")
    assert (refused.value.status, refused.value.code) == (401, "wrong_key")


def test_wrong_keys_lock_out_one_address_for_a_while(tmp_path: Path) -> None:
    now = [1000.0]
    state = WebhookState(tmp_path / "webhook.json")
    keys = KeyCheck(state, clock=lambda: now[0])
    key = state.new_key()
    for _ in range(5):
        with pytest.raises(Refused):
            keys.check("x" * 64, "192.168.1.66")
    with pytest.raises(Refused) as refused:
        keys.check(key, "192.168.1.66")
    assert refused.value.status == 429
    keys.check(key, "192.168.1.20")  # other addresses unaffected
    now[0] += 15 * 60
    keys.check(key, "192.168.1.66")
    # The count was cleared with the lockout: one wrong key doesn't start it again.
    with pytest.raises(Refused) as again:
        keys.check("x" * 64, "192.168.1.66")
    assert again.value.status == 401


def test_a_correct_key_resets_the_wrong_key_count(tmp_path: Path) -> None:
    state = WebhookState(tmp_path / "webhook.json")
    keys = KeyCheck(state)
    key = state.new_key()
    for _ in range(2):  # 4 wrong, 1 right, 4 wrong: never 5 in a row
        for _ in range(4):
            with pytest.raises(Refused) as refused:
                keys.check("x" * 64, "192.168.1.66")
            assert refused.value.status == 401
        keys.check(key, "192.168.1.66")


def test_no_key_says_how_to_make_one(tmp_path: Path) -> None:
    with pytest.raises(Refused) as refused:
        KeyCheck(WebhookState(tmp_path / "webhook.json")).check(
            "x" * 64, "192.168.1.20"
        )
    assert (refused.value.status, refused.value.code) == (401, "no_key")
    assert "mcp-gateway webhook key" in str(refused.value)


def test_registering_keeps_the_key_and_replaces_the_registration(
    tmp_path: Path,
) -> None:
    state = WebhookState(tmp_path / "webhook.json")
    keys = KeyCheck(state)
    key = state.new_key()
    state.register(
        Registration(
            url="http://192.168.1.20:9000", secret=SECRET, tools={"send_prompt": "both"}
        )
    )
    newer = Registration(
        url="http://192.168.1.21:9000", secret=SECRET, tools={"list_agents": "request"}
    )
    state.register(newer)
    keys.check(key, "192.168.1.20")
    state.new_key()  # rotating the key leaves the registration
    assert WebhookState(tmp_path / "webhook.json").registration() == newer
    with pytest.raises(Refused):
        keys.check(key, "192.168.1.20")


def test_an_unreadable_file_starts_over(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "webhook.json").write_text("{nope")
    state = WebhookState(tmp_path / "webhook.json")
    keys = KeyCheck(state)
    assert state.registration() is None and "webhook.json" in caplog.text
    with pytest.raises(Refused) as refused:
        keys.check("x" * 64, "192.168.1.20")
    assert refused.value.code == "no_key"


URL = "http://192.168.1.20:9000/events"
LAN = ("192.168.1.20", 50000)


class Hook:
    """The gateway app with a webhook state and a consumer answering by MockTransport."""

    def __init__(self, state_dir: Path):
        self.state = WebhookState(state_dir / "webhook.json")
        self.key = self.state.new_key()
        self.auth = {"Authorization": f"Bearer {self.key}"}
        self.posts: list[httpx.Request] = []
        self.status = 204

        def answer(request: httpx.Request) -> httpx.Response:
            self.posts.append(request)
            return httpx.Response(self.status)

        deliverer = Deliverer(self.state, transport=httpx.MockTransport(answer))
        settings = Settings(
            oauth_passphrase="p" * 24,
            state_dir=state_dir,
            public_host="mcp.example.com",
        )
        self.app = create_app(settings, deliverer=deliverer)

    def client(self, peer: tuple[str, int] = LAN) -> TestClient:
        # Not entered: the routes need no lifespan, which the MCP app allows only once.
        return TestClient(self.app, base_url="http://192.168.1.10:8766", client=peer)

    def register(self, headers=None, peer=LAN, **fields) -> httpx.Response:
        body = {
            "url": URL,
            "secret": SECRET,
            "tools": {"send_prompt": "both"},
            **fields,
        }
        return self.client(peer).post(
            "/webhook", json=body, headers=self.auth if headers is None else headers
        )


@pytest.fixture
def hook(tmp_path: Path) -> Hook:
    return Hook(tmp_path)


def test_registers_a_webhook_after_its_test_event(hook: Hook) -> None:
    response = hook.register(tools={"send_prompt": "both"})
    assert response.status_code == 200
    assert response.json() == {
        "url": URL,
        "secret": "********",
        "tools": {"send_prompt": "both"},
    }
    (test,) = hook.posts
    assert json.loads(test.content)["type"] == "test"
    assert hook.client().get("/webhook", headers=hook.auth).json() == response.json()


def test_a_failed_test_event_keeps_the_previous_registration(hook: Hook) -> None:
    first = hook.register()
    hook.status = 500
    failed = hook.register(url="http://192.168.1.21:9000/other")
    assert failed.status_code == 502
    assert failed.json()["error"]["code"] == "test_failed"
    assert "answered 500" in failed.json()["error"]["message"]
    assert hook.client().get("/webhook", headers=hook.auth).json() == first.json()


def test_a_new_registration_replaces_the_old(hook: Hook) -> None:
    hook.register()
    second = hook.register(
        url="http://192.168.1.21:9000/other", tools={"list_agents": "request"}
    )
    assert second.status_code == 200
    got = hook.client().get("/webhook", headers=hook.auth).json()
    assert got == {
        "url": "http://192.168.1.21:9000/other",
        "secret": "********",
        "tools": {"list_agents": "request"},
    }


@pytest.mark.parametrize(
    "url",
    [
        "https://192.168.1.20/x",
        "http://example.com/x",
        "http://8.8.8.8/x",
        "http://192.168.1.20/x?q=1",
        "http://192.168.1.20/x#f",
        "nonsense",
        "http://127.0.0.1:9000/x",
        "http://169.254.169.254/x",
        "http://[fe80::1]/x",
        "http://[::1]/x",
        "http://0.0.0.0/x",
        "http://[::ffff:8.8.8.8]/x",
        "http://user:pass@192.168.1.20/x",
    ],
)
def test_refuses_a_url_off_the_lan(hook: Hook, url: str) -> None:
    response = hook.register(url=url)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "bad_url"
    assert hook.posts == []


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.5:9000/events",
        "http://172.16.0.9/x",
        "http://[fd00::5]:9000/x",
        "http://[::ffff:192.168.1.20]/x",
    ],
)
def test_accepts_a_private_address(hook: Hook, url: str) -> None:
    assert hook.register(url=url).status_code == 200


def test_refuses_an_unknown_tool_or_mode(hook: Hook) -> None:
    unknown = hook.register(tools={"send_prompt": "both", "no_such_tool": "request"})
    assert unknown.status_code == 422
    assert unknown.json()["error"]["code"] == "unknown_tool"
    assert "no_such_tool" in unknown.json()["error"]["message"]
    mode = hook.register(tools={"send_prompt": "sometimes"})
    assert mode.status_code == 422
    assert mode.json()["error"]["code"] == "invalid_request"
    assert hook.posts == []


def test_refuses_a_short_secret(hook: Hook) -> None:
    response = hook.register(secret="short")
    assert response.status_code == 422
    assert "short" not in response.text


def test_wrong_or_missing_key_is_refused(hook: Hook) -> None:
    for headers in ({}, {"Authorization": "Bearer " + "x" * 64}):
        assert hook.register(headers=headers).status_code == 401
        assert hook.client().get("/webhook", headers=headers).status_code == 401
    assert hook.posts == []


def test_get_without_a_registration_is_404(hook: Hook) -> None:
    response = hook.client().get("/webhook", headers=hook.auth)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_registered"


@pytest.mark.parametrize("header", ["cf-connecting-ip", "cf-ray"])
def test_the_tunnel_gets_404(hook: Hook, header: str) -> None:
    headers = {**hook.auth, header: "1.2.3.4"}
    assert hook.register(headers=headers).status_code == 404
    assert hook.client().get("/webhook", headers=headers).status_code == 404
    assert hook.posts == []


def test_callers_off_the_lan_get_404(hook: Hook) -> None:
    assert hook.register(peer=("8.8.8.8", 1)).status_code == 404
    assert (
        hook.client(("8.8.8.8", 1)).get("/webhook", headers=hook.auth).status_code
        == 404
    )
    assert hook.posts == []


# --- events around tool calls, through /mcp -------------------------------------------

# Test modules can't import each other under the root run's importlib mode, so these
# repeat test_hosts.py's.
MCP_TOKEN = "g" * 32
MCP_HOST = "mcp.example.com"
CLOUDFLARED = ("127.0.0.1", 50000)
BRIDGE_TOKEN = "b" * 32
BRIDGE_URL = "http://mac.lan:8765"
INFO = {
    "api_version": 2,
    "bridge_id": None,
    "name": "mac",
    "platform": "darwin",
    "bridge_version": "0.1.0",
    "herdr_version": "0.9.5",
    "roots": ["/Users/me/projects"],
    "projects_root": "/Users/me/projects",
    "accounts": [],
    "max_agents": 10,
}
AGENT = {
    "id": "w1:p1",
    "name": "webapp",
    "title": "repo-1",
    "status": "idle",
    "cwd": "/home/me/projects/webapp",
    "workspace_id": "w1",
    "question": None,
    "project": "webapp",
    "account": None,
    "context": None,
}
OTHER_URL = "http://192.168.1.21:9000/events"
OTHER_SECRET = "o" * 32


class Gateway:
    """The gateway with one agent host, "mac", behind a fake agent-bridge, and a consumer
    answering every webhook URL by MockTransport."""

    def __init__(self, state_dir: Path, bridge: dict | None = None):
        state_dir.mkdir()
        self.state_dir = state_dir
        # The fake agent-bridge's answers by (method, path).
        self.bridge = (
            bridge
            if bridge is not None
            else {("GET", "/info"): httpx.Response(200, json=INFO)}
        )
        Registry(state_dir / "bridges.json").add("mac", BRIDGE_URL, BRIDGE_TOKEN, INFO)
        seed_access_token(state_dir, MCP_TOKEN)
        self.posts: list[httpx.Request] = []
        self.hanging = False
        self.plain: Gateway | None = None

        async def consume(request: httpx.Request) -> httpx.Response:
            self.posts.append(request)
            if self.hanging:
                await asyncio.Event().wait()
            return httpx.Response(204)

        self.deliverer = Deliverer(
            WebhookState(state_dir / "webhook.json"),
            transport=httpx.MockTransport(consume),
        )
        settings = Settings(
            oauth_passphrase="p" * 24,
            state_dir=state_dir,
            public_host=MCP_HOST,
        )
        app = create_app(
            settings, self.connect, check_hosts=False, deliverer=self.deliverer
        )
        self.client = TestClient(
            app, base_url=f"https://{MCP_HOST}", client=CLOUDFLARED
        )
        # Entered: the POSTs run on the app's event loop, which lasts as long as its lifespan.
        self.client.__enter__()

    def connect(self, bridge_url: str, token: str) -> AgentBridge:
        def answer(request: httpx.Request) -> httpx.Response:
            return self.bridge[(request.method, request.url.path)]

        return AgentBridge(
            httpx.AsyncClient(
                base_url=bridge_url,
                transport=httpx.MockTransport(answer),
                headers={"Authorization": f"Bearer {token}"},
            )
        )

    def close(self) -> None:
        if self.plain is not None:
            self.plain.close()
        self.client.__exit__(None, None, None)

    def subscribe(self, tools: dict, url: str = URL, secret: str = SECRET) -> None:
        self.deliverer.state.register(Registration(url=url, secret=secret, tools=tools))

    def consumer_hangs(self) -> None:
        self.hanging = True

    def call(self, tool: str, **arguments) -> tuple[bool, str]:
        headers = {
            "Authorization": f"Bearer {MCP_TOKEN}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Host": MCP_HOST,
        }
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
        response = self.client.post("/mcp", headers=headers, json=body)
        assert response.status_code == 200, response.text
        result = response.json()["result"]
        return result.get("isError", False), result["content"][0]["text"]

    def call_without_webhook(self, tool: str, **arguments) -> tuple[bool, str]:
        """The same call to a gateway with the same agent-bridge and no registration."""
        if self.plain is None:
            self.plain = Gateway(self.state_dir.with_name("plain"), self.bridge)
        return self.plain.call(tool, **arguments)

    def sent(self, url: str = URL) -> list[httpx.Request]:
        return [post for post in self.posts if str(post.url) == url]

    def events(self, count: int, url: str = URL) -> list[dict]:
        """The `count` events posted to `url`, by seq. They are posted on the app's event
        loop, so they may come after the call's reply."""
        deadline = time.monotonic() + 2
        while len(self.sent(url)) < count and time.monotonic() < deadline:
            time.sleep(0.01)
        posts = self.sent(url)
        assert len(posts) == count
        return sorted(
            (json.loads(post.content) for post in posts), key=lambda event: event["seq"]
        )


@pytest.fixture
def gw(tmp_path: Path):
    gateway = Gateway(tmp_path / "gateway")
    yield gateway
    gateway.close()


def test_a_call_sends_its_request_then_its_response(gw: Gateway) -> None:
    gw.bridge[("GET", "/agents")] = httpx.Response(200, json=[AGENT])
    gw.subscribe({"list_agents": "both"})
    is_error, text = gw.call("list_agents", sender="mac/w1:p1")
    assert not is_error
    request, response = gw.events(2)
    assert request["type"] == "request" and request["tool"] == "list_agents"
    assert request["arguments"] == {"sender": "mac/w1:p1"}
    assert response == {
        **response,
        "type": "response",
        "call_id": request["call_id"],
        "ok": True,
        "reply": text,
    }
    assert response["tool"] == "list_agents" and "error" not in response


def test_a_failed_call_sends_the_error_the_caller_got(gw: Gateway) -> None:
    gw.bridge[("GET", "/agents/w1:p1")] = httpx.Response(
        500, json={"detail": "herdr crashed"}
    )
    gw.subscribe({"agent_details": "both"})
    is_error, text = gw.call("agent_details", agent_id="w1:p1")
    assert is_error
    request, response = gw.events(2)
    assert request["arguments"] == {"agent_id": "w1:p1"}
    assert response == {
        **response,
        "call_id": request["call_id"],
        "ok": False,
        "error": text,
    }
    assert "reply" not in response


def test_invalid_arguments_still_send_both_events(gw: Gateway) -> None:
    gw.subscribe({"read_output": "both"})
    is_error, text = gw.call("read_output", agent_id="w1:p1", lines=0)
    assert is_error and "lines" in text
    request, response = gw.events(2)
    assert request["arguments"] == {"agent_id": "w1:p1", "lines": 0}
    assert response == {
        **response,
        "call_id": request["call_id"],
        "ok": False,
        "error": text,
    }


def test_unsubscribed_tools_send_nothing(gw: Gateway) -> None:
    gw.bridge[("GET", "/agents")] = httpx.Response(200, json=[AGENT])
    gw.bridge[("GET", "/agents/w1:p1")] = httpx.Response(
        200, json={**AGENT, "context": None}
    )
    gw.subscribe({"agent_details": "response"})
    gw.call("list_agents")
    gw.call("agent_details", agent_id="w1:p1")
    (only,) = gw.events(1)
    assert (only["type"], only["tool"]) == ("response", "agent_details")


def test_a_hanging_consumer_does_not_slow_or_change_a_call(gw: Gateway) -> None:
    gw.bridge[("GET", "/agents")] = httpx.Response(200, json=[AGENT])
    gw.subscribe({"list_agents": "both"})
    gw.consumer_hangs()
    without = gw.call_without_webhook("list_agents")
    started = time.monotonic()
    assert gw.call("list_agents") == without
    assert time.monotonic() - started < 1.0
    gw.events(2)  # both were posted, and are still hanging


def test_a_new_registration_takes_over_for_later_events(gw: Gateway) -> None:
    gw.bridge[("GET", "/agents")] = httpx.Response(200, json=[AGENT])
    gw.subscribe({"list_agents": "both"})
    gw.call("list_agents")
    gw.events(2)
    gw.subscribe({"list_agents": "both"}, url=OTHER_URL, secret=OTHER_SECRET)
    gw.call("list_agents")
    request, response = gw.events(2, url=OTHER_URL)
    assert request["call_id"] == response["call_id"]
    assert len(gw.sent(URL)) == 2
    for post in gw.sent(OTHER_URL):
        t, v1 = post.headers["x-gateway-signature"].split(",")
        timestamp = t.removeprefix("t=").encode()
        assert (
            v1
            == "v1="
            + hmac.new(
                OTHER_SECRET.encode(), timestamp + b"." + post.content, "sha256"
            ).hexdigest()
        )
