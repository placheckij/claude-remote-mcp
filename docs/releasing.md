# Releasing

Each package has its own version, tag and release workflow:

| Package | Tag | Workflow |
|---|---|---|
| `claude-remote-mcp-gateway` | `mcp-gateway-vX.Y.Z` | [release-mcp-gateway.yml](../.github/workflows/release-mcp-gateway.yml) |
| `claude-remote-mcp-agent-bridge` | `agent-bridge-vX.Y.Z` | [release.yml](../.github/workflows/release.yml) |

## Version policy

The two packages share a major version. When a change breaks the MCP tools, or how a
gateway and an agent-bridge work together, bump both majors and release both.

## Release a package

1. Set the version, e.g. `uv version --package claude-remote-mcp-agent-bridge 0.3.0`, and
   merge that to main.
2. Tag that commit on main and push the tag:
   `git tag agent-bridge-v0.3.0 && git push origin agent-bridge-v0.3.0`.
3. The workflow runs CI and `pip-audit` on `uv.lock` (a known vulnerability stops the
   release), checks that the tag is the package's version, builds it, and waits
   for approval in the `pypi` environment. Approve it in the run; it then publishes to PyPI
   through Trusted Publishing and creates the GitHub Release.

## Homebrew tap

For agent-bridge, the release workflow then updates the formula in
[placheckij/homebrew-tap](https://github.com/placheckij/homebrew-tap) from
[.github/homebrew/agent-bridge.rb](../.github/homebrew/agent-bridge.rb), after
installing, testing and auditing it on macOS.
