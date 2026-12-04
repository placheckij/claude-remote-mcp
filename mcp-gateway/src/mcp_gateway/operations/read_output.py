"""read_output: what an agent's terminal shows."""

from typing import Annotated

from pydantic import Field

from mcp_gateway.fleet import Fleet
from mcp_gateway.operations.operation import Effect, Reply
from mcp_gateway.operations.params import MAX_LINES, AgentId, AnySender
from mcp_gateway.operations.shared import helpers
from mcp_gateway.operations.speech import with_truncation_note


class ReadOutput:
    name = "read_output"
    effect = Effect.READ_ONLY

    def __init__(self, fleet: Fleet):
        self.fleet = fleet
        self._call, _, _ = helpers(fleet)

    async def run(
        self,
        agent_id: AgentId,
        lines: Annotated[
            int, Field(ge=1, le=MAX_LINES, description="How many recent lines.")
        ] = 20,
        sender: AnySender = None,
    ) -> Reply:
        """Read the latest lines of an agent's terminal (its recent answer or question)."""
        host, bare = await self.fleet.route(agent_id)
        output = await self._call(host.bridge.read_output(bare, lines))
        return Reply(with_truncation_note(output))
