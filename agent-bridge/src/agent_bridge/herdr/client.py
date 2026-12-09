"""Thin async wrapper around the herdr CLI.

Herdr is the source of truth for agents; this module only shells out to it and
parses its JSON envelopes (`{"result": ...}` or `{"error": {"code", "message"}}`).
"""

import asyncio
import json
import subprocess
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from agent_bridge.herdr.models import (
    AgentAnswer,
    AgentList,
    HerdrAgent,
    HerdrErrorCode,
    HerdrPane,
    OutputMatch,
    PaneList,
    ProcessInfo,
    ProcessInfoAnswer,
    PromptAnswer,
    ServerStatus,
    WorkspaceCreated,
)
from agent_bridge.infra.platform import NO_WINDOW, Os, current

Answer = TypeVar("Answer", bound=BaseModel)

Runner = Callable[[Sequence[str]], Awaitable[tuple[int, str, str]]]

WINDOWS = current() is Os.WINDOWS
# Windows hands a program its arguments as one command line of at most 32,767 UTF-16
# units, the closing NUL included. Python quotes the arguments into it, so a `"` takes two
# (`\"`), and so does an emoji: a 20,000-character prompt of quotes doesn't fit.
WINDOWS_COMMAND_LINE_MAX = 32_766
# What Windows reports for a longer one, as a FileNotFoundError.
ERROR_FILENAME_EXCED_RANGE = 206


def command_line_length(argv: Sequence[str]) -> int:
    """How many of Windows' command-line units `argv` takes once quoted."""
    return len(subprocess.list2cmdline(argv).encode("utf-16-le")) // 2


class HerdrError(Exception):
    def __init__(self, code: HerdrErrorCode | str, message: str):
        super().__init__(f"{code}: {message}")
        # A code agent-bridge doesn't know stays as herdr said it.
        try:
            self.code: HerdrErrorCode | str = HerdrErrorCode(code)
        except ValueError:
            self.code = code
        self.message = message


async def subprocess_runner(argv: Sequence[str]) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=NO_WINDOW,
    )
    try:
        stdout, stderr = await proc.communicate()
    except asyncio.CancelledError:
        # The caller gave up (e.g. the HTTP client disconnected); don't leave herdr running.
        proc.kill()
        await proc.wait()
        raise
    return (
        proc.returncode or 0,
        stdout.decode(errors="replace"),
        stderr.decode(errors="replace"),
    )


