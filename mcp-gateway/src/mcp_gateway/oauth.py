"""OAuth sign-in for the claude.ai connector: mcp-gateway is its own authorization server.

One user, one passphrase. claude.ai registers itself (dynamic client registration) and
sends the user to /authorize, which forwards to the sign-in page here. The right
passphrase becomes an authorization code for claude.ai's callback, and claude.ai trades it
for an access token (1 h) and a refresh token (90 days, replaced on every refresh).

The SDK's handlers check PKCE, code expiry, redirect URIs and which client owns a token;
this module keeps the records. Tokens are stored as SHA-256 hashes in
<state_dir>/oauth.json, so a copy of the file can't call the server, and a client is only
written there once it has signed in: registering is open to anyone.

oauth.json is read once, at startup, and everything else (new registrations, sign-ins in
progress, codes, wrong-passphrase counts) lives in this process's memory, so the gateway
must run as one process: a second one (uvicorn --workers, another instance on the same
state) would refuse the first one's tokens, overwrite them on its next save, lose
sign-ins halfway and multiply the guesses allowed. It holds a lock on the state folder to
refuse a second process. Running more than one would need the tokens, that state and the
counting in a shared store.
"""

import contextlib
import errno
import hashlib
import hmac
import html
import ipaddress
import json
import logging
import os
import secrets
import sys
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.settings import (
    AuthSettings,
    ClientRegistrationOptions,
    RevocationOptions,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from mcp_gateway.config import Settings, StartupError

if sys.platform != "win32":  # Windows: no lock, one process is up to whoever runs it.
    import fcntl

log = logging.getLogger(__name__)

# The one scope there is: control of the agents.
SCOPE = "agents"
# The hosted Claude apps (web, desktop, mobile) all come back through this URL; no other
# may be registered, so a sign-in can't hand a code to anyone else.
REDIRECT_URIS = frozenset({"https://claude.ai/api/mcp/auth_callback"})
LOGIN_PATH = "/login"
ACCESS_TOKEN_TTL_S = 3600
REFRESH_TOKEN_TTL_S = 90 * 24 * 3600
CODE_TTL_S = 300
LOGIN_TTL_S = 600
# Registering and starting a sign-in need no credentials; this bounds what either can make
# the server hold in memory.
MAX_PENDING = 100
# Wrong passphrases: a sign-in link dies after this many,
MAX_TRIES_PER_SIGN_IN = 5
# a source address that made this many within the window is refused until they age out
# (per source, so a stranger guessing doesn't lock the owner out),
MAX_FAILURES = 10
# and this many from all sources together stop every sign-in: changing addresses doesn't
# buy more guesses than that.
MAX_FAILURES_ALL = 100
FAILURE_WINDOW_S = 900
# Sources tracked at once. A full table is never cleared early (that would forget a
# guesser); a new source then only counts toward MAX_FAILURES_ALL.
MAX_SOURCES = 1000
# The client id that tokens accepted through the static MCP_GATEWAY_TOKEN carry.
STATIC_TOKEN_CLIENT = "static-token"


class GatewayOAuth:
    """The SDK's OAuthAuthorizationServerProvider, plus the sign-in page."""

    def __init__(self, settings: Settings, clock: Callable[[], float] = time.time):
        self.passphrase = settings.oauth_passphrase.encode()
        self.static_token = settings.token.encode() if settings.token else None
        self.issuer = f"https://{settings.public_host}"
        # The connector URL exactly as entered in claude.ai; tokens are only for it.
        self.resource = f"{self.issuer}/mcp"
        self.resource_metadata_url = (
            f"{self.issuer}/.well-known/oauth-protected-resource/mcp"
        )
        self.clock = clock
        self._lock = _lock_state_dir(settings.state_dir)
        try:
            self.store = TokenStore(settings.state_dir / "oauth.json", clock)
        except BaseException:
            self.close()
            raise
        self._new_clients: OrderedDict[str, OAuthClientInformationFull] = OrderedDict()
        self._logins: OrderedDict[str, _SignIn] = OrderedDict()
        self._codes: OrderedDict[str, AuthorizationCode] = OrderedDict()
        # Times of wrong passphrases: all of them, and per source address.
        self._all_failures: deque[float] = deque()
        self._failures: dict[str, deque[float]] = {}

    def auth_settings(self) -> AuthSettings:
        return AuthSettings(
            issuer_url=self.issuer,
            resource_server_url=self.resource,
            validate_token_resource=True,
            required_scopes=[SCOPE],
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
            ),
            revocation_options=RevocationOptions(enabled=True),
        )

    def close(self) -> None:
        """Unlocks the state folder, at shutdown or when starting fails."""
        if self._lock is not None:
            os.close(self._lock)
            self._lock = None

    # --- Clients ----------------------------------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.store.clients.get(client_id) or self._new_clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = {str(uri) for uri in client_info.redirect_uris or ()}
        if not uris or not uris <= REDIRECT_URIS:
            raise RegistrationError(
                "invalid_redirect_uri",
                f"Only {', '.join(sorted(REDIRECT_URIS))} can be registered.",
            )
        _remember(self._new_clients, client_info.client_id, client_info)

    # --- Sign-in ----------------------------------------------------------------------

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        if params.resource is not None and params.resource.rstrip("/") != self.resource:
            raise AuthorizeError(
                "invalid_target", f"This server only issues tokens for {self.resource}."
            )
        request_id = secrets.token_urlsafe(32)
        _remember(
            self._logins,
            request_id,
            _SignIn(client.client_id, params, self.clock() + LOGIN_TTL_S),
        )
        return f"{self.issuer}{LOGIN_PATH}?request={request_id}"

    async def login(self, request: Request) -> Response:
        """The sign-in page (GET) and its form (POST)."""
        if request.method == "GET":
            request_id, passphrase = request.query_params.get("request", ""), None
        else:
            form = await request.form()
            request_id, passphrase = (
                str(form.get("request", "")),
                str(form.get("passphrase", "")),
            )
        sign_in = self._logins.get(request_id)
        client = await self.get_client(sign_in.client_id) if sign_in else None
        if not sign_in or not client or sign_in.expires_at < self.clock():
            self._logins.pop(request_id, None)
            return _page(
                "<p>This sign-in link has expired or was already used. Connect again from the "
                "Claude app.</p>",
                status=400,
            )
        params = sign_in.params
        if passphrase is None:
            return _sign_in_form(request_id, client, params)
        source = _source(request)
        if self._locked_out(source):
            log.warning(
                "OAuth sign-in refused for %s: too many wrong passphrases in %d s",
                source,
                FAILURE_WINDOW_S,
            )
            return _page(
                f"<p>Too many wrong passphrases. Try again in {FAILURE_WINDOW_S // 60} minutes.</p>",
                status=429,
            )
        if not hmac.compare_digest(passphrase.encode(), self.passphrase):
            self._count_failure(source)
            sign_in.wrong_tries += 1
            log.warning(
                "OAuth sign-in: wrong passphrase from %s (client %r)",
                source,
                client.client_name,
            )
            if sign_in.wrong_tries >= MAX_TRIES_PER_SIGN_IN:
                del self._logins[request_id]
                return _page(
                    "<p>Wrong passphrase too many times. Connect again from the Claude app.</p>",
                    status=403,
                )
            return _sign_in_form(
                request_id, client, params, error="Wrong passphrase.", status=403
            )
        del self._logins[request_id]
        code = AuthorizationCode(
            code=secrets.token_urlsafe(32),
            scopes=[SCOPE],
            expires_at=self.clock() + CODE_TTL_S,
            client_id=client.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=self.resource,
        )
        _remember(self._codes, code.code, code)
        log.info("OAuth sign-in succeeded (client %r)", client.client_name)
        return RedirectResponse(
            construct_redirect_uri(
                str(params.redirect_uri), code=code.code, state=params.state
            ),
            status_code=302,
            headers={"Cache-Control": "no-store"},
        )

    def _locked_out(self, source: str) -> bool:
        self._forget_old_failures()
        return (
            len(self._all_failures) >= MAX_FAILURES_ALL
            or len(self._failures.get(source, ())) >= MAX_FAILURES
        )

    def _count_failure(self, source: str) -> None:
        now = self.clock()
        self._all_failures.append(now)
        if source in self._failures or len(self._failures) < MAX_SOURCES:
            self._failures.setdefault(source, deque()).append(now)

    def _forget_old_failures(self) -> None:
        cutoff = self.clock() - FAILURE_WINDOW_S
        for failures in (self._all_failures, *self._failures.values()):
            while failures and failures[0] < cutoff:
                failures.popleft()
        self._failures = {
            source: failures for source, failures in self._failures.items() if failures
        }

    # --- Tokens -----------------------------------------------------------------------

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        return self._codes.get(authorization_code)

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        # Codes are good for one exchange.
        if self._codes.pop(authorization_code.code, None) is None:
            raise TokenError("invalid_grant", "authorization code was already used")
        return self.store.issue(client, authorization_code.scopes)

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        record = self.store.find(refresh_token, "refresh")
        if record is None:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=record["client_id"],
            scopes=record["scopes"],
            expires_at=record["expires_at"],
            resource=self.resource,
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        return self.store.rotate(refresh_token.token, client, scopes)

    async def load_access_token(self, token: str) -> AccessToken | None:
        # The static token is checked here too: the SDK takes one source of access tokens.
        if self.static_token and hmac.compare_digest(token.encode(), self.static_token):
            return AccessToken(
                token=token,
                client_id=STATIC_TOKEN_CLIENT,
                scopes=[SCOPE],
                resource=self.resource,
            )
        record = self.store.find(token, "access")
        if record is None:
            return None
        return AccessToken(
            token=token,
            client_id=record["client_id"],
            scopes=record["scopes"],
            expires_at=record["expires_at"],
            resource=self.resource,
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        self.store.revoke(token.token)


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


def _lock_state_dir(state_dir: Path) -> int | None:
    """Locks the state folder for this process, or fails if another one has (see the top).

    A POSIX lock is per process, so a restart within one process (as in the tests) can
    take it again, and the system drops it when the process ends, however it ends.
    """
    path = state_dir / "oauth.lock"
    try:
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if sys.platform == "win32":
            return None
        lock = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as error:
        advice = _advice(
            error, otherwise=" MCP_GATEWAY_STATE_DIR must be a writable folder."
        )
        raise StartupError(f"Can't open {path} ({error.strerror}).{advice}") from None
    try:
        fcntl.lockf(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        os.close(lock)
        if error.errno not in (errno.EACCES, errno.EAGAIN):
            raise StartupError(f"Can't lock {path} ({error.strerror}).") from None
        raise StartupError(
            f"Another mcp-gateway process is using {state_dir}. Run one process only (no "
            "uvicorn --workers): each reads oauth.json only at startup and keeps sign-ins and "
            "wrong-passphrase counts in its memory."
        ) from None
    return lock


def _advice(error: OSError, otherwise: str = "") -> str:
    # E.g. a file left owned by root after starting the gateway by hand as root.
    if error.errno in (errno.EACCES, errno.EPERM):
        return " The folder and its files must belong to the user mcp-gateway runs as."
    return otherwise


@dataclass
class _SignIn:
    """A sign-in started at /authorize and not finished yet."""

    client_id: str
    params: AuthorizationParams
    expires_at: float
    wrong_tries: int = 0


def _source(request: Request) -> str:
    """Where a request comes from, for counting wrong passphrases.

    Behind the tunnel the peer is the local cloudflared, and the address is the one
    Cloudflare saw, from CF-Connecting-IP (Cloudflare sets it; a client can't forge it
    through the tunnel). Behind another reverse proxy on this host it is the last
    X-Forwarded-For entry, the one the proxy added. From any other peer the headers are
    ignored. IPv6 addresses count by /64, the block one host usually has to itself.
    """
    peer = request.client.host if request.client else "?"
    address = peer
    if _is_loopback(peer):
        forwarded = (
            request.headers.get("x-forwarded-for", "").rsplit(",", 1)[-1].strip()
        )
        address = request.headers.get("cf-connecting-ip") or forwarded or peer
        # Not a free-form key: a value that isn't an address counts as the peer.
        if not _is_address(address):
            address = peer
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def _is_address(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _is_loopback(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _remember(entries: OrderedDict, key: str, value) -> None:
    entries[key] = value
    while len(entries) > MAX_PENDING:
        entries.popitem(last=False)


def _sign_in_form(
    request_id: str,
    client: OAuthClientInformationFull,
    params: AuthorizationParams,
    error: str | None = None,
    status: int = 200,
) -> Response:
    # The MCP spec asks the consent page to show where the user is sent back to.
    destination = urlsplit(str(params.redirect_uri)).hostname or "?"
    name = html.escape(client.client_name or "An app")
    body = f"""
<p><strong>{name}</strong> wants to control the Claude Code agents on your agent host.
After you sign in, you go back to <strong>{html.escape(destination)}</strong>.</p>
{f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ""}
<form method="post" action="{LOGIN_PATH}">
  <input type="hidden" name="request" value="{html.escape(request_id)}">
  <label for="passphrase">Passphrase</label>
  <input id="passphrase" name="passphrase" type="password" autocomplete="current-password" required autofocus>
  <button type="submit">Allow</button>
</form>
<p class="note">Only continue if you are connecting claude-remote in Claude right now.</p>"""
    # After the POST the browser follows a redirect to claude.ai; form-action must allow it.
    return _page(body, status, form_action=f"'self' https://{destination}")


def _page(body: str, status: int, form_action: str = "'self'") -> Response:
    document = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>claude-remote sign-in</title>
<style>
  :root {{ color-scheme: light dark; --bg: #f6f5f2; --fg: #1d1c1a; --muted: #6b6862; --card: #fff;
           --line: #d9d6cf; --accent: #c2410c; --error: #b91c1c; }}
  @media (prefers-color-scheme: dark) {{
    :root {{ --bg: #191816; --fg: #ecebe8; --muted: #a29f98; --card: #24221f; --line: #3a3833;
             --accent: #f97316; --error: #f87171; }}
  }}
  body {{ margin: 0; background: var(--bg); color: var(--fg);
         font: 16px/1.5 system-ui, -apple-system, sans-serif; }}
  main {{ max-width: 26rem; margin: 12vh auto; padding: 1.5rem; background: var(--card);
         border: 1px solid var(--line); border-radius: 12px; }}
  h1 {{ font-size: 1.25rem; margin: 0 0 1rem; }}
  label {{ display: block; font-weight: 600; margin: 1rem 0 .25rem; }}
  input {{ box-sizing: border-box; width: 100%; padding: .65rem .75rem; font: inherit;
          border: 1px solid var(--line); border-radius: 8px; background: var(--bg); color: var(--fg); }}
  button {{ margin-top: 1rem; width: 100%; padding: .7rem; font: inherit; font-weight: 600;
           border: 0; border-radius: 8px; background: var(--accent); color: #fff; }}
  .error {{ color: var(--error); font-weight: 600; }}
  .note {{ color: var(--muted); font-size: .875rem; margin-bottom: 0; }}
  @media (max-width: 30rem) {{ main {{ margin: 0; border: 0; border-radius: 0; min-height: 100vh; }} }}
</style>
</head>
<body><main><h1>Sign in to claude-remote</h1>{body}</main></body>
</html>"""
    return HTMLResponse(
        document,
        status_code=status,
        headers={
            "Cache-Control": "no-store",
            # The request id is in the page's URL.
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": (
                f"default-src 'none'; style-src 'unsafe-inline'; form-action {form_action}; "
                "frame-ancestors 'none'; base-uri 'none'"
            ),
        },
    )
