"""What setup decides from its answers and what is installed, before anything changes: the
settings it writes, then the plan it carries out. Pure: the asking is questions.py's, and
setup checks the settings between the two."""

from agent_bridge.gateway.enrollment import parse_enrollment
from agent_bridge.infra.exit_codes import Refused
from agent_bridge.install.flow.config import InstallConfig
from agent_bridge.install.flow.model import Answers, Installed, Options, Plan
from agent_bridge.settings import check_token_format


def _new_token(installed: Installed, rotate: bool) -> bool:
    return rotate or not installed.get("TOKEN")


def config(
    answers: Answers, installed: Installed, rotate: bool, fresh_token: str
) -> InstallConfig:
    """The settings to write; `fresh_token` is the token when rotating or none is installed."""
    # Kept, unless rotating. Nobody copies it: enrolling hands it to the gateway.
    token = fresh_token if _new_token(installed, rotate) else installed.get("TOKEN")
    try:
        check_token_format(token)
    except ValueError:
        raise Refused(
            "the installed token won't do; run again with --rotate-token"
        ) from None
    return InstallConfig(
        token=token,
        roots=answers.roots,
        host=answers.host,
        port=answers.port,
        name=answers.name,
        herdr_bin=answers.herdr_bin,
        claude_config_dir=answers.claude_config_dir,
        trust_root=answers.trust_root,
        restore_agents=answers.restore_agents,
        accounts=answers.accounts,
        others=tuple(installed.others().items()),
    )


def plan(
    config: InstallConfig, answers: Answers, installed: Installed, options: Options
) -> Plan:
    """What setup carries out with `config`, once its settings were checked."""
    # Here, not where it's used: a rename on the gateway comes first.
    if options.enrollment:
        try:
            parse_enrollment(options.enrollment)
        except ValueError as error:
            raise Refused(str(error)) from None
    enrolled = answers.enrolled
    enrolled_as = enrolled.name if enrolled is not None and not answers.gone else ""
    new_token = _new_token(installed, options.rotate_token)
    # A new name is renamed on the gateway with the installed token. Not with a new token,
    # which needs enrolling again, and that renames it too.
    rename = (
        options.name is not None
        and bool(enrolled_as)
        and config.name != enrolled_as
        and not new_token
        and installed.source == "env_file"
    )
    return Plan(
        config,
        answers.login_hint,
        installed.get("TOKEN"),
        new_token,
        options.rotate_token,
        enrolled_as,
        answers.gone,
        rename,
    )
