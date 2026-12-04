"""Agent ids as the user gives them: "mac/w1:p1", or a bare "w1:p1" while one host is
set up, as before there were several."""


def parse(agent_id: str) -> tuple[str | None, str]:
    """The host an agent id names (None for a bare id) and the id its bridge knows."""
    name, _, bare = agent_id.rpartition("/")
    return name or None, bare


def show(host: str, bare: str, several_hosts: bool) -> str:
    """An agent id as the user sees it: with its host only when there are several."""
    return f"{host}/{bare}" if several_hosts else bare
