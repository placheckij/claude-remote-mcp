"""Keep `agents.json` current with the agents herdr runs, and run a restore whenever
herdr's server has restarted."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

from agent_bridge.agents import AgentService
from agent_bridge.herdr import SERVER_NOT_RUNNING, Herdr, HerdrError
from agent_bridge.restore.agents_json import _saved, _write
from agent_bridge.restore.run import restore
from agent_bridge.saved_agents import snapshot

log = logging.getLogger(__name__)


async def watch(
    service: AgentService,
    herdr: Herdr,
    path: Path,
    interval_s: float = 30,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Keep `path` current with the agents herdr runs, and restore the saved ones whenever
    herdr's server has restarted (see `_restarted`). A restore that didn't finish is run
    again next round. Runs until cancelled."""
    # None until herdr first answers; then whether it answered in the last round.
    answering: bool | None = None
    pending = False
    while True:
        try:
            seen = await snapshot(herdr)
            # Answering only once the check has gone through: one that fails on herdr's first
            # round must be made again as a first round, or a lost layout goes unnoticed.
            pending = pending or await _restarted(herdr, path, answering)
            answering = True
            if pending:
                await restore(service, herdr, path)
                # Only when it ran through: one cut short by an error starts over next round.
                pending = False
                seen = await snapshot(herdr)
                restarted = True
            else:
                restarted = False
            await asyncio.to_thread(
                _write,
                path,
                seen,
                restarted,
                service.stopped,
                service.stopped_sessions,
                service.unforgotten_sessions,
            )
        except HerdrError as error:
            if error.code != SERVER_NOT_RUNNING:
                # Its server still runs (a timeout, output it couldn't parse): only this round
                # failed. Counted as not answering, it would make the next round look like a
                # new server, and bring back an agent closed by hand meanwhile.
                log.warning(
                    "Saving the running agents failed (%s); trying again in %g s.",
                    error,
                    interval_s,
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
                "Saving the running agents failed; trying again in %g s.", interval_s
            )
        await sleep(interval_s)


async def _restarted(herdr: Herdr, path: Path, was_answering: bool | None) -> bool:
    """Whether herdr's server is a new one. It is when a saved agent's pane id is there with
    another terminal id: herdr brings panes back under their ids, with new terminals. It is
    too when herdr answers for the first time, or again after not answering, and none of the
    saved agents' terminals is there.

    A pane closed by hand is gone entirely, which says nothing. Agents a restore failed to
    start keep stale ids by design, so they don't count."""
    fresh = was_answering is not True
    running = [
        agent
        for agent in await asyncio.to_thread(_saved, path)
        if not agent.restore_failed
    ]
    if not running:
        return fresh
    panes = await herdr.list_panes()
    terminals = {pane.get("terminal_id") for pane in panes}
    by_pane = {pane.get("pane_id"): pane.get("terminal_id") for pane in panes}
    if any(
        by_pane.get(agent.pane_id, agent.terminal_id) != agent.terminal_id
        for agent in running
    ):
        return True
    return fresh and not any(agent.terminal_id in terminals for agent in running)
