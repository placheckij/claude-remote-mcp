"""Which tests CI runs for the paths a change touches (.github/scripts/ci_scope.py)."""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / ".github" / "scripts" / "ci_scope.py"


def _load():
    spec = importlib.util.spec_from_file_location("ci_scope", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("paths", "bridge", "gateway", "root"),
    [
        (["agent-bridge/src/agent_bridge/app.py"], True, False, True),
        # Under the package: it's the package's change.
        (["agent-bridge/README.md"], True, False, True),
        (["mcp-gateway/tests/test_cli.py"], False, True, True),
        (["tests/test_docs.py"], False, False, True),
        (["README.md"], False, False, True),
        # Any other file: the docs' links can name it.
        (["docs/getting-started.md"], False, False, True),
        (["docs/assets/architecture-dark.svg"], False, False, True),
        (["CONTRIBUTING.md"], False, False, True),
        (["LICENSE"], False, False, True),
        ([".github/homebrew/agent-bridge.rb"], False, False, True),
        (["uv.lock"], True, True, True),
        # Line endings of every checkout, Windows' included.
        ([".gitattributes"], True, True, True),
        (["pyproject.toml"], True, True, True),
        (["agent-bridge/pyproject.toml"], True, False, True),
        ([".github/workflows/ci.yml"], True, True, True),
        ([".github/scripts/ci_scope.py"], True, True, True),
        (["dir with space/README.md"], False, False, True),
        ([], False, False, False),
    ],
)
def test_scope_follows_the_path_table(
    paths: list[str], bridge: bool, gateway: bool, root: bool
) -> None:
    found = _load().scope(paths)

    assert (found["bridge"], found["gateway"], found["root"]) == tuple(
        str(flag).lower() for flag in (bridge, gateway, root)
    )


def test_root_paths_name_the_changed_packages() -> None:
    # In testpaths' order, so CI runs them as `uv run --exact pytest` does locally.
    scope = _load().scope

    assert scope(["agent-bridge/x", "mcp-gateway/y"])["root_paths"] == (
        "agent-bridge/tests mcp-gateway/tests tests"
    )
    assert scope(["README.md"])["root_paths"] == "tests"


def test_cli_prints_github_output_lines() -> None:
    def run(*args: str, stdin: str = "") -> list[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            input=stdin,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()

    # NUL-separated, as git diff -z lists them: a name with any character in it, a newline
    # included, comes as it is.
    assert run(stdin="docs/a.md\0mcp-gateway/a.py\0") == [
        "bridge=false",
        "gateway=true",
        "root=true",
        "root_paths=mcp-gateway/tests tests",
    ]
    assert run(stdin="docs/a\nb.md\0agent-bridge/tests/zażółć.txt\0") == [
        "bridge=true",
        "gateway=false",
        "root=true",
        "root_paths=agent-bridge/tests tests",
    ]
    # The second line of "docs/a\nmcp-gateway" is no path of its own.
    assert run(stdin="docs/a\nmcp-gateway\0")[1] == "gateway=false"
    assert run("--all") == [
        "bridge=true",
        "gateway=true",
        "root=true",
        "root_paths=agent-bridge/tests mcp-gateway/tests tests",
    ]
