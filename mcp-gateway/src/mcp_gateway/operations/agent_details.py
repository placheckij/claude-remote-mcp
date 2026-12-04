"""agent_details: one agent, with how full its context window is."""

from mcp_gateway.fleet import Fleet
from mcp_gateway.operations.operation import Effect, Reply
from mcp_gateway.operations.params import AgentId, AnySender
from mcp_gateway.operations.shared import helpers
from mcp_gateway.operations.speech import context_line


class AgentDetails:
    name = "agent_details"
    effect = Effect.READ_ONLY

    def __init__(self, fleet: Fleet):
        self.fleet = fleet
        self._call, self._shown, _ = helpers(fleet)

    async def run(self, agent_id: AgentId, sender: AnySender = None) -> Reply:
        """Show one agent's name, status, folder and how full its context window is."""
        host, bare = await self.fleet.route(agent_id)
        agent = await self._call(host.bridge.get_agent(bare))
        return Reply(f"{self._shown(host, agent)}\n{context_line(agent)}")
