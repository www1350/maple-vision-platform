"""Real SQLite/file captures with authored records, not installed Windows gates."""

import hashlib
import importlib
import json
import os
import sqlite3
import subprocess
import sys
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

HELPERS = Path(__file__).resolve().parents[1] / "scripts" / "player_preview"
sys.path.insert(0, str(HELPERS))
legacy = importlib.import_module("manager_legacy")
storage = importlib.import_module("manager_storage")


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "旧独立工作台 数据"
    root.mkdir()
    (root / "owner.sqlite").touch()
    with closing(sqlite3.connect(root / "sessions.sqlite")) as db:
        db.executescript("""
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL,
                created TEXT NOT NULL, config TEXT NOT NULL, outcome TEXT, error TEXT);
            CREATE TABLE key_steps (
                sim_id TEXT NOT NULL, revision INTEGER NOT NULL, sequence INTEGER NOT NULL,
                key_name TEXT NOT NULL, skill TEXT, accepted INTEGER NOT NULL,
                reason TEXT NOT NULL, events TEXT NOT NULL, profile_id TEXT,
                PRIMARY KEY(sim_id, revision));
            CREATE TABLE sims (
                id TEXT PRIMARY KEY, version INTEGER NOT NULL, initial TEXT NOT NULL,
                current TEXT NOT NULL, saved TEXT);
        """)
        db.execute(
            "INSERT INTO jobs VALUES (?,?,?,?,?,?,?)",
            ("authored-finished", "run", "finished", "authored", "{}", "authored", None),
        )
        db.commit()
    (root / "feedback").mkdir()
    (root / "feedback" / "old.zip").write_bytes(b"authored ZIP sentinel, not an executed task")
    external = tmp_path / "outside original.mp4"
    external.write_bytes(b"original external media must not be followed")
    (root / "settings.json").write_text(json.dumps({"external_video": str(external)}))
    return root


@pytest.fixture
def manager(tmp_path):
    return storage.ManagerStorage(tmp_path / "管理器 新目录")


def tree_bytes(root):
    # Only called before acquiring or after releasing the source owner lease.
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def review(source, manager):
    return legacy.inspect_legacy_source(source, manager_root=manager.root)


def capture(source, manager, expected, name="capture"):
    return legacy.capture_legacy_source(
        source,
        manager.root / "runtime" / name,
        manager_root=manager.root,
        expected_sha256=expected["source_sha256"],
    )


def try_exclusive(owner):
    script = """
import sqlite3,sys
connection=sqlite3.connect(sys.argv[1], timeout=0)
try:
    connection.execute('BEGIN EXCLUSIVE')
except sqlite3.OperationalError:
    print('blocked')
else:
    print('acquired')
finally:
    connection.close()
"""
    return subprocess.run(
        [sys.executable, "-I", "-c", script, str(owner)],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    ).stdout.strip()


