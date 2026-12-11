# Security model

claude-remote-mcp lets a caller on the internet drive Claude Code agents on your
computers. This page lists what stands between that caller and an agent: the trust
boundaries, the defence at each one, and what is deliberately left out. To report a
vulnerability, see [SECURITY.md](../SECURITY.md).

## Trust boundaries

```text
Claude app ──HTTPS, OAuth access token──▶ Cloudflare ──tunnel──▶ mcp-gateway
                                                                     │
          agent host ──LAN, enrollment secret (once)──▶ gateway ─────┤
                                                                     ▼
                                   agent-bridge ◀──LAN HTTP, the host's bearer token
                                        │
                                        ▼ allowed roots, agent limit, trust root
                                  herdr ▶ Claude Code agents
```

1. **Internet to gateway.** Cloudflare terminates TLS. The tunnel forwards only `/mcp`
   and the OAuth paths, and `/mcp` needs an access token from the passphrase sign-in.
2. **LAN to gateway.** The gateway listens on the LAN for enrollment and the webhook
   only; everything else answers loopback (cloudflared) only.
3. **Gateway to agent host.** Each agent host has its own bearer token, sent over plain
   HTTP on the LAN. agent-bridge isn't reachable from the internet.
4. **agent-bridge to agents.** Allowed roots, the agent limit and the trust root bound
   what a request can start or change.

How the layers fit together: [architecture.md](architecture.md).

## Internet to gateway

In order, from the outside in:

1. **Cloudflare Tunnel.** The gateway host opens an outbound connection; no port is
   opened on the router.
2. **Ingress rule.** The tunnel forwards only `/mcp`, `/authorize`, `/login`, `/token`,
   `/register`, `/revoke` and the two `/.well-known/oauth-*` paths. Every other path,
   `/healthz` included, gets `404` from cloudflared and never reaches mcp-gateway.
3. **Loopback only.** mcp-gateway serves `/mcp`, the sign-in and everything but the LAN
   routes to loopback callers only, where cloudflared calls from; anyone else gets `404`.
   uvicorn runs with `--no-proxy-headers`, so `X-Forwarded-For` can't make a remote
   caller look local.
4. **OAuth access token.** Every `/mcp` request needs `Authorization: Bearer <token>`
   with an unexpired access token the gateway issued. Refusals are logged with the
   request's headers, values of unknown headers replaced by their length.
5. **Host and Origin.** `/mcp` accepts only `MCP_GATEWAY_PUBLIC_HOST` (or `localhost`
   and `127.0.0.1` with a port) as `Host` (`421` otherwise), and only
   `https://claude.ai` or `https://claude.com` as `Origin`, or none (`403` otherwise).
   This is DNS-rebinding protection.
6. **Optional: Cloudflare Access** with a service token, checked by Cloudflare before a
   request reaches the gateway host; see
   [mcp-gateway/install-by-hand.md](mcp-gateway/install-by-hand.md).

### The sign-in

mcp-gateway is its own OAuth authorization server, for one user with one passphrase
(`MCP_GATEWAY_OAUTH_PASSPHRASE`, 16 characters or more; setup generates 96 random bits).

- **Callback.** Only `https://claude.ai/api/mcp/auth_callback` can be registered, so a
  sign-in can't hand a code to anyone else. Codes need PKCE (S256).
- **Guessing.** A sign-in link dies after 5 wrong passphrases. An address with 10 within
  15 minutes is refused until they age out; 100 from all addresses together stop every
  sign-in for those 15 minutes, while tokens already issued keep working.
- **Tokens.** Access tokens last 1 hour, refresh tokens 90 days by default, replaced on
  every refresh. `oauth.json` (mode 600) holds SHA-256 hashes of them, never the tokens.
  `/revoke` ends a token and its pair.

Lifetimes, storage and revocation in full: [mcp-gateway/oauth.md](mcp-gateway/oauth.md).

## LAN to gateway

The gateway listens on every interface so agent hosts can enroll and a LAN service can
register the webhook. Only those routes (`/enroll`, `/bridges/*`, `/webhook`) answer
callers other than loopback, and only callers that are:

- on a private, loopback or link-local address, and
- not forwarded by the tunnel (no `CF-Connecting-IP` or `CF-Ray` header).

Everyone else gets `404`, before any secret is checked, so outsiders can't tell the
routes exist. The tunnel doesn't publish them either.

- **Enrollment.** `sudo mcp-gateway enroll` opens a 30-minute window with a 96-bit
  secret, kept only as a hash in `enrollment.json` (mode 600). Three wrong strings lock
  an address out of the window; ten in all close it. The gateway adds a host only once
  its address answers `/info` with the id it enrolled with.
- **Changing a host's record** (its address, name, or removing it) needs that host's
  own token.
- **Webhook.** Registering needs the gateway key, kept only as a hash in `webhook.json`
  (mode 600). Five wrong keys lock an address out for 15 minutes.

Enrollment in full: [enrollment.md](enrollment.md). The webhook:
[mcp-gateway/webhook.md](mcp-gateway/webhook.md).

