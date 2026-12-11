# Claude configuration

agent-bridge starts each agent with a Claude Code config folder: Claude Code's default
one (`~/.claude` with `~/.claude.json`, what a plain `claude` uses) or another named by
`CLAUDE_CONFIG_DIR`. Each config holds one Claude login, its trusted folders and its
`settings.json`. This page covers which config an agent gets, how its folder gets
trusted, and what `agent-bridge setup` changes in the configs.

agent-bridge never writes to the default config. Everything below that it writes goes to
a separate config only. The variables named here are listed in
[configuration.md](configuration.md).

## Claude accounts

agent-bridge can start agents on more than one Claude login, e.g. a work subscription
for work projects and a personal one for the rest, picking the login from the project's
folder.

1. **Log in once in each config.** The default one is likely logged in already. For
   another, run `CLAUDE_CONFIG_DIR=~/.claude-agents claude`, log in, and quit. An alias
   such as `alias claude-agents='CLAUDE_CONFIG_DIR=$HOME/.claude-agents claude'` keeps
   using that login by hand easy.
2. **Name the accounts** in `AGENT_BRIDGE_ACCOUNTS`, as JSON: each with its config
   folder and the project folders it's for. Names are lower-case; paths are absolute.
   `"config_dir": null` means Claude Code's default config.

   ```json
   {
     "work": {"config_dir": null, "folders": ["/Users/me/projects/work"]},
     "personal": {"config_dir": "/Users/me/.claude-agents", "folders": ["/Users/me/projects/own"]}
   }
   ```

