"""How long a tool call may take, and how its parts share that time.

Nothing is sent until a tool returns, and claude.ai gives up on a tool call long before
its docs' 240 s: after about 60 s in Claude Code (55 s waits come back, 60 s ones fail
with "The operation timed out"), and after about 30 s in voice mode (a prompt that took
30 s came back as "MCP tool call failed", though it had been typed).
"""

from time import monotonic

# The longest wait for an agent. It leaves room for the calls around the wait
# (WAIT_MARGIN_S); a longer wait would fail after the prompt was already typed.
MAX_WAIT_SECONDS = 20
# agent-bridge answers a wait right after its deadline; this covers reading the output.
WAIT_MARGIN_S = 5
# A start waits for the shell, for Claude Code and for 5 s of trust-dialog check, and can
# take longer than claude.ai listens; past this the tool says the agent may still be starting.
# It covers asking the host about itself first (operations.start_agent).
START_TIMEOUT_S = 25
# Asking every host for its agents (and about itself first) takes at most this long in all;
# a slower host is named as not answering.
LIST_TIMEOUT_S = 8


class Budget:
    """`seconds` from now, for a call made of several requests: each gets what is left."""

    def __init__(self, seconds: float):
        self._ends = monotonic() + seconds

    def remaining(self) -> float:
        """The time left, but at least 1 s, so a late request still gets its chance."""
        return max(self._ends - monotonic(), 1)
