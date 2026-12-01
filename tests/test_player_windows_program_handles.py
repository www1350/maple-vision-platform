"""Authored cleanup failures and actual Windows maintenance-handle checks."""

import ctypes
import importlib
import os
import sqlite3
import sys
from contextlib import closing, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

WINDOWS_ONLY = pytest.mark.skipif(
    os.name != "nt", reason="Requires actual Windows access masks and sharing semantics"
)


@pytest.fixture
def programs(monkeypatch):
    directory = Path(__file__).resolve().parents[1] / "scripts" / "player_preview"
    monkeypatch.syspath_prepend(str(directory))
    return importlib.import_module("manager_programs")


@pytest.fixture
def authored_lock(programs, monkeypatch):
    """Model only resource acquisition/cleanup; these are not Win32 results."""
    events = []
    handle = object()
    descriptor = 123
    identity = {"authored": "lock identity"}

    def open_handle(path, *, shared_write):
        assert shared_write is True
        events.append(("handle_open", handle))
        return handle

    api = SimpleNamespace(
        open=open_handle, close=lambda held: events.append(("handle_close", held))
    )
    fake_os = SimpleNamespace(
        name="nt",
        O_RDWR=os.O_RDWR,
        O_NOFOLLOW=getattr(os, "O_NOFOLLOW", 0),
        open=lambda *args: descriptor,
        close=lambda value: events.append(("descriptor_close", value)),
    )
    monkeypatch.setattr(programs, "_Windows", lambda: api)
    monkeypatch.setattr(programs, "_directories", lambda path: nullcontext())
    monkeypatch.setattr(
        programs,
        "_entry",
        lambda *args: {"bytes": 1, "sha256": programs._sha(b"\0"), "identity": identity},
    )
    monkeypatch.setattr(programs, "_database_identity", lambda path: identity)
    monkeypatch.setattr(programs, "os", fake_os)
    monkeypatch.setitem(
        sys.modules,
        "msvcrt",
        SimpleNamespace(
            LK_NBLCK=1,
            locking=lambda value, mode, size: events.append(("descriptor_lock", value)),
        ),
    )
    return SimpleNamespace(api=api, os=fake_os, events=events, handle=handle, descriptor=descriptor)


def test_maintenance_lock_closes_held_handle_when_second_open_fails(
    programs, authored_lock, tmp_path
):
    failure = PermissionError(13, "authored read/write descriptor open failure")

    def refuse_open(*args):
        authored_lock.events.append(("descriptor_open_failed", failure))
        raise failure

    authored_lock.os.open = refuse_open
    with pytest.raises(PermissionError) as captured, programs._locked(tmp_path):
        pytest.fail("The maintenance operation must not run after failed lock acquisition")
    assert captured.value is failure
    assert authored_lock.events == [
        ("handle_open", authored_lock.handle),
        ("descriptor_open_failed", failure),
        ("handle_close", authored_lock.handle),
    ]


@pytest.mark.parametrize("body_fails", [False, True])
def test_maintenance_lock_closes_held_handle_when_descriptor_close_fails(
    programs, authored_lock, tmp_path, body_fails
):
    failure = OSError(5, "authored descriptor close failure")
    body_failure = ValueError("authored operation failure retained in the exception chain")

    def refuse_close(descriptor):
        authored_lock.events.append(("descriptor_close_failed", descriptor))
        raise failure

    authored_lock.os.close = refuse_close
    with pytest.raises(OSError) as captured, programs._locked(tmp_path):
        authored_lock.events.append(("operation", authored_lock.descriptor))
        if body_fails:
            raise body_failure
    assert captured.value is failure
    if body_fails:
        assert captured.value.__context__ is body_failure
    assert authored_lock.events == [
        ("handle_open", authored_lock.handle),
        ("descriptor_lock", authored_lock.descriptor),
        ("operation", authored_lock.descriptor),
        ("descriptor_close_failed", authored_lock.descriptor),
        ("handle_close", authored_lock.handle),
    ]


