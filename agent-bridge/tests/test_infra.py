import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pydantic import BaseModel

from agent_bridge.infra import atomic, platform, process
from agent_bridge.infra.atomic import (
    CLAUDE_SETTINGS,
    PRIVATE,
    WritePolicy,
    remove_with_leftovers,
    write_atomic,
)
from agent_bridge.infra.file_lock import FileLock
from agent_bridge.infra.json_file import InvalidFile, JsonFile
from agent_bridge.infra.platform import Os

posix_only = pytest.mark.skipif(
    os.name != "posix", reason="Windows keeps a file private by its folder"
)


class Item(BaseModel):
    name: str
    count: int = 0


@posix_only
def test_private_write_is_0600_in_a_0700_folder_and_replaces_a_loose_leftover(
    tmp_path: Path,
) -> None:
    path = tmp_path / "new" / "state.json"
    # A leftover temporary file with a looser mode doesn't pass it on.
    (tmp_path / "new").mkdir()
    (tmp_path / "new" / "state.json.tmp").write_text("x")
    (tmp_path / "new" / "state.json.tmp").chmod(0o644)

    write_atomic(path, b"data", PRIVATE)

    assert path.read_bytes() == b"data"
    assert path.stat().st_mode & 0o777 == 0o600
    assert not (tmp_path / "new" / "state.json.tmp").exists()

    fresh = tmp_path / "made" / "deeper" / "file"
    write_atomic(fresh, b"x")
    assert fresh.parent.stat().st_mode & 0o777 == 0o700


@posix_only
def test_keep_mode_keeps_an_existing_files_mode(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("old")
    path.chmod(0o644)

    write_atomic(path, b"new", CLAUDE_SETTINGS)

    assert path.read_bytes() == b"new"
    assert path.stat().st_mode & 0o777 == 0o644

    created = tmp_path / "created.json"
    write_atomic(created, b"new", CLAUDE_SETTINGS)
    assert created.stat().st_mode & 0o777 == 0o600


def test_unique_temp_leaves_a_name_tmp_file_alone(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    (tmp_path / "settings.json.tmp").write_text("someone else's")

    write_atomic(path, b"mine", WritePolicy(unique_temp=True))

    assert path.read_bytes() == b"mine"
    assert (tmp_path / "settings.json.tmp").read_text() == "someone else's"
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "settings.json",
        "settings.json.tmp",
    ]


@pytest.mark.parametrize("policy", [PRIVATE, CLAUDE_SETTINGS])
def test_failed_replace_keeps_the_old_file_and_no_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: WritePolicy
) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(b"old")

    def fail(*args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(atomic.os, "replace", fail)
    with pytest.raises(OSError, match="No space left"):
        write_atomic(path, b"new", policy)

    assert path.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["settings.json"]


def test_json_file_writes_the_bytes_text_mode_wrote(tmp_path: Path) -> None:
    item = Item(name="café\nbar", count=2)
    expected = tmp_path / "expected.json"
    # What state.save wrote before: text mode, so CRLF on Windows.
    with open(expected, "w", encoding="utf-8") as file:
        file.write(item.model_dump_json(indent=2))
    path = tmp_path / "item.json"

    file_ = JsonFile(path, Item)
    file_.write(item)

    assert path.read_bytes() == expected.read_bytes()
    assert file_.read() == item
    if sys.platform == "win32":
        assert b"\r\n" in path.read_bytes()


def test_json_file_reads_nothing_from_a_missing_file(tmp_path: Path) -> None:
    assert JsonFile(tmp_path / "none.json", Item).read() is None


def test_json_file_lets_a_read_error_through(tmp_path: Path) -> None:
    folder = tmp_path / "a-folder"
    folder.mkdir()

    with pytest.raises((IsADirectoryError, PermissionError)):
        JsonFile(folder, Item).read()


def test_invalid_file_names_locations_not_values(tmp_path: Path) -> None:
    path = tmp_path / "item.json"
    path.write_text('{"name": "s3cr3t-value", "count": "also-secret"}')

    with pytest.raises(InvalidFile) as caught:
        JsonFile(path, Item).read()

    assert caught.value.path == path
    assert caught.value.locations == ["count"]
    assert "count" in str(caught.value)
    assert "secret" not in str(caught.value)

    path.write_text("not json at all")
    with pytest.raises(InvalidFile) as caught:
        JsonFile(path, Item).read()
    assert "not json" not in str(caught.value)


def test_json_file_remove_leaves_only_the_locks(tmp_path: Path) -> None:
    path = tmp_path / "item.json"
    JsonFile(path, Item).write(Item(name="a"))
    for name in ("item.json.tmp", "item.json.oslock", "item.json.lock"):
        (tmp_path / name).write_text("")

    JsonFile(path, Item).remove()

    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "item.json.lock",
        "item.json.oslock",
    ]


