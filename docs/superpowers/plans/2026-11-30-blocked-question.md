# Blocking question with agent_blocked Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `send_prompt` to a blocked agent returns the approval's question and options.

**Architecture:** agent-bridge parses the approval from the visible screen (`screen.py`) and
attaches it to every `agent_blocked` refusal and to a handed-over prompt that ends `blocked`.
mcp-gateway reads it and reports facts only; to an agent sender it adds one line naming the
agent-fleet skill.

**Tech Stack:** Python 3.11+, FastAPI + pydantic (agent-bridge), MCP SDK + httpx (mcp-gateway), pytest.

**Spec:** `docs/superpowers/specs/2026-11-30-blocked-question-design.md`

## Global Constraints

- Gateway text for an agent sender, verbatim: `Handle it as the agent-fleet skill says for a blocked agent.`
- Gateway headline, verbatim: `Not sent: the agent is waiting for an approval.`
- The gateway neither repeats nor overrides the skill: no "answer it", "pass it up" or "send again" advice to agent senders.
- herdr reads stay within the screen: `source="visible"` (blocked agents allow only that).
- Fallback when parsing fails: the last 15 non-blank screen lines, so the caller always sees something.
- Fixtures contain no personal names or paths: `/home/user/project`, `C:\Users\user\project`.
- An older bridge (no `approval`) or older gateway behaves as today; to an agent sender the gateway still adds the skill line.
- Test: `uv run --exact pytest` from the root.

## Review Focus

1. A screen read that fails while refusing (herdr error) → still `409 agent_blocked`, no approval, never a 502. Test in Task 2.
2. A long option label wrapped onto the next line → label comes back whole; an AskUserQuestion option's description line is not glued to its label. Test in Task 1.
3. Option text that itself contains `1. ` mid-line, or a numbered list in the agent's last message above the prompt → only the trailing option block counts. Test in Task 1.
4. A Windows (ConPTY) screen, where the cursor may render as `>` and messages start with `●` → same result as macOS. Test in Task 1.
5. Owner path where herdr itself refuses (`agent_blocked` from `agent prompt`) → `409 agent_blocked` with approval, not a 502. Test in Task 2.

---

### Task 1: Parse an approval from the screen

**Files:**
- Create: `agent-bridge/tests/screens/` fixtures (below)
- Modify: `agent-bridge/src/agent_bridge/schemas.py` (new models), `agent-bridge/src/agent_bridge/screen.py`
- Test: `agent-bridge/tests/test_screen.py`

**Interfaces:**
- Produces (schemas.py):
  - `class ApprovalOption(BaseModel): key: str; label: str` — `key` is the digit to press (`"1"`).
  - `class Approval(BaseModel): question: str; options: list[ApprovalOption]` — `question` holds the context lines (tool, command) and the question line, joined by `\n`; with `options == []` it is the fallback screen tail.
- Produces (screen.py): `def read_approval(snapshot: str) -> Approval` — never None.

- [ ] **Step 1: Capture real screens.** On each host make an agent block and save its raw visible screen (`herdr agent read <id> --source visible --format text`; on the Mac locally, on Linux/Windows by the route in memory `platform-test-agents`). Two kinds each: a permission prompt (start `claude --permission-mode default` and ask it to run e.g. `curl -sI https://example.com`) and an AskUserQuestion picker (ask it to ask you a multiple-choice question with the AskUserQuestion tool). Scrub names/paths, save as `agent-bridge/tests/screens/{macos,linux,windows}-{permission,picker}.txt`. If a host can't be reached, say so in the PR and note which fixtures are missing.

- [ ] **Step 2: Write the failing tests** in `test_screen.py`, loading fixtures with a `screen(name)` helper (`Path(__file__).parent / "screens" / f"{name}.txt"`):
  - `test_reads_a_permission_prompt[macos|linux|windows]`: `options[0] == ApprovalOption(key="1", label="Yes")`, last option label starts with `"No"`, `question` ends with the fixture's question line (e.g. `"Do you want to proceed?"`) and contains the command shown.
  - `test_reads_a_question_picker[...]`: option keys are `"1"`…`"N"` consecutive, labels are the option titles only (no description text), `question` contains the asked question.
  - `test_a_wrapped_option_label_comes_back_whole`: synthetic screen with a rule of width 60 and option 2's label filling the line and continuing on the next → one label, joined with a space.
  - `test_a_numbered_list_above_the_prompt_is_not_an_option`: agent message `"⏺ Plan:"`, `"  1. Build"`, `"  2. Test"`, then a permission prompt → options are the prompt's only.
  - `test_falls_back_to_the_screen_without_options`: screen with no numbered block → `options == []`, `question` is the last 15 non-blank lines.

