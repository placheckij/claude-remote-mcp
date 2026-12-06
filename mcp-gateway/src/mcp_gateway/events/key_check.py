"""The gateway key a webhook service registers with (lan/webhook.py): checked against its
hash in webhook.json, counting the wrong ones per address. Refusals are KeyRefused, whose
message says why."""

import logging
import time
from collections.abc import Callable

from mcp_gateway.events.state import WebhookState
from mcp_gateway.infra.secrets import secret_matches

log = logging.getLogger(__name__)

# Wrong keys from one address, which is then refused for a while.
MAX_KEY_FAILURES_PER_ADDRESS = 5
KEY_LOCKOUT_S = 15 * 60


class KeyRefused(Exception):
    """A key the gateway doesn't take; the message says why."""


class NoKey(KeyRefused):
    pass


class TooManyWrongKeys(KeyRefused):
    pass


class WrongKey(KeyRefused):
    pass


class KeyCheck:
    """The gateway key in webhook.json, and per address the wrong ones sent for it."""

    def __init__(self, state: WebhookState, clock: Callable[[], float] = time.time):
        self.state = state
        self.clock = clock
        # Per address: wrong keys so far, and until when it is refused.
        self._failures: dict[str, int] = {}
        self._locked_until: dict[str, float] = {}

    def check(self, key: str, address: str) -> None:
        """Refuses a key that isn't the gateway's current one, counting it against `address`."""
        key_sha256 = self.state.key_sha256()
        if key_sha256 is None:
            raise NoKey(
                "The gateway has no webhook key. Run `sudo mcp-gateway webhook key` on the gateway."
            )
        now = self.clock()
        if (until := self._locked_until.get(address)) is not None:
            if now < until:
                raise TooManyWrongKeys("Too many wrong webhook keys from this address.")
            del self._locked_until[address]
            self._failures.pop(address, None)
        if secret_matches(key, key_sha256):
            self._failures.pop(address, None)
            return
        self._failures[address] = self._failures.get(address, 0) + 1
        if self._failures[address] >= MAX_KEY_FAILURES_PER_ADDRESS:
            self._locked_until[address] = now + KEY_LOCKOUT_S
        log.warning("Webhook registration refused for %s: wrong key.", address)
        raise WrongKey("That isn't the gateway's current webhook key.")
