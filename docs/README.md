# Documentation

claude-remote-mcp lets you control Claude Code agents on your agent hosts from the
Claude app, by voice too. It has two components: **mcp-gateway**, the MCP server
the Claude app connects to, and **agent-bridge**, which runs on each agent host and
drives its agents through herdr. These pages are grouped by what you want to do.

## Get started

- [Getting started](getting-started.md): set up end to end, from a Cloudflare domain
  and the gateway to your first agent host, the Claude connector and hands-free use.
- [Installing mcp-gateway](mcp-gateway/install.md): what `mcp-gateway setup` does and
  creates.
- [Installing mcp-gateway by hand](mcp-gateway/install-by-hand.md): manual install,
  service manager, Cloudflare Tunnel or another reverse proxy, adding the agent hosts.
- [Installing agent-bridge](agent-bridge/install.md): what `agent-bridge setup` asks
  and does, its flags, upgrade and uninstall.
- [Enrollment](enrollment.md): join agent hosts to the gateway, name, rename and
  remove them.

## Use

- [Use cases](use-cases.md): what the connector makes possible beyond voice control, from
  agents handing work to each other to restarting a host without losing its agents.
- [MCP tools](tools.md): every tool the Claude app can call, with its parameters,
  limits, replies and voice behaviour.

## Operate

- [Operating mcp-gateway](mcp-gateway/operations.md): status, logs, restart, rotating
  the passphrase, signing connectors out, changing the hostname, uninstall.
- agent-bridge on [macOS](agent-bridge/macos.md), [Linux](agent-bridge/linux.md) and
  [Windows](agent-bridge/windows.md): the service, its paths, installing by hand and
  keeping the host available.
- [Agent restore](agent-bridge/agent-restore.md): which agents come back after a herdr
  restart.
- [Upgrading](upgrading.md): upgrade order, compatibility and the commands for each
  component.
- [Troubleshooting](troubleshooting.md): symptom, cause and fix, and where the logs
  are.

## Reference

- [mcp-gateway configuration](mcp-gateway/configuration.md): `MCP_GATEWAY_*`
  variables, state files and the CLI.
- [agent-bridge configuration](agent-bridge/configuration.md): `AGENT_BRIDGE_*`
  variables, file locations and the CLI with its exit codes.
- [Claude configuration](agent-bridge/claude-config.md): Claude accounts, folder trust
  and what setup installs in Claude configs.

## Integrate

- [HTTP API](agent-bridge/http-api.md): agent-bridge routes, limits and errors, and how
  it reads an agent's output, questions and approvals.
- [OAuth](mcp-gateway/oauth.md): the connector sign-in flow, token lifetimes, storage
  and revocation.
- [Webhook](mcp-gateway/webhook.md): a LAN service that receives an event for each
  call of chosen MCP tools: registration, event shapes, signatures and delivery.

## Understand

- [Architecture](architecture.md): the layers, how a request travels through them and
  where state lives.
- [Security model](security-model.md): the defence layers and trust boundaries.

## Contribute

- [Development](development.md): workspace setup, test, lint and type-check commands,
  test fakes, CI scope and dependency rules.
- [Releasing](releasing.md): version policy, tags, release workflows, PyPI and the
  Homebrew tap.
- [Contributing](../CONTRIBUTING.md) and [security reports](../SECURITY.md).