@contextmanager
def held_exclusive(owner):
    script = """
import sqlite3,sys
connection=sqlite3.connect(sys.argv[1], timeout=0)
connection.execute('BEGIN EXCLUSIVE')
print('acquired',flush=True)
sys.stdin.readline()
connection.close()
"""
    process = subprocess.Popen(
        [sys.executable, "-I", "-c", script, str(owner)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout.readline().strip() == "acquired"
        yield
    finally:
        process.communicate("release\n", timeout=10)
        assert process.returncode == 0


def test_review_is_bounded_repeatable_and_does_not_register_or_modify(source, manager):
    before = tree_bytes(source)
    summaries = [review(source, manager) for _ in range(4)]
    assert all(item == summaries[0] for item in summaries)
    expected = summaries[0]
    assert expected["record_counts"] == {"tasks": 1, "completed_tasks": 1, "ledgers": 0}
    assert expected["file_count"] == len(before)
    assert expected["total_bytes"] == sum(map(len, before.values()))
    assert expected["source_path"] == str(source.absolute())
    assert expected["producer_version"] is expected["acceptance_schema"] is None
    assert expected["source_format"] == "recognized_preview_workspace"
    assert len(expected["source_sha256"]) == 64
    for field in (
        "source_modified",
        "normal_stop_snapshot",
        "tasks_automatically_started",
        "external_paths_followed",
    ):
        assert expected[field] is False
    assert tree_bytes(source) == before
    assert manager.list_workspaces() == manager.list_snapshots() == manager.list_releases() == []
    assert list((manager.root / "runtime" / "legacy-source-reviews").iterdir()) == []


def test_capture_keeps_real_source_lock_through_copy_and_does_not_create_snapshot(source, manager):
    before = tree_bytes(source)
    expected = review(source, manager)
    stage = manager.root / "runtime" / "capture"
    stage.mkdir()
    with capture(source, manager, expected) as copied:
        assert copied.summary == expected
        assert try_exclusive(source / "owner.sqlite") == "blocked"
        workspace = manager.create_workspace_from_capture(copied.data, copied.manifest)
        assert try_exclusive(source / "owner.sqlite") == "blocked"
        assert workspace["snapshot_id"] is workspace["parent_workspace_id"] is None
        assert workspace["source_workspace_id"] is None
        assert workspace["manifest_scope"] == "creation_copy"
    assert try_exclusive(source / "owner.sqlite") == "acquired"
    assert tree_bytes(source) == before
    data = manager.workspace_path(workspace["workspace_id"])
    assert (data / "settings.json").read_bytes() == before["settings.json"]
    assert (data / "feedback" / "old.zip").read_bytes() == before["feedback/old.zip"]
    assert not (data / "outside original.mp4").exists()
    assert manager.list_snapshots() == []
    assert manager.state()["workspace_id"] is None
    assert json.loads((stage / "source-verified.json").read_text())["source_unchanged"] is True


def test_live_old_owner_is_rejected_without_wait_or_source_changes(source, manager):
    before = tree_bytes(source)
    with held_exclusive(source / "owner.sqlite"):
        with pytest.raises(legacy.LegacySourceConflict, match="仍在使用"):
            review(source, manager)
    assert tree_bytes(source) == before
    assert manager.list_workspaces() == []


@pytest.mark.parametrize("active", [False, True])
def test_old_import_rejects_new_observation_layout_before_allocation(
    source, manager, monkeypatch, active
):
    from maple_vision.desktop_observation_workbench import DesktopObservationWorkbench

    observation_owner = source / "desktop-observations/owner.sqlite"
    observation_owner.parent.mkdir()
    observation_owner.touch()
    before = tree_bytes(source)
    observer = DesktopObservationWorkbench(source)
    if not active:
        assert observer.close()["closed"]

    def forbidden(*args, **kwargs):
        pytest.fail("unsupported new layout reached old source lease or target allocation")

    monkeypatch.setattr(legacy, "_review_stage", forbidden)
    monkeypatch.setattr(legacy, "_source_lease", forbidden)
    try:
        with pytest.raises(legacy.LegacySourceConflict, match="尚不支持含窗口观察记录"):
            review(source, manager)
        with pytest.raises(legacy.LegacySourceConflict, match="尚不支持含窗口观察记录"):
            with capture(source, manager, {"source_sha256": "a" * 64}):
                pytest.fail("unsupported new layout was imported")
        assert not (manager.root / "runtime").exists()
        if active:
            assert try_exclusive(observation_owner) == "blocked"
    finally:
        assert observer.close()["closed"]
    assert tree_bytes(source) == before
    assert manager.list_workspaces() == manager.list_snapshots() == []


@pytest.mark.parametrize("appears", ["before_inventory", "after_inventory"])
def test_late_normalized_observation_owner_is_never_read_or_unlocked(
    source, manager, monkeypatch, appears
):
    from maple_vision.desktop_observation_workbench import DesktopObservationWorkbench

    owner = source / "desktop-observations/owner.sqlite"
    original_inventory = legacy._inventory
    original_read = legacy._read
    observer = None
    owner_bytes = None
    before = tree_bytes(source)

    def create_observer():
        nonlocal observer, owner_bytes
        owner.parent.mkdir()
        with closing(sqlite3.connect(owner)) as db:
            db.execute("VACUUM")
        owner_bytes = owner.read_bytes()
        assert len(owner_bytes) >= 4096
        observer = DesktopObservationWorkbench(source)
        assert try_exclusive(owner) == "blocked"

    def inventory(path):
        if path == source and observer is None:
            if appears == "before_inventory":
                create_observer()
                return original_inventory(path)
            captured = original_inventory(path)
            create_observer()
            return captured
        return original_inventory(path)

    def read(path, maximum):
        if path == owner:
            pytest.fail("legacy capture ordinary-opened the independent observation owner")
        return original_read(path, maximum)

    monkeypatch.setattr(legacy, "_inventory", inventory)
    monkeypatch.setattr(legacy, "_read", read)
    try:
        with pytest.raises(legacy.LegacySourceConflict, match="窗口观察记录|文件清单.*变化"):
            review(source, manager)
        assert observer is not None and observer._lease is not None
        assert try_exclusive(owner) == "blocked"
    finally:
        if observer is not None:
            assert observer.close()["closed"]
    assert try_exclusive(owner) == "acquired"
    assert owner.read_bytes() == owner_bytes
    assert all((source / name).read_bytes() == raw for name, raw in before.items())
    assert manager.list_workspaces() == manager.list_snapshots() == []


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_observation_owner_sidecars_are_rejected_before_ordinary_read(
    source, manager, monkeypatch, suffix
):
    sidecar = source / ("desktop-observations/owner.sqlite" + suffix)
    sidecar.parent.mkdir()
    sidecar.write_bytes(b"authored independent runtime coordination bytes")
    before = tree_bytes(source)
    original_read = legacy._read

    def read(path, maximum):
        if path == sidecar:
            pytest.fail("unsupported observation coordination file was ordinary-read")
        return original_read(path, maximum)

    monkeypatch.setattr(legacy, "_read", read)
    with pytest.raises(legacy.LegacySourceConflict, match="窗口观察记录"):
        review(source, manager)
    assert tree_bytes(source) == before
    assert manager.list_workspaces() == manager.list_snapshots() == []


def test_second_in_process_review_cannot_release_first_capture_lock(source, manager):
    expected = review(source, manager)
    with capture(source, manager, expected):
        with pytest.raises(legacy.LegacySourceConflict, match="已有操作"):
            review(source, manager)
        assert try_exclusive(source / "owner.sqlite") == "blocked"
    assert try_exclusive(source / "owner.sqlite") == "acquired"


@pytest.mark.parametrize("state", ["queued", "running", "unrecognized"])
def test_nonterminal_or_unknown_old_tasks_are_rejected_without_repair(source, manager, state):
    with closing(sqlite3.connect(source / "sessions.sqlite")) as db:
        db.execute("UPDATE jobs SET state=?", (state,))
        db.commit()
    before = tree_bytes(source)
    with pytest.raises(legacy.LegacySourceConflict, match="不会改写或续跑"):
        review(source, manager)
    assert tree_bytes(source) == before
    assert manager.list_workspaces() == []
    assert list((manager.root / "runtime" / "legacy-source-reviews").iterdir()) == []


def test_real_practice_unknown_receipt_is_rejected_without_reconciliation(source, manager):
    from maple_vision.feedback_practice_workbench import _operation_value

    practice = source / "feedback-practice"
    practice.mkdir()
    pending = _operation_value(
        "a" * 32, "b" * 64, "unknown", None, None, None, "operation_incomplete"
    )
    raw = storage._canonical(pending)
    with closing(sqlite3.connect(practice / "practice.sqlite3")) as db:
        for table in ("practice_sessions", "practice_operations"):
            db.execute("CREATE TABLE " + table + " (" + storage._TABLES[table] + ")")
        db.execute(
            "INSERT INTO practice_operations VALUES (?,?,?,?,?)",
            ("a" * 32, "{}", "b" * 64, raw.decode(), hashlib.sha256(raw).hexdigest()),
        )
        db.commit()
    before = tree_bytes(source)
    with pytest.raises(legacy.LegacySourceConflict, match="未完成或未知状态的操作"):
        review(source, manager)
    assert tree_bytes(source) == before
    assert manager.list_workspaces() == []


@pytest.mark.parametrize("terminal", [True, False])
def test_environment_producer_receipts_are_only_read_during_legacy_import(
    source, manager, monkeypatch, terminal
):
    from uuid import uuid4

    from maple_vision.acceptance_workbench import AcceptanceWorkbench
    from maple_vision.environment_snapshot import EnvironmentSnapshotWorkbench

    acceptance = AcceptanceWorkbench(source / "acceptance")
    observed = acceptance.current_environment()
    command = {
        "action": "capture_environment",
        "case_binding": {
            "ledger_id": "a" * 32,
            "case_session_id": uuid4().hex,
            "case_id": "UA02",
            "plan_sha256": observed["plan_sha256"],
            "binding_sha256": "c" * 64,
            "ledger_identity_sha256": "d" * 64,
        },
        "payload": {"confirmed": True},
    }
    samples = []

    def sample():
        samples.append(1)
        if not terminal:
            raise KeyboardInterrupt("authored interrupted source, must never be resumed")
        return observed

    producer = EnvironmentSnapshotWorkbench(
        source / "acceptance/environment-snapshots", sample, binding_verifier=lambda _: None
    )
    if terminal:
        assert producer.execute_operation(uuid4().hex, command)["state"] == "completed"
    else:
        with pytest.raises(KeyboardInterrupt):
            producer.execute_operation(uuid4().hex, command)
    before = tree_bytes(source)

    def forbidden(*args, **kwargs):
        pytest.fail("legacy import instantiated or replayed an environment producer")

    monkeypatch.setattr(EnvironmentSnapshotWorkbench, "__init__", forbidden)
    monkeypatch.setattr(AcceptanceWorkbench, "current_environment", forbidden)
    if terminal:
        summary = review(source, manager)
        with capture(source, manager, summary) as captured:
            copied = manager.create_workspace_from_capture(captured.data, captured.manifest)
        destination = manager.workspace_path(copied["workspace_id"])
        for name, raw in before.items():
            if name.startswith("acceptance/environment-snapshots/") and name.endswith(".json"):
                assert (destination / name).read_bytes() == raw
    else:
        with pytest.raises(legacy.LegacySourceConflict, match="未完成或未知状态的操作"):
            review(source, manager)
        assert manager.list_workspaces() == []
    assert tree_bytes(source) == before and samples == [1]


@pytest.mark.parametrize("shm_exists", [True, False])
def test_committed_wal_is_imported_without_opening_or_changing_source_shm(
    source, manager, monkeypatch, shm_exists
):
    script = """
import os,sqlite3,sys
db=sqlite3.connect(sys.argv[1])
db.execute('PRAGMA journal_mode=WAL')
db.execute('PRAGMA wal_autocheckpoint=0')
db.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?)',
           ('wal-finished','run','finished','authored','{}','wal-only',None))
db.commit()
os._exit(0)
"""
    subprocess.run(
        [sys.executable, "-I", "-c", script, str(source / "sessions.sqlite")],
        check=True,
        timeout=10,
    )
    if not shm_exists:
        (source / "sessions.sqlite-shm").unlink()
    before = tree_bytes(source)
    assert "sessions.sqlite-wal" in before
    original_connect = sqlite3.connect

    def forbidden_source_database(database, *args, **kwargs):
        value = str(database)
        if value.startswith(source.as_uri()) or value.startswith(str(source)):
            assert value == (source / "owner.sqlite").as_uri() + "?mode=ro"
        return original_connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", forbidden_source_database)
    expected = review(source, manager)
    assert expected["record_counts"]["tasks"] == 2
    assert tree_bytes(source) == before
    with capture(source, manager, expected) as copied:
        workspace = manager.create_workspace_from_capture(copied.data, copied.manifest)
    assert tree_bytes(source) == before
    data = manager.workspace_path(workspace["workspace_id"])
    with closing(sqlite3.connect(data / "sessions.sqlite")) as db:
        assert db.execute("SELECT outcome FROM jobs WHERE id='wal-finished'").fetchone() == (
            "wal-only",
        )
        assert db.execute("PRAGMA journal_mode").fetchone() == ("delete",)
    assert not (data / "sessions.sqlite-wal").exists()
    assert not (data / "sessions.sqlite-shm").exists()


def test_changed_source_after_review_is_refused_and_capture_failure_is_retained(source, manager):
    expected = review(source, manager)
    (source / "settings.json").write_bytes(b"changed after review")
    before = tree_bytes(source)
    with pytest.raises(legacy.LegacySourceConflict, match="已确认的审查摘要"):
        with capture(source, manager, expected):
            pytest.fail("changed source cannot be yielded")
    assert tree_bytes(source) == before
    assert manager.list_workspaces() == []
    stage = manager.root / "runtime" / "capture"
    failure = json.loads((stage / "failure.json").read_text())
    assert failure["phase"] == "source_capture"
    assert failure["staging_retained"] is True
    assert (stage / "input" / "settings.json").read_bytes() == before["settings.json"]


def test_source_changed_during_consumer_is_detected_before_activation(source, manager):
    expected = review(source, manager)
    with pytest.raises(legacy.LegacySourceConflict, match="发生变化"):
        with capture(source, manager, expected) as copied:
            workspace = manager.create_workspace_from_capture(copied.data, copied.manifest)
            (source / "settings.json").write_bytes(b"external writer during confirmation")
    assert manager.state()["workspace_id"] is None
    assert manager.workspace(workspace["workspace_id"])["snapshot_id"] is None
    failure = json.loads((manager.root / "runtime" / "capture" / "failure.json").read_text())
    assert failure["phase"] == "source_revalidation"
    assert not (manager.root / "runtime" / "capture" / "source-verified.json").exists()


def test_changed_owner_metadata_is_refused_without_reading_owner_bytes_while_locked(
    source, manager
):
    expected = review(source, manager)
    info = (source / "owner.sqlite").stat()
    with pytest.raises(legacy.LegacySourceConflict, match="归属锁"):
        with capture(source, manager, expected):
            os.utime(source / "owner.sqlite", ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000))
    assert try_exclusive(source / "owner.sqlite") == "acquired"


@pytest.mark.parametrize("problem", ["owner_wal", "owner_sidecar", "corrupt", "unknown_db"])
def test_unsupported_source_storage_is_not_repaired(source, manager, problem):
    if problem == "owner_wal":
        with closing(sqlite3.connect(source / "owner.sqlite")) as db:
            db.execute("PRAGMA journal_mode=WAL")
    elif problem == "owner_sidecar":
        (source / "owner.sqlite-journal").write_bytes(b"unknown owner coordination file")
    elif problem == "corrupt":
        (source / "sessions.sqlite").write_bytes(b"corrupt source database")
    else:
        (source / "unknown.sqlite").write_bytes(b"unknown source database")
    before = tree_bytes(source)
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        review(source, manager)
    assert tree_bytes(source) == before
    assert manager.list_workspaces() == []


@pytest.mark.parametrize("location", ["root", "file", "directory"])
def test_source_links_are_rejected_without_following(source, manager, tmp_path, location):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "sentinel.txt").write_bytes(b"outside data")
    chosen = source
    try:
        if location == "root":
            chosen = tmp_path / "source-link"
            chosen.symlink_to(source, target_is_directory=True)
        elif location == "file":
            (source / "link.txt").symlink_to(outside / "sentinel.txt")
        else:
            (source / "linked-directory").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"this filesystem cannot create the link fixture: {exc}")
    with pytest.raises(ValueError):
        review(chosen, manager)
    assert (outside / "sentinel.txt").read_bytes() == b"outside data"
    assert manager.list_workspaces() == []


