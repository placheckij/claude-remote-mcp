import os
import sys
from pathlib import Path

import pytest

from agent_bridge import state
from agent_bridge.infra.file_lock import FileLock
from agent_bridge.infra.json_file import JsonFile
from agent_bridge.infra.paths import env_file, state_file
from agent_bridge.state import Gateway, HostStateStore, State, StateError


@pytest.fixture
def defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, set_home) -> Path:
    """No overrides, a home folder of its own, and Windows' folders under it."""
    monkeypatch.delenv("AGENT_BRIDGE_ENV_FILE")
    monkeypatch.delenv("AGENT_BRIDGE_STATE_FILE")
    set_home(tmp_path)
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    return tmp_path


@pytest.mark.parametrize(
    ("platform", "settings", "state_path"),
    [
        (
            "darwin",
            "Library/Application Support/agent-bridge/env",
            "Library/Application Support/agent-bridge/state.json",
        ),
        ("linux", ".config/agent-bridge/env", ".local/state/agent-bridge/state.json"),
        ("win32", "Roaming/agent-bridge/env", "Local/agent-bridge/state.json"),
    ],
)
def test_default_paths_per_platform(
    defaults: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    settings: str,
    state_path: str,
) -> None:
    monkeypatch.setattr(sys, "platform", platform)

    assert env_file() == defaults / settings
    assert state_file() == defaults / state_path


