"""The lasting environment, in Windows' registry."""

import contextlib
import sys

from agent_bridge.infra.process import is_bridge_setting


class _Registry:
    def lasting_settings(self) -> dict[str, list[str]]:
        """AGENT_BRIDGE_* in your lasting environment and the machine's, by scope: the task
        gets them, and they win over the env file."""
        found: dict[str, list[str]] = {}
        if sys.platform != "win32":
            return found
        import winreg

        keys = {
            "user": (winreg.HKEY_CURRENT_USER, r"Environment"),
            "machine": (
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
            ),
        }
        for scope, (root, path) in keys.items():
            names = []
            with contextlib.suppress(OSError), winreg.OpenKey(root, path) as key:
                for index in range(winreg.QueryInfoKey(key)[1]):
                    name = winreg.EnumValue(key, index)[0]
                    if is_bridge_setting(name, ignore_case=True):
                        names.append(name)
            if names:
                found[scope] = sorted(names)
        return found
