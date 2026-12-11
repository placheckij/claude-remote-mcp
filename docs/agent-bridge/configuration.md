# agent-bridge configuration

Reference for agent-bridge's settings, the files it keeps, and its command line.
`agent-bridge setup` writes all of this for you ([install](install.md)); read on to set or
change a value by hand.

## Settings

agent-bridge reads its settings from `AGENT_BRIDGE_*` environment variables, or from the env
file, one `AGENT_BRIDGE_…=value` per line. When both set a variable, the environment wins.
An invalid setting stops startup with one line per problem, naming the variable, e.g.
`AGENT_BRIDGE_ACCOUNTS (work.config): Extra inputs are not permitted`.

After editing the env file, restart the service (see the page for your OS:
[macOS](macos.md), [Linux](linux.md), [Windows](windows.md)), or run `agent-bridge setup`
again, which restarts it too.

| Variable | Default | Meaning |
|---|---|---|
| `AGENT_BRIDGE_TOKEN` | required | The bearer token the gateway sends. At least 32 characters: letters, digits, `. _ ~ + / -` and trailing `=`. Generate one with `openssl rand -hex 32`. |
| `AGENT_BRIDGE_ALLOWED_ROOTS` | required | Absolute folders agents may start in, separated by `:` (`;` on Windows). `/`, the home folder or anything above it, and on Windows `\\` paths, are refused. |
| `AGENT_BRIDGE_HOST` | none | The LAN address to listen on, which the gateway is given too. An IP address, not `0.0.0.0`; `127.0.0.1` when mcp-gateway runs on the same machine. |
| `AGENT_BRIDGE_PORT` | `8765` | The port to listen on. |
| `AGENT_BRIDGE_NAME` | none | This host's name in agent ids (`mac/w1:p1`): a lowercase letter, then up to 31 lowercase letters, digits or `-`. |
| `AGENT_BRIDGE_HERDR_BIN` | `herdr` | The herdr binary, as a full path, e.g. `/Users/me/.local/bin/herdr`. A `~` isn't expanded. |
| `AGENT_BRIDGE_CLAUDE_CONFIG_DIR` | unset | `CLAUDE_CONFIG_DIR` for new agents that no account applies to. Unset uses Claude Code's default config. It can't be the default config folder, a folder inside it, or the home folder. |
| `AGENT_BRIDGE_ACCOUNTS` | none | Named Claude logins and the folders they're for, as JSON, e.g. `{"work": {"config_dir": "/Users/me/.claude-work", "folders": ["/Users/me/projects/work"]}}`. Names are up to 32 lowercase letters, digits, `-` or `_`, starting with a letter. A folder may belong to one account only. See [Claude configs](claude-config.md). |
| `AGENT_BRIDGE_CLAUDE_ARGS` | `--permission-mode auto` | Extra `claude` arguments, shell-quoted. Set it empty for none. |
| `AGENT_BRIDGE_TRUST_ROOT` | unset | New agents' folders under it are marked trusted in their Claude config. Needs `AGENT_BRIDGE_CLAUDE_CONFIG_DIR`. Absolute, and like the allowed roots never `/` or the home folder. See [Claude configs](claude-config.md). |
| `AGENT_BRIDGE_RESTORE_AGENTS` | `true` | Bring the saved Claude agents back after herdr's server restarts. `false` turns off the restore and the saving. See [agent restore](agent-restore.md). |
| `AGENT_BRIDGE_MAX_AGENTS` | `10` | No new agents while this many or more exist. Every herdr agent counts, also ones started by hand. |
| `AGENT_BRIDGE_MAX_OUTPUT_CHARS` | `8000` | Output beyond this is cut from the front, and the reply says `truncated: true`. |
| `AGENT_BRIDGE_PROMPT_TIMEOUT_MS` | `600000` | How long a prompt or wait blocks when the request gives no `timeout_s`. At least `1000`. |

`serve`, `enroll`, `rename` and `check` also need `AGENT_BRIDGE_HOST`, `AGENT_BRIDGE_NAME`
and `AGENT_BRIDGE_HERDR_BIN` set explicitly; without them they stop and name the missing
variables. The env file that setup writes always sets them.

Two more variables move agent-bridge's files, and are read from the environment only:

| Variable | Moves |
|---|---|
| `AGENT_BRIDGE_ENV_FILE` | The env file |
| `AGENT_BRIDGE_STATE_FILE` | The state file, and `agents.json` with it |

## Files

| File | macOS | Linux | Windows |
|---|---|---|---|
| Env file (settings) | `~/Library/Application Support/agent-bridge/env` | `~/.config/agent-bridge/env` | `%APPDATA%\agent-bridge\env` |
| State file | `~/Library/Application Support/agent-bridge/state.json` | `~/.local/state/agent-bridge/state.json` | `%LOCALAPPDATA%\agent-bridge\state.json` |
| Saved agents | `agents.json` beside the state file | same | same |
| Service log | `~/Library/Logs/agent-bridge.log` | the journal: `journalctl --user -u agent-bridge.service` | `%LOCALAPPDATA%\agent-bridge\agent-bridge.log` |
| herdr server log | `~/Library/Logs/agent-bridge-herdr.log` | `journalctl --user -u agent-bridge-herdr.service` | the service log |

