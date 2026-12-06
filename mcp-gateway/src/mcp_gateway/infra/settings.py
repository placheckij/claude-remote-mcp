"""Settings read from MCP_GATEWAY_* environment variables, or a `.env` file in the working
directory (the environment wins)."""

from pathlib import Path

from pydantic import Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = ".env"
# How the gateway's settings are read; an empty variable counts as unset.
_FROM_ENV = SettingsConfigDict(
    env_prefix="MCP_GATEWAY_", extra="ignore", env_ignore_empty=True
)


class StartupError(RuntimeError):
    """A setting or the state the gateway can't start with; the message says what to fix."""


class Settings(BaseSettings):
    # No env_file here: only from_env() reads `.env`, so constructing Settings directly
    # (as tests do) never picks up a stray file.
    model_config = SettingsConfigDict(**_FROM_ENV, frozen=True)

    # Typed on the OAuth sign-in page when the connector is added in claude.ai.
    oauth_passphrase: str = Field(min_length=16)
    # Where the OAuth clients and tokens are kept, so a restart doesn't sign the connector out.
    state_dir: Path
    # Host header the tunnel forwards, e.g. mcp.example.com; checked against DNS rebinding.
    public_host: str
    # How long a connector stays signed in without being used: each refresh starts it again.
    refresh_token_days: int = Field(default=90, ge=1, le=365)

    @classmethod
    def from_env(cls) -> "Settings":
        try:
            return cls(_env_file=ENV_FILE)
        except ValidationError as error:
            raise StartupError(
                describe(error, cls.model_config["env_prefix"])
            ) from None


class _StateDir(BaseSettings):
    model_config = _FROM_ENV

    state_dir: Path


def state_dir_from_env() -> Path | None:
    """Only the state folder, read as Settings.from_env reads it (for the CLI, which needs
    no other setting); None if it isn't set."""
    try:
        return _StateDir(_env_file=ENV_FILE).state_dir
    except ValidationError:
        return None


def describe(error: ValidationError, prefix: str) -> str:
    """One line per problem, naming the environment variable rather than the field."""
    lines = []
    for problem in error.errors():
        message = "must be set" if problem["type"] == "missing" else problem["msg"]
        message = message.removeprefix("Value error, ")
        if problem["loc"]:
            message = f"{prefix}{str(problem['loc'][0]).upper()}: {message}"
        lines.append(message)
    return "Invalid settings:\n" + "\n".join(f"  {line}" for line in lines)
