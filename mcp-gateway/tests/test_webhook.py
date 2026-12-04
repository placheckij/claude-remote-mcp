"""The webhook: its state (key, registration), delivery of signed events, the /webhook
routes, and the events around tool calls through /mcp."""

import asyncio
import hashlib
import hmac
import json
import logging
import re
import stat
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError
from starlette.testclient import TestClient

from mcp_gateway.bridge import AgentBridge
from mcp_gateway.enrollment import Refused
from mcp_gateway.infra.settings import Settings
from mcp_gateway.server import create_app
from mcp_gateway.state.registry import Registry
from mcp_gateway.webhook import SEQ_MAX, Deliverer, Registration, WebhookState
from oauth_seed import seed_access_token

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


def test_a_correct_key_resets_the_wrong_key_count(tmp_path: Path) -> None:
    state = WebhookState(tmp_path / "webhook.json")
    key = state.new_key()
    for _ in range(2):  # 4 wrong, 1 right, 4 wrong: never 5 in a row
        for _ in range(4):
            with pytest.raises(Refused) as refused:
                state.check_key("x" * 64, "192.168.1.66")
            assert refused.value.status == 401
        state.check_key(key, "192.168.1.66")


def test_no_key_says_how_to_make_one(tmp_path: Path) -> None:
    with pytest.raises(Refused) as refused:
        WebhookState(tmp_path / "webhook.json").check_key("x" * 64, "192.168.1.20")
    assert (refused.value.status, refused.value.code) == (401, "no_key")
    assert "mcp-gateway webhook key" in str(refused.value)


def test_a_registration_survives_a_restart(tmp_path: Path) -> None:
    state = WebhookState(tmp_path / "webhook.json")
    assert state.registration() is None
    registration = Registration(
        url="http://192.168.1.20:9000/hook",
        secret=SECRET,
        tools={"send_prompt": "both"},
    )
    state.register(registration)
    assert state.registration() == registration
    assert WebhookState(tmp_path / "webhook.json").registration() == registration


def test_registering_keeps_the_key_and_replaces_the_registration(
    tmp_path: Path,
) -> None:
    state = WebhookState(tmp_path / "webhook.json")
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
    state.check_key(key, "192.168.1.20")
    state.new_key()  # rotating the key leaves the registration
    assert WebhookState(tmp_path / "webhook.json").registration() == newer
    with pytest.raises(Refused):
        state.check_key(key, "192.168.1.20")


def test_a_registration_says_which_events_it_wants() -> None:
    registration = Registration(
        url="http://192.168.1.20:9000",
        secret=SECRET,
        tools={"a": "request", "b": "response", "c": "both"},
    )
    wanted = {
        (tool, kind)
        for tool in "abcd"
        for kind in ("request", "response")
        if registration.wants(tool, kind)
    }
    assert wanted == {
        ("a", "request"),
        ("b", "response"),
        ("c", "request"),
        ("c", "response"),
    }


@pytest.mark.parametrize(
    "fields",
    [
        {"secret": "short"},
        {"secret": "é" * 32},
        {"tools": {}},
        {"tools": {"send_prompt": "sometimes"}},
    ],
)
def test_a_registration_is_checked(fields: dict) -> None:
    with pytest.raises(ValidationError):
        Registration(
            **{
                "url": "http://192.168.1.20:9000",
                "secret": SECRET,
                "tools": {"a": "both"},
                **fields,
            }
        )


def test_an_unreadable_file_starts_over(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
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
        state,
        transport=httpx.MockTransport(record),
        clock=clock or (lambda: now),
        first_seq=first_seq,
        **options,
    )
    return deliverer, posts


