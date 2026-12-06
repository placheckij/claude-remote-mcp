"""Setup's firewall rule for the port, on Private networks only: added, and removed by
uninstall. Both ask for admin rights."""

import sys

from agent_bridge.install.common import Read, ask
from agent_bridge.install.windows.firewall_rule import (
    firewall_rule_commands,
    remove_rule_command,
)
from agent_bridge.install.windows.model import System


def open_port(system: System, read: Read, host: str, port: int) -> list[str]:
    """Adds the rule unless it is there, and offers to make a Public network Private. Returns
    the lines for the end: what wasn't done."""
    notes = []
    print(f"\n==> Firewall rule for TCP {port}, on Private networks only")
    commands = []
    if system.firewall_rule() != (
        True,
        "Inbound",
        "Allow",
        "Private",
        "TCP",
        str(port),
    ):
        commands.append(firewall_rule_commands(port))
    network = system.network(host)
    if network is not None and network[1] == "Public":
        index, _, name = network
        print(
            f"Windows treats the network {host} is on ({name}) as Public, where the rule doesn't apply, "
            "so the gateway couldn't reach agent-bridge. On your own network, make it Private."
        )
        if (
            ask(read, f"Make {name} a Private network?", "n", "y/N")
            .lower()
            .startswith("y")
        ):
            commands.append(
                f"Set-NetConnectionProfile -InterfaceIndex {index} -NetworkCategory Private"
            )
        else:
            notes.append(
                f"The network {name} is Public, so the gateway can't reach agent-bridge until you "
                "make it Private."
            )
    elif network is not None and network[1] != "Private":
        print(
            f"warning: the network {host} is on is {network[1]}; the rule applies only on Private "
            "networks",
            file=sys.stderr,
        )
    if not commands:
        print("The rule is already there.")
        return notes
    print("Windows asks for admin rights for this.")
    failed = system.elevated(commands)
    by_hand = [
        command
        for i, command in enumerate(commands)
        if failed == -1 or failed & (1 << i)
    ]
    if not by_hand:
        print("ok")
        return notes
    print(
        "warning: not done, so the gateway can't reach agent-bridge. In a PowerShell run as administrator:",
        file=sys.stderr,
    )
    for command in by_hand:
        print(f"  {command}", file=sys.stderr)
    notes.append(
        "The firewall step wasn't done (see above), so the gateway can't reach agent-bridge yet."
    )
    return notes


def remove_rule(system: System) -> None:
    print("\n==> Removing the firewall rule")
    rule = system.firewall_rule()
    if rule is None:
        print("not there")
        return
    if rule == ():
        print("Couldn't tell whether it is there; removing it if it is.")
    print("Windows asks for admin rights for this.")
    if system.elevated([remove_rule_command()]) == 0:
        print("removed")
    else:
        print(
            f"warning: not removed. In a PowerShell run as administrator:\n  {remove_rule_command()}",
            file=sys.stderr,
        )
