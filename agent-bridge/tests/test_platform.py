"""The install `Platform`: which one runs, what it refuses before any question, the service it
builds, and the upgrade's hooks. Never touches a real service manager."""

import ast
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from agent_bridge.infra.exit_codes import ExitCode
from agent_bridge.infra.paths import Paths
from agent_bridge.infra.platform import Os
from agent_bridge.install import flow, linux, macos, upgrade, windows
from agent_bridge.install.linux import LinuxPlatform
from agent_bridge.install.macos import MacPlatform
from agent_bridge.install.platform import Platform, current_platform
from agent_bridge.install.windows import WindowsPlatform

SRC = Path(__file__).parents[1] / "src" / "agent_bridge"

MEMBERS = (
    "os",
    "Options",
    "system",
    "guard",
    "service",
    "setup",
    "uninstall",
    "installs",
    "homebrew_command",
    "left_stopped",
    "stop_for_upgrade",
    "relays",
)


@pytest.mark.parametrize(
    ("sys_platform", "expected"),
    [
        ("darwin", MacPlatform),
        ("linux", LinuxPlatform),
        ("win32", WindowsPlatform),
        ("freebsd14", None),
    ],
)
def test_current_platform_follows_sys_platform(
    monkeypatch: pytest.MonkeyPatch, sys_platform: str, expected: type | None
) -> None:
    monkeypatch.setattr(sys, "platform", sys_platform)

    found = current_platform()

    assert (None if found is None else type(found)) is expected


@pytest.mark.parametrize(
    ("platform", "os"),
    [
        (MacPlatform(), Os.MACOS),
        (LinuxPlatform(), Os.LINUX),
        (WindowsPlatform(), Os.WINDOWS),
    ],
)
def test_each_platform_is_a_platform(platform: object, os: Os) -> None:
    assert isinstance(platform, Platform)
    for member in MEMBERS:
        assert hasattr(platform, member), member
    assert platform.os is os
    assert platform.Options is flow.Options


