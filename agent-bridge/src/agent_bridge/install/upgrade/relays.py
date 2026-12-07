"""The status line relay and agent-bridge's hooks, out of the Claude configs that run them while
Windows upgrades."""

import json
import os
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_bridge.context.relay import RELAY
from agent_bridge.install import claude_hooks, statusline
from agent_bridge.install.common import Refused
from agent_bridge.turns.hook import HOOK

if TYPE_CHECKING:
    from agent_bridge.install.upgrade.discover import Install
    from agent_bridge.install.upgrade.host import System

# How long the upgrade waits for status line renders and hooks under way to end, in seconds:
# most take a few seconds, but a slow status line on a busy host was seen to take almost two
# minutes.
RELAY_WAIT = 300
RELAY_POLL = 2

Paused = statusline.Paused | claude_hooks.Paused


@dataclass
class Relays:
    """The status line relay and agent-bridge's hooks, out of the Claude configs that run them
    from `install` while it is upgraded (Windows)."""

    system: "System"
    install: "Install"
    paused: list[Paused] = field(default_factory=list)

    def pause(self) -> None:
        """Takes the relay and the hooks out, then waits for the renders and hooks under way to
        end. Refused, with the configs put back, when a config can't be changed or the programs
        don't end in time."""
        for config in self.system.relay_configs():
            try:
                self._pause(
                    config,
                    "agent-bridge's status line relay",
                    statusline.pause,
                    "Windows can't replace its files while it runs. It goes back before setup.",
                )
                self._pause(
                    config,
                    "agent-bridge's hooks",
                    claude_hooks.pause,
                    "Windows can't replace their files while they run. They go back before setup.",
                )
            except ValueError as error:
                # Claude Code can't read it either, so nothing runs from it.
                print(
                    f"warning: {error}; its status line and hooks are left as they are",
                    file=sys.stderr,
                )
        if self.paused:
            self._wait()

    def _pause(
        self,
        config: Path,
        what: str,
        pause: Callable[[Path, Callable[[str], bool]], Paused | None],
        why: str,
    ) -> None:
        """Takes `what` out of `config` with `pause`, saying so with `why`. Refused when the
        config can't be changed."""
        try:
            paused = pause(config, self._ours)
        except OSError as error:
            raise Refused(
                f"can't take {what} out of {config / statusline.SETTINGS} "
                f"({error.strerror or error}); nothing was upgraded"
            ) from None
        if paused is not None:
            self.paused.append(paused)
            print(f"Took {what} out of {paused.path} for the upgrade: {why}")

    def _wait(self) -> None:
        running = self.system.relays(self.install)
        if not running:
            return
        print(
            f"Waiting up to {RELAY_WAIT // 60} minutes for status lines being shown and hooks to finish: "
            f"{', '.join(running)}"
        )
        deadline = self.system.clock() + RELAY_WAIT
        while running:
            if self.system.clock() >= deadline:
                raise Refused(
                    f"{', '.join(running)} still {'run' if len(running) > 1 else 'runs'} the status line "
                    f"relay or a hook after {RELAY_WAIT // 60} minutes: a status line or hook that hangs, or a "
                    "Claude Code session that didn't notice the change. Nothing was upgraded; close the Claude "
                    "Code sessions they belong to, then run the upgrade again"
                )
            self.system.sleep(RELAY_POLL)
            running = self.system.relays(self.install)

    def resume(self) -> None:
        """Puts back what each config had; once, however often it is called."""
        paused, self.paused = self.paused, []
        for each in paused:
            try:
                if isinstance(each, statusline.Paused):
                    what, it, how = (
                        "the status line",
                        "it is",
                        f"set its statusLine command to: {each.status.get('command')}",
                    )
                    back = statusline.resume(each)
                else:
                    what, it, how = (
                        "agent-bridge's hooks",
                        "they are",
                        f"set its hooks to: {json.dumps(each.hooks)}",
                    )
                    back = claude_hooks.resume(each)
                if back:
                    print(f"Put {what} back in {each.path}")
                else:
                    print(
                        f"warning: {what} in {each.path} changed during the upgrade, so {it} left as {it}",
                        file=sys.stderr,
                    )
            except (OSError, ValueError) as error:
                reason = (
                    error.strerror
                    if isinstance(error, OSError) and error.strerror
                    else error
                )
                print(
                    f"warning: couldn't put {what} back in {each.path} ({reason}); {how}",
                    file=sys.stderr,
                )

    def _ours(self, word: str) -> bool:
        """Whether the relay or hook program a config runs, `word`, is this install's."""
        path = word if ("/" in word or "\\" in word) else shutil.which(word)
        if not path:
            return False
        found = os.path.normcase(os.path.realpath(path))
        command = Path(self.install.command)
        programs: list[str] = []
        for name in (RELAY, HOOK):
            listed = [
                program
                for program in self.install.programs
                if Path(program).stem.lower() == name
            ]
            programs += listed or [str(command.with_name(name + command.suffix))]
        if any(
            found == os.path.normcase(os.path.realpath(program)) for program in programs
        ):
            return True
        environment = self.install.environment
        return environment is not None and found.startswith(
            os.path.normcase(os.path.realpath(environment)) + os.sep
        )