- **Env file**: the settings above. It holds the token, so keep it readable only by you
  (`chmod 600`).
- **State file**: this host's id, created on the first start, and the gateway it is
  enrolled with, added by `agent-bridge enroll`. Also readable only by you.
- **agents.json**: the Claude agents running in herdr, saved for the
  [agent restore](agent-restore.md).

Service managers, log rotation and the rest per OS: [macOS](macos.md), [Linux](linux.md),
[Windows](windows.md).

## Command line

| Command | Does |
|---|---|
| `agent-bridge serve [--log-file PATH]` | Runs the service from the env and state files, and tells the gateway its address. `--log-file` appends the log to `PATH` instead of stderr, moved to `PATH.1` once past 1 MB. |
| `agent-bridge enroll <string>` | Joins the gateway that printed the string (`sudo mcp-gateway enroll`). See [enrollment](../enrollment.md). |
| `agent-bridge rename <name>` | Renames this host on its gateway. |
| `agent-bridge unenroll` | Leaves the gateway. |
| `agent-bridge check` | Checks the settings, the files' modes, herdr, herdr's server, the running service and the gateway, one line each. A herdr server still on an older version than the installed herdr passes with a note, unless herdr says it must restart. |
| `agent-bridge check --token-format <token>` | Checks whether a value can be `AGENT_BRIDGE_TOKEN`, before it goes in the env file. |
| `agent-bridge check --name-format <name>` | Checks whether a value can be `AGENT_BRIDGE_NAME`. |
| `agent-bridge setup [flags]` | Installs or updates the service and enrolls it. Flags and questions: [install](install.md). |
| `agent-bridge upgrade` | Upgrades the installed package to the latest release and runs its setup again. On Windows run it as `uvx --from claude-remote-mcp-agent-bridge@latest agent-bridge upgrade`. See [upgrading](../upgrading.md). |
| `agent-bridge uninstall` | Leaves the gateway, then removes the service, its settings, state, `agents.json` and log (on Linux the journal keeps the log; on Windows it also removes the firewall rule). Their folders go too, except one holding other files, which it names. |
| `agent-bridge save-agents` | Saves the Claude agents running in herdr now, for the [agent restore](agent-restore.md) after a planned restart. |
| `agent-bridge start-herdr [--herdr-bin PATH] [--log-file PATH]` | Starts herdr's server in the background unless one runs, and waits up to 15 s until it answers. The macOS launch agent and the Windows task run it at login. `--herdr-bin` defaults to `AGENT_BRIDGE_HERDR_BIN`. |
| `agent-bridge --version` | Prints the installed version. |

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Done |
| 1 | Failed; the reason is printed |
| 2 | A value won't do (`rename`, `check --token-format`, `check --name-format`), or a usage error |
| 3 | The name is taken (`enroll`, `rename`); for `serve`, it couldn't start serving, e.g. the port is taken or the address isn't this host's yet |
| 4 | The gateway can't be reached (`enroll`, `rename`); `enroll` prints the command to retry, `rename` the command to rename by hand on the gateway host |
| 5 | The gateway took the change but the state file couldn't be saved (`enroll`, `rename`, `unenroll`) |

Per command:

| Command | Exit codes |
|---|---|
| `serve` | 0 when it stops; 1 if the settings, the state file or the log file are refused; 3 if it can't start serving |
| `enroll` | 0 enrolled; 3, 4, 5; 1 otherwise |
| `rename` | 0 renamed; 2, 3, 4, 5; 1 otherwise, e.g. not enrolled. A gateway that refuses prints its own command; one that doesn't know this host says to enroll again |
| `unenroll` | 0, also when the gateway can't be reached or refuses (it prints the gateway's command); 1 if the state file can't be read; 5 if the gateway dropped the host but the state file couldn't be saved |
| `check` | 0 all passed; 1 one failed |
| `check --token-format`, `--name-format` | 0 fine; 2 not, with the reason on stderr |
| `setup` | 0 installed, enrolled or not; 1 refused or failed |
| `upgrade` | 0 up to date, or upgraded and set up again; otherwise 1, or setup's own code |
| `uninstall` | 0 removed, also when leaving the gateway failed (it prints the gateway's command). 1 when run with sudo, on Linux without a systemd user manager, or on Windows as another account than the desktop's, and nothing is removed; 1 also when the service couldn't be removed, after the host left the gateway |
| `save-agents` | 0 saved, or restore is off and nothing was saved; 1 otherwise |
| `start-herdr` | 0 running or started; 1 otherwise |
| `--version` | 0 |
