"""What the platforms' services run besides serve: save-agents before a shutdown, and
start-herdr at login."""

import argparse
import asyncio
import logging
import sys
import time
from pathlib import Path

from agent_bridge.cli.common import Context, load_settings
from agent_bridge.cli.logs import logging_to
from agent_bridge.herdr import Herdr, HerdrError, spawn_server
from agent_bridge.infra.exit_codes import ExitCode, Refused
from agent_bridge.saved.models import SavedAgent
from agent_bridge.saved.snapshot import snapshot
from agent_bridge.saved.store import SavedAgentsStore
from agent_bridge.state import StateError

# How long start-herdr waits for the server it started to answer: 30 looks, 0.5 s apart.
HERDR_START_LOOKS, HERDR_START_POLL_S = 30, 0.5


log = logging.getLogger(__name__)


def register(commands: argparse._SubParsersAction) -> None:
    save_agents_command = commands.add_parser(
        "save-agents",
        help="save the Claude agents running in herdr now, to restore after a restart",
    )
    save_agents_command.set_defaults(handler=save_agents)
    start_herdr_command = commands.add_parser(
        "start-herdr",
        help="start herdr's server in the background unless one runs (what the macOS launch "
        "agent and the Windows task agent-bridge-herdr run at login)",
    )
    start_herdr_command.add_argument(
        "--herdr-bin", metavar="PATH", help="herdr (default: AGENT_BRIDGE_HERDR_BIN)"
    )
    start_herdr_command.add_argument(
        "--log-file", type=Path, metavar="PATH", help="append to PATH instead of stderr"
    )
    start_herdr_command.set_defaults(handler=start_herdr)


def start_herdr(args: argparse.Namespace, context: Context) -> int:
    """Starts herdr's server in the background, in your home folder, unless one runs, and waits
    until it answers. What the macOS launch agent and the Windows task run at login: herdr starts
    its server only when you open it, and on Windows its own CLI would open a console window."""
    with logging_to(args.log_file, "herdr's server") as handler:
        try:
            binary = (
                args.herdr_bin
                or load_settings(context.paths, for_service=False).herdr_bin
            )
            herdr = Herdr(binary=binary)

            def running() -> bool:
                return bool(asyncio.run(herdr.server_status()).running)

            if running():
                log.info("herdr's server already runs")
                return ExitCode.OK
            try:
                spawn_server(binary, str(Path.home()))
            except OSError as error:
                raise Refused(
                    f"Couldn't start herdr's server ({binary} server): {error.strerror or error}"
                ) from None
            for _ in range(HERDR_START_LOOKS):
                time.sleep(HERDR_START_POLL_S)
                if running():
                    log.info("started herdr's server (%s server)", binary)
                    return ExitCode.OK
            raise Refused(
                f"herdr's server ({binary} server) didn't answer within "
                f"{HERDR_START_LOOKS * HERDR_START_POLL_S:g} s; see herdr's own server log"
            )
        except (Refused, HerdrError) as error:
            if handler:
                log.error("%s", error)
            print(error, file=sys.stderr)
            return ExitCode.FAILED


def save_agents(args: argparse.Namespace, context: Context) -> int:
    """Writes the running Claude agents to agents.json at once, e.g. before a shutdown, rather
    than waiting for the service's next snapshot."""
    settings = load_settings(context.paths, for_service=False)
    if not settings.restore_agents:
        # A file saved now would bring back agents long gone once restore is on again.
        print(
            "Agent restore is off (AGENT_BRIDGE_RESTORE_AGENTS=false), so no agents were saved."
        )
        return ExitCode.OK
    herdr = Herdr(binary=settings.herdr_bin)
    store = SavedAgentsStore(context.paths.agents_file)
    path = store.path
    try:
        found = asyncio.run(snapshot(herdr))

        def seen() -> list[SavedAgent]:
            # An agent the service stopped during the snapshot was forgotten already, and the
            # service's own record of stops isn't here. stop_agent closes the pane before it
            # forgets, so keeping only terminals herdr still has, checked under the lock that
            # forget takes too, never writes a stopped agent back.
            live = {pane.terminal_id for pane in asyncio.run(herdr.list_panes())}
            return [agent for agent in found if agent.terminal_id in live]

        # Counts no misses: herdr may have just restarted, and a miss would get an agent
        # forgotten at the restore. Ageing entries is left to the service's saves.
        kept = store.merge_and_write(seen, restarted=True)
    except (HerdrError, OSError, StateError) as error:
        raise Refused(f"Couldn't save the agents: {error}") from None
    print(f"Saved {len(kept)} agents to {path}.")
    return ExitCode.OK
