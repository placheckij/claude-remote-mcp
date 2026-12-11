# agent-bridge on Linux

On Linux, agent-bridge runs as a systemd user service of your own user, next to your herdr
server. [`agent-bridge setup`](install.md) installs it; this page covers what it installs,
where the files are, how to do the same by hand, and how to keep the host available.

## Service manager

Setup installs two systemd user units in `~/.config/systemd/user/`:

| Unit | Runs | Restarts |
|---|---|---|
| `agent-bridge.service` | `agent-bridge serve`, from the install that ran setup (uv's `~/.local/bin/agent-bridge`) | always, every 10 s (also until the LAN address exists after boot) |
| `agent-bridge-herdr.service` | `herdr server`, headless | on failure only, every 10 s; not after `herdr server stop` |

Both are enabled for `default.target`. agent-bridge is ordered after herdr's unit but
doesn't need it: it answers without herdr and lists agents once herdr is up. You can still
attach to the headless server with `herdr`.

Setup turns on lingering (`loginctl enable-linger`), so both units start at boot without
anyone logging in and keep running after you log out. If that is refused, setup prints the
`sudo loginctl enable-linger <user>` command to run.

Setup never restarts herdr's server, since that ends every agent in it. It starts
`agent-bridge-herdr.service` only when no herdr server runs; a server already running
outside systemd stays, and the unit takes over from the next boot. A changed herdr unit
applies at its next start.

`--no-herdr-service` installs no herdr unit, for when you start herdr's server yourself,
and removes one installed before without stopping its server; `--herdr-service` brings it
back. Re-runs keep what is installed.

Setup needs your systemd user manager. Run it as your own user, not with `sudo`, in your
own login (SSH or a console); `su` and `sudo -u` have no user manager, and setup refuses
there. It also needs `ss` (iproute2) to see who holds the port.

### Status, logs, restart

```sh
systemctl --user status agent-bridge
journalctl --user -u agent-bridge -f
journalctl --user -u agent-bridge-herdr        # herdr's server
systemctl --user restart agent-bridge          # after editing the env file
systemctl --user stop agent-bridge             # until the next start or boot
systemctl --user disable --now agent-bridge    # and don't start at boot
```

The log is the journal, which systemd ages out. Don't stop `agent-bridge-herdr.service`
unless you mean to: that stops every agent in herdr.

### Uninstall

```sh
agent-bridge uninstall
uv tool uninstall claude-remote-mcp-agent-bridge
```

`agent-bridge uninstall` leaves the gateway, then removes both units, the env file, the
state file and `agents.json`. herdr's server keeps running with its agents until you stop
it (`herdr server stop`) or reboot; until then `systemctl --user` lists
`agent-bridge-herdr.service` as `not-found active running`. Lingering stays on, for any
other user services; `loginctl disable-linger` turns it off. `~/.config/systemd/user/`
stays, as it is systemd's. See [install.md](install.md) for what else stays.

## Paths

| What | Where |
|---|---|
| Settings (env file) | `~/.config/agent-bridge/env` |
| State (this host's id and gateway) | `~/.local/state/agent-bridge/state.json` |
| Agents to restore | `~/.local/state/agent-bridge/agents.json` |
| Units | `~/.config/systemd/user/agent-bridge.service`, `agent-bridge-herdr.service` |
| Program | `~/.local/bin/agent-bridge` (uv's link to the tool) |
| Log | the journal: `journalctl --user -u agent-bridge` |
| herdr's config | `$XDG_CONFIG_HOME/herdr/config.toml` and `~/.config/herdr/config.toml`, or `HERDR_CONFIG_PATH` |

agent-bridge's paths don't follow `XDG_CONFIG_HOME` or `XDG_STATE_HOME`.
`AGENT_BRIDGE_ENV_FILE` and `AGENT_BRIDGE_STATE_FILE` point elsewhere, but the unit starts
`serve` without them, so a service installed by setup always uses the defaults. The env and
state files must be readable only by you (`chmod 600`). The variables are in
[configuration.md](configuration.md).

## Install by hand

What setup does, step by step, as your own user:

1. Install agent-bridge: `uv tool install claude-remote-mcp-agent-bridge`.
2. Write `~/.config/agent-bridge/env` with at least `AGENT_BRIDGE_TOKEN` (generate it with
   `openssl rand -hex 32`), `AGENT_BRIDGE_ALLOWED_ROOTS`, `AGENT_BRIDGE_HOST` (the LAN
   address: `ip -4 route get 1.1.1.1` shows it after `src`), `AGENT_BRIDGE_NAME` and
   `AGENT_BRIDGE_HERDR_BIN` (`command -v herdr`), and `chmod 600` it.
3. Write `~/.config/systemd/user/agent-bridge.service`, with the full path of
   `agent-bridge`. Quote it; in a path, write `%` as `%%` and `$` as `$$`, and systemd
   can't take `"` or `\`:

   ```ini
   [Unit]
   Description=agent-bridge (claude-remote)
   After=agent-bridge-herdr.service

   [Service]
   ExecStart="/home/me/.local/bin/agent-bridge" serve
   Restart=always
   RestartSec=10

   [Install]
   WantedBy=default.target
   ```

4. Optionally, to run herdr's server headless at boot, write
   `~/.config/systemd/user/agent-bridge-herdr.service` with the full path of `herdr`:

   ```ini
   [Unit]
   Description=herdr server for agent-bridge (claude-remote)

   [Service]
   ExecStart="/home/me/.local/bin/herdr" server
   Restart=on-failure
   RestartSec=10

   [Install]
   WantedBy=default.target
   ```

5. Load and start them, and turn on lingering:

   ```sh
   systemctl --user daemon-reload
   systemctl --user enable --now agent-bridge-herdr.service  # no --now if herdr runs
   systemctl --user enable --now agent-bridge.service
   loginctl enable-linger "$USER"                            # or with sudo, if refused
   ```

6. Prepare herdr for restoring agents as [agent-restore.md](agent-restore.md) describes,
   or set `AGENT_BRIDGE_RESTORE_AGENTS=false`.
7. Install the status line and hooks in each non-default Claude config as
   [claude-config.md](claude-config.md) describes.
8. Run `agent-bridge check`, then enroll with the gateway
   ([enrollment.md](../enrollment.md)).

If a firewall runs on the host, allow the gateway host in on the port (8765 by default).
Setup doesn't change the firewall on Linux.

## Keeping the host available

While you're away, the host has to stay awake and running herdr's server. If it suspends,
agent-bridge and the agents pause, and every tool call answers "The agent host is not
reachable".

- Turn off suspend:

  ```sh
  sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
  ```

- On a laptop, also set `HandleLidSwitch=ignore` and `HandleLidSwitchExternalPower=ignore`
  in `/etc/systemd/logind.conf`.
- Keep lingering on. With it, agent-bridge and herdr's server start at boot and keep
  running after you log out, so no one needs to be logged in. After a reboot, agent-bridge
  [brings the agents back](agent-restore.md).
- Give the host a fixed LAN address, e.g. a DHCP reservation.

Before you leave, ask Claude to list your agents. If it answers that the agent host is not
reachable, the host is suspended or agent-bridge isn't running; see
[troubleshooting.md](../troubleshooting.md).
