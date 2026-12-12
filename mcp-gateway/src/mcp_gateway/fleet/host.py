"""One agent host and its agents, as the user addresses them: the bridge knows bare agent
ids ("w1:p1"), the user gives and hears them with the host in front while several hosts
are set up ("mac/w1:p1"). Every answer that names an agent comes back in the user's form.
Nothing outside the fleet reaches the host's bridge client or registry record."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypeVar

from mcp_gateway.bridge import (
    Agent,
    AgentBridge,
    AgentDetails,
    Info,
    Output,
    PromptResult,
    RenamedAgent,
    StartedAgent,
)
from mcp_gateway.fleet import ids
from mcp_gateway.infra.time_budget import START_TIMEOUT_S

if TYPE_CHECKING:
    from mcp_gateway.state.registry import Bridge

A = TypeVar("A", bound=Agent)


class Host:
    def __init__(
        self, record: "Bridge", bridge: AgentBridge, several: Callable[[], bool]
    ):
        self._record = record
        self._bridge = bridge
        # Whether several hosts are set up now: ids then carry the host.
        self._several = several
        # What the client was made with: the record follows the registry and may already
        # show a new URL or token by the time the fleet compares them.
        self.made_for = (record.url, record.token)

    @property
    def name(self) -> str:
        return self._record.name

    @property
    def url(self) -> str:
        return self._record.url

    @property
    def bridge_id(self) -> str:
        return self._record.bridge_id

    # What the host said in its last known /info; None before it first answered. Read with
    # .get: the registry checks only a saved answer's api_version, and asking the host
    # replaces it.

    @property
    def api_version(self) -> int | None:
        return self._record.info["api_version"] if self._record.info else None

    @property
    def platform(self) -> str | None:
        """As agent-bridge names it: "darwin", "linux" or "windows"."""
        return _text(self._record.info, "platform")

    @property
    def bridge_version(self) -> str | None:
        return _text(self._record.info, "bridge_version")

    def follow(self, record: "Bridge") -> None:
        """Takes in the host's record as the registry has it now; the fleet's to call."""
        self._record = record

    def show(self, bare: str) -> str:
        """An agent id as the user sees it: with the host only when there are several."""
        return ids.show(self.name, bare, self._several())

    def agent(self, bare: str) -> "AgentHandle":
        return AgentHandle(self, bare)

    async def info(self) -> Info:
        """What the bridge says about itself now. Not recorded: Fleet.info records it."""
        return await self._bridge.info()

    async def agents(self) -> list[tuple["AgentHandle", Agent]]:
        """Its agents, each as a handle and as the bridge describes it."""
        return [
            (self.agent(agent.id), _shown(self, agent))
            for agent in await self._bridge.list_agents()
        ]

    async def has_project(self, project: str) -> bool:
        """Whether a project name resolves to a folder on this host."""
        return await self._bridge.find_project(project) is not None

    async def start_agent(
        self,
        *,
        project: str,
        name: str | None = None,
        account: str | None = None,
        remote_control: bool = False,
        timeout: float = START_TIMEOUT_S,
    ) -> StartedAgent:
        return _shown(
            self,
            await self._bridge.start_agent(
                project=project,
                name=name,
                account=account,
                remote_control=remote_control,
                timeout=timeout,
            ),
        )

    async def aclose(self) -> None:
        await self._bridge.aclose()


class AgentHandle:
    """One agent on its host. `id` is as the user gives it, `bare` as its bridge knows it."""

    def __init__(self, host: Host, bare: str):
        self.host = host
        self.bare = bare

    @property
    def id(self) -> str:
        return self.host.show(self.bare)

    async def prompt(
        self,
        text: str,
        timeout_s: int,
        lines: int,
        sender: "AgentHandle | None" = None,
        message_type: str | None = None,
    ) -> PromptResult:
        """`sender`: the sending agent, None for the owner."""
        return self._result(
            await self._bridge.prompt(
                self.bare,
                text,
                timeout_s,
                lines,
                sender=None if sender is None else sender.id,
                message_type=message_type,
            )
        )

    async def wait(
        self, timeout_s: int, lines: int, expect_change: bool = False
    ) -> PromptResult:
        return self._result(
            await self._bridge.wait(self.bare, timeout_s, lines, expect_change)
        )

    async def send_keys(self, keys: list[str]) -> None:
        await self._bridge.send_keys(self.bare, keys)

    async def read_output(self, lines: int, source: str | None = None) -> Output:
        return await self._bridge.read_output(self.bare, lines, source)

    async def details(self) -> AgentDetails:
        return _shown(self.host, await self._bridge.get_agent(self.bare))

    async def rename(self, name: str) -> RenamedAgent:
        return _shown(self.host, await self._bridge.rename_agent(self.bare, name))

    async def stop(self) -> None:
        await self._bridge.stop_agent(self.bare)

    @property
    def _bridge(self) -> AgentBridge:
        # The handle is the host's own way to one agent, so it shares the host's client.
        return self.host._bridge  # noqa: SLF001 - same module

    def _result(self, result: PromptResult) -> PromptResult:
        return result.model_copy(update={"agent": _shown(self.host, result.agent)})


def _shown(host: Host, agent: A) -> A:
    """`agent` with its id as the user sees it."""
    return agent.model_copy(update={"id": host.show(agent.id)})


def _text(info: dict[str, Any] | None, key: str) -> str | None:
    value = (info or {}).get(key)
    return value if isinstance(value, str) else None
