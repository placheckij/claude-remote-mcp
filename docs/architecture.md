# Architecture

claude-remote-mcp has three layers. Each runs in a different place, holds its own
state, and reaches the layer below only with that layer's own credential. This page is
the map: what each layer does, how a request travels through them, and where state lives.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/architecture-dark.svg">
  <img src="assets/architecture-light.svg" width="100%" alt="Three layers and four trust boundaries. The Claude app reaches mcp-gateway on the gateway host over MCP over HTTPS, through a Cloudflare Tunnel, with an OAuth access token; mcp-gateway keeps clients and token hashes in oauth.json, its agent hosts in bridges.json and the enrollment window in enrollment.json. mcp-gateway reaches agent-bridge on each agent host (macOS, Linux, Windows) over HTTP on the LAN with that host's bearer token, and agent hosts enroll with the gateway over the LAN with the window's secret. Each agent-bridge keeps its id and gateway in state.json and the agents to restore after herdr restarts in agents.json, only changes agents under its allowed roots on request, and drives herdr through the herdr CLI; herdr runs Claude Code sessions, one per pane, each on the Claude account set up for its folder, with ids that name the host, such as mac/w1:p1.">
</picture>

The defence layers and trust boundaries are in [security-model.md](security-model.md).

## Layers

### Interaction layer: the Claude app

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

The tools and their limits: [tools.md](tools.md).

### Orchestration layer: mcp-gateway

An MCP server on an always-on Debian-based host (the *gateway host*), reachable from the
internet only through a Cloudflare Tunnel. One gateway serves several agent hosts.

- **Sign-in.** It is its own OAuth authorization server for one user: claude.ai
  registers itself, and the user signs in once with a passphrase
  ([mcp-gateway/oauth.md](mcp-gateway/oauth.md)).
- **Tool routing.** It keeps its agent hosts in `bridges.json`, each with its own token.
  An agent id names its host (`mac/w1:p1`, bare while there is one host), and each tool
  becomes calls to that host's agent-bridge. `list_agents` and `emergency_broadcast`
  ask every host at once; `start_agent` without a host, among several, asks each one
  for the project by name.
- **Versions.** Hosts say about themselves at `GET /info`. The gateway calls only those
  at its API version; at the next API version it also calls bridges one behind, so
  hosts can be updated one at a time.
- **Enrollment.** Agent hosts add themselves over the LAN during a window the gateway
  opens, or are added by hand ([enrollment.md](enrollment.md)).
- **Webhook.** A service on the LAN can register to get each tool call's arguments and
  reply as signed events ([mcp-gateway/webhook.md](mcp-gateway/webhook.md)).

It runs as a single process on one listener. Sign-ins in progress and the
wrong-passphrase counts live in its memory, and it reads `oauth.json` only at startup.

### Execution layer: agent-bridge and herdr

The machine where Claude Code runs (an *agent host*: macOS, Linux or Windows).

- **agent-bridge** is a small HTTP API on the LAN with its own bearer token. It turns
  each request into `herdr` CLI calls and returns trimmed results
  ([agent-bridge/http-api.md](agent-bridge/http-api.md)). `agent-bridge setup` installs
  it as a service, with a second one that starts herdr's server, and enrolls it.
- **herdr** owns the agents. Each agent started here gets its own herdr workspace, named
  after the agent, and is addressed by its herdr pane id, e.g. `w1:p1`. agent-bridge
  sees every agent of its user, including ones started by hand.
- **Limits.** Every agent can be read; only those whose folder is under the allowed roots
  can be changed. New agents start only under the allowed roots, and only while herdr
  runs fewer than `AGENT_BRIDGE_MAX_AGENTS` agents (10 by default).
- **Claude Code sessions** run in herdr panes, each on the Claude account the request
  names, else the one set up for its folder. agent-bridge's hooks and status line in
  each non-default Claude config save every turn's reply and the context use, so a reply
  need not be read off the screen ([agent-bridge/claude-config.md](agent-bridge/claude-config.md)).
- **Agent restore.** While it runs, agent-bridge saves the Claude agents in herdr to
  `agents.json`; when herdr's server restarts, it starts them again, idle, each on its
  account with its arguments, resuming its conversation
  ([agent-bridge/agent-restore.md](agent-bridge/agent-restore.md)).

## Request flow

### A tool call

A `send_prompt` from the Claude app, end to end:

