# agent-bridge on macOS

On macOS, agent-bridge runs as a launchd *launch agent*: it starts at login, runs as you
and is restarted if it stops. [`agent-bridge setup`](install.md) installs it; this page
covers what it installs, the commands to manage it, installing it by hand, and keeping
the Mac available while you're away.

## The launch agents

Setup installs two launch agents in `~/Library/LaunchAgents`:

| Label | Runs | When |
|---|---|---|
| `dev.claude-remote.agent-bridge` | `agent-bridge serve` | at login; restarted 10 s after it stops (`KeepAlive`), so it also retries until the LAN address exists after login or wake |
| `dev.claude-remote.agent-bridge-herdr` | `agent-bridge start-herdr` | once at login: starts `herdr server` in the background unless one runs, waits until it answers, and exits |

The plist holds no settings: `agent-bridge serve` reads them from the env file
([configuration](configuration.md)).

The herdr launch agent never restarts or stops a running server, so running agents stay.
After `herdr server stop` it doesn't start one again until the next login. You can still
open herdr, which attaches to that server. Agents in it get macOS folder permissions as
herdr, not as your terminal app, so an agent working under Desktop, Documents or Downloads
may wait on a permission prompt until you answer it at the Mac.

`agent-bridge setup --no-herdr-service` removes the herdr launch agent without stopping
herdr's server, for when you start it yourself; later runs of setup keep it off until
`--herdr-service`.

## Paths

| What | Path |
|---|---|
| Env file (settings and token, mode 600) | `~/Library/Application Support/agent-bridge/env` |
| State file (id and gateway) | `~/Library/Application Support/agent-bridge/state.json` |
| Agents to restore | `~/Library/Application Support/agent-bridge/agents.json` |
| agent-bridge log | `~/Library/Logs/agent-bridge.log` |
| herdr launch agent log | `~/Library/Logs/agent-bridge-herdr.log` |
| Launch agents | `~/Library/LaunchAgents/dev.claude-remote.agent-bridge.plist`, `~/Library/LaunchAgents/dev.claude-remote.agent-bridge-herdr.plist` |
| agent-bridge, Homebrew | `/opt/homebrew/opt/agent-bridge/bin/agent-bridge` (`/usr/local/opt/...` on Intel) |
| agent-bridge, uv | `~/.local/bin/agent-bridge` |

The plist runs agent-bridge at the Homebrew or uv path above, which upgrades keep.

## Homebrew or uv

Install agent-bridge with Homebrew or with uv, not both: with two installs, the plist runs
one while you upgrade the other. `brew install` refuses while agent-bridge is in
`~/.local/bin` (uv's or pipx's), and `agent-bridge setup` refuses while it finds two
installs. Each names the command that removes the other.

To switch, uninstall the package only, not the service: the settings, token and
enrollment stay. Then install the other way and run `agent-bridge setup`, which points the
plist at the new install. The service is down in between.

```sh
# uv to Homebrew
uv tool uninstall claude-remote-mcp-agent-bridge
brew install placheckij/tap/agent-bridge
agent-bridge setup

# Homebrew to uv
brew uninstall agent-bridge
uv tool install claude-remote-mcp-agent-bridge
agent-bridge setup
```

Setup refuses to run from a checkout's `.venv` or under `uvx`, as the plist must run an
installed agent-bridge. From a checkout, install it with
`uv tool install --editable ./agent-bridge` and run that one's `agent-bridge setup`. On a
Mac whose launch agent runs a checkout, setup takes the install over: it keeps the env
file, the token and the enrollment, and points the plist at the package.

## Managing the service

These work however you installed it:

```sh
# Status: a PID and "state = running" when it's up; "last exit code" after a crash
launchctl print gui/$(id -u)/dev.claude-remote.agent-bridge | grep -E 'state|pid|last exit'

# Log: errors, plus one line per request. Nothing rotates it; emptying it is safe
# while agent-bridge runs (launchd appends to it).
tail -f ~/Library/Logs/agent-bridge.log
: > ~/Library/Logs/agent-bridge.log

# Restart, e.g. after editing the env file. Re-running agent-bridge setup does that too.
launchctl kickstart -k gui/$(id -u)/dev.claude-remote.agent-bridge

# Stop. `launchctl stop` is not enough: KeepAlive starts it again at once.
# This stops it until you start it again or log in next time.
launchctl bootout gui/$(id -u)/dev.claude-remote.agent-bridge

# Start again (after `disable` below, `enable` it first)
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/dev.claude-remote.agent-bridge.plist

# Keep it from starting at login without deleting the plist. This doesn't stop a running
# one, and bootstrap fails with "5: Input/output error" until you enable it again.
# Re-running agent-bridge setup enables it too.
launchctl disable gui/$(id -u)/dev.claude-remote.agent-bridge
launchctl enable gui/$(id -u)/dev.claude-remote.agent-bridge      # undo

# herdr's launch agent: whether it ran at login ("last exit code = 0") and its log
launchctl print gui/$(id -u)/dev.claude-remote.agent-bridge-herdr | grep -E 'state|last exit'
cat ~/Library/Logs/agent-bridge-herdr.log
```

