"""Plain-text replies built from agent-bridge's JSON.

They are read aloud in the car, so every reply is a few lines, with detail only on request.
"""

from collections.abc import Mapping, Sequence
from typing import Any


def describe(agent: dict, projects_root: str | None) -> str:
    label = agent.get("name") or agent.get("title") or "unnamed"
    # agent-bridge finds the question an idle or done agent ended its turn with; herdr's
    # status alone would make it sound finished.
    question = agent.get("question")
    status = "waiting for an answer" if question else agent["status"]
    line = f"{agent['id']} · {label} · {status} · {folder(agent, projects_root)}"
    if agent.get("account"):
        line += f" · {agent['account']} account"
    return f"{line}\n  Asked: {question}" if question else line


def context_line(agent: dict) -> str:
    """How full the agent's context window is, e.g. "  context 34% (340k/1M)". Leaders parse it
    (fleet-deputy's succession rule), so keep its shape: "  context unknown" when the host
    can't tell, with a reason in brackets when its agent-bridge is too old to."""
    if "context" not in agent:
        return "  context unknown (its agent-bridge is too old to tell)"
    use = agent["context"]
    if not use:
        return "  context unknown"
    return (
        f"  context {use['percent']}% ({tokens(use['tokens'])}/{tokens(use['window'])})"
    )


def tokens(n: int) -> str:
    """850, 340k, 1M, 1.2M: short enough to say."""
    if n < 1000:
        return str(n)
    if n < 999_500:
        return f"{round(n / 1000)}k"
    return f"{round(n / 1_000_000, 1):g}M"


def folder(agent: dict, projects_root: str | None) -> str:
    """Where the agent works: its project, as the user said it to start_agent ("webapp"),
    not the whole path; outside every project, its full path."""
    cwd = agent.get("cwd")
    if "project" in agent:
        return agent["project"] or cwd or "?"
    # An agent-bridge before /info doesn't say; the legacy projects root does.
    prefix = projects_root.rstrip("/") + "/" if projects_root else None
    if cwd and prefix and cwd.startswith(prefix) and cwd != prefix:
        return cwd.removeprefix(prefix)
    return cwd or "?"


def count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def report(result: dict, wait_seconds: int, projects_root: str | None) -> str:
    """Status headline, the agent line, then its latest output."""
    agent = result["agent"]
    if result.get("unconfirmed"):
        head = (
            "The prompt was typed, but the agent hasn't started on it yet. Check with "
            "wait_for_agent; don't send it again."
        )
    elif result["timed_out"]:
        head = f"Still working after {wait_seconds}s. Keep waiting with wait_for_agent."
    elif agent["status"] == "blocked":
        head = (
            "The agent is waiting for an approval. Ask the user, then use answer_agent."
        )
    elif agent.get("question"):
        head = "The agent asked a question. Tell the user, then send their answer with send_prompt."
    else:
        head = f"Agent is {agent['status']}."
    return f"{head}\n{describe(agent, projects_root)}\n---\n{with_truncation_note(result['output'])}"


BLOCKED = "the agent is waiting for an approval"


def approval_text(approval: dict) -> str:
    """A blocked agent's question, then its options one per line, as agent-bridge read them."""
    options = approval.get("options") or []
    if not options:
        return f"Its screen shows:\n{approval.get('question', '')}"
    return "\n".join(
        [approval.get("question", ""), *(f"{o['key']}. {o['label']}" for o in options)]
    )


def not_sent_blocked(approval: dict | None) -> str:
    """send_prompt refused at a blocked agent: what it asks, or where to read it."""
    if approval:
        return f"Not sent: {BLOCKED}.\n{approval_text(approval)}"
    return f"Not sent: {BLOCKED}; read it with read_output."


def handed_over(result: dict, agent: dict, projects_root: str | None) -> str:
    """An agent's prompt, sent without waiting: how it went, and the agent."""
    if result.get("unconfirmed"):
        head = "Typed, but the agent hasn't started on it yet. Don't send it again: check later with wait_for_agent."
    elif agent["status"] == "blocked":
        approval = result.get("approval")
        head = "Sent, and the agent now waits for an approval"
        head = (
            f"{head}.\n{approval_text(approval)}"
            if approval
            else f"{head}: read it with read_output."
        )
    elif result["delivery"] == "queued":
        head = "Queued: the agent is busy and takes the message in at its next step."
    else:
        head = "Sent: the agent was idle and is starting on it."
    if not result.get("unconfirmed") and agent["status"] != "blocked":
        head += " Not waited for: use wait_for_agent to see its answer."
    return f"{head}\n{describe(agent, projects_root)}"


def with_truncation_note(output: dict) -> str:
    text = output["text"] or "(no output)"
    return f"(earlier output cut)\n{text}" if output["truncated"] else text


def invalid(errors: Sequence[Mapping[str, Any]]) -> str:
    """Pydantic's (or FastAPI's) validation errors as one sentence, without the input."""
    return "; ".join(_problem(error) for error in errors) + "."


def _problem(error: Mapping[str, Any]) -> str:
    loc = [str(part) for part in error.get("loc", ())]
    if loc[:1] in (["body"], ["query"], ["path"]):  # FastAPI says where the field was
        loc = loc[1:]
    field = ".".join(loc) or "the request"
    kind, message = error.get("type"), str(error.get("msg", "is not valid"))
    if kind == "missing":
        return f"{field} is missing"
    if kind == "string_pattern_mismatch":
        if loc[-1:] == ["agent_id"]:
            return f'{field} must be an id from list_agents, like "w1:p1"'
        if loc[-1:] == ["sender"]:
            return f'{field} must be "owner" or your own agent id, like "mac/w1:p1"'
        return f"{field} has the wrong form"
    if kind == "value_error":
        return f"{field} {message.removeprefix('Value error, ')}"
    return f"{field}: {message[:1].lower()}{message[1:]}"
