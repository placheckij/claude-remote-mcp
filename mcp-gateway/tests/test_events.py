"""Call events: the webhook's state (key, registration) and delivery of signed events."""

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

import mcp_gateway
from mcp_gateway.events import SEQ_MAX, Deliverer, Registration, WebhookState

SECRET = "s" * 32


def test_a_new_key_is_stored_only_as_its_hash(tmp_path: Path) -> None:
    state = WebhookState(tmp_path / "webhook.json")
    key = state.new_key()
    text = (tmp_path / "webhook.json").read_text()
    assert key not in text and hashlib.sha256(key.encode()).hexdigest() in text
    assert stat.S_IMODE((tmp_path / "webhook.json").stat().st_mode) == 0o600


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


URL = "http://192.168.1.20:9000/events"


def make_deliverer(
    tmp_path: Path,
    tools: dict,
    now: float = 1_700_000_000.0,
    first_seq: int = 0,
    handler: Callable[[httpx.Request], Awaitable[httpx.Response]] | None = None,
    clock: Callable[[], float] | None = None,
    url: str = URL,
    **options,
) -> tuple[Deliverer, list[httpx.Request]]:
    state = WebhookState(tmp_path / "webhook.json")
    state.register(Registration(url=url, secret=SECRET, tools=tools))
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
    with caplog.at_level(logging.WARNING, logger="mcp_gateway.events"):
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
    with caplog.at_level(logging.WARNING, logger="mcp_gateway.events"):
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
    deliverer, _ = make_deliverer(
        tmp_path, tools={"list_agents": "request"}, url="not a url"
    )
    with caplog.at_level(logging.WARNING, logger="mcp_gateway.events"):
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
    with caplog.at_level(logging.WARNING, logger="mcp_gateway.events"):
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


@pytest.mark.asyncio
async def test_drain_returns_while_a_done_post_awaits_its_discard(
    tmp_path: Path,
) -> None:
    # A POST that ends in the loop pass drain() starts in (as one can in aclose()'s) stays in
    # the set until its discard callback runs; gathering it finishes without yielding, so
    # drain() must not spin on it.
    deliverer, posts = make_deliverer(tmp_path, tools={"list_agents": "request"})
    # Its POST runs in one step, before drain() below.
    deliverer.request("list_agents", {})
    await asyncio.wait_for(asyncio.create_task(deliverer.drain()), 0.1)
    assert len(posts) == 1
    await deliverer.aclose()


def test_events_build_on_infra_only() -> None:
    package = Path(mcp_gateway.__file__).parent / "events"
    for source in package.glob("*.py"):
        found = re.findall(
            r"^(?:from|import) (?:mcp_gateway\.(?!infra\b|events\b)\S+|mcp\b|starlette\b).*$",
            source.read_text(),
            flags=re.MULTILINE,
        )
        assert not found, f"events/{source.name}: {found}"
