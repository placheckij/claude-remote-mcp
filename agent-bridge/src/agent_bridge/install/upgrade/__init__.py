"""`agent-bridge upgrade`: upgrades the installed package to the latest release, then runs the
new version's setup, which restarts the service with it. A uv tool install from a checkout, a
wheel or git is moved to the published package; what it came from is left alone.

On Windows a running program's files can't be replaced, so the installed agent-bridge can't
upgrade itself. It runs from uvx's copy instead, which stops the scheduled task first:

    uvx --from claude-remote-mcp-agent-bridge@latest agent-bridge upgrade

@latest matters: without it uvx runs the installed tool's own environment.

Claude Code sessions run the status line relay (agent-bridge-statusline) on every render, and
on Windows each one holds the install's files too. So before stopping the task, the upgrade
takes the relay out of each Claude config whose statusLine runs it from this install (the
agents' configs, and a default config it was put in by hand), waits for the renders under way
to end, and puts back exactly what each config had before the new setup runs.
"""

from agent_bridge.install.upgrade import discover, host, relays, steps, versions
from agent_bridge.install.upgrade.discover import (
    FORMULA,
    PACKAGE,
    UVX,
    Install,
    InstallKind,
    find_install,
    parse_receipt,
)
from agent_bridge.install.upgrade.host import RealSystem, System, system
from agent_bridge.install.upgrade.relays import RELAY_POLL, RELAY_WAIT
from agent_bridge.install.upgrade.steps import run

__all__ = [
    "FORMULA",
    "PACKAGE",
    "RELAY_POLL",
    "RELAY_WAIT",
    "UVX",
    "Install",
    "InstallKind",
    "RealSystem",
    "System",
    "discover",
    "find_install",
    "host",
    "parse_receipt",
    "relays",
    "run",
    "steps",
    "system",
    "versions",
]
