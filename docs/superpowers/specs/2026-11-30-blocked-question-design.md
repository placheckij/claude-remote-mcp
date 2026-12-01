# send_prompt: the blocking question with agent_blocked (#171)

When `send_prompt` meets an agent waiting on an approval, the reply carries the question and
its options, so the caller can get it decided without a separate `read_output`.

## Decisions

- **Bridge reads the approval.** On every `agent_blocked` refusal (its own checks and herdr's)
  and on a handed-over prompt that ends `blocked`, it reads the screen and adds the approval:
  the tool and command shown, the question, and the numbered options with their keys.
- **Parsing.** The last block of numbered options, and the question line above it. When that
  fails, the last ~15 screen lines instead, so the caller always sees what is asked.
  Fixtures are real screens from macOS, Linux and Windows: a permission prompt and the
  AskUserQuestion picker.
- **Gateway reports facts only.** "Not sent: the agent is waiting for an approval", the
  question and the options, the same for the owner and an agent sender. What to do with it
  is the caller's instructions' to say (the server instructions for the owner, the agent's
  own skills for an agent); the gateway neither repeats nor overrides them, nor names a
  skill.
- **Caller resends.** The gateway holds no message and sends nothing after the answer.

## Non-goals

- No check on who calls `answer_agent`; `sender` is self-declared.
- `list_agents`/`agent_details` don't show a blocked agent's question.

## Compatibility

An older gateway ignores the new field and shows today's message. An older bridge sends no
approval; the gateway then shows the owner today's message, and an agent sender "Not sent:
the agent is waiting for an approval; read it with read_output." (today's message tells it to
answer with answer_agent, which is not an agent's call).
