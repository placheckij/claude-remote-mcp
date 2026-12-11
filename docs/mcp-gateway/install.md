# Installing mcp-gateway

`mcp-gateway setup` installs mcp-gateway on a Debian-based Linux host with systemd and
publishes it through a Cloudflare Tunnel. It runs the setup script the package ships,
[`deploy/setup.sh`](../../mcp-gateway/src/mcp_gateway/deploy/setup.sh), with sudo, and
does the whole job: it installs cloudflared if none is on the `PATH`, installs the
version of mcp-gateway it runs from as a systemd service, creates and runs the tunnel,
generates the sign-in passphrase, checks the result and opens an enrollment window for
the agent hosts. It is safe to re-run.

On any other system, see [Installing mcp-gateway by hand](install-by-hand.md).

## Before you start

- **A Debian-based Linux with systemd** (e.g. Debian 12+, Ubuntu 22.04+). Elsewhere
  `mcp-gateway setup` refuses to run. It coexists with other services:
  - mcp-gateway listens on port 8766 on every interface. If another process holds the
    port, setup stops before starting the services; re-run with `PORT=<another port>`.
  - The tunnel runs as its own `cloudflared-claude-remote` service, next to any other
    cloudflared setup.
  - A firewall on the host must let the LAN reach the port: agent hosts use it to enroll
    and, afterwards, to report their address, rename and unenroll.
- **A domain whose DNS is on Cloudflare** (any plan, including Free). The MCP server gets
  a subdomain of it, e.g. `mcp.example.com`.
- **Fixed LAN addresses** for the gateway host and the agent hosts (DHCP reservations on
  the router). Agent hosts are set up afterwards, with the string setup prints.

## Run it

As your own user, not with `sudo` (setup asks for your password):

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh   # if uv isn't installed; then open a new shell
uv tool install claude-remote-mcp-gateway
PUBLIC_HOST=mcp.example.com mcp-gateway setup
```

`PUBLIC_HOST` is the only question: left out, setup asks for it, and on later runs takes
it from `/etc/mcp-gateway/env`. Setup passes the variables below on through sudo and
prints the ones it found in your environment, naming secrets without their values.

| Variable | Default | |
|---|---|---|
| `PUBLIC_HOST` | asked; then kept | The public hostname of the MCP server |
| `TUNNEL_NAME` | `claude-remote` | The tunnel's name; also in its file names and its `cloudflared-<name>` service. Not kept: pass it again on every run |
| `PORT` | `8766` | The port mcp-gateway listens on. Not kept: pass it again on every run |
| `MCP_GATEWAY_OAUTH_PASSPHRASE` | generated; then kept | Your own sign-in passphrase (below) |
| `ROTATE_PASSPHRASE` | | `1` generates a new passphrase. Not together with `MCP_GATEWAY_OAUTH_PASSPHRASE` |
| `MCP_GATEWAY_REFRESH_TOKEN_DAYS` | `90`; then kept | How long the connector stays signed in unused, 1 to 365 days |
| `AGENT_BRIDGE_URL` | | An agent-bridge set up by hand, added with `mcp-gateway bridges add` |
| `AGENT_BRIDGE_TOKEN` | asked | That agent-bridge's token. Only with `AGENT_BRIDGE_URL` |

Keep secrets out of the command line, where they end up in your shell history and, while
setup runs, in the process list: export them, or let setup ask without echoing.
`AGENT_BRIDGE_URL` is added only once the earlier steps succeeded. A token without the
URL, or a new token for a URL that is already an agent host, fails the run; to change a
host's URL or token, see [Enrolling agent hosts](../enrollment.md).

### The sign-in passphrase

Setup generates the passphrase (96 random bits as six groups of four hex digits) and
keeps it on later runs. To choose your own, read it without echoing and export it:

```sh
IFS= read -rsp 'Passphrase: ' MCP_GATEWAY_OAUTH_PASSPHRASE && export MCP_GATEWAY_OAUTH_PASSPHRASE && echo
PUBLIC_HOST=mcp.example.com mcp-gateway setup
```

It must be at least 16 characters from letters, digits, spaces and
`. _ ~ + / = : , ! ? @ # % ^ & * ( ) -`, and can't start or end with a space.

### Logging in to Cloudflare

On the first run `cloudflared tunnel login` prints a URL. Open it in any browser, log in
to Cloudflare and pick the zone (domain) that contains `PUBLIC_HOST`: `example.com` for
`mcp.example.com`. Setup waits until you do.

The DNS record is created in the zone picked here. Picked another zone, the name comes
out wrong (e.g. `mcp.example.com.other.org`): delete that record in the Cloudflare
dashboard, delete `/etc/cloudflared/cert.pem` and re-run to log in again.

A cert left in `/root/.cloudflared/` by an earlier `cloudflared tunnel login` is used
instead of logging in. Setup moves it to `/etc/cloudflared/cert.pem`, so other tools that
used it need `TUNNEL_ORIGIN_CERT=/etc/cloudflared/cert.pem`.

