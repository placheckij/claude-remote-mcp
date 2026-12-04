"""What one restore found in herdr, and the searches through herdr's panes for one that
runs a saved agent's conversation."""

from dataclasses import dataclass, field
from pathlib import Path

from agent_bridge.herdr import Herdr, HerdrError
from agent_bridge.herdr.models import FINISHED, HerdrErrorCode, HerdrPane, ProcessInfo
from agent_bridge.restore.probe import (
    _hook_session,
    _names_conversation,
    _runs_by_command_line,
    _unread,
)
from agent_bridge.saved_agents import SavedAgent, read_agent


@dataclass
class _Found:
    """What one restore found in herdr, and what it has done so far."""

    panes: list[HerdrPane]
    # What runs in each Claude pane, to tell whether herdr resumed a conversation as it was.
    live: dict[str, SavedAgent]
    # Terminals of the saved agents and of those restored so far: a pane of theirs runs that
    # agent, never herdr's resume of another.
    claimed: set[str]
    # Conversations a saved agent still runs, or one restored so far does: each runs once.
    sessions: set[str]
    closed: set[str] = field(default_factory=set)
    # The foreground processes of panes herdr doesn't know as agents, by pane id, as read
    # once; none when they couldn't be.
    processes: dict[str, ProcessInfo] = field(default_factory=dict)
    # Claude panes whose process couldn't be read again before a start: what `live` holds of
    # them was read earlier, still what they're taken to run, but they're never closed.
    unread: set[str] = field(default_factory=set)
    # Saved agents (by terminal) whose conversation's pane was closed in this restore while
    # it still ran it: each is started whatever else may run it.
    replaced: set[str] = field(default_factory=set)
    # Conversations stopped through the bridge (the service's set): an entry kept for one
    # would bring it back.
    stopped_sessions: set[str] = field(default_factory=set)
    # Those stopped before this restore began; their stops took their entries out, so an
    # entry for one still in the file was written since, on purpose (save-agents).
    stopped_before: frozenset[str] = frozenset()
    # Those whose stop couldn't take their entries out (the service's set).
    unforgotten: set[str] = field(default_factory=set)


def _terminal(pane: HerdrPane) -> str:
    """The terminal of a pane the restore takes as a saved agent's: herdr gives every one."""
    if pane.terminal_id is None:
        raise HerdrError(
            HerdrErrorCode.BAD_OUTPUT, f"herdr gave {pane.pane_id} no terminal"
        )
    return pane.terminal_id


def _session_in(pane: HerdrPane, found: _Found) -> str | None:
    """The conversation a Claude pane runs, as a save would record it: herdr's hook says,
    else its command line (a conversation resumed in a config without the hook)."""
    running = found.live.get(pane.pane_id)
    if running is not None:
        return running.session_id
    return _hook_session(pane)


def _conversation_stopped(entry: SavedAgent, found: _Found) -> bool:
    """Whether `entry`'s conversation was stopped through the bridge, so the entry would bring
    it back: kept by a restore, left behind by a stop that couldn't take it out, or read
    before a stop during this restore took it out of the file."""
    session = entry.session_id
    return (
        bool(session)
        and session in found.stopped_sessions
        and (
            entry.restore_failed
            or session in found.unforgotten
            or session not in found.stopped_before
        )
    )


async def _unclassified(
    herdr: Herdr, entry: SavedAgent, panes: list[HerdrPane], found: _Found
) -> tuple[HerdrPane | None, HerdrPane | None]:
    """A pane whose Claude Code's command line runs `entry`'s conversation, though nothing
    else said so: one herdr doesn't know as an agent yet (Claude Code in it has only just
    started), or a Claude agent with no session from herdr's hook whose process the snapshot
    couldn't read, whatever its status: what the read finds goes into `found.live`, so it's
    kept or replaced as herdr's own resume is. A pane herdr doesn't know as an agent isn't
    one herdr calls idle or done; it has no status of its own, or none known to be idle, so
    it's taken as busy.

    Second, when none is found: such a Claude agent in `entry`'s folder whose process can't
    be read now either, so it may run the conversation (Claude Code finds a conversation in
    the folder it ran in)."""
    unsure = None
    for pane in panes:
        if pane.terminal_id in found.claimed:
            continue
        pane_id = pane.pane_id
        unread_agent = (
            pane.agent == "claude"
            and pane_id not in found.live
            and _session_in(pane, found) is None
        )
        if pane.agent and not unread_agent:
            continue
        if not unread_agent and pane.agent_status in FINISHED:
            continue
        # Read once for all entries; again when that read, made in an earlier entry's turn,
        # names this one's conversation: the Claude Code it saw may have exited since.
        earlier = found.processes.get(pane_id)
        if earlier is None or _names_conversation(earlier, entry):
            try:
                info = await herdr.process_info(pane_id)
            except HerdrError:
                info = ProcessInfo()
            if earlier is not None and _unread(info):
                # Can't tell now: what was read still says it runs the conversation. Kept,
                # and never closed.
                found.unread.add(pane_id)
            else:
                found.processes[pane_id] = info
        if _names_conversation(found.processes[pane_id], entry):
            if unread_agent and pane.cwd and pane.terminal_id:
                running = await read_agent(pane, found.processes[pane_id])
                if running is not None:
                    found.live[pane_id] = running
            return pane, None
        if (
            unread_agent
            and _unread(found.processes[pane_id])
            and unsure is None
            and pane.cwd
            and Path(pane.cwd) == Path(entry.cwd)
        ):
            unsure = pane
    return None, unsure


