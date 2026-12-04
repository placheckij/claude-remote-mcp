"""`agent-bridge serve | enroll | rename | unenroll | check | setup | upgrade | uninstall | save-agents | start-herdr`:
what the platform setups run. Their exit codes are `agent_bridge.infra.exit_codes.ExitCode`.
"""

from agent_bridge.cli.commands import main
from agent_bridge.infra.exit_codes import ExitCode

# Kept for the tests that check these codes by their old names.
FAILED = ExitCode.FAILED
SAVE_FAILED = ExitCode.SAVE_FAILED

__all__ = ["FAILED", "SAVE_FAILED", "main"]