Setup never overwrites a DNS record that already exists for `PUBLIC_HOST`. If one does,
for example from a tunnel deleted before, setup prints the `--overwrite-dns` command that
points it at the new tunnel; run it, or delete the record, and re-run.

## The checks

At the end setup checks, and prints `ok` or `FAIL` for each:

| Check | Expected |
|---|---|
| mcp-gateway answers on `http://127.0.0.1:<port>/healthz` | `200`, waiting up to 30 s |
| the DNS route for `PUBLIC_HOST` was made | |
| `POST https://<PUBLIC_HOST>/mcp` without a token | `401` |
| `https://<PUBLIC_HOST>/.well-known/oauth-protected-resource/mcp` | `200` |
| `/healthz`, `POST /enroll` and `POST /webhook` through the tunnel | `404` |

The tunnel checks wait up to 30 s each only if mcp-gateway is up and the DNS route was
made; otherwise they run once. If nothing failed before them, setup also adds
`AGENT_BRIDGE_URL` and lists the agent hosts.

**If all pass**, setup prints the connector settings (add them as in
[Getting started](../getting-started.md)), then opens a 30-minute
[enrollment](../enrollment.md) window on the address of the interface the default route
goes through, and prints the `agent-bridge enroll '<string>'` command for the agent
hosts. That address must be private and reach the gateway. If it isn't, as on a VPS,
setup prints `Couldn't open an enrollment window` and still succeeds; open one with
`sudo mcp-gateway enroll --address <LAN IP>`.

**If any check fails**, setup lists the failed checks and exits with status 1. Fix the
cause and re-run; it keeps the passphrase and tokens. DNS for a new hostname can take a
few minutes: if only the tunnel checks failed, try again shortly.
`curl -i -X POST https://mcp.example.com/mcp` should answer `401`.

Either way setup says where the passphrase is: a new one is printed once saved and again
at the end. It also prints the commands for agent hosts, the webhook key and the logs.

## What it creates

Paths use the default `TUNNEL_NAME`, `claude-remote`; another name replaces it in the
tunnel's files and service.

| Path | |
|---|---|
| `/opt/mcp-gateway/` | The service's own install of the version setup ran from: `venv/` with the same packages as the tool, and `python/` if uv downloaded Python. Owned by root, so the service can run the code but not change it; the tool's environment in your home folder is out of the service's reach (`ProtectHome=yes`) |
| `/etc/mcp-gateway/env` | Configuration and the passphrase (`root:mcp-gateway`, mode 640). Setup writes it anew on every run |
| `/var/lib/mcp-gateway/` | The state folder: signed-in clients, agent hosts, the enrollment window and the webhook (owned by `mcp-gateway`, mode 700; see [Configuration](configuration.md)) |
| `/usr/local/bin/mcp-gateway` | Runs `mcp-gateway enroll`, `bridges …`, `webhook …` and `--version` from `/opt/mcp-gateway` as the `mcp-gateway` user on the state folder. It refuses `setup`, which stays the tool's |
| `/etc/systemd/system/mcp-gateway.service` | Runs mcp-gateway as the `mcp-gateway` system user on `0.0.0.0:<port>`, sandboxed |
| `/usr/local/bin/uv`, `/usr/local/bin/uvx` | Root's uv, only if it had none (updated on later runs) |
| `/etc/apt/sources.list.d/cloudflared.list`, `/usr/share/keyrings/cloudflare-main.gpg` | Cloudflare's apt repository and its key, only if cloudflared wasn't installed |
| `/etc/cloudflared/cert.pem` | The Cloudflare account cert from `tunnel login`; only needed to manage tunnels, root-only. Treat it like a password: it can create tunnels and DNS records in that zone |
| `/etc/cloudflared/claude-remote.json` | The tunnel's credentials (owned by the `cloudflared` user) |
| `/etc/cloudflared/claude-remote.yml` | The tunnel config. It publishes only `/mcp` and the OAuth paths; everything else answers `404` |
| `/etc/systemd/system/cloudflared-claude-remote.service` | Runs the tunnel as the `cloudflared` system user |
| System users `mcp-gateway`, `cloudflared` | No home folder and no login shell, only if missing |
| apt packages | `curl`, `ca-certificates`, `gnupg`, `openssl`, `python3`, `git` (for a gateway installed from a git URL), and `cloudflared` if none is on the `PATH` |

At Cloudflare: the tunnel and a proxied CNAME record for `PUBLIC_HOST`.

## Installing a build that isn't released

Install it as a tool from a path, a wheel or a git URL, e.g.
`uv tool install --reinstall ./mcp-gateway` in a checkout, then run `mcp-gateway setup`:
the service gets the same build. An editable install (`--editable`) is refused, as its
code stays in your home folder. Back to the release:
`uv tool install --reinstall claude-remote-mcp-gateway`, then `mcp-gateway setup`.

## Next

- [Getting started](../getting-started.md): add the connector and set up agent hosts.
- [Enrolling agent hosts](../enrollment.md)
- [Upgrading](../upgrading.md)
- [Operating mcp-gateway](operations.md): status, logs, rotating the passphrase, uninstall.
- [Troubleshooting](../troubleshooting.md)
