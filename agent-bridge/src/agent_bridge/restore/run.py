"""One restore: each saved agent that isn't running is started, kept for the next restart,
forgotten, or taken as running in a pane herdr brought back."""

import asyncio
import logging
from pathlib import Path

from agent_bridge.agents.lifecycle import Lifecycle
from agent_bridge.agents.policy.accounts import Accounts
from agent_bridge.errors import BridgeError
from agent_bridge.herdr import Herdr, HerdrError
from agent_bridge.herdr.models import FINISHED, HerdrPane
from agent_bridge.restore import agents_json, probe
from agent_bridge.restore.agents_json import _adopt, _forget, _keep_failed, _saved
from agent_bridge.restore.found import (
    _conversation_stopped,
    _Found,
    _resumed_since,
    _session_in,
    _terminal,
    _unclassified,
)
from agent_bridge.restore.probe import (
    _NO_AGENT,
    _claude_exited,
    _idle_shell,
    _status_now,
    _still_there,
)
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
        found = _Found(
            panes=panes,
            live={agent.pane_id: agent for agent in await snapshot(self.herdr)},
            claimed={entry.terminal_id for entry in entries},
            sessions={
                entry.session_id
                for entry in entries
                if entry.session_id and entry.terminal_id in terminals
            },
            stopped_sessions=self.ledger.stopped_sessions,
            stopped_before=frozenset(self.ledger.stopped_sessions),
            unforgotten=self.ledger.unforgotten_sessions,
        )
        lines = []
        for entry in entries:
            try:
                line, failed = await self._restore_one(entry, entries, found)
            except (OSError, StateError) as error:
                # agents.json couldn't be read or written (a full disk, a held lock). The run
                # still goes on and ends, so the watcher doesn't start this agent again.
                line, failed = (
                    f"{entry.name or entry.cwd}: agents.json not updated: {error}",
                    True,
                )
            (log.warning if failed else log.info)("%s", line)
            lines.append(line)
        return lines

    async def _restore_one(
        self,
        entry: SavedAgent,
        entries: list[SavedAgent],
        found: _Found,
    ) -> tuple[str, bool]:
        """The log line for `entry`, and whether it says something failed."""
        label = entry.name or entry.cwd
        if entry.terminal_id in self.ledger.stopped or _conversation_stopped(
            entry, found
        ):
            # Stopped through the bridge, whose forget couldn't take it out of agents.json; or its
            # conversation was, in another pane (herdr's resume).
            await _forget(self.store, entry, self.ledger)
            return (
                f"{label}: not restored, and forgotten: it was stopped through the bridge",
                False,
            )
        for pane in found.panes:
            if pane.terminal_id == entry.terminal_id:
                return f"{label}: still running in {pane.pane_id}, left as it is", False
        open_panes = [pane for pane in found.panes if pane.pane_id not in found.closed]
        # herdr brings an agent's pane back under its pane id, in its folder. The folder matters
        # too: a herdr server that lost its session numbers panes afresh, and a pane of the
        # user's elsewhere can have the saved id.
        # Not for an entry whose restore failed: its leftover was dealt with then, and it keeps
        # its old pane id on purpose, so a pane there now is someone else's.
        back = (
            []
            if entry.restore_failed
            else [
                pane
                for pane in found.panes
                if pane.pane_id == entry.pane_id
                and pane.cwd
                and Path(pane.cwd) == Path(entry.cwd)
            ]
        )
        shell = next(
            (
                pane
                for pane in back
                if pane.pane_id not in found.closed and not pane.agent
            ),
            None,
        )
        # A Claude Code stopped with ctrl-Z in the shell herdr brought back: it may run the
        # agent's conversation.
        stopped_claude = None
        if shell is not None:
            idle = await _idle_shell(self.herdr, shell)
            if idle is None:
                stopped_claude = shell
            if not idle:
                # Something runs in it (an editor, a dev server): the user's, not a leftover.
                shell = None
        if entry.session_id in found.sessions:
            # Two panes ran one conversation; a second copy of it would answer as the first.
            _, note = await _close(self.herdr, shell, found)
            await _forget(self.store, entry, self.ledger)
            return (
                f"{label}: not restored, and forgotten: its conversation {entry.session_id} already runs{note}",
                False,
            )
        if entry.misses > 0 and not back:
            # It had already disappeared while this herdr server ran, and herdr didn't bring its
            # pane back: stopped or closed, not lost. Forgotten now rather than left to age out,
            # so its stale pane id can't match a pane a later server hands out.
            await _forget(self.store, entry, self.ledger)
            return (
                f"{label}: not restored, and forgotten: it had already gone before the restart",
                False,
            )
        resumed = next(
            (
                # A restored shell still carries the session id it last ran: only a pane with an
                # agent in it is herdr's own resume.
                pane
                for pane in open_panes
                if entry.session_id
                and pane.agent
                and pane.terminal_id not in found.claimed
                and _session_in(pane, found) == entry.session_id
            ),
            None,
        )
        if resumed is None and entry.session_id:
            resumed, unsure = await _unclassified(self.herdr, entry, open_panes, found)
            if resumed is None and unsure is not None:
                # A second copy would answer as the first. Kept for the next restart: should the
                # pane run its conversation, the snapshots save it from there. The shell herdr left
                # goes now: later restores skip the old pane id of an entry marked failed.
                _, note = await _close(self.herdr, shell, found)
                await _keep_failed(self.store, entry, found)
                return (
                    f"{label}: not restored, kept for the next restart: {unsure.pane_id}, a Claude agent "
                    f"in its folder whose process couldn't be read, may run its conversation{note}"
                ), True
        if resumed is not None:
            taken = await self._take_resumed(entry, resumed, shell, found)
            if isinstance(taken, tuple):
                return taken
            note = taken
        elif stopped_claude is not None:
            # A second copy would answer as the first, once it's brought back with fg.
            await _keep_failed(self.store, entry, found)
            return (
                f"{label}: not restored, kept for the next restart: {stopped_claude.pane_id}, where it "
                "was, has a Claude Code stopped with ctrl-Z, which may run its conversation, left as it is"
            ), True
        else:
            _, note = await _close(self.herdr, shell, found)

        if entry.session_id and not await asyncio.to_thread(
            probe._has_conversation,
            self.accounts.config_dir_of(entry),
            entry.session_id,
        ):
            # Never prompted: Claude Code writes no conversation until the first prompt, and
            # refuses to --resume one it doesn't have. The same id keeps the entry's identity.
            resume = ["--session-id", entry.session_id]
            how = f"starting fresh as {entry.session_id}: it had no conversation yet"
        elif entry.session_id:
            resume, how = ["--resume", entry.session_id], f"resuming {entry.session_id}"
        elif not any(
            # By the config each starts on, which for an unknown one is its folder's account.
            other is not entry
            and Path(other.cwd) == Path(entry.cwd)
            and self.accounts.config_dir_of(other) == self.accounts.config_dir_of(entry)
            for other in entries
        ):
            resume, how = ["--continue"], "continuing its folder's last conversation"
        else:
            # --continue would pick the same conversation for both of them.
            resume, how = (
                [],
                f"fresh conversation: another saved agent shares {entry.cwd} and its account",
            )

        late, unsure = (
            await _resumed_since(self.herdr, entry, found)
            if entry.session_id
            else (None, None)
        )
        if (
            late is None
            and unsure is not None
            and entry.terminal_id not in found.replaced
        ):
            # As for such a pane listed at the start. Not when its conversation's pane was closed
            # to be replaced: it ran there, so the start goes ahead.
            await _keep_failed(self.store, entry, found)
            return (
                f"{label}: not restored, kept for the next restart: {unsure.pane_id}, a Claude agent "
                f"in its folder whose process couldn't be read, may run its conversation{note}"
            ), True
        if late is not None:
            # Resumed in a pane that appeared after the panes were listed, by hand or by herdr,
            # while earlier agents started: taken as herdr's own resume is.
            late_note = await self._take_resumed(entry, late, None, found)
            if isinstance(late_note, tuple):
                line, failed = late_note
                return line + note, failed
            note += late_note

        if _conversation_stopped(entry, found):
            # Its conversation was stopped through the bridge while this restore ran.
            await _forget(self.store, entry, self.ledger)
            return (
                f"{label}: not restored, and forgotten: its conversation was stopped through the bridge{note}",
                False,
            )
        try:
            agent = await self.lifecycle.restart_agent(entry, resume)
        except BridgeError as error:
            if error.code == "folder_not_trusted":
                await _forget(self.store, entry, self.ledger)
                return (
                    f"{label}: not restored, and forgotten: {error.message}{note}",
                    True,
                )
            await _keep_failed(self.store, entry, found)
            return (
                f"{label}: not restored ({error.code}: {error.message}), kept for the next restart{note}",
                True,
            )
        except Exception as error:  # noqa: BLE001 - one agent's failure mustn't stop the others
            # Any other failure is likely passing (herdr busy, a slow start): try again next time.
            await _keep_failed(self.store, entry, found)
            return (
                f"{label}: not restored ({error}), kept for the next restart{note}",
                True,
            )

        terminal_id = _terminal(agent)
        found.claimed.add(terminal_id)
        if entry.session_id:
            found.sessions.add(entry.session_id)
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
            return (
                f"{label}: restored in {agent.pane_id}, {how}{note}, but agents.json not updated: {error}",
                True,
            )
        return f"{label}: restored in {agent.pane_id}, {how}{note}", False

    async def _take_resumed(
        self,
        entry: SavedAgent,
        resumed: HerdrPane,
        shell: HerdrPane | None,
        found: _Found,
    ) -> tuple[str, bool] | str:
        """Keep `resumed`, which runs `entry`'s conversation, as the agent's pane, or close it so
        the agent is started: the log line and whether it says something failed when that's
        settled, else a note for the start's line. `shell` is what herdr left where the
        agent was, closed when the start is held off."""
        label = entry.name or entry.cwd
        if resumed.terminal_id in self.ledger.stopped:
            # Stopped through the bridge since the panes were listed.
            await _forget(self.store, entry, self.ledger)
            return (
                f"{label}: not restored, and forgotten: {resumed.pane_id}, which ran its conversation, "
                "was stopped through the bridge"
            ), False
        running = found.live.get(resumed.pane_id)
        reread_failed = resumed.pane_id in found.unread
        # By the config each starts on (for a saved agent whose account couldn't be read, its
        # folder's). The running one's own account is never guessed.
        as_it_was = (
            running is not None
            and not reread_failed
            and not running.config_dir_unknown
            and running.args == entry.args
            and (
                self.accounts.config_dir_of(running)
                == self.accounts.config_dir_of(entry)
            )
        )
        # Busy: someone resumed it and is in the middle of a turn (working, or blocked on an
        # approval), likely by hand, since setup turns herdr's own resume off. Closing it
        # would end that turn. Whatever herdr doesn't know to be idle counts: "unknown" may
        # be mid-turn too.
        busy = resumed.agent_status not in FINISHED
        # Its process couldn't be read, so whether it runs as it was can't be told: left, as
        # a shell that can't be read is. So is one with the agent's arguments whose
        # environment, so its account, couldn't be read.
        unreadable = (
            running is None
            or reread_failed
            or (running.config_dir_unknown and running.args == entry.args)
        )
        # Not read before, but read now without Claude Code among its processes: it has exited
        # (herdr's listing lags), which isn't one that can't be read.
        if running is None and not busy:
            # Nothing ever read of it: listed late and its read failed, it can't be told either.
            exited = (
                None if reread_failed else await _claude_exited(self.herdr, resumed)
            )
        else:
            exited = False
        if exited is None:
            # Nothing read of it, and whether Claude Code still runs in it can't be told now. Left;
            # tied to it, the entry would age out if it had exited, so the agent is kept for the
            # next restart instead. If it runs the conversation, the saves keep it from there,
            # and the next restart drops this entry as a second copy.
            _, note = await _close(self.herdr, shell, found)
            if entry.terminal_id in found.replaced:
                # Its conversation ran in the pane just closed to be replaced: started all the same.
                return f"{note} ({resumed.pane_id}, whose process couldn't be read, left as it is)"
            await _keep_failed(self.store, entry, found)
            return (
                f"{label}: not restored, kept for the next restart: {resumed.pane_id} shows its "
                f"conversation but its process couldn't be read, left as it is{note}"
            ), True
        if not exited and (as_it_was or busy or unreadable):
            await _adopt(self.store, entry, resumed, found, self.ledger)
            if as_it_was:
                return (
                    f"{label}: herdr resumed it in {resumed.pane_id} as it was, left as it is",
                    False,
                )
            if not resumed.agent:
                return (
                    f"{label}: {resumed.pane_id} runs its conversation, though herdr doesn't know it "
                    "as an agent yet, left as it is"
                ), False
            if busy:
                return (
                    f"{label}: busy in {resumed.pane_id}, which runs its conversation, left as it is",
                    False,
                )
            what = "process" if running is None or reread_failed else "account"
            return (
                f"{label}: {resumed.pane_id} runs its conversation but its {what} couldn't be read, "
                "left as it is"
            ), False
        # herdr's own resume runs plain `claude --resume <id>`: without the account's
        # CLAUDE_CONFIG_DIR or the agent's arguments. Its status is read again first: the
        # listed one may be stale, as earlier agents' starts take seconds each, and the user
        # may have prompted it since.
        status = await _status_now(self.herdr, resumed)
        if exited and status in FINISHED:
            # herdr still shows the agent it no longer runs: its listing lags.
            status = _NO_AGENT
        elif exited and status != _NO_AGENT:
            # Only the shell runs in it, but herdr can't say now, or still calls it busy: left,
            # and the agent kept for the next restart. Tied to the pane, which no save lists, the
            # entry would age out. As when a start is held off, the shell herdr left goes.
            _, note = await _close(self.herdr, shell, found)
            why = (
                "herdr can't say what it runs now"
                if status is None
                else "herdr still calls it busy"
            )
            if entry.terminal_id in found.replaced:
                # Its conversation ran in the pane just closed to be replaced: started all the same.
                return f"{note} ({resumed.pane_id}, where Claude Code no longer runs but {why}, left as it is)"
            await _keep_failed(self.store, entry, found)
            return (
                f"{label}: not restored, kept for the next restart: Claude Code no longer runs in "
                f"{resumed.pane_id}, which ran its conversation, but {why}, left as it is{note}"
            ), True
        if status == _NO_AGENT:
            # Claude Code in it has exited since the panes were listed (herdr's own resume
            # doesn't find a conversation kept in another account's config), leaving a shell.
            # Adopted, the entry would point at a pane no save lists, and age out unrestored.
            if await _idle_shell(self.herdr, resumed):
                # A leftover shell: the agent starts even if it couldn't be closed.
                closed, note = await _close(self.herdr, resumed, found)
            elif await _still_there(self.herdr, resumed):
                # Something runs in it, or what does can't be read: left, and the agent kept
                # for the next restart. As when a start is held off, the shell herdr left goes.
                _, note = await _close(self.herdr, shell, found)
                if entry.terminal_id in found.replaced:
                    # Its conversation ran in the pane just closed to be replaced.
                    return f"{note} ({resumed.pane_id}, no longer an agent nor known to be an idle shell, left as it is)"
                await _keep_failed(self.store, entry, found)
                return (
                    f"{label}: not restored, kept for the next restart: herdr no longer shows an agent in "
                    f"{resumed.pane_id}, which ran its conversation, and it isn't known to be an idle "
                    f"shell, left as it is{note}"
                ), True
            else:
                closed, note = False, ""
        else:
            if status is not None and status not in FINISHED:
                await _adopt(self.store, entry, resumed, found, self.ledger)
                return (
                    f"{label}: busy in {resumed.pane_id}, which runs its conversation, left as it is",
                    False,
                )
            if status is None:
                closed, note = (
                    False,
                    f" (the status of herdr's own resume in {resumed.pane_id} couldn't be "
                    "read again)",
                )
            else:
                closed, note = await _close(
                    self.herdr, resumed, found, "herdr's own resume"
                )
                if closed:
                    found.replaced.add(entry.terminal_id)
            if not closed and await _still_there(self.herdr, resumed):
                # Still running its conversation: a second copy would answer as the first.
                await _adopt(self.store, entry, resumed, found, self.ledger)
                what = "couldn't be closed" if status is not None else "wasn't closed"
                return (
                    f"{label}: {resumed.pane_id} runs its conversation but {what}{note}, left as it is",
                    True,
                )
        if not closed and resumed.terminal_id in self.ledger.stopped:
            # Gone because it was stopped through the bridge meanwhile, which made the read
            # or the close fail.
            await _forget(self.store, entry, self.ledger)
            return (
                f"{label}: not restored, and forgotten: {resumed.pane_id}, which ran its conversation, "
                "was stopped through the bridge"
            ), False
        return note


async def _close(
    herdr: Herdr, pane: HerdrPane | None, found: _Found, what: str = "the shell left"
) -> tuple[bool, str]:
    """Close what herdr left of an agent, if anything: whether it's gone (True when there was
    none), and a note for the log line either way, so the log says which pane went and why."""
    if pane is None:
        return True, ""
    found.closed.add(pane.pane_id)
    try:
        await herdr.close_pane(pane.pane_id)
    except HerdrError as error:
        return False, f" (couldn't close {what} in {pane.pane_id}: {error})"
    return True, f" (closed {what} in {pane.pane_id})"
