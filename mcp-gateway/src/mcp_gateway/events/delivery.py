"""Signed events to the registered service, each POST in its own task so that no tool call
waits for one."""

import asyncio
import hashlib
import hmac
import json
import logging
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

import httpx

from mcp_gateway.events.state import Registration, WebhookState

log = logging.getLogger(__name__)

SEQ_MAX = 2**32 - 1
TIMEOUT_S = 2.0
MAX_IN_FLIGHT = 32
LOG_EVERY_S = 60


def signature(secret: str, body: bytes, timestamp: int) -> str:
    """The X-Gateway-Signature value: an HMAC-SHA256 of "<timestamp>.<body>" under `secret`."""
    mac = hmac.new(
        secret.encode(), str(timestamp).encode() + b"." + body, hashlib.sha256
    )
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
        self._state = state
        self.gateway_run = str(uuid.uuid4())
        self._clock = clock
        self._timeout_s = timeout_s
        self._max_in_flight = max_in_flight
        self._seq = first_seq
        # trust_env=False: proxy variables must not send LAN events elsewhere.
        self._client = httpx.AsyncClient(
            transport=transport, timeout=timeout_s, trust_env=False
        )
        self._tasks: set[asyncio.Task[None]] = set()
        # Problems since the last warning, and when that was.
        self._failed = 0
        self._dropped = 0
        self._last_error: str | None = None
        self._last_logged = float("-inf")

    def request(self, tool: str, arguments: dict) -> str | None:
        """Call start: the call's id if the service wants this tool at all, else None."""
        registration = self._state.registration()
        if registration is None:
            return None
        wants_request = registration.wants(tool, "request")
        if not (wants_request or registration.wants(tool, "response")):
            return None
        call_id = str(uuid.uuid4())
        if wants_request:
            self._send(
                registration,
                "request",
                {"call_id": call_id, "tool": tool, "arguments": arguments},
            )
        return call_id

    def response(self, call_id: str, tool: str, ok: bool, text: str) -> None:
        """Call end, with the reply the caller got or its error."""
        registration = self._state.registration()
        if registration is None or not registration.wants(tool, "response"):
            return
        fields = {
            "call_id": call_id,
            "tool": tool,
            "ok": ok,
            ("reply" if ok else "error"): text,
        }
        self._send(registration, "response", fields)

    async def test(self, registration: Registration) -> str | None:
        """Posts a test event to `registration` and waits: None on a 2xx, else why not."""
        try:
            status = await self._post(
                registration, "test", json.dumps(self._envelope("test", {})).encode()
            )
        except (httpx.TimeoutException, TimeoutError):
            return f"didn't answer within {self._timeout_s:g} s"
        except Exception as error:  # noqa: BLE001 - any failure is the test's answer
            return f"couldn't be reached ({type(error).__name__})"
        return None if 200 <= status < 300 else f"answered {status}"

    async def drain(self) -> None:
        """Waits for the POSTs in flight."""
        # Only the unfinished ones: a done task stays in the set until its discard callback
        # runs, and gathering done tasks finishes without yielding, so it would spin forever.
        while pending := [task for task in self._tasks if not task.done()]:
            await asyncio.wait(pending)

    async def aclose(self) -> None:
        """Gives the POSTs in flight up to the timeout to finish, cancels the rest, and
        closes the client."""
        if self._tasks:
            _, pending = await asyncio.wait(set(self._tasks), timeout=self._timeout_s)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        await self._client.aclose()

    def _envelope(self, type_: str, fields: dict) -> dict:
        seq = self._seq
        self._seq = 0 if seq >= SEQ_MAX else seq + 1
        at = (
            datetime.fromtimestamp(self._clock(), UTC)
            .isoformat(timespec="milliseconds")
            .removesuffix("+00:00")
        )
        envelope = {
            "type": type_,
            "seq": seq,
            "gateway_run": self.gateway_run,
            "at": at + "Z",
        }
        # Keep the documented order: type, call_id, seq, gateway_run, at, tool, then the rest.
        if "call_id" in fields:
            envelope = {
                "type": type_,
                "call_id": fields["call_id"],
                **{k: v for k, v in envelope.items() if k != "type"},
            }
        return envelope | {k: v for k, v in fields.items() if k != "call_id"}

    def _send(self, registration: Registration, type_: str, fields: dict) -> None:
        try:
            # Encoded now, so the event has the arguments as they were at the call.
            body = json.dumps(self._envelope(type_, fields)).encode()
            if len(self._tasks) >= self._max_in_flight:
                self._problem(dropped=True)
                return
            task = asyncio.create_task(self._deliver(registration, type_, body))
        except Exception as error:
            log.exception("Webhook event could not be scheduled.")
            self._problem(error=error)
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _deliver(
        self, registration: Registration, type_: str, body: bytes
    ) -> None:
        try:
            await self._post(registration, type_, body)
        except Exception as error:  # noqa: BLE001 - reported, not raised to the caller
            self._problem(error=error)

    async def _post(self, registration: Registration, type_: str, body: bytes) -> int:
        headers = {
            "Content-Type": "application/json",
            "X-Gateway-Signature": signature(
                registration.secret, body, int(self._clock())
            ),
            "X-Gateway-Event": type_,
        }
        # httpx's timeout applies per phase; this one bounds the whole POST.
        async with asyncio.timeout(self._timeout_s):
            return (
                await self._client.post(registration.url, content=body, headers=headers)
            ).status_code

    def _problem(
        self, dropped: bool = False, error: BaseException | None = None
    ) -> None:
        if error is not None:
            self._last_error = type(error).__name__
        if dropped:
            self._dropped += 1
        else:
            self._failed += 1
        now = self._clock()
        if now - self._last_logged < LOG_EVERY_S:
            return
        log.warning(
            "Webhook events not delivered since the last warning: %d failed, %d dropped (%d in flight); "
            "last error: %s.",
            self._failed,
            self._dropped,
            len(self._tasks),
            self._last_error or "none",
        )
        self._failed = self._dropped = 0
        self._last_error = None
        self._last_logged = now
