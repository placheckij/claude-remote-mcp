"""One agent host and its agents, as the user addresses them: the bridge knows bare agent
ids ("w1:p1"), the user gives and hears them with the host in front while several hosts
are set up ("mac/w1:p1"). Every answer that names an agent comes back in the user's form."""

from collections.abc import Callable
from typing import TypeVar

from mcp_gateway.bridge import (
    START_TIMEOUT_S,
    Agent,
    AgentBridge,
    AgentDetails,
    Output,
    PromptResult,
    StartedAgent,
)
from mcp_gateway.fleet import addressing
from mcp_gateway.state.registry import Bridge

A = TypeVar("A", bound=Agent)


class Host:
    def __init__(
        self, record: Bridge, bridge: AgentBridge, several: Callable[[], bool]
    ):
        self.record = record
        self.bridge = bridge
        # Whether several hosts are set up now: ids then carry the host.
        self._several = several
        # What the client was made with: `record` follows the registry and may already show
        # a new URL or token by the time the fleet compares them.
        self.made_for = (record.url, record.token)

    @property
    def name(self) -> str:
        return self.record.name

    @property
    def api_version(self) -> int | None:
        """None until the bridge first answers."""
        return self.record.info["api_version"] if self.record.info else None

    def show(self, bare: str) -> str:
        """An agent id as the user sees it: with the host only when there are several."""
        return addressing.show(self.name, bare, self._several())

    def agent(self, bare: str) -> "AgentHandle":
        return AgentHandle(self, bare)

    async def list_agents(self) -> list[Agent]:
        return [_shown(self, agent) for agent in await self.bridge.list_agents()]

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
            await self.bridge.start_agent(
                project=project,
                name=name,
                account=account,
                remote_control=remote_control,
                timeout=timeout,
            ),
        )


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
            await self.host.bridge.prompt(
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
            await self.host.bridge.wait(self.bare, timeout_s, lines, expect_change)
        )

    async def send_keys(self, keys: list[str]) -> None:
        await self.host.bridge.send_keys(self.bare, keys)

    async def read_output(self, lines: int) -> Output:
        return await self.host.bridge.read_output(self.bare, lines)

    async def details(self) -> AgentDetails:
        return _shown(self.host, await self.host.bridge.get_agent(self.bare))

    async def rename(self, name: str) -> Agent:
        return _shown(self.host, await self.host.bridge.rename_agent(self.bare, name))

    async def stop(self) -> None:
        await self.host.bridge.stop_agent(self.bare)

    def _result(self, result: PromptResult) -> PromptResult:
        return result.model_copy(update={"agent": _shown(self.host, result.agent)})


def _shown(host: Host, agent: A) -> A:
    """`agent` with its id as the user sees it."""
    return agent.model_copy(update={"id": host.show(agent.id)})
