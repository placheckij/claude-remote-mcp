"""The agent hosts behind the gateway: an agent-bridge client per registry record, which
host an agent id names, and asking hosts at once."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Generic, TypeAlias, TypeVar

from mcp_gateway.bridge import INFO_TIMEOUT_S, AgentBridge, BridgeError, Info
from mcp_gateway.fleet import addressing
from mcp_gateway.fleet.errors import (
    AmbiguousAgentId,
    HostFailed,
    HostOutdated,
    NoHosts,
    UnknownHost,
)
from mcp_gateway.fleet.versions import version_problem
from mcp_gateway.state.registry import Bridge, Registry

log = logging.getLogger(__name__)

T = TypeVar("T")


class Host:
    def __init__(self, record: Bridge, bridge: AgentBridge):
        self.record = record
        self.bridge = bridge
        # What the client was made with: `record` follows the registry and may already show
        # a new URL or token by the time _sync compares them.
        self.made_for = (record.url, record.token)

    @property
    def name(self) -> str:
        return self.record.name

    @property
    def api_version(self) -> int | None:
        """None until the bridge first answers."""
        return self.record.info["api_version"] if self.record.info else None


@dataclass(frozen=True)
class Answered(Generic[T]):
    """A host that answered `ask_each`'s question."""

    host: Host
    answer: T


@dataclass(frozen=True)
class Failed:
    """A host that failed, didn't answer in time, or whose answer couldn't be used."""

    host: Host
    error: BridgeError


@dataclass(frozen=True)
class Outdated:
    """A host the gateway doesn't call at its bridge's API version, with why."""

    host: Host
    problem: str


HostAnswer: TypeAlias = Answered[T] | Failed | Outdated


class Fleet:
    def __init__(
        self,
        registry: Registry,
        connect: Callable[[str, str], AgentBridge] = AgentBridge.connect,
        on_change: Callable[[list[str]], None] | None = None,
    ):
        self.registry = registry
        self.connect = connect
        self.on_change = on_change
        self._hosts: dict[str, Host] = {}
        # Clients of removed hosts, closed at shutdown: a request may still be using one.
        self._removed: list[AgentBridge] = []
        self._generation: int | None = None
        self._sync()

    async def refresh(self) -> None:
        """Takes in changes to the registry file; called before every MCP request."""
        self.registry.reload()
        self._sync()

    def all(self) -> list[Host]:
        # The registry may have taken in another process's change while saving its own.
        self._sync()
        return [self._host(record) for record in self.registry.bridges]

    def named(self, name: str) -> Host:
        for host in self.all():
            if host.name == name:
                return host
        if not self.registry.bridges:
            raise NoHosts()
        raise UnknownHost(name, self.registry.names())

    async def route(self, agent_id: str) -> tuple[Host, str]:
        """The host an agent id names and the id the bridge knows it by. A bare id is
        taken while one host is set up, as before there were several."""
        host, bare = self.host_of(agent_id)
        await self.usable(host)
        return host, bare

    def host_of(self, agent_id: str) -> tuple[Host, str]:
        """route() without asking whether the host's bridge can be called."""
        name, bare = addressing.parse(agent_id)
        hosts = self.all()
        if name is not None:
            host = self.named(name)
        elif len(hosts) == 1:
            host = hosts[0]
        elif not hosts:
            raise NoHosts()
        else:
            raise AmbiguousAgentId(bare, [host.name for host in hosts])
        return host, bare

    def show(self, host: Host, agent_id: str) -> str:
        """An agent id as the user sees it: with its host only when there are several."""
        return addressing.show(host.name, agent_id, len(self.registry.bridges) > 1)

    async def info(self, host: Host) -> Info:
        """Asks the bridge about itself and records the answer."""
        info = await host.bridge.info()
        self.registry.update_info(host.record.bridge_id, info.answer)
        host.record = self._record(host.record.bridge_id) or host.record
        return info

    async def ask_all(self) -> list[tuple[Host, Info | BridgeError]]:
        """Asks every host about itself at once and records the answers, as the gateway
        starts and `bridges list` does: their versions are current after an upgrade."""
        hosts = self.all()
        return list(
            zip(hosts, await _each(hosts, self.info, INFO_TIMEOUT_S), strict=True)
        )

    async def ask_each(
        self,
        hosts: list[Host],
        ask: Callable[[Host, Info], Awaitable[T]],
        timeout: float | None,
    ) -> list[HostAnswer[T]]:
        """Asks every host about itself, then `ask`s each one whose version the gateway
        calls, all at once; each host within `timeout` in all (None: the requests' own
        timeouts). An answer per host, in their order."""

        async def checked(host: Host) -> Answered[T] | Outdated:
            info = await self.info(host)
            problem = version_problem(host.name, info.api_version)
            if problem:
                return Outdated(host, problem)
            return Answered(host, await ask(host, info))

        answers = await _each(hosts, checked, timeout)
        return [
            Failed(host, answer) if isinstance(answer, BridgeError) else answer
            for host, answer in zip(hosts, answers, strict=True)
        ]

    async def usable(self, host: Host) -> None:
        """Refuses a host whose bridge version the gateway doesn't call. The bridge may
        have been updated since it last said, so it is asked again before refusing."""
        if version_problem(host.name, host.api_version) is None:
            return
        try:
            info = await self.info(host)
        except BridgeError as error:
            raise HostFailed(str(error)) from error
        problem = version_problem(host.name, info.api_version)
        if problem is not None:
            raise HostOutdated(problem)

    async def aclose(self) -> None:
        for bridge in [host.bridge for host in self._hosts.values()] + self._removed:
            await bridge.aclose()
        self._hosts, self._removed = {}, []

    # --- Clients -----------------------------------------------------------------------

    def _host(self, record: Bridge) -> Host:
        host = self._hosts[record.bridge_id]
        host.record = record
        return host

    def _record(self, bridge_id: str) -> Bridge | None:
        return next(
            (
                record
                for record in self.registry.bridges
                if record.bridge_id == bridge_id
            ),
            None,
        )

    def _sync(self) -> None:
        """A client for every record, once the registry took anything from the file; a new
        one when its URL or token changed."""
        if self._generation == self.registry.generation:
            return
        self._generation = self.registry.generation
        wanted = {record.bridge_id: record for record in self.registry.bridges}
        for bridge_id, host in list(self._hosts.items()):
            record = wanted.get(bridge_id)
            if record is None or (record.url, record.token) != host.made_for:
                self._removed.append(self._hosts.pop(bridge_id).bridge)
        for bridge_id, record in wanted.items():
            if bridge_id not in self._hosts:
                self._hosts[bridge_id] = Host(
                    record, self.connect(record.url, record.token)
                )
        if self.on_change:
            self.on_change(self.registry.names())


async def _each(
    hosts: list[Host], ask: Callable[[Host], Awaitable[T]], timeout: float | None
) -> list[T | BridgeError]:
    """`ask` for every host at once, each within `timeout` (None: the requests' own
    timeouts); a BridgeError in place of an answer that failed or came too late."""

    async def one(host: Host) -> T | BridgeError:
        try:
            return await asyncio.wait_for(ask(host), timeout)
        except TimeoutError:
            return BridgeError(f"It didn't answer within {timeout:g} s.")
        except BridgeError as error:
            return error
        except Exception as error:
            # Anything else one host's answer sets off fails that host only; logged
            # whole, as it is most likely a bug.
            log.exception("Asking %s failed unexpectedly", host.name)
            return BridgeError(f"Its answer couldn't be used ({type(error).__name__}).")

    return await asyncio.gather(*(one(host) for host in hosts))
