"""The Claude Code process in a herdr pane, and its environment."""

from pathlib import PureWindowsPath

import psutil

from agent_bridge.herdr.models import Process, ProcessInfo


def claude_process(process_info: ProcessInfo) -> Process | None:
    """The pane's Claude Code among herdr's foreground processes, if it has one. Found by
    name: its MCP servers run in the pane too."""
    claudes = [
        process
        for process in process_info.foreground_processes
        # A positive pid only: psutil.Process(None) would be this bridge itself.
        if process.pid is not None
        and process.pid > 0
        and any(
            name is not None
            and PureWindowsPath(name).name.lower().removesuffix(".exe") == "claude"
            for name in (process.name, process.argv0)
        )
    ]
    if not claudes:
        return None
    # herdr lists newer processes first, so a claude the agent's tools run comes before the
    # agent's own: that one is the group leader, else the oldest.
    leader = process_info.foreground_process_group_id
    return next((process for process in claudes if process.pid == leader), claudes[-1])


def claude_environ(process_info: ProcessInfo) -> dict[str, str] | None:
    """The environment of the pane's Claude Code, from herdr's process info, if it has one
    and the OS lets it be read."""
    agent = claude_process(process_info)
    if agent is None or agent.pid is None:
        return None
    try:
        return psutil.Process(agent.pid).environ()
    except (psutil.Error, OSError):
        return None
