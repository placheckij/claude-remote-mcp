"""Agent-bridges add themselves to bridges.json: enrollment and the routes for it.

`mcp-gateway enroll` (cli/) opens a window: a secret, kept as a hash in enrollment.json,
good for 30 minutes and any number of bridges. A bridge sends it to POST /enroll with its
id, address, token and name; the gateway asks that address's /info whether it is that
bridge, and adds it. The bridge reports its address on every start (PUT
/bridges/{id}/address; its /info there is recorded, and a new one is checked the same
way), renames itself (PUT
/bridges/{id}/name) and removes itself on uninstall (DELETE /bridges/{id}), all with its
own token. The LAN router (router.py) serves these routes to the LAN only.
"""

import hmac
import logging
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from mcp_gateway.bridge import AgentBridge, BridgeError, Info
from mcp_gateway.edge.caller import Caller
from mcp_gateway.fleet import API_VERSION
from mcp_gateway.infra import network
from mcp_gateway.infra.json_state import InvalidState, JsonState
from mcp_gateway.infra.secrets import check_token, hash_secret
from mcp_gateway.lan.router import Refused, read_body
from mcp_gateway.state.registry import (
    NameTaken,
    Registry,
    RegistryError,
    UnknownBridge,
    check_name_format,
)

log = logging.getLogger(__name__)

# What `mcp-gateway enroll` prints is "crm1@<address>:<port>#<secret>".
PREFIX = "crm1"
WINDOW_S = 30 * 60
SECRET_BYTES = 12  # 96 bits
# Wrong secrets in one window: from one address, then from all, which closes it.
MAX_FAILURES_PER_ADDRESS = 3
MAX_FAILURES = 10


class _Window(BaseModel):
    version: int = 1
    # Told to every bridge that enrolls, so it knows which gateway it belongs to.
    gateway_id: str
    secret_sha256: str | None = None
    expires_at: int = 0
    failures: int = 0


