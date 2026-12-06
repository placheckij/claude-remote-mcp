"""`agent-bridge serve | enroll | rename | unenroll | check | setup | upgrade | uninstall | save-agents | start-herdr`:
what the platform setups run. Their exit codes are `agent_bridge.infra.exit_codes.ExitCode`.
"""

from agent_bridge.cli.commands import main

__all__ = ["main"]
