# Getting started

This page takes you from nothing to talking to your Claude Code agents from the Claude
app: a Cloudflare domain, the gateway, one or more agent hosts, the connector, a first
check, and hands-free voice use. How the pieces fit together is in
[architecture.md](architecture.md).

## What you need

- **A gateway host**: an always-on machine that runs mcp-gateway, such as a small home
  server, a VPS or the agent host itself. `mcp-gateway setup` needs a Debian-based Linux
  with systemd; elsewhere, see [install-by-hand.md](mcp-gateway/install-by-hand.md).
- **One or more agent hosts**: the machines where herdr and Claude Code run (macOS, Linux
  or Windows), each with [herdr](https://github.com/herdrdev/herdr) and the `claude` CLI
  installed, and the CLI logged in. An agent host has to stay awake while you use it, and
  on macOS and Windows logged in: see [macos.md](agent-bridge/macos.md),
  [linux.md](agent-bridge/linux.md) or [windows.md](agent-bridge/windows.md).
- **[uv](https://docs.astral.sh/uv/)** on every host. It installs Python 3.11+ itself if
  needed.
- **Fixed LAN addresses** for the gateway host and the agent hosts, e.g. DHCP
  reservations on the router. The agent hosts reach the gateway on port 8766 and the
  gateway reaches them on port 8765; nothing is opened to the internet.
- **A Cloudflare account** (the Free plan is fine) with a domain whose DNS is on
  Cloudflare.
- **A Claude account** with custom connectors: every plan has them (Free allows one; on
  Team and Enterprise an Owner adds it).

The tested versions of each piece are in the install docs:
[mcp-gateway](mcp-gateway/install.md#before-you-start) and
[agent-bridge](agent-bridge/install.md#before-you-start).

## 1. Pick a hostname on Cloudflare

Add your domain to Cloudflare if it isn't there yet, so that Cloudflare manages its DNS.
Pick a subdomain for the connector, e.g. `mcp.example.com`. Nothing else is created by
hand: `mcp-gateway setup` makes the tunnel and the DNS record in the next step.

## 2. Set up the gateway

On the gateway host, as your own user, not with `sudo` (setup asks for your password):

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh   # if uv is missing; then open a new shell
uv tool install claude-remote-mcp-gateway
PUBLIC_HOST=mcp.example.com mcp-gateway setup
```

Setup installs mcp-gateway, and cloudflared if it's missing, and generates the sign-in
passphrase. On the first run it then prints a Cloudflare login URL. Open it in any
browser, log in and pick the domain that contains your hostname: `example.com` for
`mcp.example.com`. Setup waits until you do. It then creates the Cloudflare Tunnel and
its DNS record, and starts mcp-gateway and cloudflared as services.

At the end it checks the service and the tunnel, and prints the **sign-in passphrase** if
it made a new one; you need it in step 4. When every check passes, it also prints an
**enrollment string** for the agent hosts, such as `crm1@192.168.1.10:8766#…`, good for
30 minutes.

If only the tunnel checks fail, DNS for a new hostname may need a few more minutes: run
setup again shortly. `curl -i -X POST https://mcp.example.com/mcp` answers `401` once the
tunnel works. If the enrollment string expires before you use it, print a new one with
`sudo mcp-gateway enroll`.

Everything setup asks, creates and checks is in [install.md](mcp-gateway/install.md).

## 3. Set up each agent host

On each agent host, as your own user, run the commands for its system, and paste the
enrollment string from step 2 when setup asks for it.

**macOS**, with Homebrew or uv (one of the two, not both):

```sh
brew trust placheckij/tap                        # with Homebrew,
brew install placheckij/tap/agent-bridge         # or:
uv tool install claude-remote-mcp-agent-bridge   # with uv
agent-bridge setup
```

**Linux**, in your own login (SSH or a console, not through `su` or `sudo -u`):

```sh
uv tool install claude-remote-mcp-agent-bridge
agent-bridge setup
```

**Windows**, in an ordinary PowerShell window, not one run as administrator:

```powershell
uv tool install claude-remote-mcp-agent-bridge
agent-bridge setup
```

Setup asks only for what isn't installed yet:

- the folders agents may start in (default `~/Projects`);
- this host's name in agent ids (default: the hostname);
- a separate Claude config and a trust root, so agents can start in folders Claude Code
  hasn't been told to trust. If the config is new, log in to it once, as setup reminds
  you at the end;
- the enrollment string.

It then installs agent-bridge as a service (a launch agent, a systemd user service, or a
logon task), and a second one that starts herdr's server. On Windows it also adds a
firewall rule for the port on Private networks, with one UAC prompt. It prepares herdr
so agents come back after a restart, and enrolls the host with the gateway. The last
lines name the host as the gateway knows it.

Repeat this on every agent host while the enrollment string is valid, or print a new one
with `sudo mcp-gateway enroll` on the gateway host.

- What setup asks and does, its flags and installing without it:
  [install.md](agent-bridge/install.md).
- Enrollment, host names, renaming and adding a host by hand:
  [enrollment.md](enrollment.md).
- More than one Claude subscription, e.g. a work and a personal one, and folder trust:
  [claude-config.md](agent-bridge/claude-config.md).

## 4. Add the connector

The connector is added once on claude.ai by its URL; it is then available in every
Claude app on the account, including the mobile app and, on iPhone, CarPlay.

On claude.ai, open **Customize → Connectors → Add → Add custom connector**:

| Field | Value |
|---|---|
| Name | any, e.g. `claude-remote` |
| URL | `https://mcp.example.com/mcp` |
| Authentication | where the dialog asks, **Sign in now** (not **No sign-in**) |
| OAuth client | **Register automatically**, or leave the client ID and secret empty |

Click **Add**, then **Connect**. A page from your gateway asks for the passphrase from
step 2; after **Allow** you are back in claude.ai, connected. claude.ai keeps the
connector signed in while it's used; if it is ever signed out, it asks you to connect
again. Sign-in and token lifetimes are in [oauth.md](mcp-gateway/oauth.md).

## 5. First check

In any Claude app on the account, ask Claude to list your agents. It calls `list_agents`
and answers with one line per agent: its id, name, status and folder. With several
agent hosts, agents are grouped by host and their ids name the host, such as
`mac/w1:p1`.

Then ask it to start an agent in one of your projects, by the project's folder name, and
send it a prompt.

If Claude answers that the agent host is not reachable, the host is asleep, logged out
(macOS, Windows), or agent-bridge isn't running. On the agent host, `agent-bridge check`
checks its settings, herdr and its server, the service and the gateway, one line each.
More symptoms and fixes are in [troubleshooting.md](troubleshooting.md).

## 6. Use it hands-free

Voice mode asks you to approve each tool call, reading ones included, and gives up after
30 seconds. To use it hands-free, for example while driving, set the connector's tools to
**Always allow** in its settings on claude.ai.

Before you leave, ask Claude to list your agents, so you know the agent hosts answer.

What each tool does, its limits and how Claude waits for long work are in
[tools.md](tools.md).

## Next

- Upgrading the gateway and the agent hosts: [upgrading.md](upgrading.md).
- Running the gateway day to day: [operations.md](mcp-gateway/operations.md).
- What protects each layer: [security-model.md](security-model.md).
