# claude-remote-mcp

[![CI](https://github.com/placheckij/claude-remote-mcp/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/placheckij/claude-remote-mcp/actions/workflows/ci.yml)
[![CodeQL](https://github.com/placheckij/claude-remote-mcp/actions/workflows/github-code-scanning/codeql/badge.svg?branch=main)](https://github.com/placheckij/claude-remote-mcp/security/code-scanning)
[![mcp-gateway on PyPI](https://img.shields.io/pypi/v/claude-remote-mcp-gateway?label=mcp-gateway)](https://pypi.org/project/claude-remote-mcp-gateway/)
[![agent-bridge on PyPI](https://img.shields.io/pypi/v/claude-remote-mcp-agent-bridge?label=agent-bridge)](https://pypi.org/project/claude-remote-mcp-agent-bridge/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

Voice-driven remote orchestration for Claude Code agents. Manage and supervise AI coding agents from anywhere using natural language.

## What it does

claude-remote-mcp is a custom connector for the Claude app. Through it, Claude lists the
Claude Code agents on your agent hosts (macOS, Linux, Windows), sends them prompts and
waits for their answers, reads their output, answers their approval questions, and starts,
renames and stops them. It works in every Claude app on the account, including mobile and
CarPlay, so you can check on your agents and give them work by voice while away from the
keyboard.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
  <img src="docs/assets/architecture-light.svg" width="100%" alt="Three layers and four trust boundaries. The Claude app reaches mcp-gateway on the gateway host over MCP over HTTPS, through a Cloudflare Tunnel, with an OAuth access token; mcp-gateway keeps clients and token hashes in oauth.json, its agent hosts in bridges.json and the enrollment window in enrollment.json. mcp-gateway reaches agent-bridge on each agent host (macOS, Linux, Windows) over HTTP on the LAN with that host's bearer token, and agent hosts enroll with the gateway over the LAN with the window's secret. Each agent-bridge keeps its id and gateway in state.json and the agents to restore after herdr restarts in agents.json, only changes agents under its allowed roots on request, and drives herdr through the herdr CLI; herdr runs Claude Code sessions, one per pane, each on its Claude account, with ids that name the host, such as mac/w1:p1.">
</picture>

## What else you can do

- **Agents hand work to other agents:** Claude Code sessions get the connector's tools
  too, so one session can start an agent on another host, give it a task and read the
  result.
- **Approvals come back to the sender:** when a driven agent stops at a permission prompt,
  whoever sent the task sees the question and answers it.
- **Workers report back to their lead:** a worker's message is queued for a busy lead,
  tagged with who sent it.
- **Remote Control can stay off:** agents are driven through herdr, so sessions work where
  Remote Control isn't allowed.
- **Reach agents mid-task:** one broadcast tells every agent in a project or on a host
  something now.

All of them, and more: [use cases](docs/use-cases.md).

## How it works

- **[mcp-gateway](mcp-gateway/)** runs on an always-on gateway host: a small home server,
  a VPS or an agent host itself. It is the MCP server the Claude app connects to through a
  Cloudflare Tunnel, signs the connector in with OAuth, and forwards tool calls to the
  agent hosts. PyPI: `claude-remote-mcp-gateway`.
- **[agent-bridge](agent-bridge/)** runs on each agent host, where herdr and Claude Code
  run. It is a LAN-only HTTP API that drives the agents through herdr and brings them back
  after herdr restarts. PyPI: `claude-remote-mcp-agent-bridge`.

The layers, request flow and where state lives: [architecture](docs/architecture.md).

## What you need

- a gateway host (`mcp-gateway setup` needs Debian-based Linux with systemd) and one or
  more agent hosts with [herdr](https://github.com/herdrdev/herdr) and Claude Code;
- [uv](https://docs.astral.sh/uv/) on every host;
- a Cloudflare account (the Free plan is fine) with a domain whose DNS is on Cloudflare;
- a Claude account: every plan has custom connectors.

The gateway and an agent host can be one machine. The full list:
[getting started](docs/getting-started.md#what-you-need).

## Quick start

1. **Cloudflare:** pick a subdomain for the connector, e.g. `mcp.example.com`.
2. **Gateway host:** `uv tool install claude-remote-mcp-gateway`, then
   `mcp-gateway setup`. It prints the sign-in passphrase and an enrollment string.
3. **Each agent host:** `uv tool install claude-remote-mcp-agent-bridge`, then
   `agent-bridge setup`, and paste the enrollment string.
4. **claude.ai:** add the custom connector by its URL and sign in with the passphrase.

Every step in detail: [getting started](docs/getting-started.md).

## Documentation

- **Get started:** [getting started](docs/getting-started.md),
  [enrollment](docs/enrollment.md)
- **Use:** [use cases](docs/use-cases.md), [MCP tools](docs/tools.md)
- **Operate:** [upgrading](docs/upgrading.md),
  [troubleshooting](docs/troubleshooting.md),
  [operating mcp-gateway](docs/mcp-gateway/operations.md)
- **Understand:** [architecture](docs/architecture.md),
  [security model](docs/security-model.md)
- **Contribute:** [development](docs/development.md), [releasing](docs/releasing.md),
  [CONTRIBUTING.md](CONTRIBUTING.md)

Every page, grouped by task: [docs/README.md](docs/README.md).

## Security

Report vulnerabilities as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
