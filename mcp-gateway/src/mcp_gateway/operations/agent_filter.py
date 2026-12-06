"""Which agents list_agents and emergency_broadcast are about: their project and account
filters. How a filter is said is speech.filter_words'."""

from mcp_gateway.bridge import Agent
from mcp_gateway.operations.speech import folder


class AgentFilter:
    """Agents in `project` (as listed, or by full path) on `account`; None for any."""

    def __init__(self, project: str | None, account: str | None = None):
        project, account = (project or "").strip(), (account or "").strip()
        # "webapp/" is webapp; "/" stays, as an absolute path outside every project starts with
        # it. Windows paths are compared with "/" too.
        slashed = project.replace("\\", "/")
        self.project = (slashed.rstrip("/") or slashed).lower() or None
        self.account = account.lower() or None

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
