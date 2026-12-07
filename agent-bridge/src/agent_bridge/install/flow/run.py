"""setup and uninstall: the steps in order, and what they say at the end; run_setup and
run_uninstall run them with a platform's guard and service."""

import secrets
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from agent_bridge.infra.atomic import remove_with_leftovers
from agent_bridge.infra.exit_codes import ExitCode
from agent_bridge.infra.paths import Paths
from agent_bridge.install.common import (
    Read,
    Refused,
    check_settings,
    warn_about_settings_in_env,
)
from agent_bridge.install.flow import decide
from agent_bridge.install.flow.config import InstallConfig
from agent_bridge.install.flow.configs import (
    context_relay,
    give_herdr_its_resume_back,
    herdr_resume,
    remove_context_relay,
    remove_turn_hooks,
    turn_hooks,
)
from agent_bridge.install.flow.enrollment import (
    enroll_with_gateway,
    enrollment_string,
    put_token_back,
    start_service,
    write_env,
)
from agent_bridge.install.flow.model import (
    Enrolled,
    Options,
    Plan,
    Progress,
    Service,
    ServiceFacts,
    System,
)
from agent_bridge.install.flow.questions import ask_all, read_enrolled, read_installed
from agent_bridge.install.herdr_config import (
    hook_config_dirs,
)
from agent_bridge.state import HostStateStore, StateError

if TYPE_CHECKING:
    from agent_bridge.install.platform import Platform


def run_setup(
    platform: "Platform", options: Options, system: System, read: Read
) -> int:
    """setup on `platform`, after its guard."""
    # Before any question.
    if (refusal := platform.guard(system, "setup")) is not None:
        print(f"error: {refusal}", file=sys.stderr)
        return ExitCode.FAILED
    service = platform.service(system, read)
    code: int = ExitCode.FAILED
    try:
        code = setup(options, system, service, read)
    finally:
        # However it stopped (a refusal, Ctrl+C), and also before it stopped anything, after
        # an earlier setup was killed with the service stopped (Windows' disabled task).
        if code != ExitCode.OK:
            service.abandon()
    return code


def run_uninstall(platform: "Platform", system: System) -> int:
    """uninstall on `platform`, after its guard."""
    if (refusal := platform.guard(system, "uninstall")) is not None:
        print(f"error: {refusal}", file=sys.stderr)
        return ExitCode.FAILED
    return uninstall(system, platform.service(system, lambda: None))


def setup(options: Options, system: System, service: Service, read: Read) -> int:
    progress: Progress | None = None
    try:
        plan, facts = _decide(options, system, service, read)
        progress = Progress(plan.config)
        _rename(plan, progress, system)
        progress.enrollment = enrollment_string(options, plan, progress, read)
        enrolled = Enrolled()
        try:
            service.prepare()
            write_env(progress.config, service)
            service.install(progress.config, facts)
            herdr_resume(progress.config, system)
            context_relay(progress.config, system)
            turn_hooks(progress.config, system)
            start_service(system, service, progress.config, plan.gone or plan.new_token)
            _drop_saved_agents(progress.config, service)
            enroll_with_gateway(plan, progress, enrolled, system, service, read)
        except (Refused, KeyboardInterrupt):
            # However setup stops, a new token the gateway didn't confirm doesn't stay.
            if put_token_back(plan, progress, enrolled, system, service):
                print(
                    "note: the gateway didn't confirm the new token, so the installed one is back.",
                    file=sys.stderr,
                )
            service.abandon()
            raise
        if put_token_back(plan, progress, enrolled, system, service):
            raise Refused(
                "the gateway didn't confirm the new token, so the installed one is back; run again with "
                "--rotate-token and a new enrollment string"
            )
    except Refused as error:
        print(f"error: {error}", file=sys.stderr)
        if progress is not None and progress.renamed:
            print(
                f"note: the gateway has this host as {progress.renamed} now; the next run takes that name.",
                file=sys.stderr,
            )
        return ExitCode.FAILED
    if enrolled.name_taken:
        print(
            f"error: the gateway has another host named {enrolled.name_taken}; run again with another --name",
            file=sys.stderr,
        )
        return ExitCode.FAILED
    _summary(plan, progress, facts, enrolled, system, service)
    return ExitCode.OK


def _decide(
    options: Options, system: System, service: Service, read: Read
) -> tuple[Plan, ServiceFacts]:
    """What setup will do, asked and checked before anything changes."""
    if system.is_root():
        raise Refused(
            "run as your own user, not with sudo: agent-bridge must run next to your herdr server"
        )
    if system.in_checkout():
        raise Refused(
            f"this agent-bridge runs from a checkout of claude-remote-mcp, and the {service.runner} must run an "
            "installed one: install the package (uv tool install claude-remote-mcp-agent-bridge, or from the "
            "checkout uv tool install --editable ./agent-bridge) and run its agent-bridge setup"
        )
    if system.in_uv_cache():
        raise Refused(
            "this agent-bridge runs from uv's cache (uvx), which uv cleans away: install the package "
            "(uv tool install claude-remote-mcp-agent-bridge) and run its agent-bridge setup"
        )
    installed = read_installed(service)
    enrolled = read_enrolled(service)
    warn_about_settings_in_env()
    answers = ask_all(options, installed, enrolled, system, service, read)
    # A new token is drawn every run; decide.config uses it when rotating or none is installed.
    config = decide.config(
        answers, installed, options.rotate_token, secrets.token_hex(32)
    )
    # Between the two: a token that won't do is refused first, an enrollment string last.
    check_settings(config.values())
    plan = decide.plan(config, answers, installed, options)
    return plan, service.check(plan, options)


