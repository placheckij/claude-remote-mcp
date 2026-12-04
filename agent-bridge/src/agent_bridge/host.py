"""What /info says about the agent host itself."""

import re
import socket
from importlib.metadata import version

from agent_bridge.infra.platform import platform_name as platform_name

# 1 is the API before /info.
API_VERSION = 2

# Read once: an upgrade can delete the running version's package metadata.
BRIDGE_VERSION = version("claude-remote-mcp-agent-bridge")


def host_name() -> str:
    """The hostname as a slug, e.g. "Work-MacBook-Pro.local" → "work-macbook-pro"."""
    first = socket.gethostname().split(".")[0].lower()
    return re.sub(r"[^a-z0-9]+", "-", first).strip("-") or "agent-host"