@pytest.mark.asyncio
async def test_an_event_is_signed_with_the_consumers_secret(tmp_path: Path) -> None:
    deliverer, posts = make_deliverer(
        tmp_path, tools={"list_agents": "both"}, now=1_700_000_000.0
    )
    call_id = deliverer.request("list_agents", {"sender": "owner"})
    await deliverer.drain()
    await deliverer.aclose()
    (post,) = posts
    t, v1 = post.headers["x-gateway-signature"].split(",")
    assert t == "t=1700000000"
    assert (
        v1
        == "v1="
        + hmac.new(SECRET.encode(), b"1700000000." + post.content, "sha256").hexdigest()
    )
    body = json.loads(post.content)
    assert (
        body["type"] == "request"
        and body["call_id"] == call_id
        and body["arguments"] == {"sender": "owner"}
    )
    assert body["tool"] == "list_agents" and body["at"] == "2023-11-14T22:13:20.000Z"
    assert body["gateway_run"] == deliverer.gateway_run
    assert post.headers["x-gateway-event"] == "request"
    assert post.headers["content-type"] == "application/json"
    assert str(post.url) == URL


@pytest.mark.asyncio
async def test_modes_choose_which_events_go_out(tmp_path: Path) -> None:
    deliverer, posts = make_deliverer(
        tmp_path, tools={"list_agents": "request", "read_output": "response"}
    )
    first = deliverer.request("list_agents", {})
    deliverer.response(first, "list_agents", True, "ok")
    second = deliverer.request("read_output", {})
    deliverer.response(second, "read_output", True, "text")
    assert deliverer.request("stop_agent", {}) is None
    await deliverer.drain()
    await deliverer.aclose()
    assert first and second
    sent = sorted(
        (json.loads(p.content)["tool"], json.loads(p.content)["type"]) for p in posts
    )
    assert sent == [("list_agents", "request"), ("read_output", "response")]


@pytest.mark.asyncio
async def test_a_calls_two_events_share_its_id_and_seq_counts_up(
    tmp_path: Path,
) -> None:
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
    assert (
        bodies[2]["ok"] is False
        and bodies[2]["error"] == "Host is down"
        and "reply" not in bodies[2]
    )


@pytest.mark.asyncio
async def test_seq_starts_over_after_its_maximum(tmp_path: Path) -> None:
    deliverer, posts = make_deliverer(
        tmp_path, tools={"list_agents": "both"}, first_seq=SEQ_MAX
    )
    call_id = deliverer.request("list_agents", {})
    deliverer.response(call_id, "list_agents", True, "No agents are running.")
    await deliverer.drain()
    await deliverer.aclose()
    assert sorted(json.loads(p.content)["seq"] for p in posts) == [0, SEQ_MAX]


@pytest.mark.asyncio
async def test_past_the_cap_events_are_dropped_and_logged_once(
    tmp_path: Path, caplog
) -> None:
    release = asyncio.Event()

    async def blocked(request: httpx.Request) -> httpx.Response:
        await release.wait()
        return httpx.Response(204)

    deliverer, posts = make_deliverer(
        tmp_path, tools={"list_agents": "request"}, handler=blocked, max_in_flight=2
    )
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
async def test_a_dead_consumer_is_logged_at_most_once_a_minute(
    tmp_path: Path, caplog
) -> None:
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
    assert "ConnectError" in caplog.records[0].getMessage()
    assert "ConnectError" in caplog.records[1].getMessage()


@pytest.mark.asyncio
async def test_a_bad_url_is_counted_not_raised(tmp_path: Path, caplog) -> None:
    deliverer, _ = make_deliverer(tmp_path, tools={"list_agents": "request"})
    deliverer.state.register(
        Registration(url="not a url", secret=SECRET, tools={"list_agents": "request"})
    )
    with caplog.at_level(logging.WARNING, logger="mcp_gateway.webhook"):
        deliverer.request("list_agents", {})
        await deliverer.drain()
    await deliverer.aclose()
    assert len(caplog.records) == 1


@pytest.mark.asyncio
async def test_the_test_event_reports_why_it_failed(tmp_path: Path) -> None:
    answers: list = [
        httpx.Response(204),
        httpx.Response(500),
        httpx.ReadTimeout("slow"),
    ]

    async def answer(request: httpx.Request) -> httpx.Response:
        result = answers.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    deliverer, posts = make_deliverer(
        tmp_path, tools={"list_agents": "both"}, handler=answer
    )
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
    posts: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        posts.append(request)
        return httpx.Response(204)

    deliverer = Deliverer(
        WebhookState(tmp_path / "webhook.json"), transport=httpx.MockTransport(record)
    )
    assert deliverer.request("list_agents", {}) is None
    deliverer.response("id", "list_agents", True, "x")
    await deliverer.drain()
    await deliverer.aclose()
    assert posts == []


