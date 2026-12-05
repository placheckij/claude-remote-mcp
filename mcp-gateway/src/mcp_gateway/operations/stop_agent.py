"""stop_agent: an agent's end, with its terminal pane."""

from mcp_gateway.operations.operation import (
    Effect,
    Operation,
    Outcome,
    Reply,
    Unconfirmed,
)
from mcp_gateway.operations.params import AgentId, AnySender


class StopAgent(Operation):
    name = "stop_agent"
    effect = Effect.STOP

    async def run(self, agent_id: AgentId, sender: AnySender = None) -> Outcome:
        """Stop an agent and close its terminal pane. Ask the user to confirm first."""
        agent = await self.fleet.route(agent_id)
        # agent-bridge stops only after a start under way, which can outlast the request,
        # and the pane still closes then.
        unconfirmed = await self._act(
            agent.stop(),
            happened=f"{agent_id} may still stop",
            check_with="list_agents",
            retry="stopping it",
        )
        if isinstance(unconfirmed, Unconfirmed):
            return unconfirmed
        return Reply(f"Stopped {agent_id}.")
