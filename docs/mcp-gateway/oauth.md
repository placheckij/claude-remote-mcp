# OAuth

mcp-gateway is its own OAuth authorization server, for one user with one passphrase
(`MCP_GATEWAY_OAUTH_PASSPHRASE`). Every `/mcp` request needs an access token from this
sign-in. Adding the connector in claude.ai is covered in
[Getting started](../getting-started.md); the other defence layers in
[Security model](../security-model.md).

## Sign-in flow

When the connector is added, claude.ai:

1. gets a `401` from `/mcp` with
   `WWW-Authenticate: Bearer resource_metadata="https://<host>/.well-known/oauth-protected-resource/mcp"`,
   reads that document, then `/.well-known/oauth-authorization-server`;
2. registers itself at `/register` (dynamic client registration, as a public client);
3. opens `/authorize` in the browser, which forwards to the sign-in page `/login`. The
   page names the client and the site the browser returns to (claude.ai), and asks for
   the passphrase;
4. after **Allow**, receives an authorization code at its callback, trades it for tokens at
   `/token` (PKCE, S256), and calls `/mcp` with the access token.

The issuer is `https://<host>` and the only resource is `https://<host>/mcp`, where
`<host>` is `MCP_GATEWAY_PUBLIC_HOST` (for example `mcp.example.com`). A request for
tokens for any other resource is refused (`invalid_target`). There is one scope,
`agents`.

These are the paths the tunnel publishes besides `/mcp`: `/authorize`, `/login`,
`/token`, `/register`, `/revoke`, `/.well-known/oauth-authorization-server` and
`/.well-known/oauth-protected-resource/mcp`.

## Token lifetimes

| What | Lifetime |
|---|---|
| Access token | 1 hour; claude.ai refreshes it by itself |
| Refresh token | 90 days by default (`MCP_GATEWAY_REFRESH_TOKEN_DAYS`, 1–365), counted from its last use: each refresh replaces both tokens, and the old pair stops working. A changed value applies to refresh tokens issued after the restart |
| Sign-in link (`/login?request=…`) | 10 minutes |
| Authorization code | 5 minutes, good for one exchange |

An expired or used sign-in link answers `400` with *This sign-in link has expired or was
already used. Connect again from the Claude app.* A connector left unused for longer than
the refresh token's lifetime is signed out, and claude.ai asks you to connect again.

## Limits

| Limit | Rule |
|---|---|
| Callback | only `https://claude.ai/api/mcp/auth_callback` can be registered, so a sign-in can't hand a code to anyone else. Claude Code's loopback callback isn't accepted |
| Wrong passphrase, per sign-in link | the link dies after 5 (`403`); connect again from the Claude app |
| Wrong passphrase, per source address | 10 within 15 minutes and the address is refused (`429`) until they age out, so one stranger guessing doesn't lock you out |
| Wrong passphrase, all sources | 100 within 15 minutes stop every sign-in until they age out; tokens already issued keep working |
| Pending state | at most 100 each of registrations that haven't signed in yet, sign-ins in progress and unused codes; the oldest is dropped for a new one |

Each wrong passphrase is logged with the source address and the client's name. The
source address is Cloudflare's `CF-Connecting-IP` when the request comes from the local
cloudflared, the last `X-Forwarded-For` entry when it comes from another reverse proxy
on this host, and otherwise the peer's address. IPv6 addresses count by /64.

Someone could send you a sign-in link they started. The code it produces can only go to
claude.ai, where it only completes the sign-in that claude.ai itself started (its
`state`), and the page says to continue only while you are connecting in Claude.

## Storage

`MCP_GATEWAY_STATE_DIR/oauth.json` (mode 600) holds the clients that are signed in and
SHA-256 hashes of their tokens, never the tokens. Expired tokens, and clients with no
tokens left, are dropped on each save. Registrations that haven't signed in yet, sign-ins
in progress, unused codes and the wrong-passphrase counts live in memory only, which is
why mcp-gateway runs as a single process (see
[Install by hand](install-by-hand.md)).

- **Writes.** Each save goes to a new temporary file, synced to disk and renamed over the
  old one, so a crash leaves either the old file or the new one; on Linux, so does a
  power cut.
- **Startup.** The file is read once and checked whole. A damaged file stops the gateway
  with a message naming the file, the bad fields and the client ids involved, never
  field values or token hashes. Deleting it signs the connector out.
- **Restart.** Tokens survive it. A sign-in page or code that was open is lost; sign in
  again.
- **Failed saves.** A sign-in or refresh whose save fails (a full disk, for example)
  fails and changes nothing: a refresh can be retried with the same refresh token, a
  sign-in is started again.

## Revocation

`/revoke` ends a token together with the rest of its sign-in: the current access and
refresh token both stop working.

A revocation must not fail open. If its save fails, it still takes effect at once, and
`oauth.json`, which still lists the revoked tokens, is deleted (that needs no space). A
restart before the next successful save then signs every client out instead of bringing
the revoked tokens back, and that save writes the file again.

When a revocation can't be made safe on disk (the file can't be deleted, or its folder
won't sync, so a power cut could undo it), an error in the log says so and what to do.
Until a save is fully on disk, each save that isn't is logged as an error too, also
after a restart if the state folder won't sync then. The usual fix, once the disk can be
written, is to stop mcp-gateway, delete `oauth.json` and start it again. On a read-only
disk, don't stop it: the revocation holds only while the process runs.

To sign every connector out, or to change the passphrase, see
[Operations](operations.md). A new passphrase only affects the next sign-in.
