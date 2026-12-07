"""The tools' argument types: what claude.ai may pass, checked before a tool runs."""

from typing import Annotated, Any

from pydantic import AfterValidator, Field

from mcp_gateway.fleet.ids import AGENT_ID, HOST_NAME
from mcp_gateway.infra.time_budget import MAX_WAIT_SECONDS

# Checked here so nothing else (paths, query strings, options) ends up in the bridge's URL.
AgentId = Annotated[
    str,
    Field(
        pattern=rf"^{AGENT_ID}$",
        description='Agent id from list_agents, e.g. "w1:p1" or "mac/w1:p1".',
    ),
]
WaitSeconds = Annotated[
    int,
    Field(
        ge=5,
        le=MAX_WAIT_SECONDS,
        description=f"How long to wait for the agent to finish, at most {MAX_WAIT_SECONDS} s.",
    ),
]
# list_agents' and emergency_broadcast's filters (operations.agent_filter).
HostFilter = Annotated[
    str | None,
    Field(
        pattern=f"^{HOST_NAME}$",
        description="Only this agent host's agents, as list_agents names it.",
    ),
]
ProjectFilter = Annotated[
    str | None,
    # Not blank: a filter that strips to nothing would quietly pick every agent.
    Field(
        min_length=1,
        max_length=200,
        pattern=r"\S",
        description='Only agents in this project folder, e.g. "webapp".',
    ),
]
OWNER = "owner"
# Who sends a prompt, as the caller says: nothing checks it. The owner's prompts are waited
# for; agents' are handed over at once (queued if the agent is busy) and prefixed with this.
Sender = Annotated[
    str,
    Field(
        pattern=rf"^(?:{OWNER}|{AGENT_ID})$",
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
Lines = Annotated[
    int,
    Field(
        ge=1, le=MAX_LINES, description="Output lines to return (the terminal only)."
    ),
]


# agent-bridge hands the prompt to herdr as one command-line argument, which the OS limits
# in size and which can't hold a NUL byte; agent-bridge refuses the same.
MAX_PROMPT_CHARS = 20_000


def _no_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")
    return value


PromptText = Annotated[
    str,
    Field(
        min_length=1,
        max_length=MAX_PROMPT_CHARS,
        description="The prompt, as the user said it.",
    ),
    AfterValidator(_no_nul),
]
