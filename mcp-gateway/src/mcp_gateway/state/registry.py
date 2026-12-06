"""The agent hosts the gateway knows: bridges.json in the state folder, one record per
agent-bridge, each with its own token.

`mcp-gateway bridges` (cli/) changes the file while the gateway runs. So every change
takes bridges.json.lock and starts from the file as it is on disk, and the gateway reloads
the file when it sees it changed (reload()). Every change names the host by its
bridge_id: enrolled bridges (enrollment/self_service.py) know their own, and the CLI looks
it up by name (id_of).
"""

import logging
import re
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    ValidationError,
    model_validator,
)

from mcp_gateway.fleet.ids import HOST_NAME
from mcp_gateway.infra import network
from mcp_gateway.infra.json_state import InvalidState, JsonState, Stamp
from mcp_gateway.infra.secrets import check_token

log = logging.getLogger(__name__)


class RegistryError(Exception):
    """A change the registry refuses, or a file it can't read; the message says why."""


class NameTaken(RegistryError):
    pass


class UnknownBridge(RegistryError):
    pass


def check_url(value: str) -> str:
    """An agent-bridge's address a client can be made for (network.bridge_url)."""
    try:
        return network.bridge_url(value)
    except network.BadUrl:
        raise ValueError(
            f"must be the agent-bridge's address, like {network.EXAMPLE_BRIDGE_URL}"
        ) from None


def check_info(value: dict | None) -> dict | None:
    # The gateway decides by api_version whether to call the host, as an int.
    if value is not None and type(value.get("api_version")) is not int:
        raise ValueError("must have a whole-number api_version")
    return value


# What a host name is made of, as the tools take it in agent ids.
NAME_RULE = (
    'a lowercase letter, then up to 31 lowercase letters, digits or "-", like "mac" or '
    '"linux-box"'
)


def check_name_format(value: str) -> str:
    if not re.fullmatch(HOST_NAME, value):
        raise ValueError(f"must be a host name: {NAME_RULE}")
    return value


class Bridge(BaseModel):
    model_config = ConfigDict(frozen=True)

    bridge_id: str
    # Checked on reading too, as the tools only take names of this form.
    name: Annotated[str, AfterValidator(check_name_format)]
    # Checked on reading too: a hand edit that no client can be made for would otherwise
    # fail every host, not just its own.
    url: Annotated[str, AfterValidator(check_url)]
    token: Annotated[str, AfterValidator(check_token)]
    # The last /info, None until it first answers.
    info: Annotated[dict | None, AfterValidator(check_info)]
    enrolled_at: int
    # Always null: kept so an older gateway can still read the file.
    last_seen: Annotated[int | None, AfterValidator(lambda _: None)] = None


class _File(BaseModel):
    version: int = 1
    bridges: list[Bridge]

    @model_validator(mode="after")
    def _one_record_each(self) -> "_File":
        # As add() keeps them; a hand edit with two "mac"s would make remove drop both.
        for field in ("bridge_id", "name", "url"):
            values = [getattr(bridge, field) for bridge in self.bridges]
            if len(values) != len(set(values)):
                raise ValueError(f"two hosts have the same {field}")
        return self


class _InfoOverlay:
    """The /info update_info couldn't save, by bridge_id, with the file's /info it stands in
    for: kept over the file's while the file still has that one, and saved with the next
    answer."""

    def __init__(self) -> None:
        self._kept: dict[str, tuple[dict | None, dict]] = {}

    def __contains__(self, bridge_id: str) -> bool:
        return bridge_id in self._kept

    def keep(self, bridge_id: str, on_disk: dict | None, info: dict) -> None:
        self._kept[bridge_id] = (on_disk, info)

    def drop(self, bridge_id: str) -> None:
        self._kept.pop(bridge_id, None)

    def over(self, bridges: list[Bridge]) -> list[Bridge]:
        """The file's `bridges` with the /info kept over theirs, forgetting what the file
        has replaced."""
        on_disk = {b.bridge_id: b.info for b in bridges}
        self._kept = {
            bridge_id: (base, info)
            for bridge_id, (base, info) in self._kept.items()
            if bridge_id in on_disk and on_disk[bridge_id] == base
        }
        return [
            b.model_copy(update={"info": self._kept[b.bridge_id][1]})
            if b.bridge_id in self._kept
            else b
            for b in bridges
        ]


