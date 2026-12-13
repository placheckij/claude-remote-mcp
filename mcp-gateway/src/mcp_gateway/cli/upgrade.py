"""`mcp-gateway upgrade`: upgrades the uv tool install to the latest release, then runs the new
version's setup, which installs it for the service. An install from git, a checkout or a wheel
is moved to the published package; what it came from is left alone.

An mcp-gateway too old to have `upgrade` runs it from uvx's copy of the latest release:

    uvx --from claude-remote-mcp-gateway@latest mcp-gateway upgrade
"""

import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from importlib.metadata import Distribution, distributions
from pathlib import Path
from urllib.parse import unquote, urlsplit

from mcp_gateway.cli.common import Refused
from mcp_gateway.cli.setup import PACKAGE, dist_name, requirement

# Where setup.sh installs the service.
SERVICE_VENV = Path("/opt/mcp-gateway/venv")


def upgrade(
    run: Callable[[list[str]], int],
    capture: Callable[[list[str]], str | None],
    uv: str | None,
) -> int:
    if not sys.platform.startswith("linux"):
        raise Refused(
            "mcp-gateway upgrade is for a Debian-based Linux with systemd, where setup installs the service."
        )
    if os.geteuid() == 0:
        raise Refused(
            "Run upgrade as yourself, without sudo: it upgrades the mcp-gateway uv tool installed for you, "
            "and its setup asks for sudo."
        )
    if uv is None:
        raise Refused(
            "Can't find uv, which mcp-gateway is installed with: put it on the PATH, then run the upgrade again."
        )
    tools = capture([uv, "tool", "dir"])
    programs = capture([uv, "tool", "dir", "--bin"])
    if tools is None or programs is None:
        raise Refused("uv tool dir failed (see above).")
    environment = Path(tools) / PACKAGE
    installed = _installed(environment)
    if installed is None:
        raise Refused(
            f"mcp-gateway isn't installed with uv tool here: install it (uv tool install {PACKAGE}), "
            "then run mcp-gateway setup."
        )
    reinstall = [uv, "tool", "install", "--reinstall", PACKAGE]
    # Read now: uv replaces the dist-info folder.
    before, source = installed.version, _source(installed)
    back = _back(installed) if source else ""
    if source:
        print(
            f"mcp-gateway {before} is installed from {source}; replacing it with the published "
            "package. What it was installed from is left as it is.",
            flush=True,
        )
        upgraded = run(reinstall) == 0
    else:
        upgraded = run([uv, "tool", "upgrade", PACKAGE]) == 0
        if not upgraded:
            # The plain package: a pin or other options uv kept for the tool aren't carried over.
            print(
                "warning: uv tool upgrade failed; reinstalling the package instead",
                file=sys.stderr,
                flush=True,
            )
            upgraded = run(reinstall) == 0
    after = _installed(environment)
    if not upgraded:
        kept = (
            f"mcp-gateway {after.version} is still installed"
            if after
            else f"Install it again: uv tool install --reinstall {PACKAGE}"
        )
        raise Refused(
            f"The upgrade failed (see above); the service runs what it ran before. {kept}."
        )
    if after is None:
        raise Refused(
            f"uv says it installed {PACKAGE}, but it isn't in {environment}. Check with uv tool list, "
            "then run mcp-gateway setup."
        )
    if not source and after.version == before:
        print(f"mcp-gateway is up to date ({after.version}).", flush=True)
        if _packages(_site(environment)) == _packages(_site(SERVICE_VENV)):
            return 0
        print("The service runs other packages; setting it up on these.", flush=True)
    else:
        print(f"mcp-gateway {before} -> {after.version}", flush=True)
    if source and _release(after.version) < _release(before):
        print(
            f"warning: that is older than the {before} you had. To go back: {back}, "
            "then mcp-gateway setup",
            file=sys.stderr,
            flush=True,
        )
    return run([str(Path(programs) / "mcp-gateway"), "setup"])


def capture(command: list[str]) -> str | None:
    """The command's output, or None when it fails; its errors go to the terminal."""
    try:
        done = subprocess.run(command, stdout=subprocess.PIPE, text=True, check=False)
    except OSError:
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _site(environment: Path) -> list[str]:
    return sorted(str(path) for path in environment.glob("lib/python*/site-packages"))


def _installed(environment: Path) -> Distribution | None:
    return next(
        (
            dist
            for dist in distributions(path=_site(environment))
            if dist_name(dist) == PACKAGE
        ),
        None,
    )


def _packages(site: list[str]) -> list[str] | None:
    """What setup would install for the service from these packages; None if it can't."""
    try:
        return sorted(requirement(dist) for dist in distributions(path=site)) or None
    except Refused:
        return None


def _origin(dist: Distribution) -> dict | None:
    text = dist.read_text("direct_url.json")
    return json.loads(text) if text else None


def _source(dist: Distribution) -> str | None:
    """Where `dist` was installed from when not from the package index (PEP 610)."""
    origin = _origin(dist)
    if origin is None:
        return None
    url = origin["url"]
    if url.startswith("file:"):
        return unquote(urlsplit(url).path)
    if vcs := origin.get("vcs_info"):
        return f"{url}@{vcs['commit_id']}"
    return url


def _back(dist: Distribution) -> str:
    """What installs `dist` again from where it came from."""
    origin = _origin(dist) or {}
    if origin.get("dir_info", {}).get("editable"):
        path = unquote(urlsplit(origin["url"]).path)
        return f"uv tool install --reinstall --editable {shlex.quote(path)}"
    return f"uv tool install --reinstall {shlex.quote(requirement(dist))}"


def _release(version: str) -> tuple[int, ...]:
    """A version's release numbers, e.g. (0, 4, 0) for 0.4.0.dev0."""
    match = re.match(r"\d+(?:\.\d+)*", version)
    return tuple(int(part) for part in match.group().split(".")) if match else ()
