"""setup, upgrade and uninstall: each runs the install module of this platform."""

import argparse
import locale
import sys
from typing import BinaryIO

from agent_bridge.cli.common import FAILED


def _setup(args: argparse.Namespace) -> int:
    platform = _platform("setup")
    if platform is None:
        return FAILED
    options = platform.Options.from_args(args)
    return platform.setup(
        options, platform.system(), lambda: read_line(sys.stdin.buffer)
    )


def _upgrade() -> int:
    from agent_bridge.install import upgrade

    return upgrade.run(upgrade.system())


def read_line(stream: BinaryIO) -> str | None:
    """The next line of setup's answers, None at the end. UTF-8 without the byte order mark
    Windows PowerShell 5.1 puts first when it pipes, which Python would decode in the ANSI
    code page; anything else in the locale's encoding."""
    line = stream.readline()
    if not line:
        return None
    try:
        return line.decode("utf-8-sig")
    except UnicodeDecodeError:
        return line.decode(locale.getpreferredencoding(False), "replace")


def _uninstall() -> int:
    platform = _platform("uninstall")
    if platform is None:
        return FAILED
    return platform.uninstall(platform.system())


def _platform(command: str):  # The platform's install module.
    if sys.platform == "darwin":
        from agent_bridge.install import macos

        return macos
    if sys.platform.startswith("linux"):
        from agent_bridge.install import linux

        return linux
    if sys.platform == "win32":
        from agent_bridge.install import windows

        return windows
    print(f"agent-bridge {command} is for macOS, Linux and Windows.", file=sys.stderr)
    return None