def test_windows_folders_without_their_variables(
    defaults: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("APPDATA")
    monkeypatch.delenv("LOCALAPPDATA")

    assert env_file() == defaults / "AppData" / "Roaming" / "agent-bridge" / "env"
    assert (
        state_file() == defaults / "AppData" / "Local" / "agent-bridge" / "state.json"
    )


def test_overrides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_ENV_FILE", str(tmp_path / "my-env"))
    monkeypatch.setenv("AGENT_BRIDGE_STATE_FILE", str(tmp_path / "my-state.json"))

    assert (env_file(), state_file()) == (
        tmp_path / "my-env",
        tmp_path / "my-state.json",
    )


def test_state_is_made_once_with_a_bridge_id(tmp_path: Path) -> None:
    path = tmp_path / "folder" / "state.json"
    first = HostStateStore(path).load_or_create()

    assert len(first.bridge_id) == 32
    assert HostStateStore(path).load_or_create() == first
    assert HostStateStore(path).load() == first


@pytest.mark.skipif(
    os.name != "posix", reason="Windows keeps the file private by its folder"
)
def test_state_is_readable_only_by_the_user(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    # A leftover temporary file with a looser mode doesn't pass it on.
    (tmp_path / "state.json.tmp").write_text("x")
    (tmp_path / "state.json.tmp").chmod(0o644)

    HostStateStore(path).save(State(bridge_id="1" * 32))

    assert path.stat().st_mode & 0o777 == 0o600
    assert not (tmp_path / "state.json.tmp").exists()


def test_a_failed_write_keeps_the_old_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.json"
    HostStateStore(path).save(State(bridge_id="1" * 32))

    def fail(*args) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(StateError, match="No space left"):
        HostStateStore(path).save(
            State(
                bridge_id="1" * 32,
                gateway=Gateway(url="http://g", gateway_id="g", name="mac"),
            ),
        )

    assert HostStateStore(path).load() == State(bridge_id="1" * 32)
    assert not (tmp_path / "state.json.tmp").exists()


def test_unreadable_state_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text("{not json")

    with pytest.raises(StateError, match="isn't agent-bridge state"):
        HostStateStore(path).load_or_create()


def test_host_state_store_rename_leaves_another_gateways_file(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    store = HostStateStore(path)
    enrolled = Gateway(url="http://g", gateway_id="g", name="mac")
    elsewhere = Gateway(url="http://other", gateway_id="o", name="mac")
    store.save(State(bridge_id="1" * 32, gateway=elsewhere))
    before = path.read_bytes()

    store.rename(enrolled, "studio")
    assert path.read_bytes() == before

    store.save(State(bridge_id="1" * 32, gateway=enrolled))
    store.rename(enrolled, "studio")
    state = store.load()
    assert state is not None and state.gateway is not None
    assert state.gateway.name == "studio"


def test_rename_leaves_a_re_enrollment_with_the_same_gateway(tmp_path: Path) -> None:
    store = HostStateStore(tmp_path / "state.json")
    read = Gateway(url="http://g", gateway_id="g", name="mac", enrollment="a")
    since = State(
        bridge_id="1" * 32, gateway=read.model_copy(update={"enrollment": "b"})
    )
    store.save(since)

    store.rename(read, "studio")

    assert store.load() == since


def test_rename_reads_and_writes_under_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.json"
    store = HostStateStore(path)
    gateway = Gateway(url="http://g", gateway_id="g", name="mac")
    store.save(State(bridge_id="1" * 32, gateway=gateway))
    held: list[bool] = []
    real_load, real_write = JsonFile.read, JsonFile.write

    def is_held() -> bool:
        try:
            with FileLock(path, wait_s=0):
                return False
        except TimeoutError:
            return True

    def load(self: JsonFile) -> object:
        held.append(is_held())
        return real_load(self)

    def write(self: JsonFile, value: State) -> None:
        held.append(is_held())
        real_write(self, value)

    monkeypatch.setattr(JsonFile, "read", load)
    monkeypatch.setattr(JsonFile, "write", write)
    store.rename(gateway, "studio")

    assert held == [True, True]
    assert not is_held()


def test_save_waits_for_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.json"
    monkeypatch.setattr(state, "LOCK_WAIT_S", 0)

    with (
        FileLock(path),
        pytest.raises(StateError, match="held by another process"),
    ):
        HostStateStore(path).save(State(bridge_id="1" * 32))
    assert not path.exists()


def test_state_is_created_under_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.json"
    monkeypatch.setattr(state, "LOCK_WAIT_S", 0)

    with (
        FileLock(path),
        pytest.raises(StateError, match="held by another process"),
    ):
        HostStateStore(path).load_or_create()


def test_load_waits_for_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A reader holding the file open makes a locked writer's rename fail on Windows.
    path = tmp_path / "state.json"
    HostStateStore(path).save(State(bridge_id="1" * 32))
    monkeypatch.setattr(state, "LOCK_WAIT_S", 0)

    with (
        FileLock(path),
        pytest.raises(StateError, match=r"Can't read .*held by another process"),
    ):
        HostStateStore(path).load()


def test_load_without_a_state_folder_makes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "missing" / "state.json"

    assert HostStateStore(path).load() is None
    assert not path.parent.exists()


def test_load_without_a_state_file_makes_nothing(tmp_path: Path) -> None:
    assert HostStateStore(tmp_path / "state.json").load() is None
    assert list(tmp_path.iterdir()) == []


def test_load_or_create_keeps_an_existing_state(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    existing = State(bridge_id="2" * 32)
    HostStateStore(path).save(existing)

    assert HostStateStore(path).load_or_create() == existing


def test_a_lock_that_cant_be_made_is_a_state_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object) -> int:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(os, "open", refuse)

    with pytest.raises(StateError, match="Permission denied"):
        HostStateStore(tmp_path / "state.json").save(State(bridge_id="1" * 32))


@pytest.mark.parametrize("enrollment", ["a", None])
def test_leave_clears_the_gateway_it_left(
    tmp_path: Path, enrollment: str | None
) -> None:
    store = HostStateStore(tmp_path / "state.json")
    gateway = Gateway(url="http://g", gateway_id="g", name="mac", enrollment=enrollment)
    # Renamed by the running bridge since it was read.
    store.save(
        State(bridge_id="1" * 32, gateway=gateway.model_copy(update={"name": "studio"}))
    )

    store.leave(gateway)

    assert store.load() == State(bridge_id="1" * 32)


def test_leave_keeps_a_gateway_enrolled_with_since(tmp_path: Path) -> None:
    store = HostStateStore(tmp_path / "state.json")
    since = State(
        bridge_id="1" * 32,
        gateway=Gateway(url="http://other", gateway_id="o", name="mac"),
    )
    store.save(since)

    store.leave(Gateway(url="http://g", gateway_id="g", name="mac"))

    assert store.load() == since


def test_leave_keeps_a_re_enrollment_with_the_same_gateway(tmp_path: Path) -> None:
    store = HostStateStore(tmp_path / "state.json")
    left = Gateway(url="http://g", gateway_id="g", name="mac", enrollment="a")
    since = State(
        bridge_id="1" * 32, gateway=left.model_copy(update={"enrollment": "b"})
    )
    store.save(since)

    store.leave(left)

    assert store.load() == since


def test_leave_keeps_a_re_enrollment_over_a_file_from_before_enrollment_ids(
    tmp_path: Path,
) -> None:
    store = HostStateStore(tmp_path / "state.json")
    left = Gateway(url="http://g", gateway_id="g", name="mac")
    since = State(
        bridge_id="1" * 32, gateway=left.model_copy(update={"enrollment": "b"})
    )
    store.save(since)

    store.leave(left)

    assert store.load() == since


def test_join_keeps_what_was_written_during_the_gateway_call(tmp_path: Path) -> None:
    store = HostStateStore(tmp_path / "state.json")
    enrolled = store.load_or_create()
    since = State(
        version=2,
        bridge_id=enrolled.bridge_id,
        gateway=Gateway(url="http://other", gateway_id="o", name="mac"),
    )
    store.save(since)
    gateway = Gateway(url="http://g", gateway_id="g", name="mac")

    store.join(enrolled, gateway)

    assert store.load() == since.model_copy(update={"gateway": gateway})


def test_join_writes_the_enrolled_state_if_the_file_is_gone(tmp_path: Path) -> None:
    store = HostStateStore(tmp_path / "state.json")
    enrolled = State(bridge_id="1" * 32)
    gateway = Gateway(url="http://g", gateway_id="g", name="mac")

    store.join(enrolled, gateway)

    assert store.load() == State(bridge_id="1" * 32, gateway=gateway)


def test_join_refuses_a_file_with_another_bridge_id(tmp_path: Path) -> None:
    store = HostStateStore(tmp_path / "state.json")
    store.save(State(bridge_id="2" * 32))

    with pytest.raises(StateError, match="another bridge_id"):
        store.join(
            State(bridge_id="1" * 32),
            Gateway(url="http://g", gateway_id="g", name="mac"),
        )

    assert store.load() == State(bridge_id="2" * 32)
