"""setup, upgrade and uninstall: each runs the install module of this platform."""

import argparse
import locale
import os
import sys
from typing import BinaryIO

from agent_bridge.cli.common import Context
from agent_bridge.infra.exit_codes import ExitCode


def register(commands: argparse._SubParsersAction) -> None:
    setup_command = commands.add_parser(
        "setup",
        help="install or update the service on this host and enroll it; keeps what is installed, "
        "and asks for what is missing",
    )
    setup_command.add_argument(
        "--roots",
        metavar="DIRS",
        help=f"the {os.pathsep}-separated folders agents may start in",
    )
    setup_command.add_argument(
        "--name",
        help="this host's name in agent ids (default: the hostname); a new one on an "
        "enrolled host renames it on the gateway",
    )
    setup_command.add_argument(
        "--host",
        metavar="ADDRESS",
        help="the LAN address to listen on (default: found)",
    )
    setup_command.add_argument("--port", help="the port to listen on (default: 8765)")
    setup_command.add_argument(
        "--herdr-bin", metavar="PATH", help="herdr (default: found)"
    )
    setup_command.add_argument(
        "--claude-config-dir",
        metavar="DIR",
        help="a separate Claude config for agents; '' for none",
    )
    setup_command.add_argument(
        "--trust-root",
        metavar="DIR",
        help="trust agents' folders under DIR in that config; '' for none",
    )
    setup_command.add_argument(
        "--enrollment",
        metavar="STRING",
        help="what `sudo mcp-gateway enroll` printed; '' to enroll later",
    )
    setup_command.add_argument(
        "--accounts",
        metavar="JSON",
        help="AGENT_BRIDGE_ACCOUNTS, the named Claude logins; '' removes them",
    )
    setup_command.add_argument(
        "--rotate-token",
        action="store_true",
        help="a new token; needs --enrollment, so the gateway learns it",
    )
    setup_command.add_argument(
        "--herdr-service",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="start herdr's server at boot or login too (default: as installed, else yes)",
    )
    setup_command.add_argument(
        "--agent-restore",
        dest="restore_agents",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="bring the Claude agents back after a restart, instead of herdr, which setup turns off "
        "(default: as installed, else yes)",
    )
    setup_command.set_defaults(handler=setup)
    upgrade_command = commands.add_parser(
        "upgrade",
        help="upgrade the installed package to the latest release and run its setup again; on Windows, "
        "run it as uvx --from claude-remote-mcp-agent-bridge@latest agent-bridge upgrade",
    )
    upgrade_command.set_defaults(handler=upgrade)
    uninstall_command = commands.add_parser(
        "uninstall",
        help="leave the gateway, then remove the service, its settings, state and log",
    )
    uninstall_command.set_defaults(handler=uninstall)


def setup(args: argparse.Namespace, context: Context) -> int:
    platform = _platform("setup")
    if platform is None:
        return ExitCode.FAILED
    options = platform.Options.from_args(args)
    return platform.setup(
        options, platform.system(), lambda: read_line(sys.stdin.buffer)
    )


def upgrade(args: argparse.Namespace, context: Context) -> int:
    from agent_bridge.install import upgrade as upgrading

    return upgrading.run(upgrading.system())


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


def uninstall(args: argparse.Namespace, context: Context) -> int:
    platform = _platform("uninstall")
    if platform is None:
        return ExitCode.FAILED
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
