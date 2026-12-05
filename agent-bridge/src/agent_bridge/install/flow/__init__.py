"""`agent-bridge setup` and `uninstall` as every platform runs them: install agent-bridge as a
service of the user who runs it, from the installed package, and enroll it with the gateway.

Safe to re-run, e.g. after an upgrade: it asks only for what's missing and keeps the token and
the enrollment. A host set up from a checkout is taken over the same way: its settings, token
and enrollment stay, and the service runs the package from then on. What a platform's service
is (a launch agent, a systemd unit) is its `Service`; what else differs by OS is its
`Platform` (install/platform.py).
"""

from agent_bridge.infra.exit_codes import ExitCode
from agent_bridge.install.common import PREFIX
from agent_bridge.install.flow.config import InstallConfig
from agent_bridge.install.flow.model import (
    Installed,
    Options,
    Plan,
    Progress,
    Service,
    ServiceFacts,
    System,
)
from agent_bridge.install.flow.posix import PosixSystem, output, stable_command
from agent_bridge.install.flow.questions import DEFAULT_PORT, canonical
from agent_bridge.install.flow.run import (
    remove_with_temporary,
    run_setup,
    run_uninstall,
    setup,
    uninstall,
)

# Kept for the test that checks this code by its old name.
FAILED = ExitCode.FAILED

__all__ = [
    "DEFAULT_PORT",
    "FAILED",
    "PREFIX",
    "InstallConfig",
    "Installed",
    "Options",
    "Plan",
    "PosixSystem",
    "Progress",
    "Service",
    "ServiceFacts",
    "System",
    "canonical",
    "output",
    "remove_with_temporary",
    "run_setup",
    "run_uninstall",
    "setup",
    "stable_command",
    "uninstall",
]
