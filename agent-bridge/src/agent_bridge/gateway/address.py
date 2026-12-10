"""The address report a running bridge sends the gateway on every start."""

import asyncio
import logging
from typing import Self

from agent_bridge.gateway.client import GatewayClient, GatewayError
from agent_bridge.gateway.enrollment import ENROLL_AGAIN
from agent_bridge.settings import Settings
from agent_bridge.state import Gateway, HostStateStore, State, StateError

log = logging.getLogger(__name__)

# Seconds before each try of the address report: the first may come before this bridge
# listens, or while the gateway is still starting.
REPORT_DELAYS = (1, 2, 4, 8, 16)
# Seconds the name's save waits for the state file's lock. Short, as shutdown waits for
# its thread; a missed save is made on the next start.
RENAME_LOCK_WAIT_S = 1


class AddressKeeper:
    def __init__(
        self,
        client: GatewayClient,
        gateway: Gateway,
        bridge_id: str,
        bridge_url: str | None,
        store: HostStateStore | None = None,
    ) -> None:
        self.client = client
        self.gateway = gateway
        self.bridge_id = bridge_id
        self.bridge_url = bridge_url
        self.store = store

    @classmethod
    def for_state(
        cls, state: State, settings: Settings, store: HostStateStore | None = None
    ) -> Self:
        assert state.gateway is not None
        return cls(
            GatewayClient(state.gateway.url, settings.token),
            state.gateway,
            state.bridge_id,
            settings.url,
            store,
        )

    async def run(self) -> None:
        """Tells the gateway this bridge's address, and saves the name it answers with to
        the store; on failure, logs how to enroll again."""
        gateway = self.gateway
        for attempt, delay in enumerate(REPORT_DELAYS):
            await asyncio.sleep(delay)
            try:
                reply = await self.client.report_address(
                    self.bridge_id, self.bridge_url
                )
            except GatewayError as error:
                # Not enrolled any more, or a token the gateway doesn't know: trying again won't help.
                if error.status in (401, 404) or attempt == len(REPORT_DELAYS) - 1:
                    log.warning(
                        "Couldn't tell the gateway at %s this host's address (%s). agent-bridge works on, but "
                        "the gateway may not reach it. %s",
                        gateway.url,
                        error,
                        ENROLL_AGAIN,
                    )
                    return
                continue
            log.info(
                "The gateway at %s has this host as %s, at %s.",
                gateway.url,
                reply.name,
                self.bridge_url,
            )
            if self.store is not None:
                try:
                    # In a thread: it may wait for the state file's lock.
                    await asyncio.to_thread(
                        self.store.rename, gateway, reply.name, RENAME_LOCK_WAIT_S
                    )
                except StateError as error:
                    log.warning("%s", error)
            return
