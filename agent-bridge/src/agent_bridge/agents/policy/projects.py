"""Projects: the folders directly under the allowed roots."""

from pathlib import Path

from agent_bridge.agents.policy.access import Access
from agent_bridge.api.errors import BridgeError
from agent_bridge.names import is_project_name


class Projects:
    def __init__(self, access: Access):
        self.access = access

    def find(self, name: str) -> Path | None:
        """The folder `name` under the first allowed root that has one, if `name` is a
        plain folder name."""
        if not is_project_name(name):
            return None
        for root in self.access.roots:
            # Resolved and checked again: a link in a root may point out of every root.
            # Not found either: a name too long for the file system (OSError), or a symlink
            # loop (RuntimeError before Python 3.13).
            try:
                folder = (root / name).resolve()
                if self.access.is_allowed(folder) and folder.is_dir():
                    return folder
            except (OSError, RuntimeError):
                continue
        return None

    def folder(self, project: str) -> Path:
        """The folder `project` names: an absolute path as given, or a folder name under
        the first allowed root that has it."""
        if Path(project).is_absolute():
            return self.access.allowed_folder(project)
        if not is_project_name(project):
            raise BridgeError(
                422,
                "bad_project",
                'Give the project as one folder name, like "webapp", or as an absolute path.',
            )
        folder = self.find(project)
        if folder is None:
            roots = " or ".join(str(root) for root in self.access.roots)
            raise BridgeError(
                404,
                "project_not_found",
                f"There is no project named {project!r} in {roots}.",
            )
        return folder
