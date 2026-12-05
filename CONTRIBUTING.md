# Contributing

Thanks for your interest. This project lets a remote caller drive Claude Code agents on
someone's computer, so changes are reviewed closely and pull requests are **by
invitation**: only the people listed below can open them.

## Everyone

- **Found a bug or have an idea?** Open an issue. Describe what you did, what happened
  and what you expected; for a change, what problem it solves.
- **Found a security problem?** Don't open an issue; follow [SECURITY.md](SECURITY.md).
- **Want to contribute code?** Open an issue describing the change first. If it fits,
  you may be invited as a collaborator.

## Invited contributors

- Work on a branch and open a pull request against `main`. Keep each one to one change.
- Every pull request needs the maintainer's approval, resolved review conversations and
  passing CI (tests on Linux and macOS, plus agent-bridge's on Windows, each on Python
  3.11 and 3.13; `mypy` for Linux, and for Windows on agent-bridge; the commit hooks of
  `.pre-commit-config.yaml`: ruff, formatting, shellcheck, file hygiene, gitleaks and
  `uv lock --check`). New commits after an approval need a new one.
- Pull requests that touch `agent-bridge/src/`, the gateway's modules that talk to it or
  the check itself (the paths in `.github/workflows/compat.yml`) also run the mixed-versions check in `.github/compat/` against the last releases
  (`.github/compat/check.py` says how to run it locally). GitHub doesn't require it, as
  it runs only for those paths, so check its result yourself.
- CI runs a package's tests, with that package's own coverage threshold, only when a pull
  request or a push to `main` changes files under it; `tests/` and the READMEs outside the
  packages run only the root tests, and `uv.lock`, the root `pyproject.toml`,
  `.gitattributes`, `.github/workflows/ci.yml` and `.github/scripts/` run everything
  (`.github/scripts/ci_scope.py`). The required checks report either way.
- Add or update tests with the change: a bug fix comes with a test that fails without it.
  A new dependency goes in the right `pyproject.toml`, with the updated `uv.lock`
  committed (`uv lock`): CI installs with `--frozen`. A pull request that changes `uv.lock`
  also runs `pip-audit` on it (`.github/workflows/audit.yml`), which fails on a known
  vulnerability. A test dependency goes in the package's dev group and in the root dev
  group too: CI runs the root tests with
  `uv run --frozen --exact pytest`, which installs the root group alone; run that locally
  to check.
- Set up and run the tests as in the README's [Development](README.md#development)
  section, and install the hooks (`uv run --frozen pre-commit install`): they run CI's
  lint checks on each commit and mypy and the tests before each push.
- Don't change the packages' versions: the maintainer releases each package by tagging
  `main` (see [Releasing](README.md#releasing)).
- Tool output is read aloud to someone who may be driving: keep replies short and
  speakable, and refusals plain enough to act on.
- Never commit tokens, personal paths, LAN addresses or real project names; examples use
  `/Users/me`, `192.168.1.20`, `mcp.example.com` and the project `webapp`.

By contributing you agree that your contribution is licensed under the
[MIT License](LICENSE), like the rest of the project.

## Approved contributors

People who can open pull requests. They are also the repository's collaborators; to
add someone, invite them under Settings → Collaborators and add them here.

| GitHub | Role |
|---|---|
| [@placheckij](https://github.com/placheckij) | maintainer |

<!-- Throwaway: checks #304 CI path filters. -->
