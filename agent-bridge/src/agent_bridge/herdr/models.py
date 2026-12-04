"""What herdr's CLI answers, as models: only the fields agent-bridge reads, under herdr's own
names. A field herdr leaves out reads as None; one that has to be there is required. Fields
herdr adds later are ignored."""

from enum import StrEnum
from typing import Annotated, NamedTuple

from pydantic import BaseModel, BeforeValidator, ConfigDict, StrictInt


class AgentStatus(StrEnum):
    IDLE = "idle"
    DONE = "done"
    WORKING = "working"
    BLOCKED = "blocked"
    UNKNOWN = "unknown"


# The states in which an agent may have ended its turn with a question for the user.
FINISHED = (AgentStatus.IDLE, AgentStatus.DONE)


class HerdrErrorCode(StrEnum):
    """The codes of herdr's errors that agent-bridge acts on, and its own for what herdr
    couldn't be asked."""

    AGENT_NOT_FOUND = "agent_not_found"
    PANE_NOT_FOUND = "pane_not_found"
    FOLDER_NOT_TRUSTED = "folder_not_trusted"
    PROMPT_TOO_LONG = "prompt_too_long"
    COMMAND_TOO_LONG = "command_too_long"
    TIMEOUT = "timeout"
    AGENT_NOT_IDLE = "agent_not_idle"
    AGENT_BLOCKED = "agent_blocked"
    AGENT_PANE_BUSY = "agent_pane_busy"
    AGENT_NOT_READY = "agent_not_ready"
    AGENT_PROMPT_STALLED = "agent_prompt_stalled"
    # When no server answers at its socket: none is there, or the one there refuses the
    # connection (its server died).
    SERVER_NOT_RUNNING = "server_not_running"
    HERDR_NOT_FOUND = "herdr_not_found"
    HERDR_NOT_RUNNABLE = "herdr_not_runnable"
    CLI_FAILED = "cli_failed"
    BAD_OUTPUT = "bad_output"


SERVER_NOT_RUNNING = HerdrErrorCode.SERVER_NOT_RUNNING


class _Answer(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class AgentSession(BaseModel):
    """What herdr's hook says of the conversation an agent runs. Anything else it says stays,
    so two panes' sessions compare whole."""

    model_config = ConfigDict(extra="allow", frozen=True)

    kind: str | None = None
    value: str | None = None


class HerdrPane(_Answer):
    pane_id: str
    terminal_id: str | None = None
    workspace_id: str | None = None
    cwd: str | None = None
    agent: str | None = None
    # Not an AgentStatus: a status a newer herdr adds passes through.
    agent_status: str | None = "unknown"
    agent_session: AgentSession | None = None

    def session_id(self, *, kind_checked: bool) -> str | None:
        """The conversation the hook says the pane runs. With `kind_checked`, only an id
        counts (not, say, a conversation's name); without, whatever value it gives."""
        session = self.agent_session
        if session is None or (kind_checked and session.kind != "id"):
            return None
        return session.value


class HerdrAgent(HerdrPane):
    workspace_id: str
    name: str | None = None
    foreground_cwd: str | None = None
    terminal_title_stripped: str | None = None


class Process(_Answer):
    pid: StrictInt | None = None
    name: str | None = None
    argv0: str | None = None
    cwd: str | None = None
    argv: list[str] | None = None


def _none_as_empty(value: object) -> object:
    return [] if value is None else value


def _object_or_none(value: object) -> object:
    """What herdr gives that isn't an object says nothing."""
    return value if isinstance(value, dict) else None


class ProcessInfo(_Answer):
    foreground_process_group_id: int | None = None
    shell_pid: StrictInt | None = None
    # Newest first.
    foreground_processes: Annotated[list[Process], BeforeValidator(_none_as_empty)] = []


class ServerStatus(_Answer):
    running: bool | None = None
    version: str | None = None
    # herdr 0.8: another version than this herdr; from 0.9: one this herdr can't work with.
    restart_needed: bool | None = None


class AgentList(_Answer):
    agents: list[HerdrAgent]


class PaneList(_Answer):
    panes: list[HerdrPane]


class AgentAnswer(_Answer):
    agent: HerdrAgent


class PromptAnswer(_Answer):
    # Empty when the prompt was only submitted, not waited for.
    agent: HerdrAgent | None = None


class ProcessInfoAnswer(_Answer):
    process_info: Annotated[ProcessInfo | None, BeforeValidator(_object_or_none)] = None


class _Workspace(_Answer):
    workspace_id: str


class _RootPane(_Answer):
    pane_id: str


class WorkspaceCreated(_Answer):
    workspace: _Workspace
    root_pane: _RootPane


class _Read(_Answer):
    text: str | None = None


class OutputMatch(_Answer):
    matched_line: str | None = None
    read: _Read | None = None


class Started(NamedTuple):
    agent: HerdrAgent
    # Whether the notice start_agent was asked to watch for was on screen.
    notice_shown: bool
