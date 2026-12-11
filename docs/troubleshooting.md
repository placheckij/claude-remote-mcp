# Troubleshooting

Find the symptom, then its cause and fix. Start with two checks:

- On an agent host, `agent-bridge check` tests the settings, file modes, herdr, herdr's
  server, the running service and the gateway, one line each, and exits 1 if one fails.
- On the gateway host, `systemctl status mcp-gateway cloudflared-claude-remote` shows
  both services, and `curl -i -X POST https://mcp.example.com/mcp` should answer `401`.

The examples use the default tunnel name, `claude-remote`.

## Where the logs are

| Where | What | Log |
|---|---|---|
| Gateway host | mcp-gateway and the tunnel | `journalctl -u mcp-gateway -u cloudflared-claude-remote -f`; only mcp-gateway's errors: `journalctl -u mcp-gateway -p err` (uvicorn's own lines, such as `Exception in ASGI application`, are stored at info) |
| macOS agent host | agent-bridge | `~/Library/Logs/agent-bridge.log`; service state: `launchctl print gui/$(id -u)/dev.claude-remote.agent-bridge` |
| macOS agent host | herdr's server at login | `~/Library/Logs/agent-bridge-herdr.log` |
| Linux agent host | agent-bridge, herdr's server | `journalctl --user -u agent-bridge -f`, `journalctl --user -u agent-bridge-herdr` |
| Windows agent host | agent-bridge and `start-herdr` | `%LOCALAPPDATA%\agent-bridge\agent-bridge.log` (moved to `agent-bridge.log.1` past 1 MB) |

agent-bridge logs errors and one line per request. On Windows an unexpected exception is
logged by its type only, without the message, which could include a setting.

## The Claude app and the connector

| Symptom | Cause | Fix |
|---|---|---|
| Every call fails with an error from Cloudflare | The tunnel or mcp-gateway is down, or DNS for a new hostname hasn't spread yet | Check both services on the gateway host and the `curl` above. A new hostname can take a few minutes |
| claude.ai asks you to connect again | The connector was signed out: unused for longer than the refresh token's lifetime (90 days by default), or `oauth.json` was deleted | Connect again with the passphrase |
| *This sign-in link has expired or was already used.* | A sign-in link lasts 10 minutes and works once; a restart also loses an open one | Connect again from the Claude app |
| The sign-in page refuses a correct passphrase | Five wrong ones end a sign-in link; ten from one address within 15 minutes lock that address out until they age out | Start the sign-in again, or wait 15 minutes |
| Every call fails though signed in; the gateway's log has `Origin … is not allowed` | The request's `Origin` is neither `https://claude.ai` nor `https://claude.com` | Report it as an issue: the allowed origins are set in the code |
| Voice mode: *approval timed out after 30s; not executed* | Voice mode asks to approve each tool call and gives up after 30 s | In claude.ai, set the connector's tools to *Always allow* |
| Voice mode: *MCP tool call failed*, or Claude Code: *The operation timed out* | The Claude app gave up on a long tool call; the prompt may still have been typed | Check with `read_output` (`terminal=true`) before sending it again |
| A Claude Code session's `send_prompt` fails for a missing `sender` | The session loaded the tool definitions of an older gateway | Restart or reconnect the session |

## Agent hosts

