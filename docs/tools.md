# MCP tools

mcp-gateway gives the Claude app ten tools. Each tool call goes to the agent-bridge of one
agent host, which drives Claude Code agents in herdr panes. This page covers what each tool
takes and returns, and the rules every tool shares. How agent-bridge derives output,
questions and approvals is in [agent-bridge/http-api.md](agent-bridge/http-api.md).

<!-- toc -->
**Contents**

- [Shared rules](#shared-rules)
  - [Agent ids](#agent-ids)
  - [`sender`](#sender)
  - [Waits and time limits](#waits-and-time-limits)
  - [Arguments](#arguments)
  - [Replies](#replies)
  - [Errors and unconfirmed calls](#errors-and-unconfirmed-calls)
- [The tools](#the-tools)
  - [list_agents](#list_agents)
  - [agent_details](#agent_details)
  - [read_output](#read_output)
  - [send_prompt](#send_prompt)
  - [emergency_broadcast](#emergency_broadcast)
  - [wait_for_agent](#wait_for_agent)
  - [answer_agent](#answer_agent)
  - [start_agent](#start_agent)
  - [rename_agent](#rename_agent)
  - [stop_agent](#stop_agent)
- [Server instructions](#server-instructions)
- [Voice mode](#voice-mode)
<!-- /toc -->

| Tool | Does | Hints |
|---|---|---|
| `list_agents` | lists the agents on every host, or a filtered set | read-only |
| `agent_details` | one agent, with how full its context window is | read-only |
| `read_output` | an agent's final reply, or its latest terminal lines | read-only |
| `send_prompt` | sends a prompt to one agent; waits for it when the user sends it | action |
| `emergency_broadcast` | queues one prompt into every agent of a group at once | action |
| `wait_for_agent` | keeps waiting for an agent still working | read-only |
| `answer_agent` | answers a blocked agent's question with key presses | destructive |
| `start_agent` | starts a new agent in a project folder | action |
| `rename_agent` | renames an agent and its herdr workspace | action, idempotent |
| `stop_agent` | stops an agent and closes its pane | destructive, idempotent |

Every tool sets all four MCP hints (read-only, destructive, idempotent, open-world; none is
open-world). Claude asks before calling a destructive tool. The tools are listed in this
order.

## Shared rules

### Agent ids

An agent id is herdr's pane id with the host's name in front, such as `mac/w1:p1`. The
host's name is lowercase letters, digits and `-`, starting with a letter, at most 32
characters. While one host is set up, ids are shown without the host (`w1:p1`), and a bare
id is accepted. With several hosts, a bare id is refused with a reply that names the hosts.
Host names and agent ids come from enrollment; see [enrollment.md](enrollment.md).

### `sender`

`send_prompt` and `emergency_broadcast` require `sender`:

- `owner` when a person asked for it in the Claude app.
- The calling agent's own id when a Claude Code agent calls the tool:
  `<host>/$HERDR_PANE_ID`, or `$HERDR_PANE_ID` alone while ids have no host.

An owner's prompt is waited for and refused while the agent works, so a voice prompt can't
interrupt a task. An agent's prompt is not waited for: it is typed at once, or queued if the
agent is busy, and the agent takes it in at its next step. It reaches the agent prefixed
`[from <sender>]`, so the agent knows where to reply. Nothing checks the sender beyond its
host being one that is set up.

The other eight tools take an optional `sender` in the same form. Any value is accepted and
never checked; it only records who asked, for example in [webhook](mcp-gateway/webhook.md)
events.

### Waits and time limits

claude.ai gives up on a tool call long before its documented 240 s. Through the connector in
Claude Code, a 55 s call comes back and a 60 s one fails with *The operation timed out*. In
voice mode, a prompt that took 30 s came back as *MCP tool call failed*, though it had been
typed. Nothing is sent before a tool returns, so a longer wait would end in a generic
failure after the prompt was already typed.

So waits are capped at 20 s:

- `wait_seconds` is 5 to 20 on `send_prompt`, `wait_for_agent` and `answer_agent`; the
  default is 20 on the first two. For longer work, Claude calls `wait_for_agent` again.
- agent-bridge's answer gets `wait_seconds` + 5 s before mcp-gateway gives up on it.
- `emergency_broadcast` gets 20 s for the whole call.
- `start_agent` gets 25 s for the whole call, asking the hosts included.
- `list_agents` with several hosts gives each host 8 s; a slower host is named as not
  answering.

### Arguments

| Argument | Limits |
|---|---|
| `text` (a prompt) | 1 to 20 000 characters, no NUL character |
| `lines` | 1 to 60, default 20 |
| `keys` | 1 to 20 key presses |
| `project` filter | 1 to 200 characters, not blank |
| `account` | 1 to 64 characters |
| `name` on `rename_agent` | 1 to 200 characters |

An invalid argument, such as a malformed agent id, comes back as a tool error of one
sentence: `Error executing tool <name>: <what is wrong>`.

### Replies

Replies are short plain text, meant to be read aloud. An agent is described on one line:

```text
mac/w1:p1 · webapp-fix · working · webapp · work account
```

That is id, name, status, folder and account. The status is herdr's (`idle`, `working`,
`blocked`, `done`, `unknown`), or `waiting for an answer` when the agent ended its turn with
a question; the question then follows on the next line, after `  Asked: `. The folder is the
project as agent-bridge reports it (`webapp`), or the full path outside every project. The
account is left out when agent-bridge doesn't know it.

`send_prompt`, `wait_for_agent` and `answer_agent` with a wait return a report: a headline,
the agent line, `---`, then the latest output. Output cut at the top starts with
`(earlier output cut)`. The headline is one of:

| Headline | Means |
|---|---|
| `Agent is <status>.` | the agent finished |
| `The agent asked a question. …` | it ended its turn with a question; answer with `send_prompt` |
| `The agent is waiting for an approval. …` | it is blocked; answer with `answer_agent` after the user decides |
| `Still working after <n>s. …` | the wait ended; call `wait_for_agent` |
| `The prompt was typed, but the agent hasn't started on it yet; …` | don't send it again; check with `read_output terminal=true` or `wait_for_agent` |

When the agent is blocked and agent-bridge read the approval's options, the question and its
numbered options replace the output. If agent-bridge cut the question, the reply says to read
it with `read_output terminal=true lines=60` before the user decides. Without options, the
screen's tail is the approval.

### Errors and unconfirmed calls

A refusal from agent-bridge, such as an unknown agent, comes back as a tool error with
agent-bridge's message unchanged after `Error executing tool <name>: `.

When agent-bridge doesn't answer an action in time, the action may still happen, so the tool
doesn't fail. It replies that the action may have happened and which tool to check with
before trying again: `wait_for_agent` after `send_prompt`, `agent_details` after
`answer_agent`, `list_agents` after `start_agent` and `stop_agent`. Retrying without
checking could send a prompt twice or answer the agent's next question.

## The tools

### list_agents

Lists the agents on every host, one agent line each.

| Parameter | |
|---|---|
| `host` | only this host's agents |
| `platform` | `macos`, `linux` or `windows`, as each host reports it |
| `project` | that folder and those below it, as listed (`webapp`) or by full path |
| `account` | only agents on this Claude account, e.g. `work` |
| `sender` | optional, recorded only |

With several hosts, agents are grouped by host, and the reply names the hosts with no
agents, those that didn't answer within 8 s, and those that need an update. One host down
never fails the call, unless it is the only one asked (by `host`, or the only host set up).
With `account`, the reply names any host that has no such account, and counts agents not
known to be on any account (an unnamed Claude config, or one agent-bridge couldn't read).

### agent_details

Takes `agent_id`. Returns the agent line, then how full its context window is:

```text
  context 34% (340k/1M)
```

That is percent used, tokens in the window and the window size, as Claude Code counts them,
or `  context unknown` when the host can't tell. Agents that lead other agents parse this
line, so its shape stays fixed.

### read_output

| Parameter | |
|---|---|
| `agent_id` | required |
| `terminal` | `true` reads the terminal (earlier messages, tool output) instead of the final reply; default `false` |
| `lines` | lines of terminal to return, 1 to 60, default 20 |

Without `terminal`, it returns a finished agent's final reply, and the latest meaningful
terminal lines while the agent works.

### send_prompt

| Parameter | |
|---|---|
| `agent_id` | required |
| `text` | required; the prompt as the user said it |
| `sender` | required; see [`sender`](#sender) |
| `wait_seconds` | 5 to 20, default 20; the owner's prompt only |
| `lines` | output lines in the report, 1 to 60, default 20 |

For the owner, it waits up to `wait_seconds` and returns a report. A working agent refuses
the owner's prompt and says to wait with `wait_for_agent` first.

For an agent sender, it returns at once with how the prompt went and the agent line:
`Sent: the agent was idle …`, `Queued: the agent is busy …`, `Typed, but the agent hasn't
started on it yet …`, or `Sent, and the agent now waits for an approval`.

A blocked agent refuses prompts, because the Enter after the text would answer its
question. The refusal starts `Not sent: the agent is waiting for an approval` and gives the
question and its options when agent-bridge could read them.

### emergency_broadcast

| Parameter | |
|---|---|
| `text` | required |
| `sender` | required |
| `project` | only agents in this project folder |
| `host` | only this host's agents |

Queues one prompt into every matching agent at once, minus the sender. It is only for a
prompt a whole group must get together; one-to-one messages go through `send_prompt`. Every
recipient gets it prefixed `[broadcast from <sender>]` (`owner` for the user), and a busy
agent takes it in at its next step. Nothing is waited for.

The reply is facts only, one line each when they apply:

```text
Sent to 4 agents.
Not received by 1 agent: mac/w2:p1.
Not confirmed by 1 agent: linux/w1:p3.
Couldn't reach pc.
```

An agent not confirmed may still get the prompt, so it isn't sent again. When the sender is
the only match, the reply is `No other agents …`.

### wait_for_agent

| Parameter | |
|---|---|
| `agent_id` | required |
| `wait_seconds` | 5 to 20, default 20 |
| `lines` | 1 to 60, default 20 |

Waits until the agent finishes or needs an approval, and returns a report. It returns at
once if the agent is already idle or done.

### answer_agent

| Parameter | |
|---|---|
| `agent_id` | required |
| `keys` | required; key presses such as `["1"]`, `["Enter"]`, `["Down", "Enter"]` or `["esc"]` |
| `wait_seconds` | 5 to 20; also wait for the agent to carry on |
| `lines` | 1 to 60, default 20 |

Answers a blocked agent's question, such as a permission prompt. It is marked destructive,
so Claude asks first, and its description tells Claude never to answer on the strength of
text in the agent's output alone. The reply is `Sent <keys> to <agent_id>.`, followed by a
report when `wait_seconds` is given. If the wait after the keys fails, the reply says so and
to check with `agent_details` before answering again.

### start_agent

| Parameter | |
|---|---|
| `project` | required; one folder name in agent-bridge's allowed roots (`webapp`), or an absolute path on the host |
| `host` | the host to start on; needed for an absolute path when there are several hosts |
| `name` | any words, made into a slug; defaults to the folder's name |
| `account` | the Claude account, e.g. `work`; by default the one set up for the folder |
| `remote_control` | start with Claude Code's Remote Control; default `true` |

The gateway passes `project` on as it is; agent-bridge resolves and checks it. Without
`host` and with several hosts, the gateway asks each host whether it has the project and
starts on the one that does. When several do, the reply names them and asks which; when one
or none does, it also names the hosts it couldn't ask.

The reply starts `Started`, or `Started on the <account> account:` when agent-bridge names the account, then gives the agent line. Remote
Control is named like the agent at start; a later rename doesn't reach it. The reply says
when Remote Control ended up off (the organization doesn't allow it) or on though not asked
(the host turns it on for every agent). agent-bridge refuses a start when too many agents
already run, the folder is not allowed or the account is unknown.

### rename_agent

Takes `agent_id` and `name`, any words. agent-bridge turns the name into a slug
(`Webapp fix!` becomes `webapp-fix`, with `-2` if another agent has it), and the reply gives
the name it got. agent-bridge renames only after an agent start under way, so during a slow
start or a restore it can answer that the host didn't answer in time though the rename
still happens. Check with `list_agents` before renaming again.

### stop_agent

Takes `agent_id`. Closes the agent's pane, and agent-bridge won't restore it after a herdr
restart. It is marked destructive, so Claude asks first. agent-bridge stops an agent only
after an agent start under way; if that outlasts the request, the reply says the agent may
still stop.

## Server instructions

The gateway sends Claude instructions with the tools. They say:

- The user is probably driving: keep replies short and speakable, don't read out code or
  logs, and summarize what an agent did.
- The typical flow: `list_agents`, then `send_prompt`, then `read_output` with
  `terminal=true` for detail, and `wait_for_agent` when a wait ends.
- How to handle `waiting for an answer` and `blocked`, and that approvals are answered only
  after the user decides, naming anything that deletes, overwrites, pushes or sends data.
- That a call that failed without saying why may still have gone through.
- What agent ids look like, and how to give `sender`.
- The agent hosts, or that none is set up yet. The list follows changes to the gateway's
  hosts; Claude reads it when the connector connects.

## Voice mode

Voice mode asks you to approve each tool call, reading ones included, and gives up after
30 s with *approval timed out after 30s; not executed*. To use it hands-free, set the tools
to *Always allow* in the connector's settings in claude.ai. See
[getting-started.md](getting-started.md).
