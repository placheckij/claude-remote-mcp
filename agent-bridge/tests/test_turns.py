import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_bridge.turns import hook, reader
from agent_bridge.turns.files import turn_file
from agent_bridge.turns.reader import Turn, read_turn

HOOKS = Path(__file__).parent / "hooks"
STOP = (HOOKS / "stop.json").read_bytes()
PROMPT = (HOOKS / "user_prompt_submit.json").read_bytes()
BASH = (HOOKS / "permission_request_bash.json").read_bytes()
ASK = (HOOKS / "permission_request_ask_user_question.json").read_bytes()
SESSION = json.loads(STOP)["session_id"]
REPLY = json.loads(STOP)["last_assistant_message"]
PANE = "w1:p1"


def hook_input(**fields: object) -> bytes:
    return json.dumps({**json.loads(STOP), **fields}).encode()


# --- Recording and reading ------------------------------------------------------------


def test_a_stop_saves_the_reply(tmp_path: Path) -> None:
    hook.record(STOP, tmp_path, PANE, 100.0)
    assert read_turn(SESSION, [tmp_path]) == Turn(state="ended", at=100.0, reply=REPLY)
    saved = json.loads(
        (tmp_path / "agent-bridge" / "turns" / f"{SESSION}.json").read_text()
    )
    assert saved["pane"] == PANE


def test_a_submitted_prompt_replaces_the_reply_with_working(tmp_path: Path) -> None:
    hook.record(STOP, tmp_path, PANE, 100.0)
    hook.record(PROMPT, tmp_path, PANE, 200.0)
    assert read_turn(SESSION, [tmp_path]) == Turn(state="working", at=200.0)


def test_a_stop_without_the_message_has_no_reply(tmp_path: Path) -> None:
    fields = json.loads(STOP)
    del fields["last_assistant_message"]
    hook.record(json.dumps(fields).encode(), tmp_path, PANE, 100.0)
    assert read_turn(SESSION, [tmp_path]) == Turn(state="ended", at=100.0, reply=None)


def test_a_write_refused_for_a_moment_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As on Windows while the bridge has the file open to read it.
    write, refused, slept = hook.atomic.write_atomic, [], []

    def refuse_twice(path: Path, data: bytes, policy: object) -> None:
        if len(refused) < 2:
            refused.append(path)
            raise PermissionError(13, "in use")
        write(path, data, policy)

    monkeypatch.setattr(hook.atomic, "write_atomic", refuse_twice)
    monkeypatch.setattr(hook.time, "sleep", slept.append)

    hook.record(STOP, tmp_path, PANE, 100.0)

    assert read_turn(SESSION, [tmp_path]) == Turn(state="ended", at=100.0, reply=REPLY)
    assert slept == [hook.WRITE_RETRY_S] * 2


def test_a_permission_request_saves_the_tool_its_input_and_folder(
    tmp_path: Path,
) -> None:
    hook.record(BASH, tmp_path, PANE, 100.0)
    assert read_turn(json.loads(BASH)["session_id"], [tmp_path]) == Turn(
        state="blocked",
        at=100.0,
        tool="Bash",
        input={"command": "date"},
        cwd="/home/me/projects/webapp",
    )


def test_a_file_tools_permission_request_saves_only_its_path(tmp_path: Path) -> None:
    write = {
        **json.loads(BASH),
        "session_id": SESSION,
        "tool_name": "Write",
        "tool_input": {"file_path": "/repo/.env", "content": "TOKEN=secret"},
    }
    hook.record(json.dumps(write).encode(), tmp_path, PANE, 100.0)
    turn = read_turn(SESSION, [tmp_path])
    assert turn is not None
    assert turn.input == {"file_path": "/repo/.env"}


