"""The gateway client, its reply check and the address keeper."""

import asyncio
from pathlib import Path

import httpx
import pytest

from agent_bridge import gateway
from agent_bridge.gateway import (
    AddressKeeper,
    GatewayClient,
    GatewayError,
    GatewayErrorCode,
    Joined,
)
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