async def _resumed_since(
    herdr: Herdr, entry: SavedAgent, found: _Found
) -> tuple[HerdrPane | None, HerdrPane | None]:
    """A Claude agent pane that appeared since the panes were listed, or whose agent or
    session changed since (resumed by hand in a pane that was open), running `entry`'s
    conversation: herdr's hook says, else its command line. What's read of its process goes
    into `found.live`. Or such a pane herdr doesn't show as an agent yet, whose command line
    names it: one that appeared or changed since, or one in `entry`'s folder. Second, when none is found, as in `_unclassified`: such a pane in
    `entry`'s folder with no session from the hook whose process can't be read. Neither
    when herdr can't list its panes: the start goes ahead, as it did before this check."""
    try:
        panes = await herdr.list_panes()
    except HerdrError:
        return None, None
    known = {pane.terminal_id: index for index, pane in enumerate(found.panes)}
    late = []
    # Terminals that appeared or changed since the panes were listed.
    fresh = set()
    for pane in panes:
        index = known.get(pane.terminal_id)
        if index is None:
            # Seen from now on: a later entry's own checks find it.
            found.panes.append(pane)
            fresh.add(pane.terminal_id)
        elif (pane.agent, pane.agent_session) != (
            found.panes[index].agent,
            found.panes[index].agent_session,
        ):
            before = found.panes[index]
            # Later entries' checks see it as it is now, and read what runs in it again. What
            # was read of it before the change no longer says what it runs. Closed in this
            # restore, it would be gone: that close failed, and something new runs in it.
            found.processes.pop(before.pane_id, None)
            found.live.pop(before.pane_id, None)
            found.closed.discard(before.pane_id)
            found.panes[index] = pane
            fresh.add(pane.terminal_id)
        elif pane.agent and _hook_session(pane) is not None:
            # herdr's hook says which conversation it runs, and that hasn't changed. Not a
            # restored shell's: it keeps the session it last ran.
            continue
        # Else Claude Code without herdr's hook: it may have been started again by hand with
        # another conversation, which herdr's listing doesn't show.
        late.append(pane)
    unsure = None
    for pane in late:
        if (
            pane.terminal_id in found.claimed
            or pane.pane_id in found.closed
            or not pane.cwd
            or not pane.terminal_id
        ):
            # A pane closed in this restore that's still listed was kept if it was still
            # there (claimed), or is going.
            continue
        if not pane.agent:
            # Claude Code started in it may not show yet. Read where it would likely run the
            # conversation: Claude Code finds one in the folder it ran in.
            if (
                pane.terminal_id in fresh or Path(pane.cwd) == Path(entry.cwd)
            ) and await _runs_by_command_line(herdr, pane, entry):
                return pane, None
            continue
        if pane.agent != "claude":
            continue
        # Read even when it runs another conversation: a later entry whose conversation it is
        # keeps or replaces it by what's read.
        try:
            info = await herdr.process_info(pane.pane_id)
        except HerdrError:
            info = ProcessInfo()
        if _unread(info):
            # What was read of it before still says what it runs, but not that it runs it
            # as read: it's never closed.
            found.unread.add(pane.pane_id)
        else:
            found.unread.discard(pane.pane_id)
            running = await read_agent(pane, info)
            if running is not None:
                found.live[pane.pane_id] = running
            else:
                # Claude Code isn't among its processes now.
                found.live.pop(pane.pane_id, None)
        session = _session_in(pane, found)
        if session == entry.session_id:
            return pane, None
        if (
            _unread(info)
            and _hook_session(pane) is None
            and unsure is None
            and Path(pane.cwd) == Path(entry.cwd)
        ):
            # As in `_unclassified`: it may run the conversation. What was read of it before
            # doesn't rule that out: without the hook, starting another one in it doesn't show.
            unsure = pane
    return None, unsure
