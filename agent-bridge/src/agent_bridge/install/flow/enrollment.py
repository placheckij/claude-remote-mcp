"""Enrolling with the gateway, and starting the service with its checks: also when an
enrollment fails and the old token goes back."""

import contextlib
import sys

from agent_bridge.check_lines import GATEWAY_AT, SERVICE_ANSWERS, Mark, start
from agent_bridge.gateway import ENROLL_AGAIN, parse_enrollment
from agent_bridge.infra.exit_codes import ExitCode
from agent_bridge.install.common import (
    PREFIX,
    Read,
    Refused,
    ask,
    env_text,
    write_file,
)
from agent_bridge.install.flow.model import Enrolled, Options, Plan, Service, System
from agent_bridge.settings import check_name_format

# Half-second waits for a started bridge to answer.
CHECKS = 30


def _enrollment(options: Options, plan: Plan, read: Read) -> str:
    """Asked for until this host is enrolled, and again with a new token or a new name."""
    if options.enrollment is not None:
        enrollment = options.enrollment.strip()  # checked in _decide
    elif not plan.enrolled_as or plan.new_token or plan.renaming:
        print(
            "\nTo enroll with the gateway, run on the gateway host: sudo mcp-gateway enroll",
            file=sys.stderr,
        )
        if plan.renaming:
            print(
                f"The gateway has this host as {plan.enrolled_as}; enrolling again renames it {plan.name}.",
                file=sys.stderr,
            )
        enrollment = _ask_enrollment(read, "Enrollment string it printed, crm1@…")
    else:
        enrollment = ""
    if plan.rotate and not enrollment:
        raise Refused(
            "--rotate-token needs an enrollment string, so the gateway learns the new token: run sudo "
            "mcp-gateway enroll on the gateway host and pass what it prints as --enrollment"
        )
    return enrollment


def _ask_enrollment(read: Read, question: str) -> str:
    """A valid string, or "" to enroll later."""
    while answer := ask(read, question, "", "Enter to enroll later"):
        try:
            parse_enrollment(answer)
            return answer
        except ValueError as error:
            print(error, file=sys.stderr)
    return ""


def _write_env(plan: Plan, service: Service) -> None:
    write_file(
        service.env_file, env_text(plan.values).encode(), 0o600, folder_mode=0o700
    )


def _start(system: System, service: Service, enrolls: bool) -> None:
    """Starts the service and prints its checks; `enrolls`: setup enrolls next, or says how at
    the end (the gateway lost this host, or the token is new), so check's own advice to enroll
    again is left out."""
    service.start()
    print("\n==> Checks")
    for _ in range(CHECKS):
        _, result = system.bridge("check", capture=True)
        if start(Mark.FAIL, SERVICE_ANSWERS) not in result:
            break
        system.sleep(0.5)
    print(result.replace(f" {ENROLL_AGAIN}", "") if enrolls else result, end="")


def _enroll(
    plan: Plan, enrolled: Enrolled, system: System, service: Service, read: Read
) -> None:
    """Records in `enrolled` how far it got."""
    while plan.enrollment:
        print("\n==> Enrolling with the gateway")
        code, _ = system.bridge("enroll", plan.enrollment)
        if code == ExitCode.OK:
            enrolled.now = True
            break
        if code == ExitCode.UNREACHABLE:
            # It printed the command to run once the gateway is up.
            break
        if code == ExitCode.SAVE_FAILED:
            # The gateway has it: another string wouldn't help with the state file.
            enrolled.gateway_took = True
            break
        if code == ExitCode.NAME_TAKEN:
            taken = plan.name
            # It drops an old record only at the same address, e.g. one added with bridges add.
            print(
                f"If {taken} is this {service.machine}'s old record (its address has changed), remove it on "
                f"the gateway host with: sudo mcp-gateway bridges remove {taken}, then run again. Otherwise, "
                "choose another name.",
                file=sys.stderr,
            )
            name = _another_name(read)
            if not name:
                enrolled.name_taken = taken
                break
            plan.values[f"{PREFIX}NAME"] = name
            _write_env(plan, service)
            _start(system, service, plan.gone or plan.new_token)
            continue
        plan.enrollment = _ask_enrollment(read, "Enrollment string, crm1@…")


def _another_name(read: Read) -> str:
    """A valid name, or "" when none is given."""
    while name := ask(read, "Another name for this host", "", "required"):
        try:
            return check_name_format(name)
        except ValueError as error:
            print(f"The name {error}.", file=sys.stderr)
    return ""


def _put_token_back(
    plan: Plan, enrolled: Enrolled, system: System, service: Service
) -> bool:
    """Whether the installed token went back. Unless the gateway took the new one, it still
    has the installed one, and the new one would lock it out. `enroll` can fail after the
    gateway took it (a state file it can't write, or a lost answer), so the gateway is asked;
    without that, the installed token goes back on the chance the gateway has it."""
    if (
        not plan.rotate
        or enrolled.now
        or enrolled.gateway_took
        or not plan.installed_token
    ):
        return False
    try:
        _, result = system.bridge("check", capture=True)
    except Refused:
        result = ""
    if start(Mark.OK, GATEWAY_AT) in result:
        enrolled.now = True
        return False
    plan.values[f"{PREFIX}TOKEN"] = plan.installed_token
    _write_env(plan, service)
    # A service that wouldn't start before may not now either; its next start reads it.
    with contextlib.suppress(Refused):
        _start(system, service, plan.gone or plan.new_token)
    return True