def test_capture_rejects_nonempty_staging_and_preserves_its_bytes(source, manager):
    expected = review(source, manager)
    stage = manager.root / "runtime" / "capture"
    stage.mkdir()
    (stage / "unknown.txt").write_bytes(b"earlier attempt must not be overwritten")
    with pytest.raises(legacy.LegacySourceConflict, match="已被使用"):
        with capture(source, manager, expected):
            pytest.fail("nonempty staging cannot be reused")
    assert tree_bytes(stage) == {"unknown.txt": b"earlier attempt must not be overwritten"}


@pytest.mark.parametrize("name", ["workspaces", "snapshots", "releases", "runtime"])
def test_capture_cannot_use_registry_directories_as_staging(source, manager, name):
    expected = review(source, manager)
    before = tree_bytes(manager.root / name)
    with pytest.raises(legacy.LegacySourceConflict, match="运行记录目录"):
        with legacy.capture_legacy_source(
            source,
            manager.root / name,
            manager_root=manager.root,
            expected_sha256=expected["source_sha256"],
        ):
            pytest.fail("registry staging cannot be used")
    assert tree_bytes(manager.root / name) == before


def test_review_crash_residues_are_bounded_and_never_deleted(source, manager):
    root = manager.root / "runtime" / "legacy-source-reviews"
    root.mkdir(parents=True)
    for index in range(legacy.MAX_REVIEW_STAGES):
        stage = root / (".review-crashed-" + str(index))
        stage.mkdir()
        (stage / "keep.txt").write_bytes(b"failed review evidence")
    before = tree_bytes(root)
    with pytest.raises(legacy.LegacySourceConflict, match="达到上限"):
        review(source, manager)
    assert tree_bytes(root) == before


