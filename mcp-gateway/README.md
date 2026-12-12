# mcp-gateway

[![PyPI](https://img.shields.io/pypi/v/claude-remote-mcp-gateway?label=mcp-gateway)](https://pypi.org/project/claude-remote-mcp-gateway/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/placheckij/claude-remote-mcp/blob/main/LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://github.com/placheckij/claude-remote-mcp/blob/main/mcp-gateway/pyproject.toml)

The MCP server the Claude app connects to. It runs on an always-on gateway host behind a
Cloudflare Tunnel, signs the custom connector in with OAuth, and forwards each tool call
over the LAN to [agent-bridge](https://github.com/placheckij/claude-remote-mcp/blob/main/agent-bridge/README.md)
on your agent hosts. It is one half of
[claude-remote-mcp](https://github.com/placheckij/claude-remote-mcp/blob/main/README.md).

## What you need

- an always-on gateway host; `mcp-gateway setup` needs a Debian-based Linux with systemd,
  elsewhere [install by hand](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/mcp-gateway/install-by-hand.md);
- [uv](https://docs.astral.sh/uv/);
- a Cloudflare account with a domain whose DNS is on Cloudflare (the Free plan is fine);
- a Claude account: every plan has custom connectors.

Tested systems and the full list:
[before you start](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/mcp-gateway/install.md#before-you-start).

## Install

```sh
uv tool install claude-remote-mcp-gateway
PUBLIC_HOST=mcp.example.com mcp-gateway setup
```

Setup installs the service and the Cloudflare Tunnel, checks them, and prints the
connector settings, the sign-in passphrase and an enrollment string for the agent hosts.
Every step: [installing mcp-gateway](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/mcp-gateway/install.md);
end to end, with the agent hosts and the connector:
[getting started](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/getting-started.md).

## Commands

Every command and its exit codes: [command line](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/mcp-gateway/configuration.md#command-line).

## Documentation

- **Install:** [installing mcp-gateway](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/mcp-gateway/install.md),
  [by hand](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/mcp-gateway/install-by-hand.md),
  [enrollment](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/enrollment.md)
- **Use:** [MCP tools](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/tools.md)
- **Operate:** [operating mcp-gateway](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/mcp-gateway/operations.md),
  [upgrading](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/upgrading.md),
  [troubleshooting](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/troubleshooting.md)
- **Reference:** [configuration](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/mcp-gateway/configuration.md)
- **Integrate:** [OAuth](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/mcp-gateway/oauth.md),
  [webhook](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/mcp-gateway/webhook.md)
- **Understand:** [architecture](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/architecture.md),
  [security model](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/security-model.md)
- **Contribute:** [development](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/development.md),
  [releasing](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/releasing.md)

Every page, grouped by task:
[docs/README.md](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/README.md).

## Development

From the repository root:

```sh
uv run --frozen --package claude-remote-mcp-gateway pytest mcp-gateway
```

All checks and running it locally:
[development](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/development.md).

## Security

Report vulnerabilities as described in
[SECURITY.md](https://github.com/placheckij/claude-remote-mcp/blob/main/SECURITY.md).

## License

[MIT](https://github.com/placheckij/claude-remote-mcp/blob/main/LICENSE)
