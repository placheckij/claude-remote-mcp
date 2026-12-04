"""The MCP surface on its own: operations as tools, and the pipeline around each call."""

import asyncio
import re
from pathlib import Path

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ValidationError

import mcp_gateway
from mcp_gateway.mcp.pipeline import ArgumentWording, Call, run
from mcp_gateway.mcp.tools import HINTS, READ_ONLY, add_operation
from mcp_gateway.operations import (
    AgentDetails,
    Effect,
    ListAgents,
    ReadOutput,
    Refusal,
    Reply,
)


def test_every_effect_has_its_hints() -> None:
    assert set(HINTS) == set(Effect)
    for operation in (ListAgents, AgentDetails, ReadOutput):
        assert operation.effect is Effect.READ_ONLY
    assert HINTS[Effect.READ_ONLY] is READ_ONLY


class _Refusing:
    name = "refusing"
    effect = Effect.ACTION

    async def run(self, agent_id: str) -> Reply:
        """Refuses every call."""
        raise Refusal(f"No agent {agent_id}.")


def test_a_refusal_is_a_tool_error_worded_as_the_sdk_words_one() -> None:
    server = MCPServer(name="t")
    add_operation(server, _Refusing())
    with pytest.raises(ToolError) as raised:
        asyncio.run(server.call_tool("refusing", {"agent_id": "w1:p1"}))
    assert str(raised.value) == "Error executing tool refusing: No agent w1:p1."


def test_middleware_runs_outermost_first_around_the_last_step() -> None:
    seen: list[str] = []

    def named(name: str):
        async def middleware(call: Call, next):
            seen.append(f"{name} in")
            result = await next(call)
            seen.append(f"{name} out")
            return result

        return middleware

    async def last(call: Call) -> str:
        seen.append(f"last {call.name}")
        return "done"

    call = Call("list_agents", {})
    result = asyncio.run(run([named("a"), named("b")], call, last))
    assert result == "done"
    assert seen == ["a in", "b in", "last list_agents", "b out", "a out"]


class _Arguments(BaseModel):
    agent_id: str


def test_invalid_arguments_are_one_sentence_chained_to_the_validation_error() -> None:
    async def sdk_call(call: Call):
        try:
            _Arguments.model_validate(call.arguments)
        except ValidationError as error:
            raise ToolError(f"Error executing tool {call.name}: {error}") from error

    with pytest.raises(ToolError) as raised:
        asyncio.run(run([ArgumentWording()], Call("read_output", {}), sdk_call))
    assert str(raised.value) == "Error executing tool read_output: agent_id is missing."
    assert isinstance(raised.value.__cause__, ValidationError)


def test_nothing_below_the_mcp_surface_imports_it() -> None:
    package = Path(mcp_gateway.__file__).parent
    for below in ("operations", "fleet", "bridge", "state", "infra"):
        for source in (package / below).glob("*.py"):
            found = re.findall(
                r"^(?:from|import) mcp_gateway\.mcp\b.*$",
                source.read_text(),
                flags=re.MULTILINE,
            )
            assert not found, f"{below}/{source.name}: {found}"
