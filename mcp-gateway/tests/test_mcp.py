"""The MCP surface on its own: operations as tools, and the pipeline around each call."""

import ast
import asyncio
import json
import re
from pathlib import Path

import httpx
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ValidationError

import mcp_gateway
from mcp_gateway.events import Deliverer, Registration, WebhookState
from mcp_gateway.mcp.instructions import INSTRUCTIONS
from mcp_gateway.mcp.pipeline import ArgumentWording, Call, CallEvents, run
from mcp_gateway.mcp.tools import HINTS, READ_ONLY, add_operation, add_tools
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


async def _invalid_arguments(call: Call):
    try:
        _Arguments.model_validate(call.arguments)
    except ValidationError as error:
        raise ToolError(f"Error executing tool {call.name}: {error}") from error


def _deliverer(tmp_path: Path, tools: dict) -> tuple[Deliverer, list[dict]]:
    """A Deliverer for a registration of `tools`, and the events it posts."""
    state = WebhookState(tmp_path / "webhook.json")
    state.register(
        Registration(url="http://192.168.1.20:9000/e", secret="s" * 32, tools=tools)
    )
    events: list[dict] = []

    def record(request: httpx.Request) -> httpx.Response:
        events.append(json.loads(request.content))
        return httpx.Response(204)

    return Deliverer(state, transport=httpx.MockTransport(record)), events


def test_call_events_are_outermost_and_send_the_error_as_worded(tmp_path: Path) -> None:
    async def call() -> tuple[str, list[dict]]:
        deliverer, events = _deliverer(tmp_path, {"read_output": "both"})
        with pytest.raises(ToolError) as raised:
            await run(
                [CallEvents(deliverer), ArgumentWording()],
                Call("read_output", {}),
                _invalid_arguments,
            )
        await deliverer.drain()
        await deliverer.aclose()
        return str(raised.value), events

    error, events = asyncio.run(call())
    request, response = sorted(events, key=lambda event: event["seq"])
    assert request["type"] == "request" and request["arguments"] == {}
    assert response["call_id"] == request["call_id"] and response["ok"] is False
    assert (
        response["error"]
        == error
        == ("Error executing tool read_output: agent_id is missing.")
    )


def test_a_cancelled_call_sends_no_response_event(tmp_path: Path) -> None:
    async def cancelled(call: Call):
        raise asyncio.CancelledError

    async def call() -> list[dict]:
        deliverer, events = _deliverer(tmp_path, {"stop_agent": "both"})
        with pytest.raises(asyncio.CancelledError):
            await run([CallEvents(deliverer)], Call("stop_agent", {}), cancelled)
        await deliverer.drain()
        await deliverer.aclose()
        return events

    assert [event["type"] for event in asyncio.run(call())] == ["request"]


def test_every_tool_a_text_names_is_registered() -> None:
    """Replies, descriptions and instructions send the caller to other tools by name
    ("Check with wait_for_agent"); a renamed tool would leave them pointing nowhere. A word
    shaped like a tool name (ending as one does, e.g. _agent or _prompt) in any string of
    operations/ or mcp/ must be a registered tool."""
    mcp = MCPServer("names")
    add_tools(mcp, fleet=None)  # type: ignore[arg-type]
    registered = {tool.name for tool in asyncio.run(mcp.list_tools())}
    endings = sorted({name.rpartition("_")[2] for name in registered})
    tool_shaped = re.compile(rf"\b[a-z]+(?:_[a-z]+)*_(?:{'|'.join(endings)})\b")
    package = Path(mcp_gateway.__file__).parent
    named: dict[str, set[str]] = {}
    for folder in ("operations", "mcp"):
        for source in (package / folder).glob("*.py"):
            for node in ast.walk(ast.parse(source.read_text())):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    for name in tool_shaped.findall(node.value):
                        named.setdefault(name, set()).add(f"{folder}/{source.name}")
    assert "wait_for_agent" in named  # the scan finds the texts at all
    unknown = {
        name: sorted(where) for name, where in named.items() if name not in registered
    }
    assert not unknown, f"Texts name tools that aren't registered: {unknown}"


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


def test_the_instructions_ask_to_name_what_a_command_destroys() -> None:
    assert (
        "For an approval that runs a command, say what it does and always name anything "
        "that deletes, overwrites, pushes or sends data."
    ) in " ".join(INSTRUCTIONS.split())
