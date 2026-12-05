"""What an agent-bridge does with its own record in bridges.json.

It enrolls with the open window's secret, its id, address, token and name; the gateway asks
that address's /info whether it is that bridge, and adds it. Afterwards, with its own token,
it reports its address on every start (its /info there is recorded, and a new address is
checked the same way), renames itself and unenrolls on uninstall.

Refusals are domain errors: the window's (window.py), the registry's (NameTaken,
UnknownBridge, RegistryError), infra.network's BadUrl and NotOnLan, and those below. An
OSError means bridges.json couldn't be saved.
"""

import hmac
import logging
from collections.abc import Callable

from mcp_gateway.bridge import AgentBridge, BridgeError, Info, ask_info
from mcp_gateway.enrollment.window import Enrollment
from mcp_gateway.infra import network
from mcp_gateway.infra.secrets import check_token
from mcp_gateway.state.registry import (
    Bridge,
    NameTaken,
    Registry,
    UnknownBridge,
    check_name_format,
)

log = logging.getLogger(__name__)


class InvalidField(Exception):
    """A name or token that won't do; the message names it."""


class BridgeUnreachable(Exception):
    """The address gave no usable /info. The message doesn't say what it answered: it may
    be something other than a bridge."""


class BridgeMismatch(Exception):
    """The address answered as another bridge."""


class WrongToken(Exception):
    pass


class SelfService:
    """`connect` makes the client for a bridge's address and token."""

    def __init__(
        self,
        registry: Registry,
        window: Enrollment,
        connect: Callable[[str, str], AgentBridge],
    ):
        self.registry = registry
        self.window = window
        self.connect = connect

    async def enroll(
        self, *, secret: str, peer: str, bridge_id: str, url: str, token: str, name: str
    ) -> Bridge:
        """`peer` is the address the request came from, which wrong secrets count against."""
        self.window.check(secret, peer)
        url = network.lan_url(url)
        _check(check_name_format, name, "name")
        _check(check_token, token, "token")
        info = await self._info_of(bridge_id, url, token)
        try:
            record = self.registry.enroll(bridge_id, name, url, token, info.answer)
        except NameTaken as error:
            raise NameTaken(f"{error} Choose another name.") from None
        log.warning(
            "Enrolled %s at %s (%s, agent-bridge %s), from %s.",
            record.name,
            url,
            info.platform,
            info.bridge_version,
            peer,
        )
        return record

    async def report_address(self, bridge_id: str, token: str, url: str) -> Bridge:
        before = self._authorized(bridge_id, token)
        url = network.lan_url(url)
        info = None
        # Asked every time: a bridge reports on every start, which is when its version changes.
        try:
            info = await self._info_of(bridge_id, url, before.token)
        except (BridgeUnreachable, BridgeMismatch) as error:
            # A new address is saved only once it answers as this bridge, so no other
            # address is ever called. The one it had is kept: the report got through.
            if before.url != url:
                raise
            log.warning(
                "Couldn't ask %s at %s about itself: %s", before.name, url, error
            )
        record = self.registry.move(bridge_id, url)
        if info is not None:
            self.registry.update_info(bridge_id, info.answer)
            record = self.registry.find_id(bridge_id) or record
        if before.url != record.url:
            log.info("%s moved from %s to %s.", record.name, before.url, record.url)
        return record

    def rename(self, bridge_id: str, token: str, name: str) -> Bridge:
        # As at enrollment, only to a name no other host has; logged, as hosts are named by it.
        before = self._authorized(bridge_id, token)
        _check(check_name_format, name, "name")
        try:
            record = self.registry.rename_id(bridge_id, name)
        except NameTaken as error:
            raise NameTaken(f"{error} Choose another name.") from None
        if before.name != record.name:
            log.warning("%s renamed itself %s.", before.name, record.name)
        return record

    def unenroll(self, bridge_id: str, token: str) -> Bridge:
        self._authorized(bridge_id, token)
        record = self.registry.forget(bridge_id)
        log.warning("%s at %s removed itself.", record.name, record.url)
        return record

    def _authorized(self, bridge_id: str, token: str) -> Bridge:
        """The bridge's record, if `token` is that bridge's."""
        # A host `bridges remove`d, or added again with another token, is out at once.
        self.registry.reload()
        record = self.registry.find_id(bridge_id)
        if record is None:
            raise UnknownBridge("This agent host isn't enrolled with the gateway.")
        if not hmac.compare_digest(token.encode(), record.token.encode()):
            raise WrongToken("That isn't this agent host's token.")
        return record

    async def _info_of(self, bridge_id: str, url: str, token: str) -> Info:
        """The bridge's /info at `url`, refused unless it answers as `bridge_id`."""
        try:
            info = await ask_info(self.connect, url, token)
        except BridgeError as error:
            reason = (
                "no answer from an agent-bridge"
                if error.status is None
                else f"HTTP {error.status}"
            )
            raise BridgeUnreachable(
                f"The gateway couldn't ask {url} about itself ({reason})."
            ) from None
        if info.bridge_id != bridge_id:
            raise BridgeMismatch(
                f"{url} isn't this agent-bridge: is it running, with these settings, at that address?"
            )
        return info


def _check(check: Callable[[str], str], value: str, field: str) -> None:
    try:
        check(value)
    except ValueError as error:
        raise InvalidField(f"The {field} {error}.") from None