3. **Apply it.** With `agent-bridge setup`, pass it once as `--accounts`; re-runs keep
   it, and an empty value removes it:

   ```sh
   agent-bridge setup --accounts '{"work": {"config_dir": null, "folders": ["/Users/me/projects/work"]}}'
   ```

   In Windows PowerShell 5.1, write each `"` inside it as `\"`, as it drops them
   otherwise when it passes the value on. Remove it there with `--accounts=`, as it
   drops `''` too:

   ```powershell
   agent-bridge setup --accounts '{\"work\": {\"config_dir\": null, \"folders\": [\"C:\\Users\\me\\work\"]}}'
   ```

   By hand, add it to the env file in single quotes, with each `\` in a Windows path
   written as `\\\\`, and restart agent-bridge. A mistake stops startup with a line
   naming it, e.g.
   `AGENT_BRIDGE_ACCOUNTS (work.config): Extra inputs are not permitted`.
4. **Trust the default config's folders by hand.** An account with
   `"config_dir": null` gets no folder trusted automatically (see
   [Folder trust](#folder-trust)). Open `claude` once in each of its projects and
   accept, or starts there stop with `409 folder_not_trusted`.

### Which account an agent gets

A new agent gets, in this order:

1. the account the request names (`account` in `start_agent`, any case; in the Claude
   app, e.g. "start webapp on my personal account"). An unknown name is refused with
   `422 unknown_account`, listing the accounts;
2. else the account whose folders hold the agent's folder most closely;
3. else `AGENT_BRIDGE_CLAUDE_CONFIG_DIR`, or the default config when that is unset. It
   counts as the account with the same `config_dir`, if exactly one has it.

The agent starts with `CLAUDE_CONFIG_DIR` set to that config (none for the default
config), and the reply names the account, if it has one.

A listed agent's `account`, also for one started by hand, is the account whose
`config_dir` is the `CLAUDE_CONFIG_DIR` of its `claude` process (found with
`herdr pane process-info`; none set is the default config). Config folders are compared
on disk, so another spelling or a symlink of the same folder matches. It is `null` when
no account or several have that config, when the process can't be read or its
`CLAUDE_CONFIG_DIR` is relative, and without `AGENT_BRIDGE_ACCOUNTS`. Agents brought back
after a herdr restart come back on the config they ran on, or, when that couldn't be
read, the one their folder would get now (see [agent-restore.md](agent-restore.md)).

## Folder trust

Claude Code's folder-trust dialog ("Is this a project you created or one you trust?")
defaults to "No, exit", so a prompt sent into it would quit Claude. If the dialog shows
after a start, the start fails with `409 folder_not_trusted`, its message says what
would fix it, and the new workspace is closed.

Trust is per folder: trusting a folder above it, such as the one holding all your
projects, doesn't count.
So either trust each project folder once by hand (open `claude` in it and accept), or
let agent-bridge do it by setting both:

- `AGENT_BRIDGE_CLAUDE_CONFIG_DIR`: a separate Claude config for the agents, e.g.
  `~/.claude-agents`. Log in to it once; until then, starts under the trust root fail
  with `409 trust_refused` saying so;
- `AGENT_BRIDGE_TRUST_ROOT`: the folder under which new agents' folders are marked
  trusted. It is absolute, and never `/` or the home folder.

`agent-bridge setup` asks for both once (default `~/.claude-agents`, and the first
folder agents may start in); answer `-` to the first to skip both. See
[install.md](install.md).

Before each start under the trust root, agent-bridge sets
`projects[<folder>].hasTrustDialogAccepted` in `<config dir>/.claude.json`, the
config the agent starts with. The key is the folder's resolved path with `/`
separators (on Windows, with an upper-case drive letter, as Claude Code looks it up).
The file is written atomically and left alone when the folder is already trusted.

Limits:

- Only the exact folder being started is trusted, and only when it lies under the trust
  root.
- Never in the default config (`~/.claude.json`, `~/.claude/`). agent-bridge refuses to
  start with a trust root but no `AGENT_BRIDGE_CLAUDE_CONFIG_DIR`, or with one that is
  the default config, and refuses a start with `409 trust_refused` if a write would
  reach it anyway. Folders are compared on disk, not by spelling, so another letter case
  (macOS disks ignore case), a symlink, or a `.claude.json` linked to `~/.claude.json`
  is caught too.
- An account on the default config (`"config_dir": null`) gets nothing trusted: its
  folders must be trusted by hand.
- Restoring agents after a herdr restart trusts no folder: an agent whose folder Claude
  Code doesn't trust isn't brought back.

`agent-bridge uninstall` leaves the trust entries in place; they're ordinary Claude Code
trust entries.

## What setup installs in Claude configs

`agent-bridge setup` changes the `settings.json` of each separate config the agents use:
`AGENT_BRIDGE_CLAUDE_CONFIG_DIR` and each account's `config_dir`, once each. It never
changes the default config. Each change only warns when it fails: agents still start
without it. Re-running setup adds whatever a config lacks, so it brings a config up to
date, e.g. after adding an account.

| What | Added to `settings.json` | Gives | Without it |
|---|---|---|---|
| herdr's Claude hook | a `SessionStart` hook, via `herdr integration install claude` (only when agent-bridge restores agents) | the conversation each agent is in, also after `/clear` or `/resume`, so a restored agent resumes that one | a restored agent comes back as the conversation it started with, or its folder's latest |
| Status line relay | `statusLine.command` becomes `agent-bridge-statusline --then <base64 of the old command>` | the agent's context use (`context` in `agent_details`) | `context` is `null` |
| agent-bridge's hooks | `agent-bridge-hook` for `UserPromptSubmit`, `Stop` and `PermissionRequest`, with a 10 s timeout, beside any hooks already there | a finished agent's reply and question, and a blocked agent's approval, from Claude Code itself | they are read from the agent's screen |

The relay saves the numbers Claude Code gives its status line to
`<config dir>/agent-bridge/context/<session id>.json`, then runs the old status line with
the same input, so it looks the same. The hooks save each turn to
`<config dir>/agent-bridge/turns/<session id>.json`, and write only inside a herdr pane.
How these files are used is in [http-api.md](http-api.md).

`agent-bridge uninstall` puts the old status line command back and takes out only
agent-bridge's own hooks. herdr's hook stays, as it only reports to herdr; so does it
after `--no-agent-restore`.

### Agents on the default config

For agents on the default config, add these by hand to `~/.claude/settings.json`:

1. herdr's hook: run `herdr integration install claude`. Without it, when agent-bridge
   restores agents, setup warns and `agent-bridge check` notes it, and an agent started
   there by hand comes back as its folder's latest conversation.
2. The status line relay: set `statusLine.command` to the full path of
   `agent-bridge-statusline`, followed by `--then <URL-safe base64 of the old command>`
   if there was one.
3. agent-bridge's hooks: under `"hooks"`, add this entry to the `UserPromptSubmit`,
   `Stop` and `PermissionRequest` lists, beside any already there:

   ```json
   {"hooks": [{"type": "command", "command": "<full path of agent-bridge-hook>", "timeout": 10}]}
   ```

`agent-bridge-statusline` and `agent-bridge-hook` are installed beside `agent-bridge`.
For a separate config set up by hand, the same steps apply, with
`CLAUDE_CONFIG_DIR=<config dir>` before the herdr command.
