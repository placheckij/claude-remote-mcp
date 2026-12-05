"""One fake agent-bridge per host, reached through the fleet's own `connect` seam (an
AgentBridge over httpx's MockTransport), and the registry that lists those hosts. The
`hosts` and `fleet` fixtures in conftest.py build on it; tests import its names, and
`run`/`refused` to call operations on that fleet."""

import asyncio
from collections.abc import Coroutine
from pathlib import Path
from typing import Any, TypeVar

import httpx
import pytest

from mcp_gateway.bridge import AgentBridge
from mcp_gateway.fleet import Fleet, Refusal
from mcp_gateway.state.registry import Registry

T = TypeVar("T")

# Every host's bridge token.
TOKEN = "b" * 32
AGENT: dict[str, Any] = {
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
INFO: dict[str, Any] = {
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


def info(name: str = "mac", api_version: int = 2, **changes: Any) -> dict[str, Any]:
    return {**INFO, "name": name, "api_version": api_version, **changes}


def url(name: str) -> str:
    return f"http://{name}.lan:8765"


def agents(*ids: str, **changes: Any) -> httpx.Response:
    """A GET /agents answer listing AGENT under each id."""
    return httpx.Response(
        200, json=[{**AGENT, "id": agent_id, **changes} for agent_id in ids]
    )


def result(
    status: str = "done",
    text: str = "",
    *,
    truncated: bool = False,
    timed_out: bool = False,
    **changes: Any,
) -> httpx.Response:
    """A prompt or wait answer: AGENT with `status`, and its output."""
    return httpx.Response(
        200,
        json={
            "agent": {**AGENT, "status": status},
            "output": {"text": text, "truncated": truncated},
            "timed_out": timed_out,
            "unconfirmed": False,
            "delivery": "waited",
            "approval": None,
            **changes,
        },
    )


def refusal(status: int, code: str, message: str) -> httpx.Response:
    """agent-bridge refusing a request, as it words errors."""
    return httpx.Response(status, json={"error": {"code": code, "message": message}})


class FakeAgentBridge:
    """Stands in for one host's agent-bridge: records requests and answers from a route
    table of (method, path) -> a Response, a function of the request (sync or async)
    giving one, or an exception to raise. `down` refuses every connection."""

    def __init__(self, routes: dict | None = None):
        self.routes: dict = dict(routes or {})
        self.requests: list[httpx.Request] = []
        self.down = False

    def __call__(self, request: httpx.Request) -> Any:
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        self.requests.append(request)
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        response = self.routes[(request.method, request.url.path)]
        if isinstance(response, Exception):
            raise response
        return response(request) if callable(response) else response

    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]


class Hosts:
    """Fake agent-bridges by host name, the registry listing the hosts added, and the
    `connect` that reaches each host's fake. A fake answers GET /info for its host until
    a test routes it otherwise."""

    def __init__(self, registry: Registry):
        self.registry = registry
        self.fakes: dict[str, FakeAgentBridge] = {}
        # The URLs connect() was asked for, in order.
        self.connected: list[str] = []

    def add(self, *names: str, **changes: Any) -> None:
        """Lists each host in the registry with info(name, **changes) as both its last
        seen /info and its fake's answer to GET /info. Change either afterwards with
        `route` or `registry.update_info`."""
        for name in names:
            answer = info(name, **changes)
            self.route(name, "GET", "/info", httpx.Response(200, json=answer))
            self.registry.add(name, url(name), TOKEN, answer)

    def bridge_id(self, name: str) -> str:
        return next(r.bridge_id for r in self.registry.bridges if r.name == name)

    def fake(self, name: str) -> FakeAgentBridge:
        """The host's fake, made on first use: also for a host added to the registry
        file by others while a fleet runs."""
        return self.fakes.setdefault(
            name,
            FakeAgentBridge({("GET", "/info"): httpx.Response(200, json=info(name))}),
        )

    def route(self, name: str, method: str, path: str, response: Any) -> None:
        self.fake(name).routes[(method, path)] = response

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

    def fleet(self) -> Fleet:
        return Fleet(self.registry, self.connect)


def hosts_in(state_dir: Path) -> Hosts:
    return Hosts(Registry(state_dir / "bridges.json"))


def run(call: Coroutine[Any, Any, T]) -> T:
    """An operation's (or any) call, run to its end."""
    return asyncio.run(call)


def refused(call: Coroutine[Any, Any, Any]) -> str:
    """The text of the Refusal `call` raises; fails the test if it raises none."""
    with pytest.raises(Refusal) as raised:
        asyncio.run(call)
    return str(raised.value)
