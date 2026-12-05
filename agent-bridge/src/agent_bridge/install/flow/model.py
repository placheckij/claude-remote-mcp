"""What setup works with: its options, what a host and its service do, what is
installed already, the answers to its questions, the plan setup carries out, what a service's
check found, and what setup did since deciding."""

import argparse
from collections.abc import Iterable
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Protocol

from agent_bridge.infra.paths import Paths
from agent_bridge.install.common import (
    PREFIX,
)
from agent_bridge.install.flow.config import InstallConfig
from agent_bridge.state import Gateway

# The AGENT_BRIDGE_* settings setup writes; the env file's others are kept.
MANAGED = (
    "TOKEN",
    "ALLOWED_ROOTS",
    "HOST",
    "PORT",
    "NAME",
    "HERDR_BIN",
    "CLAUDE_CONFIG_DIR",
    "TRUST_ROOT",
    "ACCOUNTS",
    "RESTORE_AGENTS",
)


@dataclass(frozen=True)
class Options:
    """The values passed in. None keeps the installed one, else asks for it (or finds it); ""
    for the optional ones is none."""

    roots: str | None = None
    name: str | None = None
    host: str | None = None
    port: str | None = None
    herdr_bin: str | None = None
    claude_config_dir: str | None = None
    trust_root: str | None = None
    enrollment: str | None = None
    accounts: str | None = None
    rotate_token: bool = False
    # A service (a task, a launch agent) that starts herdr's server; None keeps what is installed.
    herdr_service: bool | None = None
    # agent-bridge brings agents back after herdr restarts, instead of herdr; None keeps what
    # is installed (else on).
    restore_agents: bool | None = None

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> "Options":
        return cls(
            **{
                field.name: getattr(args, field.name)
                for field in fields(cls)
                if hasattr(args, field.name)
            }
        )


class System(Protocol):
    """What setup asks of the host, whatever runs the service; tests replace it."""

    home: Path
    # Where setup puts agent-bridge's files, and where herdr's and Claude's default configs
    # are: the defaults of the OS the host runs.
    files: Paths

    def is_root(self) -> bool: ...
    def in_checkout(self) -> bool: ...
    # Runs from an environment uv cleans away, as uvx's.
    def in_uv_cache(self) -> bool: ...
    def hostname(self) -> str: ...
    # The agent-bridge the service runs.
    def command(self) -> str: ...
    def lan_address(self) -> str | None: ...
    def has_address(self, address: str) -> bool: ...
    # Who listens on `port`, or None when nothing does.
    def port_holder(self, port: int) -> str | None: ...
    # Whether the service is what listens on `port`.
    def serves(self, port: int) -> bool: ...
    def find_herdr(self) -> str | None: ...
    # Runs the installed agent-bridge with no AGENT_BRIDGE_* in its environment, as the
    # service would; its output, stderr included, is returned when captured, else shown.
    def bridge(self, *args: str, capture: bool = False) -> tuple[int, str]: ...
    # Runs `herdr integration install claude` for the Claude config `config_dir`; its exit
    # code and output.
    def herdr_integration(self, binary: str, config_dir: Path) -> tuple[int, str]: ...
    def sleep(self, seconds: float) -> None: ...


@dataclass(frozen=True)
class Installed:
    """The settings an install left, in the env file. Keys are upper case, the last one
    winning, as the bridge reads them."""

    source: str  # "env_file", or "" for no install
    # Holds the token, and maybe other secrets: left out of repr.
    values: dict[str, str | None] = field(repr=False)

    def get(self, key: str) -> str:
        return self.values.get(f"{PREFIX}{key}") or ""

    def answered(self, key: str) -> bool:
        """Whether an earlier run set it, even to nothing."""
        return f"{PREFIX}{key}" in self.values

    def others(self) -> dict[str, str]:
        """The settings setup doesn't write itself, by value: comments and hand-written
        quoting don't carry over."""
        managed = {f"{PREFIX}{key}" for key in MANAGED}
        return {
            key: value
            for key, value in self.values.items()
            if value is not None and key not in managed
        }


