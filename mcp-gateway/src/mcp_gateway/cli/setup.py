"""`mcp-gateway setup`: installs this version as the service (deploy/setup.sh)."""

import json
import os
import re
import sys
import sysconfig
from collections.abc import Callable
from importlib.metadata import Distribution, distributions
from importlib.resources import as_file, files
from urllib.parse import unquote, urlsplit

from mcp_gateway.cli.common import Refused

PACKAGE = "claude-remote-mcp-gateway"
# What setup.sh reads from its environment, which sudo would otherwise drop.
SETUP_VARIABLES = (
    "PUBLIC_HOST",
    "TUNNEL_NAME",
    "PORT",
    "AGENT_BRIDGE_URL",
    "AGENT_BRIDGE_TOKEN",
    "MCP_GATEWAY_OAUTH_PASSPHRASE",
    "ROTATE_PASSPHRASE",
    "MCP_GATEWAY_REFRESH_TOKEN_DAYS",
)
# Named, never printed.
SECRET_VARIABLES = (
    "AGENT_BRIDGE_TOKEN",
    "MCP_GATEWAY_OAUTH_PASSPHRASE",
)


def setup(run: Callable[[list[str]], int], site_packages: list[str]) -> int:
    """Runs the shipped setup.sh as root on this version: the Python version and the exact
    packages of this environment, which it installs for the service. The service can't use
    this environment itself, which is in the user's home folder (ProtectHome=yes)."""
    if not sys.platform.startswith("linux"):
        raise Refused(
            "mcp-gateway setup is for a Debian-based Linux with systemd; elsewhere, install it by hand "
            "(see the README)."
        )
    installed = list(distributions(path=site_packages))
    if not any(dist_name(dist) == PACKAGE for dist in installed):
        raise Refused(
            f"No {PACKAGE} here to install for the service. Install it with: uv tool install {PACKAGE}"
        )
    requirements = sorted(_requirement(dist) for dist in installed)
    python = f"{sys.version_info.major}.{sys.version_info.minor}"
    # Exported for something else, e.g. PORT for a dev server, one would move the service.
    if given := [
        name if name in SECRET_VARIABLES else f"{name}={os.environ[name]}"
        for name in SETUP_VARIABLES
        if os.environ.get(name)
    ]:
        # Flushed: the script's output goes straight to the same place.
        print(f"Passing on from your environment: {', '.join(given)}", flush=True)
    with as_file(files("mcp_gateway") / "deploy" / "setup.sh") as script:
        command = ["bash", str(script), python, *requirements]
        if os.geteuid() != 0:
            command = ["sudo", f"--preserve-env={','.join(SETUP_VARIABLES)}", *command]
        return run(command)


def site_packages() -> list[str]:
    paths = sysconfig.get_paths()
    return list(dict.fromkeys((paths["purelib"], paths["platlib"])))


def dist_name(dist: Distribution) -> str:
    return re.sub(r"[-_.]+", "-", dist.metadata["Name"]).lower()


def _requirement(dist: Distribution) -> str:
    """What installs `dist` again from where it came from (PEP 610's direct_url.json)."""
    name = dist_name(dist)
    origin = dist.read_text("direct_url.json")
    if origin is None:
        return f"{name}=={dist.version}"
    origin = json.loads(origin)
    url = origin["url"]
    if origin.get("dir_info", {}).get("editable"):
        path = unquote(urlsplit(url).path)
        raise Refused(
            f"{name} is installed editable, from {path}, where the service can't read it. "
            f"Install it without --editable: uv tool install {path}"
        )
    if vcs := origin.get("vcs_info"):
        url = f"{vcs['vcs']}+{url}@{vcs['commit_id']}"
    if subdirectory := origin.get("subdirectory"):
        url += f"#subdirectory={subdirectory}"
    return f"{name} @ {url}"
