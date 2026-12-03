import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def no_settings_from_the_shell(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # Settings reads AGENT_BRIDGE_* even when built directly; keep the caller's own out,
    # and their env and state files too.
    for name in list(os.environ):
        if name.startswith("AGENT_BRIDGE_"):
            monkeypatch.delenv(name)
    files = tmp_path_factory.mktemp("agent-bridge-files")
    monkeypatch.setenv("AGENT_BRIDGE_ENV_FILE", str(files / "env"))
    monkeypatch.setenv("AGENT_BRIDGE_STATE_FILE", str(files / "state.json"))
    # Setup and uninstall edit herdr's config; never the caller's own.
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(files / "herdr-config.toml"))


@pytest.fixture
def set_home(monkeypatch: pytest.MonkeyPatch) -> Callable[[Path], None]:
    """Point `Path.home()` at a folder: HOME on macOS and Linux, USERPROFILE on Windows."""

    def set_home(path: Path) -> None:
        monkeypatch.setenv("HOME", str(path))
        monkeypatch.setenv("USERPROFILE", str(path))

    return set_home


@pytest.fixture
def symlink() -> Callable[[Path, Path], None]:
    """Make `link` point at `target`. Windows allows symlinks only with Developer Mode or
    admin rights (CI has them); without, a folder gets a junction, which paths resolve
    through the same way, and a file skips the test."""

    def symlink(link: Path, target: Path) -> None:
        try:
            link.symlink_to(target, target_is_directory=target.is_dir())
        except OSError as error:
            if sys.platform != "win32" or error.winerror != 1314:
                raise
            if not target.is_dir():
                pytest.skip(
                    "symlinks to files need Developer Mode or admin rights on Windows"
                )
            import _winapi

            _winapi.CreateJunction(str(target), str(link))

    return symlink


@pytest.fixture(autouse=True)
def no_real_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    """`agent-bridge setup` and `uninstall` through cli.main would install or remove the real
    service of whoever runs the tests: they get a system that refuses. Tests pass a fake one."""

    def refuse() -> None:
        raise AssertionError(
            "a test reached the real system's setup or uninstall; pass a fake system"
        )

    from agent_bridge.install import linux, macos, windows

    monkeypatch.setattr(macos, "system", refuse)
    monkeypatch.setattr(linux, "system", refuse)
    monkeypatch.setattr(windows, "system", refuse)