| Symptom | Cause | Fix |
|---|---|---|
| *The agent host is not reachable* | The host sleeps, is logged out (macOS, Windows), or agent-bridge isn't running; or the network or a firewall blocks the port (8765) | Run `agent-bridge check` on the host. Keep it awake and logged in: see [macOS](agent-bridge/macos.md), [Linux](agent-bridge/linux.md), [Windows](agent-bridge/windows.md) |
| Windows host unreachable while agent-bridge runs | Windows treats the network as Public; setup's firewall rule covers Private networks only | Make the network Private, or re-run `agent-bridge setup`, which offers to |
| *The agent host didn't answer in time.* | agent-bridge was slow, e.g. behind an agent start or a restore | The call may still have gone through: check with `list_agents` or `read_output` before repeating it |
| *`<host>` needs an update: its agent-bridge is too old for this gateway.* | The gateway calls agent-bridges at its own bridge API version; after a bump, also one version behind | Upgrade that host's agent-bridge ([Upgrading](upgrading.md)) |
| *… is newer than this gateway, so update the gateway.* | The host was upgraded before the gateway | Upgrade the gateway first ([Upgrading](upgrading.md)) |
| *The agent host has no /info* or *answer couldn't be used* | The host runs an agent-bridge older than the gateway supports | Upgrade its agent-bridge |
| *No agent hosts are set up.* | Nothing has enrolled yet, or the gateway was reinstalled | Enroll each host ([Enrollment](enrollment.md)) |
| `agent-bridge check` fails with "isn't enrolled" | The gateway was reinstalled or the host removed from it | Enroll again: `sudo mcp-gateway enroll` on the gateway host, then `agent-bridge enroll '<string>'` |
| `agent-bridge enroll` exits 4 (gateway unreachable) | The host can't reach the gateway on port 8766, e.g. a firewall on the gateway host | Let the LAN reach port 8766, then run the command it printed |
| `agent-bridge enroll` exits 3 (name taken) | Another host has that name | Pick another `AGENT_BRIDGE_NAME` and enroll again |
| Enrolling with a VPN address is refused | Enrollment takes private LAN addresses only (not e.g. 100.64/10) | Add the host with `sudo mcp-gateway bridges add <url>` ([Enrollment](enrollment.md)) |
| `mcp-gateway setup` prints *Couldn't open an enrollment window* | The address of the default route's interface isn't a private address the gateway answers on, e.g. on a VPS | `sudo mcp-gateway enroll --address <LAN IP>` |
| An enrollment string is refused | The window lasts 30 minutes; three wrong strings lock out an address, ten close the window; a new `enroll` replaces the secret | Run `sudo mcp-gateway enroll` for a new string |

## Agents

| Symptom | Cause | Fix |
|---|---|---|
| A start fails with `folder_not_trusted` | Claude Code's folder-trust dialog showed. A trusted parent folder doesn't count, and agent-bridge never trusts folders in Claude Code's default config | Open `claude` in the folder once and accept, or set a separate config and trust root ([Claude configuration](agent-bridge/claude-config.md)) |
| A start fails with `trust_refused` | The separate config isn't logged in yet, or it is the default config | Run `CLAUDE_CONFIG_DIR=<config dir> claude` once and log in |
| A start fails with `agent_limit_reached` | `AGENT_BRIDGE_MAX_AGENTS` (10) or more herdr agents exist; every herdr agent counts | Stop an agent, or raise the limit ([configuration](agent-bridge/configuration.md)) |
| A start fails with `project_not_found` or `path_not_allowed` | The folder isn't under `AGENT_BRIDGE_ALLOWED_ROOTS` | Add its root to the allowed roots, or use another folder |
| A start fails with `agent_not_detected` | Claude Code didn't come up, twice | Run `claude` by hand in that folder on the host and read what it says |
| A start fails with `unknown_account` | The account isn't in `AGENT_BRIDGE_ACCOUNTS`; the reply lists the ones that are | Use a listed name ([Claude configuration](agent-bridge/claude-config.md)) |
| A prompt, answer, rename or stop fails with `agent_not_allowed` | The agent's folder is outside the allowed roots, e.g. one started by hand elsewhere | Expected; agents there can only be read |
| Your prompt is refused while the agent works | The owner's prompts don't interrupt a working agent | Wait with `wait_for_agent`, then send it |
| A prompt is refused: the agent is `blocked` | It waits for an approval or a choice | Read the question and answer with `answer_agent` |
| `remote_control` comes back `blocked` | The Claude organization's policy turns Remote Control off | Ask its Owner to turn it on; the agent runs without it meanwhile |
| A macOS agent waits on a permission prompt | Agents under Desktop, Documents or Downloads get macOS folder permissions as herdr | Answer the prompt at the Mac, or keep projects outside those folders |
| `agent_details` shows `context unknown` | The status line hasn't rendered since setup, Claude Code can't measure yet (early, or right after `/compact`), or the agent runs on the default config, whose status line setup doesn't route | Wait for the next render; for the default config, see [Claude configuration](agent-bridge/claude-config.md) |
| Replies come from the screen, not whole | The agent's config lacks agent-bridge's hooks; setup never changes the default config | Re-run `agent-bridge setup`; for the default config, see [Claude configuration](agent-bridge/claude-config.md) |
| Agents gone after a restart | herdr's server restarted; agents come back only with herdr 0.9.5+, restore on, and folders Claude Code trusts | See [Agent restore](agent-bridge/agent-restore.md). Before a planned restart, run `agent-bridge save-agents` |
| An agent comes back twice | herdr's own resume is on beside agent-bridge's restore | Re-run `agent-bridge setup`, which turns herdr's off unless you set `resume_agents_on_restore` yourself |

