"""Who and what runs setup: the account, the desktop's owner, and the agent-bridge programs."""

import ctypes
import os
import socket
import sys
from pathlib import Path

from agent_bridge.install.windows.machine import shell
from agent_bridge.install.windows.tasks import bridge_command, service_command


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


class Sessions:
    def user(self) -> str:
        """This account's SID."""
        output = shell.command_output(
            shell.system32("whoami.exe"), "/user", "/fo", "csv", "/nh"
        )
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
        # Another account than the desktop's is refused before flow asks (other_account).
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
