"""serve: run the service, from the env file and state file."""

import argparse
import logging
from pathlib import Path

from agent_bridge.app import create_app
from agent_bridge.cli.common import Context, load_settings
from agent_bridge.cli.logs import logging_to
from agent_bridge.infra.exit_codes import ExitCode, Refused
from agent_bridge.state import HostStateStore, StateError

log = logging.getLogger(__name__)


def register(commands: argparse._SubParsersAction) -> None:
    serve_command = commands.add_parser(
        "serve", help="run the service, from the env file and state file"
    )
    serve_command.add_argument(
        "--log-file",
        type=Path,
        metavar="PATH",
        help="append the log to PATH instead of stderr",
    )
    serve_command.set_defaults(handler=serve)


def serve(args: argparse.Namespace, context: Context) -> int:
    with logging_to(args.log_file) as handler:
        try:
            settings = load_settings(context.paths)
            path = context.paths.state_file
            app = create_app(
                settings,
                state=HostStateStore(path).load_or_create(),
                state_path=path,
                agents_path=context.paths.agents_file,
            )
            # uvicorn's loggers then reach the log file too, through the root logger.
            options = {"log_config": None} if handler else {}
            context.run(
                app,
                host=settings.host,
                port=settings.port,
                server_header=False,
                **options,
            )
        except (Refused, StateError) as error:
            # Printed too, where no one may see it (the Windows task has no console).
            if handler:
                log.error("Not starting: %s", error)
            raise
        except Exception as error:
            # Its type alone: the message or traceback may hold a setting.
            log.error("agent-bridge stopped: %s", type(error).__name__)
            raise
    return ExitCode.OK
