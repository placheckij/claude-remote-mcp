"""agents.json and state.json read and written by path, for the tests."""

from pathlib import Path

from agent_bridge.saved.models import SavedAgents
from agent_bridge.saved.store import SavedAgentsStore
from agent_bridge.state import HostStateStore, State


def load_agents(path: Path) -> SavedAgents:
    return SavedAgentsStore(path).load()


def save_agents(path: Path, saved: SavedAgents) -> None:
    SavedAgentsStore(path).save(saved)


def load_state(path: Path) -> State | None:
    return HostStateStore(path).load()


def save_state(path: Path, state: State) -> None:
    HostStateStore(path).save(state)