def test_another_tools_permission_request_saves_its_whole_input(tmp_path: Path) -> None:
    fetch = {
        **json.loads(BASH),
        "session_id": SESSION,
        "tool_name": "WebFetch",
        "tool_input": {"url": "https://example.com/a", "prompt": "x"},
    }
    hook.record(json.dumps(fetch).encode(), tmp_path, PANE, 100.0)
    turn = read_turn(SESSION, [tmp_path])
    assert turn is not None
    assert turn.input == {"url": "https://example.com/a", "prompt": "x"}


def test_a_question_picker_saves_its_questions(tmp_path: Path) -> None:
    hook.record(ASK, tmp_path, PANE, 100.0)
    turn = read_turn(json.loads(ASK)["session_id"], [tmp_path])
    assert turn is not None
    assert turn.state == "asking"
    assert turn.questions == json.loads(ASK)["tool_input"]["questions"]
    assert turn.tool is None


def test_a_permission_request_replaces_an_ended_turn(tmp_path: Path) -> None:
    hook.record(STOP, tmp_path, PANE, 100.0)
    bash = {**json.loads(BASH), "session_id": SESSION}
    hook.record(json.dumps(bash).encode(), tmp_path, PANE, 200.0)
    turn = read_turn(SESSION, [tmp_path])
    assert turn is not None
    assert (turn.state, turn.reply) == ("blocked", None)


@pytest.mark.parametrize("tool_input", ["text", None, []])
def test_a_permission_request_with_an_input_it_cant_use_still_says_blocked(
    tmp_path: Path, tool_input: object
) -> None:
    bash = {**json.loads(BASH), "session_id": SESSION, "tool_input": tool_input}
    hook.record(json.dumps(bash).encode(), tmp_path, PANE, 100.0)
    turn = read_turn(SESSION, [tmp_path])
    assert turn is not None
    assert (turn.state, turn.input) == ("blocked", None)


def test_a_picker_without_a_list_of_questions_has_none(tmp_path: Path) -> None:
    ask = {**json.loads(ASK), "session_id": SESSION, "tool_input": {"questions": "x"}}
    hook.record(json.dumps(ask).encode(), tmp_path, PANE, 100.0)
    turn = read_turn(SESSION, [tmp_path])
    assert turn is not None
    assert (turn.state, turn.questions) == ("asking", None)


@pytest.mark.parametrize(
    "saved",
    [
        '{"state": "blocked", "at": 1, "tool": 3, "input": "x", "cwd": 3}',
        '{"state": "asking", "at": 1, "questions": {}}',
    ],
)
def test_fields_of_another_type_are_read_as_missing(tmp_path: Path, saved: str) -> None:
    path = turn_file(tmp_path, SESSION)
    assert path is not None
    path.parent.mkdir(parents=True)
    path.write_text(saved)
    turn = read_turn(SESSION, [tmp_path])
    assert turn is not None
    assert (turn.tool, turn.input, turn.questions, turn.cwd) == (None, None, None, None)


def test_other_events_write_nothing(tmp_path: Path) -> None:
    hook.record(hook_input(hook_event_name="PostToolUse"), tmp_path, PANE, 100.0)
    assert not (tmp_path / "agent-bridge").exists()


@pytest.mark.parametrize(
    "data",
    [
        b"not json",
        b"[]",
        b'{"hook_event_name": "Stop"}',
        b'{"hook_event_name": "Stop", "session_id": "../x"}',
    ],
)
def test_input_it_cant_use_writes_nothing(tmp_path: Path, data: bytes) -> None:
    with contextlib.suppress(ValueError):  # main swallows what record raises
        hook.record(data, tmp_path, PANE, 100.0)
    assert not (tmp_path / "agent-bridge").exists()


def test_a_reply_with_emoji_is_read_back_whole(tmp_path: Path) -> None:
    reply = "Done \U0001f389 — all green"
    hook.record(hook_input(last_assistant_message=reply), tmp_path, PANE, 100.0)
    turn = read_turn(SESSION, [tmp_path])
    assert turn is not None
    assert turn.reply == reply