@dataclass
class Herdr:
    binary: str = "herdr"
    runner: Runner = subprocess_runner

    async def _run(self, *args: str) -> str:
        try:
            code, stdout, stderr = await self.runner([self.binary, *args])
        except FileNotFoundError as error:
            if getattr(error, "winerror", None) == ERROR_FILENAME_EXCED_RANGE:
                raise HerdrError(
                    HerdrErrorCode.COMMAND_TOO_LONG,
                    "herdr could not be run: its command line is longer than Windows allows.",
                ) from None
            raise HerdrError(
                HerdrErrorCode.HERDR_NOT_FOUND,
                f"herdr was not found at {self.binary}. Install it, or set "
                "AGENT_BRIDGE_HERDR_BIN to its full path.",
            ) from None
        except OSError as error:
            raise HerdrError(
                HerdrErrorCode.HERDR_NOT_RUNNABLE, f"herdr could not be run: {error}"
            ) from None
        if code != 0:
            # herdr writes its {"error": ...} envelope to stderr; older paths use stdout.
            # A herdr killed mid-call (agent-bridge restarting) may write nothing at all.
            said = stderr.strip() or stdout.strip()
            raise (
                _parse_error(stderr)
                or _parse_error(stdout)
                or HerdrError(
                    HerdrErrorCode.CLI_FAILED,
                    said
                    or f"herdr {_command(args)} exited with code {code} and said nothing.",
                )
            )
        return stdout

    async def _answer(self, model: type[Answer], *args: str) -> Answer:
        """herdr's answer to `args`, as `model`. One that doesn't fit it is a bad_output
        HerdrError."""
        return self._validate(model, await self._json(*args), _command(args))

    @staticmethod
    def _validate(model: type[Answer], answer: object, command: str) -> Answer:
        try:
            return model.model_validate(answer)
        except ValidationError as error:
            # Where it went wrong, never what herdr put there: that may be a prompt or a path.
            where = ", ".join(
                dict.fromkeys(
                    ".".join(map(str, found["loc"])) or "the answer"
                    for found in error.errors()
                )
            )
            raise _lacks(command, where) from None

    async def _json(self, *args: str) -> dict:
        stdout = await self._run(*args)
        if (
            not stdout.strip()
        ):  # some commands (e.g. `pane run`) print nothing on success
            return {}
        try:
            envelope = json.loads(stdout)
        except ValueError:
            first_line = stdout.strip().splitlines()[0][:200]
            raise HerdrError(
                HerdrErrorCode.BAD_OUTPUT,
                f"herdr answered with something other than JSON: {first_line}",
            ) from None
        if "error" in envelope:
            raise HerdrError(envelope["error"]["code"], envelope["error"]["message"])
        if "result" not in envelope:
            raise _lacks(_command(args), "result")
        return envelope["result"]

    async def version(self) -> str:
        """herdr's version, e.g. "0.9.5" from `herdr 0.9.5`."""
        return (await self._run("--version")).strip().removeprefix("herdr").strip()

    async def server_status(self) -> ServerStatus:
        """`herdr status server --json`: whether its server is `running`, its `version`, and
        `restart_needed` (herdr 0.8: another version than this herdr; from 0.9: one this herdr
        can't work with)."""
        stdout = await self._run("status", "server", "--json")
        try:
            status = json.loads(stdout)
        except ValueError:
            status = None
        if not isinstance(status, dict):
            raise HerdrError(
                HerdrErrorCode.BAD_OUTPUT,
                f"herdr's server status isn't a JSON object: {stdout.strip()[:200]}",
            )
        return self._validate(ServerStatus, status, "status server")

    async def list_agents(self) -> list[HerdrAgent]:
        return (await self._answer(AgentList, "agent", "list")).agents

    async def list_panes(self) -> list[HerdrPane]:
        return (await self._answer(PaneList, "pane", "list")).panes

    async def get_agent(self, target: str) -> HerdrAgent:
        return (await self._answer(AgentAnswer, "agent", "get", target)).agent

    async def process_info(self, pane_id: str) -> ProcessInfo:
        """The pane's foreground processes, each with its pid, name and argv0; none if herdr
        doesn't say."""
        answer = await self._answer(
            ProcessInfoAnswer, "pane", "process-info", "--pane", pane_id
        )
        return answer.process_info or ProcessInfo()

    async def read(self, target: str, lines: int, source: str = "recent") -> str:
        """Read terminal text. While the agent is working or blocked herdr can only capture
        the visible screen, which is then what callers get (it holds the live question)."""
        try:
            return await self._read(target, lines, source)
        except HerdrError as error:
            if error.code != HerdrErrorCode.AGENT_NOT_IDLE or source == "visible":
                raise
            return await self._read(target, lines, "visible")

    async def _read(self, target: str, lines: int, source: str) -> str:
        return await self._run(
            "agent",
            "read",
            target,
            "--lines",
            str(lines),
            "--source",
            source,
            "--format",
            "text",
        )

    async def prompt(
        self, target: str, text: str, timeout_ms: int | None
    ) -> HerdrAgent | None:
        """Submit a prompt and wait until the agent settles (idle, done or blocked). With no
        timeout, only submit it and return at once; then the result may be empty."""
        args: tuple[str, ...] = ("agent", "prompt", target, text)
        if timeout_ms is not None:
            args += ("--wait", "--timeout", str(timeout_ms))
        if WINDOWS:
            length = command_line_length([self.binary, *args])
            if length > WINDOWS_COMMAND_LINE_MAX:
                raise HerdrError(
                    HerdrErrorCode.PROMPT_TOO_LONG,
                    f"The prompt is too long to hand to herdr on Windows: quoted, its command "
                    f"line takes {length:,} characters and Windows allows "
                    f"{WINDOWS_COMMAND_LINE_MAX:,}. Double quotes, backslashes before them and "
                    "emoji count twice. "
                    "Send it in shorter parts.",
                )
        return (await self._answer(PromptAnswer, *args)).agent

    async def wait(
        self, target: str, timeout_ms: int, until: Sequence[str] = ()
    ) -> HerdrAgent:
        """Wait for one of `until`, or by default until the agent settles (idle, done, blocked)."""
        until_args = [arg for status in until for arg in ("--until", status)]
        result = await self._answer(
            AgentAnswer,
            "agent",
            "wait",
            target,
            *until_args,
            "--timeout",
            str(timeout_ms),
        )
        return result.agent

    async def send_keys(self, target: str, keys: Sequence[str]) -> None:
        await self._json("agent", "send-keys", target, *keys)

    async def rename_agent(self, target: str, name: str) -> HerdrAgent:
        return (await self._answer(AgentAnswer, "agent", "rename", target, name)).agent

    async def rename_workspace(self, workspace_id: str, label: str) -> None:
        await self._json("workspace", "rename", workspace_id, label)

    async def create_workspace(
        self, cwd: str, label: str, env: dict[str, str]
    ) -> WorkspaceCreated:
        env_args = [
            arg for key, value in env.items() for arg in ("--env", f"{key}={value}")
        ]
        return await self._answer(
            WorkspaceCreated,
            "workspace",
            "create",
            "--cwd",
            cwd,
            "--label",
            label,
            "--no-focus",
            *env_args,
        )

    async def close_workspace(self, workspace_id: str) -> None:
        await self._json("workspace", "close", workspace_id)

    async def start_in_pane(
        self, name: str, pane_id: str, timeout_ms: int, agent_args: Sequence[str]
    ) -> HerdrAgent:
        answer = await self._answer(
            AgentAnswer,
            "agent",
            "start",
            name,
            "--kind",
            "claude",
            "--pane",
            pane_id,
            "--timeout",
            str(timeout_ms),
            "--",
            *agent_args,
        )
        return answer.agent

    async def wait_output(
        self, pane_id: str, match: Sequence[str], timeout_ms: int
    ) -> OutputMatch:
        """Wait until the pane's visible screen shows `match`: one text is matched as it is,
        several as one regular expression of plain words."""
        pattern = (
            ("--match", match[0]) if len(match) == 1 else ("--regex", "|".join(match))
        )
        return await self._answer(
            OutputMatch,
            "pane",
            "wait-output",
            pane_id,
            "--source",
            "visible",
            *pattern,
            "--timeout",
            str(timeout_ms),
        )

    async def close_pane(self, pane_id: str) -> None:
        await self._json("pane", "close", pane_id)


def _command(args: Sequence[str]) -> str:
    """The herdr command `args` run, e.g. `agent list`."""
    return " ".join(args[:2])


def _lacks(command: str, where: str) -> HerdrError:
    return HerdrError(
        HerdrErrorCode.BAD_OUTPUT,
        f"herdr's answer to {command} lacks what the bridge reads: {where}",
    )


def _parse_error(stdout: str) -> HerdrError | None:
    try:
        error = json.loads(stdout)["error"]
    except (ValueError, KeyError, TypeError):
        return None
    return HerdrError(error["code"], error["message"])
