"""Which folders and agents the API may act on: those under the allowed roots."""

from collections.abc import Iterable
from pathlib import Path

from agent_bridge.agents.errors import (
    AgentNotAllowed,
    NotADirectory,
    PathNotAllowed,
)


class Access:
    def __init__(self, allowed_roots: Iterable[Path]):
        self.roots = tuple(allowed_roots)

    def is_allowed(self, path: Path) -> bool:
        try:
            resolved = path.expanduser().resolve()
        except (OSError, RuntimeError):  # a link loop, a path too long
            return False
        return any(resolved.is_relative_to(root) for root in self.roots)

    def allowed_folder(self, cwd: str) -> Path:
        """`cwd` resolved (a leading ~ is the home folder), if it is a folder under an
        allowed root."""
        folder = Path(cwd).expanduser().resolve()
        if not self.is_allowed(folder):
            raise PathNotAllowed(f"{folder} is outside the allowed roots")
        if not folder.is_dir():
            raise NotADirectory(f"{folder} is not a directory")
        return folder

    def check_controllable(self, agent_id: str, cwd: str | None) -> None:
        """Every herdr agent can be read, but only those working under the allowed roots
        may be prompted, answered, renamed or stopped."""
        if not cwd or not self.is_allowed(Path(cwd)):
            raise AgentNotAllowed(
                f"Agent {agent_id} works in {cwd or 'an unknown folder'}, outside the "
                "allowed folders, so it can be read but not prompted, answered, renamed or "
                "stopped.",
            )
