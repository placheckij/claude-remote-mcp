"""The gateway's tools: each operation registered as an MCP tool, with its hints."""

import inspect
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from mcp_gateway.fleet import Fleet
from mcp_gateway.operations import (
    AgentDetails,
    AnswerAgent,
    Effect,
    EmergencyBroadcast,
    ListAgents,
    Operation,
    ReadOutput,
    Refusal,
    RenameAgent,
    SendPrompt,
    StartAgent,
    StopAgent,
    WaitForAgent,
)


# Every tool sets all four hints: some directories (OpenAI's) reject a tool missing any.
# Idempotent means a repeated call changes nothing more, so a client may retry it.
def _hints(read_only: bool, destructive: bool, idempotent: bool) -> ToolAnnotations:
    return ToolAnnotations(
        read_only_hint=read_only,
        destructive_hint=destructive,
        idempotent_hint=idempotent,
        open_world_hint=False,
    )


READ_ONLY = _hints(read_only=True, destructive=False, idempotent=True)
ACTION = _hints(read_only=False, destructive=False, idempotent=False)
# The agent's own name doesn't count as taken, so renaming it again gives the same name.
RENAME = _hints(read_only=False, destructive=False, idempotent=True)
DESTRUCTIVE = _hints(read_only=False, destructive=True, idempotent=False)
# herdr never reuses a closed pane's id, so stopping again can't close another agent.
STOP = _hints(read_only=False, destructive=True, idempotent=True)

HINTS = {
    Effect.READ_ONLY: READ_ONLY,
    Effect.ACTION: ACTION,
    Effect.RENAME: RENAME,
    Effect.DESTRUCTIVE: DESTRUCTIVE,
    Effect.STOP: STOP,
}


def add_tools(mcp: MCPServer, fleet: Fleet) -> None:
    """Every operation over `fleet` as a tool of `mcp`."""
    # tools/list gives the tools in the order they're registered.
    for operation in (
        ListAgents(fleet),
        AgentDetails(fleet),
        ReadOutput(fleet),
        SendPrompt(fleet),
        EmergencyBroadcast(fleet),
        WaitForAgent(fleet),
        AnswerAgent(fleet),
        StartAgent(fleet),
        RenameAgent(fleet),
        StopAgent(fleet),
    ):
        add_operation(mcp, operation)


def add_operation(mcp: MCPServer, operation: Operation) -> None:
    """Add `operation` to `mcp` as the tool of its name: `run`'s parameters are the tool's
    arguments, its docstring the description, its effect the hints, and its outcome the
    reply text. A Refusal it raises is a ToolError, which the SDK words as
    "Error executing tool <name>: <refusal>"; anything else it takes for a crash and
    hides its text."""

    async def tool(**arguments: Any) -> str:
        try:
            return str(await operation.run(**arguments))
        except Refusal as refusal:
            raise ToolError(str(refusal)) from refusal

    # The SDK builds the schema from the signature, and names it (e.g. "list_agentsArguments")
    # after the function.
    tool.__name__ = operation.name
    tool.__signature__ = inspect.signature(  # type: ignore[attr-defined]
        operation.run, eval_str=True
    ).replace(return_annotation=str)
    mcp.add_tool(
        tool,
        description=operation.run.__doc__,
        annotations=HINTS[operation.effect],
    )
