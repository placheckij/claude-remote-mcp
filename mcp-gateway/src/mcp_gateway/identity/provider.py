"""The SDK's authorization server provider: clients, codes and tokens."""

import time
from collections import OrderedDict
from collections.abc import Callable

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.server.auth.settings import (
    AuthSettings,
    ClientRegistrationOptions,
    RevocationOptions,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from mcp_gateway.identity.rules import LOGIN_PATH, REDIRECT_URIS, SCOPE
from mcp_gateway.identity.sign_in import SignIn, _remember
from mcp_gateway.identity.tokens import TokenStore
from mcp_gateway.infra.json_state import Disk
from mcp_gateway.infra.settings import Settings
from mcp_gateway.infra.state_lock import StateDirLock


class GatewayOAuth:
    """The SDK's OAuthAuthorizationServerProvider. Its sign-in page is `sign_in.login`."""

    def __init__(
        self,
        settings: Settings,
        clock: Callable[[], float] = time.time,
        disk: Disk | None = None,
    ):
        self.issuer = f"https://{settings.public_host}"
        # The connector URL exactly as entered in claude.ai; tokens are only for it.
        self.resource = f"{self.issuer}/mcp"
        self.resource_metadata_url = (
            f"{self.issuer}/.well-known/oauth-protected-resource/mcp"
        )
        self._lock = StateDirLock(settings.state_dir)
        try:
            self.store = TokenStore(
                settings.state_dir / "oauth.json",
                clock,
                settings.refresh_token_days * 24 * 3600,
                disk,
            )
        except BaseException:
            self.close()
            raise
        self._new_clients: OrderedDict[str, OAuthClientInformationFull] = OrderedDict()
        self._codes: OrderedDict[str, AuthorizationCode] = OrderedDict()
        self.sign_in = SignIn(
            settings.oauth_passphrase,
            self.resource,
            clock,
            self.get_client,
            self._codes,
        )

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
        self._lock.release()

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
        request_id = self.sign_in.start(client.client_id, params)
        return f"{self.issuer}{LOGIN_PATH}?request={request_id}"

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
