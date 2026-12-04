"""The command line: its parser, and which function runs each command."""

import argparse
import os
import sys
from collections.abc import Callable
from pathlib import Path

import uvicorn

from agent_bridge.cli.check import _check
from agent_bridge.cli.common import FAILED, _format, _Refused
from agent_bridge.cli.enrollment import _enroll, _rename, _unenroll
from agent_bridge.cli.platforms import _setup, _uninstall, _upgrade
from agent_bridge.cli.services import _save_agents, _serve, _start_herdr
from agent_bridge.host import BRIDGE_VERSION
from agent_bridge.settings import check_name_format, check_token_format
from agent_bridge.state import (
    StateError,
)


def main(
    argv: list[str] | None = None, *, run: Callable[..., None] = uvicorn.run
) -> int:
    """`run` serves the app; tests replace it."""
    args = _parser().parse_args(argv)
    try:
        if args.command == "serve":
            return _serve(run, args.log_file)
        if args.command == "enroll":
            return _enroll(args.string)
        if args.command == "rename":
            return _rename(args.name)
        if args.command == "unenroll":
            return _unenroll()
        if args.command == "setup":
            return _setup(args)
        if args.command == "upgrade":
            return _upgrade()
        if args.command == "uninstall":
            return _uninstall()
        if args.command == "save-agents":
            return _save_agents()
        if args.command == "start-herdr":
            return _start_herdr(args.herdr_bin, args.log_file)
        if args.token_format is not None:
            return _format(check_token_format, args.token_format, "The token")
        if args.name_format is not None:
            return _format(check_name_format, args.name_format, "The name")
        return _check()
    except (_Refused, StateError) as error:
        print(error, file=sys.stderr)
        return FAILED


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-bridge", description="Run agent-bridge and join it to a gateway."
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {BRIDGE_VERSION}"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser(
        "serve", help="run the service, from the env file and state file"
    )
    serve.add_argument(
        "--log-file",
        type=Path,
        metavar="PATH",
        help="append the log to PATH instead of stderr",
    )
    enroll_command = commands.add_parser(
        "enroll", help="join the gateway that printed the string"
    )
    enroll_command.add_argument(
        "string", help="what `sudo mcp-gateway enroll` printed, crm1@…"
    )
    rename_command = commands.add_parser(
        "rename", help="rename this host on the gateway"
    )
    rename_command.add_argument("name", help="the new name, like linux-box")
    commands.add_parser("unenroll", help="leave the gateway")
    check = commands.add_parser(
        "check", help="check the running service; or check a value's format"
    )
    formats = check.add_mutually_exclusive_group()
    formats.add_argument(
        "--token-format",
        metavar="TOKEN",
        help="exit 0 if TOKEN can be AGENT_BRIDGE_TOKEN, else 2",
    )
    formats.add_argument(
        "--name-format",
        metavar="NAME",
        help="exit 0 if NAME can be AGENT_BRIDGE_NAME, else 2",
    )
    setup = commands.add_parser(
        "setup",
        help="install or update the service on this host and enroll it; keeps what is installed, "
        "and asks for what is missing",
    )
    setup.add_argument(
        "--roots",
        metavar="DIRS",
        help=f"the {os.pathsep}-separated folders agents may start in",
    )
    setup.add_argument(
        "--name",
        help="this host's name in agent ids (default: the hostname); a new one on an "
        "enrolled host renames it on the gateway",
    )
    setup.add_argument(
        "--host",
        metavar="ADDRESS",
        help="the LAN address to listen on (default: found)",
    )
    setup.add_argument("--port", help="the port to listen on (default: 8765)")
    setup.add_argument("--herdr-bin", metavar="PATH", help="herdr (default: found)")
    setup.add_argument(
        "--claude-config-dir",
        metavar="DIR",
        help="a separate Claude config for agents; '' for none",
    )
    setup.add_argument(
        "--trust-root",
        metavar="DIR",
        help="trust agents' folders under DIR in that config; '' for none",
    )
    setup.add_argument(
        "--enrollment",
        metavar="STRING",
        help="what `sudo mcp-gateway enroll` printed; '' to enroll later",
    )
    setup.add_argument(
        "--accounts",
        metavar="JSON",
        help="AGENT_BRIDGE_ACCOUNTS, the named Claude logins; '' removes them",
    )
    setup.add_argument(
        "--rotate-token",
        action="store_true",
        help="a new token; needs --enrollment, so the gateway learns it",
    )
    setup.add_argument(
        "--herdr-service",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="start herdr's server at boot or login too (default: as installed, else yes)",
    )
    setup.add_argument(
        "--agent-restore",
        dest="restore_agents",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="bring the Claude agents back after a restart, instead of herdr, which setup turns off "
        "(default: as installed, else yes)",
    )
    commands.add_parser(
        "upgrade",
        help="upgrade the installed package to the latest release and run its setup again; on Windows, "
        "run it as uvx --from claude-remote-mcp-agent-bridge@latest agent-bridge upgrade",
    )
    commands.add_parser(
        "uninstall",
        help="leave the gateway, then remove the service, its settings, state and log",
    )
    commands.add_parser(
        "save-agents",
        help="save the Claude agents running in herdr now, to restore after a restart",
    )
    start_herdr = commands.add_parser(
        "start-herdr",
        help="start herdr's server in the background unless one runs (what the macOS launch "
        "agent and the Windows task agent-bridge-herdr run at login)",
    )
    start_herdr.add_argument(
        "--herdr-bin", metavar="PATH", help="herdr (default: AGENT_BRIDGE_HERDR_BIN)"
    )
    start_herdr.add_argument(
        "--log-file", type=Path, metavar="PATH", help="append to PATH instead of stderr"
    )
    return parser
