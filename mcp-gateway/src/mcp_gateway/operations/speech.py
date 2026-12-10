"""Plain-text replies built from agent-bridge's answers.

They are read aloud in the car, so every reply is a few lines, with detail only on request.
"""

from mcp_gateway.bridge import Agent, AgentDetails, Approval, Output, PromptResult
from mcp_gateway.fleet import Answered, Failed, HostAnswer, Outdated
from mcp_gateway.operations.params import MAX_LINES


def describe(agent: Agent) -> str:
    label = agent.name or agent.title or "unnamed"
    # agent-bridge finds the question an idle or done agent ended its turn with; herdr's
    # status alone would make it sound finished.
    question = agent.question
    status = "waiting for an answer" if question else agent.status
    line = f"{agent.id} · {label} · {status} · {folder(agent)}"
    if agent.account:
        line += f" · {agent.account} account"
    return f"{line}\n  Asked: {question}" if question else line


def context_line(agent: AgentDetails) -> str:
    """How full the agent's context window is, e.g. "  context 34% (340k/1M)". Leaders parse it
    (fleet-deputy's succession rule), so keep its shape: "  context unknown" when the host
    can't tell."""
    use = agent.context
    if not use:
        return "  context unknown"
    return f"  context {use.percent}% ({tokens(use.tokens)}/{tokens(use.window)})"


def tokens(n: int) -> str:
    """850, 340k, 1M, 1.2M: short enough to say."""
    if n < 1000:
        return str(n)
    if n < 999_500:
        return f"{round(n / 1000)}k"
    return f"{round(n / 1_000_000, 1):g}M"


def folder(agent: Agent) -> str:
    """Where the agent works: its project, as the user said it to start_agent ("webapp"),
    not the whole path; outside every project, its full path."""
    return agent.project or agent.cwd or "?"


def count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def and_list(names: list[str]) -> str:
    """ "mac", "mac and linux", "mac, linux and pc": read aloud."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def report(result: PromptResult, wait_seconds: int) -> str:
    """Status headline, the agent line, then its latest output. A blocked agent's approval
    takes the output's place when agent-bridge has its options: the screen's tail only
    repeats the dialog. Without options, the screen's tail is the approval."""
    agent = result.agent
    shown = with_truncation_note(result.output)
    if result.unconfirmed:
        head = (
            "The prompt was typed, but the agent hasn't started on it yet; don't send it "
            "again. See whether it arrived with read_output terminal=true, or keep waiting "
            "with wait_for_agent."
        )
    elif result.timed_out:
        head = f"Still working after {wait_seconds}s. Keep waiting with wait_for_agent."
    elif agent.status == "blocked":
        head = (
            "The agent is waiting for an approval. Ask the user, then use answer_agent."
        )
        approval = result.approval
        if approval and approval.options:
            shown = approval_text(approval)
    elif agent.question:
        head = "The agent asked a question. Tell the user, then send their answer with send_prompt."
    else:
        head = f"Agent is {agent.status}."
    return f"{head}\n{describe(agent)}\n---\n{shown}"


BLOCKED = "the agent is waiting for an approval"
CUT = (
    f"This approval is cut: read it with read_output terminal=true lines={MAX_LINES} "
    "before the user decides. If its start is still not shown, tell the user it can't "
    "be read in full here."
)


def approval_text(approval: Approval) -> str:
    """A blocked agent's question, then its options one per line, as agent-bridge read them."""
    if not approval.options:
        return f"Its screen shows:\n{approval.question}"
    lines = [approval.question, *(f"{o.key}. {o.label}" for o in approval.options)]
    if approval.cut:
        lines.append(CUT)
    return "\n".join(lines)


def not_sent_blocked(approval: Approval | None) -> str:
    """send_prompt refused at a blocked agent: what it asks, or where to read it."""
    if approval:
        return f"Not sent: {BLOCKED}.\n{approval_text(approval)}"
    return f"Not sent: {BLOCKED}; read it with read_output."


