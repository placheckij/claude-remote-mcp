"""What the agents' services refuse: one error per code, each with its message. Which HTTP
status a refusal gets is the API's business (api/errors.py)."""

from typing import ClassVar

from agent_bridge.screen import ApprovalPrompt


class AgentError(Exception):
    code: ClassVar[str]

    def __init__(self, message: str):
        super().__init__(f"{self.code}: {message}")
        self.message = message


class PathNotAllowed(AgentError):
    code = "path_not_allowed"


class NotADirectory(AgentError):
    code = "not_a_directory"


class AgentNotAllowed(AgentError):
    code = "agent_not_allowed"


class BadProject(AgentError):
    code = "bad_project"


class ProjectNotFound(AgentError):
    code = "project_not_found"


class UnknownAccount(AgentError):
    code = "unknown_account"


class TrustRefused(AgentError):
    code = "trust_refused"


class AgentLimitReached(AgentError):
    code = "agent_limit_reached"


class AgentBusy(AgentError):
    code = "agent_busy"


class AgentBlocked(AgentError):
    code = "agent_blocked"

    def __init__(self, message: str, approval: ApprovalPrompt | None = None):
        super().__init__(message)
        # What the agent asks, when its screen could be read.
        self.approval = approval


class FolderNotTrusted(AgentError):
    code = "folder_not_trusted"


class AgentNotDetected(AgentError):
    code = "agent_not_detected"
