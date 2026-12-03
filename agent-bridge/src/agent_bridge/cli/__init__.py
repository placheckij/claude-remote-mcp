"""`agent-bridge serve | enroll | rename | unenroll | save-agents | check | setup | upgrade | uninstall | start-herdr`:
what the platform setups run.

Exit codes are part of the deploy contract the setups are built against: `enroll` and
`rename` exit 3 when the name is taken (ask for another) and 4 when the gateway can't be
reached; both exit 5 when the gateway took it but the state file couldn't be saved (the
gateway has the new token and name, so keep them); `rename` exits 6 when the
gateway is too old to rename hosts (rename it there); `rename`, `check --token-format` and
`--name-format` exit 2 for a value that won't do.
"""

from agent_bridge.cli.commands import main
from agent_bridge.cli.common import (
    FAILED,
    INVALID,
    NAME_TAKEN,
    OK,
    OUTDATED,
    SAVE_FAILED,
    UNREACHABLE,
)

__all__ = [
    "FAILED",
    "INVALID",
    "NAME_TAKEN",
    "OK",
    "OUTDATED",
    "SAVE_FAILED",
    "UNREACHABLE",
    "main",
]
