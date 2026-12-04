import os
from pathlib import Path

import pytest
from pydantic import BaseModel

from mcp_gateway.infra.json_state import InvalidState, JsonState
from mcp_gateway.infra.secrets import hash_secret

TOKEN = "t" * 40


class Record(BaseModel):
    name: str
    token: str
    count: int = 0


def state(tmp_path: Path) -> JsonState[Record]:
    return JsonState(tmp_path / "record.json", Record)


def test_a_missing_file_reads_as_none_and_has_no_stamp(tmp_path: Path) -> None:
    assert (state(tmp_path).read(), state(tmp_path).stamp()) == (None, None)


def test_what_is_written_reads_back(tmp_path: Path) -> None:
    record = Record(name="mac", token=TOKEN, count=2)
    state(tmp_path).write(record)
    assert state(tmp_path).read() == record


def test_an_invalid_file_is_refused_without_its_values(tmp_path: Path) -> None:
    (tmp_path / "record.json").write_text(f'{{"name": 7, "token": "{TOKEN}"}}')
    with pytest.raises(InvalidState) as caught:
        state(tmp_path).read()
    assert str(caught.value) == "name: Input should be a valid string"
    assert TOKEN not in repr(caught.value.problems)


def test_a_file_that_is_not_json_is_invalid(tmp_path: Path) -> None:
    (tmp_path / "record.json").write_text("{not json")
    with pytest.raises(InvalidState, match=r"^file: Invalid JSON"):
        state(tmp_path).read()


def test_problems_can_be_placed_by_the_owner(tmp_path: Path) -> None:
    (tmp_path / "record.json").write_text("{}")
    with pytest.raises(InvalidState) as caught:
        state(tmp_path).read()
    assert caught.value.describe(lambda loc: f"<{loc[0]}>") == (
        "<name>: Field required; <token>: Field required"
    )


def test_a_write_changes_the_stamp(tmp_path: Path) -> None:
    file = state(tmp_path)
    file.write(Record(name="mac", token=TOKEN))
    before = file.stamp()
    # Same size: the inode still changes, as a write replaces the file.
    file.write(Record(name="mac", token=TOKEN, count=1))
    assert before is not None and file.stamp() not in (None, before)


def test_a_write_leaves_no_temporary_file_and_is_private(tmp_path: Path) -> None:
    state(tmp_path).write(Record(name="mac", token=TOKEN))
    assert [p.name for p in tmp_path.iterdir()] == ["record.json"]
    if os.name == "posix":
        assert (tmp_path / "record.json").stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(os.name != "posix", reason="no lock without fcntl")
def test_the_lock_file_is_held_while_locked(tmp_path: Path) -> None:
    import fcntl

    file = state(tmp_path)
    with file.locked():
        other = os.open(tmp_path / "record.lock", os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(other)
    other = os.open(tmp_path / "record.lock", os.O_RDWR)
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(other)


def test_a_secret_is_kept_as_its_sha256() -> None:
    assert hash_secret("abc") == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )
