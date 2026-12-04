"""`agent-bridge setup` and `uninstall` on Windows: agent-bridge as a scheduled task of the user
who runs it. It starts at logon, in that user's session (next to their herdr server), with no
window, and again every minute while it isn't running. Another task starts herdr's server at
logon unless one runs, so agents can start after a restart before anyone opens herdr (skipped
with --no-herdr-service). Setup adds a firewall rule for the port on Private networks, the one
step that asks for admin rights. A host set up with setup.ps1 from a checkout is taken over:
the task runs the package from then on. The rest of setup is flow's.
"""

from agent_bridge.install.flow import Options
from agent_bridge.install.windows.firewall import (
    RULE,
    firewall_rule_commands,
    remove_rule_command,
)
from agent_bridge.install.windows.machine import (
    WindowsSystem,
    excluded_ranges,
    quoted,
    system,
)
from agent_bridge.install.windows.model import Listener, Paths, System
from agent_bridge.install.windows.processes import (
    holder,
    is_bridge,
    pe_subsystem,
    serving,
)
from agent_bridge.install.windows.run import relays, setup, stop_for_upgrade, uninstall
from agent_bridge.install.windows.service import WindowsService
from agent_bridge.install.windows.tasks import (
    HERDR_TASK,
    TASK,
    Task,
    bridge_command,
    enabled,
    herdr_task_xml,
    service_command,
    task_xml,
)

__all__ = [
    "HERDR_TASK",
    "RULE",
    "TASK",
    "Listener",
    "Options",
    "Paths",
    "System",
    "Task",
    "WindowsService",
    "WindowsSystem",
    "bridge_command",
    "enabled",
    "excluded_ranges",
    "firewall_rule_commands",
    "herdr_task_xml",
    "holder",
    "is_bridge",
    "pe_subsystem",
    "quoted",
    "relays",
    "remove_rule_command",
    "service_command",
    "serving",
    "setup",
    "stop_for_upgrade",
    "system",
    "task_xml",
    "uninstall",
]
