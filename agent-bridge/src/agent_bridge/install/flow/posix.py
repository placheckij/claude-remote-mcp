"""What macOS and Linux run the same way."""

import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from agent_bridge.infra.exit_codes import ExitCode
from agent_bridge.infra.paths import Paths
from agent_bridge.infra.platform import Os, current, is_superuser
from agent_bridge.infra.process import bridge_env, run
from agent_bridge.install.common import (
    Refused,
)
from agent_bridge.install.flow.questions import executable


def stable_command(
    invoked: str, which: Callable[[str], str | None] = shutil.which
) -> str:
    """The path of the agent-bridge that was run, as one that survives upgrades: links are kept
    (uv tool's ~/.local/bin shim), and a Homebrew version's own folder, or a link into it
    (Homebrew's bin), becomes its opt link."""
    if os.sep not in invoked:
        found = which(invoked)
        if found is None:
            raise Refused(f"can't find {invoked} on the PATH")
        invoked = found
    path = Path(os.path.abspath(invoked))
    # Followed one link at a time: the version's bin links on to its virtualenv's script.
    for _ in range(10):
        # In its real folder: the opt link's bin is the version's, and a relative ../Cellar
        # climbs from where a linked folder (a ~/bin linked to Homebrew's bin) points.
        path = Path(os.path.realpath(path.parent)) / path.name
        parts = path.parts
        if "Cellar" in parts:
            cellar = parts.index("Cellar")
            if len(parts) > cellar + 3:
                # <prefix>/Cellar/<formula>/<version>/... -> <prefix>/opt/<formula>/...
                return str(
                    Path(
                        *parts[:cellar], "opt", parts[cellar + 1], *parts[cellar + 3 :]
                    )
                )
        if not path.is_symlink():
            break
        path = Path(os.path.normpath(path.parent / path.readlink()))
    return os.path.abspath(invoked)


class PosixSystem:
    """The parts of a real Mac or Linux host that don't depend on its service manager."""

    # Where herdr is looked for when it isn't on the PATH.
    herdr_places: tuple[str, ...] = ()
    # The OS whose defaults its files follow; None: the one it runs.
    kind: Os | None = None

    def __init__(self) -> None:
        self.home = Path.home()
        self.files = Paths.defaults(self.kind or current(), self.home, os.environ)

    def is_root(self) -> bool:
        return is_superuser()

    def in_checkout(self) -> bool:
        # A checkout's agent-bridge runs from <checkout>/.venv.
        return (Path(sys.prefix).parent / "agent-bridge" / "pyproject.toml").is_file()

    def in_uv_cache(self) -> bool:
        # uvx's environments are <uv cache>/archive-v0/<id>.
        return Path(sys.prefix).parent.name.startswith("archive-v")

    def hostname(self) -> str:
        return socket.gethostname()

    def command(self) -> str:
        return stable_command(sys.argv[0])

    def find_herdr(self) -> str | None:
        """The herdr on PATH, else one in the usual places."""
        for path in (
            shutil.which("herdr"),
            self.home / ".local/bin/herdr",
            *self.herdr_places,
        ):
            if path and executable(str(path)):
                return str(path)
        return None

    def bridge(self, *args: str, capture: bool = False) -> tuple[int, str]:
        environment = bridge_env(ignore_case=False)
        # What was printed so far goes first: piped, Python holds it while the child writes.
        sys.stdout.flush()
        sys.stderr.flush()
        try:
            # Captured, its errors (e.g. an unreadable state file) stay in what is shown.
            result = subprocess.run(
                [self.command(), *args],
                env=environment,
                cwd="/",
                text=True,
                stdout=subprocess.PIPE if capture else None,
                stderr=subprocess.STDOUT if capture else None,
            )
        except OSError as error:
            raise Refused(f"can't run {self.command()} ({error.strerror})") from None
        return result.returncode, result.stdout or ""

    def herdr_integration(self, binary: str, config_dir: Path) -> tuple[int, str]:
        environment = {**os.environ, "CLAUDE_CONFIG_DIR": str(config_dir)}
        try:
            # errors="replace": a byte herdr prints that isn't UTF-8 must not end setup midway.
            result = run(
                [binary, "integration", "install", "claude"],
                env=environment,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                no_input=True,
                with_stderr=True,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            return ExitCode.FAILED, str(error)
        return result.returncode, result.stdout + result.stderr

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def output(*argv: str) -> str:
    try:
        return run(argv).stdout
    except OSError:
        return ""
