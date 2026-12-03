"""What setup knows of a Windows host: its paths, a process listening on a port, and
what the host does (System)."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from agent_bridge.install import flow
from agent_bridge.install.windows.tasks import TASK


@dataclass(frozen=True)
class Listener:
    """A process listening on a port. Another user's, or an elevated one, has no command line."""

    pid: int
    name: str
    command_line: str
    path: str


@dataclass(frozen=True)
class Paths:
    """Where the settings and state are, as agent_bridge/state.py has them on Windows."""

    appdata: Path
    local: Path

    @property
    def settings(self) -> Path:
        return self.appdata / "agent-bridge"

    @property
    def env_file(self) -> Path:
        return self.settings / "env"

    @property
    def state(self) -> Path:
        return self.local / "agent-bridge"

    @property
    def state_file(self) -> Path:
        return self.state / "state.json"

    @property
    def log(self) -> Path:
        return self.state / "agent-bridge.log"

    @property
    def task_file(self) -> Path:
        """The task as setup registered it, read back to register it again (which starts it)."""
        return self.state / "task.xml"

    @property
    def herdr_task_file(self) -> Path:
        return self.state / "herdr-task.xml"

    @property
    def no_herdr_task(self) -> Path:
        """There after setup --no-herdr-service, which the next setup keeps. Hosts set up before
        the herdr task existed have neither, and get the task."""
        return self.state / "no-herdr-task"

    @property
    def disabled_marker(self) -> Path:
        """There while setup has the task disabled: a setup that stops early, or the next one
        after one was killed, then knows the task is setup's to bring back, not one you turned
        off. setup.ps1 used the same file."""
        return self.state / "task-disabled-by-setup"

    def leftovers(self) -> tuple[Path, ...]:
        """What setup.ps1 left that the package's setup doesn't use."""
        return (self.state / "run.cmd", self.state / "bridge.txt")

    def check_folder(self) -> Path:
        """Where setup.ps1 checked a copy of the settings; a killed one left it, token and all."""
        return self.state / "setup-check"


class System(flow.System, Protocol):
    paths: Paths

    # This account's SID, and DOMAIN\user.
    def user(self) -> str: ...
    def me(self) -> str: ...
    # Whose desktop this session is, when it can be told.
    def desktop_owner(self) -> str | None: ...
    # The agent-bridgew.exe the task runs.
    def service_command(self) -> str: ...
    def lasting_settings(self) -> dict[str, list[str]]: ...
    def listeners(self, port: int) -> list[Listener]: ...
    # Every process whose command line can be read.
    def processes(self) -> list[Listener]: ...
    def stop(self, pids: list[int]) -> None: ...
    def network(self, address: str) -> tuple[int, str, str] | None: ...
    # Setup's rule; None when it isn't there, () when that can't be told.
    def firewall_rule(self) -> tuple | None: ...
    # The programs the task runs that are console programs, which open a window at each start.
    def console_programs(self) -> list[str]: ...
    def blocked(self, program: str) -> bool: ...
    def elevated(self, commands: list[str]) -> int: ...
    def schtasks(self, *args: str) -> int: ...
    # The task's XML, None when there is no such task.
    def task(self, name: str = TASK) -> str | None: ...
    def register(self, xml: str, file: Path, name: str = TASK) -> bool: ...
    def herdr_running(self, herdr: str) -> bool: ...
