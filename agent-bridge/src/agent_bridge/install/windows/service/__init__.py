"""agent-bridge's Windows service, by step: WindowsService (main_task) holds setup's state and
drives the firewall rule (firewall), the herdr task (herdr_task) and the stop (stopping)."""

from agent_bridge.install.windows.service.main_task import WindowsService

__all__ = ["WindowsService"]
