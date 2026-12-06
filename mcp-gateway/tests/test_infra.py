import os
from pathlib import Path

import pytest
from pydantic import BaseModel

from flaky_disk import FULL, IO_ERROR, FlakyDisk
from mcp_gateway.infra.json_state import InvalidState, JsonState
from mcp_gateway.infra.secrets import (
    bearer_token,
    hash_secret,
    new_secret,
    secret_matches,
)

TOKEN = "t" * 40


class Record(BaseModel):
    name: str
    token: str
    count: int = 0


def state(tmp_path: Path, disk: FlakyDisk | None = None) -> JsonState[Record]:
    return JsonState(tmp_path / "record.json", Record, locked=True, disk=disk)


posix_only = pytest.mark.skipif(
    os.name != "posix", reason="folders are synced on POSIX only"
)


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


def held(lock: Path) -> bool:
    """Whether another holder has `lock`."""
    import fcntl

    other = os.open(lock, os.O_RDWR)
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(other)
    return False


@pytest.mark.skipif(os.name != "posix", reason="no lock without fcntl")
def test_the_lock_files_are_held_while_locked(tmp_path: Path) -> None:
    # record.json.lock, and record.lock, the name a process of the previous version takes.
    locks = [tmp_path / "record.json.lock", tmp_path / "record.lock"]
    with state(tmp_path).locked():
        assert [held(lock) for lock in locks] == [True, True]
    assert [held(lock) for lock in locks] == [False, False]


@pytest.mark.skipif(os.name != "posix", reason="no lock without fcntl")
def test_a_file_without_a_suffix_takes_its_lock_once(tmp_path: Path) -> None:
    # Both names are record.lock: taking it twice would wait on itself.
    with JsonState(tmp_path / "record", Record, locked=True).locked():
        assert held(tmp_path / "record.lock")


@posix_only
def test_a_write_syncs_the_file_before_the_rename_and_the_folder_after(
    tmp_path: Path,
) -> None:
    disk = FlakyDisk()
    assert state(tmp_path, disk).write(Record(name="mac", token=TOKEN)) is None
    assert disk.steps == ["sync_file", "rename", "sync_folder"]


def test_a_write_makes_the_folder(tmp_path: Path) -> None:
    file = state(tmp_path / "new" / "state")
    file.write(Record(name="mac", token=TOKEN))
    assert file.read() == Record(name="mac", token=TOKEN)
    if os.name == "posix":
        assert (tmp_path / "new" / "state").stat().st_mode & 0o777 == 0o700


@posix_only
def test_a_write_whose_folder_wont_sync_is_in_place_and_says_so(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    disk = FlakyDisk()
    with disk.failing(sync_folder=IO_ERROR):
        unsynced = state(tmp_path, disk).write(Record(name="mac", token=TOKEN))
    assert isinstance(unsynced, OSError) and "Input/output" in str(unsynced)
    assert state(tmp_path).read() == Record(name="mac", token=TOKEN)
    assert "couldn't sync its folder" in caplog.text


@pytest.mark.parametrize("step", ["sync_file", "rename"])
def test_a_write_that_fails_leaves_the_old_file_and_no_temporary_one(
    tmp_path: Path, step: str
) -> None:
    disk = FlakyDisk()
    state(tmp_path).write(Record(name="old", token=TOKEN))
    with disk.failing(**{step: FULL}), pytest.raises(OSError, match="No space"):
        state(tmp_path, disk).write(Record(name="new", token=TOKEN))
    assert state(tmp_path).read() == Record(name="old", token=TOKEN)
    assert [p.name for p in tmp_path.iterdir()] == ["record.json"]


def test_a_delete_removes_the_file_and_syncs_the_folder(tmp_path: Path) -> None:
    disk = FlakyDisk()
    file = state(tmp_path, disk)
    file.write(Record(name="mac", token=TOKEN))
    disk.steps.clear()
    assert file.delete() is None
    assert file.read() is None
    folder = ["sync_folder"] if os.name == "posix" else []
    assert disk.steps == ["delete", *folder]
    # Nothing to delete is no error.
    assert file.delete() is None


@posix_only
def test_a_delete_whose_folder_wont_sync_says_so(tmp_path: Path) -> None:
    disk = FlakyDisk()
    file = state(tmp_path, disk)
    file.write(Record(name="mac", token=TOKEN))
    with disk.failing(sync_folder=IO_ERROR):
        assert isinstance(file.delete(), OSError)
    assert file.read() is None


def test_a_delete_that_fails_raises_and_keeps_the_file(tmp_path: Path) -> None:
    disk = FlakyDisk()
    file = state(tmp_path, disk)
    file.write(Record(name="mac", token=TOKEN))
    with disk.failing(delete=FULL), pytest.raises(OSError, match="No space"):
        file.delete()
    assert file.read() == Record(name="mac", token=TOKEN)


def test_a_file_without_a_lock_cant_be_locked(tmp_path: Path) -> None:
    file = JsonState(tmp_path / "record.json", Record, locked=False)
    with pytest.raises(RuntimeError, match="no lock file"):
        file.locked()


def test_the_state_folders_lock_cant_be_a_files_lock(tmp_path: Path) -> None:
    # oauth.json's lock by the old naming would be the lock StateDirLock holds.
    with pytest.raises(ValueError, match=r"oauth\.lock"):
        JsonState(tmp_path / "oauth.json", Record, locked=True)


def test_a_secret_is_kept_as_its_sha256() -> None:
    assert hash_secret("abc") == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


def test_a_new_secret_comes_with_the_hash_it_matches() -> None:
    secret, secret_sha256 = new_secret(12)
    assert len(secret) == 24 and secret_sha256 == hash_secret(secret)
    assert secret_matches(secret, secret_sha256)
    assert not secret_matches(secret + "x", secret_sha256)


@pytest.mark.parametrize(
    ("header", "token"),
    [
        ("Bearer abc", "abc"),
        ("bearer abc", "abc"),
        ("Bearer ", ""),
        ("Bearer", ""),
        ("Basic abc", None),
        ("", None),
    ],
)
def test_the_bearer_token_is_read_from_its_header(
    header: str, token: str | None
) -> None:
    assert bearer_token(header) == token
