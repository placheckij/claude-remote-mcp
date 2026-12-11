# Architecture

claude-remote-mcp has three layers. Each runs in a different place, holds its own
state, and reaches the layer below only with that layer's own credential. This page is
the map: what each layer does, how a request travels through them, and where state lives.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/architecture-dark.svg">
  <img src="assets/architecture-light.svg" width="100%" alt="Three layers and four trust boundaries. The Claude app reaches mcp-gateway on the gateway host over MCP over HTTPS, through a Cloudflare Tunnel, with an OAuth access token; mcp-gateway keeps clients and token hashes in oauth.json, its agent hosts in bridges.json and the enrollment window in enrollment.json. mcp-gateway reaches agent-bridge on each agent host (macOS, Linux, Windows) over HTTP on the LAN with that host's bearer token, and agent hosts enroll with the gateway over the LAN with the window's secret. Each agent-bridge keeps its id and gateway in state.json and the agents to restore after herdr restarts in agents.json, only changes agents under its allowed roots on request, and drives herdr through the herdr CLI; herdr runs Claude Code sessions, one per pane, each on its Claude account, with ids that name the host, such as mac/w1:p1.">
</picture>

The defence layers and trust boundaries are in [security-model.md](security-model.md).

## Layers

### Interaction layer: the Claude app

The user talks to Claude, often by voice while driving. The connector works in every
Claude app on the account, including mobile and CarPlay. Claude decides which tool to
call; nothing in this repo runs here.

What this layer imposes on the others:

- **Time.** Claude gives up on a tool call that runs too long, so tools wait for an
  agent only briefly and longer work is followed with `wait_for_agent`.
- **Speech.** Replies are read aloud, so tool results are short plain text: a status
  line, then the agent's latest output, with more only on request. Claude is told never
  to read out long code or logs.

The tools, their wait caps and voice behaviour: [tools.md](tools.md).

### Orchestration layer: mcp-gateway

An MCP server on an always-on host (the *gateway host*), reachable from the
internet only through a Cloudflare Tunnel. One gateway serves several agent hosts.

- **Sign-in.** It is its own OAuth authorization server for one user: claude.ai
  registers itself, and the user signs in with a passphrase when adding the connector
  ([mcp-gateway/oauth.md](mcp-gateway/oauth.md)).
- **Tool routing.** It keeps its agent hosts in `bridges.json`, each with its own token.
  An agent id names its host (`mac/w1:p1`; with one host set up, `w1:p1` is enough). A
  call about one agent goes to its host's agent-bridge; listing agents, a broadcast and
  finding a project for a new agent ask every host.
- **Versions.** Hosts describe themselves at `GET /info`. The gateway asks at startup,
  when a host starts and when a call needs it, and won't call a host whose API version
  it doesn't support ([upgrading.md](upgrading.md)).
- **Enrollment.** Agent hosts add themselves over the LAN during a window the gateway
  opens, or are added by hand ([enrollment.md](enrollment.md)).
- **Webhook.** A service on the LAN can register to get the arguments and reply of the
  tool calls it picks, as signed events ([mcp-gateway/webhook.md](mcp-gateway/webhook.md)).

It runs as a single process on one listener: the tunnel reaches the MCP endpoint and
sign-in over loopback, and the LAN reaches only enrollment and the webhook.

### Execution layer: agent-bridge and herdr

The machine where Claude Code runs (an *agent host*: macOS, Linux or Windows).

- **agent-bridge** is a small HTTP API on the LAN with its own bearer token. It answers
  each request with `herdr` CLI calls and the replies its hooks saved, and returns trimmed
  results ([agent-bridge/http-api.md](agent-bridge/http-api.md)).
- **herdr** owns the agents. Each agent agent-bridge starts gets its own herdr
  workspace, named after the agent, and is addressed by its herdr pane id, e.g. `w1:p1`.
  agent-bridge sees every agent of its user, including ones started by hand.
- **Limits.** agent-bridge's settings name the folders it may act in (the *allowed
  roots*). Every agent can be read; only those whose folder is under an allowed root can
  be changed. New agents start only under the allowed roots, and only while herdr runs
  fewer agents than a set number, those started by hand included.
