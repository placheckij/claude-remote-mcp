"""The firewall rule for the port on Private networks: adding it and taking it out."""

RULE = "agent-bridge"


def firewall_rule_commands(port: int) -> str:
    """Replaces the rule with one that allows TCP `port` in, on Private networks only."""
    return (
        f"Remove-NetFirewallRule -Name '{RULE}' -ErrorAction SilentlyContinue; "
        f"New-NetFirewallRule -Name '{RULE}' -DisplayName 'agent-bridge' -Description 'Lets mcp-gateway on "
        "the LAN reach agent-bridge. Added by agent-bridge setup.' -Direction Inbound -Action Allow "
        f"-Protocol TCP -LocalPort {port} -Profile Private | Out-Null"
    )


def remove_rule_command() -> str:
    # Also when it isn't there, for when setup couldn't tell.
    return f"Get-NetFirewallRule -Name '{RULE}' -ErrorAction SilentlyContinue | Remove-NetFirewallRule"
