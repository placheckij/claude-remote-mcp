"""Registering the outbound webhook (events/): a service on the LAN that is told about the
tools Claude calls.

`mcp-gateway webhook key` (cli/) has events/ make the gateway key, kept as a hash in
webhook.json. A service sends it to register: its URL, a secret to sign with, and the tools
it wants events for. The latest registration is the only one, and is kept in webhook.json
too.

webhook_routes is POST/GET /webhook, the LAN-only way (router.py) to register and to read
it back; events/key_check.py checks the key, and its refusals are answered here as Refused.
"""

import logging
from collections.abc import Awaitable, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from mcp_gateway.edge.caller import Caller
from mcp_gateway.events import Deliverer, Registration, WebhookState
from mcp_gateway.events.key_check import (
    KeyCheck,
    KeyRefused,
    NoKey,
    TooManyWrongKeys,
    WrongKey,
)
from mcp_gateway.infra.network import BadUrl, check_private_url
from mcp_gateway.infra.secrets import bearer_token
from mcp_gateway.lan.router import Refused, read_body

log = logging.getLogger(__name__)

WEBHOOK_PATH = "/webhook"

# The first that the refusal is an instance of: its status and code.
_REFUSALS: tuple[tuple[type[KeyRefused], int, str], ...] = (
    (NoKey, 401, "no_key"),
    (TooManyWrongKeys, 429, "too_many_attempts"),
    (WrongKey, 401, "wrong_key"),
)


def webhook_routes(
    state: WebhookState,
    deliverer: Deliverer,
    tool_names: Callable[[], Awaitable[set[str]]],
) -> list[Route]:
    """POST and GET /webhook, for the LAN router."""
    keys = KeyCheck(state)

    def masked(registration: Registration) -> Response:
        return JSONResponse(registration.model_dump() | {"secret": "********"})

    async def register(request: Request) -> Response:
        keys.check(_bearer(request), Caller.in_scope(request.scope).peer)
        registration = await read_body(request, Registration)
        try:
            check_private_url(registration.url)
        except BadUrl as error:
            raise Refused(422, "bad_url", str(error)) from None
        known = await tool_names()
        for tool in registration.tools:
            if tool not in known:
                raise Refused(
                    422, "unknown_tool", f"{tool} isn't one of the gateway's tools."
                )
        if (reason := await deliverer.test(registration)) is not None:
            raise Refused(
                502,
                "test_failed",
                f"The test event to {registration.url} failed: {reason}.",
            )
        state.register(registration)
        return masked(registration)

    async def show(request: Request) -> Response:
        keys.check(_bearer(request), Caller.in_scope(request.scope).peer)
        registration = state.registration()
        if registration is None:
            raise Refused(404, "not_registered", "No webhook is registered.")
        return masked(registration)

    return [
        Route(WEBHOOK_PATH, _refusing(register), methods=["POST"]),
        Route(WEBHOOK_PATH, _refusing(show), methods=["GET"]),
    ]


def _refusing(
    endpoint: Callable[[Request], Awaitable[Response]],
) -> Callable[[Request], Awaitable[Response]]:
    """`endpoint`, answering a refused key, and what webhook.json can't save, as Refused."""

    async def handle(request: Request) -> Response:
        try:
            return await endpoint(request)
        except KeyRefused as error:
            for kind, status, code in _REFUSALS:
                if isinstance(error, kind):
                    raise Refused(status, code, str(error)) from None
            raise
        except OSError as error:
            log.error("Can't save the webhook (%s).", error)
            raise Refused(
                500,
                "state_unwritable",
                "The gateway couldn't save the webhook; see its log.",
            ) from None

    return handle


def _bearer(request: Request) -> str:
    return bearer_token(request.headers.get("authorization", "")) or ""
