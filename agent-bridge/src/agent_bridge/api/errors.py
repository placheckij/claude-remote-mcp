"""Every refusal the API makes is `{"error": {"code", "message"}}` with an HTTP status: the
agents' domain errors (agents/errors.py) with the status STATUS gives each, the API's own
(the token check), and herdr's errors."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from agent_bridge.agents.errors import (
    AgentBlocked,
    AgentBusy,
    AgentError,
    AgentLimitReached,
    AgentNotAllowed,
    AgentNotDetected,
    BadProject,
    FolderNotTrusted,
    NotADirectory,
    PathNotAllowed,
    ProjectNotFound,
    TrustRefused,
    UnknownAccount,
)
from agent_bridge.api.schemas import Approval
from agent_bridge.herdr import HerdrError, HerdrErrorCode

# herdr error codes that are the caller's doing; any other herdr failure is a 502.
HERDR_STATUS: dict[HerdrErrorCode | str, int] = {
    HerdrErrorCode.AGENT_NOT_FOUND: 404,
    HerdrErrorCode.PANE_NOT_FOUND: 404,
    HerdrErrorCode.FOLDER_NOT_TRUSTED: 409,
    HerdrErrorCode.PROMPT_TOO_LONG: 422,
    HerdrErrorCode.COMMAND_TOO_LONG: 422,
    HerdrErrorCode.TIMEOUT: 504,
}

STATUS: dict[type[AgentError], int] = {
    PathNotAllowed: 403,
    NotADirectory: 404,
    AgentNotAllowed: 403,
    BadProject: 422,
    ProjectNotFound: 404,
    UnknownAccount: 422,
    TrustRefused: 409,
    AgentLimitReached: 409,
    AgentBusy: 409,
    AgentBlocked: 409,
    FolderNotTrusted: 409,
    AgentNotDetected: 502,
}


def status_of(error: AgentError) -> int:
    """The status of the nearest listed class; 500 if none is, so the body still goes out."""
    return next((STATUS[cls] for cls in type(error).__mro__ if cls in STATUS), 500)


class ApiError(Exception):
    """A refusal the API makes itself, before any service is asked."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.status = status
        self.code = code
        self.message = message


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AgentError)
    async def agent_error(_: Request, error: AgentError) -> JSONResponse:
        extra = {}
        if isinstance(error, AgentBlocked) and error.approval is not None:
            extra["approval"] = Approval.from_prompt(error.approval).model_dump()
        return _response(status_of(error), error.code, error.message, **extra)

    @app.exception_handler(ApiError)
    async def api_error(_: Request, error: ApiError) -> JSONResponse:
        return _response(error.status, error.code, error.message)

    @app.exception_handler(HerdrError)
    async def herdr_error(_: Request, error: HerdrError) -> JSONResponse:
        return _response(HERDR_STATUS.get(error.code, 502), error.code, error.message)


def _response(status: int, code: str, message: str, **extra) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, **extra}},
    )
