# Development

How to set up a checkout, run the checks CI runs, and change dependencies. Who may open
pull requests and what they need is in [CONTRIBUTING.md](../CONTRIBUTING.md); releases
are in [releasing.md](releasing.md).

<!-- toc -->
**Contents**

- [Workspace](#workspace)
- [Checks](#checks)
- [How the tests work](#how-the-tests-work)
  - [Surface snapshots](#surface-snapshots)
- [Running locally](#running-locally)
- [CI](#ci)
  - [Scope](#scope)
  - [Other workflows](#other-workflows)
- [Dependencies and the lock](#dependencies-and-the-lock)
<!-- /toc -->

## Workspace

The repository is a [uv](https://docs.astral.sh/uv/) workspace with two packages, each
with its own `pyproject.toml`, version and tests:

| Folder | Package | Import name |
|---|---|---|
| `agent-bridge/` | `claude-remote-mcp-agent-bridge` | `agent_bridge` |
| `mcp-gateway/` | `claude-remote-mcp-gateway` | `mcp_gateway` |

The root `pyproject.toml` is not a package: it depends on both members, holds the shared
dev group and the one configuration for ruff, mypy and root pytest runs. `tests/` holds
the root tests, which run both packages together. Python 3.11 or newer.

```sh
uv sync --all-packages --frozen
uv run --frozen pre-commit install   # once: lint on commit, mypy and the tests on push
git config blame.ignoreRevsFile .git-blame-ignore-revs   # once: blame skips the reformat
```

## Checks

Run from the repository root:

```sh
uv run --frozen --exact pytest                       # both packages and tests/, as CI's root step
uv run --frozen --package claude-remote-mcp-agent-bridge pytest agent-bridge
uv run --frozen --package claude-remote-mcp-gateway pytest mcp-gateway
uv run --frozen ruff check                           # lint; --fix sorts imports
uv run --frozen ruff format                          # format
uv run --frozen mypy --platform linux                # type-check both packages
uv run --frozen mypy --platform win32 agent-bridge/src   # the agent-bridge for Windows
shellcheck mcp-gateway/src/mcp_gateway/deploy/setup.sh
uv run --frozen --only-group dev pre-commit run --all-files   # every commit hook, as CI's lint job
```

`--exact` matters for the root run: it removes what the members' dev groups installed, so
the root dev group alone has to cover the tests, as in CI. A root run uses
`--import-mode=importlib`; both members have test modules with the same names, and the
helper modules the tests import (`fakes.py`, `fake_bridge.py`, `oauth_seed.py` and
others) must keep names that don't clash across the two test folders.

The commit hooks in `.pre-commit-config.yaml` are the only definition of the lint checks:
ruff (check and format), shellcheck, actionlint (on the workflows), file hygiene, gitleaks,
`uv lock --check`, and a check that no code imports a private name (`_name`) from another first-party module. The
push stage adds mypy for both platforms and the full test run.

## How the tests work

Tests never touch real agents, a real herdr, the real Claude config or the network.

- **agent-bridge**: `tests/fakes.py` replaces the herdr CLI with a runner that answers by
  the command's leading arguments, and the roster's clock with one the test moves.
  `tests/screens/` holds captured Claude Code screens (permission prompts, pickers) per
  platform that the screen parsing is tested on. Negative cases (starts outside the
  allowed roots, in missing folders, at the agent limit, trust on the default config)
  check that nothing was left behind.
- **mcp-gateway**: tests drive the real MCP app over JSON-RPC with one fake agent-bridge
  per host behind `httpx.MockTransport` (`tests/fake_bridge.py`). `tests/oauth_seed.py`
  signs a connector in without the sign-in flow; `test_identity.py` goes through the whole
  sign-in as claude.ai does. `tests/flaky_disk.py` fails chosen disk writes. Async tests
  run under a time limit (`tests/hang_limit.py`), so a hung test fails at the line it
  waits on; a hung sync test dumps every thread's traceback after 120 seconds.
- **Root**: `tests/test_enrollment_e2e.py` runs one gateway and two agent-bridges as real
  servers on loopback, with a fake herdr, and enrolls the bridges with the commands the
  setups run. `tests/test_docs.py` checks the public Markdown pages: every link into the
  repository names a file that exists and, in a page, a heading it has; a page over 200
  lines needs a table of contents block, and a failure prints the block to paste.
  `tests/test_ci_scope.py` covers CI's path rules.

### Surface snapshots

Each package compares what callers see with `tests/snapshots/surface.json`: for
agent-bridge, its HTTP API (OpenAPI document and error statuses) and every CLI command,
option and help text; for mcp-gateway, the server instructions and the tools' names,
schemas, descriptions and annotations. A change there fails the test until accepted:

```sh
AGENT_BRIDGE_UPDATE_SNAPSHOT=1 uv run --frozen --package claude-remote-mcp-agent-bridge pytest agent-bridge/tests/test_surface.py
MCP_GATEWAY_UPDATE_SNAPSHOT=1 uv run --frozen --package claude-remote-mcp-gateway pytest mcp-gateway/tests/test_surface.py
```

Then commit the updated `surface.json`.

## Running locally

agent-bridge from a checkout reads the same settings as an installed one
([configuration](agent-bridge/configuration.md)):

```sh
uv run --package claude-remote-mcp-agent-bridge agent-bridge serve
```

The gateway against an agent-bridge on this machine (port 8765 is agent-bridge's default;
`bridges add` asks for its token):

```sh
uv run --package claude-remote-mcp-gateway mcp-gateway --state-dir /tmp/mcp-gateway-state bridges add http://127.0.0.1:8765
MCP_GATEWAY_OAUTH_PASSPHRASE='<16+ characters>' MCP_GATEWAY_STATE_DIR=/tmp/mcp-gateway-state \
MCP_GATEWAY_PUBLIC_HOST=mcp-dev.example.com \
  uv run --package claude-remote-mcp-gateway uvicorn mcp_gateway.server:main --factory --host 127.0.0.1 --port 8766
```

`/mcp` takes only access tokens from the [sign-in](mcp-gateway/oauth.md), which claude.ai
reaches over HTTPS at `MCP_GATEWAY_PUBLIC_HOST`. To call it from claude.ai, route a
Cloudflare Tunnel hostname to port 8766 ([by hand](mcp-gateway/install-by-hand.md)), use
that hostname as `MCP_GATEWAY_PUBLIC_HOST`, and add the connector with its URL.

## CI

`.github/workflows/ci.yml` runs on pull requests and pushes to `main`, and before each
release:

| Job | Runs |
|---|---|
| `tests` | Ubuntu and macOS, Python 3.11 and 3.13: each package's tests with its coverage threshold (agent-bridge 94 %, mcp-gateway 98 %), then the root step |
| `agent-bridge tests` | Windows, Python 3.11 and 3.13: the agent-bridge's tests |
| `lint` | Every commit-stage hook on every file |
| `mypy` | mypy for Linux, and for Windows on `agent-bridge/src` |

Coverage goes to the run's summary only. Each job has a time limit, so a hung test fails
the job.

### Scope

`.github/scripts/ci_scope.py` decides from the changed paths which test steps run; the
jobs always run, so the required checks report either way.

- A change under `agent-bridge/` or `mcp-gateway/` runs that package's tests.
- Any change runs the root step: `tests/` plus the test folders of the packages that ran.
  The docs' link check follows links to any file, so any change can break one.
- `uv.lock`, the root `pyproject.toml`, `.gitattributes`, `ci.yml` and `.github/scripts/`
  run everything, as does a new branch or a force push.
- A release runs the released package's tests and the root step on every folder.

### Other workflows

- **Mixed versions** (`.github/workflows/compat.yml`): on pull requests that change
  `agent-bridge/src/`, `mcp-gateway/src/` or the check itself, runs this branch's gateway
  against the last agent-bridge release and this branch's agent-bridge against the last
  gateway release, with a stand-in herdr. It isn't a required check, so read its result.
  Locally, with a synced checkout of each release:

  ```sh
  python3 .github/compat/check.py --new . --old-gateway ../old-gateway --old-bridge ../old-bridge
  ```

  Why the versions must mix is in [upgrading.md](upgrading.md).
- **Audit** (`.github/workflows/audit.yml`): `pip-audit` on every version `uv.lock` pins,
  Windows-only ones included. Runs on pull requests that change the lock, weekly, and
  before each release; it fails on a known vulnerability.

## Dependencies and the lock

- A runtime dependency goes in its package's `pyproject.toml`.
- A test dependency goes in the package's dev group and in the root dev group too: the
  root run installs the root group alone.
- After any change, run `uv lock` and commit `uv.lock`. CI and the hooks install with
  `--frozen` and check the lock with `uv lock --check`.
- ruff is pinned to one exact version, the same in all three dev groups.
- Don't change the packages' versions; see [releasing.md](releasing.md).
