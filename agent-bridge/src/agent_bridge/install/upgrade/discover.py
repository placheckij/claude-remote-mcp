"""Which agent-bridge install is on this host: uv's receipt, or Homebrew."""

import enum
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_bridge.infra.platform import Os
from agent_bridge.install.common import Refused

if TYPE_CHECKING:
    from agent_bridge.install.upgrade.host import System

PACKAGE = "claude-remote-mcp-agent-bridge"
UVX = f"uvx --from {PACKAGE}@latest agent-bridge upgrade"
# By full name: brew install and upgrade load a formula named so from an untrusted tap, for that
# command only; elsewhere brew refuses it until `brew trust TAP`.
FORMULA = "placheckij/tap/agent-bridge"
TAP = "placheckij/tap"
# Where a uv tool requirement comes from when not from the package index, as uv-receipt.toml has it.
SOURCES = ("editable", "path", "directory", "git", "url")


class InstallKind(enum.StrEnum):
    UV = "uv"
    SOURCE = "source"
    HOMEBREW = "Homebrew"


@dataclass(frozen=True)
class Install:
    """How agent-bridge is installed: UV (uv tool, from the package index), SOURCE (uv tool,
    from a checkout, a wheel, git or a URL) or HOMEBREW."""

    kind: InstallKind
    # The installed agent-bridge, which runs setup.
    command: str
    # What upgrades it, or moves it to the published package.
    upgrade: tuple[str, ...]
    # uv's tool environment and the programs uv put on the PATH: Windows locks them while they run.
    environment: Path | None = None
    programs: tuple[str, ...] = ()
    # Where a "source" install came from, and what installs it from there again ("" when that
    # can't be told).
    source: str = ""
    back: str = ""
    # What brings the package source up to date before `upgrade` (brew update: brew upgrade skips
    # its own when it ran lately or HOMEBREW_NO_AUTO_UPDATE is set).
    refresh: tuple[str, ...] = ()


def parse_receipt(text: str, environment: Path, uv: str) -> Install:
    """The install uv's receipt (uv-receipt.toml in the tool's environment) describes."""
    try:
        tool = tomllib.loads(text).get("tool", {})
    except tomllib.TOMLDecodeError as error:
        raise Refused(
            f"can't read {environment / 'uv-receipt.toml'} ({error})"
        ) from None
    # Items that aren't tables (requirements = ["x"]) are not agent-bridge's.
    requirement = next(
        (
            item
            for item in tool.get("requirements", [])
            if isinstance(item, dict) and item.get("name") == PACKAGE
        ),
        None,
    )
    programs = {
        item.get("name"): item.get("install-path", "")
        for item in tool.get("entrypoints", [])
        if isinstance(item, dict)
    }
    command = programs.get("agent-bridge")
    if requirement is None or not command:
        raise Refused(
            f"{environment / 'uv-receipt.toml'} doesn't list agent-bridge: reinstall it "
            f"(uv tool install --reinstall {PACKAGE}, on Windows with agent-bridge stopped first), "
            "then run agent-bridge setup"
        )
    shown = tuple(path for path in programs.values() if path)
    for key in SOURCES:
        if key in requirement:
            source = str(requirement[key])
            back = {
                "editable": f"uv tool install --reinstall --editable {_quoted(source)}",
                "path": f"uv tool install --reinstall {_quoted(source)}",
                "directory": f"uv tool install --reinstall {_quoted(source)}",
            }.get(key, "")
            return Install(
                InstallKind.SOURCE,
                command,
                (uv, "tool", "install", "--reinstall", PACKAGE),
                environment,
                shown,
                source,
                back,
            )
    return Install(
        InstallKind.UV,
        command,
        (uv, "tool", "upgrade", PACKAGE),
        environment,
        shown,
    )


def find_install(system: "System") -> Install:
    """The one install of agent-bridge on this host, or why upgrade can't upgrade it."""
    if system.os is Os.MACOS:
        installs = system.mac_installs()
        if len(installs) > 1:
            raise Refused(
                f"agent-bridge is installed with both {' and '.join(installs)}; keep one (agent-bridge setup "
                "says how), then run the upgrade again"
            )
        if installs == ["pipx"]:
            raise Refused(
                f"agent-bridge is installed with pipx: upgrade it with pipx upgrade {PACKAGE}, then run "
                "agent-bridge setup"
            )
        if installs == ["Homebrew"] and (command := system.homebrew_command()):
            # <prefix>/opt/agent-bridge/bin/agent-bridge, and brew is <prefix>/bin/brew.
            brew = str(Path(command).parents[3] / "bin" / "brew")
            return Install(
                InstallKind.HOMEBREW,
                command,
                (brew, "upgrade", FORMULA),
                refresh=(brew, "update"),
            )
    uv = system.uv()
    if uv is None:
        raise Refused(
            "can't find uv, which agent-bridge is installed with: put it on the PATH, then run the upgrade "
            "again"
        )
    tools = system.tool_dir()
    receipt = tools / PACKAGE / "uv-receipt.toml" if tools else None
    if receipt is None or not receipt.is_file():
        raise Refused(
            f"agent-bridge isn't installed with uv tool here: install it (uv tool install {PACKAGE}), "
            "then run agent-bridge setup"
        )
    try:
        text = receipt.read_text(encoding="utf-8")
    except OSError as error:
        raise Refused(f"can't read {receipt} ({error.strerror})") from None
    except UnicodeDecodeError as error:
        raise Refused(
            f"can't read {receipt} (not UTF-8 at byte {error.start})"
        ) from None
    return parse_receipt(text, receipt.parent, uv)


def same_place(one: Path, other: Path) -> bool:
    return os.path.normcase(os.path.realpath(one)) == os.path.normcase(
        os.path.realpath(other)
    )


def _quoted(text: str) -> str:
    return f'"{text}"' if " " in text else text
