"""The herdr CLI: its client, the answers it gives as models, and starting an agent."""

from agent_bridge.herdr.client import (
    Herdr,
    HerdrError,
    command_line_length,
    subprocess_runner,
)
from agent_bridge.herdr.models import (
    FINISHED,
    SERVER_NOT_RUNNING,
    AgentAnswer,
    AgentList,
    AgentSession,
    AgentStatus,
    HerdrAgent,
    HerdrErrorCode,
    HerdrPane,
    OutputMatch,
    PaneList,
    Process,
    ProcessInfo,
    ProcessInfoAnswer,
    PromptAnswer,
    ServerStatus,
    Started,
    WorkspaceCreated,
)
from agent_bridge.herdr.server import server_running, spawn_server
from agent_bridge.herdr.starting import REMOTE_CONTROL_BLOCKED_TEXT, start_agent

__all__ = [
    "FINISHED",
    "REMOTE_CONTROL_BLOCKED_TEXT",
    "SERVER_NOT_RUNNING",
    "AgentAnswer",
    "AgentList",
    "AgentSession",
    "AgentStatus",
    "Herdr",
    "HerdrAgent",
    "HerdrError",
    "HerdrErrorCode",
    "HerdrPane",
    "OutputMatch",
    "PaneList",
    "Process",
    "ProcessInfo",
    "ProcessInfoAnswer",
    "PromptAnswer",
    "ServerStatus",
    "Started",
    "WorkspaceCreated",
    "command_line_length",
    "server_running",
    "spawn_server",
    "start_agent",
    "subprocess_runner",
]
