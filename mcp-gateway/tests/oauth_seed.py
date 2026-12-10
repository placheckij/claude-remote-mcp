"""A signed-in connector for tests that call /mcp, without the sign-in flow."""

import time
from pathlib import Path

from mcp.shared.auth import OAuthClientInformationFull

from mcp_gateway.identity.rules import REDIRECT_URIS, SCOPE
from mcp_gateway.identity.tokens import TokenStore


def seed_access_token(state_dir: Path) -> str:
    """An access token valid in state_dir/oauth.json, issued there by TokenStore. Call it
    before the app is built: the store reads the file once."""
    client = OAuthClientInformationFull(
        client_id="test-client", redirect_uris=list(REDIRECT_URIS)
    )
    state_dir.mkdir(parents=True, exist_ok=True)
    store = TokenStore(state_dir / "oauth.json", time.time)
    return store.issue(client, [SCOPE]).access_token
