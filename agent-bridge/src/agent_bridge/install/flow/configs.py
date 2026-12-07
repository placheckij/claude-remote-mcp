"""What setup changes in herdr's and Claude's configs: herdr's own resume, herdr's
Claude hook, the status line relay and agent-bridge's own hooks."""

import shlex
import sys
from collections.abc import Iterable
from pathlib import Path

from agent_bridge.context.relay import RELAY
from agent_bridge.infra.exit_codes import ExitCode
from agent_bridge.infra.paths import Paths
from agent_bridge.infra.platform import Os, current
from agent_bridge.install import claude_hooks, statusline
from agent_bridge.install.flow.config import InstallConfig
from agent_bridge.install.flow.model import System
from agent_bridge.install.herdr_config import (
    has_claude_hook,
    hook_config_dirs,
    turn_off_resume,
    undo_resume,
)
from agent_bridge.turns.hook import HOOK

HOOK_MISSING = (
    "warning: herdr's Claude hook isn't in the default Claude config, so agents started there by hand come "
    "back as their folder's latest conversation. Install it with: herdr integration install claude"
)


def herdr_resume(config: InstallConfig, system: System) -> None:
    """With agent-bridge bringing agents back, herdr's own resume goes off and its Claude hook
    goes into the agents' configs, so each comes back in its own conversation. Without, herdr's
    resume comes back on. Only warns: agents still start without either."""
    if not config.restore_agents:
        give_herdr_its_resume_back(system.files)
        return
    for path in system.files.herdr_configs:
        try:
            if turn_off_resume(path) == "yours":
                print(
                    f"note: herdr's resume_agents_on_restore is set in {path}; left as you set it",
                    file=sys.stderr,
                )
            else:
                print(
                    f"herdr's resume_agents_on_restore is off in {path}: agent-bridge brings agents back itself"
                )
        except (OSError, ValueError) as error:
            print(
                f"warning: couldn't turn off herdr's resume_agents_on_restore in {path} ({_reason(error)}); set it "
                "to false there, or herdr brings each agent back a second time",
                file=sys.stderr,
            )
    herdr = config.herdr_bin
    for config_dir in hook_config_dirs(config.values()):
        if has_claude_hook(config_dir):
            continue
        code: int
        try:
            # herdr refuses a config that isn't there yet, i.e. one not logged in to yet.
            config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as error:
            code, result = ExitCode.FAILED, f"can't make it: {_reason(error)}"
        else:
            code, result = system.herdr_integration(herdr, config_dir)
        if code != ExitCode.OK:
            reason = (
                result.strip().splitlines()[-1]
                if result.strip()
                else f"exit code {code}"
            )
            print(
                f"warning: herdr integration install claude failed for {config_dir} ({reason}); agents started "
                f"there come back as their folder's latest conversation. Run it again with: "
                f"{_hook_command(config_dir)}",
                file=sys.stderr,
            )
    if not has_claude_hook(system.files.claude_config):
        print(HOOK_MISSING, file=sys.stderr)


def _hook_command(config_dir: Path) -> str:
    """The command that installs herdr's Claude hook in `config_dir`, for this platform's shell
    (PowerShell on Windows)."""
    if current() is Os.WINDOWS:
        quoted = str(config_dir).replace("'", "''")
        return f"$env:CLAUDE_CONFIG_DIR='{quoted}'; herdr integration install claude"
    return f"CLAUDE_CONFIG_DIR={shlex.quote(str(config_dir))} herdr integration install claude"


def relay_path(command: str) -> Path:
    """agent-bridge-statusline, installed beside the agent-bridge that was run."""
    name = RELAY + (".exe" if current() is Os.WINDOWS else "")
    return Path(command).with_name(name)


def context_relay(config: InstallConfig, system: System) -> None:
    """The agents' configs' status line goes through the relay, so agent_details can say how full
    each agent's context is. Only warns: agents run the same without it."""
    relay = relay_path(system.command())
    if not relay.is_file():
        print(
            f"warning: {relay} is missing, so agent_details can't tell agents' context use; reinstall "
            "agent-bridge",
            file=sys.stderr,
        )
        return
    for config_dir in hook_config_dirs(config.values()):
        try:
            if statusline.install(config_dir, relay) == "written":
                print(
                    f"The status line in {config_dir / statusline.SETTINGS} now also tells agent-bridge "
                    "agents' context use"
                )
        except (OSError, ValueError) as error:
            print(
                f"warning: couldn't add agent-bridge's status line relay to {config_dir} ({_reason(error)}); "
                "agent_details can't tell the context use of agents started there",
                file=sys.stderr,
            )


def remove_context_relay(configs: Iterable[Path]) -> None:
    for config_dir in configs:
        try:
            if statusline.remove(config_dir):
                print(
                    f"Took agent-bridge's status line relay out of {config_dir / statusline.SETTINGS}"
                )
        except (OSError, ValueError) as error:
            print(
                f"warning: couldn't take agent-bridge's status line relay out of {config_dir} ({_reason(error)}); "
                f"put your statusLine command back in {config_dir / statusline.SETTINGS}",
                file=sys.stderr,
            )


def hook_program(command: str) -> Path:
    """agent-bridge-hook, installed beside the agent-bridge that was run."""
    name = HOOK + (".exe" if current() is Os.WINDOWS else "")
    return Path(command).with_name(name)


def turn_hooks(config: InstallConfig, system: System) -> None:
    """The agents' configs run agent-bridge-hook on each prompt and each stop, so a finished
    agent's reply and question come from Claude Code itself. Only warns: agents' replies are
    read from the screen without."""
    program = hook_program(system.command())
    if not program.is_file():
        print(
            f"warning: {program} is missing, so agent-bridge reads agents' replies from the screen; "
            "reinstall agent-bridge",
            file=sys.stderr,
        )
        return
    for config_dir in hook_config_dirs(config.values()):
        try:
            if claude_hooks.install(config_dir, program) == "written":
                print(
                    f"{HOOK} is registered in {config_dir / statusline.SETTINGS} for agents' turns"
                )
        except (OSError, ValueError) as error:
            print(
                f"warning: couldn't register {HOOK} in {config_dir} ({_reason(error)}), so agent-bridge "
                "reads replies of agents started there from the screen",
                file=sys.stderr,
            )


def remove_turn_hooks(configs: Iterable[Path]) -> None:
    for config_dir in configs:
        try:
            if claude_hooks.remove(config_dir):
                print(f"Took {HOOK} out of {config_dir / statusline.SETTINGS}")
        except (OSError, ValueError) as error:
            print(
                f"warning: couldn't take {HOOK} out of {config_dir} ({_reason(error)}); remove its "
                f"entries from the hooks in {config_dir / statusline.SETTINGS}",
                file=sys.stderr,
            )


def give_herdr_its_resume_back(files: Paths) -> None:
    for path in files.herdr_configs:
        try:
            if undo_resume(path):
                print(
                    f"Took agent-bridge's resume_agents_on_restore line out of {path}: herdr brings agents back "
                    "itself again"
                )
        except (OSError, ValueError) as error:
            print(
                f"warning: couldn't take agent-bridge's resume_agents_on_restore line out of {path} "
                f"({_reason(error)}); remove it there to have herdr bring agents back itself",
                file=sys.stderr,
            )


def _reason(error: Exception) -> str:
    return (
        error.strerror if isinstance(error, OSError) and error.strerror else str(error)
    )