def test_insufficient_space_does_not_touch_source_or_register_workspace(
    source, manager, monkeypatch
):
    before = tree_bytes(source)
    monkeypatch.setattr(legacy.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    with pytest.raises(legacy.LegacySourceConflict, match="磁盘空间不足"):
        review(source, manager)
    assert tree_bytes(source) == before
    assert manager.list_workspaces() == []


def test_changed_captured_bytes_cannot_be_registered(source, manager):
    expected = review(source, manager)
    with pytest.raises(ValueError):
        with capture(source, manager, expected) as copied:
            (copied.data / "settings.json").write_bytes(b"capture changed")
            manager.create_workspace_from_capture(copied.data, copied.manifest)
    assert manager.list_workspaces() == []
    assert (
        json.loads((manager.root / "runtime" / "capture" / "failure.json").read_text())["phase"]
        == "workspace_copy"
    )


def test_actual_unchanged_a_wheel_workspace_is_recognized(tmp_path, manager):
    archive = Path(__file__).parents[1] / "tests/fixtures/releases/MapleVision-0.13.0-A.zip"
    original = archive.read_bytes()
    assert hashlib.sha256(original).hexdigest() == (
        "6b7ffbc59af9410f1207221fa6493f5a8ae3444182ddce2b063cf6bc1c0e4ea4"
    )
    with zipfile.ZipFile(archive) as bundle:
        name = next(n for n in bundle.namelist() if n.endswith(".whl"))
        wheel = tmp_path / Path(name).name
        wheel.write_bytes(bundle.read(name))
    source = tmp_path / "actual previous A data"
    script = """
import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from maple_vision.workbench import Workbench
from maple_vision.acceptance_ledger import AcceptanceLedger
workspace=Workbench(Path(sys.argv[2]))
with workspace.db() as db:
    db.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?)',
               ('authored-in-real-a','run','finished','authored','{}','authored',None))
AcceptanceLedger(Path(sys.argv[2])/'acceptance', Path(sys.argv[3])).create()
workspace.close()
"""
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            script,
            str(wheel),
            str(source),
            str(Path(__file__).parents[1] / "engineering/user-acceptance-v1.json"),
        ],
        check=True,
        timeout=30,
    )
    before = tree_bytes(source)
    expected = review(source, manager)
    assert expected["record_counts"]["tasks"] == 1
    assert expected["record_counts"]["ledgers"] == 1
    assert expected["acceptance_schema"] == 1
    assert expected["producer_version"] is None
    with capture(source, manager, expected) as copied:
        workspace = manager.create_workspace_from_capture(copied.data, copied.manifest)
    assert manager.workspace(workspace["workspace_id"])["snapshot_id"] is None
    assert tree_bytes(source) == before
    assert archive.read_bytes() == original
