# HTTP API

agent-bridge serves this API to the gateway; the gateway's MCP tools ([tools.md](../tools.md))
are built on it. Every route needs `Authorization: Bearer <AGENT_BRIDGE_TOKEN>`; a missing or
wrong token gets `401 unauthorized`. There are no documentation routes (`/docs`, `/openapi.json`).
Settings named here are described in [configuration.md](configuration.md).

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

| Route | herdr | Returns |
|---|---|---|
| `GET /info` | `--version` | the host |
| `GET /projects/{name}` | | `{"cwd"}` of a project folder |
| `GET /agents` | `agent list` | every agent |
| `GET /agents/{id}` | `agent get` | one agent, with `context` |
| `GET /agents/{id}/output?lines=&source=` | `agent get`, `agent read` | `{text, truncated, source}` |
| `POST /agents/{id}/prompt` | `agent prompt` | a prompt result |
| `POST /agents/{id}/wait` | `agent wait` | a prompt result |
| `POST /agents/{id}/keys` | `agent send-keys` | `204` |
| `POST /agents` | `workspace create`, `agent start` | `201`, the agent |
| `PATCH /agents/{id}` | `agent rename`, `workspace rename` | the agent |
| `DELETE /agents/{id}` | `agent get`, `pane close` | `204` |

