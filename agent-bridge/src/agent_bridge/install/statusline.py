"""The context relay in the agents' Claude configs' statusLine, as setup leaves it (context.py).

Setup puts `agent-bridge-statusline --then <the command that was there>` in each agents'
config's settings.json, never in the default config, which is yours to change; uninstall puts
the old command back. The relay path is written so both shells Claude Code may run it with
(a POSIX shell; Git Bash or PowerShell on Windows) read it as one word.

`agent-bridge upgrade` on Windows takes the relay out for a moment (pause, resume), from the
default config too when it was put there by hand: a relay that runs holds the install's files.
"""

import json
import os
import re
import shlex
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePath

from agent_bridge.context import RELAY, THEN, decode, encode
from agent_bridge.trust import is_default_config

SETTINGS = "settings.json"
# What the relay's command looks like: its path as one word, quoted by shlex or not.
_NAME = rf"{re.escape(RELAY)}(?:\.exe)?"
WRAPPED = re.compile(
    rf"(?P<relay>'(?:[^']*/)?{_NAME}'|(?:[^'\s]*/)?{_NAME})(?: {THEN} (?P<then>[A-Za-z0-9_=-]+))?"
)
# A Windows path both PowerShell and Git Bash take unquoted.
PLAIN = re.compile(r"[A-Za-z0-9_./:~-]+")


def relay_word(relay: PurePath) -> str:
    """`relay` as the first word of a statusLine command. Raises ValueError for a Windows path
    neither shell would read as one word even in its short (8.3) form."""
    if sys.platform != "win32":
        return shlex.quote(str(relay))
    path = relay.as_posix()
    if not PLAIN.fullmatch(path):
        path = Path(_short_path(str(relay))).as_posix()
    if not PLAIN.fullmatch(path):
        raise ValueError(
            f"{relay} has characters a status line command can't hold unquoted"
        )
    return path


def _short_path(path: str) -> str:
    if sys.platform != "win32":
        return path
    import ctypes

    size = ctypes.windll.kernel32.GetShortPathNameW(path, None, 0)
    buffer = ctypes.create_unicode_buffer(size)
    ctypes.windll.kernel32.GetShortPathNameW(path, buffer, size)
    return buffer.value or path


def wrapped_command(word: str, current: str | None) -> str:
    return f"{word} {THEN} {encode(current)}" if current else word


def unwrapped(command: str) -> tuple[bool, str | None]:
    """(whether `command` is the relay's, the command it wraps)."""
    match = WRAPPED.fullmatch(command)
    if match is None:
        return False, None
    then = match.group("then")
    return True, decode(then) if then else None


def install(config_dir: Path, relay: PurePath) -> str:
    """Wrap `config_dir`'s statusLine with the relay. Returns "written" or "already". Raises
    OSError, or ValueError for a settings.json that isn't JSON or a statusLine it can't wrap."""
    if is_default_config(config_dir):
        raise ValueError(f"refusing to edit the default Claude config in {config_dir}")
    word = relay_word(relay)
    path, settings = _load(config_dir)
    status = settings.get("statusLine")
    if status is None:
        status = {"type": "command"}
    if not isinstance(status, dict) or status.get("type", "command") != "command":
        raise ValueError(f"{path} has a statusLine that isn't a command")
    current = status.get("command")
    if current is not None and not isinstance(current, str):
        raise ValueError(f"{path} has a statusLine command that isn't text")
    ours, inner = unwrapped(current) if current else (False, None)
    command = wrapped_command(word, inner if ours else current)
    if command == current:
        return "already"
    settings["statusLine"] = {**status, "type": "command", "command": command}
    _write(path, settings)
    return "written"


def remove(config_dir: Path) -> bool:
    """Put back the statusLine the relay wraps (none, if there wasn't one). Returns True if it
    wrote. Raises OSError, or ValueError for a settings.json that isn't JSON."""
    path, settings = _load(config_dir)
    status = settings.get("statusLine")
    if not isinstance(status, dict):
        return False
    command = status.get("command")
    ours, inner = unwrapped(command) if isinstance(command, str) else (False, None)
    if not ours:
        return False
    if inner:
        settings["statusLine"] = {**status, "command": inner}
    else:
        del settings["statusLine"]
    _write(path, settings)
    return True


@dataclass(frozen=True)
class Paused:
    """A statusLine `pause` took the relay out of: what it was, and what went in its place
    (None: no statusLine)."""

    path: Path
    status: dict
    instead: dict | None


def pause(config_dir: Path, ours: Callable[[str], bool]) -> Paused | None:
    """For an upgrade on Windows, where a running relay holds the install's files: run the
    command `config_dir`'s statusLine wraps without the relay, when `ours` says the relay is this
    install's (given its path as the command has it). The default config too, where the relay
    may have been put by hand: `resume` puts back exactly what was there. None when there is no
    such relay. Raises OSError, or ValueError for a settings.json that isn't JSON."""
    path, settings = _load(config_dir)
    status = settings.get("statusLine")
    if not isinstance(status, dict) or not isinstance(
        command := status.get("command"), str
    ):
        return None
    match = WRAPPED.fullmatch(command)
    if match is None or not ours(_unquoted(match.group("relay"))):
        return None
    _, inner = unwrapped(command)
    instead = {**status, "command": inner} if inner else None
    if instead is None:
        del settings["statusLine"]
    else:
        settings["statusLine"] = instead
    _write(path, settings)
    return Paused(path, status, instead)


def resume(paused: Paused) -> bool:
    """Put back the statusLine `pause` took the relay out of. False, leaving it, when it was
    changed since; True when it is back, also when something else put it back. Raises OSError,
    or ValueError for a settings.json that isn't JSON."""
    path, settings = _load(paused.path.parent)
    current = settings.get("statusLine")
    if current == paused.status:
        return True
    if current != paused.instead:
        return False
    settings["statusLine"] = paused.status
    _write(path, settings)
    return True


def _unquoted(word: str) -> str:
    return shlex.split(word)[0] if word.startswith("'") else word


def _load(config_dir: Path) -> tuple[Path, dict]:
    # Resolved, so a symlinked file is updated where it lives instead of being replaced by a copy.
    path = (config_dir / SETTINGS).resolve()
    try:
        # UTF-8 as Claude Code writes it, whatever the system's code page.
        settings = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return path, {}
    except ValueError:
        raise ValueError(f"{path} is not valid JSON") from None
    if not isinstance(settings, dict):
        raise ValueError(f"{path} is not a JSON object")
    return path, settings


def _write(path: Path, settings: dict) -> None:
    # Running Claude sessions read this file; write a sibling and rename so a reader never sees
    # a half-written one.
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as file:
            file.write(json.dumps(settings, indent=2) + "\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
