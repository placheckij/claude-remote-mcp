"""What setup, uninstall and upgrade do differently on each OS: one `Platform` per OS
(macos.MacPlatform, linux.LinuxPlatform, windows.WindowsPlatform), chosen once by
`current_platform()`. The sequences they share are flow's, which take the platform."""

from collections.abc import Iterable
from pathlib import Path
from typing import Literal, Protocol, TypeVar, runtime_checkable

from agent_bridge.infra.platform import Os, current
from agent_bridge.install.common import Read
from agent_bridge.install.flow import model

Command = Literal["setup", "uninstall"]

# The host an OS's setup asks: each platform's own kind of flow.System.
SystemT = TypeVar("SystemT", bound=model.System)


@runtime_checkable
class Platform(Protocol[SystemT]):
    """What setup, uninstall and upgrade do differently on one OS."""

    os: Os
    # flow.Options on every OS.
    Options: type[model.Options]

    # The real host: its module's system(), which tests replace. Its `files` are where setup
    # installed agent-bridge's, e.g. the env file that names the agents' Claude configs.
    def system(self) -> SystemT: ...
    # Why `command` is refused on this host, before any question; None when it isn't.
    def guard(self, system: SystemT, command: Command) -> str | None: ...
    def service(self, system: SystemT, read: Read) -> model.Service: ...
    # flow.run_setup and flow.run_uninstall, with this platform.
    def setup(self, options: model.Options, system: SystemT, read: Read) -> int: ...
    def uninstall(self, system: SystemT) -> int: ...

    # The upgrade's hooks, each asked only where the upgrade needs it (macOS, or Windows).
    # How agent-bridge is installed on macOS: "Homebrew", "uv" or "pipx", any of them or none.
    def installs(self) -> list[str]: ...
    def homebrew_command(self) -> str | None: ...
    # An earlier upgrade or setup stopped the service and left it so.
    def left_stopped(self) -> bool: ...
    # Stops the service, and makes sure nothing else runs from the install.
    def stop_for_upgrade(
        self, environment: Path | None, programs: Iterable[str]
    ) -> None: ...
    # The status line relays and agent-bridge-hook programs running from the install, "name
    # (PID n)" each.
    def relays(
        self, environment: Path | None, programs: Iterable[str]
    ) -> list[str]: ...


def current_platform() -> Platform | None:
    """This OS's platform: macOS, Linux or Windows; None elsewhere. Imports that OS's module
    only."""
    found = current()
    if found is Os.MACOS:
        from agent_bridge.install.macos import MacPlatform

        return MacPlatform()
    if found is Os.LINUX:
        from agent_bridge.install.linux import LinuxPlatform

        return LinuxPlatform()
    if found is Os.WINDOWS:
        from agent_bridge.install.windows import WindowsPlatform

        return WindowsPlatform()
    return None
