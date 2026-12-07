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


class Gateway(BaseModel):
    url: str
    gateway_id: str
    # The host name the gateway knows this bridge by.
    name: str


class State(BaseModel):
    version: int = 1
    # Sent to the gateway at enrollment, and answered in /info so it can tell this bridge
    # is the one at the address given.
    bridge_id: str
    gateway: Gateway | None = None


# Seconds a write waits for another process's lock on the file.
LOCK_WAIT_S = 10


class HostStateStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Holds `<path>.oslock`, so the running bridge and the command line don't write the
        file over each other."""
        lock = FileLock(self.path, wait_s=LOCK_WAIT_S)
        try:
            lock.__enter__()
        except OSError as error:
            # A TimeoutError has no strerror; its message names the lock.
            raise StateError(
                f"Can't write {self.path} ({error.strerror or str(error).rstrip('.')})."
            ) from None
        try:
            yield
        finally:
            lock.__exit__(None, None, None)

    def load(self) -> State | None:
        """The state, or None before there is any."""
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
        state = self.load()
        if state is None:
            with self._locked():
                state = self.load()
                if state is None:
                    state = State(bridge_id=uuid.uuid4().hex)
                    self._write(state)
        return state

    def save(self, state: State) -> None:
        """Written beside the file and renamed over it, so a crash never leaves half of it."""
        with self._locked():
            self._write(state)

    def rename(self, gateway: Gateway, name: str) -> None:
        """Saves `name` as the one `gateway` has this host as now, e.g. after `bridges rename`
        there; left alone if the file has since enrolled elsewhere or left."""
        if name == gateway.name:
            return
        with self._locked():
            state = self.load()
            if state is not None and state.gateway == gateway:
                self._write(
                    state.model_copy(
                        update={"gateway": gateway.model_copy(update={"name": name})}
                    )
                )

    def leave(self, gateway: Gateway) -> None:
        """Forgets `gateway` after leaving it; left alone if the file has since enrolled
        elsewhere. Matched by address and id, as the running bridge may have renamed it."""
        with self._locked():
            state = self.load()
            current = state.gateway if state is not None else None
            if (
                state is not None
                and current is not None
                and (current.url, current.gateway_id)
                == (gateway.url, gateway.gateway_id)
            ):
                self._write(state.model_copy(update={"gateway": None}))

    def _write(self, state: State) -> None:
        try:
            JsonFile(self.path, State).write(state)
        except OSError as error:
            raise StateError(f"Can't write {self.path} ({error.strerror}).") from None
