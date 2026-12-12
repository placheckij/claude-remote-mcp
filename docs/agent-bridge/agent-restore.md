# Agent restore

When herdr's server restarts, after a host restart or `herdr server stop`, every agent in it
ends. agent-bridge keeps a list of the Claude agents herdr runs and, once herdr's server is
back, starts them again: each in its folder, on its Claude account, with its arguments,
resuming its conversation. This page says what comes back, what doesn't, and how to prepare
for a restart. The exact decision rules close the page.

Restoring needs the herdr version named in
[Install](install.md#before-you-start).

## What comes back

- Every Claude agent that was running in herdr, including ones started by hand, each in a
  workspace of its own.
- Its account: the `CLAUDE_CONFIG_DIR` it ran with. If that couldn't be read, the account
  its folder would get now (see [Claude config](claude-config.md)).
- Its arguments, without the session flags, `--name`, `--print`, `--worktree`, `--from-pr`,
  `--teleport`, `--cloud`, a prompt typed on the command line, or an unknown flag followed
  by a word (it may be a prompt). The resumed conversation keeps its session name, also
  one a later `/rename` gave it.
- Its conversation: `--resume <session id>`. An agent never prompted has no conversation
  yet, so it starts fresh under the same `--session-id`. An agent with no known session id
  gets `--continue`, unless another saved agent shares its folder and account; then it
  starts a fresh conversation.

A restored agent is idle: no prompt is sent. Each conversation comes back once.

## What doesn't come back

- The turn a busy agent was in the middle of.
- What ran in panes that weren't Claude agents, and the agents' places in herdr's layout.
- An agent stopped through agent-bridge (`stop_agent`), nor its conversation from another
  entry until it runs again.
- An agent that had already disappeared before the restart and whose pane herdr didn't
  bring back in its folder.
- An agent whose folder Claude Code doesn't trust. The restore marks no folder trusted,
  even under the trust root.

The restore ignores `AGENT_BRIDGE_MAX_AGENTS` and the allowed roots: every agent that was
running comes back. [Security model](../security-model.md) covers why that is safe.

## How the list is kept

While `serve` runs, it saves every herdr pane running Claude Code to `agents.json`, beside
`state.json`, every 30 seconds: name, folder, `CLAUDE_CONFIG_DIR`, cleaned arguments,
session id, and pane and terminal ids. On macOS and Linux the file has mode 0600.
[Configuration](configuration.md) says where it is.

- An agent drops out after two saves in a row without it. The first save after a restore,
  and `save-agents`, count no misses.
- `stop_agent` drops the agent, and any other entry for its conversation, at once.
- A pane whose processes can't be read is left out of that save. An agent whose account
  can't be read keeps the account saved for it before.
- `start_agent` adds `--session-id <uuid>` (unless `AGENT_BRIDGE_CLAUDE_ARGS` already picks
  the conversation), so a new agent's conversation is known from its first save.
- An agent a restore couldn't start stays in the file, unchanged by the saves, until a later
  restore starts it or finds its conversation running elsewhere, or it is stopped through
  agent-bridge.

## When a restore runs

`serve` takes herdr's server as restarted when either holds:

- a saved agent's pane id is back with a new terminal id (herdr brings panes back under
  their ids, with new terminals);
- herdr answers for the first time since `serve` started, or again after its server
  wasn't running, and none of the saved agents' terminals is there.

Agents a restore couldn't start don't count in either check. When they are the only saved
agents, they are tried again whenever herdr answers for the first time since `serve`
started, or again after its server wasn't running.

The restore then goes through the saved agents one after another, in the file's order. A
restore cut short by an error runs again 30 seconds later.

## Before a planned restart

```sh
agent-bridge save-agents
```

saves the list right now instead of waiting up to 30 seconds. It counts no misses. With
restore off it saves nothing. Exit codes are in [Configuration](configuration.md).

## What setup changes in herdr

`agent-bridge setup` prepares herdr for the restore:

- **Turns herdr's own resume off.** herdr resumes agents itself, without their account or
  arguments. The restore keeps or replaces those it finds, but one that comes up after the
  restore ran would be a second copy. Setup adds `resume_agents_on_restore = false` under
  `[session]` on a line it marks with a comment, only if you haven't set the key yourself.
  It edits `HERDR_CONFIG_PATH`, else both `$XDG_CONFIG_HOME/herdr/config.toml` and
  `~/.config/herdr/config.toml` when they differ (on Windows `%APPDATA%\herdr\config.toml`
  in place of the second).
- **Installs herdr's Claude hook** (`herdr integration install claude`) in each
  non-default Claude config agent-bridge uses: `AGENT_BRIDGE_CLAUDE_CONFIG_DIR` and the
  accounts'. The hook tells herdr which conversation each agent is in, also after `/clear`
  or `/resume`. On the default `~/.claude`, install it yourself
  ([Claude config](claude-config.md)).

Without the hook, an agent `start_agent` started comes back as the conversation it was
started with (its `--session-id`), and one started by hand as the conversation its command
line named by id, else its folder's latest (or a fresh one, if another saved agent shares
its folder and account).

