"""What every command shares: what it is run with, reading the settings, and checking a
value's format."""

import argparse
import sys
from collections.abc import Callable
from dataclasses import dataclass

from agent_bridge.infra.exit_codes import ExitCode, Refused
from agent_bridge.infra.paths import Paths
from agent_bridge.settings import Settings


@dataclass(frozen=True)
class Context:
    """Where the files are, and what serves the app (tests replace it)."""

    paths: Paths
    run: Callable[..., None]


# What runs one command: its parsed arguments in, its exit code out.
Handler = Callable[[argparse.Namespace, Context], int]


def load_settings(paths: Paths, for_service: bool = True) -> Settings:
    try:
        settings = Settings.from_env(paths.env_file)
    except RuntimeError as error:
        raise Refused(str(error)) from None
    if for_service and (missing := settings.missing_for_service()):
        raise Refused(f"Set {', '.join(missing)} in {paths.env_file}.")
    return settings


def format_check(check: Callable[[str], str], value: str, what: str) -> ExitCode:
    try:
        check(value)
    except ValueError as error:
        print(f"{what} {error}.", file=sys.stderr)
        return ExitCode.INVALID
    return ExitCode.OK
