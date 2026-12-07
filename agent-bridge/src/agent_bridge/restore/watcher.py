"""Keep `agents.json` current with the agents herdr runs, and run a restore whenever
herdr's server has restarted."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from agent_bridge.agents.ledger import StopLedger
from agent_bridge.herdr import SERVER_NOT_RUNNING, Herdr, HerdrError
from agent_bridge.restore.agents_json import read_saved, write_seen
from agent_bridge.saved.models import SavedAgent
from agent_bridge.saved.snapshot import snapshot as take_snapshot
from agent_bridge.saved.store import SavedAgentsStore

log = logging.getLogger(__name__)


class Watcher:
    def __init__(
        self,
        herdr: Herdr,
        store: SavedAgentsStore,
        ledger: StopLedger,
        restore: Callable[[], Awaitable[list[str]]],
        *,
        snapshot: Callable[[Herdr], Awaitable[list[SavedAgent]]] = take_snapshot,
        interval_s: float = 30,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.herdr = herdr
        self.store = store
        self.ledger = ledger
        self.restore = restore
        self.snapshot = snapshot
        self.interval_s = interval_s
        self.sleep = sleep

    async def run(self) -> None:
        """Keep the store's file current with the agents herdr runs, and restore the saved
        ones whenever herdr's server has restarted (see `server_restarted`). A restore that didn't
        finish is run again next round. Runs until cancelled."""
        # None until herdr first answers; then whether it answered in the last round.
        answering: bool | None = None
        pending = False
        while True:
            try:
                seen = await self.snapshot(self.herdr)
                # Answering only once the check has gone through: one that fails on herdr's
                # first round must be made again as a first round, or a lost layout goes
                # unnoticed.
                pending = pending or await server_restarted(
                    self.herdr, self.store, answering
                )
                answering = True
                if pending:
                    await self.restore()
                    # Only when it ran through: one cut short by an error starts over next
                    # round.
                    pending = False
                    seen = await self.snapshot(self.herdr)
                    restarted = True
                else:
                    restarted = False
                await asyncio.to_thread(
                    write_seen, self.store, seen, restarted, self.ledger
                )
            except HerdrError as error:
                if error.code != SERVER_NOT_RUNNING:
                    # Its server still runs (a timeout, output it couldn't parse): only this
                    # round failed. Counted as not answering, it would make the next round
                    # look like a new server, and bring back an agent closed by hand
                    # meanwhile.
                    log.warning(
                        "Saving the running agents failed (%s); trying again in %g s.",
                        error,
                        self.interval_s,
                    )
                else:
                    if answering:
                        log.warning(
                            "herdr doesn't answer (%s); agents will be restored when it does.",
                            error,
                        )
                    answering = False
            except Exception:  # One bad round mustn't end the watching.
                log.exception(
                    "Saving the running agents failed; trying again in %g s.",
                    self.interval_s,
                )
            await self.sleep(self.interval_s)


async def server_restarted(
    herdr: Herdr, store: SavedAgentsStore, was_answering: bool | None
) -> bool:
    """Whether herdr's server is a new one. It is when a saved agent's pane id is there with
    another terminal id: herdr brings panes back under their ids, with new terminals. It is
    too when herdr answers for the first time, or again after not answering, and none of the
    saved agents' terminals is there.

    A pane closed by hand is gone entirely, which says nothing. Agents a restore failed to
    start keep stale ids by design, so they don't count."""
    fresh = was_answering is not True
    running = [
        agent
        for agent in await asyncio.to_thread(read_saved, store)
        if not agent.restore_failed
    ]
    if not running:
        return fresh
    panes = await herdr.list_panes()
    terminals = {pane.terminal_id for pane in panes}
    by_pane = {pane.pane_id: pane.terminal_id for pane in panes}
    if any(
        by_pane.get(agent.pane_id, agent.terminal_id) != agent.terminal_id
        for agent in running
    ):
        return True
    return fresh and not any(agent.terminal_id in terminals for agent in running)
