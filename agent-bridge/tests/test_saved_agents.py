import contextlib
import os
import sys
import time
from pathlib import Path

import psutil
import pytest

from agent_bridge.herdr import Herdr, HerdrError
from agent_bridge.infra.paths import Paths, state_file
from agent_bridge.saved import snapshot as snapshots
from agent_bridge.saved.models import SavedAgent, SavedAgents, merge
from agent_bridge.saved.store import SavedAgentsStore
from agent_bridge.state import StateError
from fakes import FakeRunner, err, ok

UUID = "11111111-2222-3333-4444-555555555555"
OTHER = "99999999-2222-3333-4444-555555555555"


def entry(terminal_id: str = "t1", misses: int = 0, **fields) -> SavedAgent:
    values = {
        "name": "webapp",
        "cwd": "/work/webapp",
        "config_dir": None,
        "args": [],
        "session_id": None,
        "pane_id": "w1:p1",
        "terminal_id": terminal_id,
        "misses": misses,
        **fields,
    }
    return SavedAgent(**values)


def herdr_with(
    agents: list[dict], argv: list[str] | None = None, pid: int = os.getpid()
) -> Herdr:
    process = {
        "pid": pid,
        "name": "claude",
        "argv0": "claude",
        "argv": argv or ["claude"],
        "cwd": "/x",
    }
    node = {
        "pid": pid + 1,
        "name": "node",
        "argv0": "node",
        "argv": ["node", "mcp.js"],
        "cwd": "/x",
    }
    info = {"foreground_process_group_id": pid, "foreground_processes": [node, process]}
    return Herdr(
        runner=FakeRunner(
            {
                ("agent", "list"): ok({"agents": agents}),
                ("pane", "process-info"): ok({"process_info": info}),
            }
        )
    )


def claude_agent(session: dict | None = None) -> dict:
    agent = {
        "agent": "claude",
        "name": "webapp",
        "pane_id": "w1:p1",
        "terminal_id": "t1",
        "cwd": "/work/webapp",
        "foreground_cwd": "/work/webapp/sub",
        "workspace_id": "w1",
    }
    if session is not None:
        agent["agent_session"] = session
    return agent


@pytest.mark.asyncio
async def test_snapshot_reads_name_cwd_account_args_and_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        psutil.Process, "environ", lambda self: {"CLAUDE_CONFIG_DIR": "/cfg"}
    )
    argv = [
        "claude",
        "--permission-mode",
        "auto",
        "--remote-control",
        "webapp",
        "--session-id",
        UUID,
    ]
    herdr = herdr_with([claude_agent()], argv)

    [saved] = await snapshots.snapshot(herdr)

    assert saved.args == ["--permission-mode", "auto", "--remote-control", "webapp"]
    assert saved.session_id == UUID
    assert saved.config_dir == "/cfg"
    assert not saved.config_dir_unknown
    assert (saved.name, saved.cwd, saved.pane_id, saved.terminal_id) == (
        "webapp",
        "/work/webapp",
        "w1:p1",
        "t1",
    )

    session = {
        "agent": "claude",
        "kind": "id",
        "source": "herdr:claude",
        "value": OTHER,
    }
    [saved] = await snapshots.snapshot(herdr_with([claude_agent(session)], argv))
    assert saved.session_id == OTHER


@pytest.mark.asyncio
async def test_snapshot_skips_non_claude_agents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(psutil.Process, "environ", lambda self: {})
    other = {**claude_agent(), "agent": "codex"}
    assert await snapshots.snapshot(herdr_with([other])) == []


