"""The Claude logins agents run on: which one a folder, a config or a process belongs to."""

import os
from collections.abc import Mapping
from pathlib import Path

from agent_bridge.agents.errors import UnknownAccount
from agent_bridge.infra.paths import Paths
from agent_bridge.saved.models import SavedAgent
from agent_bridge.settings import Account, Settings


class Accounts:
    def __init__(
        self, accounts: Mapping[str, Account], default_config_dir: Path | None
    ):
        self.accounts = accounts
        # The agents' own config (AGENT_BRIDGE_CLAUDE_CONFIG_DIR), for those no account
        # applies to; None leaves Claude Code on its default.
        self.default_config_dir = default_config_dir

    @classmethod
    def from_settings(cls, settings: Settings) -> "Accounts":
        return cls(settings.accounts, settings.claude_config_dir)

    def names(self) -> list[str]:
        return sorted(self.accounts)

    def for_folder(self, folder: Path) -> str | None:
        """The account whose folders hold `folder` most closely, if any."""
        matches = [
            (len(root.parts), name)
            for name, account in self.accounts.items()
            for root in account.folders
            if folder.is_relative_to(root)
        ]
        return max(matches)[1] if matches else None

    def using(self, config_dir: Path | None) -> str | None:
        """The one account on `config_dir` (None: Claude Code's default config), if exactly
        one is."""
        same = [
            name
            for name, account in self.accounts.items()
            if _same_config(account.config_dir, config_dir)
        ]
        return same[0] if len(same) == 1 else None

    def choose(self, folder: Path, asked: str | None) -> tuple[str | None, Path | None]:
        """The account to start in `folder` with and its config dir: the one asked for,
        else the one whose folders hold it, else AGENT_BRIDGE_CLAUDE_CONFIG_DIR (named after
        the account with that config dir, if one has it)."""
        accounts = self.accounts
        if asked is not None:
            name = asked.strip().lower()
            if name not in accounts:
                known = (
                    f"The accounts are {', '.join(sorted(accounts))}."
                    if accounts
                    else "No accounts are set up (AGENT_BRIDGE_ACCOUNTS)."
                )
                raise UnknownAccount(
                    f"There is no account named {asked!r}. {known}",
                )
            return name, accounts[name].config_dir
        owner = self.for_folder(folder)
        if owner is not None:
            return owner, accounts[owner].config_dir
        config_dir = self.default_config_dir
        return self.using(config_dir), config_dir

    def config_dir_of(self, saved: SavedAgent) -> Path | None:
        """The CLAUDE_CONFIG_DIR `saved` is restarted with; None for Claude Code's default."""
        if saved.config_dir_unknown:
            # Its environment couldn't be read: the account it would get if started now.
            account = self.for_folder(Path(saved.cwd))
            return (
                self.accounts[account].config_dir
                if account is not None
                else self.default_config_dir
            )
        return Path(saved.config_dir) if saved.config_dir is not None else None

    def of_environ(self, environ: Mapping[str, str]) -> str | None:
        """The account a Claude Code process with `environ` runs on, from its
        CLAUDE_CONFIG_DIR."""
        config_dir = environ.get("CLAUDE_CONFIG_DIR")
        if not config_dir:
            return self.using(None)
        # A relative one is relative to wherever that claude was started, unknown here.
        return self.using(Path(config_dir)) if Path(config_dir).is_absolute() else None

    def configs(self) -> list[Path]:
        """Every Claude config an agent here may run on: the agents', each account's, the default."""
        default = Paths.from_environment().claude_config
        configs = [
            self.default_config_dir,
            *(a.config_dir for a in self.accounts.values()),
            None,
        ]
        return list(dict.fromkeys(config or default for config in configs))


def claude_env(config_dir: Path | None) -> dict[str, str]:
    return {} if config_dir is None else {"CLAUDE_CONFIG_DIR": str(config_dir)}


def _same_config(one: Path | None, other: Path | None) -> bool:
    """Whether two config dirs are the same folder, however spelled (case, links). None,
    Claude Code's default config, is only itself: it logs in with ~/.claude.json, while a
    CLAUDE_CONFIG_DIR, even ~/.claude, uses the .claude.json inside it."""
    if one is None or other is None:
        return one is other
    one, other = one.expanduser(), other.expanduser()
    try:
        return one.resolve() == other.resolve() or os.path.samefile(one, other)
    except (
        OSError,
        RuntimeError,
    ):  # one missing, or a link loop (RuntimeError before 3.13)
        return one == other
