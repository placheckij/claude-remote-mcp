"""Registering the outbound webhook (events/): a service on the LAN that is told about the
tools Claude calls.

`mcp-gateway webhook key` (cli/) makes the gateway key, kept as a hash in webhook.json.
A service sends it to register: its URL, a secret to sign with, and the tools it wants
events for. The latest registration is the only one, and is kept in webhook.json too.

KeyCheck (here) checks that key, counting the wrong ones per address. webhook_routes is
POST/GET /webhook, the LAN-only way (router.py) to register and to read it back.
"""

import hmac
import logging
import time
from collections.abc import Awaitable, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from mcp_gateway.edge.caller import Caller
from mcp_gateway.events import Deliverer, Registration, WebhookState
from mcp_gateway.infra.network import BadUrl, check_private_url
from mcp_gateway.infra.secrets import hash_secret
from mcp_gateway.lan.router import Refused, read_body

log = logging.getLogger(__name__)

# Wrong keys from one address, which is then refused for a while.
MAX_KEY_FAILURES_PER_ADDRESS = 5
KEY_LOCKOUT_S = 15 * 60

WEBHOOK_PATH = "/webhook"


class KeyCheck:
    """The gateway key in webhook.json, and per address the wrong ones sent for it."""

    def __init__(self, state: WebhookState, clock: Callable[[], float] = time.time):
        self.state = state
        self.clock = clock
        # Per address: wrong keys so far, and until when it is refused.
        self._failures: dict[str, int] = {}
        self._locked_until: dict[str, float] = {}

    def check(self, key: str, address: str) -> None:
        """Refuses a key that isn't the gateway's current one, counting it against `address`."""
        key_sha256 = self.state.key_sha256()
        if key_sha256 is None:
            raise Refused(
                401,
                "no_key",
                "The gateway has no webhook key. Run `sudo mcp-gateway webhook key` on the gateway.",
            )
        now = self.clock()
        if (until := self._locked_until.get(address)) is not None:
            if now < until:
                raise Refused(
                    429,
                    "too_many_attempts",
                    "Too many wrong webhook keys from this address.",
                )
            del self._locked_until[address]
            self._failures.pop(address, None)
        if hmac.compare_digest(hash_secret(key), key_sha256):
            self._failures.pop(address, None)
            return
        self._failures[address] = self._failures.get(address, 0) + 1
        if self._failures[address] >= MAX_KEY_FAILURES_PER_ADDRESS:
            self._locked_until[address] = now + KEY_LOCKOUT_S
        log.warning("Webhook registration refused for %s: wrong key.", address)
        raise Refused(401, "wrong_key", "That isn't the gateway's current webhook key.")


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
    """`endpoint`, refusing what webhook.json can't save."""

    async def handle(request: Request) -> Response:
        try:
            return await endpoint(request)
        except OSError as error:
            log.error("Can't save the webhook (%s).", error)
            raise Refused(
                500,
                "state_unwritable",
                "The gateway couldn't save the webhook; see its log.",
            ) from None

    return handle


def _bearer(request: Request) -> str:
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    return key if scheme.lower() == "bearer" else ""
