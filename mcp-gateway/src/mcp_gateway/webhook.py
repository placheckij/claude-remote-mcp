"""The outbound webhook: a service on the LAN that is told about the tools Claude calls.

`mcp-gateway webhook key` (cli.py) makes the gateway key, kept as a hash in webhook.json.
A service sends it to register: its URL, a secret to sign with, and the tools it wants
events for. The latest registration is the only one, and is kept in webhook.json too.

WebhookState (here) is that file: the key, the failed attempts with it, the registration.
Deliverer posts the signed events, each in its own task so that no tool call waits for one.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator

from mcp_gateway.enrollment import Refused
from mcp_gateway.files import locked, read_bytes, write_json
from mcp_gateway.registry import check_token

log = logging.getLogger(__name__)

# Wrong keys from one address, which is then refused for a while.
MAX_KEY_FAILURES_PER_ADDRESS = 5
KEY_LOCKOUT_S = 15 * 60

SEQ_MAX = 2**32 - 1
TIMEOUT_S = 2.0
MAX_IN_FLIGHT = 32
LOG_EVERY_S = 60

Mode = Literal["request", "response", "both"]


class Registration(BaseModel):
    url: str
    secret: str = Field(min_length=32)
    tools: dict[str, Mode] = Field(min_length=1)

    _printable = field_validator("secret")(check_token)

    def wants(self, tool: str, kind: Literal["request", "response"]) -> bool:
        mode = self.tools.get(tool)
        return mode == "both" or mode == kind


class _File(BaseModel):
    version: int = 1
    key_sha256: str | None = None
    registration: Registration | None = None


class WebhookState:
    """webhook.json: the gateway key's hash and the registration."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path = path
        self.clock = clock
        self._lock_path = path.with_name("webhook.lock")
        # Per address: wrong keys so far, and until when it is refused.
        self._failures: dict[str, int] = {}
        self._locked_until: dict[str, float] = {}
        with locked(self._lock_path):
            self._registration = self._read().registration

    def new_key(self) -> str:
        """A new gateway key, which replaces the old one. Only its hash is kept."""
        key = secrets.token_hex(32)
        with locked(self._lock_path):
            file = self._read()
            file.key_sha256 = _hash(key)
            write_json(self.path, file.model_dump())
        return key

    def check_key(self, key: str, address: str) -> None:
        """Refuses a key that isn't the gateway's current one, counting it against `address`."""
        with locked(self._lock_path):
            key_sha256 = self._read().key_sha256
        if key_sha256 is None:
            raise Refused(
                401, "no_key", "The gateway has no webhook key. Run `sudo mcp-gateway webhook key` on the gateway."
            )
        now = self.clock()
        if (until := self._locked_until.get(address)) is not None:
            if now < until:
                raise Refused(429, "too_many_attempts", "Too many wrong webhook keys from this address.")
            del self._locked_until[address]
            self._failures.pop(address, None)
        if hmac.compare_digest(_hash(key), key_sha256):
            return
        self._failures[address] = self._failures.get(address, 0) + 1
        if self._failures[address] >= MAX_KEY_FAILURES_PER_ADDRESS:
            self._locked_until[address] = now + KEY_LOCKOUT_S
        log.warning("Webhook registration refused for %s: wrong key.", address)
        raise Refused(401, "wrong_key", "That isn't the gateway's current webhook key.")

    def registration(self) -> Registration | None:
        return self._registration

    def register(self, registration: Registration) -> None:
        """Saves `registration` in place of any earlier one."""
        with locked(self._lock_path):
            file = self._read()
            file.registration = registration
            write_json(self.path, file.model_dump())
        self._registration = registration

    def _read(self) -> _File:
        try:
            return _File.model_validate_json(read_bytes(self.path))
        except FileNotFoundError:
            return _File()
        except ValidationError:
            # Unreadable: start over with no key and no registration.
            log.error("Can't read %s; starting it over.", self.path)
            return _File()


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def signature(secret: str, body: bytes, timestamp: int) -> str:
    """The X-Gateway-Signature value: an HMAC-SHA256 of "<timestamp>.<body>" under `secret`."""
    mac = hmac.new(secret.encode(), str(timestamp).encode() + b"." + body, hashlib.sha256)
    return f"t={timestamp},v1={mac.hexdigest()}"