def test_remove_returns_what_it_couldnt_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "agents.json"
    for name in (
        "agents.json",
        "agents.json.tmp",
        "agents.json.oslock",
        "agents.json.lock",
    ):
        (tmp_path / name).write_text("x")
    held = tmp_path / "agents.json.tmp"
    unlink = Path.unlink

    def guarded(self: Path, missing_ok: bool = False) -> None:
        if self == held:
            raise PermissionError(13, "Permission denied")
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", guarded)

    failures = remove_with_leftovers(path)

    assert [(file, type(error)) for file, error in failures] == [
        (held, PermissionError)
    ]
    assert [p.name for p in tmp_path.iterdir()] == ["agents.json.tmp"]
    assert remove_with_leftovers(tmp_path / "never-there") == []


HOLD_LOCK = """
import sys, time
from pathlib import Path
from agent_bridge.infra.file_lock import FileLock
with FileLock(Path(sys.argv[1])):
    print("held", flush=True)
    time.sleep(60)
"""


def test_a_live_holder_keeps_the_lock_however_old_until_it_dies(
    tmp_path: Path,
) -> None:
    path = tmp_path / "agents.json"
    lock = tmp_path / "agents.json.oslock"
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLD_LOCK, str(path)], stdout=subprocess.PIPE, text=True
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline() == "held\n"
        old = time.time() - 3600
        os.utime(lock, (old, old))
        # Past its takeover age, so only the OS lock keeps the holder's.
        os.utime(tmp_path / "agents.json.lock", (old, old))

        started = time.monotonic()
        with (
            pytest.raises(
                TimeoutError, match=f"{lock.name} is held by another process"
            ),
            FileLock(path, wait_s=0.2, retry_s=0.05),
        ):
            pass
        assert time.monotonic() - started >= 0.2
    finally:
        holder.kill()
        holder.wait()
        if holder.stdout is not None:
            holder.stdout.close()

    # Windows may release a dead process's lock a moment after it has exited.
    with FileLock(path, wait_s=2):
        pass


def test_a_lock_file_with_no_holder_is_taken_at_once(tmp_path: Path) -> None:
    path = tmp_path / "agents.json"
    (tmp_path / "agents.json.oslock").write_text("")

    with FileLock(path, wait_s=0):
        pass


def test_the_previous_versions_lock_is_taken_too_until_313(tmp_path: Path) -> None:
    path = tmp_path / "agents.json"
    old_lock = tmp_path / "agents.json.lock"
    with FileLock(path):
        assert old_lock.exists()
    assert not old_lock.exists()
    assert (tmp_path / "agents.json.oslock").exists()


def test_a_previous_version_holder_shuts_out_until_its_lock_is_stale(
    tmp_path: Path,
) -> None:
    path = tmp_path / "agents.json"
    old_lock = tmp_path / "agents.json.lock"
    old_lock.write_text("")

    with (
        pytest.raises(TimeoutError, match=r"agents\.json\.lock is held"),
        FileLock(path, wait_s=0.1, retry_s=0.05),
    ):
        pass
    # Once stale it's taken over; that it's taken at once shows the failed try let go of
    # the OS lock.
    old = time.time() - 60
    os.utime(old_lock, (old, old))
    with FileLock(path, wait_s=0):
        pass


def test_a_held_lock_shuts_out_another_in_the_same_process(tmp_path: Path) -> None:
    path = tmp_path / "agents.json"
    with FileLock(path), pytest.raises(TimeoutError), FileLock(path, wait_s=0):
        pass


def test_lock_is_released_when_the_body_fails(tmp_path: Path) -> None:
    path = tmp_path / "made" / "file"
    with pytest.raises(RuntimeError, match="boom"), FileLock(path):
        raise RuntimeError("boom")
    with FileLock(path, wait_s=0):
        pass


