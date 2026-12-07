"""Private HTTP API that mcp-gateway calls; every route maps onto herdr CLI calls.

Layout: api/ (routes, schemas, auth, errors) → agents/ (Roster, Prompter, Lifecycle) →
herdr/ (the CLI). api/ is the HTTP surface: the bodies, the token check, and the error
envelope with each domain error's status. agents/ holds the services, their answers
(models.py), refusals (errors.py), the StopLedger (ledger.py) and the rules they apply
(policy/); restore/ starts the saved agents again through Lifecycle. This module is the
composition root that wires them. cli/ runs it as `agent-bridge serve` and enrolls it with
a gateway (gateway/), keeping what enrolling gives in the state file (state.py).
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends, FastAPI

from agent_bridge.agents.lifecycle import Lifecycle
from agent_bridge.agents.policy.access import Access
from agent_bridge.agents.policy.accounts import Accounts
from agent_bridge.agents.policy.projects import Projects
from agent_bridge.agents.policy.trust import Trust
from agent_bridge.agents.prompter import Prompter
from agent_bridge.agents.roster import Roster
from agent_bridge.api.auth import require_token
from agent_bridge.api.errors import install_error_handlers
from agent_bridge.api.routes import router
from agent_bridge.gateway import AddressKeeper
from agent_bridge.herdr import Herdr
from agent_bridge.infra.paths import agents_file
from agent_bridge.restore import Restorer, Watcher
from agent_bridge.saved.store import SavedAgentsStore
from agent_bridge.settings import Settings
from agent_bridge.state import HostStateStore, State

log = logging.getLogger(__name__)

# How long shutdown waits for the background tasks' cleanup.
SHUTDOWN_WAIT_SECONDS = 10.0


@dataclass(frozen=True)
class Services:
    access: Access
    projects: Projects
    accounts: Accounts
    trust: Trust
    roster: Roster
    prompter: Prompter
    lifecycle: Lifecycle


def build_services(
    settings: Settings,
    herdr: Herdr,
    bridge_id: str | None = None,
    saved_path: Path | None = None,
) -> Services:
    """The one place that wires the services."""
    access = Access(settings.allowed_roots)
    projects = Projects(access)
    accounts = Accounts.from_settings(settings)
    trust = Trust(settings.trust_root)
    roster = Roster(settings, herdr, access, accounts, bridge_id)
    return Services(
        access=access,
        projects=projects,
        accounts=accounts,
        trust=trust,
        roster=roster,
        prompter=Prompter(settings, herdr, roster),
        lifecycle=Lifecycle(
            settings,
            herdr,
            roster,
            projects,
            accounts,
            trust,
            saved=SavedAgentsStore(saved_path) if saved_path else None,
        ),
    )


def create_app(
    settings: Settings,
    herdr: Herdr | None = None,
    state: State | None = None,
    state_path: Path | None = None,
    agents_path: Path | None = None,
) -> FastAPI:
    """The app with everything it serves wired: the herdr client, the services, the
    restore and its watcher, the token check, the error envelope and the routes."""
    cli = herdr or Herdr(binary=settings.herdr_bin)
    bridge_id = state.bridge_id if state is not None else None
    # Read once: the restore's store and, with restore off, the cleanup use the same file.
    saved_path = agents_path if agents_path is not None else agents_file()
    # With restore off, agents.json is neither made nor kept: a stale one would bring back
    # agents long gone once restore is on again.
    store = SavedAgentsStore(saved_path) if settings.restore_agents else None
    services = build_services(
        settings, cli, bridge_id, saved_path=store.path if store else None
    )
    watcher: Watcher | None = None
    if store is not None:
        restorer = Restorer(cli, services.lifecycle, services.accounts, store)
        watcher = Watcher(cli, store, services.lifecycle.ledger, restorer.run)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # In the background: serving never waits for the gateway, which may be down.
        report = None
        if state is not None and state.gateway is not None and settings.url is not None:
            report = asyncio.create_task(
                AddressKeeper.for_state(
                    state,
                    settings,
                    HostStateStore(state_path) if state_path is not None else None,
                ).run()
            )
            report.add_done_callback(_log_failure)
        keep_saved = None
        if watcher is not None:
            keep_saved = asyncio.create_task(watcher.run())
            keep_saved.add_done_callback(_log_failure)
        else:
            # Also when restore was turned off in the env file rather than by setup.
            await asyncio.to_thread(_drop_saved_agents, saved_path)
        yield
        tasks = [task for task in (report, keep_saved) if task is not None]
        for task in tasks:
            task.cancel()
        # Wait for their cleanup, but not forever: a hung herdr call must not stop the exit.
        # A failure was already logged by `_log_failure`.
        if tasks:
            pending = (await asyncio.wait(tasks, timeout=SHUTDOWN_WAIT_SECONDS))[1]
            if pending:
                log.warning(
                    "%d background task(s) still cleaning up after %s s; exiting anyway",
                    len(pending),
                    SHUTDOWN_WAIT_SECONDS,
                )

    # No doc routes: FastAPI serves them outside app-level dependencies, i.e. without the token.
    app = FastAPI(
        title="agent-bridge",
        dependencies=[Depends(require_token(settings.token))],
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.services = services
    install_error_handlers(app)
    app.include_router(router)
    return app


def _log_failure(task: asyncio.Task[None]) -> None:
    """Log a background task's error as soon as the task ends with one."""
    if not task.cancelled() and (error := task.exception()) is not None:
        log.error("A background task failed", exc_info=error)


def _drop_saved_agents(path: Path) -> None:
    """Remove agents.json and what a write left beside it."""
    for file, error in SavedAgentsStore(path).remove():
        log.warning("Restore is off, but %s couldn't be removed: %s", file, error)
