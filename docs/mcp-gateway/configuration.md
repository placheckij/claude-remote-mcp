# mcp-gateway configuration

The settings the gateway reads, the files it keeps, and its command line. For what
`mcp-gateway setup` installs and where, see [install.md](install.md).

## Settings

The gateway reads `MCP_GATEWAY_*` variables from its environment, or from a `.env` file
in its working directory; the environment wins. An empty variable counts as unset, and
other `MCP_GATEWAY_*` names are ignored. With `mcp-gateway setup`, the service reads them
from `/etc/mcp-gateway/env` (owned by root, readable by the `mcp-gateway` group, mode 640).

| Variable | Required | Meaning |
|---|---|---|
| `MCP_GATEWAY_OAUTH_PASSPHRASE` | yes | The passphrase typed on the sign-in page when the connector is added; at least 16 characters. See [oauth.md](oauth.md). |
| `MCP_GATEWAY_STATE_DIR` | yes | The folder the gateway keeps its state in (see [State files](#state-files)), e.g. `/var/lib/mcp-gateway`. Created with mode 700 if missing. |
| `MCP_GATEWAY_PUBLIC_HOST` | yes | The tunnel hostname in lowercase, e.g. `mcp.example.com`. The `Host` check on `/mcp` is exact: it accepts this name, and `127.0.0.1:<port>` or `localhost:<port>` for local calls. The OAuth issuer is `https://<host>` and the connector URL `https://<host>/mcp`. |
| `MCP_GATEWAY_REFRESH_TOKEN_DAYS` | no | How long the connector stays signed in without being used: the refresh token's lifetime in days, 1–365, default 90. Each refresh starts it again. A change applies to refresh tokens issued after the restart. |
| `MCP_GATEWAY_PORT` | no | Command line only, and read from the environment only, not from `.env`: the port `mcp-gateway enroll` puts in the enrollment string. Default 8766; the wrapper that setup installs sets it to the port the service listens on. |

A missing or invalid setting stops the gateway at startup with one log line per problem,
naming the variable, e.g. `MCP_GATEWAY_STATE_DIR: must be set`.

`mcp-gateway setup` also takes `MCP_GATEWAY_OAUTH_PASSPHRASE` and
`MCP_GATEWAY_REFRESH_TOKEN_DAYS` from your environment, writes them to
`/etc/mcp-gateway/env` and keeps them on later runs. Its other inputs (`PUBLIC_HOST`,
`PORT`, `TUNNEL_NAME`, `ROTATE_PASSPHRASE`) are described in [install.md](install.md).
Optionally, `AGENT_BRIDGE_URL` makes setup add an agent-bridge set up by hand, as
`bridges add` does (below), with its token from `AGENT_BRIDGE_TOKEN` or asked for. Setup
fails on a token without that URL, or on a new token for a URL that is already an agent
host.

The server itself runs under uvicorn, which takes the listening address and port:

```sh
uvicorn mcp_gateway.server:main --factory --host 0.0.0.0 --port 8766 --no-server-header --no-proxy-headers
```

Run one process only (no `--workers`), and `--no-proxy-headers`, so the tunnel's requests
are seen as coming from `127.0.0.1`. [install-by-hand.md](install-by-hand.md) explains both.

## State files

Everything the gateway keeps lives in `MCP_GATEWAY_STATE_DIR`. Each file is mode 600 and
is written to a temporary file, synced and renamed over the old one, so a crash leaves
either the old file or the new one.

| File | Holds |
|---|---|
| `oauth.json` | The clients that signed in and SHA-256 hashes of their tokens, never the tokens. Read once, at startup. See [oauth.md](oauth.md). |
| `bridges.json` | The agent hosts: for each, its id, name, URL and bearer token, its last `GET /info` answer, and when it enrolled. The running gateway picks up changes before its next request. See [enrollment.md](../enrollment.md). |
| `enrollment.json` | The gateway's id and the open enrollment window: a hash of its secret and when it closes. |
| `webhook.json` | A hash of the webhook key and the current registration. See [webhook.md](webhook.md). |
| `oauth.lock` | Held by the running gateway for as long as it runs, so a second gateway process on the same folder refuses to start. |
| `<file>.lock` | One beside each of `bridges.json`, `enrollment.json` and `webhook.json`; taken while that file is changed, by the gateway or the command line. |
| `bridges.lock`, `enrollment.lock`, `webhook.lock` | Older locks, still taken alongside the `<file>.lock` ones so an older gateway on the same folder stays locked out. Don't delete them while mcp-gateway runs. |

A damaged state file stops the gateway at startup with a message naming the file. To sign
every connector out, stop the gateway, delete `oauth.json` and start it again; see
[operations.md](operations.md).

## Command line

```text
mcp-gateway [--version] [--state-dir DIR] <command> ...
```

- `--state-dir DIR`: the state folder to work on. Default: `MCP_GATEWAY_STATE_DIR`, also
  read from `.env`. Every command but `setup` needs one.
- `--version`: prints the installed version.

After `mcp-gateway setup`, `/usr/local/bin/mcp-gateway` is a wrapper: run with `sudo`, it
runs the service's install as the `mcp-gateway` user on `/var/lib/mcp-gateway`, so the
state files stay the service's own. Without the wrapper, a command run as root drops to the
user who owns the state folder before touching it.

| Command | Does |
|---|---|
| `setup` | Installs or updates the service, the Cloudflare Tunnel and the settings on a Debian-based Linux host with systemd, using `sudo`; keeps what is already installed. Run it as yourself from the `mcp-gateway` that `uv tool install` put in `~/.local/bin`, not through the wrapper. See [install.md](install.md). |
| `enroll [--address ADDR] [--port PORT]` | Opens a 30-minute window for agent hosts to enroll and prints the `agent-bridge enroll '<string>'` command to run on each. `--address` is this host's LAN address (default: the one the default route uses); it must be a private, loopback or link-local IP without a zone, and the gateway must answer there. `--port` defaults to `MCP_GATEWAY_PORT`, else 8766. A new window replaces the previous one. See [enrollment.md](../enrollment.md). |
| `webhook key` | Prints a new webhook key once, keeping only its hash; replaces any previous key. See [webhook.md](webhook.md). |
| `bridges add URL [--name NAME]` | Adds an agent-bridge by its URL, e.g. `http://192.168.1.20:8765`. Asks for its token, or takes an exported `AGENT_BRIDGE_TOKEN` (`sudo --preserve-env=AGENT_BRIDGE_TOKEN`). The name comes from the bridge's `/info` unless `--name` gives one. |
| `bridges list` | Lists the agent hosts with their URLs, after asking each one's `/info` (5 s at most): its version, or why it didn't answer. |
| `bridges rename NAME NEW_NAME` | Renames an agent host; the name is the host part of its agent ids. |
| `bridges remove NAME` | Removes an agent host. |

Host names, ids and the rules for `bridges` commands are in [enrollment.md](../enrollment.md).

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Done. |
| 1 | Refused or failed; the reason is printed to stderr (e.g. no state folder set, a name already taken, a state file that can't be read). For `setup`, the setup script's own exit code. |
| 2 | Invalid arguments (printed with the usage). |