@pytest.mark.parametrize(
    ("sys_platform", "expected"),
    [
        ("darwin", Os.MACOS),
        ("linux", Os.LINUX),
        ("win32", Os.WINDOWS),
        ("freebsd14", None),
    ],
)
def test_current_follows_sys_platform(
    monkeypatch: pytest.MonkeyPatch, sys_platform: str, expected: Os | None
) -> None:
    monkeypatch.setattr(sys, "platform", sys_platform)

    assert platform.current() is expected


def test_platform_name_and_short_path_off_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert platform.platform_name() == "windows"
    monkeypatch.setattr(sys, "platform", "freebsd14")
    assert platform.platform_name() == "freebsd14"
    assert platform.short_path("/a/b") == "/a/b"


def test_bridge_env_case_rule() -> None:
    environ = {
        "AGENT_BRIDGE_TOKEN": "t",
        "agent_bridge_port": "1",
        "PATH": "/bin",
        "AGENT_BRIDGEX": "kept",
    }

    assert process.bridge_env(environ, ignore_case=False) == {
        "agent_bridge_port": "1",
        "PATH": "/bin",
        "AGENT_BRIDGEX": "kept",
    }
    assert process.bridge_env(environ, ignore_case=True) == {
        "PATH": "/bin",
        "AGENT_BRIDGEX": "kept",
    }
    assert process.is_bridge_setting("agent_bridge_x", ignore_case=True)
    assert not process.is_bridge_setting("agent_bridge_x", ignore_case=False)


def test_bridge_env_defaults_to_this_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_TOKEN", "t")
    monkeypatch.setenv("AB_KEPT", "1")

    environment = process.bridge_env(ignore_case=False)

    assert "AGENT_BRIDGE_TOKEN" not in environment
    assert environment["AB_KEPT"] == "1"


def test_run_forwards_only_the_options_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, object]] = []

    def fake(argv: list[str], **options: object) -> subprocess.CompletedProcess:
        seen.append(options)
        stdout = "café" if options.get("text") else "café".encode("cp1250")
        return subprocess.CompletedProcess(argv, 3, stdout, b"")

    monkeypatch.setattr(process.subprocess, "run", fake)

    assert process.run(["x"]) == process.Completed(3, "café")
    assert seen.pop() == {"capture_output": True, "text": True}

    done = process.run(
        ["x"],
        encoding="cp1250",
        errors="replace",
        timeout=5,
        env={"A": "1"},
        cwd="/",
        no_window=True,
    )
    assert done == process.Completed(3, "café")
    assert seen.pop() == {
        "capture_output": True,
        "timeout": 5,
        "env": {"A": "1"},
        "cwd": "/",
        "creationflags": platform.NO_WINDOW,
    }


def test_run_raises_what_subprocess_raises() -> None:
    with pytest.raises(FileNotFoundError):
        process.run(["/no/such/program-agent-bridge"])


@pytest.mark.parametrize(
    ("sys_platform", "expected"),
    [
        ("darwin", Os.MACOS),
        ("linux", Os.LINUX),
        ("linux2", Os.LINUX),
        ("win32", Os.WINDOWS),
        ("cygwin", None),
        ("freebsd14", None),
    ],
)
def test_os_of_names_the_three(sys_platform: str, expected: Os | None) -> None:
    assert platform.os_of(sys_platform) is expected


def test_exit_code_drops_the_output_undecoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[object, dict[str, object]]] = []

    def fake(argv: list[str], **options: object) -> subprocess.CompletedProcess:
        seen.append((argv, options))
        # Not UTF-8, and never decoded.
        return subprocess.CompletedProcess(argv, 5, b"\xff\xfe", b"\xff")

    monkeypatch.setattr(process.subprocess, "run", fake)

    assert process.exit_code(["launchctl", "bootout", "gui/501/x"]) == 5
    assert process.exit_code(["schtasks"], no_window=True) == 5
    assert seen == [
        (["launchctl", "bootout", "gui/501/x"], {"capture_output": True}),
        (["schtasks"], {"capture_output": True, "creationflags": platform.NO_WINDOW}),
    ]


def test_exit_code_raises_what_subprocess_raises() -> None:
    with pytest.raises(FileNotFoundError):
        process.exit_code(["/no/such/program-agent-bridge"])


