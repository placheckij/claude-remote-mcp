"""rename_agent: an agent's new name."""

from typing import Annotated

from pydantic import Field

from mcp_gateway.bridge import RenamedAgent
from mcp_gateway.operations.operation import Effect, Operation, Reply
from mcp_gateway.operations.params import AgentId, AnySender


class RenameAgent(Operation):
    name = "rename_agent"
    effect = Effect.RENAME

    async def run(
        self,
        agent_id: AgentId,
        name: Annotated[
            str,
            Field(
                min_length=1,
                max_length=200,
                description="New name, as the user said or typed it.",
            ),
        ],
        sender: AnySender = None,
    ) -> Reply:
        """Rename an agent, its workspace and its Claude Code session (what the Claude app
        shows). The workspace and session keep the name as given, case, "|", "/" and ":"
        too; herdr's agent name becomes a slug like "my-agent" (with "-2" if another agent
        has it). The session keeps its old name while the agent works or waits for an
        approval. The reply gives the names it got."""
        # agent-bridge makes the slug: it knows the other agents' names.
        agent = await self.fleet.route(agent_id)
        renamed = await self._call(agent.rename(name))
        return Reply(_renamed(agent_id, renamed))


def _renamed(agent_id: str, renamed: RenamedAgent) -> str:
    # An older agent-bridge renames herdr's agent and workspace to the slug only.
    if renamed.label is None or renamed.label == renamed.name:
        said = f"Renamed {agent_id} to {renamed.name}."
    else:
        said = f'Renamed {agent_id} to "{renamed.label}" (herdr name {renamed.name}).'
    if renamed.session_renamed is False:
        said += (
            " Its Claude Code session kept its old name, as the agent is busy or waiting "
            "for an approval: rename it again when it is idle."
        )
    return said
