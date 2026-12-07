"""Running Windows' own programs: PowerShell, elevated, and the console's code page."""

import ctypes
import locale
import os
import re
import sys
from base64 import b64encode
from pathlib import Path

from agent_bridge.infra.process import run


def excluded_ranges(netsh: str) -> list[tuple[int, int]]:
    """The port ranges in `netsh int ipv4 show excludedportrange protocol=tcp`'s output."""
    return [
        (int(first), int(last))
        for first, last in re.findall(r"^\s*(\d+)\s+(\d+)", netsh, re.MULTILINE)
    ]


def quoted(text: str) -> str:
    """`text` in single quotes as PowerShell reads them, for commands printed to copy."""
    return "'" + text.replace("'", "''") + "'"


def command_output(*argv: str) -> str:
    try:
        return run(argv, encoding=oem(), errors="replace", no_window=True).stdout
    except OSError:
        return ""


def oem() -> str:
    """The console's code page, which Windows' own commands write in when piped."""
    if sys.platform == "win32":
        return f"cp{ctypes.windll.kernel32.GetOEMCP()}"
    return locale.getpreferredencoding(False)


def system32(*parts: str) -> str:
    """Windows' own program, by its full path: by name alone, Windows would look in the current
    folder first."""
    return str(Path(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", *parts))


def _powershell() -> str:
    return system32("WindowsPowerShell", "v1.0", "powershell.exe")


class Shell:
    def powershell(self, script: str) -> tuple[int, str]:
        """Runs `script` in Windows PowerShell; its exit code and what it printed, as UTF-8."""
        wrapped = (
            f"[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false; {script}"
        )
        try:
            result = run(
                [
                    _powershell(),
                    "-NoProfile",
                    "-NonInteractive",
                    "-EncodedCommand",
                    b64encode(wrapped.encode("utf-16-le")).decode(),
                ],
                encoding="utf-8",
                errors="replace",
                no_window=True,
            )
        except OSError:
            return -1, ""
        return result.returncode, result.stdout

    def elevated(self, commands: list[str]) -> int:
        """Runs each command in an elevated, hidden Windows PowerShell (one UAC prompt for all).
        Which failed, as bit i for commands[i] (0: all worked), or -1 when the prompt was
        declined."""
        steps = "; ".join(
            f"try {{ {command} }} catch {{ $failed += {1 << i} }}"
            for i, command in enumerate(commands)
        )
        inner = f"$ErrorActionPreference = 'Stop'; $failed = 0; {steps}; exit $failed"
        encoded = b64encode(inner.encode("utf-16-le")).decode()
        code, output = self.powershell(
            f"try {{ $p = Start-Process -FilePath {quoted(_powershell())} -Verb RunAs -Wait -PassThru -WindowStyle "
            "Hidden -ArgumentList '-NoProfile', '-NonInteractive', '-EncodedCommand', "
            f"'{encoded}'; $p.ExitCode }} catch {{ -1 }}"
        )
        try:
            return int(output.strip().splitlines()[-1]) if code == 0 else -1
        except (ValueError, IndexError):
            return -1
