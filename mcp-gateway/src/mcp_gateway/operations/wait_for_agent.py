"""wait_for_agent: wait until an agent finishes or needs an approval."""

from mcp_gateway.fleet import Fleet
from mcp_gateway.operations.operation import Effect, Reply
from mcp_gateway.operations.params import (
    MAX_WAIT_SECONDS,
    AgentId,
    AnySender,
    Lines,
    WaitSeconds,
)
from mcp_gateway.operations.shared import helpers


class WaitForAgent:
    name = "wait_for_agent"
    effect = Effect.READ_ONLY

    def __init__(self, fleet: Fleet):
        self.fleet = fleet
        self._call, _, self._reported = helpers(fleet)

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
