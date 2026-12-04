"""What runs in a pane, as herdr and the OS tell it, and whether Claude Code has a
conversation on disk: questions only, nothing is changed."""

import asyncio
from pathlib import Path, PureWindowsPath

import psutil

from agent_bridge.agents.policy.claude_args import session_id_in
from agent_bridge.agents.policy.claude_process import claude_process
from agent_bridge.herdr import Herdr, HerdrError
from agent_bridge.herdr.models import HerdrErrorCode, HerdrPane, ProcessInfo
from agent_bridge.saved.models import SavedAgent


async def _claude_exited(herdr: Herdr, pane: HerdrPane) -> bool | None:
    """Whether the pane's processes, read, don't include Claude Code; None when that can't be
    told."""
    try:
        info = await herdr.process_info(pane.pane_id)
    except HerdrError:
        return None
    if _unread(info):
        return None
    if claude_process(info) is not None:
        return False
    shell = info.shell_pid
    if shell is None or shell <= 0:
        return None
    # Stopped with ctrl-Z, it's no longer in the foreground, but still runs.
    jobs = await asyncio.to_thread(_claude_among_jobs, shell)
    return None if jobs is None else not jobs


def _claude_among_jobs_in_os(shell_pid: int) -> bool | None:
    """Whether a Claude Code process runs under the shell; None when it can't be told."""
    try:
        children = psutil.Process(shell_pid).children(recursive=True)
    except psutil.NoSuchProcess:
        return False
    except (psutil.Error, OSError):
        return None
    for child in children:
        try:
            # By its command line too: on macOS one started through a symlink is named after
            # the link's target, which for Claude Code's native install is its version.
            names = [child.name(), *child.cmdline()[:1]]
        except psutil.NoSuchProcess:
            continue
        except (psutil.Error, OSError):
            return None
        if any(
            PureWindowsPath(name).name.lower().removesuffix(".exe") == "claude"
            for name in names
        ):
            return True
    return False


# Looked up through the module so tests can stand in for the process table.
_claude_among_jobs = _claude_among_jobs_in_os


async def _idle_shell(herdr: Herdr, pane: HerdrPane) -> bool | None:
    """Whether the pane's shell runs nothing: its only foreground process is the shell itself,
    and no Claude Code runs among its jobs. False when something else runs in it, or herdr
    can't say or lists none, so an unknown pane is left alone. None, also falsy, when only
    the shell is in the foreground but a Claude Code may run among its jobs (stopped with
    ctrl-Z), so it may run a conversation."""
    try:
        info = await herdr.process_info(pane.pane_id)
    except HerdrError:
        return False
    shell = info.shell_pid
    processes = info.foreground_processes
    if not (
        shell is not None
        and shell > 0
        and processes
        and all(process.pid == shell for process in processes)
    ):
        return False
    return True if await asyncio.to_thread(_claude_among_jobs, shell) is False else None


async def _runs_by_command_line(
    herdr: Herdr, pane: HerdrPane, entry: SavedAgent
) -> bool:
    """Whether the Claude Code in a pane herdr doesn't show as an agent names `entry`'s
    conversation on its command line. What's read isn't kept: it may have exited by a later
    entry's turn, which reads it again."""
    try:
        info = await herdr.process_info(pane.pane_id)
    except HerdrError:
        return False
    return _names_conversation(info, entry)


def _names_conversation(info: ProcessInfo, entry: SavedAgent) -> bool:
    """Whether the Claude Code in a pane's process-info names `entry`'s conversation on its
    command line."""
    process = claude_process(info)
    argv = process.argv if process is not None else None
    return argv is not None and session_id_in(argv) == entry.session_id


# What `_status_now` gives for a pane herdr shows no agent in now: Claude Code has exited.
_NO_AGENT = "no agent"


async def _status_now(herdr: Herdr, pane: HerdrPane) -> str | None:
    """The status herdr gives `pane`'s agent now, or _NO_AGENT; None when herdr can't say, or
    the pane id is another terminal's."""
    try:
        agent = await herdr.get_agent(pane.pane_id)
    except HerdrError as error:
        return _NO_AGENT if error.code == HerdrErrorCode.AGENT_NOT_FOUND else None
    if agent.terminal_id != pane.terminal_id:
        return None
    if not agent.agent:
        return _NO_AGENT
    return agent.agent_status


async def _still_there(herdr: Herdr, pane: HerdrPane) -> bool:
    """Whether `pane`'s terminal is still open, after a close that failed: it may have timed
    out after going through, or what ran in it exited. True when herdr can't say."""
    try:
        panes = await herdr.list_panes()
    except HerdrError:
        return True
    return any(other.terminal_id == pane.terminal_id for other in panes)


def _unread(info: ProcessInfo) -> bool:
    """Whether a pane's process-info tells nothing of what runs in it: herdr couldn't be
    asked (none), or listed no foreground processes."""
    return not info.foreground_processes


def _hook_session(pane: HerdrPane) -> str | None:
    """The conversation herdr's hook gives for the pane, if any."""
    return pane.session_id(kind_checked=False)


def _has_conversation_on_disk(config_dir: Path | None, session_id: str) -> bool:
    """Whether Claude Code has a conversation `session_id` in that config: it keeps each at
    <config>/projects/<folder>/<id>.jsonl, the folder named after where it ran."""
    projects = (config_dir or Path.home() / ".claude") / "projects"
    try:
        return any(projects.glob(f"*/{session_id}.jsonl"))
    except OSError:
        # Can't tell: resuming is what a running agent with that id would want.
        return True


# Looked up through the module so tests can stand in for the disk.
_has_conversation = _has_conversation_on_disk
