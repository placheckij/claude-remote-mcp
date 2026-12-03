"""The SDK's authorization server provider: clients, sign-ins, codes and tokens."""

import hmac
import logging
import os
import secrets
import time
from collections import OrderedDict, deque
from collections.abc import Callable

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
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from mcp_gateway.config import Settings
from mcp_gateway.oauth.rules import (
    CODE_TTL_S,
    FAILURE_WINDOW_S,
    LOGIN_PATH,
    LOGIN_TTL_S,
    MAX_FAILURES,
    MAX_FAILURES_ALL,
    MAX_PENDING,
    MAX_SOURCES,
    MAX_TRIES_PER_SIGN_IN,
    REDIRECT_URIS,
    SCOPE,
    STATIC_TOKEN_CLIENT,
)
from mcp_gateway.oauth.sign_in import _page, _sign_in_form, _SignIn, _source
from mcp_gateway.oauth.state_dir import _lock_state_dir
from mcp_gateway.oauth.tokens import TokenStore

log = logging.getLogger(__name__)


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


def _remember(entries: OrderedDict, key: str, value) -> None:
    entries[key] = value
    while len(entries) > MAX_PENDING:
        entries.popitem(last=False)
