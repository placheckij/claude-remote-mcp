"""What callers see of agent-bridge: its HTTP API (the OpenAPI document and the herdr error
statuses) and its command line (every command, option and help text). Compared with
tests/snapshots/surface.json, so a change to it is always a deliberate one.

To accept a change: AGENT_BRIDGE_UPDATE_SNAPSHOT=1, run this test, commit the file.
"""

import argparse
import json
import os
from pathlib import Path
from unittest import mock

from agent_bridge.api.errors import HERDR_STATUS
from agent_bridge.app import create_app
from agent_bridge.cli.commands import build_parser
from agent_bridge.herdr import Herdr
from agent_bridge.settings import Settings
from fakes import FakeRunner

# Read at import: the autouse fixture in conftest.py removes AGENT_BRIDGE_* before each test.
UPDATE = os.environ.get("AGENT_BRIDGE_UPDATE_SNAPSHOT") == "1"
SNAPSHOT = Path(__file__).parent / "snapshots" / "surface.json"


def _jsonable(value: object) -> object:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, list | tuple):
        return [_jsonable(item) for item in value]
    return str(value)


def _action(action: argparse.Action) -> dict:
    return {
        "option_strings": action.option_strings,
        "dest": action.dest,
        "help": action.help,
        "choices": None if action.choices is None else _jsonable(list(action.choices)),
        "default": _jsonable(action.default),
        "nargs": _jsonable(action.nargs),
        "metavar": _jsonable(action.metavar),
        "required": action.required,
    }


def _describe(parser: argparse.ArgumentParser, prog: str) -> dict:
    actions = []
    commands = {}
    for action in parser._actions:  # noqa: SLF001 - argparse has no public listing
        actions.append(_action(action))
        if isinstance(action, argparse._SubParsersAction):  # noqa: SLF001
            helps = {choice.dest: choice.help for choice in action._choices_actions}  # noqa: SLF001
            for name, sub in action.choices.items():
                commands[name] = {
                    "help": helps.get(name),
                    **_describe(sub, f"{prog} {name}"),
                }
    return {
        "prog": prog,
        "description": parser.description,
        "actions": actions,
        "commands": commands,
    }


def surface_text() -> str:
    # None of the settings reaches the OpenAPI document, so the root can be any absolute path;
    # this folder is one on every OS (/srv/projects is not absolute on Windows).
    settings = Settings(
        token="t" * 32, allowed_roots=(Path(__file__).parent.resolve(),)
    )
    # The help of `setup --roots` names os.pathsep; pin it so the file is the same on Windows.
    with mock.patch.object(os, "pathsep", ":"):
        parser = build_parser()
    app = create_app(settings, Herdr(runner=FakeRunner({})))
    surface = {
        "openapi": app.openapi(),
        "herdr_status": HERDR_STATUS,
        "cli": _describe(parser, "agent-bridge"),
    }
    return json.dumps(surface, indent=2, sort_keys=True) + "\n"


def test_surface_matches_snapshot() -> None:
    if UPDATE:
        SNAPSHOT.parent.mkdir(exist_ok=True)
        SNAPSHOT.write_text(surface_text())
    assert surface_text() == SNAPSHOT.read_text(), (
        "The HTTP API or command line of agent-bridge changed. If that is intended, rerun "
        "with AGENT_BRIDGE_UPDATE_SNAPSHOT=1 and commit tests/snapshots/surface.json."
    )


def test_surface_ignores_terminal_width(monkeypatch) -> None:
    monkeypatch.setenv("COLUMNS", "40")
    narrow = surface_text()
    monkeypatch.setenv("COLUMNS", "200")
    assert surface_text() == narrow


def test_surface_ignores_the_os_path_separator(monkeypatch) -> None:
    posix = surface_text()
    monkeypatch.setattr(os, "pathsep", ";")
    assert surface_text() == posix
