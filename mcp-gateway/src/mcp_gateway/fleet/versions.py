"""Which agent-bridge API versions the gateway calls."""

# The bridge API this gateway speaks, and the oldest it calls. At the next API bump the
# gateway keeps calling bridges one version behind, so hosts can be updated one at a time.
API_VERSION = 2
OLDEST_API_VERSION = 2


def version_problem(name: str, api_version: int | None) -> str | None:
    """Why the gateway won't call a bridge at this API version, or None if it will. An
    unknown version (never answered) is tried."""
    if api_version is None or OLDEST_API_VERSION <= api_version <= API_VERSION:
        return None
    if api_version < OLDEST_API_VERSION:
        return f"{name} needs an update: its agent-bridge is too old for this gateway."
    return f"{name} needs an update: its agent-bridge is newer than this gateway, so update the gateway."
