"""What claude.ai is told about the tools: when to use which."""

from mcp_gateway.infra.time_budget import MAX_WAIT_SECONDS

INSTRUCTIONS = f"""\
Controls the user's Claude Code agents running on their agent hosts (via herdr). The user is
often driving and talking by voice: keep replies short and speakable, never read out
long code or logs, and summarize what an agent did instead.

Typical flow: list_agents → send_prompt to an agent (waits for it to finish) →
read_output with terminal=true for more detail (earlier messages, tool output). If the
agent is still working when the wait ends, call wait_for_agent to keep waiting instead of
re-reading its output. If an agent's status is "waiting for an answer", it ended its turn
with the question shown after "Asked:": tell the user, and send their answer with
send_prompt. If an agent's status is "blocked" it is waiting for an approval: a reply that
ends blocked shows its question and options when the host could read them; otherwise, and
for a listed agent, read the question with read_output. Tell the user, and answer with
answer_agent (with wait_seconds to wait for the result) only after the user decides.
For an approval that runs a command, say what it does and always name anything that
deletes, overwrites, pushes or sends data.
Each wait lasts at most
{MAX_WAIT_SECONDS} seconds; for longer work call wait_for_agent again. If a call fails
without saying why, it may still have gone through: check with read_output terminal=true
before sending the same prompt again. Agent ids look like "w1:p1",
or "mac/w1:p1" with the host in front when several hosts are set up. send_prompt needs a
sender: "owner" for the user in the Claude app; a Claude Code agent gives its own agent id,
and its prompt is not waited for but queued if the other agent is busy.
emergency_broadcast only when one prompt must reach a whole group of agents at once (all,
a project's or a host's); never to message one agent. Pass sender on every other call too,
in the same form: it only records who asked.
"""


def instructions(hosts: list[str]) -> str:
    """INSTRUCTIONS with the agent hosts from the registry."""
    if not hosts:
        return INSTRUCTIONS + "No agent hosts are set up yet.\n"
    return INSTRUCTIONS + f"Agent hosts: {', '.join(hosts)}.\n"