class Enrollment:
    """enrollment.json: the gateway's id and the open window, if any."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path = path
        self.clock = clock
        self._file = JsonState(path, _Window)
        # Wrong secrets per (window, address); a new window starts over.
        self._failures: dict[tuple[str, str], int] = {}

    def gateway_id(self) -> str:
        with self._file.locked():
            window, saved = self._read()
            if not saved:
                self._file.write(window)
            return window.gateway_id

    def open(self) -> tuple[str, int]:
        """A new window, closing any open one; its secret and when it ends."""
        secret = secrets.token_hex(SECRET_BYTES)
        with self._file.locked():
            window, _ = self._read()
            window.secret_sha256 = hash_secret(secret)
            window.expires_at = int(self.clock()) + WINDOW_S
            window.failures = 0
            self._file.write(window)
        return secret, window.expires_at

    def check(self, secret: str, address: str) -> None:
        """Refuses a secret that isn't the open window's, counting it against `address`."""
        with self._file.locked():
            window, _ = self._read()
            if window.secret_sha256 is None or self.clock() >= window.expires_at:
                raise Refused(
                    401,
                    "enrollment_closed",
                    "No enrollment is open on the gateway. Run `sudo mcp-gateway enroll` there for a new string.",
                )
            key = (window.secret_sha256, address)
            if self._failures.get(key, 0) >= MAX_FAILURES_PER_ADDRESS:
                raise Refused(
                    429,
                    "too_many_attempts",
                    "Too many wrong enrollment strings from this address.",
                )
            if hmac.compare_digest(hash_secret(secret), window.secret_sha256):
                return
            self._failures[key] = self._failures.get(key, 0) + 1
            window.failures += 1
            if window.failures >= MAX_FAILURES:
                window.secret_sha256 = None
                log.warning(
                    "Closed the enrollment window after %d wrong strings.",
                    window.failures,
                )
            self._file.write(window)
        log.warning("Enrollment refused for %s: wrong string.", address)
        raise Refused(
            401, "wrong_secret", "That isn't the gateway's current enrollment string."
        )

    def _read(self) -> tuple[_Window, bool]:
        """The file, and whether it was there to read."""
        try:
            window = self._file.read()
        except InvalidState:
            # Unreadable: start over with no window open, as if it had expired. The gateway
            # gets a new id, which bridges only show.
            log.error("Can't read %s; starting it over.", self.path)
            window = None
        if window is None:
            return _Window(gateway_id=uuid.uuid4().hex), False
        return window, True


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


def enrollment_routes(
    registry: Registry,
    enrollment: Enrollment,
    connect: Callable[[str, str], AgentBridge],
) -> list[Route]:
    """Enroll, and a bridge's own address, name and unenroll, for the LAN router."""

    async def enroll(request: Request) -> Response:
        body = await read_body(request, _EnrollRequest)
        address = Caller.in_scope(request.scope).peer
        enrollment.check(body.secret, address)
        url = _lan_url(body.url)
        _check(check_name_format, body.name, "name")
        _check(check_token, body.token, "token")
        info = await _info_of(body.bridge_id, url, body.token)
        try:
            record = registry.enroll(
                body.bridge_id, body.name, url, body.token, info.answer
            )
        except NameTaken as error:
            raise Refused(409, "name_taken", f"{error} Choose another name.") from None
        log.warning(
            "Enrolled %s at %s (%s, agent-bridge %s), from %s.",
            record.name,
            url,
            info.platform,
            info.bridge_version,
            address,
        )
        return _joined(record.name)

    async def update_address(request: Request) -> Response:
        bridge_id = _authorized(request)
        url = _lan_url((await read_body(request, _AddressRequest)).url)
        before = registry.find_id(bridge_id)
        info = None
        if before is not None:
            # Asked every time: a bridge reports on every start, which is when its version changes.
            try:
                info = await _info_of(bridge_id, url, before.token)
            except Refused as error:
                # A new address is saved only once it answers as this bridge, so no other
                # address is ever called. The one it had is kept: the report got through.
                if before.url != url:
                    raise
                log.warning(
                    "Couldn't ask %s at %s about itself (%s).",
                    before.name,
                    url,
                    error.code,
                )
        record = registry.move(bridge_id, url)
        if info is not None:
            registry.update_info(bridge_id, info.answer)
        if before is not None and before.url != record.url:
            log.info("%s moved from %s to %s.", record.name, before.url, record.url)
        return _joined(record.name)

    async def rename(request: Request) -> Response:
        # As at enrollment, only to a name no other host has; logged, as hosts are named by it.
        bridge_id = _authorized(request)
        name = (await read_body(request, _NameRequest)).name
        _check(check_name_format, name, "name")
        before = registry.find_id(bridge_id)
        try:
            record = registry.rename_id(bridge_id, name)
        except NameTaken as error:
            raise Refused(409, "name_taken", f"{error} Choose another name.") from None
        if before is not None and before.name != record.name:
            log.warning("%s renamed itself %s.", before.name, record.name)
        return _joined(record.name)

    async def _info_of(bridge_id: str, url: str, token: str) -> Info:
        """The bridge's /info at `url`, refused unless it answers as `bridge_id`. Refusals
        don't say what it answered: `url` may be something other than a bridge."""
        bridge = connect(url, token)
        try:
            info = await bridge.info()
        except BridgeError as error:
            reason = (
                "no answer from an agent-bridge"
                if error.status is None
                else f"HTTP {error.status}"
            )
            raise Refused(
                502,
                "bridge_unreachable",
                f"The gateway couldn't ask {url} about itself ({reason}).",
            ) from None
        finally:
            await bridge.aclose()
        if info.bridge_id != bridge_id:
            raise Refused(
                422,
                "bridge_mismatch",
                f"{url} isn't this agent-bridge: is it running, with these settings, at that address?",
            )
        return info

    async def unenroll(request: Request) -> Response:
        record = registry.forget(_authorized(request))
        log.warning("%s at %s removed itself.", record.name, record.url)
        return Response(status_code=204)

    def _authorized(request: Request) -> str:
        """The bridge_id in the path, if the request has that bridge's token."""
        bridge_id = request.path_params["bridge_id"]
        # A host `bridges remove`d, or added again with another token, is out at once.
        registry.reload()
        record = registry.find_id(bridge_id)
        if record is None:
            raise Refused(
                404, "not_enrolled", "This agent host isn't enrolled with the gateway."
            )
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            token.encode(), record.token.encode()
        ):
            raise Refused(401, "unauthorized", "That isn't this agent host's token.")
        return bridge_id

    def _joined(name: str) -> Response:
        return JSONResponse(
            {
                "name": name,
                "gateway_id": enrollment.gateway_id(),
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
    """`endpoint`, refusing what the agent hosts' file doesn't allow or can't save."""

    async def handle(request: Request) -> Response:
        try:
            return await endpoint(request)
        except UnknownBridge as error:
            raise Refused(404, "not_enrolled", str(error)) from None
        except RegistryError as error:
            raise Refused(409, "conflict", str(error)) from None
        except OSError as error:
            log.error("Can't save the agent hosts (%s).", error)
            raise Refused(
                500,
                "state_unwritable",
                "The gateway couldn't save its agent hosts; see its log.",
            ) from None

    return handle


def _lan_url(value: str) -> str:
    try:
        return network.lan_url(value)
    except network.BadUrl as error:
        raise Refused(422, "bad_url", str(error)) from None
    except network.NotOnLan as error:
        raise Refused(422, "url_not_private", str(error)) from None


def _check(check: Callable[[str], str], value: str, field: str) -> None:
    try:
        check(value)
    except ValueError as error:
        raise Refused(422, "invalid_request", f"The {field} {error}.") from None
