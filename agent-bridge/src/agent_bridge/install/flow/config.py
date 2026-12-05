"""The settings setup writes to the env file, typed: the one place their keys are spelled."""

import os
from dataclasses import dataclass, field

from agent_bridge.install.common import PREFIX, env_text


@dataclass(frozen=True)
class InstallConfig:
    # A secret: left out of repr.
    token: str = field(repr=False)
    roots: tuple[str, ...]
    host: str
    port: int
    name: str
    herdr_bin: str
    claude_config_dir: str
    trust_root: str
    restore_agents: bool
    # "" writes none.
    accounts: str = ""
    # The env file's settings setup doesn't write itself, by value: comments and hand-written
    # quoting don't carry over. They may be secrets too: left out of repr.
    others: tuple[tuple[str, str], ...] = field(default=(), repr=False)

    def values(self) -> dict[str, str]:
        """The env file's settings, in the order it has them."""
        values = {
            f"{PREFIX}TOKEN": self.token,
            f"{PREFIX}ALLOWED_ROOTS": os.pathsep.join(self.roots),
            f"{PREFIX}HOST": self.host,
            f"{PREFIX}PORT": str(self.port),
            f"{PREFIX}NAME": self.name,
            f"{PREFIX}HERDR_BIN": self.herdr_bin,
            # Written even when empty, so the next run knows folder trust was answered.
            f"{PREFIX}CLAUDE_CONFIG_DIR": self.claude_config_dir,
            f"{PREFIX}TRUST_ROOT": self.trust_root,
            f"{PREFIX}RESTORE_AGENTS": "true" if self.restore_agents else "false",
        }
        if self.accounts:
            values[f"{PREFIX}ACCOUNTS"] = self.accounts
        values.update(self.others)
        return values

    def env_text(self) -> str:
        return env_text(self.values())
