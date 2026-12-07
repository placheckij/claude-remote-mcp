"""Mark a project folder as trusted in Claude Code's config before starting an agent.

Claude Code keeps folder trust in `<config dir>/.claude.json` under
`projects[<path>].hasTrustDialogAccepted`. Without it, a new agent sits on the trust
dialog whose default answer is "No, exit". A trusted parent is not enough: Claude Code
still showed the dialog in a subfolder of one, so the folder's own key is always written.

Claude Code looks a folder up by the exact string of its working folder with "/"
separators: `/Users/me/app` on macOS, `C:/Users/me/app` on Windows, where a
`C:\\Users\\me\\app` or `c:/Users/me/app` key is ignored. Agents start in the resolved
folder, so the key is that folder's path with "/": its real casing and an upper-case
drive letter.

Guard rails: only a separate config dir (CLAUDE_CONFIG_DIR) is ever written (never the default
`~/.claude.json` or `~/.claude/`), and only the exact folder being started is trusted,
and only when it lies under the trust root.
"""

import asyncio
import json
from pathlib import Path

from agent_bridge.agents.errors import TrustRefused
from agent_bridge.claude_config import CONFIG_FILE, is_default_config, is_inside
from agent_bridge.infra.atomic import CLAUDE_SETTINGS, write_atomic


class TrustError(Exception):
    pass


def trust_folder(config_dir: Path, folder: Path, trust_root: Path) -> bool:
    """Trust `folder` unless it already is. Returns True if it wrote."""
    config_dir = config_dir.expanduser().resolve()
    folder = folder.expanduser().resolve()
    trust_root = trust_root.expanduser().resolve()
    if is_default_config(config_dir):
        raise TrustError(f"refusing to edit the default Claude config in {config_dir}")
    if not (folder.is_relative_to(trust_root) or is_inside(folder, trust_root)):
        raise TrustError(f"{folder} is outside the trust root {trust_root}")

    # Resolved, so a symlinked file is updated where it lives instead of being replaced by
    # a copy (is_default_config has already refused a link to ~/.claude.json).
    path = (config_dir / CONFIG_FILE).resolve()
    try:
        # UTF-8 as Claude Code writes it, whatever the system's code page: read as cp1250
        # (Polish Windows), every non-ASCII path in the file would be garbled.
        config = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise TrustError(
            f"{config_dir} has no Claude login yet ({CONFIG_FILE} is missing). Run "
            f"CLAUDE_CONFIG_DIR={config_dir} claude once on the agent host and log in."
        ) from None
    except ValueError:
        raise TrustError(
            f"{path} is not valid JSON, so folder trust was not written"
        ) from None
    # Claude Code may leave null where an object is expected; treat it as empty.
    projects = config.get("projects") or {}
    config["projects"] = projects
    # Only the exact key counts. On Windows a `c:/…` key (from a session started in VS
    # Code) or a `C:\…` one (from older bridges) is ignored by Claude Code, so the exact
    # key is written next to it.
    key = project_key(folder)
    entry = projects.get(key)
    if isinstance(entry, dict) and entry.get("hasTrustDialogAccepted"):
        return False

    projects[key] = {**(entry or {}), "hasTrustDialogAccepted": True}
    _replace_atomically(path, json.dumps(config, indent=2))
    return True


def project_key(folder: Path) -> str:
    """The key Claude Code reads a resolved `folder`'s settings from."""
    return folder.as_posix()


def _replace_atomically(path: Path, content: str) -> None:
    # Running Claude sessions rewrite this file too; write a sibling and rename so a
    # reader never sees a half-written config.
    write_atomic(path, content.encode("utf-8"), CLAUDE_SETTINGS)


class Trust:
    """Whether and how folders are trusted in the agents' Claude config."""

    def __init__(self, trust_root: Path | None):
        self.trust_root = trust_root
        # Resolved once: in_root runs on the event loop.
        self._resolved_root = (
            trust_root.expanduser().resolve() if trust_root is not None else None
        )

    def in_root(self, folder: Path) -> bool:
        return self._resolved_root is not None and folder.is_relative_to(
            self._resolved_root
        )

    async def ensure(self, folder: Path, config_dir: Path | None) -> None:
        """Trust `folder` in `config_dir` when it lies under the trust root; TrustRefused
        when that can't be done."""
        if not self.trust_root or not self.in_root(folder):
            return
        # An account on Claude Code's default config (e.g. the user's own work login) is
        # never edited: its folders must be trusted by hand, and if one isn't, the start
        # stops at the trust dialog (folder_not_trusted) instead.
        if config_dir is None:
            return
        try:
            await asyncio.to_thread(trust_folder, config_dir, folder, self.trust_root)
        except TrustError as error:
            raise TrustRefused(str(error)) from error

    def untrusted_message(self, folder: Path, config_dir: Path | None) -> str:
        """Why Claude Code doesn't trust `folder`, and what would fix it."""
        head = f"Claude Code does not trust {folder}, so the agent was not started."
        if self.trust_root is None:
            return (
                f"{head} Automatic trust is off: trust the folder once by opening Claude Code "
                "there, or set AGENT_BRIDGE_TRUST_ROOT and AGENT_BRIDGE_CLAUDE_CONFIG_DIR."
            )
        if config_dir is None:
            return (
                f"{head} Its account uses Claude Code's default config, which agent-bridge "
                "never edits: trust the folder once by opening Claude Code there."
            )
        if not self.in_root(folder):
            return (
                f"{head} It is outside the trust root {self.trust_root}: trust it once "
                "by opening Claude Code there."
            )
        return (
            f"{head} It is trusted in {config_dir / CONFIG_FILE}, yet Claude Code still showed "
            "the trust dialog: check the folder's entry there, or trust it once by opening "
            "Claude Code there."
        )
