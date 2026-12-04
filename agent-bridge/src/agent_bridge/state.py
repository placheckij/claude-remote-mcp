"""Where agent-bridge keeps its settings and state, and the state file itself.

Settings are an env file the platform's setup writes; state is what enrollment adds:
this bridge's id and the gateway it enrolled with. Both are readable only by the user.
"""

import uuid
from pathlib import Path

from pydantic import BaseModel

from agent_bridge.infra.json_file import InvalidFile, JsonFile
from agent_bridge.infra.paths import Paths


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


def env_file() -> Path:
    return Paths.from_environment().env_file


def state_file() -> Path:
    return Paths.from_environment().state_file


def load(path: Path) -> State | None:
    """The state, or None before there is any."""
    try:
        return JsonFile(path, State).read()
    except OSError as error:
        raise StateError(f"Can't read {path} ({error.strerror}).") from None
    except InvalidFile:
        raise StateError(
            f"{path} isn't agent-bridge state; move it away to start over."
        ) from None


def load_or_create(path: Path) -> State:
    """The state, made with a new bridge_id the first time."""
    state = load(path)
    if state is None:
        state = State(bridge_id=uuid.uuid4().hex)
        save(path, state)
    return state


def rename(path: Path, gateway: Gateway, name: str) -> None:
    """Saves `name` as the one `gateway` has this host as now, e.g. after `bridges rename`
    there; left alone if the file has since enrolled elsewhere or left."""
    if name == gateway.name:
        return
    state = load(path)
    if state is not None and state.gateway == gateway:
        save(
            path,
            state.model_copy(
                update={"gateway": gateway.model_copy(update={"name": name})}
            ),
        )


def save(path: Path, state: BaseModel) -> None:
    """Written beside the file and renamed over it, so a crash never leaves half of it."""
    try:
        JsonFile(path, type(state)).write(state)
    except OSError as error:
        raise StateError(f"Can't write {path} ({error.strerror}).") from None
