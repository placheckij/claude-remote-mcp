"""agent-bridge's answers, with the fields the gateway reads. Each is required (a current
agent-bridge always sends it), some may be null; other fields are ignored."""

from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    ModelWrapValidatorHandler,
    PrivateAttr,
    model_validator,
)


class _Answer(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class Info(_Answer):
    """GET /info."""

    api_version: int
    bridge_id: str | None
    name: str
    platform: str
    bridge_version: str
    accounts: list[str]
    # The whole answer, as bridges.json records it.
    _answer: dict[str, Any] = PrivateAttr(default_factory=dict)

    @model_validator(mode="wrap")
    @classmethod
    def _keeps_answer(cls, data: Any, handler: ModelWrapValidatorHandler["Info"]):
        info = handler(data)
        if isinstance(data, dict):
            info._answer = dict(data)  # noqa: SLF001 - its own class
        return info

    @property
    def answer(self) -> dict[str, Any]:
        return self._answer


class Agent(_Answer):
    """GET /agents, PATCH /agents/{id}, and the agent in a prompt's or wait's answer."""

    id: str
    name: str | None
    title: str | None
    status: str
    cwd: str | None
    # The question an idle or done agent ended its turn with.
    question: str | None
    # Its folder under the closest allowed root, e.g. "webapp".
    project: str | None
    account: str | None


class RenamedAgent(Agent):
    """PATCH /agents/{id}. An older agent-bridge sends neither field."""

    # The name as given, which its workspace (and session, when renamed) shows.
    label: str | None = None
    # Whether its Claude Code session took the name too: not while it works or is blocked.
    session_renamed: bool | None = None


class Context(_Answer):
    """How full an agent's context window is."""

    percent: int
    tokens: int
    window: int


class AgentDetails(Agent):
    """GET /agents/{id}."""

    context: Context | None


class StartedAgent(Agent):
    """POST /agents."""

    remote_control: Literal["on", "off", "blocked"]


class Output(_Answer):
    """GET /agents/{id}/output: an agent's reply or its terminal's last lines."""

    text: str
    truncated: bool
    # "reply" or "screen"; an older agent-bridge sends none.
    source: str | None = None


class ApprovalOption(_Answer):
    key: str
    label: str


class Approval(_Answer):
    """What a blocked agent asks. No options: `question` is the screen's last lines."""

    question: str
    options: list[ApprovalOption]
    # The question lost text: the rest is on the agent's screen or scrolled off it. An
    # older agent-bridge sends none.
    cut: bool = False


class PromptResult(_Answer):
    """POST /agents/{id}/prompt and /wait."""

    agent: Agent
    output: Output
    timed_out: bool
    unconfirmed: bool
    delivery: Literal["waited", "queued", "sent"]
    approval: Approval | None
