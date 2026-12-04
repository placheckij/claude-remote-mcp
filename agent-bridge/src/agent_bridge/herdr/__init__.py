"""The herdr CLI: its client, the answers it gives as models, and starting an agent."""

from agent_bridge.herdr.client import (
    SERVER_NOT_RUNNING,
    Herdr,
    HerdrError,
    command_line_length,
    subprocess_runner,
)
from agent_bridge.herdr.server import spawn_server
from agent_bridge.herdr.starting import (
    REMOTE_CONTROL_BLOCKED_TEXT,
    Started,
    start_agent,
)

__all__ = [
    "REMOTE_CONTROL_BLOCKED_TEXT",
    "SERVER_NOT_RUNNING",
    "Herdr",
    "HerdrError",
    "Started",
    "command_line_length",
    "spawn_server",
    "start_agent",
    "subprocess_runner",
]
