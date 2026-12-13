"""`mcp-gateway upgrade`: moves the uv tool install to the latest release, also one from git
or a checkout, then runs the new version's setup."""

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from mcp_gateway import cli
from mcp_gateway.cli.setup import PACKAGE

GIT = {
    "url": "https://github.com/example/claude-remote-mcp.git",
    "vcs_info": {"vcs": "git", "commit_id": "abc123", "requested_revision": "main"},
    "subdirectory": "mcp-gateway",
}
CHECKOUT = {"url": "file:///home/me/claude-remote-mcp/mcp-gateway", "dir_info": {}}
EDITABLE = {
    "url": "file:///home/me/claude-remote-mcp/mcp-gateway",
    "dir_info": {"editable": True},
}


class Site:
    """A virtual environment's site-packages with the dist-info folders of the packages given."""

    def __init__(self, environment: Path):
        self.path = environment / "lib" / "python3.12" / "site-packages"
        self.path.mkdir(parents=True)

    def put(self, name: str, version: str, direct_url: dict | None = None) -> None:
        for old in self.path.glob(f"{name.replace('-', '_')}-*.dist-info"):
            for file in old.iterdir():
                file.unlink()
            old.rmdir()
        info = self.path / f"{name.replace('-', '_')}-{version}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
        )
        if direct_url is not None:
            (info / "direct_url.json").write_text(json.dumps(direct_url))


class Upgrade:
    def __init__(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ):
        self.tools = tmp_path / "tools"
        self.bin = tmp_path / "bin"
        self.tool = Site(self.tools / PACKAGE)
        self.service = Site(tmp_path / "service")
        self.capsys = capsys
        self.runs: list[list[str]] = []
        self.uv: str | None = "/usr/bin/uv"
        # What each uv command does to the install, and the code it exits with.
        self.effects: dict[str, Callable[[], int]] = {}
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
        monkeypatch.setattr(
            "mcp_gateway.cli.upgrade.SERVICE_VENV", tmp_path / "service"
        )

    def run(self, command: list[str]) -> int:
        self.runs.append(command)
        effect = self.effects.get(" ".join(command[1:3]))
        return effect() if effect else 0

    def capture(self, command: list[str]) -> str | None:
        return str(self.bin if "--bin" in command else self.tools)

    def __call__(self) -> tuple[int, str]:
        code = cli.main(
            ["upgrade"],
            run=self.run,
            capture=self.capture,
            which=lambda _: self.uv,
        )
        out, err = self.capsys.readouterr()
        return code, out + err

    def releases(self, version: str, code: int = 0) -> Callable[[], int]:
        def effect() -> int:
            self.tool.put(PACKAGE, version)
            return code

        return effect


