"""The state file: what enrollment adds, this bridge's id and the gateway it enrolled with.
Only the user can read it; infra/paths.py says where it is.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from pydantic import BaseModel

from agent_bridge.infra.file_lock import FileLock
from agent_bridge.infra.json_file import InvalidFile, JsonFile


class StateError(Exception):
    """A state file that can't be read or written; the message says which and why."""


class BridgeIdChanged(StateError):
    """The state file has another bridge_id than the one a gateway call was made with."""


class Gateway(BaseModel):
    url: str
    gateway_id: str
    # The host name the gateway knows this bridge by.
    name: str
    # Made anew at each enrollment, so `leave` can tell this one from a later one with the
    # same gateway. None in files written before it.
    enrollment: str | None = None


class State(BaseModel):
    version: int = 1
    # Sent to the gateway at enrollment, and answered in /info so it can tell this bridge
    # is the one at the address given.
    bridge_id: str
    gateway: Gateway | None = None


# Seconds a read or write waits for another process's lock on the file.
LOCK_WAIT_S = 10


class HostStateStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _locked(
        self, doing: str = "write", wait_s: float | None = None
    ) -> Iterator[None]:
        """Holds `<path>.oslock`, so the running bridge and the command line don't write the
        file over each other, and no reader holds it open while a write renames over it
        (which fails on Windows). Waits `wait_s`, LOCK_WAIT_S by default, for a held lock."""
        lock = FileLock(self.path, wait_s=LOCK_WAIT_S if wait_s is None else wait_s)
        try:
            lock.__enter__()
        except OSError as error:
            # A TimeoutError has no strerror; its message names the lock.
            raise StateError(
                f"Can't {doing} {self.path} "
                f"({error.strerror or str(error).rstrip('.')})."
            ) from None
        try:
            yield
        finally:
            lock.__exit__(None, None, None)

    def load(self) -> State | None:
        """The state, or None before there is any. Read under the lock, unless the file isn't
        there, so a read makes neither the folder nor the lock file."""
        if not self.path.exists():
            return None
        with self._locked("read"):
            return self._read()

    def _read(self) -> State | None:
        try:
            return JsonFile(self.path, State).read()
        except OSError as error:
            raise StateError(f"Can't read {self.path} ({error.strerror}).") from None
        except InvalidFile:
            raise StateError(
                f"{self.path} isn't agent-bridge state; move it away to start over."
            ) from None

    def load_or_create(self) -> State:
        """The state, made with a new bridge_id the first time."""
        with self._locked():
            state = self._read()
            if state is None:
                state = State(bridge_id=uuid.uuid4().hex)
                self._write(state)
        return state

    def save(self, state: State) -> None:
        """Written beside the file and renamed over it, so a crash never leaves half of it."""
        with self._locked():
            self._write(state)

    def join(self, enrolled: State, gateway: Gateway) -> None:
        """Saves `gateway` as the one `enrolled` joined, over the file as it is now, so a write
        made during the gateway call is kept. Refused if the file has another bridge_id since,
        as the gateway knows this host by `enrolled`'s."""
        with self._locked():
            state = self._read() or enrolled
            if state.bridge_id != enrolled.bridge_id:
                raise BridgeIdChanged(
                    f"{self.path} has another bridge_id since enrolling began."
                )
            self._write(state.model_copy(update={"gateway": gateway}))

    def rename(self, gateway: Gateway, name: str, wait_s: float | None = None) -> None:
        """Saves `name` as the one `gateway` has this host as now, e.g. after `bridges rename`
        there; left alone if the file has since enrolled elsewhere or left. `wait_s` as in
        `_locked`."""
        if name == gateway.name:
            return
        with self._locked(wait_s=wait_s):
            state = self._read()
            if state is not None and state.gateway == gateway:
                self._write(
                    state.model_copy(
                        update={"gateway": gateway.model_copy(update={"name": name})}
                    )
                )

    def leave(self, gateway: Gateway) -> None:
        """Forgets `gateway` after leaving it; left alone if the file has since enrolled
        again, there or elsewhere. Matched by all but the name, as the running bridge may
        have renamed it."""
        with self._locked():
            state = self._read()
            current = state.gateway if state is not None else None
            if (
                state is not None
                and current is not None
                and current.model_copy(update={"name": gateway.name}) == gateway
            ):
                self._write(state.model_copy(update={"gateway": None}))

    def _write(self, state: State) -> None:
        try:
            JsonFile(self.path, State).write(state)
        except OSError as error:
            raise StateError(f"Can't write {self.path} ({error.strerror}).") from None
