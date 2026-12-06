"""WindowsSystem: the real Windows host, through PowerShell, schtasks, netsh and the
session APIs."""

import os
from pathlib import Path

from agent_bridge.infra import paths as infra_paths
from agent_bridge.infra.platform import Os
from agent_bridge.install.windows.machine.network import _Network
from agent_bridge.install.windows.machine.processes import _Processes
from agent_bridge.install.windows.machine.registry import _Registry
from agent_bridge.install.windows.machine.scheduler import _Scheduler
from agent_bridge.install.windows.machine.shell import excluded_ranges, quoted
from agent_bridge.install.windows.model import WindowsPaths

__all__ = ["WindowsSystem", "excluded_ranges", "quoted", "system"]


class WindowsSystem(_Network, _Processes, _Scheduler, _Registry):
    """What setup asks of the real Windows; tests replace it."""

    def __init__(self) -> None:
        self.home = Path.home()
        self.files = infra_paths.Paths.defaults(Os.WINDOWS, self.home, os.environ)
        self.paths = WindowsPaths.from_defaults(self.files)


def system() -> WindowsSystem:
    return WindowsSystem()
