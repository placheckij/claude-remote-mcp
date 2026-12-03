"""Which process is agent-bridge, and which one holds or serves a port."""

import re
from collections.abc import Iterable
from pathlib import Path

from agent_bridge.install.windows.model import Listener


def is_bridge(command_line: str, known: Iterable[str] = ()) -> bool:
    """Whether a command line is agent-bridge serving, wherever it is installed: one of `known`
    (the agent-bridge(w).exe paths this run knows), a package's or checkout's agent-bridge(w),
    `python -m agent_bridge.cli serve`, or uvicorn with agent_bridge.app:main as installed
    before. Other mentions of agent_bridge don't count."""
    if not command_line:
        return False
    for path in known:
        # serve right after the path, not anywhere on the line.
        if path and re.search(
            re.escape(path) + r'"?\s+serve\b', command_line, re.IGNORECASE
        ):
            return True
    return bool(
        # The program's own name: after a folder, a quote or the start, not inside another name.
        re.search(
            r'(?:^|[\\/"\s])agent-bridgew?(\.(exe|cmd|bat))?"?\s+serve\b',
            command_line,
            re.IGNORECASE,
        )
        or re.search(
            r"-m\s+agent_bridge(\.cli)?\s+serve\b", command_line, re.IGNORECASE
        )
        or re.search(r"\bagent_bridge\.app:main\b", command_line, re.IGNORECASE)
    )


def pe_subsystem(path: Path) -> int:
    """The subsystem in the PE header of the program at `path`: 2 for a GUI program, 3 for a
    console one, which Windows opens a console window for when it has none to share. 0 when it
    isn't a program or can't be read."""
    try:
        with path.open("rb") as file:
            header = file.read(4096)
    except OSError:
        return 0
    if len(header) < 64 or header[:2] != b"MZ":
        return 0
    pe = int.from_bytes(header[0x3C:0x40], "little")
    # PE\0\0, the 20-byte file header, then the optional header, with Subsystem at 68 in both
    # PE32 and PE32+.
    if pe < 64 or pe + 94 > len(header) or header[pe : pe + 4] != b"PE\0\0":
        return 0
    return int.from_bytes(header[pe + 92 : pe + 94], "little")


def holder(
    listeners: list[Listener], excluded: list[tuple[int, int]], port: int
) -> str | None:
    """Who has `port`, as setup says it: another program before an agent-bridge, which setup
    can stop; Windows when it keeps the port for itself; None when it is free."""
    others = [
        listener for listener in listeners if not is_bridge(listener.command_line)
    ]
    for listener in others or listeners:
        if not listener.command_line:
            return f"PID {listener.pid} ({listener.name}, another user's or an elevated program)"
        return f"PID {listener.pid}: {listener.command_line}"
    if any(first <= port <= last for first, last in excluded):
        return (
            "Windows, which keeps it for itself (see: netsh int ipv4 show excludedportrange "
            "protocol=tcp)"
        )
    return None


def serving(listeners: list[Listener]) -> bool:
    """Whether agent-bridge, and nothing else, listens there: setup stops it and takes the port."""
    return bool(listeners) and all(
        is_bridge(listener.command_line) for listener in listeners
    )
