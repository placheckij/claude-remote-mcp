"""Request and response bodies of the API: the requests, the approval and prompt result as
they go out, and the agents' answer models (agents/models.py) the routes return.
"""

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

from agent_bridge.agents.models import (
    AgentSummary,
    ContextUse,
    HostInfo,
    MessageType,
    Output,
    Prompted,
    RenamedAgent,
    StartedAgent,
)
from agent_bridge.screen import ApprovalPrompt

__all__ = [
    "MAX_PROMPT_CHARS",
    "AgentSummary",
    "Approval",
    "ApprovalOption",
    "ArgvText",
    "ContextUse",
    "HostInfo",
    "KeysRequest",
    "MessageType",
    "Output",
    "ProjectFolder",
    "PromptRequest",
    "PromptResult",
    "RenameRequest",
    "RenamedAgent",
    "StartRequest",
    "StartedAgent",
    "WaitRequest",
]

# Prompts go to herdr as one command-line argument; Linux caps a single argument at
# 128 KiB, and 20 000 characters stay below it even at 4 bytes each.
MAX_PROMPT_CHARS = 20_000


def _no_nul(value: str) -> str:
    # The OS can't pass a NUL byte in a command-line argument; running herdr would fail.
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")
    return value


ArgvText = Annotated[str, AfterValidator(_no_nul)]


class PromptRequest(BaseModel):
    # The length check comes first, so its error names characters, not "items".
    text: Annotated[
        str, Field(min_length=1, max_length=MAX_PROMPT_CHARS), AfterValidator(_no_nul)
    ]
    timeout_s: int | None = Field(default=None, ge=1, le=3600)
    lines: int = Field(default=40, ge=1, le=500)
    # The id of the agent sending this, as the gateway shows it (e.g. "mac/w2:p1"); None for
    # the owner, and from gateways before it. An agent's prompt is handed over without
    # waiting, and queued if the agent is busy. Becomes required in the next release.
    sender: str | None = Field(
        default=None, pattern=r"^(?:[a-z][a-z0-9-]{0,31}/)?w[0-9A-Za-z]+:p[0-9A-Za-z]+$"
    )
    # An emergency broadcast is handed over as an agent's prompt is, the owner's too.
    message_type: MessageType = MessageType.MESSAGE


class WaitRequest(BaseModel):
    timeout_s: int | None = Field(default=None, ge=1, le=3600)
    lines: int = Field(default=40, ge=1, le=500)
    # Set right after answering the agent: its status is still the old one (e.g. blocked),
    # so first wait briefly for it to start working before waiting for it to settle.
    expect_change: bool = False


class ApprovalOption(BaseModel):
    # The digit that picks it, as answer_agent sends it.
    key: str
    label: str


class Approval(BaseModel):
    """What a blocked agent shows: the tool and command and the question, one per line, and
    the options to pick from. No options: `question` is the screen's last lines instead.
    `cut`: the question lost text; the rest is on the agent's screen or scrolled off it."""

    question: str
    options: list[ApprovalOption]
    cut: bool

    @classmethod
    def from_prompt(cls, prompt: ApprovalPrompt) -> "Approval":
        return cls(
            question=prompt.question,
            options=[
                ApprovalOption(key=option.key, label=option.label)
                for option in prompt.options
            ],
            cut=prompt.cut,
        )


class PromptResult(BaseModel):
    agent: AgentSummary
    output: Output
    # True when the agent was still working at the timeout; poll /output or /agents/{id}.
    timed_out: bool = False
    # True when herdr typed the prompt but saw no reaction within its 5 s window
    # (agent_prompt_stalled): it may still run, so it must not be sent again.
    unconfirmed: bool = False
    # "waited": an owner's prompt, waited for as above. For an agent's prompt, handed over
    # without waiting: "queued" when the agent was busy (Claude Code takes it in at its next
    # step), "sent" when it was idle. Then `agent` is as it was before sending, and `output`
    # is empty.
    delivery: Literal["waited", "queued", "sent"] = "waited"
    # Set when the agent is blocked on an approval: what it asks.
    approval: Approval | None = None

    @classmethod
    def from_prompted(cls, prompted: Prompted) -> "PromptResult":
        return cls(
            agent=prompted.agent,
            output=prompted.output,
            timed_out=prompted.timed_out,
            unconfirmed=prompted.unconfirmed,
            delivery=prompted.delivery,
            approval=(
                Approval.from_prompt(prompted.approval)
                if prompted.approval is not None
                else None
            ),
        )


class KeysRequest(BaseModel):
    keys: list[ArgvText] = Field(min_length=1, max_length=20)


class StartRequest(BaseModel):
    # A folder name under an allowed root, or an absolute path.
    project: ArgvText = Field(min_length=1)
    # Any spoken name; herdr gets a slug of it (names.herdr_name), the workspace and the
    # Claude Code session the name as given (names.display_name). By default the folder's
    # name, and the session is left unnamed.
    name: str | None = Field(default=None, min_length=1, max_length=200)
    # One of AGENT_BRIDGE_ACCOUNTS, any case; by default the one for the folder.
    account: str | None = Field(default=None, min_length=1, max_length=64)
    # Start with Claude Code's Remote Control, named like the session. Off when left out, as
    # gateways from before it expect.
    remote_control: bool = False


class RenameRequest(BaseModel):
    # As in StartRequest.
    name: str = Field(min_length=1, max_length=200)


class ProjectFolder(BaseModel):
    cwd: str
