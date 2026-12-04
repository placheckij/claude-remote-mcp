"""rename_agent: an agent's new name."""

from typing import Annotated

from pydantic import Field

from mcp_gateway.fleet import Fleet
from mcp_gateway.operations.operation import Effect, Reply
from mcp_gateway.operations.params import AgentId, AnySender
from mcp_gateway.operations.shared import helpers


class RenameAgent:
    name = "rename_agent"
    effect = Effect.RENAME

    def __init__(self, fleet: Fleet):
        self.fleet = fleet
        self._call, _, _ = helpers(fleet)

    async def run(
        self,
        agent_id: AgentId,
        name: Annotated[
            str,
            Field(
                min_length=1,
                max_length=200,
                description="New name, any words, as the user said it.",
            ),
        ],
        sender: AnySender = None,
    ) -> Reply:
        """Rename an agent and its workspace. The name is turned into a slug like
        "my-agent" (with "-2" if another agent has it); the reply gives the name it got."""
        # agent-bridge makes the slug: it knows the other agents' names.
        host, bare = await self.fleet.route(agent_id)
        agent = await self._call(host.bridge.rename_agent(bare, name))
        return Reply(f"Renamed {agent_id} to {agent.name}.")