- [ ] **Step 3: Run** `uv run --package claude-remote-mcp-agent-bridge pytest agent-bridge/tests/test_screen.py -v`. Expected: FAIL (`read_approval` not defined).

- [ ] **Step 4: Implement `read_approval`.** Work on raw lines, `rstrip`ped, blanks dropped (not `_content`, which may cut at the `❯ 1.` line). Option line: `^\s*(?:[❯>›]\s*)?(\d+)\.\s+(\S.*)$`. Take the last option line, walk up over option lines, indented non-option lines (descriptions or wraps) and rules, until a line that is none of these; the block must number `1..N` consecutively, else fall back. A non-option line right after an option line is a wrap (appended to the label) only if that option line filled the screen width (`width - WRAP_SLACK`, width from rules as in `last_question`); otherwise it is dropped as a description. `question`: up to 6 lines above the block, back to the nearest rule or message mark (`MESSAGE_MARKS`), stripped, capped at `MAX_QUESTION_CHARS * 2` from the end.

- [ ] **Step 5: Run** the same command. Expected: PASS.

- [ ] **Step 6: Commit** `git commit -m "agent-bridge: read a blocked agent's approval from its screen"`.

### Task 2: Bridge attaches the approval

**Files:**
- Modify: `agent-bridge/src/agent_bridge/errors.py`, `agent-bridge/src/agent_bridge/agents.py:200-265`, `agent-bridge/src/agent_bridge/schemas.py` (`PromptResult`), `agent-bridge/README.md:208`
- Test: `agent-bridge/tests/test_app.py`

**Interfaces:**
- Consumes: `read_approval`, `Approval` (Task 1).
- Produces:
  - `BridgeError(status, code, message, approval: Approval | None = None)`; the handler emits `{"error": {"code", "message", "approval"?}}`, `approval` as `model_dump()` and left out when None.
  - `PromptResult.approval: Approval | None = None`, set when `_send` ends `blocked`.
  - `AgentService._blocked(agent_id: str) -> BridgeError`: reads `herdr.read(agent_id, QUESTION_LINES, "visible")`, returns the 409 `agent_blocked` error with `BLOCKED_MESSAGE` and the approval; a `HerdrError` on the read gives the error without approval.

- [ ] **Step 1: Write the failing tests** (FakeRunner with `("agent", "read"): (0, <permission fixture>, "")`):
  - `test_a_blocked_agent_refuses_the_owner_with_its_approval`: status `blocked`, owner prompt → 409, `error["approval"]["options"][0] == {"key": "1", "label": "Yes"}`.
  - `test_a_blocked_agent_refuses_a_sender_with_its_approval`: same with `sender: "w2:p1"`.
  - `test_herdr_refusing_the_owners_prompt_is_agent_blocked`: status `idle`, `("agent", "prompt"): err("agent_blocked")` → 409 `agent_blocked` with approval (today a 502).
  - `test_herdr_refusing_an_agents_prompt_carries_the_approval`: extend the existing test at `test_app.py:1766` to assert `approval`.
  - `test_an_agents_prompt_that_leads_to_an_approval_returns_it`: sender path where `_until_started` sees `blocked` → 200, `body["approval"]["options"]` non-empty.
  - `test_a_refusal_whose_screen_cant_be_read_has_no_approval`: `("agent", "read"): err("pane_not_found")` → 409 `agent_blocked`, no `approval` key.
  - Existing `"answer_agent" in error["message"]` asserts stay.

- [ ] **Step 2: Run** `uv run --package claude-remote-mcp-agent-bridge pytest agent-bridge/tests/test_app.py -v -k "blocked or approval"`. Expected: the new tests FAIL.

