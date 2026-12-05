"""The status line relay, out of the Claude configs that run it while Windows upgrades."""

import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_bridge.context.relay import RELAY
from agent_bridge.install import statusline
from agent_bridge.install.common import Refused

if TYPE_CHECKING:
    from agent_bridge.install.upgrade.discover import Install
    from agent_bridge.install.upgrade.host import System

# How long the upgrade waits for status line renders under way to end, in seconds: most take a
# few seconds, but a slow status line on a busy host was seen to take almost two minutes.
RELAY_WAIT = 300
RELAY_POLL = 2


@dataclass
class Relays:
    """The status line relay, out of the Claude configs that run it from `install` while it is
    upgraded (Windows)."""

    system: "System"
    install: "Install"
    paused: list[statusline.Paused] = field(default_factory=list)

    def pause(self) -> None:
        """Takes the relay out, then waits for the renders under way to end. Refused, with the
        status lines put back, when a config can't be changed or the relays don't end in time."""
        for config in self.system.relay_configs():
            try:
                paused = statusline.pause(config, self._ours)
            except ValueError as error:
                # Claude Code can't read it either, so no relay runs from it.
                print(
                    f"warning: {error}; its status line is left as it is",
                    file=sys.stderr,
                )
                continue
            except OSError as error:
                raise Refused(
                    f"can't take agent-bridge's status line relay out of {config / statusline.SETTINGS} "
                    f"({error.strerror or error}); nothing was upgraded"
                ) from None
            if paused is not None:
                self.paused.append(paused)
                print(
                    f"Took agent-bridge's status line relay out of {paused.path} for the upgrade: Windows can't "
                    "replace its files while it runs. It goes back before setup."
                )
        if self.paused:
            self._wait()

    def _wait(self) -> None:
        running = self.system.relays(self.install)
        if not running:
            return
        print(
            f"Waiting up to {RELAY_WAIT // 60} minutes for status lines being shown to finish: {', '.join(running)}"
        )
        deadline = self.system.clock() + RELAY_WAIT
        while running:
            if self.system.clock() >= deadline:
                raise Refused(
                    f"{', '.join(running)} still {'run' if len(running) > 1 else 'runs'} the status line "
                    f"relay after {RELAY_WAIT // 60} minutes: a status line that hangs, or a Claude Code "
                    "session that didn't notice the change. Nothing was upgraded; close the Claude Code "
                    "sessions they belong to, then run the upgrade again"
                )
            self.system.sleep(RELAY_POLL)
            running = self.system.relays(self.install)

    def resume(self) -> None:
        """Puts back what each config had; once, however often it is called."""
        paused, self.paused = self.paused, []
        for each in paused:
            try:
                if statusline.resume(each):
                    print(f"Put the status line back in {each.path}")
                else:
                    print(
                        f"warning: the status line in {each.path} changed during the upgrade, so it is left as it "
                        "is",
                        file=sys.stderr,
                    )
            except (OSError, ValueError) as error:
                reason = (
                    error.strerror
                    if isinstance(error, OSError) and error.strerror
                    else error
                )
                print(
                    f"warning: couldn't put the status line back in {each.path} ({reason}); set its statusLine "
                    f"command to: {each.status.get('command')}",
                    file=sys.stderr,
                )

    def _ours(self, word: str) -> bool:
        """Whether the relay a statusLine runs, `word`, is this install's."""
        path = word if ("/" in word or "\\" in word) else shutil.which(word)
        if not path:
            return False
        found = os.path.normcase(os.path.realpath(path))
        programs = [
            program
            for program in self.install.programs
            if Path(program).stem.lower() == RELAY
        ]
        command = Path(self.install.command)
        programs = programs or [str(command.with_name(RELAY + command.suffix))]
        if any(
            found == os.path.normcase(os.path.realpath(program)) for program in programs
        ):
            return True
        environment = self.install.environment
        return environment is not None and found.startswith(
            os.path.normcase(os.path.realpath(environment)) + os.sep
        )
