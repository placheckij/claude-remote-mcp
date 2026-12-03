"""The webhook's state: the gateway key and the registration."""

import asyncio
import hashlib
import hmac
import json
import logging
import stat
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from mcp_gateway.config import Settings
from mcp_gateway.enrollment import Refused
from mcp_gateway.server import create_app
from mcp_gateway.webhook import SEQ_MAX, Deliverer, Registration, WebhookState

SECRET = "s" * 32


def test_a_new_key_is_stored_only_as_its_hash(tmp_path: Path) -> None:
    state = WebhookState(tmp_path / "webhook.json")
    key = state.new_key()
    text = (tmp_path / "webhook.json").read_text()
    assert key not in text and hashlib.sha256(key.encode()).hexdigest() in text
    assert stat.S_IMODE((tmp_path / "webhook.json").stat().st_mode) == 0o600


def test_a_new_key_replaces_the_old_at_once(tmp_path: Path) -> None:
    running = WebhookState(tmp_path / "webhook.json")
    old = running.new_key()
    new = WebhookState(tmp_path / "webhook.json").new_key()  # as the CLI would
    running.check_key(new, "192.168.1.20")
    with pytest.raises(Refused) as refused:
        running.check_key(old, "192.168.1.20")
    assert (refused.value.status, refused.value.code) == (401, "wrong_key")


def test_wrong_keys_lock_out_one_address_for_a_while(tmp_path: Path) -> None:
    now = [1000.0]
    state = WebhookState(tmp_path / "webhook.json", clock=lambda: now[0])
    key = state.new_key()
    for _ in range(5):
        with pytest.raises(Refused):
            state.check_key("x" * 64, "192.168.1.66")
    with pytest.raises(Refused) as refused:
        state.check_key(key, "192.168.1.66")
    assert refused.value.status == 429
    state.check_key(key, "192.168.1.20")  # other addresses unaffected
    now[0] += 15 * 60
    state.check_key(key, "192.168.1.66")
    # The count was cleared with the lockout: one wrong key doesn't start it again.
    with pytest.raises(Refused) as again:
        state.check_key("x" * 64, "192.168.1.66")
    assert again.value.status == 401


def test_no_key_says_how_to_make_one(tmp_path: Path) -> None:
    with pytest.raises(Refused) as refused:
        WebhookState(tmp_path / "webhook.json").check_key("x" * 64, "192.168.1.20")
    assert (refused.value.status, refused.value.code) == (401, "no_key")
    assert "mcp-gateway webhook key" in str(refused.value)


def test_a_registration_survives_a_restart(tmp_path: Path) -> None:
    state = WebhookState(tmp_path / "webhook.json")
    assert state.registration() is None
    registration = Registration(url="http://192.168.1.20:9000/hook", secret=SECRET, tools={"send_prompt": "both"})
    state.register(registration)
    assert state.registration() == registration
    assert WebhookState(tmp_path / "webhook.json").registration() == registration


def test_registering_keeps_the_key_and_replaces_the_registration(tmp_path: Path) -> None:
    state = WebhookState(tmp_path / "webhook.json")
    key = state.new_key()
    state.register(Registration(url="http://192.168.1.20:9000", secret=SECRET, tools={"send_prompt": "both"}))
    newer = Registration(url="http://192.168.1.21:9000", secret=SECRET, tools={"list_agents": "request"})
    state.register(newer)
    state.check_key(key, "192.168.1.20")
    state.new_key()  # rotating the key leaves the registration
    assert WebhookState(tmp_path / "webhook.json").registration() == newer
    with pytest.raises(Refused):
        state.check_key(key, "192.168.1.20")


def test_a_registration_says_which_events_it_wants() -> None:
    registration = Registration(
        url="http://192.168.1.20:9000", secret=SECRET, tools={"a": "request", "b": "response", "c": "both"}
    )
    wanted = {(tool, kind) for tool in "abcd" for kind in ("request", "response") if registration.wants(tool, kind)}
    assert wanted == {("a", "request"), ("b", "response"), ("c", "request"), ("c", "response")}


@pytest.mark.parametrize("fields", [
    {"secret": "short"},
    {"secret": "é" * 32},
    {"tools": {}},
    {"tools": {"send_prompt": "sometimes"}},
])
def test_a_registration_is_checked(fields: dict) -> None:
    with pytest.raises(ValueError):
        Registration(**{"url": "http://192.168.1.20:9000", "secret": SECRET, "tools": {"a": "both"}, **fields})