- [ ] **Step 3: Implement.** Replace each `raise BridgeError(409, "agent_blocked", BLOCKED_MESSAGE)` in `prompt` and `_send` with `raise await self._blocked(agent_id)` (keep `from error` where present). In `prompt`, wrap the `_settle` call to turn a `HerdrError` with code `agent_blocked` into `await self._blocked(agent_id)`. In `_send`, when `started == "blocked"` after typing, set `approval = (await self._blocked(agent_id)).approval` on the result.

- [ ] **Step 4: Run** the full agent-bridge suite: `uv run --package claude-remote-mcp-agent-bridge pytest agent-bridge/tests -q`. Expected: PASS.

- [ ] **Step 5: Docs.** In the `POST /agents/{id}/prompt` row of `agent-bridge/README.md`, add: a `409 agent_blocked` carries `approval: {question, options: [{key, label}]}` when the screen could be read (options empty: `question` is the screen's last lines), and so does a result that ends `blocked`. Herdr's own refusal is a `409 agent_blocked` too.

- [ ] **Step 6: Commit** `git commit -m "agent-bridge: agent_blocked carries the agent's approval"`.

### Task 3: Gateway reports the approval

**Files:**
- Modify: `mcp-gateway/src/mcp_gateway/bridge.py` (`BridgeError`, `_request`), `mcp-gateway/src/mcp_gateway/replies.py` (`handed_over`, new `approval_text`), `mcp-gateway/src/mcp_gateway/tools.py` (`send_prompt`)
- Test: `mcp-gateway/tests/test_hosts.py` (next to the test at line 500)

**Interfaces:**
- Consumes: the bridge JSON from Task 2.
- Produces:
  - `bridge.BridgeError.approval: dict | None` (from `error.approval` when it is a dict), set in `_request`.
  - `replies.approval_text(approval: dict) -> str`: `question`, then one line per option `"{key}. {label}"`; with no options, `"Its screen shows:\n{question}"`.
  - `replies.SKILL_NOTE = "Handle it as the agent-fleet skill says for a blocked agent."`

- [ ] **Step 1: Write the failing tests** (fake bridge answers as in nearby tests):
  - `test_a_blocked_agent_tells_the_owner_its_approval`: 409 with approval → tool error text starts `"Not sent: the agent is waiting for an approval."`, contains the question and `"1. Yes"`, and not `"agent-fleet"`.
  - `test_a_blocked_agent_tells_a_sender_its_approval_and_the_skill`: same with an agent sender → also ends with `SKILL_NOTE`, and contains neither `"answer_agent"` nor `"read_output"`.
  - `test_an_old_bridge_refusal_still_names_the_skill_to_a_sender`: 409 `agent_blocked` without approval, agent sender → today's message plus `SKILL_NOTE`.
  - `test_an_old_bridge_refusal_to_the_owner_is_unchanged`: no approval, owner → exactly today's text.
  - Update the test at `test_hosts.py:500`: result `blocked` with approval → starts `"Sent, and the agent now waits for an approval."`, includes the options and `SKILL_NOTE`; without approval keeps today's `read_output` wording plus `SKILL_NOTE`.

- [ ] **Step 2: Run** `uv run --package claude-remote-mcp-gateway pytest mcp-gateway/tests/test_hosts.py -v -k "approval or blocked"`. Expected: the new tests FAIL.

- [ ] **Step 3: Implement.** In `send_prompt`'s `except BridgeError`, for `error.code == "agent_blocked"`: text is `"Not sent: the agent is waiting for an approval.\n" + approval_text(...)` when `error.approval`, else `str(error)`; append `"\n" + SKILL_NOTE` when `shown_sender` is set; raise `ToolError`. In `handed_over`, the blocked head becomes `"Sent, and the agent now waits for an approval.\n" + approval_text(...)` when `result.get("approval")`, then `SKILL_NOTE` either way (the head without approval keeps its `read_output` wording, before the note).

- [ ] **Step 4: Run** `uv run --exact pytest` from the root. Expected: PASS.

- [ ] **Step 5: Commit** `git commit -m "mcp-gateway: say what a blocked agent asks, and name the agent-fleet skill to agents"`.
