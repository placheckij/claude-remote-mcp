# HTTP API

agent-bridge serves this API to the gateway; the gateway's MCP tools ([tools.md](../tools.md))
are built on it. Every route needs `Authorization: Bearer <AGENT_BRIDGE_TOKEN>`; a missing or
wrong token gets `401 unauthorized`. There are no documentation routes (`/docs`, `/redoc`,
`/openapi.json`). Settings named here are described in [configuration.md](configuration.md).

<!-- toc -->
**Contents**

- [Routes](#routes)
- [Prompts and waits](#prompts-and-waits)
- [Who can change which agent](#who-can-change-which-agent)
- [Limits](#limits)
- [Errors](#errors)
- [How the fields are derived](#how-the-fields-are-derived)
  - [Output](#output)
  - [Question](#question)
  - [Approval](#approval)
  - [Context](#context)
- [Reference: matching rules](#reference-matching-rules)
<!-- /toc -->

## Routes

| Route | Main herdr commands | Returns |
|---|---|---|
| `GET /info` | `--version` | the host |
| `GET /projects/{name}` | | `{"cwd"}` of a project folder |
| `GET /agents` | `agent list` | every agent |
| `GET /agents/{id}` | `agent get` | one agent, with `context` |
| `GET /agents/{id}/output?lines=&source=` | `agent get`, `agent read` | `{text, truncated, source}` ([Output](#output)) |
| `POST /agents/{id}/prompt` | `agent prompt` | a [prompt result](#prompts-and-waits) |
| `POST /agents/{id}/wait` | `agent wait` | a [prompt result](#prompts-and-waits) |
| `POST /agents/{id}/keys` | `agent send-keys` | `204` |
| `POST /agents` | `workspace create`, `agent start` | `201`, the agent |
| `PATCH /agents/{id}` | `agent rename`, `workspace rename`, `agent prompt` | the agent, `label`, `session_renamed` |
| `DELETE /agents/{id}` | `agent get`, `pane close` | `204` |

**`GET /info`**: `api_version` (2), `bridge_id` (from the state file), `name`
(`AGENT_BRIDGE_NAME`, or the hostname as a slug), `platform` (`darwin`, `linux` or `windows`),
`bridge_version`, `herdr_version` (`null` when herdr can't be run), `roots`, the `accounts`'
names and `max_agents`.

**`GET /projects/{name}`**: the folder `name` under the first allowed root that has it. A name
that is empty, `.`, or contains `..`, `~`, `/`, `\` or `:` is `404 project_not_found`, and so
is a folder that resolves outside the roots.

**An agent** is `{id, name, title, status, cwd, workspace_id, question, project, account,
context}`. `status` is herdr's (`idle`, `working`, `blocked`, `done`, …). `project` is `cwd`
under the closest allowed root, joined with `/` on every platform (`webapp/api`); `null` at a
root or outside the roots. `question` is the question a finished (`idle` or `done`) agent
ended its turn with ([Question](#question)), else `null`. `account` is the account whose
Claude config its Claude Code runs on, `null` when no single account has that config or it
can't be read ([claude-config.md](claude-config.md)). `context` is set only by
`GET /agents/{id}` ([Context](#context)). `GET /agents` lists agents in any folder.

**`POST /agents`** `{project, name?, account?, remote_control?}`: starts Claude Code in a new
workspace.

- `project` is a folder name, looked up as `/projects` does, or an absolute path under an
  allowed root. Any other relative path is `422 bad_project`; an absolute path outside the
  roots is `403 path_not_allowed`, one that isn't a folder `404 not_a_directory`.
- `account` (any case) defaults to the account holding the folder
  ([claude-config.md](claude-config.md)); an unknown one is `422 unknown_account`.
- `name` (by default the folder's name as given) becomes a name herdr accepts: lower-case
  ASCII letters, digits, `-` and `_`, starting with a letter (else `agent-` goes in front), at
  most 32 characters with a `-2`, `-3`, … suffix when a live agent has it
  (`Webapp fix!` → `webapp-fix`).
- The label is the name as given, case, `|`, `/` and `:` kept, on one line and without
  leading `-` (`N|Webapp:p1` stays `N|Webapp:p1`). It labels the workspace, and a given name
  names the session too: `--name <label>`, unless `AGENT_BRIDGE_CLAUDE_ARGS` has `--name`.
- The agent runs `claude` with `AGENT_BRIDGE_CLAUDE_ARGS`, in a workspace of its own.
- `remote_control: true` adds `--remote-control <label>`, so the session shows in the Claude
  app under that name. When
  `AGENT_BRIDGE_CLAUDE_ARGS` already has `--remote-control`, it isn't added again and every
  agent has it.
- The reply adds `account` and `remote_control` (`on`, `off`, or `blocked` when Claude Code
  showed "Remote Control is disabled by your organization's policy" within the 5 s the
  start watches for the trust dialog; the agent then runs without it).
- Refused with `409 agent_limit_reached` when herdr already runs `AGENT_BRIDGE_MAX_AGENTS`
  agents, in any folder, started by hand too. Folder-trust refusals (`409 folder_not_trusted`,
  `409 trust_refused`) are in [claude-config.md](claude-config.md); `502 agent_not_detected`
  means Claude Code didn't come up, twice.

**`PATCH /agents/{id}`** `{name}`: renames the agent and its workspace as `POST /agents`
names them (a suffix only when another live agent has the slug), and types
`/rename <label>` into its Claude Code, so the Claude app shows the new name. Not while the
agent works or waits for an approval: the text would be queued as a message, or its Enter
would answer the approval. The reply is the agent with `label` and `session_renamed`.

**`DELETE /agents/{id}`**: closes the agent's pane and drops it from the saved agents, so a
restore doesn't bring it back ([agent-restore.md](agent-restore.md)). A pane that isn't an
agent (a shell, a dev server) is `404 agent_not_found`.

Renames and stops wait for any start under way, a restore's included, so a slow start can
delay them past the gateway's timeout.

## Prompts and waits

`POST /agents/{id}/prompt` `{text, timeout_s?, lines?, sender?, message_type?}` and
`POST /agents/{id}/wait` `{timeout_s?, lines?, expect_change?}` return a prompt result:

| Field | Meaning |
|---|---|
| `agent` | the agent, with `question` (not for an agent's prompt) |
| `output` | as [Output](#output) gives it; `lines` limits screen text |
| `timed_out` | still working at the timeout; read it again or wait again |
| `unconfirmed` | the text was typed but the agent wasn't seen to start within 5 s; don't send it again |
| `delivery` | `waited`, `queued` or `sent` (below) |
| `approval` | `{question, options: [{key, label}], cut}` ([Approval](#approval)) when the agent ends `blocked` and its screen can be read, else `null` |

The timeout defaults to `AGENT_BRIDGE_PROMPT_TIMEOUT_MS` (10 minutes).

**The owner's prompt** (no `sender`): refused with `409 agent_busy` while another owner's
prompt to the agent runs or an agent's prompt to it is being handed over, and while it is
`working`. Refused with `409 agent_blocked` while it is `blocked`, since the Enter would answer
its question; the error carries `approval` when the screen can be read. Otherwise the text is
typed and the bridge waits until the agent is `idle`, `done` or `blocked`. `delivery` is
`waited`, and only a reply saved after the text was typed counts as its output.

**An agent's prompt** (`sender`, the sending agent's id such as `mac/w2:p1`): typed with
`[from <sender>] ` in front, without waiting for the turn; `timeout_s` and `lines` are
ignored.

- `delivery` is `queued` when the agent was busy (Claude Code takes it in at its next step),
  else `sent`.
- `agent` is as it was before, with `project` and `account`; `status: blocked` and `approval`
  if it went straight to an approval. `output` is empty.
- It returns once herdr sees the agent working or blocked, at most 5 s after typing.
- Agents' prompts to one agent are handed over one at a time. One sent while an owner's prompt
  is being typed first waits up to 5 s for that to start, and is refused with
  `409 agent_blocked` if it started on an approval.
- Refused with `409 agent_blocked` while `blocked`, as the owner's is.
- An error while checking that the typed text started is logged, not returned, so the text
  isn't sent twice.

**`message_type`**: `message` (default) or `emergency_broadcast`. A broadcast is handed over
as an agent's prompt is, also from the owner, with `[broadcast from <sender>] ` (`owner`
without a sender) in front.

**`/wait`** sends nothing. If the agent isn't `idle` or `done` when it starts, only a reply
saved from then on counts; otherwise the last saved reply does. `expect_change`, set right
after `/keys`, first waits up to 5 s (within the timeout) for the agent to start `working`.

**`POST /agents/{id}/keys`** `{keys}`: sends key presses to the agent, e.g. `["2"]` to pick a
`blocked` agent's second option. It doesn't check that the agent is blocked.

## Who can change which agent

Reading (`/agents`, `/output`, `/wait`) works for every herdr agent. `/prompt`, `/keys`,
`PATCH` and `DELETE` work only for agents whose folder (the pane's current folder, resolved)
is under `AGENT_BRIDGE_ALLOWED_ROOTS`; any other, or one whose folder is unknown, gets
`403 agent_not_allowed`, so a misheard id can't change an agent started by hand elsewhere.
`POST /agents` starts only under the roots too. Keep folders off limits by leaving them out of
the roots.

## Limits

Refused with `422` and FastAPI's `{"detail": …}` body:

- `{id}`: a herdr pane id, `w<letters/digits>:p<letters/digits>` (`w1:p1`).
- `text`: 1-20,000 characters, no NUL character. `project`: at least 1 character, no NUL.
- `timeout_s`: 1-3600. `lines`: 1-500, default 40 (`/output`, `/prompt`, `/wait`).
- `source`: `visible`, `recent` or `recent-unwrapped`.
- `keys`: 1-20 entries, no NUL. `name`: 1-200 characters. `account`: 1-64.
- `sender`: an agent id, `[<host>/]w…:p…`; the host is lower-case, starts with a letter and is
  at most 32 characters.

On Windows a prompt whose quoted herdr command line is over 32,766 characters (`"` and emoji
count twice) is `422 prompt_too_long`; any herdr call Windows refuses as too long is
`422 command_too_long`.

## Errors

Every refusal except request validation (422), unknown routes or methods (404, 405) and
internal errors (a plain 500) is `{"error": {"code", "message"}}`. The bridge's own messages
are written to be read aloud; herdr's are passed on as herdr wrote them.

| Status | Codes |
|---|---|
| 401 | `unauthorized` |
| 403 | `path_not_allowed`, `agent_not_allowed` |
| 404 | `agent_not_found`, `pane_not_found`, `project_not_found`, `not_a_directory` |
| 409 | `agent_busy`, `agent_blocked` (with `approval`), `agent_limit_reached`, `folder_not_trusted`, `trust_refused` |
| 422 | `bad_project`, `unknown_account`, `prompt_too_long`, `command_too_long` |
| 502 | `agent_not_detected`, every other herdr error (`server_not_running`, `herdr_not_found`, `cli_failed`, …) |
| 504 | `timeout`: a herdr call ran out of time (e.g. `agent start`, 60 s); the bridge's own waits time out without an error |

## How the fields are derived

agent-bridge's hooks keep the latest turn of each conversation on a hooked Claude config
([claude-config.md](claude-config.md)): working when a prompt is taken in, ended with the
final message, or `blocked`/`asking` with the tool and its command, file path or input, or
the picker's questions. The bridge looks in its default config, each account's and Claude
Code's default one, and takes the newest. Without a saved turn, everything comes from the
screen.

### Output

`source` is `reply` for a saved message, else `screen`.

- Without `source`, a finished agent whose saved turn ended with a message: that message.
  A prompt waits up to 2 s (checking every 0.1 s) for a turn that ended after the text was
  typed, since herdr can see the turn end before the hook saves it; a wait does the same for
  the turn under way when it started.
- A prompt's or wait's agent that finished without such a message (no hooks, an interrupted
  turn, a denied approval): the last `lines` lines after the last prompt (`❯`) on the visible
  screen, when there are any.
- Otherwise, and with any `source`, the screen's last `lines` meaningful lines: blank lines,
  the input box and what follows it dropped; herdr's history above the screen is read only
  for lines the screen lacks. `source=visible` reads the screen only, `recent` the screen then
  history, `recent-unwrapped` herdr's unwrapped history.
- Text over `AGENT_BRIDGE_MAX_OUTPUT_CHARS` (8000) keeps its end, `truncated: true`.

### Question

Only for `idle` or `done` agents: from the saved reply when there is one (for a prompt or
wait, as [Output](#output) picks it), else from herdr's last 60 unwrapped lines. Either way it
is a guess; herdr can't tell an agent waiting for an answer from one that finished.

### Approval

Read from the visible screen, and worded from the saved `blocked` or `asking` turn when the
screen shows that same dialog with its options. A tool's question is its name and, on the
next line, its `command` (Bash, PowerShell, …), its file path, or else its input as compact
JSON. A picker with one question gives that question. Options are the screen's when it has
them, else a picker's labels from the hook. Without either, `question` is the screen's last 15
non-blank lines and `options` is empty. `cut` is true when the question was shortened.
`GET /agents/{id}/output` of a blocked agent stays the screen.

### Context

`{percent, tokens, window}` as Claude Code last gave its status line, which agent-bridge's
status line relay saves ([claude-config.md](claude-config.md)). `null` until the status line
has rendered once, while Claude Code can't measure the window (early in a session, right
after `/compact`), when herdr doesn't know the conversation, and when the agent runs on a
config the bridge doesn't look in (see [How the fields are derived](#how-the-fields-are-derived)).

## Reference: matching rules

**Question.** The last line of the final message (wrapped lines joined) asks it when a `?`
ends a sentence in it (not one inside a URL). From the screen, the message is the last one
marked `⏺` or `●` after the last `❯` prompt and before the closing `✻` line; a line that
nearly fills the width goes on in the next. A `⎿` or `※` line right after the mark is a tool
call (no question); later, it ends the message. From a saved reply, markdown block marks and
emphasis are removed first. Over 300 characters, the question is cut to its last sentence
with a `?`, at most its last 300 characters.

**Screen approval.** The options are the last numbered block counting 1, 2, … up (a cursor
`❯`, `>` or `›` may precede one; a wrapped label is joined). The question is up to 6 lines
above it, up to the dialog's rule, without other rules (dashed, heavy, `-`) and `Tip:` lines,
at most its last 600 characters; `cut` is true when lines or characters were left out. A
numbered list in a `⏺`/`●` message whose mark is within those 6 lines is not an approval.

**Hook text.** Used only when the dialog's first line is the tool's (its name, or starts with
its name and a space; `Create file` or `Overwrite file` for Write, `Edit file` for Edit,
`Edit notebook` for NotebookEdit; a picker's header after the tick box) and the dialog shows
the text, whitespace runs aside:

- a command is the whole block between the dialog's two rules (a dialog with other than two
  rules is another one), wrapped mid-word or at a space;
- a file path, whole or relative to the agent's folder, is a line of its own;
- a picker's question, and each top-level string of any other tool's input (at least one), is
  a run of whole lines;
- a picker whose options can't be read from the screen gets the hook's labels numbered from
  1, only if each label is on a line of its own after the question, in order, bare or as
  `n. label`.

A tool's command, path or input over 4000 characters is left to the screen's approval, with
`cut: true`.
