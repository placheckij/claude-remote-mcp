# Architecture

claude-remote-mcp has three layers. Each runs in a different place, holds its own
state, and reaches the layer below only with that layer's own credential. This page is
the map; the component READMEs have the details.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
  <img src="docs/assets/architecture-light.svg" width="100%" alt="Three layers and four trust boundaries. The Claude app reaches mcp-gateway on the gateway host over MCP over HTTPS, through a Cloudflare Tunnel, with an OAuth access token; mcp-gateway keeps clients and token hashes in oauth.json, its agent hosts in bridges.json and the enrollment window in enrollment.json. mcp-gateway reaches agent-bridge on each agent host (macOS, Linux, Windows) over HTTP on the LAN with that host's bearer token, and agent hosts enroll with the gateway over the LAN with the window's secret. Each agent-bridge keeps its id and gateway in state.json and the agents to restore after herdr restarts in agents.json, only changes agents under its allowed roots on request, and drives herdr through the herdr CLI; herdr runs Claude Code sessions, one per pane, each on the Claude account set up for its folder, with ids that name the host, such as mac/w1:p1.">
</picture>

## Interaction layer: the Claude app

The user talks to Claude, often by voice while driving. The connector is added once on
claude.ai by its URL and is then available in every Claude app on the account, including
mobile and CarPlay. Claude decides which tool to call; nothing in this repo runs here.

What this layer imposes on the others:

