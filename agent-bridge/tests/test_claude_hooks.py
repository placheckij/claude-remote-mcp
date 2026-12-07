import json
import sys
from collections.abc import Callable
from pathlib import Path, PurePosixPath

import pytest

from agent_bridge.install import claude_hooks, statusline

PROGRAM = PurePosixPath("/opt/bin/agent-bridge-hook")
OURS = {"hooks": [{"type": "command", "command": str(PROGRAM), "timeout": 10}]}
HERDR = {
    "matcher": "*",
    "hooks": [
        {
            "type": "command",
            "command": "bash '/home/me/.claude-agents/hooks/herdr-agent-state.sh' session",
            "timeout": 10,
        }
    ],
}
THEIRS = {"hooks": [{"type": "command", "command": "notify-me --done"}]}


@pytest.fixture
def posix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")


def write_settings(config: Path, value: dict) -> None:
    config.mkdir(parents=True, exist_ok=True)
    (config / "settings.json").write_text(json.dumps(value), encoding="utf-8")


def settings(config: Path) -> dict:
    return json.loads((config / "settings.json").read_text(encoding="utf-8"))


def test_install_adds_one_entry_per_event_and_remove_takes_them_out(
    tmp_path: Path, posix: None
) -> None:
    config = tmp_path / ".claude-agents"
    write_settings(config, {"model": "opus"})

    assert claude_hooks.install(config, PROGRAM) == "written"

    assert settings(config) == {
        "model": "opus",
        "hooks": {
            "UserPromptSubmit": [OURS],
            "Stop": [OURS],
            "PermissionRequest": [OURS],
        },
    }
    assert claude_hooks.remove(config) is True
    assert settings(config) == {"model": "opus"}
    assert claude_hooks.remove(config) is False


def test_installing_twice_changes_nothing(tmp_path: Path, posix: None) -> None:
    config = tmp_path / ".claude-agents"
    claude_hooks.install(config, PROGRAM)
    before = (config / "settings.json").read_bytes()

    assert claude_hooks.install(config, PROGRAM) == "already"

    assert (config / "settings.json").read_bytes() == before


def test_other_hooks_stay_through_install_and_remove(
    tmp_path: Path, posix: None
) -> None:
    config = tmp_path / ".claude-agents"
    others = {"SessionStart": [HERDR], "Stop": [THEIRS]}
    write_settings(config, {"hooks": others})

    claude_hooks.install(config, PROGRAM)

    hooks = settings(config)["hooks"]
    assert hooks["SessionStart"] == [HERDR]
    assert hooks["Stop"] == [THEIRS, OURS]
    assert hooks["UserPromptSubmit"] == [OURS]

    claude_hooks.remove(config)

    assert settings(config) == {"hooks": others}


def test_a_moved_program_is_rewritten_not_added_twice(
    tmp_path: Path, posix: None
) -> None:
    config = tmp_path / ".claude-agents"
    claude_hooks.install(config, PurePosixPath("/old/bin/agent-bridge-hook"))

    assert claude_hooks.install(config, PROGRAM) == "written"

    assert settings(config)["hooks"] == {
        "UserPromptSubmit": [OURS],
        "Stop": [OURS],
        "PermissionRequest": [OURS],
    }


def test_remove_leaves_no_empty_hooks_behind(tmp_path: Path, posix: None) -> None:
    config = tmp_path / ".claude-agents"
    write_settings(config, {"hooks": {"Stop": [THEIRS]}})
    claude_hooks.install(config, PROGRAM)

    claude_hooks.remove(config)
    assert settings(config) == {"hooks": {"Stop": [THEIRS]}}

    other = tmp_path / ".claude-work"
    claude_hooks.install(other, PROGRAM)
    claude_hooks.remove(other)
    assert "hooks" not in settings(other)


def test_a_config_without_settings_gets_them(tmp_path: Path, posix: None) -> None:
    config = tmp_path / ".claude-agents"

    assert claude_hooks.install(config, PROGRAM) == "written"

    assert settings(config)["hooks"]["Stop"] == [OURS]


