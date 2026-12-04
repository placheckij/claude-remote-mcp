"""agent_details: one agent, with how full its context window is."""

from mcp_gateway.operations.operation import Effect, Operation, Reply
from mcp_gateway.operations.params import AgentId, AnySender
from mcp_gateway.operations.speech import context_line, describe


class AgentDetails(Operation):
    name = "agent_details"
    effect = Effect.READ_ONLY

    async def run(self, agent_id: AgentId, sender: AnySender = None) -> Reply:
        """Show one agent's name, status, folder and how full its context window is."""
        agent = await self.fleet.route(agent_id)
        details = await self._call(agent.details())
        return Reply(f"{describe(details)}\n{context_line(details)}")