def test_the_newest_of_several_configs_wins(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    hook.record(STOP, old, PANE, 100.0)
    hook.record(PROMPT, new, PANE, 200.0)
    path = turn_file(old, SESSION)
    assert path is not None
    os.utime(path, (1, 1))
    assert read_turn(SESSION, [old, new]) == Turn(state="working", at=200.0)
    assert read_turn(SESSION, [new, old]) == Turn(state="working", at=200.0)


@pytest.mark.parametrize("text", ["{", "[]", '{"state": 1}', '{"state": "ended"}'])
def test_a_file_in_another_shape_is_no_turn(tmp_path: Path, text: str) -> None:
    path = turn_file(tmp_path, SESSION)
    assert path is not None
    path.parent.mkdir(parents=True)
    path.write_text(text)
    assert read_turn(SESSION, [tmp_path]) is None


def test_a_session_nobody_saved_is_no_turn(tmp_path: Path) -> None:
    assert read_turn(SESSION, [tmp_path]) is None
    assert read_turn(None, [tmp_path]) is None


# --- The hook program -----------------------------------------------------------------


def run_main(monkeypatch: pytest.MonkeyPatch, config: Path, data: bytes) -> int:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data)))
    return hook.main([])


def test_outside_a_herdr_pane_main_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    assert run_main(monkeypatch, tmp_path, STOP) == 0
    assert not (tmp_path / "agent-bridge").exists()
    assert capsys.readouterr() == ("", "")


def test_main_saves_inside_a_herdr_pane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HERDR_PANE_ID", PANE)
    assert run_main(monkeypatch, tmp_path, STOP) == 0
    turn = read_turn(SESSION, [tmp_path])
    assert turn is not None
    assert (turn.state, turn.reply) == ("ended", REPLY)


def test_main_never_fails_and_prints_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HERDR_PANE_ID", PANE)
    config = tmp_path / "a-file"
    config.write_text("not a folder")
    assert run_main(monkeypatch, config, STOP) == 0
    assert run_main(monkeypatch, tmp_path, b"not json") == 0
    assert capsys.readouterr() == ("", "")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shells")
def test_the_installed_hook_runs_as_a_command(tmp_path: Path) -> None:
    script = Path(sys.executable).with_name(hook.HOOK)
    if not script.exists():
        pytest.skip(f"{hook.HOOK} isn't installed in this environment")
    result = subprocess.run(
        [str(script)],
        input=STOP,
        capture_output=True,
        env={**os.environ, "CLAUDE_CONFIG_DIR": str(tmp_path), "HERDR_PANE_ID": PANE},
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")
    turn = read_turn(SESSION, [tmp_path])
    assert turn is not None
    assert (turn.state, turn.reply) == ("ended", REPLY)


def test_a_read_refused_for_a_moment_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows refuses the read while the hook renames a new file over this one.
    hook.record(STOP, tmp_path, PANE, 100.0)
    read_text = Path.read_text
    refused: list[Path] = []
    slept: list[float] = []

    def refuse_once(path: Path, *args, **kwargs) -> str:
        if not refused:
            refused.append(path)
            raise PermissionError(13, "in use")
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", refuse_once)
    monkeypatch.setattr(reader.time, "sleep", slept.append)

    assert read_turn(SESSION, [tmp_path]) == Turn(state="ended", at=100.0, reply=REPLY)
    assert slept == [reader.READ_RETRY_S]


def test_a_newest_file_in_another_shape_doesnt_hide_an_older_turn(
    tmp_path: Path,
) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    hook.record(STOP, old, PANE, 100.0)
    path, broken = turn_file(old, SESSION), turn_file(new, SESSION)
    assert path is not None and broken is not None
    os.utime(path, (1, 1))
    broken.parent.mkdir(parents=True)
    broken.write_text("{}")

    assert read_turn(SESSION, [old, new]) == Turn(state="ended", at=100.0, reply=REPLY)
