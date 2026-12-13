# Upgrading

To upgrade either component, upgrade its package and then run its setup again. Setup
keeps the settings, the state and the enrollment, and restarts the service on the new
version. Upgrade the gateway first, then the agent hosts one at a time.

## Compatibility

- Only the latest PyPI release of each package is supported. Fixes ship as new releases,
  and there are no maintenance branches (see [SECURITY.md](../SECURITY.md)).
- A gateway and an agent-bridge with the same major version work together. A change that
  breaks the MCP tools, or how the two work together, bumps the major version of both
  packages (see [releasing.md](releasing.md)).
- The gateway calls agent-bridges at its own bridge API version (currently 2). When that
  version goes up, the gateway still calls agent-bridges one version behind, so agent hosts
  can follow one at a time. It doesn't call newer agent-bridges.
- If a host's agent-bridge is at a version the gateway doesn't call, `list_agents` says it
  needs an update, and the gateway doesn't call it. The note names the side to update:
  the host if its agent-bridge is too old, the gateway if the agent-bridge is newer.
  `agent-bridge enroll` warns when the gateway is older than the agent-bridge.
- A host that doesn't answer `GET /info` is refused, with a note to update its
  agent-bridge. So is one whose answer lacks a field the current agent-bridge sends.

## Upgrade order

1. **The gateway host.** Do this first, because the gateway calls agent-bridges one API
   version behind its own but never ahead.
2. **The agent hosts**, one at a time. Until a host is upgraded, its agents stay reachable
   as long as its version is still one the gateway calls.
3. **Claude Code sessions that use the connector.** Restart or reconnect them after a
   gateway upgrade, so they load the current tool definitions. A session that keeps old
   definitions can send calls the gateway refuses, such as `send_prompt` without its
   required `sender` (see [tools.md](tools.md)).

## Gateway host

```sh
mcp-gateway upgrade
```

Run it as yourself, without sudo. It finds the uv tool install, upgrades it to the latest
release and runs `mcp-gateway setup` from it, which moves the service to that version. An install
from git (a branch or a commit), a checkout or a wheel is replaced with the published
package, also when its version matches the release; what it came from is left as it is.
If the release is older than that install, the upgrade prints the command that goes back.
When the package is already up to date and the service runs it, setup doesn't run.

If the installed `mcp-gateway` has no `upgrade` command, run the latest release with uvx
instead:

```sh
uvx --from claude-remote-mcp-gateway@latest mcp-gateway upgrade
```

To upgrade by hand, run `uv tool upgrade claude-remote-mcp-gateway`, or for an install
from git or a checkout `uv tool install --reinstall claude-remote-mcp-gateway`, then
`mcp-gateway setup`. The service moves to the new version only when setup runs. To print
the version the service runs, use `sudo mcp-gateway --version`. Setup keeps the following:

- `PUBLIC_HOST`, read from `/etc/mcp-gateway/env`
- `MCP_GATEWAY_REFRESH_TOKEN_DAYS`, if set
- the sign-in passphrase, the OAuth tokens and the agent hosts
- the existing tunnel

It doesn't keep `PORT` or `TUNNEL_NAME`, so if you changed either one, pass it again.
Setup rewrites the env file, so it drops any other lines you added to it. As on a first
install, it also opens a 30-minute [enrollment](enrollment.md) window and prints its
string; hosts already enrolled don't need it.

A cloudflared that setup installed updates through apt (`sudo apt upgrade`); one already on
the `PATH` updates however it was installed. Either way the tunnel service runs with
`--no-autoupdate`.

On a gateway set up from a checkout with `mcp-gateway/deploy/setup.sh`, install the
package with `uv tool install claude-remote-mcp-gateway`. Then run
`~/.local/bin/mcp-gateway setup` with that full path, because `mcp-gateway` may still be
the old install, which has no `setup`. It keeps the settings, state and tunnel, and once
the gateway answers from `/opt/mcp-gateway`, removes the old install in
`/opt/claude-remote-mcp`; the checkout isn't used after that. See [mcp-gateway/operations.md](mcp-gateway/operations.md)
for the gateway's other maintenance tasks.

## Agent hosts

