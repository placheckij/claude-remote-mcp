"""The outbound webhook: a service on the LAN that is told about the tools Claude calls.

`mcp-gateway webhook key` (cli.py) makes the gateway key, kept as a hash in webhook.json.
A service sends it to register: its URL, a secret to sign with, and the tools it wants
events for. The latest registration is the only one, and is kept in webhook.json too.

WebhookState (here) is that file: the key, the failed attempts with it, the registration.
"""

import hashlib
import hmac
import logging
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from mcp_gateway.enrollment import Refused
from mcp_gateway.files import locked, read_bytes, write_json
from mcp_gateway.registry import check_token

log = logging.getLogger(__name__)

# Wrong keys from one address, which is then refused for a while.
MAX_KEY_FAILURES_PER_ADDRESS = 5
KEY_LOCKOUT_S = 15 * 60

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
