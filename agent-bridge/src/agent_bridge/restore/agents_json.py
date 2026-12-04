"""Reading and writing `agents.json` for the restore and the watcher, under the file's
lock."""

import asyncio
import logging
from collections.abc import Collection
from pathlib import Path

from agent_bridge.agents.ledger import StopLedger
from agent_bridge.herdr.models import HerdrPane
from agent_bridge.restore.found import _Found, _terminal
from agent_bridge.saved.models import SavedAgent
from agent_bridge.saved.store import SavedAgentsStore
from agent_bridge.state import StateError

log = logging.getLogger(__name__)


async def _adopt(
    path: Path, entry: SavedAgent, resumed: HerdrPane, found: _Found, ledger: StopLedger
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
        ledger.mark_stopped(entry.terminal_id)
        raise


async def _forget(path: Path, entry: SavedAgent, ledger: StopLedger) -> None:
    """Take `entry` out of agents.json for good."""
    try:
        await asyncio.to_thread(SavedAgentsStore(path).forget, entry.terminal_id)
    except (OSError, StateError):
        # As for a restored agent whose entry couldn't be written: the watcher's next write
        # drops it, whose old pane id, should a new server hand it to another terminal, would
        # make the next round look like a herdr restart and start the agent again.
        ledger.mark_stopped(entry.terminal_id)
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
        await asyncio.to_thread(SavedAgentsStore(path).forget, entry.terminal_id)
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
    SavedAgentsStore(path).replace(terminal_id, restarted, stopped_sessions)


def _saved(path: Path) -> list[SavedAgent]:
    """The saved agents, read under the file's lock: on Windows a read while another process
    replaces the file fails. In a thread: the lock may be waited for. A read that fails
    anyway raises: taken for no saved agents, it would end a restore that restored nothing,
    or answer the restart check wrongly."""
    store = SavedAgentsStore(path)
    with store.locked():
        return store.load_strict().agents


def _write(
    path: Path,
    seen: list[SavedAgent],
    restarted: bool,
    ledger: StopLedger | None = None,
) -> None:
    # The ledger's checks run under the file's lock; the lock ordering is StopLedger's.
    write = (ledger or StopLedger()).for_write(seen)
    SavedAgentsStore(path).merge_and_write(write.seen_now, restarted, write.keep)