class Registry:
    """bridges.json. A host is changed by its bridge_id: enrolled bridges know theirs, and
    the CLI looks it up by name (id_of)."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path = path
        self.clock = clock
        self._file = JsonState(path, _File, locked=True)
        self.bridges, self._stamp = self._read()
        # The bridges as the file had them when last read, under any /info kept in memory.
        self._on_disk = self.bridges
        # The last problem reload() logged, so it isn't logged on every call.
        self._problem: str | None = None
        self._unsaved = _InfoOverlay()
        # Counts every time `bridges` is taken from the file, which may bring in another
        # process's changes: by a reload, or by a change of this process's own.
        self.generation = 0

    def names(self) -> list[str]:
        return [bridge.name for bridge in self.bridges]

    def reload(self) -> bool:
        """Takes in a change another process made; True if there was one. A file that can't
        be read keeps the bridges from before, with an error in the log."""
        try:
            stamp = self._file_stamp()
            if stamp == self._stamp:
                return False
            # Not read again until it changes, however it went.
            self._stamp = stamp
            self._take(*self._read())
        except RegistryError as error:
            # Logged once per problem, not on every call until it's fixed.
            if str(error) != self._problem:
                log.error("%s Keeping the agent hosts from before.", error)
            self._problem = str(error)
            return False
        self._problem = None
        return True

    def find_id(self, bridge_id: str) -> Bridge | None:
        return next((b for b in self.bridges if b.bridge_id == bridge_id), None)

    def id_of(self, name: str) -> str:
        """The bridge_id of the host named `name`, as the file has it now."""
        self.reload()
        for bridge in self.bridges:
            if bridge.name == name:
                return bridge.bridge_id
        hosts = ", ".join(self.names()) or "none"
        raise UnknownBridge(f"No host named {name}; hosts: {hosts}.")

    def add(self, name: str, url: str, token: str, info: dict | None) -> Bridge:
        """Adds a host by hand (`mcp-gateway bridges add`), with a new bridge_id."""
        bridge = self._new(uuid.uuid4().hex, name, url, token, info)

        def add(bridges: list[Bridge]) -> list[Bridge]:
            _check_free(bridges, name)
            for other in bridges:
                if other.url == bridge.url:
                    raise RegistryError(
                        f"{bridge.url} is already added as {other.name}."
                    )
            return [*bridges, bridge]

        self._change(add)
        return bridge

    def enroll(
        self, bridge_id: str, name: str, url: str, token: str, info: dict
    ) -> Bridge:
        """Adds a bridge that enrolled itself, or replaces its record if it enrolled before.
        Its /info has just answered at `url` as this bridge, so another record there is
        one left from before, e.g. a reinstall or a `bridges add`, and is dropped."""
        bridge = self._new(bridge_id, name, url, token, info)

        def enroll(bridges: list[Bridge]) -> list[Bridge]:
            stale = [
                b for b in bridges if b.bridge_id != bridge_id and b.url == bridge.url
            ]
            _check_free([b for b in bridges if b not in stale], name, bridge_id)
            for record in stale:
                log.warning(
                    "Dropping %s: %s now answers as the agent host enrolling.",
                    record.name,
                    record.url,
                )
            # In its old place if it had one, so `bridges list` keeps its order.
            kept = [
                bridge if b.bridge_id == bridge_id else b
                for b in bridges
                if b not in stale
            ]
            return kept if bridge in kept else [*kept, bridge]

        # Its /info has just answered, newer than one kept in memory.
        self._change(enroll, fresh_info_of=bridge_id)
        return bridge

    def move(self, bridge_id: str, url: str) -> Bridge:
        """Gives an enrolled bridge a new address. Its /info has just answered there as this
        bridge, so another record there is out of date, e.g. after two hosts swapped
        addresses, and is dropped, as enroll() does. The address it had isn't saved again,
        as a bridge reports it on every start and the gateway's host may run from an SD card."""
        url = url.rstrip("/")

        def move(bridges: list[Bridge]) -> list[Bridge]:
            current = _find_id(bridges, bridge_id)
            stale = [b for b in bridges if b.bridge_id != bridge_id and b.url == url]
            for record in stale:
                log.warning(
                    "Dropping %s: %s now answers as %s.",
                    record.name,
                    record.url,
                    current.name,
                )
            moved = current.model_copy(update={"url": url})
            return [
                moved if b.bridge_id == bridge_id else b
                for b in bridges
                if b not in stale
            ]

        self._change(move)
        return _find_id(self.bridges, bridge_id)

    def rename(self, bridge_id: str, new_name: str) -> Bridge:
        _check_name(new_name)

        def rename(bridges: list[Bridge]) -> list[Bridge]:
            _find_id(bridges, bridge_id)
            _check_free(bridges, new_name, bridge_id)
            return [
                b.model_copy(update={"name": new_name})
                if b.bridge_id == bridge_id
                else b
                for b in bridges
            ]

        self._change(rename)
        return _find_id(self.bridges, bridge_id)

    def remove(self, bridge_id: str) -> Bridge:
        """Removes a host: by hand, or a bridge itself when uninstalled."""
        found: list[Bridge] = []

        def remove(bridges: list[Bridge]) -> list[Bridge]:
            found.append(_find_id(bridges, bridge_id))
            return [b for b in bridges if b.bridge_id != bridge_id]

        self._change(remove)
        return found[0]

    def update_info(self, bridge_id: str, info: dict) -> None:
        """Notes what a bridge answered /info. Saved only when it changed, i.e. after the
        bridge was updated or set up anew, as the gateway's host may run from an SD card.
        Kept in memory if it can't be saved: the gateway works on without it."""
        current = self.find_id(bridge_id)
        if current is None or (current.info == info and bridge_id not in self._unsaved):
            return
        update = {"info": info}
        try:
            self._change(
                lambda bridges: [
                    b.model_copy(update=update) if b.bridge_id == bridge_id else b
                    for b in bridges
                ],
                fresh_info_of=bridge_id,
            )
        except (OSError, RegistryError) as error:
            log.warning(
                "Couldn't save what %s said about itself in %s (%s).",
                current.name,
                self.path,
                error,
            )
            on_disk = next(
                (b.info for b in self._on_disk if b.bridge_id == bridge_id), None
            )
            self._unsaved.keep(bridge_id, on_disk, info)
            self.bridges = self._unsaved.over(self._on_disk)

    def _new(
        self, bridge_id: str, name: str, url: str, token: str, info: dict | None
    ) -> Bridge:
        _check_name(name)
        now = int(self.clock())
        try:
            return Bridge(
                bridge_id=bridge_id,
                name=name,
                url=url.rstrip("/"),
                token=token,
                info=info,
                enrolled_at=now,
            )
        except ValidationError as error:
            # Without the input: it may be the token.
            field, problem = (
                error.errors()[0]["loc"][0],
                error.errors()[0]["msg"].removeprefix("Value error, "),
            )
            raise RegistryError(f"The {field} {problem}.") from None

    # --- The file ----------------------------------------------------------------------

    def _change(
        self,
        change: Callable[[list[Bridge]], list[Bridge]],
        fresh_info_of: str | None = None,
    ) -> None:
        """Applies `change` to the file as it is now, under the lock, then to memory. A change
        that leaves the records as they were isn't written. One that is refused or can't be
        saved leaves the file as it was, and memory takes in that file. `fresh_info_of`: the
        bridge whose /info the change saves, so none kept in memory goes over it."""
        with self._file.locked():
            before, stamp = self._read()
            try:
                bridges = change(before)
                if bridges != before:
                    self._file.write(_File(bridges=bridges))
            except BaseException:
                self._take(before, stamp)
                raise
            if fresh_info_of is not None:
                self._unsaved.drop(fresh_info_of)
            # Also unwritten: `change` may have dropped /info kept in memory.
            self._take(bridges, self._file_stamp() if bridges != before else stamp)

    def _take(self, bridges: list[Bridge], stamp: Stamp | None) -> None:
        """Memory takes in the file's bridges, under the /info kept in memory."""
        self.bridges = self._unsaved.over(bridges)
        self._on_disk = bridges
        self._stamp = stamp
        self.generation += 1

    def _read(self) -> tuple[list[Bridge], Stamp | None]:
        # Stamped first: a write after the read then shows as a change to reload().
        stamp = self._file_stamp()
        if stamp is None:
            return [], None
        try:
            state = self._file.read()
        except OSError as error:
            raise RegistryError(f"Can't read {self.path} ({error.strerror}).") from None
        except InvalidState as error:
            # Without the values: a record holds a token.
            raise RegistryError(
                f"Can't read the agent hosts in {self.path} ({error.describe()})."
            ) from None
        # Gone since it was stamped: no hosts, as for a file never written.
        if state is None:
            return [], None
        return state.bridges, stamp

    def _file_stamp(self) -> Stamp | None:
        try:
            return self._file.stamp()
        except OSError as error:
            raise RegistryError(f"Can't read {self.path} ({error.strerror}).") from None


def _check_name(name: str) -> None:
    try:
        check_name_format(name)
    except ValueError:
        raise RegistryError(f"{name!r} can't name a host: use {NAME_RULE}.") from None


def _check_free(bridges: list[Bridge], name: str, bridge_id: str | None = None) -> None:
    """Refuses `name` if a host other than `bridge_id` has it."""
    if any(b.name == name and b.bridge_id != bridge_id for b in bridges):
        raise NameTaken(f"There is already a host named {name}.")


def _find_id(bridges: list[Bridge], bridge_id: str) -> Bridge:
    for bridge in bridges:
        if bridge.bridge_id == bridge_id:
            return bridge
    raise UnknownBridge("This agent host isn't enrolled.")
