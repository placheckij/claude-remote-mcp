"""One router for the LAN routes, which enrollment.py and webhook.py contribute, and what
they share: a refusal (Refused) answered as JSON, the request body, the caller."""

from collections.abc import Sequence

from pydantic import BaseModel, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, Router
from starlette.types import Receive, Scope, Send

from mcp_gateway.infra.wording import invalid

# An enrollment is a few hundred bytes.
MAX_BODY_BYTES = 16 * 1024


class Refused(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


class LanRouter(Router):
    """The LAN routes; a Refused from any of them is answered as a JSON error."""

    def __init__(self, routes: Sequence[Route]):
        super().__init__(routes=list(routes))
        self._paths = {route.path for route in routes if "{" not in route.path}
        self._prefixes = tuple(
            sorted(
                {route.path.partition("{")[0] for route in routes if "{" in route.path}
            )
        )

    def serves(self, path: str) -> bool:
        """Whether `path` is the LAN's: a route's, or anything under one with a parameter
        (/bridges/…), whatever the method."""
        return path in self._paths or path.startswith(self._prefixes)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        except Refused as error:
            await _error(error.status, error.code, str(error))(scope, receive, send)


def peer(request: Request) -> str:
    return request.client.host if request.client else "?"


async def read_body(request: Request, model: type[BaseModel]):
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise Refused(413, "too_large", "The request is too large.")
    try:
        return model.model_validate_json(body)
    except ValidationError as error:
        # Without the input: it may hold the secret or the token.
        problems = error.errors(include_input=False, include_url=False)
        raise Refused(
            422, "invalid_request", f"Invalid request: {invalid(problems)}"
        ) from None


def _error(status: int, code: str, message: str) -> Response:
    return JSONResponse(
        {"error": {"code": code, "message": message}}, status_code=status
    )