@pytest.mark.asyncio
async def test_snapshot_unreadable_environ_marks_config_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def denied(self):
        raise psutil.AccessDenied(self.pid)

    monkeypatch.setattr(psutil.Process, "environ", denied)
    [saved] = await snapshots.snapshot(
        herdr_with([claude_agent()], ["claude", "--model", "opus"])
    )
    assert saved.config_dir is None
    assert saved.config_dir_unknown
    assert saved.args == ["--model", "opus"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failed",
    [
        err("pane_not_found"),
        # Malformed answers: not JSON, or a list where herdr gives an object.
        (0, "not json", ""),
        ok({"process_info": [{"name": "claude", "pid": 7}]}),
    ],
)
async def test_snapshot_skips_a_pane_whose_process_info_fails(
    monkeypatch: pytest.MonkeyPatch, failed: tuple[int, str, str]
) -> None:
    monkeypatch.setattr(psutil.Process, "environ", lambda self: {})
    second = {**claude_agent(), "pane_id": "w2:p1", "terminal_id": "t2"}
    infos = [
        failed,
        ok(
            {
                "process_info": {
                    "foreground_process_group_id": 7,
                    "foreground_processes": [
                        {
                            "pid": 7,
                            "name": "claude",
                            "argv0": "claude",
                            "argv": ["claude"],
                        }
                    ],
                }
            }
        ),
    ]
    herdr = Herdr(
        runner=FakeRunner(
            {
                ("agent", "list"): ok({"agents": [claude_agent(), second]}),
                ("pane", "process-info"): infos,
            }
        )
    )
    assert [saved.terminal_id for saved in await snapshots.snapshot(herdr)] == ["t2"]


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["cwd", "terminal_id"])
async def test_snapshot_skips_an_agent_without_cwd_or_terminal(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    monkeypatch.setattr(psutil.Process, "environ", lambda self: {})
    lacking = {key: value for key, value in claude_agent().items() if key != missing}
    nulled = {**claude_agent(), "pane_id": "w2:p1", missing: None}
    second = {**claude_agent(), "pane_id": "w3:p1", "terminal_id": "t3"}
    snapshot = await snapshots.snapshot(herdr_with([lacking, nulled, second]))
    assert [saved.terminal_id for saved in snapshot] == ["t3"]


@pytest.mark.asyncio
async def test_snapshot_lets_a_failing_agent_list_propagate() -> None:
    herdr = Herdr(runner=FakeRunner({("agent", "list"): err("server_down")}))
    with pytest.raises(HerdrError):
        await snapshots.snapshot(herdr)


def test_merge_new_entry_and_seen_resets_misses() -> None:
    merged = merge(
        [entry("t1", misses=1)], [entry("t1", name="renamed"), entry("t2")], False
    )
    assert {saved.terminal_id: (saved.name, saved.misses) for saved in merged} == {
        "t1": ("renamed", 0),
        "t2": ("webapp", 0),
    }


def test_a_seen_agent_whose_account_couldnt_be_read_keeps_the_saved_account() -> None:
    # Its environment couldn't be read this time; a restore would otherwise guess the
    # folder's account, and may not find its conversation there.
    saved = entry("t1", config_dir="/cfg")
    seen = entry("t1", name="renamed", config_dir=None, config_dir_unknown=True)
    [merged] = merge([saved], [seen], False)
    assert (merged.name, merged.config_dir, merged.config_dir_unknown) == (
        "renamed",
        "/cfg",
        False,
    )
    # Unknown before too, it stays unknown.
    [merged] = merge([entry("t1", config_dir_unknown=True)], [seen], False)
    assert merged.config_dir_unknown is True


def test_one_miss_keeps_entry() -> None:
    [kept] = merge([entry("t1")], [], False)
    assert kept.misses == 1


def test_two_misses_drop_entry() -> None:
    assert merge([entry("t1", misses=1)], [], False) == []


def test_restart_keeps_misses() -> None:
    [kept] = merge([entry("t1", misses=1)], [], True)
    assert kept.misses == 1


def test_a_failed_restore_entry_is_kept_unchanged_however_often_it_is_missed() -> None:
    failed = entry("t1", misses=1, restore_failed=True)
    assert merge([failed], [], False) == [failed]
    assert merge([failed], [], True) == [failed]


def test_a_failed_restore_entry_that_is_seen_is_replaced_by_what_is_seen() -> None:
    [merged] = merge([entry("t1", restore_failed=True)], [entry("t1")], False)
    assert merged.restore_failed is False


@pytest.mark.parametrize(
    "content",
    [b"{", b"", b'{"version": 99, "agents": [{"unknown": 1}], "extra": true}'],
)
def test_corrupt_file_reads_as_empty(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, content: bytes
) -> None:
    path = tmp_path / "agents.json"
    path.write_bytes(content)
    assert SavedAgentsStore(path).load() == SavedAgents()
    assert len(caplog.records) == 1


def newer_file(path: Path) -> bytes:
    """A file a newer agent-bridge wrote: valid agents, a higher version."""
    content = (
        SavedAgents(agents=[entry("t1")])
        .model_copy(update={"version": 2})
        .model_dump_json()
        .encode()
    )
    path.write_bytes(content)
    return content


def test_a_newer_agent_bridges_file_reads_as_empty(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "agents.json"
    newer_file(path)
    assert SavedAgentsStore(path).load() == SavedAgents()
    assert "newer agent-bridge" in caplog.text


def test_writers_never_overwrite_a_newer_agent_bridges_file(tmp_path: Path) -> None:
    # A downgrade must not wipe what the newer version saved.
    path = tmp_path / "agents.json"
    content = newer_file(path)
    with pytest.raises(StateError):
        SavedAgentsStore(path).forget("t1")
    assert path.read_bytes() == content


def test_writers_never_overwrite_a_file_they_couldnt_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "agents.json"
    SavedAgentsStore(path).save(SavedAgents(agents=[entry("t1"), entry("t2")]))
    content = path.read_bytes()
    real_read = Path.read_bytes

    def denied(self: Path) -> bytes:
        if self == path:
            raise PermissionError(13, "Permission denied")
        return real_read(self)

    monkeypatch.setattr(Path, "read_bytes", denied)
    with pytest.raises(StateError):
        SavedAgentsStore(path).forget("t1")
    monkeypatch.undo()
    assert path.read_bytes() == content


def test_writers_replace_a_corrupt_file(tmp_path: Path) -> None:
    # Nothing in it can be restored, so writing over it is how it recovers.
    path = tmp_path / "agents.json"
    path.write_bytes(b"{")
    SavedAgentsStore(path).forget("t1")
    assert SavedAgentsStore(path).load() == SavedAgents()


def test_missing_file_reads_as_empty_without_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert SavedAgentsStore(tmp_path / "agents.json").load() == SavedAgents()
    assert not caplog.records


def test_unknown_fields_in_a_version_1_file_are_ignored(tmp_path: Path) -> None:
    path = tmp_path / "agents.json"
    path.write_text('{"version": 1, "future": 1, "agents": []}')
    assert SavedAgentsStore(path).load() == SavedAgents()


def test_save_and_load_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "agents.json"
    saved = SavedAgents(agents=[entry("t1", misses=1)])
    SavedAgentsStore(path).save(saved)
    assert SavedAgentsStore(path).load() == saved


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_save_is_private(tmp_path: Path) -> None:
    path = tmp_path / "agents.json"
    SavedAgentsStore(path).save(SavedAgents())
    assert path.stat().st_mode & 0o777 == 0o600


def test_agents_file_is_beside_state_file() -> None:
    assert Paths.from_environment().agents_file.name == "agents.json"
    assert Paths.from_environment().agents_file.parent == state_file().parent


def test_lock_is_removed_on_exit(tmp_path: Path) -> None:
    path = tmp_path / "agents.json"
    with SavedAgentsStore(path).locked():
        assert path.with_name("agents.json.lock").exists()
    assert not path.with_name("agents.json.lock").exists()


def test_stale_lock_is_taken_over(tmp_path: Path) -> None:
    path = tmp_path / "agents.json"
    lock = path.with_name("agents.json.lock")
    lock.touch()
    old = time.time() - 60
    os.utime(lock, (old, old))
    with SavedAgentsStore(path).locked():
        pass
    assert not lock.exists()


def test_forget_removes_by_terminal_id(tmp_path: Path) -> None:
    path = tmp_path / "agents.json"
    SavedAgentsStore(path).save(SavedAgents(agents=[entry("t1"), entry("t2")]))
    SavedAgentsStore(path).forget("t1")
    assert [saved.terminal_id for saved in SavedAgentsStore(path).load().agents] == [
        "t2"
    ]


def test_merge_and_write_reads_after_seen_under_the_lock(tmp_path: Path) -> None:
    # What `seen` learns under the lock (e.g. which terminals herdr still has) comes before
    # the file is read, so nothing written meanwhile is lost.
    path = tmp_path / "agents.json"
    store = SavedAgentsStore(path)
    store.save(SavedAgents(agents=[entry("t1")]))
    order: list[str] = []
    real_locked, real_load = store.locked, store.load_for_writing

    @contextlib.contextmanager
    def recording():
        with real_locked():
            order.append("locked")
            yield
        order.append("unlocked")

    def load_for_writing() -> SavedAgents:
        order.append("load")
        return real_load()

    def seen() -> list[SavedAgent]:
        order.append("seen")
        return [entry("t2")]

    def keep(saved: list[SavedAgent], seen: list[SavedAgent]) -> list[SavedAgent]:
        order.append("keep")
        return saved

    store.locked = recording  # type: ignore[method-assign]
    store.load_for_writing = load_for_writing  # type: ignore[method-assign]
    store.merge_and_write(seen, True, keep)
    assert order == ["locked", "seen", "load", "keep", "unlocked"]


def test_merge_and_write_returns_what_it_wrote(tmp_path: Path) -> None:
    path = tmp_path / "agents.json"
    store = SavedAgentsStore(path)
    store.save(SavedAgents(agents=[entry("t1"), entry("t2")]))
    written = store.merge_and_write(lambda: [entry("t3")], False)
    assert [agent.terminal_id for agent in written] == ["t3", "t1", "t2"]
    assert written[1].misses == 1
    assert store.load().agents == written


def test_merge_and_write_gives_keep_the_saved_and_the_seen(tmp_path: Path) -> None:
    store = SavedAgentsStore(tmp_path / "agents.json")
    store.save(SavedAgents(agents=[entry("t1"), entry("t2")]))
    given: list[tuple[list[str], list[str]]] = []

    def keep(saved: list[SavedAgent], seen: list[SavedAgent]) -> list[SavedAgent]:
        given.append(([a.terminal_id for a in saved], [a.terminal_id for a in seen]))
        return [agent for agent in saved if agent.terminal_id != "t1"]

    written = store.merge_and_write(lambda: [entry("t3")], True, keep)
    assert given == [(["t1", "t2"], ["t3"])]
    assert [agent.terminal_id for agent in written] == ["t3", "t2"]


def test_each_read_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "agents.json"
    store = SavedAgentsStore(path)
    store.save(SavedAgents(agents=[entry("t1")]))
    real_read = Path.read_bytes

    def denied(self: Path) -> bytes:
        if self == path:
            raise PermissionError(13, "Permission denied")
        return real_read(self)

    # Unreadable: only load reads it as empty, and says so.
    monkeypatch.setattr(Path, "read_bytes", denied)
    assert store.load() == SavedAgents()
    assert [record.getMessage() for record in caplog.records] == [
        f"Can't read {path} (Permission denied); no agents will be restored from it."
    ]
    with pytest.raises(StateError, match=r"Can't read .*, so it isn't written either"):
        store.load_for_writing()
    with pytest.raises(StateError, match=r"Can't read .*\(Permission denied\)\.$"):
        store.load_strict()
    monkeypatch.undo()

    # Newer: only load_for_writing refuses.
    newer_file(path)
    assert store.load() == SavedAgents()
    assert store.load_strict() == SavedAgents()
    with pytest.raises(StateError, match="newer agent-bridge"):
        store.load_for_writing()

    # Corrupt: all three read it as empty.
    path.write_bytes(b"{")
    assert store.load() == store.load_strict() == store.load_for_writing()
    assert store.load() == SavedAgents()