class Deliverer:
    """Sends events to the registered service without ever making a tool call wait.

    At most once: a failed or timed-out POST is not retried, and past `max_in_flight` POSTs
    at once an event is dropped. Failures are counted and logged at most once per LOG_EVERY_S.
    """

    def __init__(
        self,
        state: WebhookState,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        timeout_s: float = TIMEOUT_S,
        max_in_flight: int = MAX_IN_FLIGHT,
        first_seq: int = 0,
    ):
        self.state = state
        self.gateway_run = str(uuid.uuid4())
        self._clock = clock
        self._timeout_s = timeout_s
        self._max_in_flight = max_in_flight
        self._seq = first_seq
        self._client = httpx.AsyncClient(transport=transport, timeout=timeout_s)
        self._tasks: set[asyncio.Task[None]] = set()
        # Problems since the last warning, and when that was.
        self._failed = 0
        self._dropped = 0
        self._last_logged = float("-inf")

    def request(self, tool: str, arguments: dict) -> str | None:
        """Call start: the call's id if the service wants this tool at all, else None."""
        registration = self.state.registration()
        if registration is None:
            return None
        wants_request = registration.wants(tool, "request")
        if not (wants_request or registration.wants(tool, "response")):
            return None
        call_id = str(uuid.uuid4())
        if wants_request:
            self._send(registration, "request", {"call_id": call_id, "tool": tool, "arguments": arguments})
        return call_id

    def response(self, call_id: str, tool: str, ok: bool, text: str) -> None:
        """Call end, with the reply the caller got or its error."""
        registration = self.state.registration()
        if registration is None or not registration.wants(tool, "response"):
            return
        fields = {"call_id": call_id, "tool": tool, "ok": ok, ("reply" if ok else "error"): text}
        self._send(registration, "response", fields)

    async def test(self, registration: Registration) -> str | None:
        """Posts a test event to `registration` and waits: None on a 2xx, else why not."""
        try:
            status = await self._post(registration, self._envelope("test", {}))
        except httpx.TimeoutException:
            return f"didn't answer within {self._timeout_s:g} s"
        except Exception as error:
            return f"couldn't be reached ({type(error).__name__})"
        return None if 200 <= status < 300 else f"answered {status}"

    async def drain(self) -> None:
        """Waits for the POSTs in flight."""
        while self._tasks:
            await asyncio.gather(*self._tasks)

    async def aclose(self) -> None:
        await self._client.aclose()

    def _envelope(self, type_: str, fields: dict) -> dict:
        seq = self._seq
        self._seq = 0 if seq >= SEQ_MAX else seq + 1
        at = datetime.fromtimestamp(self._clock(), UTC).isoformat(timespec="milliseconds").removesuffix("+00:00")
        envelope = {"type": type_, "seq": seq, "gateway_run": self.gateway_run, "at": at + "Z"}
        # Keep the documented order: type, call_id, seq, gateway_run, at, tool, then the rest.
        if "call_id" in fields:
            envelope = {"type": type_, "call_id": fields["call_id"], **{k: v for k, v in envelope.items() if k != "type"}}
        return envelope | {k: v for k, v in fields.items() if k != "call_id"}

    def _send(self, registration: Registration, type_: str, fields: dict) -> None:
        try:
            envelope = self._envelope(type_, fields)
            if len(self._tasks) >= self._max_in_flight:
                self._problem(dropped=True)
                return
            task = asyncio.create_task(self._deliver(registration, envelope))
        except Exception:
            log.exception("Webhook event could not be scheduled.")
            self._problem()
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _deliver(self, registration: Registration, envelope: dict) -> None:
        try:
            await self._post(registration, envelope)
        except Exception:
            self._problem()

    async def _post(self, registration: Registration, envelope: dict) -> int:
        body = json.dumps(envelope).encode()
        headers = {
            "Content-Type": "application/json",
            "X-Gateway-Signature": signature(registration.secret, body, int(self._clock())),
            "X-Gateway-Event": envelope["type"],
        }
        return (await self._client.post(registration.url, content=body, headers=headers)).status_code

    def _problem(self, dropped: bool = False) -> None:
        if dropped:
            self._dropped += 1
        else:
            self._failed += 1
        now = self._clock()
        if now - self._last_logged < LOG_EVERY_S:
            return
        log.warning(
            "Webhook events not delivered since the last warning: %d failed, %d dropped (%d in flight).",
            self._failed,
            self._dropped,
            len(self._tasks),
        )
        self._failed = self._dropped = 0
        self._last_logged = now
