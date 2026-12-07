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
        "hooks": {"UserPromptSubmit": [OURS], "Stop": [OURS]},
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

    assert settings(config)["hooks"] == {"UserPromptSubmit": [OURS], "Stop": [OURS]}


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
