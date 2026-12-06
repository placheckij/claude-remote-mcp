"""OAuth sign-in for the claude.ai connector: mcp-gateway is its own authorization server.

One user, one passphrase. claude.ai registers itself (dynamic client registration) and
sends the user to /authorize, which forwards to the sign-in page here. The right
passphrase becomes an authorization code for claude.ai's callback, and claude.ai trades it
for an access token (1 h) and a refresh token (90 days, replaced on every refresh).

The SDK's handlers check PKCE, code expiry, redirect URIs and which client owns a token;
this package keeps the records. Tokens are stored as SHA-256 hashes in
<state_dir>/oauth.json, so a copy of the file can't call the server, and a client is only
written there once it has signed in: registering is open to anyone.

oauth.json is read once, at startup, and everything else (new registrations, sign-ins in
progress, codes, wrong-passphrase counts) lives in this process's memory, so the gateway
must run as one process: a second one (uvicorn --workers, another instance on the same
state) would refuse the first one's tokens, overwrite them on its next save, lose
sign-ins halfway and multiply the guesses allowed. The gateway holds a lock on the state
folder (infra/state_lock.py) to refuse a second process. Running more than one would need
the tokens, that state and the counting in a shared store.
"""

from mcp_gateway.identity.provider import GatewayOAuth
from mcp_gateway.identity.rules import LOGIN_PATH
from mcp_gateway.identity.tokens import TokenStore

__all__ = ["LOGIN_PATH", "GatewayOAuth", "TokenStore"]