@pytest.mark.asyncio
async def test_the_request_event_has_the_arguments_as_they_were_at_the_call(
    tmp_path: Path,
) -> None:
    deliverer, posts = make_deliverer(tmp_path, tools={"list_agents": "request"})
    arguments = {"sender": "mac/w1:p1", "host": {"name": "mac"}}
    deliverer.request("list_agents", arguments)
    arguments["sender"] = "changed"
    arguments["host"]["name"] = "changed"
    await deliverer.drain()
    await deliverer.aclose()
    (post,) = posts
    assert json.loads(post.content)["arguments"] == {
        "sender": "mac/w1:p1",
        "host": {"name": "mac"},
    }


@pytest.mark.asyncio
async def test_proxy_variables_dont_reroute_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    received: list[bytes] = []

    async def consumer(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        length = re.search(rb"content-length: *(\d+)", head, re.IGNORECASE)
        await reader.readexactly(int(length.group(1)) if length else 0)
        received.append(head.split(b"\r\n")[0])
        writer.write(b"HTTP/1.1 204 No Content\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(consumer, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    # Loopback port 9 refuses at once: were the proxy used, the POST would fail there.
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    state = WebhookState(tmp_path / "webhook.json")
    state.register(
        Registration(
            url=f"http://127.0.0.1:{port}/events",
            secret=SECRET,
            tools={"list_agents": "both"},
        )
    )
    # httpx's own transport: given one, httpx ignores the proxy variables anyway.
    deliverer = Deliverer(state)
    deliverer.request("list_agents", {})
    await deliverer.drain()
    await deliverer.aclose()
    server.close()
    await server.wait_closed()
    assert received == [b"POST /events HTTP/1.1"]


@pytest.mark.asyncio
async def test_a_consumer_trickling_its_answer_is_cut_off_at_the_timeout(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def trickle(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            length = re.search(rb"content-length: *(\d+)", head, re.IGNORECASE)
            await reader.readexactly(int(length.group(1)) if length else 0)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
            for _ in range(
                1000
            ):  # a byte every 0.1 s: never idle for the 0.5 s per-phase timeout
                writer.write(b"x")
                await writer.drain()
                await asyncio.sleep(0.1)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(trickle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    state = WebhookState(tmp_path / "webhook.json")
    registration = Registration(
        url=f"http://127.0.0.1:{port}/e",
        secret=SECRET,
        tools={"list_agents": "request"},
    )
    state.register(registration)
    deliverer = Deliverer(state, timeout_s=0.5)
    started = time.monotonic()
    assert "within 0.5 s" in (await deliverer.test(registration) or "")
    assert time.monotonic() - started < 1.5
    started = time.monotonic()
    with caplog.at_level(logging.WARNING, logger="mcp_gateway.webhook"):
        deliverer.request("list_agents", {})
        await deliverer.drain()
    assert time.monotonic() - started < 1.5
    assert "1 failed" in caplog.text and "TimeoutError" in caplog.text
    await deliverer.aclose()
    server.close()
    await server.wait_closed()


@pytest.mark.asyncio
async def test_closing_lets_posts_finish_then_cancels_the_rest(tmp_path: Path) -> None:
    finished: list[str] = []

    async def answer(request: httpx.Request) -> httpx.Response:
        tool = json.loads(request.content)["tool"]
        if tool == "stop_agent":
            await asyncio.Event().wait()  # a consumer that never answers
        await asyncio.sleep(0.05)
        finished.append(tool)
        return httpx.Response(204)

    deliverer, posts = make_deliverer(
        tmp_path,
        tools={"list_agents": "request", "stop_agent": "request"},
        handler=answer,
        timeout_s=0.5,
    )
    deliverer.request("list_agents", {})
    deliverer.request("stop_agent", {})
    await asyncio.sleep(0.01)
    assert len(posts) == 2
    await asyncio.wait_for(deliverer.aclose(), 2)
    assert finished == ["list_agents"]
    await asyncio.wait_for(deliverer.drain(), 0.1)  # nothing left in flight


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
