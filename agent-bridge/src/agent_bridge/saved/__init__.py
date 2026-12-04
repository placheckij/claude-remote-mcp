"""The Claude Code agents running in herdr, kept in `agents.json` so they can come back after
the host restarts.

`serve` snapshots them every so often; the file keeps an agent for one snapshot that misses
it, so a pane herdr failed to list once isn't forgotten.
"""