1. **Claude app to Cloudflare.** claude.ai sends an MCP `tools/call` over HTTPS to
   `https://mcp.example.com/mcp` with the connector's access token. Cloudflare terminates
   TLS and forwards it through the tunnel, which publishes only `/mcp` and the OAuth
   paths.
2. **cloudflared to mcp-gateway.** cloudflared on the gateway host calls mcp-gateway on
   loopback. mcp-gateway sorts each request by caller first: `/mcp` and the sign-in
   answer loopback only, the enrollment and webhook routes the LAN only.
3. **Checks.** mcp-gateway checks the access token, then the `Host` and `Origin`
   headers, then brings its agent hosts up to date with `bridges.json`.
4. **Tool.** The call runs through a chain around the tool: webhook events outermost,
   then one plain sentence for invalid arguments. The tool checks its arguments (agent
   id, prompt length, wait), finds the host from the agent id, and asks that host's
   `GET /info` first if its recorded API version isn't one the gateway calls.
5. **mcp-gateway to agent-bridge.** An HTTP request over the LAN with that host's token,
   here `POST /agents/{id}/prompt` with the wait; the gateway gives it the wait plus 5 s.
6. **agent-bridge to herdr.** agent-bridge checks the token and the allowed roots, types
   the prompt with herdr, and waits until the agent is idle, done or blocked. The output
   is the reply the turn's hook saved, else the screen's last meaningful lines; a
   blocked agent's question and options come with it.
7. **Back.** agent-bridge answers JSON; mcp-gateway turns it into a few short lines and
   returns them as the tool result. Nothing reaches the Claude app before the tool
   returns, so a wait that runs out says the agent is still working, and Claude calls
   `wait_for_agent`.

A prompt from another agent (`sender` is its id) is queued instead, and not waited for.

### Enrollment

All of it on the LAN; nothing goes through the tunnel.

1. `sudo mcp-gateway enroll` on the gateway host opens a 30-minute window and prints a
   string with the gateway's LAN address and a secret.
2. `agent-bridge enroll '<string>'` (or `agent-bridge setup`) sends the secret with the
   host's id, address, token and name to the gateway's `POST /enroll`.
3. The gateway calls that address's `GET /info`, checks that it answers with the same
   id, and records the host in `bridges.json`; the agent host records the gateway in
   `state.json`.
4. Afterwards each agent-bridge reports its address on every start, and renames or
   removes itself, with its own token.

### After a herdr restart

herdr's agents end with its server. agent-bridge sees the restart (a saved agent's pane
id back with a new terminal id, or herdr answering again with none of the saved agents'
terminals there) and starts each saved agent that isn't running again from
`agents.json`. An agent-bridge restart changes nothing: it sees the same agents through
herdr.

## Where state lives

| State | Where |
|---|---|
| The connector's access and refresh tokens | claude.ai |
| Signed-in clients and hashes of their tokens | `oauth.json` on the gateway host |
| Registrations that haven't signed in yet, sign-ins in progress, authorization codes, wrong-passphrase counts | mcp-gateway's memory |
| Agent hosts, their tokens and what each last answered to `GET /info` | `bridges.json` on the gateway host |
| The gateway's id and the enrollment window | `enrollment.json` on the gateway host |
| Wrong enrollment strings per address | mcp-gateway's memory |
| The webhook's key hash and registration | `webhook.json` on the gateway host |
| The lock that keeps a second gateway process off the state folder | `oauth.lock` on the gateway host |
| mcp-gateway's settings: the passphrase, the public hostname | its env file on the gateway host (`/etc/mcp-gateway/env` from `mcp-gateway setup`) |
| agent-bridge's settings | its env file on the agent host |
| agent-bridge's id and the gateway it enrolled with | its `state.json` on the agent host |
| Claude agents to restore after herdr restarts: name, folder, Claude config, arguments, session id, pane and terminal ids, whether a restore couldn't start it | `agents.json` beside `state.json` |
| Each conversation's last turn and context use | `agent-bridge/turns/` and `agent-bridge/context/` in each non-default Claude config |
| Agents, their workspaces and output | herdr on the agent host |
| Claude logins and trusted folders | each account's Claude config on the agent host |

The gateway's files are in `MCP_GATEWAY_STATE_DIR`, mode 600. What each file holds,
where it is, and the settings: [mcp-gateway/configuration.md](mcp-gateway/configuration.md),
[agent-bridge/configuration.md](agent-bridge/configuration.md).
