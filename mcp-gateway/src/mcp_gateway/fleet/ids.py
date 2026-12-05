"""Agent ids as the user gives them: "mac/w1:p1", or a bare "w1:p1" while one host is
set up, as before there were several. The patterns check what claude.ai and the CLI pass,
so nothing else (paths, query strings, options) ends up in a bridge's URL."""

# A host's name, the host part of an agent id: short, speakable and without "/" or ":".
HOST_NAME = r"[a-z][a-z0-9-]{0,31}"
# An agent id as its bridge knows it: herdr's pane id.
BARE_ID = r"w[0-9A-Za-z]+:p[0-9A-Za-z]+"
# An agent id as the user gives it.
AGENT_ID = rf"(?:{HOST_NAME}/)?{BARE_ID}"


def parse(agent_id: str) -> tuple[str | None, str]:
    """The host an agent id names (None for a bare id) and the id its bridge knows."""
    name, _, bare = agent_id.rpartition("/")
    return name or None, bare


def show(host: str, bare: str, several_hosts: bool) -> str:
    """An agent id as the user sees it: with its host only when there are several."""
    return f"{host}/{bare}" if several_hosts else bare
