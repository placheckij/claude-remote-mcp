"""One restore: each saved agent that isn't running is started, kept for the next restart,
forgotten, or taken as running in a pane herdr brought back. What's done with each is the
plan's (`restore.plan`, `restore.resumed_plan`); here herdr is asked, panes closed and
agents.json written."""

import asyncio
import logging

from agent_bridge.agents.lifecycle import Lifecycle
from agent_bridge.agents.policy.accounts import Accounts
from agent_bridge.herdr import Herdr, HerdrError
from agent_bridge.herdr.models import HerdrPane
from agent_bridge.restore import agents_json, plan, probe, resumed_plan
from agent_bridge.restore.agents_json import _adopt, _forget, _keep_failed, _saved
from agent_bridge.restore.found import _resumed_since, _terminal, _unclassified
from agent_bridge.restore.plan import (
    Adopt,
    Forget,
    GoOn,
    KeepFailed,
    Leave,
    Settled,
)
from agent_bridge.restore.probe import (
    _claude_exited,
    _idle_shell,
    _status_now,
    _still_there,
)
from agent_bridge.restore.resumed_plan import Ask
from agent_bridge.restore.state import RunState
from agent_bridge.saved.models import SavedAgent
from agent_bridge.saved.snapshot import snapshot
from agent_bridge.saved.store import SavedAgentsStore
from agent_bridge.state import StateError

log = logging.getLogger(__name__)


