"""The command line: its parser, built from the commands' modules, each of which registers
the function that runs its commands."""

import argparse
import sys
from collections.abc import Callable

import uvicorn

from agent_bridge.cli import check, enrollment, platforms, serve, services
from agent_bridge.cli.common import Context, Handler
from agent_bridge.host import BRIDGE_VERSION
from agent_bridge.infra.exit_codes import ExitCode, Refused
from agent_bridge.infra.paths import Paths
from agent_bridge.state import StateError


def main(
    argv: list[str] | None = None, *, run: Callable[..., None] = uvicorn.run
) -> int:
    """`run` serves the app; tests replace it."""
    context = Context(Paths.from_environment(), run)
    args = build_parser().parse_args(argv)
    handler: Handler = args.handler
    try:
        return handler(args, context)
    except (Refused, StateError) as error:
        print(error, file=sys.stderr)
        return ExitCode.FAILED


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-bridge", description="Run agent-bridge and join it to a gateway."
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {BRIDGE_VERSION}"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    # In the order `agent-bridge --help` lists them and surface.json records: serve, enroll,
    # rename, unenroll, check, setup, upgrade, uninstall, save-agents, start-herdr.
    for module in (serve, enrollment, check, platforms, services):
        module.register(commands)
    return parser
