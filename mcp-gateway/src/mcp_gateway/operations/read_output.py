"""read_output: an agent's final reply, or what its terminal shows."""

from typing import Annotated

from pydantic import Field

from mcp_gateway.operations.operation import Effect, Operation, Reply
from mcp_gateway.operations.params import MAX_LINES, AgentId, AnySender
from mcp_gateway.operations.speech import with_truncation_note


class ReadOutput(Operation):
    name = "read_output"
    effect = Effect.READ_ONLY

    async def run(
        self,
        agent_id: AgentId,
        lines: Annotated[
            int,
            Field(
                ge=1,
                le=MAX_LINES,
                description="How many recent lines (the terminal only).",
            ),
        ] = 20,
        terminal: Annotated[
            bool,
            Field(
                description="Read the terminal instead of the agent's final reply: "
                "earlier messages and tool output."
            ),
        ] = False,
        sender: AnySender = None,
    ) -> Reply:
        """Read an agent's final reply once it has finished, or the latest lines of its
        terminal while it works or with terminal=true."""
        agent = await self.fleet.route(agent_id)
        source = "recent" if terminal else None
        output = await self._call(agent.read_output(lines, source))
        return Reply(with_truncation_note(output))
