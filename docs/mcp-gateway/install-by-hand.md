# Installing mcp-gateway by hand

`mcp-gateway setup` installs the gateway on a Debian-based Linux with systemd
([install.md](install.md)). Install it by hand on any other system (another Linux,
macOS, Windows), or to publish it through a different tunnel or reverse proxy.

Then add the connector in claude.ai ([getting-started.md](../getting-started.md)).

<!-- toc -->
**Contents**

- [1. Install the package](#1-install-the-package)
- [2. Configure it](#2-configure-it)
- [3. Run it as a service](#3-run-it-as-a-service)
- [4. Publish it over HTTPS](#4-publish-it-over-https)
  - [Cloudflare Tunnel](#cloudflare-tunnel)
  - [Another reverse proxy](#another-reverse-proxy)
- [5. Add the agent hosts](#5-add-the-agent-hosts)
- [Optional: Cloudflare Access with a service token](#optional-cloudflare-access-with-a-service-token)
<!-- /toc -->

## 1. Install the package

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). Then install the
package into a virtual environment in a folder `<dir>` the server's user can read, such as
`/opt/mcp-gateway` created as root. Keep its Python in that folder too: uv would otherwise
use or download one in your home folder.

```sh
UV_PYTHON_INSTALL_DIR=<dir>/python uv venv --managed-python --python 3.11 <dir>/venv
uv pip install --python <dir>/venv claude-remote-mcp-gateway
```

The commands are in `<dir>/venv/bin/` (`<dir>\venv\Scripts\` on Windows).

## 2. Configure it

The gateway reads its settings from the environment, or from a `.env` file in its working
directory. Three are required:

| Variable | Value |
|---|---|
| `MCP_GATEWAY_OAUTH_PASSPHRASE` | the sign-in passphrase, 16+ characters |
| `MCP_GATEWAY_STATE_DIR` | a folder only the server's user can write, e.g. `/var/lib/mcp-gateway` |
| `MCP_GATEWAY_PUBLIC_HOST` | the public hostname in lowercase, e.g. `mcp.example.com` |

All variables and the state files: [configuration.md](configuration.md). Keep the file
that holds the passphrase unreadable to other users.

## 3. Run it as a service

```sh
<dir>/venv/bin/uvicorn mcp_gateway.server:main --factory --host 0.0.0.0 --port 8766 --no-server-header --no-proxy-headers
```

- `--host 0.0.0.0` lets agent hosts on the LAN [enroll](../enrollment.md) and report
  their address. If you add every agent host by hand, `--host 127.0.0.1` is enough. A
  firewall on the host must let the LAN reach the port.
- `--no-proxy-headers` is required. Without it uvicorn takes the caller from the
  `X-Forwarded-For` the tunnel or proxy adds, so every forwarded request seems to come
  from outside the host, and the gateway answers it with 404. Behind a Cloudflare Tunnel
  the log then says *Start it with --no-proxy-headers*.
- Run one process: no `--workers`, and no second instance on the same state folder. The
  gateway keeps sign-ins in progress and wrong-passphrase counts in memory, and reads
  `oauth.json` only at startup, so a second process would refuse the first one's tokens
  and overwrite them. On Linux and macOS the running gateway locks the state
  folder, and a second process there stops at startup with *Another mcp-gateway process
  is using …*. On Windows nothing stops a second one.

Keep it running with your system's service manager (systemd, launchd, NSSM, …), and
restart it on failure. A systemd unit, as the server's own system user, with the
variables in `/etc/mcp-gateway/env`:

```ini
[Unit]
Description=mcp-gateway
After=network-online.target
Wants=network-online.target

[Service]
User=mcp-gateway
Group=mcp-gateway
EnvironmentFile=/etc/mcp-gateway/env
WorkingDirectory=/opt/mcp-gateway
ExecStart=/opt/mcp-gateway/venv/bin/uvicorn mcp_gateway.server:main --factory --host 0.0.0.0 --port 8766 --no-server-header --no-proxy-headers
Restart=on-failure
RestartSec=5
StateDirectory=mcp-gateway
StateDirectoryMode=0700
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
```

Check it from the same host: `curl http://127.0.0.1:8766/healthz` answers `200`.

## 4. Publish it over HTTPS

Publish at `https://<MCP_GATEWAY_PUBLIC_HOST>` only these paths:

- `/mcp`
- `/authorize`, `/login`, `/token`, `/register`, `/revoke`
- `/.well-known/oauth-authorization-server`, `/.well-known/oauth-protected-resource/mcp`

Don't publish `/healthz`, the enrollment routes, `/webhook` or anything else. The gateway
serves the published paths only to callers on the same host (loopback), so the tunnel or
proxy runs on the gateway host and connects to `127.0.0.1`. It must pass the original
`Host` header: `/mcp` refuses any other host than `MCP_GATEWAY_PUBLIC_HOST`.

Give requests a timeout of about 60 s: claude.ai gives up on a tool call after about that
long, and the gateway's slowest calls come close to it (`answer_agent` with a wait, up to
about 55 s).

### Cloudflare Tunnel

A locally managed tunnel: its configuration lives in a file on the gateway host. These
are the steps `mcp-gateway setup` runs, with the tunnel named `claude-remote`.

```sh
# 1. Authorize cloudflared for your Cloudflare account and the zone of the hostname
#    (writes ~/.cloudflared/cert.pem)
cloudflared tunnel login

# 2. Create the tunnel and its credentials file
cloudflared tunnel create --credentials-file /etc/cloudflared/claude-remote.json claude-remote

# 3. Point the hostname at the tunnel (a proxied CNAME to <tunnel-id>.cfargotunnel.com)
cloudflared tunnel route dns claude-remote mcp.example.com
```

In `cloudflared tunnel login`, pick the zone that contains the hostname (`example.com`
for `mcp.example.com`); in any other zone the DNS record gets the wrong name. The cert can
create tunnels and DNS records in that zone: keep it like a password.

`/etc/cloudflared/claude-remote.yml`:

```yaml
tunnel: <tunnel id from `cloudflared tunnel list`>
credentials-file: /etc/cloudflared/claude-remote.json
ingress:
  - hostname: mcp.example.com
    # only the MCP endpoint and the OAuth sign-in
    path: ^/(mcp|authorize|login|token|register|revoke|\.well-known/oauth-(authorization-server|protected-resource/mcp))$
    service: http://127.0.0.1:8766
  - service: http_status:404
```

```sh
# 4. Check the rules, then run it
cloudflared tunnel --config /etc/cloudflared/claude-remote.yml ingress validate
cloudflared tunnel --config /etc/cloudflared/claude-remote.yml ingress rule https://mcp.example.com/mcp
cloudflared --no-autoupdate tunnel --config /etc/cloudflared/claude-remote.yml run
```

Run the last command as a service too, as its own system user that can read the
credentials file, started after the gateway's service. In the Cloudflare dashboard the tunnel and its connection status are under
**Networking → Tunnels** (or **Zero Trust → Networks → Connectors**).

Check it from anywhere: `curl -i -X POST https://mcp.example.com/mcp` answers `401`, and
`https://mcp.example.com/healthz` answers `404`. DNS for a new hostname can take a few
minutes.

### Another reverse proxy

Any reverse proxy on the gateway host that terminates TLS for the hostname works:

- forward only the paths above to `http://127.0.0.1:8766`, and answer 404 to the rest;
- keep the original `Host` header;
- add the client's address to `X-Forwarded-For`. The sign-in counts wrong passphrases
  per address, taken from the last entry; without it every client counts as one;
- set the request timeout to about 60 s.

## 5. Add the agent hosts

Run the CLI as the user the server runs as, on its state folder. Open an enrollment window
and run the `agent-bridge enroll '…'` command it prints on each agent host:

```sh
<dir>/venv/bin/mcp-gateway --state-dir <state dir> enroll
```

Or add an agent-bridge by its URL; the command asks for its token:

```sh
<dir>/venv/bin/mcp-gateway --state-dir <state dir> bridges add http://192.168.1.20:8765
```

Without `--state-dir` the CLI uses `MCP_GATEWAY_STATE_DIR`, also from `.env`. `enroll`
puts port 8766 in the string; on another port pass `--port` or set `MCP_GATEWAY_PORT`.
Host names and leaving the gateway: [enrollment.md](../enrollment.md); `bridges rename`
and `bridges remove`: [configuration.md](configuration.md).

## Optional: Cloudflare Access with a service token

Cloudflare Access can sit in front of the hostname as a second gate, checked before a
request reaches the gateway host. claude.ai can't complete an Access login page, so the
connector sends a **service token** as request headers.

It fits the OAuth sign-in poorly: `/authorize` and `/login` open in your browser, which
has no service token, so those two paths need an Access **Bypass** policy (step 3). Leave
Access off unless you need it.

1. Zero Trust → **Access controls → Service credentials → Service Tokens → Create
   Service Token**. Copy the Client ID and Client Secret.
2. Zero Trust → **Access controls → Applications → Create new application →
   Self-hosted and private**, public hostname `mcp.example.com`, with one policy: action
   **Service Auth**, include **Service Token** = the token from step 1.
3. Create a second application the same way for the paths `authorize` and `login` of
   `mcp.example.com`, with one policy: action **Bypass**, include **Everyone**.
4. In the claude.ai connector, add two request headers: `CF-Access-Client-Id` and
   `CF-Access-Client-Secret`.

Request headers in claude.ai connectors are a beta that only some accounts have. Custom
header names like these are sent only once Anthropic has approved them (ask
[Claude support](https://support.claude.com/en/articles/9015913-how-to-get-support));
until then the connector can't be saved with them. A connector takes at most four
headers. Without approval, leave Access off; the OAuth token and the path rules still
apply.
