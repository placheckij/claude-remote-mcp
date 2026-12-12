# agent-bridge

[![PyPI](https://img.shields.io/pypi/v/claude-remote-mcp-agent-bridge?label=agent-bridge)](https://pypi.org/project/claude-remote-mcp-agent-bridge/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/placheckij/claude-remote-mcp/blob/main/LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://github.com/placheckij/claude-remote-mcp/blob/main/agent-bridge/pyproject.toml)

agent-bridge runs on each agent host (macOS, Linux or Windows), where herdr and Claude Code
run. It is a LAN-only HTTP API that [mcp-gateway](https://github.com/placheckij/claude-remote-mcp/blob/main/mcp-gateway/README.md)
calls to list, prompt, start and stop agents. It drives the agents through herdr and brings
them back after herdr restarts, and it changes only agents whose folder is under its
allowed roots. It is one half of [claude-remote-mcp](https://github.com/placheckij/claude-remote-mcp/blob/main/README.md).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/placheckij/claude-remote-mcp/main/docs/assets/architecture-agent-bridge-dark.svg">
  <img src="https://raw.githubusercontent.com/placheckij/claude-remote-mcp/main/docs/assets/architecture-agent-bridge-light.svg" width="100%" alt="Three layers and four trust boundaries. The Claude app reaches mcp-gateway on the gateway host over MCP over HTTPS, through a Cloudflare Tunnel, with an OAuth access token; mcp-gateway keeps clients and token hashes in oauth.json, its agent hosts in bridges.json and the enrollment window in enrollment.json. mcp-gateway reaches agent-bridge on each agent host (macOS, Linux, Windows) over HTTP on the LAN with that host's bearer token, and agent hosts enroll with the gateway over the LAN with the window's secret. Each agent-bridge keeps its id and gateway in state.json and the agents to restore after herdr restarts in agents.json, only changes agents under its allowed roots on request, and drives herdr through the herdr CLI; herdr runs Claude Code sessions, one per pane, each on its Claude account, with ids that name the host, such as mac/w1:p1. Highlighted: the agent hosts and agent-bridge, this package.">
</picture>

## Requirements

- macOS, Linux or Windows, with [herdr](https://github.com/herdrdev/herdr) and Claude Code
  installed and logged in for your user;
- [uv](https://docs.astral.sh/uv/), which installs Python 3.11+ if needed;
- a fixed LAN address that the gateway host can reach on one TCP port (default 8765).

Tested versions and the rest:
[before you start](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/agent-bridge/install.md#before-you-start).

## Install

First run `sudo mcp-gateway enroll` on the gateway host for an enrollment string
([enrollment](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/enrollment.md)).
Then, on the agent host, as the user that runs herdr (not with `sudo`):

```sh
brew trust placheckij/tap                        # macOS with Homebrew,
brew install placheckij/tap/agent-bridge         # or:
uv tool install claude-remote-mcp-agent-bridge   # any OS
agent-bridge setup
```

On macOS, install it one way only. Setup installs the service, writes its settings and
enrolls the host: [install](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/agent-bridge/install.md).

## Your platform

- **macOS:** launchd launch agents, [macOS](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/agent-bridge/macos.md)
- **Linux:** a systemd user unit, [Linux](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/agent-bridge/linux.md)
- **Windows:** Task Scheduler tasks, [Windows](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/agent-bridge/windows.md)

## Commands

Every command and its exit codes: [command line](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/agent-bridge/configuration.md#command-line).

## Documentation

- **Install:** [install](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/agent-bridge/install.md),
  [enrollment](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/enrollment.md)
- **Operate:** [agent restore](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/agent-bridge/agent-restore.md),
  [upgrading](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/upgrading.md#agent-hosts),
  [troubleshooting](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/troubleshooting.md#agent-hosts)
- **Reference:** [configuration](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/agent-bridge/configuration.md),
  [Claude configs](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/agent-bridge/claude-config.md)
- **Integrate:** [HTTP API](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/agent-bridge/http-api.md)
- **Understand:** [architecture](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/architecture.md),
  [security model](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/security-model.md)
- **Contribute:** [development](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/development.md)

Every page, grouped by task: [docs/README.md](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/README.md).

## Development

From the repository root:

```sh
uv run --frozen --package claude-remote-mcp-agent-bridge pytest agent-bridge
```

The other checks and how to run agent-bridge from a checkout:
[development](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/development.md).

## Security

Report vulnerabilities as described in [SECURITY.md](https://github.com/placheckij/claude-remote-mcp/blob/main/SECURITY.md).

## License

[MIT](https://github.com/placheckij/claude-remote-mcp/blob/main/LICENSE)
