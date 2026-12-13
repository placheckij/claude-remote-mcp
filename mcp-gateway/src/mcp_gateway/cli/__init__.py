"""`mcp-gateway bridges …` adds, lists, renames and removes agent hosts in bridges.json
(bridges.py); `mcp-gateway enroll` opens a window for agent-bridges to add themselves
(enroll.py); `mcp-gateway webhook key` makes the key a webhook service registers with
(webhook.py); `mcp-gateway setup` installs this version as the service (setup.py);
`mcp-gateway upgrade` upgrades the uv tool install and runs its setup (upgrade.py).
commands.py parses the command line and runs them.

The running gateway takes changes in before its next request. On the gateway host the
installed wrapper runs this as the service user with the state folder set (setup.sh).
"""

from mcp_gateway.cli.commands import main

__all__ = ["main"]
