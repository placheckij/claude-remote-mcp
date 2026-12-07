"""Every import in agent_bridge points down the spec's layers: api, cli → agents, restore,
gateway, install → saved, herdr, screen, state, policy → settings → infra. Imports under
TYPE_CHECKING and inside functions count too."""

import ast
from pathlib import Path

import agent_bridge

PACKAGE = "agent_bridge"
SOURCE = Path(agent_bridge.__file__).parent

# Top first. A module is in the row of its longest prefix here or in PLACED.
LAYERS: tuple[tuple[str, ...], ...] = (
    ("api", "cli"),
    ("agents", "restore", "gateway", "install"),
    (
        "saved",
        "herdr",
        "screen",
        "state",
        "agents.policy",
        "context",
        "turns",
        "claude_args",
        "claude_process",
        "claude_config",
    ),
    ("settings",),
    ("infra",),
)
# Modules the spec's table doesn't name, each in the row its readers and its imports allow.
PLACED: dict[str, tuple[int, str]] = {
    "": (4, "the package itself, which holds only its docstring"),
    "app": (0, "the composition root, which may import anything; cli's serve runs it"),
    "check_lines": (1, "the check's texts, in setup's row: setup and cli read them"),
    "names": (2, "name rules the agents' services and their policy share"),
    "host": (2, "this host's name, version and platform, for the API, CLI and upgrade"),
}
# Edges up the layers that the spec permits, as (importer, imported) module prefixes.
ALLOWED: dict[tuple[str, str], str] = {
    ("agents.policy", "agents.errors"): (
        "the agents domain's shared vocabulary: the errors their policy refuses with"
    ),
    ("settings", "claude_config"): (
        "R10: claude_config's checks sit below settings, so settings needn't import policy"
    ),
}


def _within(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def _rank(name: str) -> int | None:
    """The row of `name` (relative to the package, "" for the package), None if unplaced."""
    rows = {prefix: row for row, names in enumerate(LAYERS) for prefix in names}
    rows |= {prefix: row for prefix, (row, _) in PLACED.items()}
    found = [prefix for prefix in rows if _within(name, prefix)]
    return rows[max(found, key=len)] if found else None


def _modules() -> dict[str, Path]:
    """Each module of the package, by its name relative to the package."""
    found = {}
    for path in sorted(SOURCE.rglob("*.py")):
        parts = list(path.relative_to(SOURCE).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        found[".".join(parts)] = path
    return found


def imports(
    name: str, source: str, modules: set[str], *, package: bool = False
) -> set[str]:
    """The package's modules that module `name` (a package when `package`) imports, relative
    to the package: `import a.b`, `from a import b` (b when it is a module, else a) and
    relative imports, wherever they are, under TYPE_CHECKING or in a function too."""
    here = [PACKAGE, *name.split(".")] if name else [PACKAGE]
    if not package:
        here.pop()
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            targets = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = here[: len(here) - node.level + 1]
                base = ".".join([*parent, base] if base else parent)
            targets = [
                f"{base}.{alias.name}"
                if _relative(f"{base}.{alias.name}") in modules
                else base
                for alias in node.names
            ]
        else:
            continue
        found |= {_relative(target) for target in targets if _within(target, PACKAGE)}
    return found


def _relative(name: str) -> str:
    return name.removeprefix(PACKAGE).removeprefix(".")


def edges() -> set[tuple[str, str]]:
    modules = _modules()
    return {
        (name, imported)
        for name, path in modules.items()
        for imported in imports(
            name,
            path.read_text(encoding="utf-8"),
            set(modules),
            package=path.name == "__init__.py",
        )
    }


def _allowance(edge: tuple[str, str]) -> tuple[str, str] | None:
    importer, imported = edge
    for rule in ALLOWED:
        if _within(importer, rule[0]) and _within(imported, rule[1]):
            return rule
    return None


def _up(edge: tuple[str, str]) -> bool:
    importer, imported = (_rank(name) for name in edge)
    assert importer is not None and imported is not None, edge
    return imported < importer


def test_every_module_has_a_layer() -> None:
    assert [name for name in _modules() if _rank(name) is None] == []


def test_imports_point_down_the_layers() -> None:
    found = edges()

    assert sorted(edge for edge in found if _up(edge) and not _allowance(edge)) == []
    # Each allowance still has its edge, so none outlives it.
    used = {_allowance(edge) for edge in found if _up(edge)}
    assert sorted(set(ALLOWED) - used) == []


def test_the_scan_sees_every_import_form() -> None:
    source = (
        "from typing import TYPE_CHECKING\n"
        "import agent_bridge.infra.paths\n"
        "from agent_bridge import state\n"
        "from agent_bridge.herdr import Herdr\n"
        "from . import names\n"
        "from .agents import errors\n"
        "if TYPE_CHECKING:\n"
        "    from agent_bridge.install.platform import Platform\n"
        "def later():\n"
        "    from agent_bridge.cli import commands\n"
    )
    modules = {
        "infra.paths",
        "state",
        "herdr",
        "names",
        "agents",
        "agents.errors",
        "install.platform",
        "cli.commands",
    }

    assert imports("settings", source, modules) == modules - {"agents"}
    assert imports("agents", "from . import errors\n", modules, package=True) == {
        "agents.errors"
    }
