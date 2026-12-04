"""uvicorn's entry point: `uvicorn mcp_gateway.server:main --factory`. The app itself is
built in app.py."""

import logging
import sys

from starlette.types import ASGIApp
from uvicorn.config import STARTUP_FAILURE

from mcp_gateway.app import create_app
from mcp_gateway.infra.logging import configure_logging
from mcp_gateway.infra.settings import Settings, StartupError

log = logging.getLogger(__name__)


def main() -> ASGIApp:
    """uvicorn factory: `uvicorn mcp_gateway.server:main --factory`."""
    configure_logging()
    try:
        return create_app(Settings.from_env())
    except StartupError as error:
        # Bad settings or state, or another process on the state folder: the message is enough.
        log.error("%s", error)
    except Exception:
        log.exception("mcp-gateway could not start")
    # With --workers, uvicorn stops on this exit code instead of starting the worker again and again.
    sys.exit(STARTUP_FAILURE)