`--agent-restore` and `--no-agent-restore` are kept across setup re-runs unless you pass
one. Setup flags are in [Install](install.md).

## Turning it off

- `AGENT_BRIDGE_RESTORE_AGENTS=false` turns off the restore and the saving; `serve` then
  removes `agents.json`.
- `agent-bridge setup --no-agent-restore` does that, and also removes the marked herdr line
  (and the `[session]` header above it if nothing else is left under it), giving herdr its
  own resume back. `agent-bridge uninstall` removes the same line.
- Both leave herdr's Claude hook in place; it only reports to herdr.

If you turn off herdr's own resume by hand instead of through setup, set
`resume_agents_on_restore = false` in every herdr config the agents' server reads. Without
it, herdr resumes agents too, and one it brings back late can run twice.

## Limits

A conversation can still start twice when the restore doesn't see it running, for example:

- outside herdr;
- in a pane whose process can't be read and that herdr's hook gives no conversation for,
  outside its folder or not shown as a Claude agent;
- in a Claude Code stopped with ctrl-Z outside the shell herdr left;
- under `--continue` or `/resume` without the hook;
- when it's resumed by hand after the restore's last look.

An agent stopped through agent-bridge can come back in two cases: `agents.json` couldn't be
written at the stop and agent-bridge restarted before it could be; or, for its conversation
from another entry, neither herdr's hook nor its command line named that conversation.

## Reading the log

The restore logs one line per saved agent, naming it by name or folder, such as
`restored in <pane>, resuming <id>`, `still running in <pane>, left as it is`,
`not restored, and forgotten: …` or `not restored, kept for the next restart: …`. A line
that says a pane was closed names the pane and why. Where the logs are:
[Troubleshooting](../troubleshooting.md).

## Reference: decision rules

For each saved agent, in the file's order, the first rule that matches decides. "Kept for
the next restart" marks the entry as one the restore couldn't start. "The idle shell"
is a pane herdr brought back under the agent's pane id, in its folder, with no agent in it,
whose foreground is only the shell with no Claude Code among its jobs; a shell running
something else is never closed. A pane "runs its conversation" when herdr's hook says so,
or else its Claude Code command line names the session id.

1. **Stopped through agent-bridge** (the agent, or its conversation in another pane):
   forgotten.
2. **Its terminal is still there:** left as it is.
3. **Its conversation already runs** in a saved agent's pane or one restored so far:
   forgotten; the idle shell is closed.
4. **It had missed a save and herdr didn't bring its pane back** in its folder: forgotten.
5. **A pane runs its conversation** (herdr's own resume, one resumed by hand, or one herdr
   doesn't show as an agent yet): see step 6. When none is found but a Claude agent in its
   folder, with no conversation from the hook, has a process that can't be read: kept for
   the next restart; the idle shell is closed.
6. **That pane:**
   1. stopped through agent-bridge meanwhile: forgotten;
   2. nothing was read of it and whether Claude Code still runs there can't be told: kept
      for the next restart, the pane left;
   3. kept as the agent's pane, left as it is, when it runs with the saved arguments and
      account, herdr doesn't show it as an agent yet, it is busy (working, waiting for an
      approval, or a status herdr can't classify), or its process can't be read (or its
      account can't, with the saved arguments);
   4. Claude Code has exited from it: when herdr, asked again, can't say what runs there or
      still calls it busy, kept for the next restart; an idle shell there is closed and the
      agent started; any other process there is left and the agent kept for the next
      restart; if the pane is gone, the agent is started;
   5. otherwise (idle or done, with other arguments or another account): its status is read
      again; busy now, it is kept as the agent's; idle or done, it is closed and the agent
      started (if it can't be closed and is still there, it is kept as the agent's); no
      agent now, as in 4; status unreadable, it isn't closed, and if it is still there it
      is kept as the agent's.

   In 2 and 4, when this restore just closed a pane running the conversation, the agent is
   started anyway. In every "kept for the next restart" case above the idle shell is
   closed.
7. **No pane runs it, but the shell herdr left has a Claude Code stopped with ctrl-Z** (or
   that shell's jobs can't be read): kept for the next restart, the shell left. Otherwise
   the idle shell is closed.
8. **How it starts:** session id with a conversation on disk: `--resume <id>`; session id
   without one: `--session-id <id>`; no session id: `--continue`, or a fresh conversation
   if another saved agent shares its folder and account.
9. **Last look:** herdr's panes are listed again. A pane that appeared or changed since and
   runs its conversation is handled as in step 6. A Claude agent in its folder whose
   process can't be read and that the hook gives no conversation for: kept for the next
   restart, unless this restore just closed a pane running the conversation.
10. **Stopped through agent-bridge while the restore ran:** forgotten.
11. **Start** in a new workspace under its saved name, else its folder's (`-2`, `-3`, … if
    taken). If the start fails because Claude Code doesn't trust the folder: forgotten.
    Any other failure: kept for the next restart.
