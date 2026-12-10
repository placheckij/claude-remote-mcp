"""The gateway client, its reply check and the address keeper."""

import asyncio
import logging
import time
from pathlib import Path

import httpx
import pytest

from agent_bridge import gateway, state
from agent_bridge.gateway import (
    AddressKeeper,
    GatewayClient,
    GatewayError,
    GatewayErrorCode,
    Joined,
)
from agent_bridge.infra.file_lock import FileLock
from agent_bridge.state import Gateway, HostStateStore, State

URL = "http://192.168.1.10:8766"
REAL = httpx.AsyncClient
GOOD = {"name": "mac", "gateway_id": "g", "api_version": 2}


def serve(monkeypatch: pytest.MonkeyPatch, answer) -> None:
    """Has the client's httpx talk to `answer` instead of the network."""
    monkeypatch.setattr(
        gateway.client.httpx,
        "AsyncClient",
        lambda **kwargs: REAL(transport=httpx.MockTransport(answer), **kwargs),
    )


@pytest.mark.parametrize(
    ("reply", "accepted"),
    [
        (GOOD, True),
        ({"name": "mac", "gateway_id": "g"}, True),
        ({"name": "mac", "gateway_id": "g", "api_version": True}, True),
        ({**GOOD, "extra": [1]}, True),
        ({**GOOD, "api_version": None}, False),
        ({**GOOD, "api_version": "2"}, False),
        ({**GOOD, "api_version": 2.0}, False),
        ({**GOOD, "name": 5}, False),
        ({**GOOD, "gateway_id": None}, False),
        ({"gateway_id": "g"}, False),
        ([GOOD], False),
        (None, False),
    ],
)
def test_joined_accepts_what_the_old_check_accepted(
    monkeypatch: pytest.MonkeyPatch, reply, accepted: bool
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=reply)

    serve(monkeypatch, answer)
    client = GatewayClient(URL, "t")
    if accepted:
        joined = asyncio.run(client.report_address("b", None))
        assert isinstance(joined, Joined)
        assert joined.name == "mac"
    else:
        with pytest.raises(GatewayError) as caught:
            asyncio.run(client.report_address("b", None))
        assert str(caught.value) == f"{URL} answered, but not as an mcp-gateway"
        assert caught.value.status is None


def _recorded(monkeypatch: pytest.MonkeyPatch, token: str, call):
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=GOOD)

    serve(monkeypatch, answer)
    asyncio.run(call(GatewayClient(URL, token)))
    (request,) = seen
    return request


def test_the_client_sends_todays_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    request = _recorded(
        monkeypatch, "tok", lambda c: c.enroll("s" * 24, "bid", "http://h:1", "mac")
    )
    assert (request.method, request.url.path) == ("POST", "/enroll")
    assert "authorization" not in request.headers
    assert (
        request.content
        == b'{"secret":"%s","bridge_id":"bid","url":"http://h:1","token":"tok","name":"mac"}'
        % (b"s" * 24)
    )

    request = _recorded(
        monkeypatch, "tok", lambda c: c.report_address("bid", "http://h:1")
    )
    assert (request.method, request.url.path) == ("PUT", "/bridges/bid/address")
    assert request.headers["authorization"] == "Bearer tok"
    assert request.content == b'{"url":"http://h:1"}'

    request = _recorded(monkeypatch, "tok", lambda c: c.rename("bid", "studio"))
    assert (request.method, request.url.path) == ("PUT", "/bridges/bid/name")
    assert request.headers["authorization"] == "Bearer tok"
    assert request.content == b'{"name":"studio"}'

    request = _recorded(monkeypatch, "tok", lambda c: c.unenroll("bid"))
    assert (request.method, request.url.path) == ("DELETE", "/bridges/bid")
    assert request.headers["authorization"] == "Bearer tok"
    assert request.content == b""

    assert (
        "authorization"
        not in _recorded(monkeypatch, "", lambda c: c.rename("bid", "x")).headers
    )


def test_error_codes_equal_the_gateways_strings() -> None:
    assert GatewayErrorCode.NAME_TAKEN == "name_taken"
    assert GatewayErrorCode.NOT_ENROLLED == "not_enrolled"
    assert GatewayErrorCode.UNAUTHORIZED == "unauthorized"
    assert gateway.NOT_KNOWN == ("not_enrolled", "unauthorized")


def test_an_unknown_code_passes_through_as_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409, json={"error": {"code": "something_new", "message": "no"}}
        )

    serve(monkeypatch, answer)
    client = GatewayClient(URL, "t")
    with pytest.raises(GatewayError) as caught:
        asyncio.run(client.rename("b", "x"))
    assert caught.value.code == "something_new"
    assert type(caught.value.code) is str
    assert (str(caught.value), caught.value.status) == ("no", 409)


