"""Reading and writing `agents.json` for the restore and the watcher, under the file's
lock."""

import asyncio
import logging
from collections.abc import Collection
from pathlib import Path

from agent_bridge.herdr.models import HerdrPane
from agent_bridge.restore.found import _Found, _terminal
from agent_bridge.saved_agents import (
    SavedAgent,
    forget,
    load,
    locked,
    merge,
    save,
)
from agent_bridge.state import StateError

log = logging.getLogger(__name__)


async def _adopt(
    path: Path, entry: SavedAgent, resumed: HerdrPane, found: _Found, stopped: set[str]
) -> None:
    """Take `resumed`, which runs `entry`'s conversation, as the agent's own pane from now on."""
    # First: a write that fails mustn't let a later entry close the pane.
    terminal_id = _terminal(resumed)
    found.claimed.add(terminal_id)
    if entry.session_id:  # Always: `resumed` was found by it.
        found.sessions.add(entry.session_id)
    kept = entry.model_copy(
        update={
            "pane_id": resumed.pane_id,
            "terminal_id": terminal_id,
            "misses": 0,
            "restore_failed": False,
        }
    )
    try:
        await asyncio.to_thread(_replace, path, entry.terminal_id, kept)
    except (OSError, StateError):
        # As for a restored agent: the old terminal is gone for good, so the watcher's next
        # write drops the stale entry, whose old pane id now another terminal's would make the
        # next round look like a herdr restart, and saves the pane from its snapshot.
        stopped.add(entry.terminal_id)
        raise


async def _forget(path: Path, entry: SavedAgent, stopped: set[str]) -> None:
    """Take `entry` out of agents.json for good."""
    try:
        await asyncio.to_thread(forget, path, entry.terminal_id)
    except (OSError, StateError):
        # As for a restored agent whose entry couldn't be written: the watcher's next write
        # drops it, whose old pane id, should a new server hand it to another terminal, would
        # make the next round look like a herdr restart and start the agent again.
        stopped.add(entry.terminal_id)
        raise


async def _keep_failed(path: Path, entry: SavedAgent, found: _Found) -> None:
    """Mark `entry` as one the restore couldn't start, so the snapshots leave it be. Its misses
    go back to 0: an earlier miss would otherwise get it forgotten at the next restart.
    Forgotten instead if its conversation was stopped through the bridge meanwhile."""
    if entry.session_id and entry.session_id in found.stopped_sessions:
        log.info(
            "%s: forgotten rather than kept: its conversation %s was stopped through the bridge",
            entry.name or entry.cwd,
            entry.session_id,
        )
        await asyncio.to_thread(forget, path, entry.terminal_id)
        return
    failed = entry.model_copy(update={"restore_failed": True, "misses": 0})
    await asyncio.to_thread(
        _replace, path, entry.terminal_id, failed, found.stopped_sessions
    )


def _replace(
    path: Path,
    terminal_id: str,
    restarted: SavedAgent,
    stopped_sessions: Collection[str] = frozenset(),
) -> None:
    """Put `restarted` where the entry for `terminal_id` was, or at the end if it's gone; not a
    restore-failed one whose conversation was stopped through the bridge."""
    with locked(path):
        if restarted.restore_failed and restarted.session_id in stopped_sessions:
            # Checked under the lock, which stop_agent's forget takes too.
            saved = load(path, for_writing=True)
            save(
                path,
                saved.model_copy(
                    update={
                        "agents": [
                            agent
                            for agent in saved.agents
                            if agent.terminal_id != terminal_id
                        ]
                    }
                ),
            )
            return
        saved = load(path, for_writing=True)
        # Any other entry with the new terminal id is a stale duplicate; the one being
        # replaced may share it (a failed start keeps its id) and stays where it is.
        agents = [
            agent
            for agent in saved.agents
            if agent.terminal_id != restarted.terminal_id
            or agent.terminal_id == terminal_id
        ]
        at = next(
            (i for i, agent in enumerate(agents) if agent.terminal_id == terminal_id),
            None,
        )
        if at is None:
            agents.append(restarted)
        else:
            agents[at] = restarted
        save(path, saved.model_copy(update={"agents": agents}))


def _saved(path: Path) -> list[SavedAgent]:
    """The saved agents, read under the file's lock: on Windows a read while another process
    replaces the file fails. In a thread: the lock may be waited for. A read that fails
    anyway raises: taken for no saved agents, it would end a restore that restored nothing,
    or answer the restart check wrongly."""
    with locked(path):
        return load(path, must_read=True).agents


def _write(
    path: Path,
    seen: list[SavedAgent],
    restarted: bool,
    stopped: Collection[str] = frozenset(),
    stopped_sessions: set[str] | None = None,
    unforgotten: set[str] | None = None,
) -> None:
    with locked(path):
        # Agents stopped through the bridge since the snapshot began are gone for good. Read
        # under the lock: stop_agent adds to `stopped` before its forget takes the lock, so
        # either it's in the set now or its forget runs after this write.
        gone = frozenset(stopped)
        seen = [agent for agent in seen if agent.terminal_id not in gone]
        saved = load(path, for_writing=True)
        # Also saved ones: a restore may have written an agent that a stop then closed before
        # its forget could find it.
        # And entries for a conversation stopped through the bridge that would bring it
        # back: kept by a restore, or left by a stop that couldn't take them out. One that
        # runs again (resumed by hand) is wanted again: no longer stopped.
        running = {agent.session_id for agent in seen if agent.session_id}
        if stopped_sessions:
            stopped_sessions.difference_update(running)
        ended = frozenset(stopped_sessions or ())
        unforgotten_now = frozenset(unforgotten or ()) & ended
        kept = [
            agent
            for agent in saved.agents
            if agent.terminal_id not in gone
            and not (
                agent.session_id in ended
                and (agent.restore_failed or agent.session_id in unforgotten_now)
            )
        ]
        if unforgotten is not None:
            # Taken out now, as the stop would have; any written later is on purpose.
            unforgotten.difference_update(unforgotten_now | running)
        save(path, saved.model_copy(update={"agents": merge(kept, seen, restarted)}))
