"""What one restore found in herdr and has done so far: changed only through its named
operations, and read by the plan through a view that can't change it."""

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field
from typing import Protocol

from agent_bridge.herdr.models import HerdrPane, ProcessInfo
from agent_bridge.saved.models import SavedAgent

# What a read of a pane's status gives for a pane herdr shows no agent in now: Claude Code
# has exited.
NO_AGENT = "no agent"


class RunView(Protocol):
    """A restore's state as the plan reads it."""

    @property
    def panes(self) -> Sequence[HerdrPane]: ...
    @property
    def live(self) -> Mapping[str, SavedAgent]: ...
    @property
    def claimed(self) -> Set[str]: ...
    @property
    def sessions(self) -> Set[str]: ...
    @property
    def closed(self) -> Set[str]: ...
    @property
    def processes(self) -> Mapping[str, ProcessInfo]: ...
    @property
    def unread(self) -> Set[str]: ...
    @property
    def replaced(self) -> Set[str]: ...


@dataclass
class RunState:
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

    def claim(self, terminal_id: str, session_id: str | None) -> None:
        """The terminal now runs a saved agent, and its conversation, if any, runs there."""
        self.claimed.add(terminal_id)
        if session_id:
            self.sessions.add(session_id)

    def closing(self, pane_id: str) -> None:
        self.closed.add(pane_id)

    def reopened(self, pane_id: str) -> None:
        """Something new runs in a pane whose close failed: it isn't going."""
        self.closed.discard(pane_id)

    def add_pane(self, pane: HerdrPane) -> None:
        self.panes.append(pane)

    def changed_pane(self, index: int, pane: HerdrPane) -> None:
        """The pane at `index` runs something else now: what was read of it no longer says
        what it runs."""
        before = self.panes[index]
        self.processes.pop(before.pane_id, None)
        self.live.pop(before.pane_id, None)
        self.reopened(before.pane_id)
        self.panes[index] = pane

    def read(self, pane_id: str, info: ProcessInfo) -> None:
        self.processes[pane_id] = info

    def unreadable(self, pane_id: str) -> None:
        self.unread.add(pane_id)

    def readable(self, pane_id: str) -> None:
        self.unread.discard(pane_id)

    def running(self, pane_id: str, agent: SavedAgent | None) -> None:
        """What runs in a Claude pane, as read now; None: Claude Code isn't among its
        processes."""
        if agent is None:
            self.live.pop(pane_id, None)
        else:
            self.live[pane_id] = agent

    def replacing(self, terminal_id: str) -> None:
        self.replaced.add(terminal_id)
