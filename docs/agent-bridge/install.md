# Installing agent-bridge

`agent-bridge setup` installs agent-bridge as a service on the agent host, writes its
settings and enrolls it with the gateway. This page covers what it asks and does, its
flags, upgrading and uninstalling. The service itself differs per OS: see
[macOS](macos.md), [Linux](linux.md) and [Windows](windows.md), which also cover installing
by hand.

## Before you start

| | |
|---|---|
| OS | macOS, Linux or Windows (natively), wherever [herdr](https://github.com/herdrdev/herdr) runs. Tested on macOS 27.2 (Apple silicon), Ubuntu 26.04 LTS (x86_64, systemd 259) and Windows 11 25H2 (Windows PowerShell 5.1). The service needs launchd on macOS, systemd user units on Linux, and Windows 10 version 1809 or later. |
| herdr | 0.8.0 or newer (tested with 0.8.0 and 0.9.5; [restoring agents](agent-restore.md) only with 0.9.5). Its server must be running for the same user: it is whenever herdr is open, and keeps running after you detach; setup starts it at boot or login. |
| Claude Code | the `claude` CLI, installed and logged in for that user |
| Python | 3.11+, via [uv](https://docs.astral.sh/uv/) (uv installs it if needed); on Windows, uv 0.12.4 or newer, as older ones install a windowless agent-bridge that opens a console window |
| Network | reachable from the gateway host on one TCP port (default 8765), and able to reach the gateway on its port (8766) to enroll and, at every start, to report its address. Nothing is exposed to the internet. |
| Always on | the agents and agent-bridge only answer while the host is awake and, on macOS and Windows, the user is logged in: see keeping the host available on [macOS](macos.md#keeping-the-mac-available), [Linux](linux.md#keeping-the-host-available) and [Windows](windows.md#keeping-the-host-available) |

- herdr is installed on the agent host.
- The agent host has a fixed LAN address (a DHCP reservation on the router): agent-bridge
  listens on the address setup records, and won't start once the host has another.
- On the gateway host, run `sudo mcp-gateway enroll` for an enrollment string
  ([Enrollment](../enrollment.md)). You can also enroll later.
- Run setup as your own user, the one that runs herdr: not with `sudo`, and on Windows not
  as administrator or as another account than the desktop's. On Linux, run it in your own
  login (SSH or a console), not through `su` or `sudo -u`, which have no user manager.

Install the package, then run setup:

```sh
brew trust placheckij/tap                        # macOS with Homebrew,
brew install placheckij/tap/agent-bridge         # or:
uv tool install claude-remote-mcp-agent-bridge   # any OS
agent-bridge setup
```

On macOS, install it one way only; setup refuses while it finds both
([macOS](macos.md)). Homebrew refuses to load a formula from a tap you haven't trusted,
hence `brew trust`. If `brew info placheckij/tap/agent-bridge` shows an older version than
the latest release, run `brew update` before installing.

## What setup asks

It asks only for what isn't installed yet, in this order:

1. The folders agents may start in (`AGENT_BRIDGE_ALLOWED_ROOTS`), default `~/Projects`.
2. This host's name in agent ids (`AGENT_BRIDGE_NAME`, as in `mac/w1:p1`), default made
   from the hostname.
3. A port, only when another program holds 8765 (or, on Windows, Windows keeps it for
   Hyper-V or WSL); it names that and offers a free port.
4. Once, folder trust: a separate Claude config for the agents (default
   `~/.claude-agents`), then a trust root (default the first allowed folder). Answer `-`
   at the config question to skip both. If the config has no login yet, setup says at the
   end how to log in to it once ([Claude config](claude-config.md)).
5. The enrollment string, until the host is enrolled. Enter installs without enrolling.

It finds the LAN address and `herdr` itself, and generates the token (64 hex characters)
on the first run. A re-run on an installed host keeps the token and the enrollment.

## What setup does

1. Refuses to go on when run with `sudo`, from a checkout's `.venv` or under `uvx`: the
   service must run an installed agent-bridge.
2. Checks every setting, then renames the host on the gateway if `--name` changed.
3. Writes the env file, on macOS and Linux readable only by you. Other settings in it
   stay; its comments don't.
4. Installs the service and a second one that starts herdr's server at login or boot
   unless one runs. It never restarts a running herdr server, so running agents stay.
   The per-OS pages say what these are.
5. Prepares herdr for [restoring agents](agent-restore.md) by turning herdr's own resume
   off, or with `--no-agent-restore` turns it back on.
6. Puts its status line relay and hooks into the agents' Claude configs
   ([Claude config](claude-config.md)).
7. Starts (or restarts) agent-bridge and runs `agent-bridge check`. Before the first
   enrollment its last line is `--    not enrolled with a gateway`, which isn't a failure.
8. Enrolls with the gateway. If the gateway has another host by that name, it asks for
   another one.

The last lines say whether the host is enrolled and under which name. Nothing needs
copying to the gateway host. If setup stops partway, run it again.

A host whose service runs a checkout is taken over: setup keeps its env file, token and
enrollment and points the service at the package. To set up from a checkout, install it
with `uv tool install --editable ./agent-bridge` and run that one's `agent-bridge setup`.

## Flags

Pass a value to skip its question or to change an installed one. Settings not listed here
are changed in the env file ([Configuration](configuration.md)), then by re-running setup.

| Flag | Does |
|---|---|
| `--roots DIRS` | the folders agents may start in, separated by `:` (`;` on Windows) |
| `--name NAME` | this host's name; a new one on an enrolled host renames it on the gateway |
| `--host ADDRESS` | the LAN address to listen on (default: found) |
| `--port PORT` | the port (default 8765) |
| `--herdr-bin PATH` | the herdr executable (default: found) |
| `--claude-config-dir DIR` | the agents' separate Claude config; `''` for none |
| `--trust-root DIR` | trust agents' folders under `DIR` in that config; `''` for none |
| `--enrollment STRING` | what `sudo mcp-gateway enroll` printed; `''` to enroll later |
| `--accounts JSON` | named Claude logins (`AGENT_BRIDGE_ACCOUNTS`), never asked for; `''` removes them |
| `--rotate-token` | a new token; needs an enrollment string, so the gateway learns it |
| `--herdr-service`, `--no-herdr-service` | start herdr's server at login or boot, or not (default: as installed, else on) |
| `--agent-restore`, `--no-agent-restore` | agent-bridge brings agents back after a herdr restart, or herdr does (default: as installed, else on) |

- A new `--name` that another host has stops setup with nothing changed; run it again with
  another `--name`. One the gateway refuses otherwise, or can't receive, makes setup ask
  for an enrollment string instead: enrolling again renames the host too.
- Rename with `--name` rather than `agent-bridge rename`: a bare `agent-bridge enroll`
  sends `AGENT_BRIDGE_NAME`, which setup updates and `agent-bridge rename` doesn't, so it
  gives a host renamed that way its old name back.
- With `--rotate-token`, if enrolling fails the old token is put back.
- `--no-herdr-service` removes the herdr service without stopping herdr's server.
- `--no-agent-restore` gives herdr its own resume back, which brings agents back without
  their account or arguments.
- On Windows, quote `--roots` (`--roots 'C:\Projects;D:\Work'`), and write an empty value
  with `=` (`--enrollment=`), as Windows PowerShell 5.1 drops an empty `''`.

Exit codes: 0 installed (enrolled or not), 1 refused or failed. See also
`agent-bridge setup --help`.

## Upgrade

On macOS and Linux:

```sh
agent-bridge upgrade
```

It upgrades the install there is (Homebrew's with `brew update` then `brew upgrade`, uv's
with `uv tool upgrade`) and runs the new `agent-bridge setup`, which restarts the service but
not herdr's server. By hand: upgrade the package, then `agent-bridge setup`.

On Windows, run it from uvx's copy of the latest release, as Windows can't replace the
files of a running program:

```powershell
uvx --from claude-remote-mcp-agent-bridge@latest agent-bridge upgrade
```

Keep `@latest`: without it uvx runs the installed copy. The same command works on macOS
and Linux, also from a version without `upgrade`. On Windows, agent-bridge is stopped
until the new setup starts it; agents keep running in herdr, but the gateway can't reach
them meanwhile. [Upgrading](../upgrading.md) covers what else it does and upgrading by
hand.

An agent-bridge installed from a checkout or a wheel stays that version under a plain
`uv tool install`. `agent-bridge upgrade` moves it to the published package and leaves the
checkout as it is.

Upgrade order across the gateway and agent hosts: [Upgrading](../upgrading.md).

## Uninstall

```sh
agent-bridge uninstall
uv tool uninstall claude-remote-mcp-agent-bridge   # or: brew uninstall agent-bridge
```

`agent-bridge uninstall` first leaves the gateway (`agent-bridge unenroll`); if the
gateway can't be reached, it prints the command to remove the host there. Then it removes:

- the service and the herdr service (on Windows also the firewall rule, with one UAC
  prompt);
- the status line relay and hooks from the agents' Claude configs, and gives herdr its own
  resume back;
- the env file, the state file, `agents.json` and the log (on Linux the log is in the
  journal, which systemd ages out), and their folders unless they hold other files; it
  names the folders it leaves.

It leaves herdr's server running with its agents until you stop it (`herdr server stop`)
or log out (on Linux, reboot), and the folder-trust entries it added, which are ordinary
trust entries.

Exit codes: 0 removed, also when leaving the gateway failed; 1 when run with `sudo`, on
Linux without a systemd user manager, or on Windows as another account than the desktop's
(nothing is removed then), or when the service couldn't be removed.

To retire the whole setup, also uninstall mcp-gateway
([Operations](../mcp-gateway/operations.md)) and remove the connector in claude.ai.