def test_the_keeper_writes_the_name_through_its_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(gateway.address, "REPORT_DELAYS", (0,))

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={**GOOD, "name": "studio"})

    serve(monkeypatch, answer)
    store = HostStateStore(tmp_path / "state.json")
    enrolled = Gateway(url=URL, gateway_id="g", name="mac")
    store.save(State(bridge_id="b" * 32, gateway=enrolled))
    keeper = AddressKeeper(
        GatewayClient(URL, "t"),
        enrolled,
        "b" * 32,
        "http://h:1",
        store,
    )

    asyncio.run(keeper.run())

    state = store.load()
    assert state is not None and state.gateway is not None
    assert state.gateway.name == "studio"


KEEPER_LOG = "agent_bridge.gateway.address"


def test_the_keeper_waits_briefly_for_a_held_state_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # A long wait would hold up the bridge's shutdown, which waits for this thread.
    assert gateway.address.RENAME_LOCK_WAIT_S < state.LOCK_WAIT_S
    monkeypatch.setattr(gateway.address, "RENAME_LOCK_WAIT_S", 0)
    monkeypatch.setattr(gateway.address, "REPORT_DELAYS", (0,))
    serve(
        monkeypatch,
        lambda request: httpx.Response(200, json={**GOOD, "name": "studio"}),
    )
    path = tmp_path / "state.json"
    store = HostStateStore(path)
    enrolled = Gateway(url=URL, gateway_id="g", name="mac")
    store.save(State(bridge_id="b" * 32, gateway=enrolled))
    keeper = AddressKeeper(
        GatewayClient(URL, "t"), enrolled, "b" * 32, "http://h:1", store
    )

    started = time.monotonic()
    with FileLock(path):
        asyncio.run(keeper.run())

    assert time.monotonic() - started < state.LOCK_WAIT_S / 2
    assert any(
        level == "WARNING" and "held by another process" in message
        for level, message in keeper_logs(caplog)
    )
    saved = store.load()
    assert saved is not None and saved.gateway == enrolled


def run_keeper(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answers: list
) -> tuple[list[float], int, State | None]:
    """Runs a keeper against `answers`, one per try (an exception is raised by the
    transport). Returns the delays it slept, the tries it made and the state after."""
    slept: list[float] = []

    async def sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(gateway.address.asyncio, "sleep", sleep)
    tries = []

    def answer(request: httpx.Request) -> httpx.Response:
        tries.append(request)
        reply = answers.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    serve(monkeypatch, answer)
    store = HostStateStore(tmp_path / "state.json")
    enrolled = Gateway(url=URL, gateway_id="g", name="mac")
    store.save(State(bridge_id="b" * 32, gateway=enrolled))
    keeper = AddressKeeper(
        GatewayClient(URL, "t"), enrolled, "b" * 32, "http://h:1", store
    )

    asyncio.run(keeper.run())

    return slept, len(tries), store.load()


def keeper_logs(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    return [
        (record.levelname, record.getMessage())
        for record in caplog.records
        if record.name == KEEPER_LOG
    ]


def failure(status: int, code: str = "bridge_unreachable") -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": "x"}})


def test_the_keeper_tries_again_after_a_passing_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    answers = [
        failure(502),
        httpx.ConnectError("refused"),
        httpx.Response(200, json={**GOOD, "name": "studio"}),
    ]

    caplog.set_level(logging.INFO, logger=KEEPER_LOG)

    slept, tries, state = run_keeper(monkeypatch, tmp_path, answers)

    # Each try after its delay, the first too: this bridge may not listen yet.
    assert slept == [1, 2, 4]
    assert tries == 3
    assert state is not None and state.gateway is not None
    assert state.gateway.name == "studio"
    assert keeper_logs(caplog) == [
        ("INFO", f"The gateway at {URL} has this host as studio, at http://h:1.")
    ]


def test_the_keeper_gives_up_after_its_last_try(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=KEEPER_LOG)

    slept, tries, state = run_keeper(monkeypatch, tmp_path, [failure(502)] * 5)

    assert slept == list(gateway.address.REPORT_DELAYS) == [1, 2, 4, 8, 16]
    assert tries == 5
    assert state is not None and state.gateway is not None
    assert state.gateway.name == "mac"
    assert keeper_logs(caplog) == [
        (
            "WARNING",
            f"Couldn't tell the gateway at {URL} this host's address (x). agent-bridge "
            f"works on, but the gateway may not reach it. {gateway.enrollment.ENROLL_AGAIN}",
        )
    ]


@pytest.mark.parametrize(
    ("status", "code"), [(401, "unauthorized"), (404, "not_enrolled")]
)
def test_the_keeper_gives_up_at_once_when_trying_again_cant_help(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    status: int,
    code: str,
) -> None:
    caplog.set_level(logging.INFO, logger=KEEPER_LOG)

    slept, tries, state = run_keeper(monkeypatch, tmp_path, [failure(status, code)])

    assert (slept, tries) == ([1], 1)
    assert state is not None and state.gateway is not None
    assert state.gateway.name == "mac"
    [(level, message)] = keeper_logs(caplog)
    assert level == "WARNING"
    assert message.endswith(gateway.enrollment.ENROLL_AGAIN)
