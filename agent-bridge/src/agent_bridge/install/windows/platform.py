"""WindowsPlatform: setup and uninstall on Windows, each refused when run as another account
than the desktop's, and the upgrade's hooks. The host is `windows.system()`, looked up when
asked, as tests replace it there."""

from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from agent_bridge.infra.platform import Os
from agent_bridge.install import flow
from agent_bridge.install.common import Read
from agent_bridge.install.flow import Options
from agent_bridge.install.platform import Command, Platform
from agent_bridge.install.windows import run
from agent_bridge.install.windows.machine import WindowsSystem
from agent_bridge.install.windows.model import System
from agent_bridge.install.windows.service import WindowsService


class WindowsPlatform:
    """Windows: a scheduled task of the user who runs setup."""

    os = Os.WINDOWS
    Options = flow.Options

    def system(self) -> WindowsSystem:
        from agent_bridge.install import windows

        return windows.system()

    def guard(self, system: System, command: Command) -> str | None:
        return run._other_account(system)

    def service(self, system: System, read: Read) -> WindowsService:
        # The paths are the system's: the fake ones in tests set their own.
        return WindowsService(system, read)

    def setup(self, options: flow.Options, system: System, read: Read) -> int:
        return flow.run_setup(self, options, system, read)

    def uninstall(self, system: System) -> int:
        return flow.run_uninstall(self, system)

    def installs(self) -> list[str]:
        return []

    def homebrew_command(self) -> str | None:
        return None

    def left_stopped(self) -> bool:
        from agent_bridge.install import windows

        return windows.system().paths.disabled_marker.exists()

    def stop_for_upgrade(
        self, environment: Path | None, programs: Iterable[str]
    ) -> None:
        from agent_bridge.install import windows

        run.stop_for_upgrade(windows.system(), environment, programs)

    def relays(self, environment: Path | None, programs: Iterable[str]) -> list[str]:
        from agent_bridge.install import windows

        return run.relays(windows.system(), environment, programs)


def setup(options: Options, system: System, read: Read) -> int:
    return WindowsPlatform().setup(options, system, read)


def uninstall(system: System) -> int:
    return WindowsPlatform().uninstall(system)


if TYPE_CHECKING:
    # current_platform() answers a bare Platform: this has mypy check that WindowsPlatform fits.
    _: Platform[System] = WindowsPlatform()