def handed_over(result: PromptResult) -> str:
    """An agent's prompt, sent without waiting: how it went, and the agent."""
    agent = result.agent
    if result.unconfirmed:
        head = (
            "Typed, but the agent hasn't started on it yet. Don't send it again: see whether "
            "it arrived with read_output terminal=true, or check later with wait_for_agent."
        )
    elif agent.status == "blocked":
        approval = result.approval
        head = "Sent, and the agent now waits for an approval"
        head = (
            f"{head}.\n{approval_text(approval)}"
            if approval
            else f"{head}: read it with read_output."
        )
    elif result.delivery == "queued":
        head = "Queued: the agent is busy and takes the message in at its next step."
    else:
        head = "Sent: the agent was idle and is starting on it."
    if not result.unconfirmed and agent.status != "blocked":
        head += " Not waited for: use wait_for_agent to see its answer."
    return f"{head}\n{describe(agent)}"


def with_truncation_note(output: Output) -> str:
    text = output.text or "(no output)"
    return f"(earlier output cut)\n{text}" if output.truncated else text


class Listed:
    """One host's agent lines for list_agents."""

    def __init__(self, lines: list[str], note: str | None):
        self.lines = lines
        # Why an account filter can't find agents there, e.g. the host has no such account.
        self.note = note


def filter_words(project: str | None, account: str | None = None) -> str:
    """A filter (operations.agent_filter) as said after "agents", e.g. " in webapp on the
    work account"; "" for none."""
    project, account = (project or "").strip(), (account or "").strip()
    words = [f"in {project}"] if project else []
    words += [f"on the {account} account"] if account else []
    return "".join(f" {word}" for word in words)


def no_agents(where: str, agents: str = "agents") -> str:
    """That no agents are `where` (filter_words, maybe with the hosts), e.g. "No agents in
    webapp."; "No agents are running." for nowhere in particular."""
    return f"No {agents}{where}." if where else f"No {agents} are running."


def notes(answers: list[HostAnswer[Listed]]) -> list[str]:
    return [
        answer.answer.note
        for answer in answers
        if isinstance(answer, Answered) and answer.answer.note
    ]


def by_host(answers: list[HostAnswer[Listed]], wanted: str) -> str:
    """list_agents with several hosts: each host's agent lines under it, then the hosts
    with none, then those that didn't answer or need an update. `wanted` is the filter's
    words (filter_words)."""
    agents = sum(
        len(answer.answer.lines) for answer in answers if isinstance(answer, Answered)
    )
    lines = [f"{count(agents, 'agent')}{wanted} on {count(len(answers), 'host')}."]
    empty, failed = [], []
    for answer in answers:
        host = answer.host
        if isinstance(answer, Outdated):
            failed.append(answer.problem)
        elif isinstance(answer, Failed):
            failed.append(f"{host.name} didn't answer: {answer.error}")
        elif not answer.answer.lines:
            empty.append(host.name)
        else:
            lines.append(f"{host.name}, {count(len(answer.answer.lines), 'agent')}:")
            lines += answer.answer.lines
    if empty:
        lines.append(no_agents(f"{wanted} on {and_list(empty)}"))
    return "\n".join(lines + failed + notes(answers))


def broadcast_reply(
    sent: int, missed: list[str], unconfirmed: list[str], unreached: list[str]
) -> str:
    """emergency_broadcast's reply: facts only, read aloud."""
    lines = [f"Sent to {count(sent, 'agent')}."]
    if missed:
        lines.append(
            f"Not received by {count(len(missed), 'agent')}: {', '.join(missed)}."
        )
    if unconfirmed:
        lines.append(
            f"Not confirmed by {count(len(unconfirmed), 'agent')}: {', '.join(unconfirmed)}."
        )
    if unreached:
        lines.append(f"Couldn't reach {and_list(unreached)}.")
    return "\n".join(lines)


def remote_control_note(asked: bool, state: str) -> str:
    """What start_agent says about Remote Control, only when it isn't as asked: `state` is
    the agent-bridge's ("on", "off" or "blocked")."""
    if state == "blocked":
        return "\nRemote Control is off: the account's organization doesn't allow it."
    if state == "on" and not asked:
        return "\nRemote Control is still on: the host turns it on for every agent."
    return ""