### What the gateway may be made to call

- An address a bridge enrolls with or reports must be `http://` to an IP address that
  is private, loopback or link-local. `sudo mcp-gateway bridges add`, run on the gateway
  host, takes any `http(s)://` URL.
- A webhook URL must be `http://` to an IP address in a private range (10/8,
  172.16/12, 192.168/16, fc00::/7): not loopback, link-local or a metadata address, with
  no credentials, query or fragment.

Webhook events carry tool arguments and replies as they are, prompts included. Each is
signed with HMAC-SHA256 under the registration's secret.

## Gateway to agent host

- **Bearer token.** Every agent-bridge route needs `Authorization: Bearer
  $AGENT_BRIDGE_TOKEN` (32 characters or more), compared in constant time. Each host has
  its own; the gateway keeps them in `bridges.json` (mode 600).
- **Listening.** agent-bridge listens on one LAN address (`AGENT_BRIDGE_HOST`), never
  `0.0.0.0`; `127.0.0.1` when the gateway runs on the same machine. On Windows, setup
  opens the port in the firewall on Private networks only.
- **No TLS on the LAN.** Traffic between the gateway and agent-bridge is plain HTTP. It
  carries each host's token, and the window's secret when a host enrolls.
- **Arguments.** The gateway checks agent ids, prompt length and waits before calling a
  host. agent-bridge resolves and checks project names and paths itself.

## agent-bridge to agents

- **Allowed roots.** A new agent starts only in a folder under
  `AGENT_BRIDGE_ALLOWED_ROOTS`, after symlinks and `..` are resolved (`403
  path_not_allowed`). Every herdr agent can be read, but prompting, answering, renaming or
  stopping works only for agents under the roots, ones started by hand included (`403
  agent_not_allowed`), so a misheard id can't reach an agent you keep elsewhere.
- **Agent limit.** No new agent while `AGENT_BRIDGE_MAX_AGENTS` (10 by default) or more
  herdr agents exist, counting ones started by hand. The count and the start are
  serialized.
- **Folder trust.** agent-bridge marks a folder trusted only under
  `AGENT_BRIDGE_TRUST_ROOT`, and only in a separate Claude config, never in the default
  one (`~/.claude.json`, `~/.claude/`). It refuses to start, or refuses each start, if the
  config is the default one; folders are compared on disk, so letter case and symlinks
  don't get around this.
- **Accounts.** An agent starts on the account the request names, else the one set up
  for its folder. agent-bridge reads each agent's process environment to name its
  account and keeps only `CLAUDE_CONFIG_DIR`.

Accounts and trust in full: [agent-bridge/claude-config.md](agent-bridge/claude-config.md).
Routes and refusals: [agent-bridge/http-api.md](agent-bridge/http-api.md).

### Restore after a herdr restart

Restoring skips the allowed roots, the agent limit and the trust root. It is bounded
instead by what it restores:

- only Claude agents that were running in herdr, from `agents.json` (mode 600 on macOS
  and Linux), each on its saved folder, account and arguments; never one stopped through
  agent-bridge;
- never a folder Claude Code doesn't already trust;
- it closes only a pane running a saved agent's conversation under other arguments or
  another account, or the idle shell herdr left where an agent was.

The exact rules: [agent-bridge/agent-restore.md](agent-bridge/agent-restore.md).

## Secrets at rest

| Secret | Where | Protection |
|---|---|---|
| The passphrase | `/etc/mcp-gateway/env` | `root:mcp-gateway`, mode 640 |
| OAuth clients and token hashes | `oauth.json` in the gateway's state folder | mode 600, folder mode 700 |
| Agent hosts and their tokens | `bridges.json` | mode 600 |
| Enrollment secret (hash) | `enrollment.json` | mode 600 |
| Webhook key (hash) and registration | `webhook.json` | mode 600 |
| Tunnel credentials | cloudflared's folder | mode 600 |
| agent-bridge's token | its env file on the agent host | mode 600, folder mode 700 on macOS and Linux |

`mcp-gateway setup` runs the service from a root-owned copy in `/opt/mcp-gateway`, as
its own user. Keep tokens out of command lines: setup reads them from the environment
or asks without echoing. Where each file is: [mcp-gateway/configuration.md](mcp-gateway/configuration.md),
[agent-bridge/configuration.md](agent-bridge/configuration.md).

## Out of scope

- **What an agent does once it runs.** Agents start with the Claude Code permission
  mode you configure (`AGENT_BRIDGE_CLAUDE_ARGS`, `--permission-mode auto` by default);
  a restored agent keeps the arguments it ran with.
- **Anyone holding a credential.** The passphrase, a valid OAuth token, a host's bearer
  token, or a shell on the gateway host or an agent host gives that access by design.
- **The LAN.** An attacker who can read the plain-HTTP LAN traffic gets the bearer
  tokens, and an open window's secret. Keep the LAN trusted, or add a host over a VPN
  with `bridges add`.
- **Third-party software.** claude.ai, Claude Code, herdr, Cloudflare and uv.
