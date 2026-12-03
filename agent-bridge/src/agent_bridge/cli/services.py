"""What the platforms' services run: serve, start-herdr, and save-agents before a
shutdown."""

import asyncio
import logging
import logging.handlers
import sys
import time
from collections.abc import Callable
from pathlib import Path

from agent_bridge.app import create_app
from agent_bridge.cli.common import FAILED, OK, _Refused, _settings
from agent_bridge.cli.logs import _open_log
from agent_bridge.herdr import Herdr, HerdrError, spawn_server
from agent_bridge.saved_agents import (
    agents_file,
    load as load_agents,
    locked,
    merge,
    save as save_agents,
    snapshot,
)
from agent_bridge.state import (
    StateError,
    load_or_create,
    state_file,
)

# How long start-herdr waits for the server it started to answer: 30 looks, 0.5 s apart.
HERDR_START_LOOKS, HERDR_START_POLL_S = 30, 0.5


log = logging.getLogger(__name__)


def _serve(run: Callable[..., None], log_file: Path | None) -> int:
    if log_file is None:
        logging.basicConfig(level=logging.INFO, format="%(levelname)-9s %(message)s")
        handler = None
    else:
        handler = _open_log(log_file)
    try:
        settings = _settings()
        path = state_file()
        app = create_app(settings, state=load_or_create(path), state_path=path)
        # uvicorn's loggers then reach the log file too, through the root logger.
        options = {"log_config": None} if handler else {}
        run(app, host=settings.host, port=settings.port, server_header=False, **options)
    except (_Refused, StateError) as error:
        # Printed too, where no one may see it (the Windows task has no console).
        if handler:
            log.error("Not starting: %s", error)
        raise
    except Exception as error:
        # Its type alone: the message or traceback may hold a setting.
        log.error("agent-bridge stopped: %s", type(error).__name__)
        raise
    finally:
        if handler:
            logging.getLogger().removeHandler(handler)
            handler.close()
    return OK


def _start_herdr(herdr_bin: str | None, log_file: Path | None) -> int:
    """Starts herdr's server in the background, in your home folder, unless one runs, and waits
    until it answers. What the macOS launch agent and the Windows task run at login: herdr starts
    its server only when you open it, and on Windows its own CLI would open a console window."""
    handler = _open_log(log_file, "herdr's server") if log_file else None
    if handler is None:
        logging.basicConfig(level=logging.INFO, format="%(levelname)-9s %(message)s")
    try:
        binary = herdr_bin or _settings(for_service=False).herdr_bin
        herdr = Herdr(binary=binary)

        def running() -> bool:
            return bool(asyncio.run(herdr.server_status()).get("running"))

        if running():
            log.info("herdr's server already runs")
            return OK
        try:
            spawn_server(binary, str(Path.home()))
        except OSError as error:
            raise _Refused(
                f"Couldn't start herdr's server ({binary} server): {error.strerror or error}"
            ) from None
        for _ in range(HERDR_START_LOOKS):
            time.sleep(HERDR_START_POLL_S)
            if running():
                log.info("started herdr's server (%s server)", binary)
                return OK
        raise _Refused(
            f"herdr's server ({binary} server) didn't answer within "
            f"{HERDR_START_LOOKS * HERDR_START_POLL_S:g} s; see herdr's own server log"
        )
    except (_Refused, HerdrError) as error:
        if handler:
            log.error("%s", error)
        print(error, file=sys.stderr)
        return FAILED
    finally:
        if handler:
            logging.getLogger().removeHandler(handler)
            handler.close()


def _save_agents() -> int:
    """Writes the running Claude agents to agents.json at once, e.g. before a shutdown, rather
    than waiting for the service's next snapshot."""
    settings = _settings(for_service=False)
    if not settings.restore_agents:
        # A file saved now would bring back agents long gone once restore is on again.
        print(
            "Agent restore is off (AGENT_BRIDGE_RESTORE_AGENTS=false), so no agents were saved."
        )
        return OK
    herdr = Herdr(binary=settings.herdr_bin)
    path = agents_file()
    try:
        seen = asyncio.run(snapshot(herdr))
        with locked(path):
            # An agent the service stopped during the snapshot was forgotten already, and the
            # service's own record of stops isn't here. stop_agent closes the pane before it
            # forgets, so keeping only terminals herdr still has, checked under the lock that
            # forget takes too, never writes a stopped agent back.
            live = {pane.get("terminal_id") for pane in asyncio.run(herdr.list_panes())}
            seen = [agent for agent in seen if agent.terminal_id in live]
            saved = load_agents(path, for_writing=True)
            # Counts no misses: herdr may have just restarted, and a miss would get an agent
            # forgotten at the restore. Ageing entries is left to the service's saves.
            kept = merge(saved.agents, seen, restarted=True)
            save_agents(path, saved.model_copy(update={"agents": kept}))
    except (HerdrError, OSError, StateError) as error:
        raise _Refused(f"Couldn't save the agents: {error}") from None
    print(f"Saved {len(kept)} agents to {path}.")
    return OK