def uninstall(system: System, service: Service) -> int:
    """Leaves the gateway, then removes the service, its settings, its state and its log."""
    if system.is_root():
        print("error: run as your own user, not with sudo", file=sys.stderr)
        return ExitCode.FAILED
    # First, while the token is still in the env file. It prints the gateway's command when
    # the gateway can't be reached.
    print("\n==> Leaving the gateway")
    try:
        state = HostStateStore(service.state_file).load()
    except StateError:
        state = None
    name = state.gateway.name if state is not None and state.gateway is not None else ""
    by_hand = f"if this host was enrolled, remove it on the gateway host with: sudo mcp-gateway bridges remove {name or '<name>'}"
    try:
        if system.bridge("unenroll")[0] != ExitCode.OK:
            print(
                f"warning: agent-bridge unenroll failed (above); {by_hand}",
                file=sys.stderr,
            )
    except Refused as error:
        print(f"warning: {error}; {by_hand}", file=sys.stderr)
    # unenroll can't remove a host the gateway added by hand: it has no record of it here.
    if not name:
        print(
            "If the gateway has this host anyway (added with bridges add), remove it there: "
            "sudo mcp-gateway bridges remove <name> (see sudo mcp-gateway bridges list)"
        )
    # Read before the env file goes: it names the agents' configs.
    try:
        relay_configs = hook_config_dirs(read_installed(service).values)
    except Refused as error:
        print(
            f"warning: {error}; agent-bridge's status line relay and hooks stay in the agents' Claude configs",
            file=sys.stderr,
        )
        relay_configs = []
    try:
        service.remove()
    except Refused as error:
        print(f"error: {error}", file=sys.stderr)
        return ExitCode.FAILED
    remove_context_relay(relay_configs)
    remove_turn_hooks(relay_configs)
    # herdr brings its agents back itself again.
    give_herdr_its_resume_back(system.files)
    for path in (
        service.env_file,
        service.state_file,
        Paths.agents_beside(service.state_file),
    ):
        # With what an interrupted write left beside it, which for the env file holds the token.
        remove_with_temporary(path)
    for folder in service.folders():
        if folder.is_dir():
            try:
                folder.rmdir()
            except OSError:
                print(f"Left {folder}: it holds other files.")
    print(
        "\nDone. agent-bridge is removed. Folder-trust entries it added to the agents' Claude config\n"
        "stay; they're ordinary trust entries."
    )
    return ExitCode.OK


def remove_with_temporary(path: Path) -> None:
    """Removes `path`, the temporary file write_file leaves beside it when interrupted, and a
    lock left beside it (SavedAgentsStore.locked)."""
    remove_with_leftovers(path)


def _rename(plan: Plan, progress: Progress, system: System) -> None:
    """Renames the host on the gateway when it can take it that way; when it can't (it refuses or
    doesn't answer), an enrollment string is asked for, as enrolling again renames it too."""
    if not plan.rename:
        return
    print(f"\n==> Renaming this host to {plan.name} on the gateway")
    code, _ = system.bridge("rename", plan.name)
    if code == ExitCode.NAME_TAKEN:
        raise Refused(
            f"the gateway has another host named {plan.name}; nothing was changed, run again with "
            "another --name"
        )
    if code in (ExitCode.OK, ExitCode.SAVE_FAILED):
        progress.renamed = plan.name
    if code == ExitCode.SAVE_FAILED:
        progress.unsaved_name = plan.name


def _drop_saved_agents(config: InstallConfig, service: Service) -> None:
    """With restore off, agents.json goes: kept, it would bring back agents long gone once
    restore is on again. Once the service has restarted, so the old one can't write it again."""
    if not config.restore_agents:
        remove_with_temporary(Paths.agents_beside(service.state_file))


def _summary(
    plan: Plan,
    progress: Progress,
    facts: ServiceFacts,
    enrolled: Enrolled,
    system: System,
    service: Service,
) -> None:
    config = progress.config
    host, port = config.host, config.port
    url_host = f"[{host}]" if ":" in host else host
    print()
    for line in service.done(f"http://{url_host}:{port}", config, facts):
        print(line)
    if facts.login_hint:
        print(f"\n{facts.login_hint}")
    try:
        gateway = read_enrolled(service)
    except Refused:
        gateway = None
    name = (progress.unsaved_name or gateway.name) if gateway is not None else ""
    later = f"  {system.command()} enroll '<what it printed>'"
    if enrolled.gateway_took:
        print(
            "\nThe gateway enrolled it, but its state file couldn't be written (see above). Fix that, then "
            f"enroll again with a new string from sudo mcp-gateway enroll:\n{later}"
        )
    elif gateway is None:
        print(
            f"\nIt is not enrolled with a gateway yet. Run sudo mcp-gateway enroll on the gateway host, then "
            f"here:\n{later}"
        )
    elif not enrolled.now and plan.new_token:
        print(
            f"\nThe gateway has it as {name}, but with an older token, so it can't reach it. Run sudo "
            f"mcp-gateway enroll on the gateway host, then here:\n{later}"
        )
    elif not enrolled.now and plan.gone:
        print(
            f"\nThe gateway at {gateway.url} didn't confirm it has it as {name} (see the warning above). Run "
            f"sudo mcp-gateway enroll on the gateway host, then here:\n{later}"
        )
    else:
        print(
            f"\nIt is enrolled with the gateway at {gateway.url} as {name}: Claude reaches its agents as "
            f"{name}/…"
        )
        if progress.renaming(plan) and not enrolled.now:
            print(
                f"The gateway still has it as {name}, not {config.name}: run again with --name {config.name} and an "
                "enrollment string to rename it."
            )
