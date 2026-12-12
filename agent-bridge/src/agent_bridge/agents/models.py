"""What the agents' services answer with, and their conversion from herdr's agent records.

Answers are trimmed to what a voice-driven caller needs; raw terminal output is capped.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

from agent_bridge.herdr.models import HerdrAgent
from agent_bridge.screen import ApprovalPrompt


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


class RemoteControl(StrEnum):
    """Whether a started session has Claude Code's Remote Control; the values are the wire's."""

    ON = "on"
    OFF = "off"
    # It was asked for, but Claude Code said the account's organization turns it off.
    BLOCKED = "blocked"


class StartedAgent(AgentSummary):
    # A RemoteControl value; spelled out, so the API's schema stays as it is.
    remote_control: Literal["on", "off", "blocked"]


class RenamedAgent(AgentSummary):
    # The name as given (names.display_name): the workspace's label, and the session's when
    # session_renamed.
    label: str
    # Whether `/rename` was typed into its Claude Code; not while it works or waits for an
    # approval, where the text would be queued or the Enter would answer the approval.
    session_renamed: bool


class Output(BaseModel):
    text: str
    truncated: bool
    # "reply": a finished agent's final message, as its Claude Code's Stop hook saved it
    # (turns/hook.py); "screen": its terminal's last lines.
    source: Literal["reply", "screen"] = "screen"


class MessageType(StrEnum):
    MESSAGE = "message"
    # One prompt to a group of agents: queued if the agent is busy, whoever sends it.
    EMERGENCY_BROADCAST = "emergency_broadcast"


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


class Delivery(StrEnum):
    """How a prompt reached the agent; the values are the wire's."""

    WAITED = "waited"
    QUEUED = "queued"
    SENT = "sent"


@dataclass(frozen=True)
class Prompted:
    """A prompt's or a wait's outcome, as the API's PromptResult tells it."""

    agent: AgentSummary
    output: Output
    # True when the agent was still working at the timeout.
    timed_out: bool = False
    # True when herdr typed the prompt but saw no reaction within its 5 s window
    # (agent_prompt_stalled): it may still run, so it must not be sent again.
    unconfirmed: bool = False
    delivery: Delivery = Delivery.WAITED
    # Set when the agent is blocked on an approval: what it asks.
    approval: ApprovalPrompt | None = None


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
