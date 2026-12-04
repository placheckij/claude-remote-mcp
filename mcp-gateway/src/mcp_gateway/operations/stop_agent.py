"""stop_agent: an agent's end, with its terminal pane."""

from mcp_gateway.bridge import BridgeError, BridgeTimeout
from mcp_gateway.fleet import Fleet, Refusal
from mcp_gateway.operations.operation import Effect, Outcome, Reply, Unconfirmed
from mcp_gateway.operations.params import AgentId, AnySender


class StopAgent:
    name = "stop_agent"
    effect = Effect.STOP

    def __init__(self, fleet: Fleet):
        self.fleet = fleet

    async def run(self, agent_id: AgentId, sender: AnySender = None) -> Outcome:
        """Stop an agent and close its terminal pane. Ask the user to confirm first."""
        host, bare = await self.fleet.route(agent_id)
        try:
            await host.bridge.stop_agent(bare)
        except BridgeTimeout as error:
            # Not a refusal: agent-bridge stops only after a start under way, which can
            # outlast the request, and the pane still closes then.
            return Unconfirmed(
                f"{str(error).rstrip('.')}; {agent_id} may still stop. Check with list_agents "
                "before stopping it again."
            )
        except BridgeError as error:
            raise Refusal(str(error)) from error
        return Reply(f"Stopped {agent_id}.")
