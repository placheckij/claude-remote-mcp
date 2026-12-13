# Releasing

How the maintainer releases the two packages. Contributors don't change versions; see
[CONTRIBUTING.md](../CONTRIBUTING.md).

## Version policy

Each package has its own version in its `pyproject.toml`, its own tag and its own release
workflow:

| Package | Tag | Workflow |
|---|---|---|
| `claude-remote-mcp-gateway` | `mcp-gateway-vX.Y.Z` | [release-mcp-gateway.yml](../.github/workflows/release-mcp-gateway.yml) |
| `claude-remote-mcp-agent-bridge` | `agent-bridge-vX.Y.Z` | [release.yml](../.github/workflows/release.yml) |

The two packages share a major version. When a change breaks the MCP tools, or how a
gateway and an agent-bridge work together, bump both majors and release both. Otherwise
release each one on its own. How mixed versions work together and in which order to
upgrade: [upgrading.md](upgrading.md).

Releases are cut from `main`; there are no release branches. Only the latest release of
each package is supported ([SECURITY.md](../SECURITY.md)).

## Release steps

1. Set the version and merge that to `main`:

   ```sh
   uv version --package claude-remote-mcp-agent-bridge 1.2.0
   ```

2. Tag that commit on `main` and push the tag:

   ```sh
   git tag agent-bridge-v1.2.0
   git push origin agent-bridge-v1.2.0
   ```

3. Approve the run in the `pypi` environment when it waits (see below).
4. Add version-specific notes (anything a user must do when upgrading) as an
   "Upgrade notes" section to the GitHub Release the workflow created. The docs describe
   the current version only.

For mcp-gateway, the same with `claude-remote-mcp-gateway` and `mcp-gateway-vX.Y.Z`.

## What the workflow does

Both workflows run on a pushed tag and share these jobs:

1. **tests**: the CI workflow for that component.
2. **audit**: `pip-audit` on the versions `uv.lock` pins; a known vulnerability stops the
   release.
3. **build**: checks that the tag is the version in the package's `pyproject.toml`, builds
   the wheel and sdist, and checks that the built wheel's `--version` prints that version.
4. **publish**: waits for approval in the `pypi` environment, then publishes to PyPI.
5. **github-release**: creates the GitHub Release for the tag, with generated notes and
   the wheel and sdist attached.

agent-bridge's workflow also updates the Homebrew tap (below).

## PyPI

Publishing uses Trusted Publishing: PyPI trusts the workflow file and the `pypi`
environment, so no token is stored. Renaming a release workflow file or the environment
breaks publishing until the trusted publisher on pypi.org is changed to match.

| Package | PyPI page |
|---|---|
| `claude-remote-mcp-gateway` | [pypi.org/project/claude-remote-mcp-gateway](https://pypi.org/project/claude-remote-mcp-gateway/) |
| `claude-remote-mcp-agent-bridge` | [pypi.org/project/claude-remote-mcp-agent-bridge](https://pypi.org/project/claude-remote-mcp-agent-bridge/) |

## Homebrew tap

agent-bridge is also served on macOS as `placheckij/tap/agent-bridge` from
[placheckij/homebrew-tap](https://github.com/placheckij/homebrew-tap). The formula's source
is [.github/homebrew/agent-bridge.rb](../.github/homebrew/agent-bridge.rb). After
publishing, the release workflow calls [homebrew.yml](../.github/workflows/homebrew.yml):

1. **homebrew-formula** (macOS 15 arm64 runner, no secrets): points the formula's `url` and
   `sha256` at that version's sdist on PyPI, adds the Python dependencies as resources,
   audits it (`brew audit --strict`), builds and tests it, then bottles it and adds the
   `bottle` block, and installs and tests that bottle. The bottle is arm64 only, and pours
   on macOS 15 and newer; other Macs build from source.
2. **homebrew-tap**: attaches the bottle to the version's GitHub Release, then pushes the
   formula to the tap with a deploy key that can write to that repository only (secret
   `HOMEBREW_TAP_DEPLOY_KEY` in the `homebrew-tap` environment). If the tap already has that
   formula, nothing is pushed.

If these jobs fail after the package is on PyPI, fix the formula on `main`, then run the
workflow by hand with the published version; it uses the formula from the branch it runs on.
If the tap already serves that version, the bottle is a rebuild (`.bottle.1.tar.gz`), which
`brew upgrade` installs; if it doesn't, the new bottle replaces the one on the release. To build and test without publishing, add
`-f publish=false`; that run needs no environment change.
The `homebrew-tap` environment deploys only from `agent-bridge-v*` tags, so allow `main` for
the run and remove it afterwards:

```sh
gh api -X POST repos/placheckij/claude-remote-mcp/environments/homebrew-tap/deployment-branch-policies \
  -f name=main -f type=branch --jq .id
gh workflow run homebrew.yml --ref main -f version=1.2.0
# once the run has pushed the formula, with the id printed above:
gh api -X DELETE repos/placheckij/claude-remote-mcp/environments/homebrew-tap/deployment-branch-policies/<id>
```

mcp-gateway has no Homebrew formula.