**`GET /info`**: `api_version` (2), `bridge_id` (from the state file), `name`
(`AGENT_BRIDGE_NAME`, or the hostname as a slug), `platform` (`darwin`, `linux` or `windows`),
`bridge_version`, `herdr_version` (`null` when herdr can't be run), `roots`, the `accounts`'
names and `max_agents`.

**`GET /projects/{name}`**: the folder `name` under the first allowed root that has it.
Anything but one folder name (`.`, `..`, `~`, `/`, `\`, `:`) is `404 project_not_found` too.

**An agent** is `{id, name, title, status, cwd, workspace_id, question, project, account}`.
`status` is herdr's (`idle`, `working`, `blocked`, `done`, …). `project` is `cwd` under the
closest allowed root, joined with `/` on every platform (`webapp/api`); `null` at a root or
outside the roots. `question` is the question a finished (`idle` or `done`) agent ended its
turn with, else `null`. `account` is the account whose Claude config its Claude Code runs on
([claude-config.md](claude-config.md)), `null` for any other config. `GET /agents/{id}` adds
`context`. `GET /agents` lists agents in any folder.

**`POST /agents`** `{project, name?, account?, remote_control?}`: starts Claude Code in a
new workspace. `project` is a folder name, looked up as `/projects` does, or an absolute path
under an allowed root. `account` defaults to the folder's. `name` (by default the folder's
name as given) becomes a name herdr accepts: lower-case ASCII, starting with a letter, at most
32 characters, `-2`, `-3`, … when a live agent has it (`Webapp fix!` → `webapp-fix`). The
reply adds `account` and `remote_control` (`on`, `off`, or `blocked` when the account's
organization turns Remote Control off). Refused at `AGENT_BRIDGE_MAX_AGENTS` running agents.

**`PATCH /agents/{id}`** `{name}`: renames the agent and its workspace, the name made as
`POST /agents` makes it; a suffix only when another live agent has it.

**`DELETE /agents/{id}`**: closes the agent's pane. A pane that isn't an agent (a shell, a
dev server) is `404`.

Renames and stops wait for any start under way, a restore's included, so a slow start can
outlast the request though the rename or stop still happens.

## Prompts and waits

`POST /agents/{id}/prompt` `{text, timeout_s?, lines?, sender?, message_type?}` and
`POST /agents/{id}/wait` `{timeout_s?, lines?, expect_change?}` return:

| Field | Meaning |
|---|---|
| `agent` | the agent, with `question` |
| `output` | as [Output](#output) gives it, `lines` long |
| `timed_out` | still working at the timeout; read it again or wait again |
| `unconfirmed` | the text was typed but the agent wasn't seen to start within 5 s; don't send it again |
| `delivery` | `waited`, `queued` or `sent` |
| `approval` | `{question, options: [{key, label}], cut}` when the agent ends `blocked`, else `null` |

The timeout defaults to `AGENT_BRIDGE_PROMPT_TIMEOUT_MS` (10 minutes).

**The owner's prompt** (no `sender`): refused with `409 agent_blocked` while the agent is
`blocked`, since the Enter would answer its question; the error carries `approval` when the
screen can be read. Refused with `409 agent_busy` while it is `working`, while another owner's
prompt to it runs, or while an agent's prompt to it is being typed. Otherwise the text is
typed and the bridge waits until the agent is `idle`, `done` or `blocked`. `delivery` is
`waited`, and only a reply saved after the prompt was sent counts as its output.

**An agent's prompt** (`sender`, the sending agent's id such as `mac/w2:p1`): typed with
`[from <sender>] ` in front, without waiting for the turn. `delivery` is `queued` when the
agent was busy (Claude Code takes it in at its next step) or `sent`; `agent` is as it was
before, with `status: blocked` and `approval` if it went straight to an approval; `output` is
empty. It returns once herdr sees the agent working (at most 5 s). Agents' prompts to one agent
are typed one at a time; one sent while an owner's prompt is being typed waits for that to
start. An error after the text was typed is logged, not returned, so it isn't sent twice.
Still refused while `blocked`.

**`message_type`**: `message` (default) or `emergency_broadcast`. A broadcast is handed over
as an agent's prompt is, also from the owner, with `[broadcast from <sender>] ` (`owner`
without a sender) in front.

**`/wait`** sends nothing. If a turn is under way when it starts, only a reply saved from then
on counts; otherwise the last saved reply does. `expect_change`, set right after `/keys`,
first gives the agent up to 5 s to leave its old state.

**`POST /agents/{id}/keys`** `{keys}`: answers a `blocked` agent's question, e.g. `["2"]`
for the second option.

## Who can change which agent

Reading (`/agents`, `/output`, `/wait`) works for every herdr agent. `/prompt`, `/keys`,
`PATCH` and `DELETE` work only for agents whose folder is under `AGENT_BRIDGE_ALLOWED_ROOTS`;
any other gets `403 agent_not_allowed`, so a misheard id can't change an agent started by
hand elsewhere. Keep folders off limits by leaving them out of the roots.

## Limits

Refused with `422` and FastAPI's `{"detail": …}` body:

- `{id}`: a herdr pane id, `w<letters/digits>:p<letters/digits>` (`w1:p1`).
- `text`: 1-20,000 characters, no NUL character.
- `timeout_s`: 1-3600. `lines`: 1-500, default 40 (`/output`, `/prompt`, `/wait`).
- `keys`: 1-20 entries, no NUL. `name`: 1-200 characters. `account`: 1-64.
- `sender`: an agent id, `[<host>/]w…:p…`.

On Windows a prompt whose quoted herdr command line is longer than Windows allows is
`422 prompt_too_long`; any other herdr call that long is `422 command_too_long`.

## Errors

Every refusal except request validation (422) and unknown routes or methods (404, 405) is
`{"error": {"code", "message"}}`. Messages are written to be read aloud.

| Status | Codes |
|---|---|
| 401 | `unauthorized` |
| 403 | `path_not_allowed`, `agent_not_allowed` |
| 404 | `agent_not_found`, `pane_not_found`, `project_not_found`, `not_a_directory` |
| 409 | `agent_busy`, `agent_blocked` (with `approval`), `agent_limit_reached`, `folder_not_trusted`, `trust_refused` |
| 422 | `bad_project`, `unknown_account`, `prompt_too_long`, `command_too_long` |
| 502 | `agent_not_detected` (Claude Code didn't come up, twice), every other herdr error (`server_not_running`, `herdr_not_found`, …) |
| 504 | `timeout` (a herdr call other than the prompt's or wait's own wait) |

## How the fields are derived

agent-bridge's hooks save each turn of an agent on a hooked Claude config to
`<config dir>/agent-bridge/turns/<session id>.json`: working when a prompt is taken in, ended
with the final message, or `blocked`/`asking` with the tool's input or the picker's questions
([claude-config.md](claude-config.md)). Without a saved turn, everything comes from the screen.

### Output

- Without `source`, a finished agent whose saved turn ended with a message: that message,
  `source: "reply"`. A prompt waits up to 2 s (checking every 0.1 s) for a turn that ended
  after it was sent, since herdr can see the turn end before the hook saves it; a wait does
  the same for its own turn.
- A prompt's or wait's finished turn with no such message (an interrupted turn, a denied
  approval): the lines after the last prompt (`❯`) on screen.
- Otherwise the screen's last `lines` meaningful lines (`source: "screen"`): blank lines, the
  input box and what follows it dropped; herdr's history above the screen is read only for
  lines the screen lacks. `source=visible` reads the screen only, `recent` the screen then
  history, `recent-unwrapped` herdr's unwrapped history.
- Text over `AGENT_BRIDGE_MAX_OUTPUT_CHARS` (8000) keeps its end, `truncated: true`.

### Question

Only for `idle` or `done` agents: from the saved reply when there is one (for a prompt or
wait, one from its own turn), else from the last 60 lines of the screen. Either way it is a
guess; herdr can't tell an agent waiting for an answer from one that finished.

### Approval

Read from the visible screen, and worded from the saved `blocked` or `asking` turn when the
screen shows that same dialog. A tool's question is its name and, on the next line, its
command (Bash, PowerShell), its file path, or its input as compact JSON. A picker with one
question gives that question. Options are always the screen's when it has them. Without an
option block, `question` is the screen's last 15 lines and `options` is empty.
`GET /agents/{id}/output` of a blocked agent stays the screen.

### Context

`{percent, tokens, window}` as Claude Code last gave its status line, which
`agent-bridge-statusline` saves to `<config dir>/agent-bridge/context/<session id>.json`.
`null` until the status line has rendered once, while Claude Code can't measure the window
(early in a session, right after `/compact`), and when herdr doesn't know the conversation.

## Reference: matching rules

**Question.** The last paragraph of the final message asks it when a `?` ends a sentence in
it (not one inside a URL). From the screen, the message is the last one marked `⏺` or `●`
after the last `❯` prompt and before the closing `✻` line, its wrapped lines joined; a `⎿`
line right after the mark is tool output, not a message. From a saved reply, markdown block
marks and emphasis are removed first. Over 300 characters, the question is cut to its last
sentence with a `?`.

**Screen approval.** The options are the last numbered block counting 1, 2, … up (a cursor
`❯`, `>` or `›` may precede one; a wrapped label is joined). The question is up to 6 lines
above it, up to the dialog's rule, without dashed rules and `Tip:` lines, at most 600
characters; `cut` is true when lines or characters were left out. A numbered list inside a
`⏺`/`●` message is not an approval.

**Hook text.** Used only when the dialog's first line is the tool's (its name, or its name and
a space; `Create file` or `Overwrite file` for Write, `Edit file` for Edit, `Edit notebook`
for NotebookEdit; a picker's header after the tick box) and the dialog shows the text,
whitespace runs aside:

- a command is the whole block between the dialog's two rules (a dialog with other than two
  rules is another one), wrapped mid-word or at a space;
- a file path, whole or relative to the agent's folder, is a line of its own;
- a picker's question, and each string of any other tool's input, is a run of whole lines;
- a picker whose options can't be read from the screen gets the hook's labels numbered from
  1, only if each label is on a line of its own after the question, bare or as `n. label`.

Text over 4000 characters is left to the screen's approval, with `cut: true`.