## Installing and running

| Symptom | Cause | Fix |
|---|---|---|
| `mcp-gateway setup`: only the tunnel checks fail | DNS for a new hostname takes a few minutes | Try `curl -i -X POST https://mcp.example.com/mcp` again shortly; it should answer `401` |
| The DNS record came out as `mcp.example.com.other.org` | The Cloudflare login picked another zone | Delete that record, delete `/etc/cloudflared/cert.pem` and re-run setup to log in again |
| A reinstall fails its checks and prints an `--overwrite-dns` command | The old tunnel's CNAME is still there | Run that command or delete the record, then re-run setup |
| `mcp-gateway setup` stops: port 8766 is taken | Another program uses the port | Re-run with `PORT=<port>` |
| *invalid choice: 'setup'*, or setup says to run it from the tool | `/usr/local/bin/mcp-gateway` comes first in `PATH` | Run `~/.local/bin/mcp-gateway setup` |
| mcp-gateway stops: *Another mcp-gateway process is using …* | A second process on the same state folder, e.g. uvicorn `--workers` | Run one process only ([Installing by hand](mcp-gateway/install-by-hand.md)) |
| mcp-gateway stops at startup: *Can't read the OAuth state in …/oauth.json* | The file is damaged | Stop it, delete `oauth.json` and start it; every connector signs in again |
| `agent-bridge serve` exits 1 | A setting, the state file or the log file is refused | Fix what the message names ([configuration](agent-bridge/configuration.md)) |
| `agent-bridge serve` exits 3 | The port is taken, or `AGENT_BRIDGE_HOST` isn't this host's address yet | Free the port or change `AGENT_BRIDGE_PORT`; give the host a fixed LAN address |
| `agent-bridge setup` refuses on macOS: two installs | agent-bridge is installed twice (Homebrew, uv or pipx) | Remove one with the command it names ([macOS](agent-bridge/macos.md)) |
| `agent-bridge setup` refuses on Windows: `AGENT_BRIDGE_*` variables | They are set in the user or machine environment and would win over the env file | Remove them as it says |
| A Windows upgrade fails and `agent-bridge` is gone | `uv tool upgrade` ran while agent-bridge ran | Stop it, then `uv tool install --reinstall claude-remote-mcp-agent-bridge` and `agent-bridge setup` ([Upgrading](upgrading.md)) |
| macOS: `launchctl bootstrap` fails with *5: Input/output error* | The launch agent is disabled | `launchctl enable gui/$(id -u)/dev.claude-remote.agent-bridge`, or re-run `agent-bridge setup` |
| Setup refuses to run from a checkout's `.venv` or under `uvx` | The service must run an installed agent-bridge | `uv tool install claude-remote-mcp-agent-bridge` (from a checkout: `uv tool install --editable ./agent-bridge`), then that one's `agent-bridge setup` |
