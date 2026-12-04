"""`agents.json`: every read policy, the writers, and the lock they take."""

import logging
from collections.abc import Callable, Collection
from pathlib import Path

from agent_bridge.infra import paths
from agent_bridge.infra.file_lock import FileLock
from agent_bridge.infra.json_file import InvalidFile, JsonFile
from agent_bridge.saved.models import SavedAgent, SavedAgents, merge
from agent_bridge.state import StateError

log = logging.getLogger(__name__)


def agents_file() -> Path:
    """Beside the state file; the home folder is looked up only when no override answers."""
    return paths.state_file().with_name("agents.json")


def _keep_all(saved: list[SavedAgent], seen: list[SavedAgent]) -> list[SavedAgent]:
    return saved


class SavedAgentsStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def locked(self) -> FileLock:
        """Holds `<path>.lock`, so the bridge and a restore from the command line don't write
        the file over each other."""
        return FileLock(self.path)

    def load(self) -> SavedAgents:
        """The saved agents; empty when there are none, or the file can't be used (warned)."""
        return self._read(for_writing=False, must_read=False)

    def load_for_writing(self) -> SavedAgents:
        """For a caller that saves over the file next: a file that couldn't be read, or that a
        newer agent-bridge wrote, raises StateError instead, so writing never wipes agents
        that are saved but not running now. A corrupt one still reads as empty: nothing in it
        can be restored, and writing over it is how it recovers."""
        return self._read(for_writing=True, must_read=False)

    def load_strict(self) -> SavedAgents:
        """A file that couldn't be read (a passing error, such as a sharing violation on
        Windows) raises StateError, rather than read as no saved agents."""
        return self._read(for_writing=False, must_read=True)

    def _read(self, *, for_writing: bool, must_read: bool) -> SavedAgents:
        path = self.path
        try:
            saved = JsonFile(path, SavedAgents).read()
        except OSError as error:
            if for_writing:
                raise StateError(
                    f"Can't read {path} ({error.strerror}), so it isn't written either."
                ) from None
            if must_read:
                raise StateError(f"Can't read {path} ({error.strerror}).") from None
            log.warning(
                "Can't read %s (%s); no agents will be restored from it.",
                path,
                error.strerror,
            )
            return SavedAgents()
        except InvalidFile:
            log.warning(
                "%s isn't a list of saved agents; no agents will be restored from it.",
                path,
            )
            return SavedAgents()
        if saved is None:
            return SavedAgents()
        if saved.version > SavedAgents().version:
            if for_writing:
                raise StateError(
                    f"{path} is from a newer agent-bridge, so this one leaves it as it is."
                )
            log.warning(
                "%s is from a newer agent-bridge; no agents will be restored from it.",
                path,
            )
            return SavedAgents()
        return saved

    def save(self, saved: SavedAgents) -> None:
        """Written beside the file and renamed over it, so a crash never leaves half of it."""
        try:
            JsonFile(self.path, SavedAgents).write(saved)
        except OSError as error:
            raise StateError(f"Can't write {self.path} ({error.strerror}).") from None

    def forget(
        self,
        terminal_id: str,
        stopped_session: str | None = None,
        *,
        stopped: bool = False,
    ) -> None:
        """Take the agent of `terminal_id` out. `stopped`: its pane was stopped, which stops
        its conversation (`stopped_session`, or the one saved for it), so any entry for that
        conversation under another terminal goes too: it would bring it back."""
        with self.locked():
            saved = self.load_for_writing()
            sessions = {stopped_session} if stopped_session else set()
            if stopped:
                sessions |= {
                    agent.session_id
                    for agent in saved.agents
                    if agent.terminal_id == terminal_id and agent.session_id
                }
            self.save(
                saved.model_copy(
                    update={
                        "agents": [
                            agent
                            for agent in saved.agents
                            if agent.terminal_id != terminal_id
                            and not (stopped and agent.session_id in sessions)
                        ]
                    }
                )
            )

    def replace(
        self,
        terminal_id: str,
        restarted: SavedAgent,
        stopped_sessions: Collection[str] = frozenset(),
    ) -> None:
        """Put `restarted` where the entry for `terminal_id` was, or at the end if it's gone;
        not a restore-failed one whose conversation was stopped through the bridge."""
        with self.locked():
            if restarted.restore_failed and restarted.session_id in stopped_sessions:
                # Checked under the lock, which stop_agent's forget takes too (see StopLedger
                # for the lock ordering).
                saved = self.load_for_writing()
                self.save(
                    saved.model_copy(
                        update={
                            "agents": [
                                agent
                                for agent in saved.agents
                                if agent.terminal_id != terminal_id
                            ]
                        }
                    )
                )
                return
            saved = self.load_for_writing()
            # Any other entry with the new terminal id is a stale duplicate; the one being
            # replaced may share it (a failed start keeps its id) and stays where it is.
            agents = [
                agent
                for agent in saved.agents
                if agent.terminal_id != restarted.terminal_id
                or agent.terminal_id == terminal_id
            ]
            at = next(
                (
                    i
                    for i, agent in enumerate(agents)
                    if agent.terminal_id == terminal_id
                ),
                None,
            )
            if at is None:
                agents.append(restarted)
            else:
                agents[at] = restarted
            self.save(saved.model_copy(update={"agents": agents}))

    def merge_and_write(
        self,
        seen: Callable[[], list[SavedAgent]],
        restarted: bool,
        keep: Callable[
            [list[SavedAgent], list[SavedAgent]], list[SavedAgent]
        ] = _keep_all,
    ) -> list[SavedAgent]:
        """Under the lock: `seen()` is asked first, then the file is read, `keep` picks which
        of the saved agents (given the seen ones) go into the merge, and what `merge` makes of
        them is written and returned."""
        with self.locked():
            seen_now = seen()
            saved = self.load_for_writing()
            merged = merge(keep(saved.agents, seen_now), seen_now, restarted)
            self.save(saved.model_copy(update={"agents": merged}))
            return merged

    def remove(self) -> list[tuple[Path, OSError]]:
        """Removes agents.json and what a write or a lock left beside it; what couldn't be
        removed is returned."""
        return JsonFile(self.path, SavedAgents).remove()
