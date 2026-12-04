"""What several tools use: the project and account filter, and how long listing takes."""

from mcp_gateway.bridge import Agent
from mcp_gateway.operations.speech import folder

# Asking every host for its agents (and about itself first) takes at most this long in all;
# a slower host is named as not answering.
LIST_TIMEOUT_S = 8


class _Wanted:
    """list_agents' project and account filters; reads as their words, e.g. " in webapp"."""

    def __init__(self, project: str | None, account: str | None):
        project, account = (project or "").strip(), (account or "").strip()
        # "webapp/" is webapp; "/" stays, as an absolute path outside every project starts with
        # it. Windows paths are compared with "/" too.
        slashed = project.replace("\\", "/")
        self.project = (slashed.rstrip("/") or slashed).lower() or None
        self.account = account.lower() or None
        words = [f"in {project}"] if project else []
        words += [f"on the {account} account"] if account else []
        self.words = " ".join(words)

    def matches(self, agent: Agent) -> bool:
        if not self.in_project(agent):
            return False
        return self.account is None or (agent.account or "").lower() == self.account

    def in_project(self, agent: Agent) -> bool:
        if self.project is None:
            return True
        # As listed (the project, e.g. "webapp") or as its full path.
        below = self.project if self.project.endswith("/") else f"{self.project}/"
        places = [folder(agent), agent.cwd or ""]
        places = [place.replace("\\", "/").lower() for place in places]
        return any(place == self.project or place.startswith(below) for place in places)

    def __bool__(self) -> bool:
        return bool(self.words)

    def __str__(self) -> str:
        return f" {self.words}" if self.words else ""
