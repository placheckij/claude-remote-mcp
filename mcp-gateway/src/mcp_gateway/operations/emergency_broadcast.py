"""emergency_broadcast: one prompt queued into every agent of a group at once."""

import asyncio
import logging
from time import monotonic
from typing import Annotated

from pydantic import Field

from mcp_gateway.bridge import WAIT_MARGIN_S, BridgeError, BridgeTimeout, Info
from mcp_gateway.fleet import Answered, Fleet, Host, NoHosts
from mcp_gateway.operations.operation import Effect, Reply
from mcp_gateway.operations.params import MAX_WAIT_SECONDS, OWNER, PromptText, Sender
from mcp_gateway.operations.shared import LIST_TIMEOUT_S, _and, _Wanted
from mcp_gateway.replies import count
from mcp_gateway.state.registry import NAME_PATTERN

log = logging.getLogger(__name__)


# agent-bridge's message type for a prompt queued into every agent of a group.
EMERGENCY_BROADCAST = "emergency_broadcast"


class EmergencyBroadcast:
    name = "emergency_broadcast"
    effect = Effect.ACTION

    def __init__(self, fleet: Fleet):
        self.fleet = fleet

    async def run(
        self,
        text: PromptText,
        sender: Sender,
        project: Annotated[
            str | None,
            Field(
                min_length=1,
                max_length=200,
                pattern=r"\S",
                description='Only agents in this project folder, e.g. "webapp".',
            ),
        ] = None,
        host: Annotated[
            str | None,
            Field(
                pattern=f"^{NAME_PATTERN}$",
                description="Only this agent host's agents, as list_agents names it.",
            ),
        ] = None,
    ) -> Reply:
        """Queue one prompt into every agent at once, or every agent in a project or on a
        host. Only for a prompt the whole group must get together; busy agents take it in at
        their next step. Not for one-to-one messages between the owner or an agent and
        another agent: use send_prompt. Nothing is waited for; the reply names the agents
        that didn't get it, and those not confirmed in time, which may still get it: don't
        send it to them again."""
        fleet = self.fleet
        began = monotonic()
        shown_sender = None
        if sender != OWNER:
            sender_host, sender_bare = fleet.host_of(sender)
            shown_sender = fleet.show(sender_host, sender_bare)
        everywhere = fleet.all()
        if not everywhere:
            raise NoHosts()
        asked = everywhere if host is None else [fleet.named(host)]
        wanted = _Wanted(project, None)

        async def recipients_on(one: Host, info: Info) -> list[str]:
            agents = await one.bridge.list_agents()
            return [agent.id for agent in agents if wanted.matches(agent)]

        answers = await fleet.ask_each(asked, recipients_on, LIST_TIMEOUT_S)
        unreached = [
            answer.host.name for answer in answers if not isinstance(answer, Answered)
        ]
        matched = [
            (answer.host, bare)
            for answer in answers
            if isinstance(answer, Answered)
            for bare in answer.answer
        ]
        targets = [
            (one, bare)
            for one, bare in matched
            if fleet.show(one, bare) != shown_sender
        ]
        if not targets and not unreached:
            where = f"{wanted} on {host}" if host is not None else str(wanted)
            # The sender runs, so "no agents" alone would be false.
            agents = "other agents" if matched else "agents"
            return Reply(
                f"No {agents}{where}." if where else f"No {agents} are running."
            )
        # The whole call within MAX_WAIT_SECONDS: listing took some of it, and each request
        # may take WAIT_MARGIN_S beyond the bridge's own timeout.
        timeout_s = max(
            int(MAX_WAIT_SECONDS - WAIT_MARGIN_S - (monotonic() - began)), 1
        )
        results = await asyncio.gather(
            *(
                one.bridge.prompt(
                    bare,
                    text,
                    timeout_s,
                    1,
                    sender=shown_sender,
                    message_type=EMERGENCY_BROADCAST,
                )
                for one, bare in targets
            ),
            return_exceptions=True,
        )
        missed, unconfirmed = [], []
        for (one, bare), result in zip(targets, results, strict=True):
            if isinstance(result, BridgeTimeout):
                # The bridge may still type it: said apart, so it isn't sent twice.
                unconfirmed.append(fleet.show(one, bare))
            elif isinstance(result, BaseException):
                if not isinstance(result, BridgeError):
                    log.error(
                        "Broadcasting to %s failed unexpectedly",
                        fleet.show(one, bare),
                        exc_info=result,
                    )
                missed.append(fleet.show(one, bare))
        sent = len(targets) - len(missed) - len(unconfirmed)
        return Reply(_broadcast_reply(sent, missed, unconfirmed, unreached))


def _broadcast_reply(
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
        lines.append(f"Couldn't reach {_and(unreached)}.")
    return "\n".join(lines)