@pytest.mark.parametrize("directory", [False, True])
@pytest.mark.parametrize("delete", [False, True])
def test_pin_requests_data_access_and_keeps_sharing_and_reparse_guards(
    programs, tmp_path, directory, delete
):
    calls = []

    def create(*args):
        calls.append(args)
        return 123

    api = programs._Windows.__new__(programs._Windows)
    api.api = SimpleNamespace(CreateFileW=create)
    assert (
        api.open(tmp_path / "owned", directory=directory, shared_write=True, delete=delete) == 123
    )
    assert len(calls) == 1
    _, access, sharing, security, disposition, flags, template = calls[0]
    # FILE_READ_DATA / FILE_LIST_DIRECTORY participates in delete sharing;
    # FILE_READ_ATTRIBUTES alone does not (Microsoft MS-FSA 2.1.5.1.2.1).
    assert access & 0x1
    assert access & 0x80
    assert bool(access & 0x10000) is delete
    assert sharing == (0 if delete else 0x1 | 0x2)
    assert flags & 0x00200000  # FILE_FLAG_OPEN_REPARSE_POINT
    assert bool(flags & 0x02000000) is directory  # FILE_FLAG_BACKUP_SEMANTICS
    assert disposition == 3 and security is None and template is None


@WINDOWS_ONLY
@pytest.mark.parametrize("directory", [False, True], ids=["file", "directory"])
def test_actual_windows_attribute_only_handles_do_not_pin_names(programs, tmp_path, directory):
    """Real OS control for the old flags, not an emulation of a rename race."""
    source, moved = tmp_path / "原 路径", tmp_path / "已移动 路径"
    if directory:
        source.mkdir()
        (source / "保留.txt").write_bytes(b"original bytes")
    else:
        source.write_bytes(b"original bytes")
    api = programs._Windows()
    handle = api.api.CreateFileW(
        "\\\\?\\" + str(source.absolute()),
        0x80,  # The old metadata-only access: FILE_READ_ATTRIBUTES.
        0x1 | 0x2,
        None,
        3,
        0x00200000 | (0x02000000 if directory else 0),
        None,
    )
    if handle == ctypes.c_void_p(-1).value:
        raise api.error()
    try:
        identity = api.facts(handle, directory=directory)["identity"]
        source.rename(moved)
        assert not source.exists()
        assert api.facts(handle, directory=directory)["identity"] == identity
        assert (moved / "保留.txt" if directory else moved).read_bytes() == b"original bytes"
    finally:
        api.close(handle)


@WINDOWS_ONLY
def test_actual_windows_directory_guard_pins_ancestor_names(programs, tmp_path):
    parent, moved = tmp_path / "祖先 目录", tmp_path / "已移动 目录"
    child = parent / "受管 程序"
    child.mkdir(parents=True)
    evidence = child / "保留.txt"
    evidence.write_bytes(b"ancestor guarded bytes")
    with programs._directories(child):
        with pytest.raises(OSError) as refused:
            parent.rename(moved)
        assert refused.value.winerror in {5, 32}
        assert parent.is_dir() and not moved.exists()
        assert evidence.read_bytes() == b"ancestor guarded bytes"
    # This succeeds only after all native directory handles have been closed.
    parent.rename(moved)
    assert not parent.exists()
    assert (moved / child.name / evidence.name).read_bytes() == b"ancestor guarded bytes"


@WINDOWS_ONLY
def test_actual_windows_database_pin_allows_sqlite_writes_and_blocks_rename(programs, tmp_path):
    source, moved = tmp_path / "维护 数据.sqlite", tmp_path / "已移动 数据.sqlite"
    with closing(sqlite3.connect(source)) as connection:
        connection.execute("CREATE TABLE evidence(value TEXT NOT NULL)")
        connection.commit()
    with programs._pinned_database(source) as identity:
        # A pin must allow SQLite's real read/write handle and journal lifecycle.
        with closing(sqlite3.connect(source)) as connection:
            connection.execute("INSERT INTO evidence VALUES ('committed while pinned')")
            connection.commit()
        # Close SQLite first so its own sharing flags cannot make the test pass.
        with pytest.raises(OSError) as refused:
            source.rename(moved)
        assert refused.value.winerror in {5, 32}
        assert source.is_file() and not moved.exists()
        assert programs._database_identity(source) == identity
    source.rename(moved)
    assert not source.exists()
    with closing(sqlite3.connect(moved)) as connection:
        assert connection.execute("SELECT value FROM evidence").fetchall() == [
            ("committed while pinned",)
        ]
