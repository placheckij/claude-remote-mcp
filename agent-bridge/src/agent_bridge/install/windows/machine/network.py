"""The network the bridge is reached on: the LAN address, the connection's category, and the
firewall."""

import json
import socket

from agent_bridge.install.windows.firewall_rule import RULE
from agent_bridge.install.windows.machine.shell import _Shell, quoted


class _Network(_Shell):
    def lan_address(self) -> str | None:
        """The IPv4 address of the interface the default route goes through."""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                # No packet is sent: connecting a UDP socket only picks the route.
                probe.connect(("192.0.2.1", 9))
                address = probe.getsockname()[0]
        except OSError:
            return None
        return address if address != "0.0.0.0" else None

    def has_address(self, address: str) -> bool:
        if address == "127.0.0.1":
            return True
        import psutil

        return any(
            entry.address.split("%")[0] == address
            for entries in psutil.net_if_addrs().values()
            for entry in entries
        )

    def network(self, address: str) -> tuple[int, str, str] | None:
        """The interface index, connection category (Public, Private, DomainAuthenticated) and
        network name of the interface with `address`."""
        code, output = self.powershell(
            f"$ip = Get-NetIPAddress -IPAddress {quoted(address)} -ErrorAction SilentlyContinue | Select-Object -First 1; "
            "if ($ip) { $c = Get-NetConnectionProfile -InterfaceIndex $ip.InterfaceIndex -ErrorAction SilentlyContinue "
            "| Select-Object -First 1; if ($c) { @{ Index = $ip.InterfaceIndex; Category = [string]$c.NetworkCategory; "
            "Name = [string]$c.Name } | ConvertTo-Json -Compress } }"
        )
        try:
            found = json.loads(output) if code == 0 and output.strip() else None
        except ValueError:
            return None
        return (
            (int(found["Index"]), str(found["Category"]), str(found["Name"]))
            if found
            else None
        )

    def firewall_rule(self) -> tuple | None:
        """Setup's rule as (enabled, direction, action, profile, protocol, port); None when it
        isn't there, () when PowerShell couldn't tell."""
        # A rule that isn't there leaves PowerShell's exit code 1 although it is no error, so
        # the exit code is set here: 0 unless something failed.
        code, output = self.powershell(
            f"$ErrorActionPreference = 'Stop'; try {{ $r = Get-NetFirewallRule -Name '{RULE}' "
            "-ErrorAction SilentlyContinue; if ($r) { $f = Get-NetFirewallPortFilter -AssociatedNetFirewallRule $r; "
            "@{ Enabled = [string]$r.Enabled; Direction = [string]$r.Direction; Action = [string]$r.Action; "
            "Profile = [string]$r.Profile; Protocol = [string]$f.Protocol; Port = [string]$f.LocalPort } | "
            "ConvertTo-Json -Compress }; exit 0 } catch { exit 1 }"
        )
        if code != 0:
            return ()
        try:
            rule = json.loads(output) if output.strip() else None
        except ValueError:
            return ()
        if not rule:
            return None
        return (
            rule["Enabled"] == "True",
            rule["Direction"],
            rule["Action"],
            rule["Profile"],
            rule["Protocol"],
            rule["Port"],
        )

    def blocked(self, program: str) -> bool:
        """Whether an inbound rule blocks `program`, e.g. python.exe after a Cancel at Windows'
        firewall prompt; it wins over the rule setup adds."""
        code, output = self.powershell(
            f"@(Get-NetFirewallApplicationFilter -Program {quoted(program)} -ErrorAction SilentlyContinue | "
            "Get-NetFirewallRule -ErrorAction SilentlyContinue | Where-Object { [string]$_.Direction -eq 'Inbound' "
            "-and [string]$_.Action -eq 'Block' -and [string]$_.Enabled -eq 'True' }).Count"
        )
        return code == 0 and output.strip() not in ("", "0")
