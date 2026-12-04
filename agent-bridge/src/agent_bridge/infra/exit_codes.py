"""The exit codes of agent-bridge's commands, and the refusal that ends one with FAILED."""

import enum


class ExitCode(enum.IntEnum):
    """Exit codes are part of the deploy contract the setups are built against: `enroll` and
    `rename` exit 3 when the name is taken (ask for another) and 4 when the gateway can't be
    reached; both exit 5 when the gateway took it but the state file couldn't be saved (the
    gateway has the new token and name, so keep them); `rename`, `check --token-format` and
    `--name-format` exit 2 for a value that won't do.
    """

    OK = 0
    FAILED = 1
    INVALID = 2
    NAME_TAKEN = 3
    UNREACHABLE = 4
    SAVE_FAILED = 5


class Refused(Exception):
    """Why a command or setup stopped: its message is printed, and the command exits with
    FAILED."""
