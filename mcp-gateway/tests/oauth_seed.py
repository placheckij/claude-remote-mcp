"""A signed-in connector for tests that call /mcp, without the sign-in flow."""

import hashlib
import json
import time
from pathlib import Path

from mcp.shared.auth import OAuthClientInformationFull


def seed_access_token(state_dir: Path, token: str) -> None:
    """Writes state_dir/oauth.json as TokenStore reads it, with `token` a valid access
    token for an hour. Call it before the app is built: the store reads the file once."""
    client = OAuthClientInformationFull(
        client_id="test-client",
        redirect_uris=["https://claude.ai/api/mcp/auth_callback"],
    )
    state = {
        "clients": {"test-client": client.model_dump(mode="json")},
        "tokens": {
            hashlib.sha256(token.encode()).hexdigest(): {
                "kind": "access",
                "client_id": "test-client",
                "grant": "g",
                "scopes": ["agents"],
                "expires_at": int(time.time()) + 3600,
            }
        },
    }
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "oauth.json").write_text(json.dumps(state))
