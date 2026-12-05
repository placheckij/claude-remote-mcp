"""Where agent-bridge's files are, and where herdr's and Claude's default configs are."""

import functools
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from agent_bridge.infra.platform import Os, current

APP = "agent-bridge"


Home = Callable[[], Path]


@dataclass(frozen=True)
class Paths:
    """Each path is looked up the first time it is read, then kept: where the home folder
    can't be found, the paths that don't need it still work. `kind` None is any OS but the
    three, which keep their files as Linux does; `overrides` applies AGENT_BRIDGE_ENV_FILE
    and AGENT_BRIDGE_STATE_FILE."""

    kind: Os | None
    # Left out of repr, eq and hash: the environment may hold the token, and isn't hashable.
    home: Home = field(repr=False, compare=False)
    environ: Mapping[str, str] = field(repr=False, compare=False)
    overrides: bool

    @functools.cached_property
    def env_file(self) -> Path:
        if self.overrides and (override := self.environ.get("AGENT_BRIDGE_ENV_FILE")):
            return Path(override)
        return _env_default(self.kind, self.home, self.environ)

    @functools.cached_property
    def state_file(self) -> Path:
        if self.overrides and (override := self.environ.get("AGENT_BRIDGE_STATE_FILE")):
            return Path(override)
        return _state_default(self.kind, self.home, self.environ)

    @functools.cached_property
    def herdr_configs(self) -> tuple[Path, ...]:
        """The config files herdr may read, the first one it reads first."""
        return _herdr_configs(self.kind, self.home, self.environ)

    @functools.cached_property
    def claude_config(self) -> Path:
        """Claude Code's default config folder, which setup never writes to."""
        return self.home() / ".claude"

    @property
    def agents_file(self) -> Path:
        return self.agents_beside(self.state_file)

    @staticmethod
    def agents_beside(state_file: Path) -> Path:
        """agents.json sits beside the state file, wherever that is: for a caller that has
        the state file but no Paths, such as setup's service."""
        return state_file.with_name("agents.json")

    @classmethod
    def defaults(
        cls, kind: Os | None, home: Path, environ: Mapping[str, str]
    ) -> "Paths":
        """Where setup puts the files: no AGENT_BRIDGE_* override applies."""
        return cls(kind, lambda: home, environ, overrides=False)

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> "Paths":
        """Where this process finds the files: the defaults of this OS and user, unless
        AGENT_BRIDGE_ENV_FILE or AGENT_BRIDGE_STATE_FILE says otherwise."""
        return cls(
            current(), Path.home, os.environ if environ is None else environ, True
        )


# One at a time, for a caller that holds no Paths: each looks up the home folder only when
# its answer needs it, so where home can't be found, an override still works.
def env_file(environ: Mapping[str, str] | None = None) -> Path:
    return Paths.from_environment(environ).env_file


def state_file(environ: Mapping[str, str] | None = None) -> Path:
    return Paths.from_environment(environ).state_file


def agents_file(environ: Mapping[str, str] | None = None) -> Path:
    return Paths.from_environment(environ).agents_file


def herdr_configs(environ: Mapping[str, str] | None = None) -> tuple[Path, ...]:
    return Paths.from_environment(environ).herdr_configs


def _env_default(os: Os | None, home: Home, environ: Mapping[str, str]) -> Path:
    if os is Os.MACOS:
        return home() / "Library" / "Application Support" / APP / "env"
    if os is Os.WINDOWS:
        return _windows_folder(environ, home, "APPDATA", "Roaming") / APP / "env"
    return home() / ".config" / APP / "env"


def _state_default(os: Os | None, home: Home, environ: Mapping[str, str]) -> Path:
    if os is Os.MACOS:
        return home() / "Library" / "Application Support" / APP / "state.json"
    if os is Os.WINDOWS:
        folder = _windows_folder(environ, home, "LOCALAPPDATA", "Local")
        return folder / APP / "state.json"
    return home() / ".local" / "state" / APP / "state.json"


def _windows_folder(
    environ: Mapping[str, str], home: Home, variable: str, below_app_data: str
) -> Path:
    value = environ.get(variable)
    return Path(value) if value else home() / "AppData" / below_app_data


def _herdr_configs(
    os: Os | None, home: Home, environ: Mapping[str, str]
) -> tuple[Path, ...]:
    """HERDR_CONFIG_PATH, else $XDG_CONFIG_HOME/herdr/config.toml, else
    ~/.config/herdr/config.toml (%APPDATA%\\herdr\\config.toml on Windows, which honours
    XDG_CONFIG_HOME too). herdr's server reads the one its own environment points at, e.g. a
    launch agent's, systemd unit's or scheduled task's without XDG_CONFIG_HOME, which setup
    can't see: with XDG_CONFIG_HOME set elsewhere, both."""
    if path := environ.get("HERDR_CONFIG_PATH"):
        return (Path(path),)
    if os is Os.WINDOWS:
        default = Path(environ.get("APPDATA") or home() / "AppData" / "Roaming")
    else:
        default = home() / ".config"
    candidates = [default / "herdr" / "config.toml"]
    # The XDG spec ignores a relative one.
    if (xdg := environ.get("XDG_CONFIG_HOME")) and Path(xdg).is_absolute():
        candidates.insert(0, Path(xdg) / "herdr" / "config.toml")
    paths: list[Path] = []
    for candidate in candidates:
        if not any(candidate.resolve() == other.resolve() for other in paths):
            paths.append(candidate)
    return tuple(paths)