- **Time.** Voice mode gives up on a tool call after about 30 s, other clients after
  about 60 s (measured; Claude's docs say 240 s). Tools therefore wait for an agent at
  most 20 s (a start at most 25 s), and longer work is followed with `wait_for_agent`.
- **Speech.** Replies are read aloud, so tool results are a few short lines of plain
  text, never code or logs.
- **Approval.** Voice mode asks before each tool call unless the tools are set to
  *Always allow* in the connector's settings.

## Orchestration layer: mcp-gateway

An MCP server on an always-on host, reachable from the internet only through a
Cloudflare Tunnel. See [mcp-gateway/README.md](mcp-gateway/README.md).

- **OAuth.** It is its own authorization server for one user: claude.ai registers
  itself, and the user signs in once with a passphrase. Access tokens last an hour and
  refresh tokens 90 days, replaced on every refresh.
- **Authentication.** Every `/mcp` request needs a valid access token (or the static
  `MCP_GATEWAY_TOKEN` from before OAuth, while it is still set). The tunnel only
  publishes `/mcp` and the OAuth paths, and the server only accepts its own hostname (or
  a loopback one) and requests from claude.ai or claude.com (or with no origin).
- **Tool routing.** The gateway keeps its agent hosts in `bridges.json`, each with its own
  token. An agent id names its host (`mac/w1:p1`, bare while there is one host), and
  each tool becomes a call to that host's agent-bridge. `list_agents` asks every host at
  once, and `start_agent` without a host, among several, asks each one for the project
  by name (`GET /projects/{name}`; a path needs the host). Hosts first say about
  themselves (`GET /info`), and only those at the gateway's API version or one behind
  are called (one that hasn't answered yet is tried; one recorded at another version is
  asked again before it is refused).
  Arguments (agent ids, prompt length, waits) are checked before anything is sent.
  Project names and paths go to agent-bridge as given: it resolves and checks them, and
  reports each agent's project.
  For an agent-bridge from before `/info`, the gateway resolves names itself, under
  `MCP_GATEWAY_PROJECTS_ROOT`.
- **Enrollment.** Agent hosts add themselves, or are added by hand on the gateway host
  (`sudo mcp-gateway bridges add <url>`; `bridges list`, `rename` and `remove` manage
  them). `sudo mcp-gateway enroll` opens a 30-minute window and prints a string with the
  gateway's LAN address and a secret; each agent-bridge sends that secret with its id,
  address, token and name to `POST /enroll`. The gateway adds it once the address's
  `/info` answers with the same id. Bridges then report their address on every start,
  rename themselves, and remove themselves on uninstall, each with their own token.
  These routes share the gateway's listener but serve only LAN callers the tunnel
  didn't forward, and call only LAN addresses.
- **Agent operations.** `list_agents`, `agent_details`, `read_output`, `send_prompt`,
  `emergency_broadcast`, `wait_for_agent`, `answer_agent`, `start_agent`, `rename_agent`
  and `stop_agent`.
  agent-bridge's JSON comes back as one short line per agent plus the last output lines.
- **Skills.** The skill folders shipped in `mcp_gateway/skills/` are served with the MCP
  Skills extension (`skills/list`, `skills/get`, their files through `resources/read`).

It runs as a single process: sign-ins in progress and the wrong-passphrase counts live in
its memory, and it reads `oauth.json` only at startup.

## Execution layer: agent-bridge and herdr

The machine where Claude Code runs. See [agent-bridge/README.md](agent-bridge/README.md).

- **agent-bridge** is a small HTTP API on the LAN with its own bearer token. It turns
  each agent request into `herdr` CLI calls. Its settings are an env file, and a state
  file holds its id and, once enrolled, its gateway. `agent-bridge setup` installs it as a
  service, with a second one that starts herdr's server, and enrolls it; its commands are
  `serve`, `enroll`, `rename`, `unenroll`, `save-agents`, `start-herdr`, `check`, `setup`
  and `uninstall`.
- **Workspace management.** herdr owns the agents. Each agent started here gets its own
  herdr workspace, named after the agent; renaming renames both. Agents are addressed by
  their herdr pane id, e.g. `w1:p1`.
- **Agent lifecycle.** Start in a project folder (only under the allowed roots, while
  herdr runs fewer than `AGENT_BRIDGE_MAX_AGENTS` agents, 10 by default, counting ones
  started by hand; on the account the request names, else the one set up for that
  folder, else `AGENT_BRIDGE_CLAUDE_CONFIG_DIR` or Claude's default config), prompt, wait, answer a question, rename, stop. The gateway starts agents with
  Claude Code's Remote Control on unless asked otherwise, so they also show up in the
  Claude app (agent-bridge leaves it off when a request doesn't ask for it, unless
  `AGENT_BRIDGE_CLAUDE_ARGS` turns it on for every agent). Every agent can be read;
  only those in allowed folders can be changed, including ones started by hand.
- **Claude Code sessions** run in herdr panes, each with its account's Claude config.
  With a trust root and a separate Claude config set, a new agent's folder under the
  trust root is marked trusted in its account's config, so it starts without Claude's
  trust dialog; the default config is never changed.
- **Agent restore.** While it runs, agent-bridge saves the Claude agents in herdr to
  `agents.json`, and when herdr's server restarts it starts them again, idle, each on its
  account with its arguments, resuming its conversation where there is one, never one
  stopped through agent-bridge, nor a second copy of a conversation a pane is seen to run
  (the agent is kept for the next restart when a pane may run it). Setup turns
  herdr's own resume off in herdr's config, unless you set it yourself, and installs herdr's Claude hook in the non-default Claude configs, so herdr
  knows each agent's conversation. `AGENT_BRIDGE_RESTORE_AGENTS=false` turns this off;
  setup `--no-agent-restore` also gives herdr its own resume back. See
  [After a restart](agent-bridge/README.md#after-a-restart).

## Where state lives

| State | Where |
|---|---|
| The connector's access and refresh tokens | claude.ai |
| Signed-in clients and hashes of their tokens | `oauth.json` on the gateway host |
| Registrations that haven't signed in yet, sign-ins in progress, authorization codes, wrong-passphrase counts | mcp-gateway's memory |
| Agent hosts and their tokens | `bridges.json` on the gateway host |
| The gateway's id and the enrollment window | `enrollment.json` on the gateway host |
| Wrong enrollment strings per address | mcp-gateway's memory |
| mcp-gateway's settings: the passphrase, the public hostname | its env file on the gateway host (`/etc/mcp-gateway/env` from `mcp-gateway setup`) |
| agent-bridge's settings | its env file on the agent host |
| agent-bridge's id and the gateway it enrolled with | its `state.json` on the agent host |
| Claude agents to restore after herdr restarts: name, folder, Claude config, arguments, session id, pane and terminal ids, whether a restore couldn't start it | `agents.json` beside `state.json` |
| Agents, their workspaces and output | herdr on the agent host |
| Claude logins and trusted folders | each account's Claude config on the agent host |

herdr owns the agents: after an agent-bridge restart, agent-bridge sees the same ones
through herdr. After a herdr restart, it starts the saved ones again.
What each file holds and where it is: [mcp-gateway](mcp-gateway/README.md#what-it-creates),
[agent-bridge](agent-bridge/README.md#configuration).

## Trust boundaries

1. **Internet to gateway:** Cloudflare terminates TLS. The tunnel forwards only `/mcp`
   and the OAuth paths, and `/mcp` needs an access token from the passphrase sign-in (or
   the static `MCP_GATEWAY_TOKEN`, while it is set).
2. **Gateway to agent host:** a separate bearer token, over the LAN (enrollment takes
   only LAN addresses; `mcp-gateway bridges add` takes any). agent-bridge isn't
   reachable from the internet.
3. **LAN to gateway:** the gateway listens on the LAN for enrollment only; everything
   else answers loopback (cloudflared) only. Enrolling needs the window's secret, and
   changing a host's record that host's token. Enrollment refuses callers off the LAN
   and anything the tunnel forwards.
4. **agent-bridge to agents:** allowed roots, the agent limit and the trust root bound
   what a request can start or change. Restoring after a herdr restart (or retrying an
   agent a restore couldn't start) skips the roots, the limit and the trust root: it starts
   only agents that were running, from `agents.json`, closes only a stale copy of one of
   their conversations or the idle shell herdr left where one was, and a folder Claude Code
   doesn't already trust isn't restored.

[SECURITY.md](SECURITY.md) says how to report a vulnerability and what is in scope.
