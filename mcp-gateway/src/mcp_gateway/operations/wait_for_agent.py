"""wait_for_agent: wait until an agent finishes or needs an approval."""

from mcp_gateway.operations.operation import Effect, Operation, Reply
from mcp_gateway.operations.params import (
    MAX_WAIT_SECONDS,
    AgentId,
    AnySender,
    Lines,
    WaitSeconds,
)


class WaitForAgent(Operation):
    name = "wait_for_agent"
    effect = Effect.READ_ONLY

    async def run(
        self,
        agent_id: AgentId,
        wait_seconds: WaitSeconds = MAX_WAIT_SECONDS,
        lines: Lines = 20,
        sender: AnySender = None,
    ) -> Reply:
        """Wait until an agent finishes its current work or needs an approval, then return
        its status and latest output. Returns at once if it is already idle or done."""
        host, bare = await self.fleet.route(agent_id)
        result = await self._call(host.bridge.wait(bare, wait_seconds, lines))
        return Reply(self._reported(host, result, wait_seconds))
