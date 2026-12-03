"""oauth.json: the signed-in clients and the hashes of their tokens."""

import contextlib
import hashlib
import json
import logging
import os
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.auth.provider import TokenError
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from mcp_gateway.config import StartupError
from mcp_gateway.oauth.rules import (
    ACCESS_TOKEN_TTL_S,
    REDIRECT_URIS,
    REFRESH_TOKEN_TTL_S,
    SCOPE,
)
from mcp_gateway.oauth.state_dir import _advice

log = logging.getLogger(__name__)


class TokenStore:
    """Signed-in clients and token hashes in one JSON file, rewritten whole on each change
    (or deleted, when a revocation can't be written into it).

    Each sign-in starts a grant: the access and refresh token it issued, and those that
    replace them. Refreshing or revoking ends the grant's current tokens together.
    """

    def __init__(self, path: Path, clock: Callable[[], float]):
        self.path = path
        self.clock = clock
        self.clients: dict[str, OAuthClientInformationFull] = {}
        # sha256 of the token -> {kind, client_id, grant, scopes, expires_at}
        self.tokens: dict[str, dict] = {}
        # A revocation that a restart or power cut could still undo: until a save is fully
        # on disk, any save that isn't is an error, not just a warning.
        self.revocation_at_risk = False
        # The last process's final save may not be on disk yet, and nothing here says
        # whether it was a revocation: if the folder won't sync now, assume it was.
        if path.parent.exists():
            try:
                self._sync_folder()
            except OSError as error:
                self.revocation_at_risk = True
                log.warning(
                    "Couldn't sync %s at startup (%s): until a save is fully on disk, any that "
                    "isn't is logged as an error.",
                    path.parent,
                    error,
                )
        if path.exists():
            try:
                text = path.read_bytes()
            except OSError as error:
                # Not a reason to delete it: that would sign the connector out.
                raise StartupError(
                    f"Can't read {path} ({error.strerror}).{_advice(error)}"
                ) from None
            # Checked whole here, so a bad record stops startup rather than a request later.
            try:
                state = _State.model_validate_json(text)
                problem = state.inconsistency()
            except ValidationError as error:
                # Without the values: a client record may hold a secret.
                problem = "; ".join(
                    f"{_where(item['loc'])}: {item['msg']}"
                    for item in error.errors(include_input=False, include_url=False)
                )
            if problem is not None:
                raise StartupError(
                    f"Can't read the OAuth state in {path} ({problem}). Deleting it signs the "
                    "connector out; then connect it again in claude.ai."
                )
            self.clients = state.clients
            self.tokens = {
                key: record.model_dump() for key, record in state.tokens.items()
            }

    def find(self, token: str, kind: str) -> dict | None:
        record = self.tokens.get(_hash(token))
        if (
            record is None
            or record["kind"] != kind
            or record["expires_at"] < self.clock()
        ):
            return None
        return record

    def issue(
        self,
        client: OAuthClientInformationFull,
        scopes: list[str],
        grant: str | None = None,
    ) -> OAuthToken:
        """Tokens for a new grant, or in place of `grant`'s current ones."""
        tokens = self._without(grant) if grant else dict(self.tokens)
        grant = grant or secrets.token_urlsafe(16)
        now = int(self.clock())
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        for token, kind, ttl in (
            (access, "access", ACCESS_TOKEN_TTL_S),
            (refresh, "refresh", REFRESH_TOKEN_TTL_S),
        ):
            tokens[_hash(token)] = {
                "kind": kind,
                "client_id": client.client_id,
                "grant": grant,
                "scopes": scopes,
                "expires_at": now + ttl,
            }
        # Failing to sync the folder isn't worth failing the request: the new tokens are in
        # place, and the client would never get them.
        unsynced = self._save(tokens, {**self.clients, client.client_id: client})
        if unsynced and self.revocation_at_risk:
            self._power_cut_could_undo(
                f"Saved {self.path}, the only record of a revocation, but couldn't sync its folder",
                unsynced,
            )
        elif unsynced:
            log.warning(
                "Saved %s but couldn't sync its folder: %s", self.path, unsynced
            )
        else:
            self.revocation_at_risk = False
        return OAuthToken(
            access_token=access,
            expires_in=ACCESS_TOKEN_TTL_S,
            refresh_token=refresh,
            scope=" ".join(scopes),
        )

    def rotate(
        self, refresh_token: str, client: OAuthClientInformationFull, scopes: list[str]
    ) -> OAuthToken:
        record = self.find(refresh_token, "refresh")
        if record is None:
            raise TokenError("invalid_grant", "refresh token does not exist")
        return self.issue(client, scopes, record["grant"])

    def revoke(self, token: str) -> None:
        record = self.tokens.get(_hash(token))
        if record is not None:
            tokens = self._without(record["grant"])
            try:
                unsynced = self._save(tokens, self.clients)
            except BaseException:
                # Unlike a refresh, a revocation must not fail open: the tokens stop working
                # now, and the file, which still lists them, is deleted.
                self.tokens = tokens
                self._forget_file()
                raise
            if unsynced:
                self._power_cut_could_undo(
                    f"Revoked a grant in {self.path} but couldn't sync its folder",
                    unsynced,
                )
            else:
                self.revocation_at_risk = False

    def _without(self, grant: str) -> dict[str, dict]:
        """The tokens, but not those of `grant`."""
        return {
            key: record
            for key, record in self.tokens.items()
            if record["grant"] != grant
        }

    def _save(
        self, tokens: dict[str, dict], clients: dict[str, OAuthClientInformationFull]
    ) -> OSError | None:
        """Writes the new state, and only then makes it the current one: if writing fails,
        the state in memory stays as it was. Returns the error if the file is in place but
        its folder couldn't be synced, so a power cut could still undo the save."""
        now = self.clock()
        tokens = {
            key: record for key, record in tokens.items() if record["expires_at"] >= now
        }
        # A client with no tokens left would have to sign in again anyway.
        signed_in = {record["client_id"] for record in tokens.values()}
        clients = {
            client_id: client
            for client_id, client in clients.items()
            if client_id in signed_in
        }
        data = {
            "clients": {
                client_id: client.model_dump(mode="json", exclude_none=True)
                for client_id, client in clients.items()
            },
            "tokens": tokens,
        }
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Written beside it and renamed over it, so a crash never leaves half a file. A
        # leftover temporary file is removed first: opening it would keep its old mode.
        temporary = self.path.with_name(f"{self.path.name}.tmp")
        temporary.unlink(missing_ok=True)
        try:
            with os.fdopen(
                os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
            ) as file:
                json.dump(data, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.path)
        except BaseException:
            # On a full disk it would hold the space the next save needs.
            with contextlib.suppress(OSError):
                temporary.unlink()
            raise
        self.tokens, self.clients = tokens, clients
        try:
            self._sync_folder()
        except OSError as error:
            return error
        return None

    def _forget_file(self) -> None:
        """Deletes oauth.json after a revocation that couldn't be written into it, so a
        restart signs every client out rather than bringing the revoked tokens back.
        Deleting needs no space, so it works on a full disk; the next save that succeeds
        writes the file again."""
        try:
            self.path.unlink(missing_ok=True)
        except OSError as error:
            # Most likely the disk went read-only; nothing here can make the revocation stick.
            # Stopping now would only lose the copy in memory, so the advice is to wait.
            self.revocation_at_risk = True
            log.error(
                "Couldn't save a revocation in %s or delete it (%s), most likely because the "
                "disk is read-only: the revocation holds only while this process runs, and "
                "after a restart the revoked tokens work again. Don't stop or restart "
                "mcp-gateway while the disk can't be written. Once it can, stop mcp-gateway, "
                "delete the file (every client signs in again) and start it; do the same if it "
                "restarted in the meantime.",
                self.path,
                error,
            )
            return
        try:
            self._sync_folder()
        except OSError as error:
            self._power_cut_could_undo(
                f"Couldn't save a revocation in {self.path}, so deleted it, but couldn't sync its folder",
                error,
            )
            return
        # Nothing to undo any more: without the file, a restart has no tokens at all.
        self.revocation_at_risk = False
        log.warning(
            "Couldn't save a revocation in %s, so deleted it: a restart before the next "
            "successful save signs every client out.",
            self.path,
        )

    def _power_cut_could_undo(self, what: str, error: OSError) -> None:
        self.revocation_at_risk = True
        log.error(
            "%s (%s), so a power cut could undo a revocation. Until a save is fully on disk, "
            "each one that isn't logs this error again, also after a restart. If the host "
            "loses power before then, the revoked tokens work again after the restart, and "
            "every save after that keeps them: then stop mcp-gateway, delete %s (every client "
            "signs in again) and start it. Check the disk.",
            what,
            error,
            self.path,
        )

    def _sync_folder(self) -> None:
        """Makes a rename or deletion in the state folder survive a power cut."""
        if os.name != "posix":
            return
        folder = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


