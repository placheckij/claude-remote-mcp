"""send_prompt: a prompt to one agent, waited for when the owner sends it."""

from mcp_gateway.bridge import BridgeError, BridgeTimeout
from mcp_gateway.fleet import Fleet, Refusal
from mcp_gateway.operations.operation import Effect, Outcome, Reply, Unconfirmed
from mcp_gateway.operations.params import (
    MAX_WAIT_SECONDS,
    OWNER,
    AgentId,
    Lines,
    PromptText,
    Sender,
    WaitSeconds,
)
from mcp_gateway.operations.shared import helpers
from mcp_gateway.operations.speech import handed_over, not_sent_blocked


class SendPrompt:
    name = "send_prompt"
    effect = Effect.ACTION

    def __init__(self, fleet: Fleet):
        self.fleet = fleet
        _, _, self._reported = helpers(fleet)

    async def run(
        self,
        agent_id: AgentId,
        text: PromptText,
        sender: Sender,
        wait_seconds: WaitSeconds = MAX_WAIT_SECONDS,
        lines: Lines = 20,
    ) -> Outcome:
        """Send a prompt to an agent. For the owner, wait until it finishes, then return its
        status and latest output; a busy agent refuses it, and if it is still working when
        the wait ends, use wait_for_agent. An agent's prompt is never waited for: a busy
        agent gets it queued and takes it in at its next step, prefixed with the sender's
        id. A blocked agent refuses prompts: answer its question with answer_agent first."""
        fleet = self.fleet
        shown_sender = None
        if sender != OWNER:
            sender_host, sender_bare = fleet.host_of(sender)
            shown_sender = fleet.show(sender_host, sender_bare)
        host, bare = await fleet.route(agent_id)
        # An agent's prompt isn't waited for, but the bridge may take a while (behind another
        # agent's prompt, then until the agent starts on it), so it gets the longest wait.
        timeout_s = wait_seconds if shown_sender is None else MAX_WAIT_SECONDS
        try:
            result = await host.bridge.prompt(
                bare, text, timeout_s, lines, sender=shown_sender
            )
        except BridgeTimeout as error:
            # Not a refusal: the prompt may well have been typed, and sending it again
            # would make the agent do the work twice.
            return Unconfirmed(
                f"{str(error).rstrip('.')}; the prompt may have been sent. Check with "
                "wait_for_agent before sending it again."
            )
        except BridgeError as error:
            # Facts only. Without what the agent asks (its screen couldn't be read), the owner
            # keeps agent-bridge's text; an agent doesn't get its "answer it with
            # answer_agent", which is not an agent's call.
            if error.code == "agent_blocked" and (
                error.approval or shown_sender is not None
            ):
                raise Refusal(not_sent_blocked(error.approval)) from error
            raise Refusal(str(error)) from error
        if result.delivery in ("queued", "sent"):
            agent = result.agent
            agent = agent.model_copy(update={"id": fleet.show(host, agent.id)})
            return Reply(handed_over(result, agent))
        return Reply(self._reported(host, result, wait_seconds))