`agent-bridge uninstall` removes both launch agents with the rest
([install](install.md)); herdr's server keeps running with its agents until you stop it
(`herdr server stop`) or log out.

## Install by hand

What setup does, step by step. The examples use `/Users/me` for your home folder.

1. Write the env file, with at least `AGENT_BRIDGE_TOKEN` (generate it with
   `openssl rand -hex 32`), `AGENT_BRIDGE_ALLOWED_ROOTS`, `AGENT_BRIDGE_HOST` (the LAN
   address, `ipconfig getifaddr en0` on Wi-Fi), `AGENT_BRIDGE_NAME` and
   `AGENT_BRIDGE_HERDR_BIN` (`command -v herdr`), and `chmod 600` it
   ([configuration](configuration.md)).
2. Write `~/Library/LaunchAgents/dev.claude-remote.agent-bridge.plist` with the full path
   of `agent-bridge` (`command -v agent-bridge`) and of the log. launchd doesn't expand
   `~` or `$HOME`, and doesn't make the log's folder, so make `~/Library/Logs` if it isn't
   there.

   ```xml
   <?xml version="1.0" encoding="UTF-8"?>
   <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
   <plist version="1.0">
   <dict>
     <key>Label</key><string>dev.claude-remote.agent-bridge</string>
     <key>ProgramArguments</key>
     <array>
       <string>/Users/me/.local/bin/agent-bridge</string>
       <string>serve</string>
     </array>
     <key>RunAtLoad</key><true/>
     <key>KeepAlive</key><true/>
     <key>ThrottleInterval</key><integer>10</integer>
     <key>StandardOutPath</key><string>/Users/me/Library/Logs/agent-bridge.log</string>
     <key>StandardErrorPath</key><string>/Users/me/Library/Logs/agent-bridge.log</string>
   </dict>
   </plist>
   ```

3. Check it and load it. It starts right away and at every login:

   ```sh
   plutil -lint ~/Library/LaunchAgents/dev.claude-remote.agent-bridge.plist
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/dev.claude-remote.agent-bridge.plist
   ```

4. Prepare herdr for restoring agents, or set `AGENT_BRIDGE_RESTORE_AGENTS=false`
   ([agent restore](agent-restore.md)).
5. Set up the agents' Claude configs for context use and replies from hooks
   ([Claude configs](claude-config.md)).
6. Run `agent-bridge check`, then enroll it ([enrollment](../enrollment.md)).

This leaves starting herdr's server at login to you. If the macOS firewall is on, allow
incoming connections for Python when asked.

To uninstall by hand: `agent-bridge unenroll`, `launchctl bootout` each label you loaded,
then remove their plists, `~/Library/Application Support/agent-bridge`, the logs, and what
steps 4 and 5 added to herdr's and Claude's configs.

## Keeping the Mac available

While you're away, the Mac has to stay **awake**, **logged in** and running **herdr**. If
it sleeps, agent-bridge and the agents pause, and every tool call answers "The agent host
is not reachable". The gateway host can't wake it: "Wake for network access" doesn't
reliably wake for a plain TCP connection.

- **Awake on power**: `sudo pmset -c sleep 0` (the display can still sleep), or System
  Settings → Energy → turn on "Prevent automatic sleeping when the display is off" (on a
  laptop: Battery → Options → "Prevent automatic sleeping on power adapter when the
  display is off"). For a single trip, `caffeinate -s` in a terminal does the same until
  you stop it.
- **Lid closed**: a laptop sleeps anyway, unless it's on power with an external display.
  `sudo pmset -c disablesleep 1` keeps it awake with the lid closed too (an undocumented
  setting; undo with `0`; mind the heat).
- **Logged in**: the launch agents only run in a logged-in session; a locked screen is
  fine. After a restart (for example an overnight macOS update) FileVault waits for your
  password, so nothing runs until you log in again. Consider turning off automatic
  installation of macOS updates.
