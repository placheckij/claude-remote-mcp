"""Where agent-bridge's files are, and where herdr's config is."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from agent_bridge.infra.platform import Os, current

APP = "agent-bridge"


@dataclass(frozen=True)
class Paths:
    env_file: Path
    state_file: Path
    # The config files herdr may read, the first one it reads first.
    herdr_configs: tuple[Path, ...]

    @property
    def agents_file(self) -> Path:
        return self.state_file.with_name("agents.json")

    @classmethod
    def defaults(cls, os: Os | None, home: Path, environ: Mapping[str, str]) -> "Paths":
        """Where setup puts the files: no AGENT_BRIDGE_* override applies. `os` None is any OS
        but the three, which keep their files as Linux does."""
        if os is Os.MACOS:
            folder = home / "Library" / "Application Support" / APP
            env_file, state_file = folder / "env", folder / "state.json"
        elif os is Os.WINDOWS:
            env_file = (
                _windows_folder(environ, home, "APPDATA", "Roaming") / APP / "env"
            )
            state_file = (
                _windows_folder(environ, home, "LOCALAPPDATA", "Local")
                / APP
                / "state.json"
            )
        else:
            env_file = home / ".config" / APP / "env"
            state_file = home / ".local" / "state" / APP / "state.json"
        return cls(env_file, state_file, _herdr_configs(os, home, environ))

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> "Paths":
        """Where this process finds the files: the defaults of this OS and user, unless
        AGENT_BRIDGE_ENV_FILE or AGENT_BRIDGE_STATE_FILE says otherwise."""
        if environ is None:
            environ = os.environ
        found = cls.defaults(current(), Path.home(), environ)
        env_file, state_file = (
            environ.get("AGENT_BRIDGE_ENV_FILE"),
            environ.get("AGENT_BRIDGE_STATE_FILE"),
        )
        return cls(
            Path(env_file) if env_file else found.env_file,
            Path(state_file) if state_file else found.state_file,
            found.herdr_configs,
        )


def _windows_folder(
    environ: Mapping[str, str], home: Path, variable: str, below_app_data: str
) -> Path:
    value = environ.get(variable)
    return Path(value) if value else home / "AppData" / below_app_data


def _herdr_configs(
    os: Os | None, home: Path, environ: Mapping[str, str]
) -> tuple[Path, ...]:
    """HERDR_CONFIG_PATH, else $XDG_CONFIG_HOME/herdr/config.toml, else
    ~/.config/herdr/config.toml (%APPDATA%\\herdr\\config.toml on Windows, which honours
    XDG_CONFIG_HOME too). herdr's server reads the one its own environment points at, e.g. a
    launch agent's, systemd unit's or scheduled task's without XDG_CONFIG_HOME, which setup
    can't see: with XDG_CONFIG_HOME set elsewhere, both."""
    if path := environ.get("HERDR_CONFIG_PATH"):
        return (Path(path),)
    if os is Os.WINDOWS:
        default = Path(environ.get("APPDATA") or home / "AppData" / "Roaming")
    else:
        default = home / ".config"
    candidates = [default / "herdr" / "config.toml"]
    # The XDG spec ignores a relative one.
    if (xdg := environ.get("XDG_CONFIG_HOME")) and Path(xdg).is_absolute():
        candidates.insert(0, Path(xdg) / "herdr" / "config.toml")
    paths: list[Path] = []
    for candidate in candidates:
        if not any(candidate.resolve() == other.resolve() for other in paths):
            paths.append(candidate)
    return tuple(paths)
