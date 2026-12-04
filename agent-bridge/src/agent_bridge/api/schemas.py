"""Request and response bodies of the API, and their conversion from herdr's agent records.

Responses are trimmed to what a voice-driven caller needs; raw terminal output is capped.
"""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

from agent_bridge.herdr.models import HerdrAgent
from agent_bridge.screen import ApprovalPrompt

# Prompts go to herdr as one command-line argument; Linux caps a single argument at
# 128 KiB, and 20 000 characters stay below it even at 4 bytes each.
MAX_PROMPT_CHARS = 20_000


def _no_nul(value: str) -> str:
    # The OS can't pass a NUL byte in a command-line argument; running herdr would fail.
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")
    return value


ArgvText = Annotated[str, AfterValidator(_no_nul)]


class ContextUse(BaseModel):
    percent: int
    tokens: int
    window: int


class AgentSummary(BaseModel):
    id: str
    name: str | None
    title: str | None
    status: str
    cwd: str | None
    workspace_id: str
    # The question an idle or done agent ended its turn with, if any: it is waiting for
    # the user's answer, though herdr can't tell that from any other finished turn.
    question: str | None = None
    # `cwd` under the closest allowed root, e.g. "webapp/api" (names.project_of); None at
    # a root itself or outside every root.
    project: str | None = None
    # The account (AGENT_BRIDGE_ACCOUNTS) whose config its Claude Code runs on: the one it
    # was started with, or for a listed agent the one with its CLAUDE_CONFIG_DIR. None for
    # an unnamed config, or one that can't be read.
    account: str | None = None
    # How full its context window is, as its Claude Code last told its status line
    # (context/reader.py); only on GET /agents/{id}, and None when that isn't known.
    context: ContextUse | None = None


class StartedAgent(AgentSummary):
    # Whether the session has Claude Code's Remote Control. "blocked": it was asked for, but
    # Claude Code said the account's organization turns it off.
    remote_control: Literal["on", "off", "blocked"]


class Output(BaseModel):
    text: str
    truncated: bool


class MessageType(StrEnum):
    MESSAGE = "message"
    # One prompt to a group of agents: queued if the agent is busy, whoever sends it.
    EMERGENCY_BROADCAST = "emergency_broadcast"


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
    the options to pick from. No options: `question` is the screen's last lines instead."""

    question: str
    options: list[ApprovalOption]

    @classmethod
    def from_prompt(cls, prompt: ApprovalPrompt) -> "Approval":
        return cls(
            question=prompt.question,
            options=[
                ApprovalOption(key=option.key, label=option.label)
                for option in prompt.options
            ],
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
    # An agent's prompt that led straight to an approval: what the agent now asks.
    approval: Approval | None = None


class KeysRequest(BaseModel):
    keys: list[ArgvText] = Field(min_length=1, max_length=20)


class StartRequest(BaseModel):
    # A folder name under an allowed root, or an absolute path.
    project: ArgvText = Field(min_length=1)
    # Any spoken name; it's turned into one herdr accepts (names.herdr_name). By default
    # the folder's name.
    name: str | None = Field(default=None, min_length=1, max_length=200)
    # One of AGENT_BRIDGE_ACCOUNTS, any case; by default the one for the folder.
    account: str | None = Field(default=None, min_length=1, max_length=64)
    # Start with Claude Code's Remote Control, named like the agent. Off when left out, as
    # gateways from before it expect.
    remote_control: bool = False


class RenameRequest(BaseModel):
    # As in StartRequest.
    name: str = Field(min_length=1, max_length=200)


class HostInfo(BaseModel):
    # 1 is the API before /info; a gateway tells them apart by /info answering 404.
    api_version: int
    # From the state file; a gateway checks it when the bridge enrolls.
    bridge_id: str | None = None
    name: str
    platform: str
    bridge_version: str
    # None when herdr can't be run.
    herdr_version: str | None
    roots: list[str]
    accounts: list[str]
    max_agents: int


class ProjectFolder(BaseModel):
    cwd: str


def summarize(agent: HerdrAgent) -> AgentSummary:
    return AgentSummary(
        id=agent.pane_id,
        name=agent.name,
        title=agent.terminal_title_stripped,
        status=agent.agent_status,
        cwd=agent.foreground_cwd or agent.cwd,
        workspace_id=agent.workspace_id,
    )


def cap(text: str, limit: int) -> Output:
    """Keep the tail: the end of the terminal is where the latest answer is."""
    if len(text) <= limit:
        return Output(text=text, truncated=False)
    return Output(text=text[-limit:], truncated=True)
