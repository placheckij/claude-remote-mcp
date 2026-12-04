"""What every command shares: the exit codes, the refusal that exits 1, and reading
the settings."""

import sys
from collections.abc import Callable

from agent_bridge.config import Settings
from agent_bridge.state import (
    env_file,
)

OK, FAILED, INVALID, NAME_TAKEN, UNREACHABLE, SAVE_FAILED, OUTDATED = (
    0,
    1,
    2,
    3,
    4,
    5,
    6,
)


# The gateway's codes for a host it has no record of with this token (lan/enrollment.py).
NOT_KNOWN = ("not_enrolled", "unauthorized")


class _Refused(Exception):
    """What to print before exiting with 1."""


def _settings(for_service: bool = True) -> Settings:
    try:
        settings = Settings.from_env()
    except RuntimeError as error:
        raise _Refused(str(error)) from None
    if for_service and (missing := settings.missing_for_service()):
        raise _Refused(f"Set {', '.join(missing)} in {env_file()}.")
    return settings


def _format(check: Callable[[str], str], value: str, what: str) -> int:
    try:
        check(value)
    except ValueError as error:
        print(f"{what} {error}.", file=sys.stderr)
        return INVALID
    return OK