class _TokenRecord(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    kind: Literal["access", "refresh"]
    client_id: str
    grant: str
    scopes: list[str]
    expires_at: int


class _State(BaseModel):
    """oauth.json, as TokenStore._save writes it."""

    model_config = ConfigDict(extra="forbid")

    clients: dict[str, OAuthClientInformationFull]
    tokens: dict[
        Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")], _TokenRecord
    ]

    def inconsistency(self) -> str | None:
        for client_id, client in self.clients.items():
            if client.client_id != client_id:
                return f"clients.{client_id}: has client_id {client.client_id!r}"
            # The same rule as registering.
            uris = {str(uri) for uri in client.redirect_uris or ()}
            if not uris or not uris <= REDIRECT_URIS:
                return f"clients.{client_id}: redirect_uris must be {', '.join(sorted(REDIRECT_URIS))}"
        # Token keys stay out of the messages (see _where).
        for record in self.tokens.values():
            if record.client_id not in self.clients:
                return (
                    f"tokens: a token's client {record.client_id!r} is not in clients"
                )
            if SCOPE not in record.scopes:
                return f"tokens: a token without the {SCOPE!r} scope"
        return None


def _where(loc: tuple) -> str:
    """A field's place in oauth.json, without the token keys: written by _save they are
    hashes, but in a hand-edited file they could be the tokens themselves."""
    parts = [
        "<token>" if (n, loc[0]) == (1, "tokens") else str(part)
        for n, part in enumerate(loc)
    ]
    return ".".join(part for part in parts if part != "[key]") or "file"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