class Restorer:
    def __init__(
        self,
        herdr: Herdr,
        lifecycle: Lifecycle,
        accounts: Accounts,
        store: SavedAgentsStore,
    ) -> None:
        self.herdr = herdr
        self.lifecycle = lifecycle
        self.ledger = lifecycle.ledger
        self.accounts = accounts
        self.store = store

    async def run(self) -> list[str]:
        """Start each saved agent that isn't running, one after another in the file's order.
        Each outcome is logged; the lines are returned too. A HerdrError from listing herdr's
        panes or agents propagates: herdr isn't up."""
        entries = await asyncio.to_thread(_saved, self.store)
        panes = await self.herdr.list_panes()
        terminals = {pane.terminal_id for pane in panes}
        state = RunState(
            panes=panes,
            live={agent.pane_id: agent for agent in await snapshot(self.herdr)},
            claimed={entry.terminal_id for entry in entries},
            sessions={
                entry.session_id
                for entry in entries
                if entry.session_id and entry.terminal_id in terminals
            },
        )
        # Conversations stopped before this restore began (see `plan._conversation_stopped`).
        stopped_before = frozenset(self.ledger.stopped_sessions)
        lines = []
        for entry in entries:
            try:
                line, failed = await self._restore_one(
                    entry, entries, state, stopped_before
                )
            except (OSError, StateError) as error:
                # agents.json couldn't be read or written (a full disk, a held lock). The run
                # still goes on and ends, so the watcher doesn't start this agent again.
                line, failed = plan.write_failed(entry, error)
            (log.warning if failed else log.info)("%s", line)
            lines.append(line)
        return lines

    async def _restore_one(
        self,
        entry: SavedAgent,
        entries: list[SavedAgent],
        state: RunState,
        stopped_before: frozenset[str],
    ) -> tuple[str, bool]:
        """The log line for `entry`, and whether it says something failed."""
        first = plan.first_look(entry, state, self.ledger, stopped_before)
        if first is not None:
            return await self._settle(entry, first, state)
        left = plan.left_behind(entry, state)
        # A Claude Code stopped with ctrl-Z in the shell herdr brought back: it may run the
        # agent's conversation.
        idle = None if left.shell is None else await _idle_shell(self.herdr, left.shell)
        shell, stopped_claude = plan.shell_after(left.shell, idle)
        gone = plan.before_resume(entry, state, left.back, shell)
        if gone is not None:
            return await self._settle(entry, gone, state)
        session = plan.conversation(entry)
        resumed = plan.listed_resume(entry, left.open_panes, state)
        if resumed is None and session:
            resumed, unsure = await _unclassified(
                self.herdr, entry, left.open_panes, state
            )
            kept = plan.unsure_kept(entry, resumed, unsure, shell)
            if kept is not None:
                return await self._settle(entry, kept, state)
        if resumed is not None:
            taken = await self._take_resumed(entry, resumed, shell, state)
        else:
            taken = await self._carry(
                entry, plan.stopped_claude_kept(entry, stopped_claude, shell), state
            )
        if isinstance(taken, tuple):
            return taken
        note = taken

        has_conversation = (
            None
            if not session
            else await asyncio.to_thread(
                probe._has_conversation, self.accounts.config_dir_of(entry), session
            )
        )
        restart = plan.resume_args(
            entry, entries, has_conversation, self.accounts.config_dir_of
        )

        late, unsure = (
            await _resumed_since(self.herdr, entry, state) if session else (None, None)
        )
        kept = plan.unsure_kept_late(entry, state, late, unsure, note)
        if kept is not None:
            return await self._settle(entry, kept, state)
        if late is not None:
            # Resumed in a pane that appeared after the panes were listed, by hand or by herdr,
            # while earlier agents started: taken as herdr's own resume is.
            taken = await self._take_resumed(entry, late, None, state, note)
            if isinstance(taken, tuple):
                return taken
            note = taken

        stopped = plan.stopped_meanwhile(entry, self.ledger, stopped_before, note)
        if stopped is not None:
            return await self._settle(entry, stopped, state)
        try:
            agent = await self.lifecycle.restart_agent(entry, list(restart.resume))
        except Exception as error:  # noqa: BLE001 - one agent's failure mustn't stop the others
            return await self._settle(
                entry, plan.start_failed(entry, error, note), state
            )

        terminal_id = _terminal(agent)
        state.claim(terminal_id, entry.session_id)
        restarted = entry.model_copy(
            update={
                "pane_id": agent.pane_id,
                "terminal_id": terminal_id,
                "misses": 0,
                "restore_failed": False,
            }
        )
        try:
            await asyncio.to_thread(
                agents_json._replace, self.store, entry.terminal_id, restarted
            )
        except (OSError, StateError) as error:
            # The old terminal is gone for good, as a stopped agent's is: the watcher's next write
            # drops the stale entry, whose old pane id could otherwise make later rounds look like
            # a herdr restart, and saves the new agent from its snapshot.
            self.ledger.mark_stopped(entry.terminal_id)
            return plan.restored_line(entry, agent.pane_id, restart.how, note, error)
        return plan.restored_line(entry, agent.pane_id, restart.how, note, None)

    async def _take_resumed(
        self,
        entry: SavedAgent,
        resumed: HerdrPane,
        shell: HerdrPane | None,
        state: RunState,
        earlier: str = "",
    ) -> tuple[str, bool] | str:
        """Keep `resumed`, which runs `entry`'s conversation, as the agent's pane, or close it so
        the agent is started: the log line and whether it says something failed when that's
        settled, else the note for the start's line. `shell` is what herdr left where the
        agent was, closed when the start is held off. `earlier` is the start's note so far,
        for a pane found late."""
        stopped = resumed_plan.resumed_stopped(entry, resumed, self.ledger)
        if stopped is not None:
            return await self._settle(entry, stopped, state, earlier)
        facts = resumed_plan.resumed_facts(
            entry, resumed, state, self.accounts.config_dir_of
        )
        exited = (
            await _claude_exited(self.herdr, resumed)
            if facts.exited is Ask.EXITED
            else facts.exited
        )
        unread = resumed_plan.unreadable_resume(entry, resumed, exited, state, shell)
        if unread is not None:
            return await self._carry(entry, unread, state, earlier)
        kept = resumed_plan.keep_resumed(entry, resumed, facts, exited)
        if kept is not None:
            return await self._settle(entry, kept, state, earlier)
        read = await _status_now(self.herdr, resumed)
        shown = resumed_plan.shown_after_exit(
            entry, resumed, exited, read, state, shell
        )
        if shown is not None:
            return await self._carry(entry, shown, state, earlier)
        status = resumed_plan.status_after(exited, read)
        if resumed_plan.exited_now(status):
            if await _idle_shell(self.herdr, resumed):
                # A leftover shell: the agent starts even if it couldn't be closed.
                closed, note = await _close(self.herdr, resumed, state)
            elif await _still_there(self.herdr, resumed):
                return await self._carry(
                    entry,
                    resumed_plan.not_idle_kept(entry, resumed, state, shell),
                    state,
                    earlier,
                )
            else:
                closed, note = False, ""
        else:
            busy = resumed_plan.busy_now(entry, resumed, status)
            if busy is not None:
                return await self._settle(entry, busy, state, earlier)
            unread_note = resumed_plan.status_unread_note(resumed, status)
            if unread_note is not None:
                closed, note = False, unread_note
            else:
                closed, note = await _close(
                    self.herdr, resumed, state, plan.HERDRS_OWN_RESUME
                )
                if closed:
                    state.replacing(entry.terminal_id)
            if not closed and await _still_there(self.herdr, resumed):
                return await self._settle(
                    entry,
                    resumed_plan.still_running(entry, resumed, status, note),
                    state,
                    earlier,
                )
        return await self._carry(
            entry,
            resumed_plan.stopped_after_close(entry, resumed, closed, note, self.ledger),
            state,
            earlier,
        )

    async def _settle(
        self, entry: SavedAgent, action: Settled, state: RunState, earlier: str = ""
    ) -> tuple[str, bool]:
        """Carry out a settled entry: close its pane, if any, then write agents.json. Its log
        line, and whether it says something failed."""
        close_note = ""
        match action:
            case Forget(close=pane):
                _, close_note = await _close(self.herdr, pane, state)
                await _forget(self.store, entry, self.ledger)
            case KeepFailed(close=pane):
                _, close_note = await _close(self.herdr, pane, state)
                await _keep_failed(self.store, entry, self.ledger)
            case Adopt(pane=pane):
                await _adopt(self.store, entry, pane, state, self.ledger)
            case Leave():
                pass
        return plan.line(action, close_note, earlier)

    async def _carry(
        self,
        entry: SavedAgent,
        action: Settled | GoOn,
        state: RunState,
        earlier: str = "",
    ) -> tuple[str, bool] | str:
        """Carry out a settled entry, giving its line; or a start that goes ahead, giving its
        note."""
        if isinstance(action, GoOn):
            _, close_note = await _close(self.herdr, action.close, state)
            return plan.go_on(action, close_note, earlier)
        return await self._settle(entry, action, state, earlier)


async def _close(
    herdr: Herdr, pane: HerdrPane | None, state: RunState, what: str = plan.SHELL_LEFT
) -> tuple[bool, str]:
    """Close what herdr left of an agent, if anything: whether it's gone (True when there was
    none), and a note for the log line either way, so the log says which pane went and why."""
    if pane is None:
        return True, ""
    state.closing(pane.pane_id)
    try:
        await herdr.close_pane(pane.pane_id)
    except HerdrError as error:
        return False, plan.close_note(what, pane.pane_id, error)
    return True, plan.close_note(what, pane.pane_id, None)