def test_the_platforms_system_is_the_modules_seam(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(macos, "system", lambda: "the Mac")
    monkeypatch.setattr(linux, "system", lambda: "the Linux host")
    monkeypatch.setattr(windows, "system", lambda: "the PC")

    assert MacPlatform().system() == "the Mac"
    assert LinuxPlatform().system() == "the Linux host"
    assert WindowsPlatform().system() == "the PC"


@dataclass
class Host:
    """Just what the guards ask."""

    home: Path = Path("/home/me")
    found: list[str] = field(default_factory=lambda: ["uv"])
    root: bool = False
    user_manager: bool = True
    owner: str | None = None
    account: str = "PC\\me"

    def installs(self) -> list[str]:
        return self.found

    def is_root(self) -> bool:
        return self.root

    def has_user_manager(self) -> bool:
        return self.user_manager

    def desktop_owner(self) -> str | None:
        return self.owner

    def me(self) -> str:
        return self.account


TWO_INSTALLS = (
    "agent-bridge is installed with both Homebrew and uv; keep one. Remove the other with "
    "brew uninstall agent-bridge, or uv tool uninstall claude-remote-mcp-agent-bridge, then run "
    "agent-bridge setup again: it keeps the settings, the token and the enrollment"
)
OTHER_ACCOUNT = (
    "run this as PC\\owner, whose desktop this is, not as PC\\admin: agent-bridge must run next to "
    "your herdr server. Open PowerShell normally; setup asks for admin rights only for the firewall rule."
)


@pytest.mark.parametrize(
    ("platform", "host", "command", "refusal"),
    [
        (MacPlatform(), Host(found=["Homebrew", "uv"]), "setup", TWO_INSTALLS),
        (MacPlatform(), Host(found=["Homebrew", "uv"]), "uninstall", None),
        (MacPlatform(), Host(found=["uv"]), "setup", None),
        (LinuxPlatform(), Host(user_manager=False), "setup", linux.NO_USER_MANAGER),
        (
            LinuxPlatform(),
            Host(user_manager=False),
            "uninstall",
            linux.NO_USER_MANAGER,
        ),
        (LinuxPlatform(), Host(user_manager=False, root=True), "setup", None),
        (LinuxPlatform(), Host(), "uninstall", None),
        (
            WindowsPlatform(),
            Host(owner="PC\\owner", account="PC\\admin"),
            "setup",
            OTHER_ACCOUNT,
        ),
        (
            WindowsPlatform(),
            Host(owner="PC\\owner", account="PC\\admin"),
            "uninstall",
            OTHER_ACCOUNT,
        ),
        (WindowsPlatform(), Host(owner="pc\\ME", account="PC\\me"), "setup", None),
        (WindowsPlatform(), Host(owner=None), "uninstall", None),
    ],
)
def test_guards_give_todays_refusals(
    platform: Platform, host: Host, command: str, refusal: str | None
) -> None:
    assert platform.guard(host, command) == refusal  # type: ignore[arg-type]


@dataclass
class StubService:
    calls: list[str]
    machine: str = "host"
    runner: str = "service"
    name_fallback: str = "host"
    retries: str = "every 10 s"
    env_file: Path = Path("/nowhere/env")
    state_file: Path = Path("/nowhere/state.json")

    def abandon(self) -> None:
        self.calls.append("abandon")


@dataclass
class StubPlatform:
    """A platform whose guard refuses as told, and whose service records abandon()."""

    refusal: str | None = None
    calls: list[str] = field(default_factory=list)
    os: Os = Os.LINUX
    Options: type[flow.Options] = flow.Options

    def guard(self, system: object, command: str) -> str | None:
        self.calls.append(f"guard {command}")
        return self.refusal

    def service(self, system: object, read: object) -> StubService:
        self.calls.append("service")
        return StubService(self.calls)


def test_setup_puts_back_what_it_stopped_whatever_the_platform(
    tmp_path: Path, capsys
) -> None:
    platform = StubPlatform()
    # Root is refused by flow, after the platform's guard let it through.
    root = Host(home=tmp_path, root=True)

    code = flow.run_setup(platform, flow.Options(), root, lambda: None)  # type: ignore[arg-type]

    assert code == ExitCode.FAILED
    assert platform.calls == ["guard setup", "service", "abandon"]
    assert "error: run as your own user" in capsys.readouterr().err


def test_a_guards_refusal_comes_before_any_service(capsys) -> None:
    platform = StubPlatform(refusal="not here")

    assert flow.run_setup(platform, flow.Options(), Host(), lambda: None) == 1  # type: ignore[arg-type]
    assert flow.run_uninstall(platform, Host()) == 1  # type: ignore[arg-type]

    assert platform.calls == ["guard setup", "guard uninstall"]
    assert capsys.readouterr().err == "error: not here\nerror: not here\n"


def test_setup_writes_the_default_paths_not_the_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, set_home
) -> None:
    # launchd and systemd start serve without AGENT_BRIDGE_ENV_FILE and STATE_FILE.
    monkeypatch.setenv("AGENT_BRIDGE_ENV_FILE", str(tmp_path / "elsewhere" / "env"))
    monkeypatch.setenv(
        "AGENT_BRIDGE_STATE_FILE", str(tmp_path / "elsewhere" / "s.json")
    )
    home = tmp_path / "home"
    set_home(home)

    # Each host's own files, whatever OS the tests run on.
    mac = MacPlatform().service(macos.MacSystem(), lambda: None)
    linux_service = LinuxPlatform().service(linux.LinuxSystem(), lambda: None)

    support = home / "Library" / "Application Support" / "agent-bridge"
    assert mac.env_file == support / "env"
    assert mac.state_file == support / "state.json"
    assert linux_service.env_file == home / ".config" / "agent-bridge" / "env"
    assert linux_service.state_file == (
        home / ".local" / "state" / "agent-bridge" / "state.json"
    )


@dataclass
class HookPlatform:
    """The upgrade's hooks, each recording its call."""

    # Where setup installed agent-bridge's files.
    files: Paths
    calls: list[tuple] = field(default_factory=list)
    os: Os = Os.WINDOWS

    def installs(self) -> list[str]:
        self.calls.append(("installs",))
        return ["uv"]

    def homebrew_command(self) -> str | None:
        self.calls.append(("homebrew_command",))
        return "/opt/homebrew/opt/agent-bridge/bin/agent-bridge"

    def left_stopped(self) -> bool:
        self.calls.append(("left_stopped",))
        return True

    def system(self) -> object:
        self.calls.append(("system",))
        return type("Host", (), {"files": self.files})()

    def stop_for_upgrade(
        self, environment: Path | None, programs: Iterable[str]
    ) -> None:
        self.calls.append(("stop_for_upgrade", environment, tuple(programs)))

    def relays(self, environment: Path | None, programs: Iterable[str]) -> list[str]:
        self.calls.append(("relays", environment, tuple(programs)))
        return ["agent-bridge-statusline.exe (PID 7)"]