`agent-bridge upgrade` finds the install (uv or Homebrew), upgrades it and runs the new
`agent-bridge setup`, which restarts the service. Setup keeps the token and the
enrollment, and doesn't ask again for settings it already has. If an older agent-bridge
has no `upgrade` command, run the latest release with uvx instead:

```sh
uvx --from claude-remote-mcp-agent-bridge@latest agent-bridge upgrade
```

To upgrade by hand, run the command for your install, then `agent-bridge setup`:

| Install | Upgrade command |
|---|---|
| uv (macOS, Linux) | `uv tool upgrade claude-remote-mcp-agent-bridge` |
| Homebrew (macOS) | `brew update`, then `brew upgrade placheckij/tap/agent-bridge` |

On Linux, the upgrade restarts agent-bridge but not herdr's server. Setup also adds any
agent-bridge hooks that a Claude config the agents use is missing (see
[agent-bridge/claude-config.md](agent-bridge/claude-config.md)). Platform details are in
[macOS](agent-bridge/macos.md) and [Linux](agent-bridge/linux.md).

### Windows

Windows can't replace the files of a running program, so the installed agent-bridge can't
upgrade itself. Run the upgrade from uvx's copy of the latest release, and keep `@latest`:
without it, uvx runs the installed copy.

```powershell
uvx --from claude-remote-mcp-agent-bridge@latest agent-bridge upgrade
```

The upgrade runs these steps:

1. It takes the status line relay and agent-bridge's hooks out of each Claude config that
   runs them, then waits up to 5 minutes for any status lines and hooks still running.
2. It stops the scheduled task. The agents keep running in herdr, but the gateway can't
   reach them until setup starts the task again.
3. It upgrades the package with `uv tool upgrade`, falling back to a reinstall.
4. It runs the new `agent-bridge setup`.

When setup runs, or when anything stops the upgrade, it puts back exactly what each
config had. It refuses, and starts agent-bridge again, while another program still runs
from the install. If the upgrade fails and the old version is still installed, it sets up
the old version again. To let an agent upgrade the host, allow it exactly the command
above.

On a host running agent-bridge 1.1.0 or earlier, that version's `upgrade` doesn't take the
status line relay out, so with Claude Code sessions open it almost always refuses, naming
the `agent-bridge-statusline` processes. To upgrade anyway:

1. In each `settings.json` whose `statusLine.command` is
   `…\.local\bin\agent-bridge-statusline.exe --then <value>`, note that command, then
   replace it with the one it wraps: `<value>` decoded from URL-safe base64.
2. Wait until `Get-Process agent-bridge-statusline -ErrorAction SilentlyContinue` shows
   nothing; Claude Code picks up the change within seconds.
3. Run the upgrade above.
4. Put each noted `statusLine.command` back where setup hasn't: setup restores the relay
   only in the agents' configs it manages, not in `~\.claude`.

To upgrade by hand, stop agent-bridge first. Otherwise `uv tool upgrade` fails and leaves
the package half removed.

```powershell
schtasks /Change /TN agent-bridge /DISABLE; schtasks /End /TN agent-bridge
uv tool upgrade claude-remote-mcp-agent-bridge
agent-bridge setup
```

From Git Bash, prefix the `schtasks` commands with `MSYS_NO_PATHCONV=1`. If an upgrade
already failed this way, `agent-bridge` is gone too. To recover, keep agent-bridge
stopped, run `uv tool install --reinstall claude-remote-mcp-agent-bridge`, then
`agent-bridge setup`. More detail is in [agent-bridge/windows.md](agent-bridge/windows.md).

### From a checkout or a wheel

A plain `uv tool install claude-remote-mcp-agent-bridge` leaves an agent-bridge installed
from a checkout or a wheel at its current version. `agent-bridge upgrade` (on Windows,
through uvx) replaces it with the published package and leaves the checkout as it is. If
the release is older than what was installed, it says how to go back. To do this by hand,
run `uv tool install --reinstall claude-remote-mcp-agent-bridge`, then `agent-bridge setup`.

Setup also takes over a host whose service still runs a checkout. It keeps the env file,
the token and the enrollment, and points the service at the package. See
[agent-bridge/install.md](agent-bridge/install.md).
