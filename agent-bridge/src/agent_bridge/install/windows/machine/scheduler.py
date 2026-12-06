"""Task Scheduler, through schtasks."""

from pathlib import Path

from agent_bridge.infra.process import exit_code, run
from agent_bridge.install.common import Refused
from agent_bridge.install.windows.machine import shell
from agent_bridge.install.windows.tasks import TASK


class _Scheduler:
    def schtasks(self, *args: str) -> int:
        try:
            return exit_code(
                [shell._system32("schtasks.exe"), *args],
                no_window=True,
            )
        except OSError:
            return -1

    def task(self, name: str = TASK) -> str | None:
        """The installed task's XML, or None when there is no such task."""
        try:
            # In the console's code page.
            result = run(
                [shell._system32("schtasks.exe"), "/Query", "/TN", f"\\{name}", "/XML"],
                encoding=shell._oem(),
                errors="replace",
                no_window=True,
            )
        except OSError:
            return None
        if result.returncode != 0:
            return None
        return result.stdout

    def register(self, xml: str, file: Path, name: str = TASK) -> bool:
        """Registers the task `name` from `xml`, kept in `file` (UTF-16, as its declaration
        says). Registering fires its registration trigger, which starts it."""
        try:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(xml, encoding="utf-16")
        except OSError as error:
            raise Refused(f"can't write {file} ({error.strerror})") from None
        return (
            self.schtasks("/Create", "/TN", f"\\{name}", "/XML", str(file), "/F") == 0
        )