def test_run_reads_no_input_and_stderr_only_when_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, object]] = []

    class Result:
        """A stand-in with no stderr: read only when asked."""

        returncode = 0
        stdout = b"out\r\n"

    def fake(argv: list[str], **options: object) -> object:
        seen.append(options)
        result = Result()
        if options.get("text"):
            result.stdout = "out\n"  # type: ignore[assignment]
        if "with_stderr" in argv:
            result.stderr = "err\n" if options.get("text") else "é\r".encode()  # type: ignore[attr-defined]
        return result

    monkeypatch.setattr(process.subprocess, "run", fake)

    assert process.run(["x"]) == process.Completed(0, "out\n", "")
    assert process.run(["x"], no_input=True) == process.Completed(0, "out\n")
    assert seen.pop() == {
        "capture_output": True,
        "stdin": subprocess.DEVNULL,
        "text": True,
    }
    assert process.run(["with_stderr"], with_stderr=True) == process.Completed(
        0, "out\n", "err\n"
    )
    # Decoded as given, without newline translation.
    assert process.run(
        ["with_stderr"], encoding="utf-8", with_stderr=True
    ) == process.Completed(0, "out\r\n", "é\r")


def test_errors_apply_without_an_encoding(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, object]] = []

    def fake(argv: list[str], **options: object) -> subprocess.CompletedProcess:
        seen.append(options)
        return subprocess.CompletedProcess(argv, 0, "x", "")

    monkeypatch.setattr(process.subprocess, "run", fake)

    process.run(["x"], errors="replace")
    process.run(["x"])

    assert seen == [
        {"capture_output": True, "text": True, "errors": "replace"},
        {"capture_output": True, "text": True},
    ]


def test_relay_imports_only_the_standard_library() -> None:
    code = (
        "import sys\n"
        "import agent_bridge.context\n"
        "bad = [m for m in ('pydantic', 'fastapi', 'psutil', 'httpx') if m in sys.modules]\n"
        "assert not bad, bad\n"
    )

    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_screen_imports_no_api_schema() -> None:
    code = (
        "import sys\n"
        "import agent_bridge.screen\n"
        "assert 'agent_bridge.api.schemas' not in sys.modules\n"
    )

    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_relay_entry_point_is_unchanged() -> None:
    import tomllib

    pyproject = Path(__file__).parents[1] / "pyproject.toml"
    scripts = tomllib.loads(pyproject.read_text())["project"]["scripts"]

    assert scripts["agent-bridge-statusline"] == "agent_bridge.context:main"

    from agent_bridge.context import main, relay

    assert main is relay.main


def test_paths_defaults_ignore_the_overrides_and_from_environment_applies_them(
    tmp_path: Path,
) -> None:
    from agent_bridge.infra.paths import Paths

    environ = {
        "AGENT_BRIDGE_ENV_FILE": str(tmp_path / "my-env"),
        "AGENT_BRIDGE_STATE_FILE": str(tmp_path / "sub" / "my-state.json"),
        "LOCALAPPDATA": str(tmp_path / "local"),
    }

    mac = Paths.defaults(Os.MACOS, tmp_path, environ)
    assert mac.env_file == tmp_path / "Library/Application Support/agent-bridge/env"
    windows = Paths.defaults(Os.WINDOWS, tmp_path, environ)
    assert windows.state_file == tmp_path / "local" / "agent-bridge" / "state.json"
    assert windows.env_file == tmp_path / "AppData/Roaming/agent-bridge/env"
    assert Paths.defaults(None, tmp_path, {}).state_file == (
        tmp_path / ".local/state/agent-bridge/state.json"
    )

    assert mac.claude_config == windows.claude_config == tmp_path / ".claude"

    found = Paths.from_environment(environ)
    assert found.env_file == tmp_path / "my-env"
    assert found.agents_file == tmp_path / "sub" / "agents.json"


def test_an_override_needs_no_home_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_bridge.infra import paths

    def no_home() -> Path:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "home", staticmethod(no_home))
    monkeypatch.setenv("AGENT_BRIDGE_ENV_FILE", "/o/env")
    monkeypatch.setenv("AGENT_BRIDGE_STATE_FILE", "/o/state.json")
    monkeypatch.setenv("HERDR_CONFIG_PATH", "/o/herdr.toml")

    assert paths.env_file() == Path("/o/env")
    assert paths.state_file() == Path("/o/state.json")
    assert list(paths.herdr_configs()) == [Path("/o/herdr.toml")]

    monkeypatch.delenv("HERDR_CONFIG_PATH")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", "/o/roaming")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert list(paths.herdr_configs()) == [Path("/o/roaming/herdr/config.toml")]
    monkeypatch.delenv("AGENT_BRIDGE_ENV_FILE")
    assert paths.env_file() == Path("/o/roaming/agent-bridge/env")
