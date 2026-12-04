"""Bring back the Claude Code agents saved in `agents.json` after the host or herdr's server
restarts: each in a workspace of its own, on its account, with its arguments and, when it
can, its conversation. A restored agent is never sent a prompt.
"""

from agent_bridge.restore.run import restore
from agent_bridge.restore.watcher import watch

__all__ = ["restore", "watch"]
