"""webhook.json: the gateway key's hash and the one registration.

`mcp-gateway webhook key` (cli/) makes the key here; a service registers with it on the
LAN (lan/webhook.py, which checks it with key_check.py), giving its URL, a secret to sign
with, and the tools it wants events for.
"""

import logging
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from mcp_gateway.infra.json_state import InvalidState, JsonState
from mcp_gateway.infra.secrets import check_token, new_secret

log = logging.getLogger(__name__)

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

    def __init__(self, path: Path):
        self.path = path
        self._file = JsonState(path, _File, locked=True)
        with self._file.locked():
            self._registration = self._read().registration

    def new_key(self) -> str:
        """A new gateway key, which replaces the old one. Only its hash is kept."""
        key, key_sha256 = new_secret(32)
        with self._file.locked():
            file = self._read()
            file.key_sha256 = key_sha256
            self._file.write(file)
        return key

    def key_sha256(self) -> str | None:
        """The current gateway key's hash, as on disk: the CLI may have made a new one."""
        with self._file.locked():
            return self._read().key_sha256

    def registration(self) -> Registration | None:
        return self._registration

    def register(self, registration: Registration) -> None:
        """Saves `registration` in place of any earlier one."""
        with self._file.locked():
            file = self._read()
            file.registration = registration
            self._file.write(file)
        self._registration = registration

    def _read(self) -> _File:
        try:
            file = self._file.read()
        except InvalidState:
            # Unreadable: start over with no key and no registration.
            log.error("Can't read %s; starting it over.", self.path)
            return _File()
        return _File() if file is None else file
