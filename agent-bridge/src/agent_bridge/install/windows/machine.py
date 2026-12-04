"""WindowsSystem: the real Windows host, through PowerShell, schtasks, netsh and the
session APIs."""

import contextlib
import ctypes
import json
import locale
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from base64 import b64encode
from pathlib import Path

from agent_bridge.install import flow
from agent_bridge.install.common import PREFIX, Refused
from agent_bridge.install.windows.firewall import RULE
from agent_bridge.install.windows.model import Listener, Paths
from agent_bridge.install.windows.processes import holder, pe_subsystem, serving
from agent_bridge.install.windows.tasks import TASK, bridge_command, service_command

# Windows' own commands run without a console window. 0 elsewhere, where the tests run them.
if sys.platform == "win32":
    NO_WINDOW = subprocess.CREATE_NO_WINDOW
else:
    NO_WINDOW = 0


def excluded_ranges(netsh: str) -> list[tuple[int, int]]:
    """The port ranges in `netsh int ipv4 show excludedportrange protocol=tcp`'s output."""
    return [
        (int(first), int(last))
        for first, last in re.findall(r"^\s*(\d+)\s+(\d+)", netsh, re.MULTILINE)
    ]


def quoted(text: str) -> str:
    """`text` in single quotes as PowerShell reads them, for commands printed to copy."""
    return "'" + text.replace("'", "''") + "'"