- **Claude Code sessions** run in herdr panes. One that agent-bridge starts runs on the
  Claude account chosen for it. Setup adds agent-bridge's hooks and status line to the
  agents' Claude config and each account's, never to the default one; they save every
  turn's reply and the context use, so a reply need not be read off the screen
  ([agent-bridge/claude-config.md](agent-bridge/claude-config.md)).
- **Agent restore.** Unless turned off, agent-bridge saves the Claude agents in herdr to
  `agents.json` while it runs; when herdr's server restarts, it starts them again, idle,
  each on its account with its arguments, resuming its conversation when it can. Restore
  skips the allowed roots and the agent limit: it puts back what was running
  ([agent-bridge/agent-restore.md](agent-bridge/agent-restore.md)).

## Request flow

### A tool call

A `send_prompt` from the Claude app, end to end:

1. **claude.ai to Cloudflare.** claude.ai's servers send an MCP `tools/call` over HTTPS
   to `https://mcp.example.com/mcp` with the connector's access token as a bearer token
   ([mcp-gateway/oauth.md](mcp-gateway/oauth.md)), and Cloudflare forwards it through
   the tunnel.
2. **cloudflared to mcp-gateway.** cloudflared on the gateway host calls mcp-gateway on
   loopback, and mcp-gateway checks the request
   ([security-model.md](security-model.md)).
3. **Tool.** The tool checks its arguments, finds the host from the agent id, and asks
   that host's `GET /info` first if its recorded API version isn't one the gateway calls.
4. **mcp-gateway to agent-bridge.** An HTTP request over the LAN with that host's token,
   here `POST /agents/{id}/prompt` with how long to wait.
5. **agent-bridge to herdr.** agent-bridge checks the token and the allowed roots, and
   refuses the prompt if the agent is working or waiting for an approval. Otherwise it
   types the prompt with herdr and waits until the agent is idle, done or blocked.
   A prompt from another agent, or a broadcast, is not waited for: it is typed at once,
   or queued if the agent is busy ([tools.md](tools.md#sender)).
6. **Back.** agent-bridge answers JSON; mcp-gateway turns it into a status line and the
   agent's latest output, and returns that as the tool result. Nothing reaches the
   Claude app before the tool returns, so a wait that runs out says the agent is still working, and Claude calls
   `wait_for_agent`.

### Enrollment

All of it on the LAN; nothing goes through the tunnel. The gateway opens a window and
shows an enrollment string holding its address and the window's secret. On the agent
host, agent-bridge sends that secret with its id, name, token and address. The gateway
checks that the address answers `GET /info` as that host, then records the host in
`bridges.json`, while the host records the gateway in `state.json`
([enrollment.md](enrollment.md)).

## Where state lives

| State | Where |
|---|---|
| The connector's access and refresh tokens | claude.ai |
| Signed-in clients and hashes of their tokens | `oauth.json` on the gateway host |
| Registrations that haven't signed in yet, sign-ins in progress, authorization codes, wrong-passphrase counts | mcp-gateway's memory |
| Agent hosts, their tokens and what each last answered to `GET /info` | `bridges.json` on the gateway host |
| The gateway's id and the enrollment window | `enrollment.json` on the gateway host |
| Wrong enrollment strings and webhook keys per address | mcp-gateway's memory |
| The webhook's key hash and registration | `webhook.json` on the gateway host |
| The lock that keeps a second gateway process off the state folder | `oauth.lock` on the gateway host (not on Windows) |
| mcp-gateway's settings, such as the passphrase and the public hostname | its env file on the gateway host |
| agent-bridge's settings | its env file on the agent host |
| agent-bridge's id and the gateway it enrolled with | its `state.json` on the agent host |
| Claude agents to restore after herdr restarts | `agents.json` beside `state.json` |
| Each conversation's last turn and context use | `agent-bridge/turns/` and `agent-bridge/context/` in the agents' and each account's Claude config |
| Agents, their workspaces and output | herdr on the agent host |
| Claude logins and trusted folders | each account's Claude config on the agent host |

Because herdr owns the agents, an agent-bridge restart changes nothing; after a herdr
restart, agent-bridge starts the saved ones again from `agents.json` (see Agent restore
above).

What each file holds, where it is, and the settings: [mcp-gateway/configuration.md](mcp-gateway/configuration.md),
[agent-bridge/configuration.md](agent-bridge/configuration.md).