@pytest.fixture
def upgrade(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> Upgrade:
    return Upgrade(tmp_path, capsys, monkeypatch)


UPGRADE = ["/usr/bin/uv", "tool", "upgrade", PACKAGE]
REINSTALL = ["/usr/bin/uv", "tool", "install", "--reinstall", PACKAGE]


def setup_of(upgrade: Upgrade) -> list[str]:
    return [str(upgrade.bin / "mcp-gateway"), "setup"]


def test_an_install_from_the_index_is_upgraded_then_set_up(upgrade: Upgrade) -> None:
    upgrade.tool.put(PACKAGE, "2.0.0")
    upgrade.effects["tool upgrade"] = upgrade.releases("2.1.0")

    code, out = upgrade()

    assert code == 0
    assert upgrade.runs == [UPGRADE, setup_of(upgrade)]
    assert "mcp-gateway 2.0.0 -> 2.1.0" in out


@pytest.mark.parametrize("origin", [GIT, CHECKOUT, EDITABLE])
def test_an_install_from_elsewhere_is_replaced_with_the_published_package(
    upgrade: Upgrade, origin: dict
) -> None:
    # Same version: uv tool install @latest would keep this build.
    upgrade.tool.put(PACKAGE, "2.1.0", origin)
    upgrade.effects["tool install"] = upgrade.releases("2.1.0")

    code, out = upgrade()

    assert code == 0
    assert upgrade.runs == [REINSTALL, setup_of(upgrade)]
    assert "replacing it with the published package" in out
    assert "mcp-gateway 2.1.0 -> 2.1.0" in out


def test_says_where_a_git_install_came_from(upgrade: Upgrade) -> None:
    upgrade.tool.put(PACKAGE, "2.1.0", GIT)
    upgrade.effects["tool install"] = upgrade.releases("2.1.0")

    _, out = upgrade()

    assert f"installed from {GIT['url']}@abc123;" in out


@pytest.mark.parametrize(
    ("origin", "back"),
    [
        (
            GIT,
            f"uv tool install --reinstall '{PACKAGE} @ git+{GIT['url']}@abc123#subdirectory=mcp-gateway'",
        ),
        (
            EDITABLE,
            "uv tool install --reinstall --editable /home/me/claude-remote-mcp/mcp-gateway",
        ),
    ],
)
def test_says_how_to_go_back_when_the_release_is_older(
    upgrade: Upgrade, origin: dict, back: str
) -> None:
    upgrade.tool.put(PACKAGE, "2.2.0.dev0", origin)
    upgrade.effects["tool install"] = upgrade.releases("2.1.0")

    code, out = upgrade()

    assert code == 0
    assert f"older than the 2.2.0.dev0 you had. To go back: {back}, then" in out
    assert upgrade.runs[-1] == setup_of(upgrade)


def test_up_to_date_with_the_service_on_it_does_nothing_more(
    upgrade: Upgrade,
) -> None:
    upgrade.tool.put(PACKAGE, "2.1.0")
    upgrade.service.put(PACKAGE, "2.1.0")

    code, out = upgrade()

    assert code == 0
    assert upgrade.runs == [UPGRADE]
    assert "up to date (2.1.0)" in out


def test_up_to_date_sets_up_a_service_on_other_packages(upgrade: Upgrade) -> None:
    # E.g. upgraded by hand without setup, or only a dependency moved.
    upgrade.tool.put(PACKAGE, "2.1.0")
    upgrade.tool.put("httpx", "0.29.0")
    upgrade.service.put(PACKAGE, "2.1.0")
    upgrade.service.put("httpx", "0.28.0")

    code, out = upgrade()

    assert code == 0
    assert upgrade.runs == [UPGRADE, setup_of(upgrade)]
    assert "The service runs other packages" in out


def test_a_failed_uv_tool_upgrade_falls_back_to_a_reinstall(upgrade: Upgrade) -> None:
    upgrade.tool.put(PACKAGE, "2.0.0")
    upgrade.effects["tool upgrade"] = lambda: 2
    upgrade.effects["tool install"] = upgrade.releases("2.1.0")

    code, out = upgrade()

    assert code == 0
    assert upgrade.runs == [UPGRADE, REINSTALL, setup_of(upgrade)]
    assert "reinstalling the package instead" in out


def test_a_failed_upgrade_doesnt_run_setup(upgrade: Upgrade) -> None:
    upgrade.tool.put(PACKAGE, "2.1.0", GIT)
    upgrade.effects["tool install"] = lambda: 2

    code, out = upgrade()

    assert code == 1
    assert upgrade.runs == [REINSTALL]
    assert "The upgrade failed" in out
    assert "mcp-gateway 2.1.0 is still installed" in out


def test_exits_with_setups_code(upgrade: Upgrade) -> None:
    upgrade.tool.put(PACKAGE, "2.0.0")
    upgrade.effects["tool upgrade"] = upgrade.releases("2.1.0")
    upgrade.effects["setup"] = lambda: 3

    code, _ = upgrade()

    assert code == 3


def test_refuses_without_a_uv_tool_install(upgrade: Upgrade) -> None:
    code, out = upgrade()

    assert code == 1
    assert upgrade.runs == []
    assert f"uv tool install {PACKAGE}" in out


def test_refuses_without_uv(upgrade: Upgrade) -> None:
    upgrade.uv = None

    code, out = upgrade()

    assert code == 1
    assert "Can't find uv" in out


def test_refuses_to_run_as_root(
    upgrade: Upgrade, monkeypatch: pytest.MonkeyPatch
) -> None:
    upgrade.tool.put(PACKAGE, "2.0.0")
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)

    code, out = upgrade()

    assert code == 1
    assert upgrade.runs == []
    assert "without sudo" in out


def test_is_for_linux_only(upgrade: Upgrade, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")

    code, out = upgrade()

    assert code == 1
    assert "Debian-based Linux" in out