class WindowsSystem:
    """What setup asks of the real Windows; tests replace it."""

    def __init__(self) -> None:
        self.home = Path.home()
        self.paths = Paths(
            Path(os.environ.get("APPDATA") or self.home / "AppData" / "Roaming"),
            Path(os.environ.get("LOCALAPPDATA") or self.home / "AppData" / "Local"),
        )

    # --- Who and what runs setup

    def user(self) -> str:
        """This account's SID."""
        output = _output(_system32("whoami.exe"), "/user", "/fo", "csv", "/nh")
        return output.strip().rsplit(",", 1)[-1].strip().strip('"')

    def desktop_owner(self) -> str | None:
        """Who is logged on to this session (DOMAIN\\user), as Windows' session list has it, also
        over Remote Desktop; None when it can't be told. Another account than the one running
        setup is one typed in at a UAC prompt, or with runas."""
        session = _session(os.getpid())
        if session is None:
            return None
        domain, user = (
            _session_info(session, WTS_DOMAIN_NAME),
            _session_info(session, WTS_USER_NAME),
        )
        return f"{domain}\\{user}" if user else None

    def me(self) -> str:
        return f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}"

    def is_root(self) -> bool:
        # Another account than the desktop's is refused before flow asks (_other_account).
        return False

    def in_checkout(self) -> bool:
        # A checkout's agent-bridge runs from <checkout>/.venv.
        return (Path(sys.prefix).parent / "agent-bridge" / "pyproject.toml").is_file()

    def in_uv_cache(self) -> bool:
        # uvx's environments are <uv cache>/archive-v0/<id>.
        return Path(sys.prefix).parent.name.startswith("archive-v")

    def hostname(self) -> str:
        return os.environ.get("COMPUTERNAME") or socket.gethostname()

    def command(self) -> str:
        """The agent-bridge.exe that was run."""
        return bridge_command(sys.argv[0])

    def service_command(self) -> str:
        """The agent-bridgew.exe the task runs."""
        return service_command(sys.argv[0])

    def lasting_settings(self) -> dict[str, list[str]]:
        """AGENT_BRIDGE_* in your lasting environment and the machine's, by scope: the task
        gets them, and they win over the env file."""
        found: dict[str, list[str]] = {}
        if sys.platform != "win32":
            return found
        import winreg

        keys = {
            "user": (winreg.HKEY_CURRENT_USER, r"Environment"),
            "machine": (
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
            ),
        }
        for scope, (root, path) in keys.items():
            names = []
            with contextlib.suppress(OSError), winreg.OpenKey(root, path) as key:
                for index in range(winreg.QueryInfoKey(key)[1]):
                    name = winreg.EnumValue(key, index)[0]
                    if name.upper().startswith(PREFIX):
                        names.append(name)
            if names:
                found[scope] = sorted(names)
        return found

    # --- The network

    def lan_address(self) -> str | None:
        """The IPv4 address of the interface the default route goes through."""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                # No packet is sent: connecting a UDP socket only picks the route.
                probe.connect(("192.0.2.1", 9))
                address = probe.getsockname()[0]
        except OSError:
            return None
        return address if address != "0.0.0.0" else None

    def has_address(self, address: str) -> bool:
        if address == "127.0.0.1":
            return True
        import psutil

        return any(
            entry.address.split("%")[0] == address
            for entries in psutil.net_if_addrs().values()
            for entry in entries
        )

    def listeners(self, port: int) -> list[Listener]:
        """Every process listening on TCP `port`, on any address."""
        import psutil

        pids = {
            connection.pid
            for connection in psutil.net_connections("tcp")
            if connection.status == psutil.CONN_LISTEN
            and connection.laddr
            and connection.laddr.port == port
            and connection.pid
        }
        found = []
        for pid in sorted(pids):
            try:
                process = psutil.Process(pid)
                name = process.name()
            except psutil.Error:
                found.append(Listener(pid, "?", "", ""))
                continue
            try:
                command_line = subprocess.list2cmdline(process.cmdline())
                path = process.exe()
            except psutil.Error:
                command_line, path = "", ""
            found.append(Listener(pid, name, command_line, path))
        return found

    def port_holder(self, port: int) -> str | None:
        return holder(self.listeners(port), self.excluded_ranges(), port)

    def serves(self, port: int) -> bool:
        return serving(self.listeners(port))

    def excluded_ranges(self) -> list[tuple[int, int]]:
        """The TCP ports Windows keeps for itself (Hyper-V, WSL and Docker reserve them), IPv4's
        and IPv6's: nothing can listen there although nothing does."""
        return [
            *excluded_ranges(
                _output(
                    _system32("netsh.exe"),
                    "int",
                    "ipv4",
                    "show",
                    "excludedportrange",
                    "protocol=tcp",
                )
            ),
            *excluded_ranges(
                _output(
                    _system32("netsh.exe"),
                    "int",
                    "ipv6",
                    "show",
                    "excludedportrange",
                    "protocol=tcp",
                )
            ),
        ]

    def network(self, address: str) -> tuple[int, str, str] | None:
        """The interface index, connection category (Public, Private, DomainAuthenticated) and
        network name of the interface with `address`."""
        code, output = self.powershell(
            f"$ip = Get-NetIPAddress -IPAddress {quoted(address)} -ErrorAction SilentlyContinue | Select-Object -First 1; "
            "if ($ip) { $c = Get-NetConnectionProfile -InterfaceIndex $ip.InterfaceIndex -ErrorAction SilentlyContinue "
            "| Select-Object -First 1; if ($c) { @{ Index = $ip.InterfaceIndex; Category = [string]$c.NetworkCategory; "
            "Name = [string]$c.Name } | ConvertTo-Json -Compress } }"
        )
        try:
            found = json.loads(output) if code == 0 and output.strip() else None
        except ValueError:
            return None
        return (
            (int(found["Index"]), str(found["Category"]), str(found["Name"]))
            if found
            else None
        )

    def firewall_rule(self) -> tuple | None:
        """Setup's rule as (enabled, direction, action, profile, protocol, port); None when it
        isn't there, () when PowerShell couldn't tell."""
        # A rule that isn't there leaves PowerShell's exit code 1 although it is no error, so
        # the exit code is set here: 0 unless something failed.
        code, output = self.powershell(
            f"$ErrorActionPreference = 'Stop'; try {{ $r = Get-NetFirewallRule -Name '{RULE}' "
            "-ErrorAction SilentlyContinue; if ($r) { $f = Get-NetFirewallPortFilter -AssociatedNetFirewallRule $r; "
            "@{ Enabled = [string]$r.Enabled; Direction = [string]$r.Direction; Action = [string]$r.Action; "
            "Profile = [string]$r.Profile; Protocol = [string]$f.Protocol; Port = [string]$f.LocalPort } | "
            "ConvertTo-Json -Compress }; exit 0 } catch { exit 1 }"
        )
        if code != 0:
            return ()
        try:
            rule = json.loads(output) if output.strip() else None
        except ValueError:
            return ()
        if not rule:
            return None
        return (
            rule["Enabled"] == "True",
            rule["Direction"],
            rule["Action"],
            rule["Profile"],
            rule["Protocol"],
            rule["Port"],
        )

    def console_programs(self) -> list[str]:
        """agent-bridgew.exe and the environment's pythonw.exe it runs, if either is a console
        program."""
        programs = (
            Path(self.service_command()),
            Path(sys.prefix) / "Scripts" / "pythonw.exe",
        )
        return [str(program) for program in programs if pe_subsystem(program) == 3]

    def blocked(self, program: str) -> bool:
        """Whether an inbound rule blocks `program`, e.g. python.exe after a Cancel at Windows'
        firewall prompt; it wins over the rule setup adds."""
        code, output = self.powershell(
            f"@(Get-NetFirewallApplicationFilter -Program {quoted(program)} -ErrorAction SilentlyContinue | "
            "Get-NetFirewallRule -ErrorAction SilentlyContinue | Where-Object { [string]$_.Direction -eq 'Inbound' "
            "-and [string]$_.Action -eq 'Block' -and [string]$_.Enabled -eq 'True' }).Count"
        )
        return code == 0 and output.strip() not in ("", "0")

    # --- Running things

    def powershell(self, script: str) -> tuple[int, str]:
        """Runs `script` in Windows PowerShell; its exit code and what it printed, as UTF-8."""
        wrapped = (
            f"[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false; {script}"
        )
        try:
            result = subprocess.run(
                [
                    _powershell(),
                    "-NoProfile",
                    "-NonInteractive",
                    "-EncodedCommand",
                    b64encode(wrapped.encode("utf-16-le")).decode(),
                ],
                capture_output=True,
                creationflags=NO_WINDOW,
            )
        except OSError:
            return -1, ""
        return result.returncode, result.stdout.decode("utf-8", "replace")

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

    def schtasks(self, *args: str) -> int:
        try:
            return subprocess.run(
                [_system32("schtasks.exe"), *args],
                capture_output=True,
                creationflags=NO_WINDOW,
            ).returncode
        except OSError:
            return -1

    def task(self, name: str = TASK) -> str | None:
        """The installed task's XML, or None when there is no such task."""
        try:
            result = subprocess.run(
                [_system32("schtasks.exe"), "/Query", "/TN", f"\\{name}", "/XML"],
                capture_output=True,
                creationflags=NO_WINDOW,
            )
        except OSError:
            return None
        if result.returncode != 0:
            return None
        # In the console's code page.
        return result.stdout.decode(_oem(), "replace")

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

    def herdr_running(self, herdr: str) -> bool:
        """Whether `herdr status server` says its server runs."""
        try:
            result = subprocess.run(
                [herdr, "status", "server", "--json"],
                capture_output=True,
                timeout=30,
                creationflags=NO_WINDOW,
            )
            return bool(json.loads(result.stdout).get("running"))
        except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
            return False

    def stop(self, pids: list[int]) -> None:
        """Ends the processes and waits (up to 10 s) until they are gone and have let go of
        their files."""
        import psutil

        processes = []
        for pid in pids:
            with contextlib.suppress(psutil.Error):
                process = psutil.Process(pid)
                process.kill()
                processes.append(process)
        psutil.wait_procs(processes, timeout=10)

    def processes(self) -> list[Listener]:
        """Every process whose command line can be read."""
        import psutil

        found = []
        for process in psutil.process_iter(["pid", "name", "cmdline", "exe"]):
            command = process.info.get("cmdline")
            if not command:
                continue
            found.append(
                Listener(
                    process.pid,
                    process.info.get("name") or "",
                    subprocess.list2cmdline(command),
                    process.info.get("exe") or "",
                )
            )
        return found

    def find_herdr(self) -> str | None:
        """Where herdr's installer puts the CLI, else herdr.exe on PATH. The installer links
        Programs\\Herdr\\bin to the current release, while PATH names one release's folder, so
        this one follows `herdr update`."""
        installed = self.paths.local / "Programs" / "Herdr" / "bin" / "herdr.exe"
        if installed.is_file():
            return str(installed)
        return shutil.which("herdr.exe")

    def bridge(self, *args: str, capture: bool = False) -> tuple[int, str]:
        """Runs the installed agent-bridge with no AGENT_BRIDGE_* in its environment, as the task
        would, in UTF-8 mode and away from a .env in the current folder."""
        environment = {
            name: value
            for name, value in os.environ.items()
            if not name.upper().startswith(PREFIX)
        }
        environment["PYTHONUTF8"] = "1"
        sys.stdout.flush()
        sys.stderr.flush()
        try:
            result = subprocess.run(
                [self.command(), *args],
                env=environment,
                cwd=tempfile.gettempdir(),
                encoding="utf-8",
                errors="replace",
                stdout=subprocess.PIPE if capture else None,
                stderr=subprocess.STDOUT if capture else None,
            )
        except OSError as error:
            raise Refused(f"can't run {self.command()} ({error.strerror})") from None
        return result.returncode, result.stdout or ""

    def herdr_integration(self, binary: str, config_dir: Path) -> tuple[int, str]:
        environment = {**os.environ, "CLAUDE_CONFIG_DIR": str(config_dir)}
        try:
            result = subprocess.run(
                [binary, "integration", "install", "claude"],
                env=environment,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                creationflags=NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            return flow.FAILED, str(error)
        return result.returncode, result.stdout + result.stderr

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def _output(*argv: str) -> str:
    try:
        return subprocess.run(
            argv, capture_output=True, creationflags=NO_WINDOW
        ).stdout.decode(_oem(), "replace")
    except OSError:
        return ""


def _oem() -> str:
    """The console's code page, which Windows' own commands write in when piped."""
    if sys.platform == "win32":
        return f"cp{ctypes.windll.kernel32.GetOEMCP()}"
    return locale.getpreferredencoding(False)


def _system32(*parts: str) -> str:
    """Windows' own program, by its full path: by name alone, Windows would look in the current
    folder first."""
    return str(Path(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", *parts))


def _powershell() -> str:
    return _system32("WindowsPowerShell", "v1.0", "powershell.exe")


def _session(pid: int) -> int | None:
    if sys.platform != "win32":
        return None
    session = ctypes.c_ulong()
    if ctypes.windll.kernel32.ProcessIdToSessionId(pid, ctypes.byref(session)):
        return session.value
    return None


# WTS_INFO_CLASS values.
WTS_USER_NAME, WTS_DOMAIN_NAME = 5, 7


def _session_info(session: int, info: int) -> str:
    if sys.platform != "win32":
        return ""
    from ctypes import wintypes

    buffer, size = wintypes.LPWSTR(), wintypes.DWORD()
    wts = ctypes.windll.wtsapi32
    # None: this server (WTS_CURRENT_SERVER_HANDLE).
    if not wts.WTSQuerySessionInformationW(
        None, session, info, ctypes.byref(buffer), ctypes.byref(size)
    ):
        return ""
    try:
        return buffer.value or ""
    finally:
        wts.WTSFreeMemory(buffer)


def system() -> WindowsSystem:
    return WindowsSystem()
