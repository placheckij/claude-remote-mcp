"""Running programs, and the environment they get. Standard library only (the context relay
imports it)."""

import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from agent_bridge.infra.platform import NO_WINDOW

SETTINGS_PREFIX = "AGENT_BRIDGE_"


def is_bridge_setting(name: str, *, ignore_case: bool) -> bool:
    """Whether the environment variable `name` is one of agent-bridge's settings. Windows
    names variables without regard to case."""
    return (name.upper() if ignore_case else name).startswith(SETTINGS_PREFIX)


def bridge_env(
    environ: Mapping[str, str] | None = None, *, ignore_case: bool
) -> dict[str, str]:
    """`environ` (this process's by default) without agent-bridge's settings, which would win
    over the env file the service reads."""
    return {
        name: value
        for name, value in (os.environ if environ is None else environ).items()
        if not is_bridge_setting(name, ignore_case=ignore_case)
    }


@dataclass(frozen=True)
class Completed:
    returncode: int
    stdout: str


def run(
    argv: Sequence[str],
    *,
    encoding: str | None = None,
    errors: str = "strict",
    timeout: float | None = None,
    env: Mapping[str, str] | None = None,
    cwd: str | Path | None = None,
    no_window: bool = False,
) -> Completed:
    """Runs `argv` and captures its stdout, decoded as `encoding` (the locale's by default).
    Raises OSError if it can't start, and subprocess.TimeoutExpired past `timeout`; a caller
    keeps the failure result it had."""
    options: dict[str, object] = {"capture_output": True}
    if timeout is not None:
        options["timeout"] = timeout
    if env is not None:
        options["env"] = env
    if cwd is not None:
        options["cwd"] = cwd
    if no_window:
        options["creationflags"] = NO_WINDOW
    if encoding is None:
        options["text"] = True
    result = subprocess.run(argv, **options)  # type: ignore[call-overload]
    stdout = (
        result.stdout if encoding is None else result.stdout.decode(encoding, errors)
    )
    return Completed(result.returncode, stdout)
