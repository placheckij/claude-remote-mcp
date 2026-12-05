"""Which OS this is, and the few things that differ by it. Standard library only (the context
relay imports it)."""

import enum
import os
import subprocess
import sys


class Os(enum.StrEnum):
    MACOS = "darwin"
    LINUX = "linux"
    WINDOWS = "windows"


def current() -> Os | None:
    """The OS this runs on, read from sys.platform each call; None for any other."""
    return os_of(sys.platform)


def os_of(platform: str) -> Os | None:
    """The OS a sys.platform value names; None for any other."""
    if platform == "darwin":
        return Os.MACOS
    if platform == "win32":
        return Os.WINDOWS
    if platform.startswith("linux"):
        return Os.LINUX
    return None


def is_superuser() -> bool:
    """Whether this runs as root, on a Mac or Linux host."""
    if sys.platform == "win32":
        raise NotImplementedError("a Mac or Linux host's")
    return os.geteuid() == 0


def platform_name() -> str:
    """ "darwin", "linux" or "windows" (sys.platform says "win32" on 64-bit Windows too)."""
    return "windows" if sys.platform.startswith("win") else sys.platform


# Run without a console window of its own: agent-bridgew would otherwise give each program it
# starts a new console on the desktop. 0 elsewhere.
if sys.platform == "win32":
    NO_WINDOW = subprocess.CREATE_NO_WINDOW
    # Out of the job of whatever started this (uv's launcher, a scheduled task).
    BREAKAWAY_FROM_JOB = subprocess.CREATE_BREAKAWAY_FROM_JOB
else:
    NO_WINDOW = 0
    BREAKAWAY_FROM_JOB = 0


def short_path(path: str) -> str:
    """The 8.3 form of a Windows path, which has no spaces; `path` as it is elsewhere."""
    if sys.platform != "win32":
        return path
    import ctypes

    size = ctypes.windll.kernel32.GetShortPathNameW(path, None, 0)
    buffer = ctypes.create_unicode_buffer(size)
    ctypes.windll.kernel32.GetShortPathNameW(path, buffer, size)
    return buffer.value or path