@pytest.mark.parametrize("hooks", ["text", [], {"Stop": {}}, {"Stop": "x"}])
def test_hooks_it_cant_read_are_left_alone(
    tmp_path: Path, posix: None, hooks: object
) -> None:
    config = tmp_path / ".claude-agents"
    write_settings(config, {"hooks": hooks})
    before = (config / "settings.json").read_bytes()

    with pytest.raises(ValueError, match="hooks"):
        claude_hooks.install(config, PROGRAM)

    assert (config / "settings.json").read_bytes() == before


def test_settings_that_are_not_an_object_are_left_alone(
    tmp_path: Path, posix: None
) -> None:
    config = tmp_path / ".claude-agents"
    config.mkdir()
    (config / "settings.json").write_text("[]")

    with pytest.raises(ValueError, match="not a JSON object"):
        claude_hooks.install(config, PROGRAM)

    assert (config / "settings.json").read_text() == "[]"


def test_the_default_config_is_never_given_hooks(
    set_home: Callable[[Path], None], tmp_path: Path
) -> None:
    set_home(tmp_path)
    with pytest.raises(ValueError, match="default Claude config"):
        claude_hooks.install(tmp_path / ".claude", PROGRAM)
    assert not (tmp_path / ".claude").exists()


def test_windows_paths_are_one_word(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    program = Path("C:/Users/jan/.local/bin/agent-bridge-hook.exe")
    config = tmp_path / ".claude-agents"

    claude_hooks.install(config, program)

    command = "C:/Users/jan/.local/bin/agent-bridge-hook.exe"
    assert settings(config)["hooks"]["Stop"][0]["hooks"][0]["command"] == command
    assert claude_hooks.remove(config) is True
    monkeypatch.setattr(statusline, "_short_path", lambda path: path)
    with pytest.raises(ValueError, match="can't hold unquoted"):
        claude_hooks.install(
            config, Path("C:/Users/Jan Kowalski/.local/bin/agent-bridge-hook.exe")
        )


@pytest.mark.parametrize(
    "command",
    ["echo agent-bridge-hook", "/x/agent-bridge-hook-old", "my-agent-bridge-hook"],
)
def test_commands_that_only_mention_the_hook_arent_its(
    tmp_path: Path, posix: None, command: str
) -> None:
    config = tmp_path / ".claude-agents"
    value = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}]}]}}
    write_settings(config, value)

    assert claude_hooks.remove(config) is False

    assert settings(config) == value


# --- Out of the way of an upgrade (Windows) ---------------------------------------------


def ours(word: str) -> bool:
    return word == str(PROGRAM)


def test_pause_takes_ours_out_and_resume_puts_back_exactly_what_was_there(
    set_home: Callable[[Path], None], tmp_path: Path
) -> None:
    # Also the default config, where the hooks were put by hand: what was there goes back as it was.
    set_home(tmp_path)
    config = tmp_path / ".claude"
    mixed = {"hooks": [OURS["hooks"][0], *THEIRS["hooks"]]}
    before = {
        "hooks": {
            "SessionStart": [HERDR],
            "Stop": [THEIRS, OURS],
            "UserPromptSubmit": [mixed],
        },
        "model": "opus",
    }
    write_settings(config, before)

    paused = claude_hooks.pause(config, ours)

    assert paused is not None
    assert settings(config) == {
        "hooks": {
            "SessionStart": [HERDR],
            "Stop": [THEIRS],
            "UserPromptSubmit": [THEIRS],
        },
        "model": "opus",
    }
    assert claude_hooks.resume(paused)
    assert settings(config) == before


def test_pause_of_only_our_hooks_leaves_no_hooks_until_resume(tmp_path: Path) -> None:
    config = tmp_path / ".claude-agents"
    before = {"hooks": {"UserPromptSubmit": [OURS], "Stop": [OURS]}, "model": "opus"}
    write_settings(config, before)

    paused = claude_hooks.pause(config, ours)

    assert paused is not None
    assert settings(config) == {"model": "opus"}
    assert claude_hooks.resume(paused)
    assert settings(config) == before


ANOTHER_INSTALLS = {
    "hooks": [{"type": "command", "command": "/other/install/agent-bridge-hook"}]
}


