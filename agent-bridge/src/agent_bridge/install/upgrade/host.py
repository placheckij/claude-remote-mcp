"""What upgrade asks of the real host: programs, the environment and the clock."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Protocol

from agent_bridge.infra.exit_codes import ExitCode
from agent_bridge.infra.platform import Os
from agent_bridge.infra.process import bridge_env, run
from agent_bridge.install.common import Refused
from agent_bridge.install.platform import Platform, current_platform
from agent_bridge.install.upgrade.discover import Install, same_place
from agent_bridge.install.upgrade.versions import VERSION

UNSUPPORTED = "agent-bridge upgrade is for macOS, Linux and Windows"


class System(Protocol):
    """What upgrade asks of the host; tests replace it."""

    # macOS, Linux or Windows; None for any other OS.
    @property
    def os(self) -> Os | None: ...

    # sys.prefix: the environment this agent-bridge runs from.
    prefix: Path

    # Runs from an environment in uv's cache, as uvx's.
    def in_uv_cache(self) -> bool: ...
    def uv(self) -> str | None: ...
    # `uv tool dir`; None when uv can't say.
    def tool_dir(self) -> Path | None: ...
    # How agent-bridge is installed on macOS: "Homebrew", "uv" or "pipx", any of them or none.
    def mac_installs(self) -> list[str]: ...
    def homebrew_command(self) -> str | None: ...
    # What `command --version` says, None when it doesn't run.
    def version(self, command: str) -> str | None: ...
    # Runs a command with its output shown; its exit code.
    def run(self, *argv: str) -> int: ...
    # Runs the installed agent-bridge as the service would, its output and input passed through.
    def run_installed(self, command: str, *args: str) -> int: ...
    # Windows: stops the scheduled task and makes sure nothing holds the install's files.
    def stop_bridge(self, install: Install) -> None: ...
    # Windows: an earlier upgrade or setup stopped and left the task disabled (its marker is there).
    def left_stopped(self) -> bool: ...
    # Windows: the Claude configs whose statusLine or hooks may run the relay or agent-bridge-hook:
    # the default one and the agents'.
    def relay_configs(self) -> list[Path]: ...
    # Windows: the status line relays and agent-bridge-hook programs running from the install,
    # "name (PID n)" each.
    def relays(self, install: Install) -> list[str]: ...
    def sleep(self, seconds: float) -> None: ...
    def clock(self) -> float: ...


class RealSystem:
    """What upgrade asks of the real host."""

    def __init__(self, platform: Platform | None = None) -> None:
        self.platform = platform if platform is not None else current_platform()
        self.prefix = Path(sys.prefix)

    @property
    def os(self) -> Os | None:
        return self.platform.os if self.platform is not None else None

    def _hooks(self) -> Platform:
        """The platform, whose hooks are asked only once the upgrade runs on its OS."""
        if self.platform is None:
            raise Refused(UNSUPPORTED)
        return self.platform

    def in_uv_cache(self) -> bool:
        # uvx's environments are <uv cache>/archive-v0/<id>.
        return self.prefix.parent.name.startswith("archive-v")

    def uv(self) -> str | None:
        # uv tells the programs it runs where it is.
        return os.environ.get("UV") or shutil.which("uv")

    def tool_dir(self) -> Path | None:
        uv = self.uv()
        if uv is None:
            return None
        try:
            result = run([uv, "tool", "dir"], timeout=60, no_input=True)
        except (OSError, subprocess.TimeoutExpired):
            return None
        found = result.stdout.strip()
        return Path(found) if result.returncode == 0 and found else None

    def mac_installs(self) -> list[str]:
        return self._hooks().installs()

    def homebrew_command(self) -> str | None:
        return self._hooks().homebrew_command()

    def version(self, command: str) -> str | None:
        try:
            result = run(
                [command, "--version"],
                timeout=60,
                no_input=True,
                env=_environment(),
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        found = VERSION.search(result.stdout or "")
        return found.group(1) if result.returncode == 0 and found else None

    def run(self, *argv: str) -> int:
        # What was printed so far goes first: piped, Python holds it while the child writes.
        sys.stdout.flush()
        sys.stderr.flush()
        try:
            return subprocess.run(argv).returncode
        except OSError as error:
            print(f"error: can't run {argv[0]} ({error.strerror})", file=sys.stderr)
            return ExitCode.FAILED

    def run_installed(self, command: str, *args: str) -> int:
        sys.stdout.flush()
        sys.stderr.flush()
        try:
            process = subprocess.Popen(
                [command, *args], env=_environment(), cwd=tempfile.gettempdir()
            )
        except OSError as error:
            raise Refused(f"can't run {command} ({error.strerror})") from None
        while True:
            try:
                return process.wait()
            except KeyboardInterrupt:
                # Ctrl+C reaches setup too, which puts things back and says so itself; subprocess.run
                # would kill it a moment later, halfway through that.
                continue

    def stop_bridge(self, install: Install) -> None:
        self._hooks().stop_for_upgrade(install.environment, install.programs)

    def left_stopped(self) -> bool:
        return self._hooks().left_stopped()

    def relay_configs(self) -> list[Path]:
        from dotenv import dotenv_values

        from agent_bridge.install.herdr_config import hook_config_dirs

        files = self._hooks().system().files
        env_file = files.env_file
        try:
            values = dotenv_values(env_file) if env_file.exists() else {}
        except OSError:
            values = {}
        found = [files.claude_config]
        if configured := os.environ.get("CLAUDE_CONFIG_DIR"):
            found.append(Path(configured).expanduser())
        found += hook_config_dirs(
            {key.upper(): value or "" for key, value in values.items()}
        )
        configs: list[Path] = []
        for config in found:
            if not any(same_place(config, other) for other in configs):
                configs.append(config)
        return configs

    def relays(self, install: Install) -> list[str]:
        return self._hooks().relays(install.environment, install.programs)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def clock(self) -> float:
        return time.monotonic()


def system() -> RealSystem:
    return RealSystem()


def _environment() -> dict[str, str]:
    """This environment without AGENT_BRIDGE_*, which would win over the env file, as setup runs
    agent-bridge; in UTF-8 mode, as Windows' code page may not hold what it prints."""
    environment = bridge_env(ignore_case=True)
    environment["PYTHONUTF8"] = "1"
    return environment
