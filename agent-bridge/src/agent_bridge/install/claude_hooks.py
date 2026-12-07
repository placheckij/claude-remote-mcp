"""agent-bridge-hook in the agents' Claude configs' hooks, as setup leaves it (turns/hook.py).

Setup gives each agents' config's settings.json one UserPromptSubmit and one Stop entry that
runs the hook program, never in the default config, which is yours to change; uninstall takes
them out. Other hooks, herdr's included, stay as they are. The program path is written as one
word, the way the status line relay's is.
"""

import re
from pathlib import Path, PurePath

from agent_bridge.claude_config import is_default_config
from agent_bridge.install.statusline import load, relay_word, write
from agent_bridge.turns.hook import EVENTS, HOOK

TIMEOUT_S = 10
# What the hook's command looks like: its path as one word, quoted by shlex or not.
_NAME = rf"{re.escape(HOOK)}(?:\.exe)?"
_COMMAND = re.compile(rf"'(?:[^']*/)?{_NAME}'|(?:[^'\s]*/)?{_NAME}")


def install(config_dir: Path, program: PurePath) -> str:
    """Register `program` for each of the hook events in `config_dir`'s settings.json. Returns
    "written" or "already". Raises OSError, or ValueError for a settings.json that isn't a JSON
    object, hooks it can't read, or the default config."""
    if is_default_config(config_dir):
        raise ValueError(f"refusing to edit the default Claude config in {config_dir}")
    word = relay_word(program)
    path, settings = load(config_dir)
    hooks = _hooks(path, settings, create=True)
    entry = {"hooks": [{"type": "command", "command": word, "timeout": TIMEOUT_S}]}
    changed = False
    for event in EVENTS:
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise ValueError(f"{path} has hooks for {event} that aren't a list")
        rewritten, first = _without_ours(entries)
        # Ours goes where it was, else last.
        rewritten.insert(len(rewritten) if first is None else first, entry)
        if rewritten != entries:
            hooks[event] = rewritten
            changed = True
    if not changed:
        return "already"
    write(path, settings)
    return "written"


def remove(config_dir: Path) -> bool:
    """Take the hook program's entries out, leaving other hooks. Returns True if it wrote.
    Raises OSError, or ValueError for a settings.json that isn't JSON."""
    path, settings = load(config_dir)
    try:
        hooks = _hooks(path, settings, create=False)
    except ValueError:
        return False
    changed = False
    for event, entries in list(hooks.items()):
        if not isinstance(entries, list):
            continue
        rewritten, first = _without_ours(entries)
        if first is None:
            continue
        changed = True
        if rewritten:
            hooks[event] = rewritten
        else:
            del hooks[event]
    if not changed:
        return False
    if not hooks:
        del settings["hooks"]
    write(path, settings)
    return True


def _hooks(path: Path, settings: dict, create: bool) -> dict:
    hooks = settings.get("hooks")
    if hooks is None:
        return settings.setdefault("hooks", {}) if create else {}
    if not isinstance(hooks, dict):
        raise ValueError(f"{path} has hooks that aren't an object")
    return hooks


def _without_ours(entries: list) -> tuple[list, int | None]:
    """`entries` less the hook program's commands (an entry left with none goes too), and where
    the first entry that had one was (None: none had)."""
    kept: list = []
    first = None
    for entry in entries:
        commands = entry.get("hooks") if isinstance(entry, dict) else None
        if not isinstance(commands, list):
            kept.append(entry)
            continue
        others = [command for command in commands if not _is_ours(command)]
        if len(others) == len(commands):
            kept.append(entry)
            continue
        if first is None:
            first = len(kept)
        if others:
            kept.append({**entry, "hooks": others})
    return kept, first


def _is_ours(command: object) -> bool:
    if not isinstance(command, dict):
        return False
    text = command.get("command")
    return isinstance(text, str) and _COMMAND.fullmatch(text) is not None
