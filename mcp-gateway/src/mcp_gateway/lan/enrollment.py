"""The LAN routes agent-bridges call to add themselves (POST /enroll) and to change their
own record: their address on every start (PUT /bridges/{id}/address), their name (PUT
/bridges/{id}/name) and unenroll on uninstall (DELETE /bridges/{id}), all with their own
token. What each does is enrollment/self_service.py's; these read the request and answer
its refusals as Refused, which the LAN router (router.py) serves to the LAN only.
"""

import logging
from collections.abc import Awaitable, Callable

from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from mcp_gateway.edge.caller import Caller
from mcp_gateway.enrollment.self_service import (
    BridgeMismatch,
    BridgeUnreachable,
    InvalidField,
    SelfService,
    WrongToken,
)
from mcp_gateway.enrollment.window import TooManyAttempts, WindowClosed, WrongSecret
from mcp_gateway.fleet import API_VERSION
from mcp_gateway.infra.network import BadUrl, NotOnLan
from mcp_gateway.lan.router import Refused, read_body
from mcp_gateway.state.registry import Bridge, NameTaken, RegistryError, UnknownBridge

log = logging.getLogger(__name__)

# The first that the refusal is an instance of: its status and code.
_REFUSALS: tuple[tuple[type[Exception], int, str], ...] = (
    (WindowClosed, 401, "enrollment_closed"),
    (TooManyAttempts, 429, "too_many_attempts"),
    (WrongSecret, 401, "wrong_secret"),
    (BadUrl, 422, "bad_url"),
    (NotOnLan, 422, "url_not_private"),
    (InvalidField, 422, "invalid_request"),
    (BridgeUnreachable, 502, "bridge_unreachable"),
    (BridgeMismatch, 422, "bridge_mismatch"),
    (WrongToken, 401, "unauthorized"),
    (NameTaken, 409, "name_taken"),
    (UnknownBridge, 404, "not_enrolled"),
    (RegistryError, 409, "conflict"),
)


class _EnrollRequest(BaseModel):
    secret: str
    # As agent-bridge makes them; it also goes in the paths below.
    bridge_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    url: str
    # agent-bridge takes no shorter one.
    token: str = Field(min_length=32)
    name: str


class _AddressRequest(BaseModel):
    url: str


class _NameRequest(BaseModel):
    name: str


def enrollment_routes(service: SelfService) -> list[Route]:
    """Enroll, and a bridge's own address, name and unenroll, for the LAN router."""

    async def enroll(request: Request) -> Response:
        body = await read_body(request, _EnrollRequest)
        record = await service.enroll(
            secret=body.secret,
            peer=Caller.in_scope(request.scope).peer,
            bridge_id=body.bridge_id,
            url=body.url,
            token=body.token,
            name=body.name,
        )
        return _joined(record.name)

    # Each checks the token before reading the body: a caller without it learns nothing more.
    async def update_address(request: Request) -> Response:
        before = _authorized(request)
        body = await read_body(request, _AddressRequest)
        record = await service.report_address(before, body.url)
        return _joined(record.name)

    async def rename(request: Request) -> Response:
        before = _authorized(request)
        body = await read_body(request, _NameRequest)
        return _joined(service.rename(before, body.name).name)

    async def unenroll(request: Request) -> Response:
        service.unenroll(_authorized(request))
        return Response(status_code=204)

    def _authorized(request: Request) -> Bridge:
        """The record of the bridge_id in the path, if the request has its bearer token."""
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        return service.authorized(
            request.path_params["bridge_id"],
            token if scheme.lower() == "bearer" else "",
        )

    def _joined(name: str) -> Response:
        return JSONResponse(
            {
                "name": name,
                "gateway_id": service.window.gateway_id(),
                "api_version": API_VERSION,
            }
        )

    return [
        Route("/enroll", _refusing(enroll), methods=["POST"]),
        Route(
            "/bridges/{bridge_id}/address", _refusing(update_address), methods=["PUT"]
        ),
        Route("/bridges/{bridge_id}/name", _refusing(rename), methods=["PUT"]),
        Route("/bridges/{bridge_id}", _refusing(unenroll), methods=["DELETE"]),
    ]


def _refusing(
    endpoint: Callable[[Request], Awaitable[Response]],
) -> Callable[[Request], Awaitable[Response]]:
    """`endpoint`, answering the self-service's refusals, and an agent hosts' file it can't
    save, as Refused."""

    async def handle(request: Request) -> Response:
        try:
            return await endpoint(request)
        except OSError as error:
            log.error("Can't save the agent hosts (%s).", error)
            raise Refused(
                500,
                "state_unwritable",
                "The gateway couldn't save its agent hosts; see its log.",
            ) from None
        except Exception as error:
            for kind, status, code in _REFUSALS:
                if isinstance(error, kind):
                    raise Refused(status, code, str(error)) from None
            raise

    return handle