@dataclass(frozen=True)
class Answers:
    """Each setting as passed in, installed, asked for or found, checked; and what the gateway
    said of this host."""

    roots: tuple[str, ...]
    name: str
    host: str
    port: int
    herdr_bin: str
    claude_config_dir: str
    trust_root: str
    # What to say at the end about logging in to Claude in the agents' config, or "".
    login_hint: str
    # "" for none.
    accounts: str
    restore_agents: bool
    # The gateway said it has no record of this host with the installed token.
    gone: bool
    # The gateway this host is enrolled with, as the state file has it after the check.
    enrolled: Gateway | None


@dataclass(frozen=True)
class Plan:
    """What setup decided before changing anything."""

    config: InstallConfig
    login_hint: str
    # A secret: left out of repr.
    installed_token: str = field(repr=False)
    new_token: bool
    rotate: bool
    # The name the gateway has this host as, when it confirmed it (or couldn't be asked).
    enrolled_as: str
    # The gateway said it has no record of this host with the installed token.
    gone: bool
    # A new name, to rename on the gateway with the installed token.
    rename: bool

    @property
    def name(self) -> str:
        return self.config.name


@dataclass
class Progress:
    """What setup did since deciding: the settings as written now, and what it did with the
    gateway."""

    config: InstallConfig
    enrollment: str = ""
    renamed: str = ""
    # Renamed on the gateway, but the state file still has the old name.
    unsaved_name: str = ""

    def renaming(self, plan: Plan) -> bool:
        """A new name the gateway doesn't have yet."""
        return (
            bool(plan.enrolled_as)
            and self.config.name != plan.enrolled_as
            and not self.renamed
        )


@dataclass(frozen=True)
class ServiceFacts:
    """What a service's check found, before anything changes."""

    # A service (a task, a launch agent, a unit) starts herdr's server.
    herdr_service: bool
    # What to say at the end about logging in to Claude in the agents' config, or "".
    login_hint: str


@dataclass
class Enrolled:
    now: bool = False
    # The gateway took it, but the state file couldn't be saved.
    gateway_took: bool = False
    # A name the gateway has for another host, that no other name was given for.
    name_taken: str = ""


class Service(Protocol):
    """A platform's service: where its settings are, and how it is installed, started and
    removed."""

    # This kind of host in messages, as in "this Mac's LAN address".
    machine: str
    # What runs agent-bridge, as in "the launch agent must run an installed one".
    runner: str
    # The name's start when the hostname doesn't start with a letter.
    name_fallback: str
    # How often a bridge that can't listen yet tries again, as in "retries every 10 s".
    retries: str

    @property
    def env_file(self) -> Path: ...
    @property
    def state_file(self) -> Path: ...

    # Refuses what this platform can't install, and says what it found; nothing has changed
    # yet.
    def check(self, plan: Plan, options: Options) -> ServiceFacts: ...
    # Right before the env file is written, e.g. to stop a service that holds files open.
    def prepare(self) -> None: ...
    # When setup stops after prepare(), e.g. to put back what it stopped.
    def abandon(self) -> None: ...
    # Installs the service, once the env file is written.
    def install(self, config: InstallConfig, facts: ServiceFacts) -> None: ...
    # (Re)starts the service with the env file as it is, which has `config`.
    def start(self, config: InstallConfig) -> None: ...
    # The first lines of the summary: where it listens, when it starts, where its log is.
    def done(
        self, url: str, config: InstallConfig, facts: ServiceFacts
    ) -> list[str]: ...
    # Stops and removes the service, and its files but the env and state files.
    def remove(self) -> None: ...
    # The folders the env and state files are in, removed when nothing else is left there.
    def folders(self) -> Iterable[Path]: ...