def test_an_unreadable_file_starts_over(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    (tmp_path / "webhook.json").write_text("{nope")
    state = WebhookState(tmp_path / "webhook.json")
    assert state.registration() is None and "webhook.json" in caplog.text
    with pytest.raises(Refused) as refused:
        state.check_key("x" * 64, "192.168.1.20")
    assert refused.value.code == "no_key"


URL = "http://192.168.1.20:9000/events"


def make_deliverer(
    tmp_path: Path,
    tools: dict,
    now: float = 1_700_000_000.0,
    first_seq: int = 0,
    handler: Callable[[httpx.Request], Awaitable[httpx.Response]] | None = None,
    clock: Callable[[], float] | None = None,
    **options,
) -> tuple[Deliverer, list[httpx.Request]]:
    state = WebhookState(tmp_path / "webhook.json")
    state.register(Registration(url=URL, secret=SECRET, tools=tools))
    posts: list[httpx.Request] = []

    async def record(request: httpx.Request) -> httpx.Response:
        posts.append(request)
        return await handler(request) if handler else httpx.Response(204)

    deliverer = Deliverer(
        state, transport=httpx.MockTransport(record), clock=clock or (lambda: now), first_seq=first_seq, **options
    )
    return deliverer, posts


@pytest.mark.asyncio
async def test_an_event_is_signed_with_the_consumers_secret(tmp_path: Path) -> None:
    deliverer, posts = make_deliverer(tmp_path, tools={"list_agents": "both"}, now=1_700_000_000.0)
    call_id = deliverer.request("list_agents", {"sender": "owner"})
    await deliverer.drain()
    await deliverer.aclose()
    (post,) = posts
    t, v1 = post.headers["x-gateway-signature"].split(",")
    assert t == "t=1700000000"
    assert v1 == "v1=" + hmac.new(SECRET.encode(), b"1700000000." + post.content, "sha256").hexdigest()
    body = json.loads(post.content)
    assert body["type"] == "request" and body["call_id"] == call_id and body["arguments"] == {"sender": "owner"}
    assert body["tool"] == "list_agents" and body["at"] == "2023-11-14T22:13:20.000Z"
    assert body["gateway_run"] == deliverer.gateway_run
    assert post.headers["x-gateway-event"] == "request"
    assert post.headers["content-type"] == "application/json"
    assert str(post.url) == URL


@pytest.mark.asyncio
async def test_modes_choose_which_events_go_out(tmp_path: Path) -> None:
    deliverer, posts = make_deliverer(tmp_path, tools={"list_agents": "request", "read_output": "response"})
    first = deliverer.request("list_agents", {})
    deliverer.response(first, "list_agents", True, "ok")
    second = deliverer.request("read_output", {})
    deliverer.response(second, "read_output", True, "text")
    assert deliverer.request("stop_agent", {}) is None
    await deliverer.drain()
    await deliverer.aclose()
    assert first and second
    sent = sorted((json.loads(p.content)["tool"], json.loads(p.content)["type"]) for p in posts)
    assert sent == [("list_agents", "request"), ("read_output", "response")]


@pytest.mark.asyncio
async def test_a_calls_two_events_share_its_id_and_seq_counts_up(tmp_path: Path) -> None:
    deliverer, posts = make_deliverer(tmp_path, tools={"list_agents": "both"})
    call_id = deliverer.request("list_agents", {})
    deliverer.response(call_id, "list_agents", True, "No agents are running.")
    deliverer.response("other", "list_agents", False, "Host is down")
    await deliverer.drain()
    await deliverer.aclose()
    bodies = sorted((json.loads(p.content) for p in posts), key=lambda b: b["seq"])
    assert [b["seq"] for b in bodies] == [0, 1, 2]
    assert bodies[0]["call_id"] == bodies[1]["call_id"] == call_id
    assert bodies[1]["type"] == "response" and bodies[1]["ok"] is True
    assert bodies[1]["reply"] == "No agents are running." and "error" not in bodies[1]
    assert bodies[2]["ok"] is False and bodies[2]["error"] == "Host is down" and "reply" not in bodies[2]


@pytest.mark.asyncio
async def test_seq_starts_over_after_its_maximum(tmp_path: Path) -> None:
    deliverer, posts = make_deliverer(tmp_path, tools={"list_agents": "both"}, first_seq=SEQ_MAX)
    call_id = deliverer.request("list_agents", {})
    deliverer.response(call_id, "list_agents", True, "No agents are running.")
    await deliverer.drain()
    await deliverer.aclose()
    assert sorted(json.loads(p.content)["seq"] for p in posts) == [0, SEQ_MAX]


@pytest.mark.asyncio
async def test_past_the_cap_events_are_dropped_and_logged_once(tmp_path: Path, caplog) -> None:
    release = asyncio.Event()

    async def blocked(request: httpx.Request) -> httpx.Response:
        await release.wait()
        return httpx.Response(204)

    deliverer, posts = make_deliverer(tmp_path, tools={"list_agents": "request"}, handler=blocked, max_in_flight=2)
    with caplog.at_level(logging.WARNING, logger="mcp_gateway.webhook"):
        for _ in range(3):
            deliverer.request("list_agents", {})
        await asyncio.sleep(0.01)
        assert len(posts) == 2
        release.set()
        await deliverer.drain()
    await deliverer.aclose()
    assert len(posts) == 2
    (record,) = caplog.records
    assert "1 dropped" in record.getMessage()


@pytest.mark.asyncio
async def test_a_dead_consumer_is_logged_at_most_once_a_minute(tmp_path: Path, caplog) -> None:
    now = [1_700_000_000.0]

    async def dead(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    deliverer, posts = make_deliverer(
        tmp_path, tools={"list_agents": "request"}, handler=dead, clock=lambda: now[0]
    )
    with caplog.at_level(logging.WARNING, logger="mcp_gateway.webhook"):
        deliverer.request("list_agents", {})
        deliverer.request("list_agents", {})
        await deliverer.drain()
        assert len(caplog.records) == 1
        now[0] += 60
        deliverer.request("list_agents", {})
        await deliverer.drain()
    await deliverer.aclose()
    assert len(posts) == 3 and len(caplog.records) == 2
    assert "1 failed" in caplog.records[0].getMessage()
    assert "2 failed" in caplog.records[1].getMessage()


@pytest.mark.asyncio
async def test_a_bad_url_is_counted_not_raised(tmp_path: Path, caplog) -> None:
    deliverer, _ = make_deliverer(tmp_path, tools={"list_agents": "request"})
    deliverer.state.register(Registration(url="not a url", secret=SECRET, tools={"list_agents": "request"}))
    with caplog.at_level(logging.WARNING, logger="mcp_gateway.webhook"):
        deliverer.request("list_agents", {})
        await deliverer.drain()
    await deliverer.aclose()
    assert len(caplog.records) == 1


@pytest.mark.asyncio
async def test_the_test_event_reports_why_it_failed(tmp_path: Path) -> None:
    answers: list = [httpx.Response(204), httpx.Response(500), httpx.ReadTimeout("slow")]

    async def answer(request: httpx.Request) -> httpx.Response:
        result = answers.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    deliverer, posts = make_deliverer(tmp_path, tools={"list_agents": "both"}, handler=answer)
    registration = Registration(url=URL, secret=SECRET, tools={"list_agents": "both"})
    assert await deliverer.test(registration) is None
    assert await deliverer.test(registration) == "answered 500"
    assert "2 s" in (await deliverer.test(registration) or "")
    await deliverer.aclose()
    body = json.loads(posts[0].content)
    assert body["type"] == "test" and posts[0].headers["x-gateway-event"] == "test"
    assert set(body) == {"type", "seq", "gateway_run", "at"}


@pytest.mark.asyncio
async def test_no_registration_sends_nothing(tmp_path: Path) -> None:
    deliverer = Deliverer(WebhookState(tmp_path / "webhook.json"), transport=httpx.MockTransport(lambda r: 1 / 0))
    assert deliverer.request("list_agents", {}) is None
    deliverer.response("id", "list_agents", True, "x")
    await deliverer.drain()
    await deliverer.aclose()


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
        settings = Settings(oauth_passphrase="p" * 24, state_dir=state_dir, public_host="mcp.example.com")
        self.app = create_app(settings, deliverer=deliverer)

    def client(self, peer: tuple[str, int] = LAN) -> TestClient:
        # Not entered: the routes need no lifespan, which the MCP app allows only once.
        return TestClient(self.app, base_url="http://192.168.1.10:8766", client=peer)

    def register(self, headers=None, peer=LAN, **fields) -> httpx.Response:
        body = {"url": URL, "secret": SECRET, "tools": {"send_prompt": "both"}, **fields}
        return self.client(peer).post("/webhook", json=body, headers=self.auth if headers is None else headers)


@pytest.fixture
def hook(tmp_path: Path) -> Hook:
    return Hook(tmp_path)


def test_registers_a_webhook_after_its_test_event(hook: Hook) -> None:
    response = hook.register(tools={"send_prompt": "both"})
    assert response.status_code == 200
    assert response.json() == {"url": URL, "secret": "********", "tools": {"send_prompt": "both"}}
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
    second = hook.register(url="http://192.168.1.21:9000/other", tools={"list_agents": "request"})
    assert second.status_code == 200
    got = hook.client().get("/webhook", headers=hook.auth).json()
    assert got == {"url": "http://192.168.1.21:9000/other", "secret": "********", "tools": {"list_agents": "request"}}


@pytest.mark.parametrize(
    "url", ["https://192.168.1.20/x", "http://example.com/x", "http://8.8.8.8/x", "http://192.168.1.20/x?q=1",
            "http://192.168.1.20/x#f", "nonsense", "http://127.0.0.1:9000/x", "http://169.254.169.254/x",
            "http://[fe80::1]/x", "http://[::1]/x", "http://0.0.0.0/x", "http://[::ffff:8.8.8.8]/x",
            "http://user:pass@192.168.1.20/x"]
)
def test_refuses_a_url_off_the_lan(hook: Hook, url: str) -> None:
    response = hook.register(url=url)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "bad_url"
    assert hook.posts == []


@pytest.mark.parametrize(
    "url", ["http://10.0.0.5:9000/events", "http://172.16.0.9/x", "http://[fd00::5]:9000/x",
            "http://[::ffff:192.168.1.20]/x"]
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
    assert hook.client(("8.8.8.8", 1)).get("/webhook", headers=hook.auth).status_code == 404
    assert hook.posts == []
