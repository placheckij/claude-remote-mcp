# agent-bridge on Windows

On Windows, agent-bridge runs as a scheduled task in your own logon session, where herdr's
server runs. [`agent-bridge setup`](install.md) installs everything on this page; read on
for what it sets up, where the files are, how to run the tasks yourself and how to keep the
host available. Requirements and tested versions are in
[Install](install.md#before-you-start).

## The scheduled tasks

Setup registers two tasks in Task Scheduler's root folder. Both run as you, with an
interactive logon, without admin rights, without a window, at normal priority (a task's
default is below normal), on battery too.

| Task | Runs | When |
|---|---|---|
| `agent-bridge` | `agent-bridgew.exe serve --log-file "<log>"` | at every logon and when registered, then every minute while you're logged on; a try while it runs does nothing. No time limit |
| `agent-bridge-herdr` | `agent-bridgew.exe start-herdr --herdr-bin "<herdr.exe>" --log-file "<log>"` | at every logon and when registered; stopped after 5 minutes at most |

`agent-bridgew.exe` is agent-bridge without a console window, as `pythonw` is to `python`.
The task runs it from `%USERPROFILE%\.local\bin`, uv's tool bin folder, which upgrades keep.

- **`agent-bridge`** runs agent-bridge with nothing in between, so ending the task ends
  agent-bridge. The every-minute retry starts it once Wi-Fi brings up the LAN address, and
  starts it again if it stops.
- **`agent-bridge-herdr`** starts `herdr server` with no window (herdr.exe itself would open
  one) unless a server runs, waits up to 15 seconds for it to answer, and exits. The server
  keeps running on its own, so agents can start after a restart before you open herdr; you
  can still open herdr, which attaches to it. It never restarts a running server, and
  doesn't start one again after `herdr server stop` until your next logon. Setup's
  `--no-herdr-service` removes it and later setups keep it off; `--herdr-service` brings it
  back.

Setup also adds an inbound firewall rule named `agent-bridge` for the port (TCP 8765 by
default), on **Private** networks only. It is the only step that asks for admin rights
(one UAC prompt). On a network Windows treats as Public, the gateway can't reach
agent-bridge; setup offers to make it Private.

Setup refuses `AGENT_BRIDGE_*` variables set in your user or machine environment, as they
would win over the env file for the task; it prints how to remove them.

## Paths

| File | Path |
|---|---|
| Settings (env file) | `%APPDATA%\agent-bridge\env` |
| State | `%LOCALAPPDATA%\agent-bridge\state.json` |
| Agents to restore | `%LOCALAPPDATA%\agent-bridge\agents.json` |
| Log | `%LOCALAPPDATA%\agent-bridge\agent-bridge.log`, moved to `agent-bridge.log.1` past 1 MB |
| Tasks as registered | `%LOCALAPPDATA%\agent-bridge\task.xml`, `herdr-task.xml` |
| The program the tasks run | `%USERPROFILE%\.local\bin\agent-bridgew.exe` |
| herdr | `%LOCALAPPDATA%\Programs\Herdr\bin\herdr.exe`, setup's first choice |
| herdr's config | `%APPDATA%\herdr\config.toml` |

Both agent-bridge folders are per-user, so nothing else restricts who reads the env and
state files. Setup prefers herdr's own `herdr.exe` path over the one on `PATH`: herdr's
installer links that folder to the current release, while `PATH` names one release's
folder, so the setting follows `herdr update`. The log holds a line for each start, one per
request, and `start-herdr`'s lines. It is moved to `agent-bridge.log.1` also while
agent-bridge runs; while another program has it open, such as `Get-Content -Wait`, that
waits until it lets go. [configuration](configuration.md) lists every setting.

Setup stops a running agent-bridge before it registers the task again; a setup that stops
after that puts the task back as it was.

## Restart, stop, start

In PowerShell:

```powershell
# Status of the task
schtasks /Query /TN agent-bridge /V /FO LIST

# Restart, e.g. after editing the env file; the log gets a new "starting agent-bridge" line
schtasks /End /TN agent-bridge; schtasks /Run /TN agent-bridge

# Stop. Disable it first, or the task starts it again within a minute
schtasks /Change /TN agent-bridge /DISABLE; schtasks /End /TN agent-bridge

# Start again
agent-bridge setup

# Follow the log
Get-Content -Wait "$env:LOCALAPPDATA\agent-bridge\agent-bridge.log"
```

Start it again with `agent-bridge setup`, which registers the task again and asks nothing
on an installed host. Enabling and running the task (`schtasks /Change /ENABLE`, then
`/Run`) leaves out the every-minute retry until your next logon. From Git Bash (as Claude
Code's `!` runs commands), prefix the `schtasks` commands with `MSYS_NO_PATHCONV=1`.

Windows can't replace the files of a running program, so an upgrade stops the task first;
[install](install.md) has the upgrade and uninstall commands.

## Install by hand

Use `agent-bridge setup` unless you need to: it also prepares herdr for
[restoring agents](agent-restore.md), installs what agents need in their
[Claude configs](claude-config.md), and checks the port, the network and the result.

1. Install the package in an ordinary PowerShell window (not one run as administrator):
   `uv tool install claude-remote-mcp-agent-bridge`.
2. Write `%APPDATA%\agent-bridge\env` with at least `AGENT_BRIDGE_TOKEN`,
   `AGENT_BRIDGE_ALLOWED_ROOTS` (separated by `;`), `AGENT_BRIDGE_HOST`, `AGENT_BRIDGE_NAME`
   and `AGENT_BRIDGE_HERDR_BIN` (see [configuration](configuration.md)).
3. In a PowerShell run as administrator, add the firewall rule (8765 is the default port):

   ```powershell
   New-NetFirewallRule -Name 'agent-bridge' -DisplayName 'agent-bridge' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8765 -Profile Private
   ```

4. Register the tasks from the templates in the package: `agent-bridge.task.xml` and
   `agent-bridge-herdr.task.xml` in `agent_bridge\install\windows\` under the tool's folder
   (`uv tool dir` prints where the tools are). In a copy of each, replace the fields in
   double braces:

   | Field | Value |
   |---|---|
   | `{{USER}}` | your SID, from `whoami /user` |
   | `{{COMMAND}}` | the full path of `agent-bridgew.exe`, e.g. `C:\Users\me\.local\bin\agent-bridgew.exe` |
   | `{{ARGUMENTS}}` | the arguments in the table under "The scheduled tasks", with full paths |
   | `{{WORKING_DIRECTORY}}` | `%LOCALAPPDATA%\agent-bridge`, written out in full |

   Task Scheduler expands `%…%` in the command and its arguments, so write every path out
   and keep `%` out of them. Save each file as UTF-16, as its first line says, then
   register it, which also starts it, and check the result:

   ```powershell
   schtasks /Create /TN \agent-bridge-herdr /XML herdr-task.xml /F
   schtasks /Create /TN \agent-bridge /XML task.xml /F
   agent-bridge check
   ```

5. Enroll with the gateway: `agent-bridge enroll '<string>'` (see
   [enrollment](../enrollment.md)).

## Keeping the host available

While you're away, the host has to stay **awake**, **logged on** and running herdr's
server. If it sleeps, agent-bridge and the agents pause, and every tool call answers "The
agent host is not reachable".

- Turn off sleep on power (Settings → System → Power).
- Stay logged on. The tasks only run in your session; a locked screen is fine.
- Windows Update restarts the PC outside its active hours (Settings → Windows Update →
  Advanced options) to finish an update, which signs you out and ends the agents. Windows
  usually signs you back in afterwards ("Use my sign-in info to automatically finish
  setting up after an update", under Settings → Accounts → Sign-in options); the tasks
  then start herdr's server and agent-bridge, and agent-bridge
  [brings the agents back](agent-restore.md). If Windows doesn't sign you in, nothing runs
  until you do. Set active hours to when you need the agents, or pause updates while you're
  away.

Before you leave, ask Claude to list your agents. If it answers that the agent host is not
reachable, the host is asleep, logged off, or agent-bridge isn't running; see
[troubleshooting](../troubleshooting.md).
