"""Starting Claude Code in a new workspace, and refusing a folder it doesn't trust."""

import asyncio
import contextlib
from collections.abc import Sequence

from agent_bridge.herdr.client import Herdr, HerdrError
from agent_bridge.herdr.models import HerdrAgent, HerdrErrorCode, Started

SHELL_READY_TIMEOUT_S = 15
SHELL_READY_POLL_S = 0.5
TRUST_DIALOG_TEXT = "Yes, I trust this folder"
# What Claude Code shows at startup when the account's organization turns Remote Control
# off; the session then runs without it. Short, so a narrow pane doesn't wrap it.
REMOTE_CONTROL_BLOCKED_TEXT = "Remote Control is disabled"


async def start_agent(
    herdr: Herdr,
    name: str,
    cwd: str,
    env: dict[str, str],
    agent_args: Sequence[str],
    *,
    timeout_ms: int = 60_000,
    notice: str | None = None,
    label: str | None = None,
) -> Started:
    """Create a workspace in `cwd`, labelled `label` (by default `name`), and start Claude
    Code in its root pane. With `notice`, also say whether Claude Code showed that text
    while the trust dialog was looked for."""
    created = await herdr.create_workspace(cwd, label or name, env)
    workspace_id = created.workspace.workspace_id
    pane_id = created.root_pane.pane_id
    untrusted = HerdrError(
        HerdrErrorCode.FOLDER_NOT_TRUSTED, f"Claude Code does not trust {cwd}"
    )
    try:
        try:
            started = await _start_when_shell_ready(
                herdr, name, pane_id, timeout_ms, agent_args
            )
        except HerdrError as error:
            # On Windows herdr calls an agent on the trust dialog blocked, so the start
            # fails as not ready during startup.
            if error.code != HerdrErrorCode.AGENT_NOT_READY:
                raise
            try:
                shown = await _on_screen(herdr, pane_id, TRUST_DIALOG_TEXT)
            except HerdrError:
                raise error from None  # the start's failure, not the probe's
            if shown == TRUST_DIALOG_TEXT:
                raise untrusted from error
            raise
        # On macOS herdr reports the agent ready while Claude's folder-trust dialog is
        # on screen, and that dialog defaults to "No, exit": a prompt sent now would
        # quit Claude. Refuse instead of leaving a trap. The notice is looked for in the
        # same wait, so it costs no extra time.
        shown = await _on_screen(herdr, pane_id, TRUST_DIALOG_TEXT, notice)
        if shown == TRUST_DIALOG_TEXT:
            raise untrusted
    except BaseException:
        # Also on cancellation; shielded so the close itself isn't cancelled, and a
        # failing close must not replace the reason the start failed.
        with contextlib.suppress(Exception):
            await asyncio.shield(herdr.close_workspace(workspace_id))
        raise
    return Started(started, notice is not None and shown == notice)


async def _start_when_shell_ready(
    herdr: Herdr, name: str, pane_id: str, timeout_ms: int, agent_args: Sequence[str]
) -> HerdrAgent:
    # A fresh pane's shell is still starting up, and herdr refuses `agent start`
    # with agent_pane_busy until it considers the shell available; seen to take
    # several seconds with a heavy zsh config.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + SHELL_READY_TIMEOUT_S
    while True:
        try:
            return await herdr.start_in_pane(name, pane_id, timeout_ms, agent_args)
        except HerdrError as error:
            if error.code != HerdrErrorCode.AGENT_PANE_BUSY or loop.time() >= deadline:
                raise
        await asyncio.sleep(SHELL_READY_POLL_S)


async def _on_screen(herdr: Herdr, pane_id: str, *texts: str | None) -> str | None:
    """The first of `texts` that shows up on the pane's screen within 5 s, else None.
    The trust dialog comes first, so it wins when both are on screen. Each text must be
    plain words: several are matched as one regular expression."""
    wanted = [text for text in texts if text]
    try:
        result = await herdr.wait_output(pane_id, wanted, 5000)
    except HerdrError as error:
        if error.code == HerdrErrorCode.TIMEOUT:
            return None
        raise
    read = result.read.text if result.read is not None else None
    screen = f"{result.matched_line or ''}\n{read or ''}"
    # A match herdr doesn't describe is taken as the first text, as before notices.
    return next((text for text in wanted if text in screen), wanted[0])
