"""The enrollment window: a secret, kept as a hash in enrollment.json, good for 30 minutes
and any number of bridges, and the string `mcp-gateway enroll` prints for them. The file
also keeps the gateway's id, told to every bridge that enrolls."""

import hmac
import logging
import secrets
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel

from mcp_gateway.infra.json_state import InvalidState, JsonState
from mcp_gateway.infra.secrets import hash_secret

log = logging.getLogger(__name__)

# The string is "crm1@<address>:<port>#<secret>"; agent-bridge parses it.
PREFIX = "crm1"
WINDOW_S = 30 * 60
SECRET_BYTES = 12  # 96 bits
# Wrong secrets in one window: from one address, then from all, which closes it.
MAX_FAILURES_PER_ADDRESS = 3
MAX_FAILURES = 10


class WindowRefused(Exception):
    """A secret the window doesn't take; the message says why."""


class WindowClosed(WindowRefused):
    pass


class TooManyAttempts(WindowRefused):
    pass


class WrongSecret(WindowRefused):
    pass


def enrollment_string(address: str, port: int, secret: str) -> str:
    """What a bridge enrolls with, for the gateway at `address` (an IP address) and `port`."""
    host = f"[{address}]" if ":" in address else address
    return f"{PREFIX}@{host}:{port}#{secret}"


class _Window(BaseModel):
    version: int = 1
    gateway_id: str
    secret_sha256: str | None = None
    expires_at: int = 0
    failures: int = 0


class Enrollment:
    """enrollment.json: the gateway's id and the open window, if any."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path = path
        self.clock = clock
        self._file = JsonState(path, _Window, lock="enrollment.lock")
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
                raise WindowClosed(
                    "No enrollment is open on the gateway. Run `sudo mcp-gateway enroll` there for a new string."
                )
            key = (window.secret_sha256, address)
            if self._failures.get(key, 0) >= MAX_FAILURES_PER_ADDRESS:
                raise TooManyAttempts(
                    "Too many wrong enrollment strings from this address."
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
        raise WrongSecret("That isn't the gateway's current enrollment string.")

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