@pytest.mark.parametrize(
    "value",
    [
        {"hooks": {"Stop": [THEIRS], "SessionStart": [HERDR]}},
        {"hooks": {"Stop": [ANOTHER_INSTALLS]}},
        {"hooks": "text"},
        {"model": "opus"},
    ],
)
def test_pause_leaves_hooks_that_dont_run_this_install_alone(
    tmp_path: Path, value: dict
) -> None:
    config = tmp_path / ".claude-agents"
    write_settings(config, value)
    written = (config / "settings.json").read_text(encoding="utf-8")

    assert claude_hooks.pause(config, ours) is None
    assert (config / "settings.json").read_text(encoding="utf-8") == written


def test_pause_without_settings_changes_nothing(tmp_path: Path) -> None:
    assert claude_hooks.pause(tmp_path / ".claude-agents", ours) is None
    assert not (tmp_path / ".claude-agents").exists()


def test_pause_asks_about_the_program_path_without_its_quotes(tmp_path: Path) -> None:
    config = tmp_path / ".claude-agents"
    command = {"type": "command", "command": "'/new place/agent-bridge-hook'"}
    write_settings(config, {"hooks": {"Stop": [{"hooks": [command]}]}})
    asked = []

    claude_hooks.pause(config, lambda word: asked.append(word) or False)

    assert asked == ["/new place/agent-bridge-hook"]


def test_resume_leaves_hooks_changed_meanwhile_alone(tmp_path: Path) -> None:
    config = tmp_path / ".claude-agents"
    write_settings(config, {"hooks": {"Stop": [THEIRS, OURS]}})
    paused = claude_hooks.pause(config, ours)
    assert paused is not None
    write_settings(config, {"hooks": {"Stop": [HERDR]}})

    assert not claude_hooks.resume(paused)
    assert settings(config) == {"hooks": {"Stop": [HERDR]}}


def test_resume_of_hooks_already_back_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Setup gives the agents' configs their hooks again, as they were.
    config = tmp_path / ".claude-agents"
    before = {"hooks": {"UserPromptSubmit": [OURS], "Stop": [OURS]}}
    write_settings(config, before)
    paused = claude_hooks.pause(config, ours)
    assert paused is not None
    write_settings(config, before)
    written = []
    monkeypatch.setattr(claude_hooks, "write", lambda path, value: written.append(path))

    assert claude_hooks.resume(paused)
    assert written == []


@pytest.mark.parametrize(
    "command",
    [
        r"C:\Users\me\.local\bin\agent-bridge-hook.exe",
        r'"C:\Users\me\.local\bin\agent-bridge-hook.exe"',
        '"/opt/my tools/agent-bridge-hook"',
        # As shlex quotes a path with an apostrophe in it.
        "'/Users/o'\"'\"'brien/bin/agent-bridge-hook'",
    ],
)
def test_a_hook_written_another_way_is_still_ours(
    tmp_path: Path, posix: None, command: str
) -> None:
    config = tmp_path / ".claude-agents"
    entry = {"hooks": [{"type": "command", "command": command}]}
    write_settings(config, {"hooks": {"Stop": [entry]}})

    assert claude_hooks.remove(config) is True
    assert "hooks" not in settings(config)


def test_a_program_under_an_apostrophe_is_not_added_twice(
    tmp_path: Path, posix: None
) -> None:
    config = tmp_path / ".claude-agents"
    program = PurePosixPath("/Users/o'brien/bin/agent-bridge-hook")

    assert claude_hooks.install(config, program) == "written"
    assert claude_hooks.install(config, program) == "already"


def test_resume_writes_the_file_a_symlinked_settings_points_at(tmp_path: Path) -> None:
    config = tmp_path / ".claude"
    config.mkdir()
    target = tmp_path / "dotfiles" / "claude-settings.json"
    target.parent.mkdir()
    target.write_text(json.dumps({"hooks": {"Stop": [OURS]}}), encoding="utf-8")
    try:
        (config / "settings.json").symlink_to(target)
    except OSError:
        pytest.skip("can't make symlinks here")

    paused = claude_hooks.pause(config, lambda word: True)
    assert paused is not None
    assert claude_hooks.resume(paused)

    assert json.loads(target.read_text(encoding="utf-8")) == {"hooks": {"Stop": [OURS]}}
    assert not (target.parent / "settings.json").exists()
