"""Every refusal the API makes is `{"error": {"code", "message"}}` with an HTTP status."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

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


class BridgeError(Exception):
    def __init__(
        self, status: int, code: str, message: str, approval: Approval | None = None
    ):
        super().__init__(f"{code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        # agent_blocked: what the agent asks, when its screen could be read.
        self.approval = approval


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(BridgeError)
    async def bridge_error(_: Request, error: BridgeError) -> JSONResponse:
        extra = {"approval": error.approval.model_dump()} if error.approval else {}
        return _response(error.status, error.code, error.message, **extra)

    @app.exception_handler(HerdrError)
    async def herdr_error(_: Request, error: HerdrError) -> JSONResponse:
        return _response(HERDR_STATUS.get(error.code, 502), error.code, error.message)


def _response(status: int, code: str, message: str, **extra) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, **extra}},
    )
