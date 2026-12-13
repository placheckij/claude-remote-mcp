# Use cases

The connector does more than voice control from the car. These are the uses that aren't
obvious from the tool list, most helpful first. Each names the tools it relies on; their
parameters and limits are in [MCP tools](tools.md).

<!-- toc -->
**Contents**

- [Agents hand work to other agents, on any host](#agents-hand-work-to-other-agents-on-any-host)
- [Approvals come back to whoever sent the request](#approvals-come-back-to-whoever-sent-the-request)
- [Workers report back to their lead](#workers-report-back-to-their-lead)
- [Remote Control can stay off](#remote-control-can-stay-off)
- [Reach agents in the middle of work](#reach-agents-in-the-middle-of-work)
- [Start an agent by project name alone](#start-an-agent-by-project-name-alone)
- [Restart an agent host without losing the agents](#restart-an-agent-host-without-losing-the-agents)
- [Hand over to a fresh agent before the context fills](#hand-over-to-a-fresh-agent-before-the-context-fills)
- [Move work to another Claude account](#move-work-to-another-claude-account)
- [A read-only view of agents you don't want driven](#a-read-only-view-of-agents-you-dont-want-driven)
- [Several agents in one project](#several-agents-in-one-project)
- [A log of approvals and agent-to-agent messages](#a-log-of-approvals-and-agent-to-agent-messages)
<!-- /toc -->

## Agents hand work to other agents, on any host

Claude Code sessions signed in to the claude.ai account that has the connector get its
tools too, not only the Claude app. A session can start an agent in a folder, send it a
task, read the result and stop it: for example to change files its own git worktree can't
reach, or to run the Linux or Windows tests from a session on a Mac. It needs no host
name; see [Start an agent by project name alone](#start-an-agent-by-project-name-alone).

Tools: `start_agent`, `send_prompt`, `wait_for_agent`, `read_output`, `stop_agent`.

## Approvals come back to whoever sent the request

When an agent driven through the connector stops at a permission prompt, the sender learns
it: `send_prompt` and `wait_for_agent` report the agent as blocked, with the question and its
options when the host can read them. The sending session, or the Claude app, asks its own
user and answers with `answer_agent`. A request sent as a Claude Code cross-session message
works differently: the prompt shows only in the receiving session, and the sender hears
nothing until someone answers it there.

Tools: `send_prompt`, `wait_for_agent`, `answer_agent`.

## Workers report back to their lead

A worker agent sends its report with `send_prompt` to the lead's id. It arrives prefixed
`[from <sender>]`, so the lead knows who wrote and where to reply, and it is queued if the
lead is busy. The worker's call doesn't wait for the reply: the lead answers with its own
`send_prompt`. A worker that doesn't know the lead's id finds it in `list_agents` by its
folder and the question it waits on, also when a cross-session message can't find the
session by name.

Tools: `send_prompt`, `list_agents`. See [`sender`](tools.md#sender).

## Remote Control can stay off

agent-bridge drives sessions through their herdr panes, not through Claude Code's Remote
Control. A session in herdr with Remote Control off, for example because an organization
doesn't allow it, can still be listed, prompted, read and answered from the Claude app or
from another session. `start_agent` with `remote_control` set to `false` starts one without
it.

Tools: every tool; `start_agent`.

## Reach agents in the middle of work

Your own `send_prompt` is refused while an agent works, so a voice prompt can't interrupt a
task. To tell working agents something now, such as "main was rewritten, stop and rebase",
`emergency_broadcast` queues one prompt into every agent of a project or a host, and each
takes it in at its next step. An agent waiting for an approval doesn't take it; the reply
names it as not received.

Tools: `emergency_broadcast`.

## Start an agent by project name alone

"Start an agent on webapp" needs no host. The gateway asks every host which one has the
folder and starts the agent there; it asks which host only when several have it. You don't
need to remember where a project lives. `list_agents` with `platform` narrows the list to
one operating system.

Tools: `start_agent`, `list_agents`.

## Restart an agent host without losing the agents

Before restarting or updating an agent host, tell its agents to finish their step with
`emergency_broadcast` to that host, then run `agent-bridge save-agents` and restart. Every
agent comes back idle in its folder, on its account and in its conversation, ones started
by hand included. A turn still in progress is lost. Details:
[Agent restore](agent-bridge/agent-restore.md).

Tools: `emergency_broadcast`; `agent-bridge save-agents`.

## Hand over to a fresh agent before the context fills

`agent_details` reports how full an agent's context window is, as `context 34% (340k/1M)`, in
a shape that stays fixed so agents can parse it. A lead agent, or you by voice, can check it
before a large task, start a successor in the same folder, brief it and stop the old one,
so long work outlives one conversation. It needs the status line relay that setup adds to
separate Claude configs; see [Claude configuration](agent-bridge/claude-config.md#what-setup-installs-in-claude-configs).

Tools: `agent_details`, `start_agent`, `send_prompt`, `stop_agent`.

## Move work to another Claude account

With several Claude accounts set up, `start_agent` with `account` starts an agent on another
account than the folder's default, for example when one has reached its usage limit.
`list_agents` with `account` shows what runs on each. A restored agent keeps its account.
Setup: [Claude accounts](agent-bridge/claude-config.md#claude-accounts).

Tools: `start_agent`, `list_agents`.

## A read-only view of agents you don't want driven

Every herdr agent can be read, but only agents under agent-bridge's allowed roots can be
prompted, answered, renamed or stopped. Keep a project outside the roots on purpose, and
from the car you can still ask whether its agent finished or what it asks, while nothing
remote can change it. See [Security model](security-model.md#04-agents).

Tools: `list_agents`, `agent_details`, `read_output`.

## Several agents in one project

`start_agent` in a folder that already has an agent starts another, with its own name,
conversation and herdr workspace. `rename_agent` labels each by its task, such as
"webapp auth fix", so the spoken list tells them apart.

Tools: `start_agent`, `rename_agent`.

## A log of approvals and agent-to-agent messages

A [webhook](mcp-gateway/webhook.md) service registered for `answer_agent` and `send_prompt`
gets every approval given through the connector, with its keys and sender, and every
agent-to-agent message in full: a record no single terminal shows. Events are delivered at
most once, without retries.

Tools: `answer_agent`, `send_prompt`; the webhook.
