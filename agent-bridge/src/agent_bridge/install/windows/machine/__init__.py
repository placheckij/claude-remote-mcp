"""WindowsSystem: the real Windows host, through PowerShell, schtasks, netsh and the
session APIs."""

import os
from pathlib import Path

from agent_bridge.infra import paths as infra_paths
from agent_bridge.infra.platform import Os
from agent_bridge.install.windows.machine.firewall import _Firewall
from agent_bridge.install.windows.machine.processes import _Processes
from agent_bridge.install.windows.machine.registry import _Registry
from agent_bridge.install.windows.machine.shell import excluded_ranges, quoted
from agent_bridge.install.windows.machine.tasks import _Tasks
from agent_bridge.install.windows.model import Paths

__all__ = ["WindowsSystem", "excluded_ranges", "quoted", "system"]


class WindowsSystem(_Firewall, _Processes, _Tasks, _Registry):
    """What setup asks of the real Windows; tests replace it."""

    def __init__(self) -> None:
        self.home = Path.home()
        self.files = infra_paths.Paths.defaults(Os.WINDOWS, self.home, os.environ)
        self.paths = Paths.from_defaults(self.files)


def system() -> WindowsSystem:
    return WindowsSystem()
