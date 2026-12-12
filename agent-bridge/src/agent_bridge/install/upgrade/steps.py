"""The upgrade's steps: stop what holds the install, replace the package, run its setup."""

import sys
from collections.abc import Callable
from typing import TYPE_CHECKING

from agent_bridge.host import BRIDGE_VERSION
from agent_bridge.infra.exit_codes import ExitCode
from agent_bridge.infra.platform import Os
from agent_bridge.install.common import Refused
from agent_bridge.install.upgrade.discover import (
    FORMULA,
    PACKAGE,
    TAP,
    UVX,
    Install,
    InstallKind,
    find_install,
    same_place,
)
from agent_bridge.install.upgrade.host import UNSUPPORTED
from agent_bridge.install.upgrade.relays import Relays
from agent_bridge.install.upgrade.versions import release

if TYPE_CHECKING:
    from agent_bridge.install.upgrade.host import System


def run(system: "System") -> int:
    try:
        return _upgrade(system)
    except Refused as error:
        print(f"error: {error}", file=sys.stderr)
        return ExitCode.FAILED


def _upgrade(system: "System") -> int:
    if system.os is None:
        raise Refused(UNSUPPORTED)
    install = find_install(system)
    windows = system.os is Os.WINDOWS
    if (
        windows
        and install.environment is not None
        and same_place(system.prefix, install.environment)
    ):
        raise Refused(
            "Windows can't replace the files of a running program, so this agent-bridge can't upgrade "
            f"itself. Run the upgrade from uvx's copy, outside the install:\n  {UVX}"
        )
    before = system.version(install.command)
    # uvx@latest runs the latest release: nothing to do, and nothing to stop. (That assumes the
    # documented @latest command: with `uvx --from ...@<version>` it would compare against that version.)
    # Not when an upgrade that stopped it was cut short before its setup: this one brings it back.
    if (
        system.in_uv_cache()
        and install.kind is InstallKind.UV
        and before == BRIDGE_VERSION
        and not (windows and system.left_stopped())
    ):
        print(f"agent-bridge is up to date ({before}).")
        return ExitCode.OK
    if install.kind is InstallKind.SOURCE:
        print(
            f"agent-bridge {before or '(version unknown)'} is installed from {install.source}; replacing it with "
            "the published package. What it was installed from is left as it is."
        )
    if not windows:
        return _replace(system, install, windows, before)
    relays = Relays(system, install)
    stopping = stopped = False
    try:
        relays.pause()
        print(
            "agent-bridge stops until setup starts it again. Agents keep running in herdr, but the gateway can't "
            "reach them meanwhile, also an agent that runs this upgrade."
        )
        stopping = True
        system.stop_bridge(install)
        stopped = True
        return _replace(system, install, windows, before, relays.resume)
    except (Refused, KeyboardInterrupt) as error:
        # Ctrl+C while stopping or during a slow uv, or a setup that can't run: stopped, and nothing else
        # says how to start it. A refused stop says itself what it left.
        if stopped or (stopping and isinstance(error, KeyboardInterrupt)):
            _how_to_start(install, gone=False)
        raise
    finally:
        relays.resume()


def _replace(
    system: "System",
    install: Install,
    windows: bool,
    before: str | None,
    ready: Callable[[], None] = lambda: None,
) -> int:
    """Upgrades the package, then runs the new setup, after `ready`."""
    if install.refresh and system.run(*install.refresh) != 0:
        print(
            "warning: brew update failed (see above); upgrading from the tap as it is",
            file=sys.stderr,
        )
    upgraded = system.run(*install.upgrade) == 0
    if not upgraded and install.kind is InstallKind.UV:
        # The plain package: a pin or other options in the receipt (--with, --python, an index) aren't
        # carried over.
        print(
            "warning: uv tool upgrade failed; reinstalling the package instead",
            file=sys.stderr,
        )
        upgraded = (
            system.run(*install.upgrade[:2], "install", "--reinstall", PACKAGE) == 0
        )
    after = system.version(install.command)
    if not upgraded:
        return _failed(system, install, windows, after, ready)
    if after is None:
        # uv says it installed it: slow to start, say, rather than gone. Setup says if it is.
        print(
            "warning: the new agent-bridge doesn't say its version; setting it up all the same",
            file=sys.stderr,
        )
    elif install.kind is not InstallKind.SOURCE and after == before:
        if system.in_uv_cache() and after != BRIDGE_VERSION:
            # Kept back, e.g. pinned (uv says so above): uvx@latest runs a newer one.
            print(
                f"agent-bridge stays at {after}; the latest is {BRIDGE_VERSION} (see above)."
            )
        else:
            print(f"agent-bridge is up to date ({after}).")
        # On Windows it was stopped, and setup starts it again.
        if not windows:
            return ExitCode.OK
    else:
        print(f"agent-bridge {before or '(version unknown)'} -> {after}")
    if (
        install.kind is InstallKind.SOURCE
        and before
        and after
        and release(after) < release(before)
    ):
        back = install.back or f"reinstall it from {install.source}"
        # Windows can't replace the files agent-bridge runs from, as here.
        stop = (
            " with agent-bridge stopped first (the README's upgrade by hand)"
            if windows
            else ""
        )
        print(
            f"warning: that is older than the {before} you had. To go back: {back}{stop}, then agent-bridge setup",
            file=sys.stderr,
        )
    ready()
    return system.run_installed(install.command, "setup")


def _failed(
    system: "System",
    install: Install,
    windows: bool,
    after: str | None,
    ready: Callable[[], None],
) -> int:
    print("error: the upgrade failed (see above).", file=sys.stderr)
    if install.kind is InstallKind.HOMEBREW:
        print(
            f"If brew refused an untrusted tap, trust it, then run the upgrade again:\n  brew trust {TAP}",
            file=sys.stderr,
        )
    if after is None:
        _how_to_start(install, gone=True, stopped=windows)
        return ExitCode.FAILED
    if windows:
        # Stopped above: the version still there is set up again rather than left off.
        print(f"Setting up agent-bridge {after} again, the version still installed.")
        ready()
        system.run_installed(install.command, "setup")
    return ExitCode.FAILED


def _how_to_start(install: Install, gone: bool, stopped: bool = True) -> None:
    """What to do when agent-bridge is gone or stopped, and the upgrade didn't start it again."""
    reinstall = (
        f"brew reinstall {FORMULA}"
        if install.kind is InstallKind.HOMEBREW
        else f"uv tool install --reinstall {PACKAGE}"
    )
    if gone:
        state = (
            "agent-bridge is gone, and stays stopped"
            if stopped
            else "agent-bridge is gone"
        )
        print(
            f"{state}. Install it again, then set it up:\n  {reinstall}\n  agent-bridge setup",
            file=sys.stderr,
        )
    else:
        print(
            "agent-bridge is stopped. Start it again with:\n  agent-bridge setup\nIf agent-bridge is gone, "
            f"install it first:\n  {reinstall}",
            file=sys.stderr,
        )