def test_the_real_system_asks_its_platform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, set_home
) -> None:
    set_home(tmp_path / "home")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    files = Paths.defaults(
        Os.WINDOWS, tmp_path / "home", {"APPDATA": str(tmp_path / "Roaming")}
    )
    files.env_file.parent.mkdir(parents=True)
    files.env_file.write_text(
        f"AGENT_BRIDGE_CLAUDE_CONFIG_DIR='{(tmp_path / 'agents').as_posix()}'\n",
        encoding="utf-8",
    )
    platform = HookPlatform(files)
    real = upgrade.RealSystem(platform)  # type: ignore[arg-type]
    install = upgrade.Install(
        upgrade.InstallKind.UV,
        "/b/agent-bridge",
        (),
        tmp_path / "tool",
        ("/b/agent-bridge",),
    )

    assert real.os is Os.WINDOWS
    assert real.mac_installs() == ["uv"]
    assert real.homebrew_command() == "/opt/homebrew/opt/agent-bridge/bin/agent-bridge"
    assert real.left_stopped()
    real.stop_bridge(install)
    assert real.relays(install) == ["agent-bridge-statusline.exe (PID 7)"]
    assert [path.resolve() for path in real.relay_configs()] == [
        (tmp_path / "home" / ".claude").resolve(),
        (tmp_path / "agents").resolve(),
    ]
    assert platform.calls == [
        ("installs",),
        ("homebrew_command",),
        ("left_stopped",),
        ("stop_for_upgrade", tmp_path / "tool", ("/b/agent-bridge",)),
        ("relays", tmp_path / "tool", ("/b/agent-bridge",)),
        ("system",),
    ]


def test_an_unknown_os_has_no_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "freebsd14")

    assert upgrade.RealSystem().os is None


# The places that may read sys.platform: a file and the function (or class.method) in it,
# "<module>" for its top level. mypy narrows on sys.platform only where it is read itself.
ALLOWED = {
    ("infra/file_lock.py", "<module>"),
    ("infra/platform.py", "current"),
    ("infra/platform.py", "is_superuser"),
    ("infra/platform.py", "platform_name"),
    ("infra/platform.py", "<module>"),
    ("infra/platform.py", "short_path"),
    ("install/linux.py", "LinuxSystem.user"),
    ("install/macos.py", "MacSystem.domain"),
    ("install/windows/machine/registry.py", "Registry.lasting_settings"),
    ("install/windows/machine/sessions.py", "_session"),
    ("install/windows/machine/sessions.py", "_session_info"),
    ("install/windows/machine/shell.py", "oem"),
}


def sys_platform_reads(source: str) -> list[tuple[str, int]]:
    """Where `source` reads sys.platform, as (scope, line): through `sys` under any name, or
    imported by name with `from sys import platform`."""
    found: list[tuple[str, int]] = []

    def visit(node: ast.AST, scope: str, sys_names: frozenset[str]) -> None:
        for child in ast.iter_child_nodes(node):
            inner = scope
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner = child.name if scope == "<module>" else f"{scope}.{child.name}"
            if isinstance(child, ast.ImportFrom) and child.module == "sys":
                if any(alias.name == "platform" for alias in child.names):
                    found.append((scope, child.lineno))
            elif (
                isinstance(child, ast.Attribute)
                and child.attr == "platform"
                and isinstance(child.value, ast.Name)
                and child.value.id in sys_names
            ):
                found.append((scope, child.lineno))
            visit(child, inner, sys_names)

    tree = ast.parse(source)
    sys_names = frozenset(
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name == "sys"
    )
    visit(tree, "<module>", sys_names)
    return found


def test_sys_platform_reads_finds_each_way_to_read_it() -> None:
    source = (
        "import sys\n"
        "import sys as system\n"
        "from sys import platform\n"
        "WINDOWS = sys.platform == 'win32'\n"
        "class Host:\n"
        "    def name(self):\n"
        "        return system.platform\n"
        "def other(sys):\n"
        "    return platform\n"
    )

    assert sys_platform_reads(source) == [
        ("<module>", 3),
        ("<module>", 4),
        ("Host.name", 7),
    ]


def test_no_sys_platform_outside_the_platform_code() -> None:
    found = []
    used = set()
    for path in sorted(SRC.rglob("*.py")):
        relative = path.relative_to(SRC).as_posix()
        for scope, line in sys_platform_reads(path.read_text(encoding="utf-8")):
            if (relative, scope) in ALLOWED:
                used.add((relative, scope))
            else:
                found.append(f"{relative}:{line} ({scope})")

    assert found == []
    # No place stays allowed after it stops reading sys.platform.
    assert ALLOWED - used == set()
