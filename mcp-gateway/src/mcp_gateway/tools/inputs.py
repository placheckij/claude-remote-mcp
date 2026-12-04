"""The tools' hints and argument types: what claude.ai may pass, checked before a tool
runs."""

from typing import Annotated, Any

from mcp.types import ToolAnnotations
from pydantic import Field

from mcp_gateway.state.registry import NAME_PATTERN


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

# Checked here so nothing else (paths, query strings, options) ends up in the bridge's URL.
AgentId = Annotated[
    str,
    Field(
        pattern=rf"^(?:{NAME_PATTERN}/)?w[0-9A-Za-z]+:p[0-9A-Za-z]+$",
        description='Agent id from list_agents, e.g. "w1:p1" or "mac/w1:p1".',
    ),
]
# Nothing is sent until a tool returns, and claude.ai gives up on a tool call long before
# its docs' 240 s: after about 60 s in Claude Code (55 s waits come back, 60 s ones fail
# with "The operation timed out"), and after about 30 s in voice mode (a prompt that took
# 30 s came back as "MCP tool call failed", though it had been typed). The cap leaves room
# for the calls around the wait (bridge.WAIT_MARGIN_S); a longer wait would fail after
# the prompt was already typed.
MAX_WAIT_SECONDS = 20
WaitSeconds = Annotated[
    int,
    Field(
        ge=5,
        le=MAX_WAIT_SECONDS,
        description=f"How long to wait for the agent to finish, at most {MAX_WAIT_SECONDS} s.",
    ),
]
OWNER = "owner"
# Who sends a prompt, as the caller says: nothing checks it. The owner's prompts are waited
# for; agents' are handed over at once (queued if the agent is busy) and prefixed with this.
Sender = Annotated[
    str,
    Field(
        pattern=rf"^(?:{OWNER}|(?:{NAME_PATTERN}/)?w[0-9A-Za-z]+:p[0-9A-Za-z]+)$",
        description=(
            f'"{OWNER}" when a person asked for this in the Claude app. If you are a Claude '
            "Code agent, your own agent id instead: <host>/$HERDR_PANE_ID, the host as "
            "list_agents names yours (usually your short lowercase hostname); "
            "$HERDR_PANE_ID alone while list_agents shows ids without hosts."
        ),
    ),
]
# The same for every other tool: any value is taken and never checked or used.
AnySender = Annotated[
    Any,
    Field(
        description=(
            f'"{OWNER}" when a person asked for this in the Claude app, or your own agent id if '
            "you are a Claude Code agent, as for send_prompt. It only records who asked."
        ),
    ),
]
# Output is read aloud: a few dozen lines is already more than anyone listens to.
MAX_LINES = 60
Lines = Annotated[int, Field(ge=1, le=MAX_LINES, description="Output lines to return.")]


# agent-bridge hands the prompt to herdr as one command-line argument, which the OS limits
# in size and which can't hold a NUL byte; agent-bridge refuses the same.
MAX_PROMPT_CHARS = 20_000


def _no_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")
    return value
