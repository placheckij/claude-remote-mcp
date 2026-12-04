"""What stops through the bridge leave for the restore and the watcher's writes, so neither
brings a stopped agent back."""

from collections.abc import Set
from dataclasses import dataclass

from agent_bridge.saved.models import SavedAgent


@dataclass(frozen=True)
class StopMark:
    """What one stop marked: its terminal, and its conversation only when that stop added it."""

    terminal_id: str | None
    session_id: str | None


class StopLedger:
    """The agents stopped through the bridge. Its views are its own live sets, which the
    restore reads as they change; they change only through the named operations.

    Lock ordering: the Lifecycle's start lock, then the agents file's lock, never the
    reverse. `stop_agent` marks the stop (`begin_stop`) under the start lock, before the pane
    closes and before its forget takes the file's lock (in a thread, after the start lock is
    released). `restart_agent` holds the start lock for the start; the restore writes the
    entry after it. The watcher takes only the file's lock, and a write's `seen_now` and
    `keep` run inside it. So a write either sees a stop's marks or runs before its forget,
    and `SavedAgentsStore.replace` checks `stopped_sessions` under the same lock.
    """

    def __init__(self) -> None:
        self._stopped: set[str] = set()
        self._stopped_sessions: set[str] = set()
        self._unforgotten_sessions: set[str] = set()

    @property
    def stopped(self) -> Set[str]:
        """Terminals of agents stopped through the bridge, or whose entry a restore couldn't
        rewrite: the saving of running agents leaves them out."""
        return self._stopped

    @property
    def stopped_sessions(self) -> Set[str]:
        """Conversations those agents ran: an entry a restore kept for one under an old
        terminal would bring it back, so it goes too."""
        return self._stopped_sessions

    @property
    def unforgotten_sessions(self) -> Set[str]:
        """Those of them whose stop couldn't take their entries out of agents.json: any entry
        for one is stale. Otherwise one written since (save-agents) was written on purpose."""
        return self._unforgotten_sessions

    def mark_stopped(self, terminal_id: str) -> None:
        """The agent of `terminal_id` is gone for good."""
        self._stopped.add(terminal_id)

    def begin_stop(self, terminal_id: str | None, session_id: str | None) -> StopMark:
        """Mark a stop before its pane closes: the watcher may be midway through a snapshot
        that still lists the agent, and a restore may be deciding to keep an entry for its
        conversation right now."""
        # The session this stop adds to stopped_sessions, if any.
        stopping_session = (
            session_id
            if session_id and session_id not in self._stopped_sessions
            else None
        )
        if terminal_id:
            self._stopped.add(terminal_id)
        if stopping_session:
            self._stopped_sessions.add(stopping_session)
        return StopMark(terminal_id, stopping_session)

    def undo_stop(self, mark: StopMark) -> None:
        """The pane didn't close: the agent still runs, so it must stay saved."""
        self._stopped.discard(mark.terminal_id)
        if mark.session_id:
            self._stopped_sessions.discard(mark.session_id)

    def forget_failed(self, session_id: str | None) -> None:
        """A stop couldn't take its entries out of agents.json: the restore and the watcher's
        writes drop them instead."""
        if session_id:
            self._unforgotten_sessions.add(session_id)

    def for_write(self, seen: list[SavedAgent]) -> "LedgerWrite":
        """`seen_now` and `keep` for writing the running agents `seen`, for
        `SavedAgentsStore.merge_and_write`, which runs both under the file's lock."""
        return LedgerWrite(
            seen,
            self._stopped,
            self._stopped_sessions,
            self._unforgotten_sessions,
        )


class LedgerWrite:
    """One write of the running agents, against the ledger's live sets."""

    def __init__(
        self,
        seen: list[SavedAgent],
        stopped: set[str],
        stopped_sessions: set[str],
        unforgotten: set[str],
    ) -> None:
        self._seen = seen
        self._stopped = stopped
        self._stopped_sessions = stopped_sessions
        self._unforgotten = unforgotten
        self._gone: frozenset[str] = frozenset()

    def seen_now(self) -> list[SavedAgent]:
        # Agents stopped through the bridge since the snapshot began are gone for good. Read
        # under the lock: stop_agent adds to `stopped` before its forget takes the lock, so
        # either it's in the set now or its forget runs after this write.
        self._gone = frozenset(self._stopped)
        return [agent for agent in self._seen if agent.terminal_id not in self._gone]

    def keep(
        self, saved: list[SavedAgent], seen_now: list[SavedAgent]
    ) -> list[SavedAgent]:
        # Also saved ones: a restore may have written an agent that a stop then closed before
        # its forget could find it.
        # And entries for a conversation stopped through the bridge that would bring it
        # back: kept by a restore, or left by a stop that couldn't take them out. One that
        # runs again (resumed by hand) is wanted again: no longer stopped.
        stopped_sessions, unforgotten = self._stopped_sessions, self._unforgotten
        running = {agent.session_id for agent in seen_now if agent.session_id}
        if stopped_sessions:
            stopped_sessions.difference_update(running)
        ended = frozenset(stopped_sessions)
        unforgotten_now = frozenset(unforgotten) & ended
        kept = [
            agent
            for agent in saved
            if agent.terminal_id not in self._gone
            and not (
                agent.session_id in ended
                and (agent.restore_failed or agent.session_id in unforgotten_now)
            )
        ]
        # Taken out now, as the stop would have; any written later is on purpose.
        unforgotten.difference_update(unforgotten_now | running)
        return kept
