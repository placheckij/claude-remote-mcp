"""The upgrade package's parts: what each module holds, and that the package keeps its names."""

import ast
import enum
import subprocess
from pathlib import Path

import pytest

from agent_bridge.install import upgrade


def test_install_kinds_are_todays_words() -> None:
    kind = upgrade.discover.InstallKind
    assert issubclass(kind, enum.StrEnum)
    assert [(each.name, each.value) for each in kind] == [
        ("UV", "uv"),
        ("SOURCE", "source"),
        ("HOMEBREW", "Homebrew"),
    ]
    assert upgrade.InstallKind is kind


def test_the_package_keeps_its_names() -> None:
    expected = {
        "PACKAGE": upgrade.discover,
        "UVX": upgrade.discover,
        "FORMULA": upgrade.discover,
        "InstallKind": upgrade.discover,
        "Install": upgrade.discover,
        "find_install": upgrade.discover,
        "parse_receipt": upgrade.discover,
        "RELAY_WAIT": upgrade.relays,
        "RELAY_POLL": upgrade.relays,
        "System": upgrade.host,
        "RealSystem": upgrade.host,
        "system": upgrade.host,
        "run": upgrade.steps,
    }
    for name, module in expected.items():
        assert getattr(upgrade, name) is getattr(module, name), name
    assert upgrade.run is upgrade.steps.run


def test_release_numbers() -> None:
    assert upgrade.versions.release("0.4.0.dev0") == (0, 4, 0)
    assert upgrade.versions.release("") == ()
    assert upgrade.versions.VERSION.search("agent-bridge 0.3.1\n").group(1) == "0.3.1"


class Result:
    returncode = 0
    stdout = "/tools\n"


def test_the_real_system_asks_uv_without_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict = {}

    def fake_run(argv, **options):
        seen.update(options, argv=argv)
        return Result()

    monkeypatch.setattr(upgrade.host.subprocess, "run", fake_run)
    monkeypatch.setenv("UV", "/u/uv")

    assert upgrade.RealSystem().tool_dir() == Path("/tools")
    assert seen["argv"] == ["/u/uv", "tool", "dir"]
    assert seen["stdin"] is subprocess.DEVNULL
    assert seen["timeout"] == 60
    assert seen["text"] is True


@pytest.mark.parametrize(
    "failure", [OSError("no uv"), subprocess.TimeoutExpired("uv", 60)]
)
def test_uv_that_cant_answer_gives_no_tool_dir(
    monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    def fake_run(argv, **options):
        raise failure

    monkeypatch.setattr(upgrade.host.subprocess, "run", fake_run)
    monkeypatch.setenv("UV", "/u/uv")

    assert upgrade.RealSystem().tool_dir() is None


def test_steps_reach_the_host_only_through_its_system() -> None:
    source = Path(upgrade.steps.__file__).read_text(encoding="utf-8")
    imported = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not imported & {"subprocess", "shutil", "tempfile", "os"}
