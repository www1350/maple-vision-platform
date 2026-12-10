"""Authored storage fixtures; no installation, native run or user acceptance is claimed."""

import hashlib
import importlib.util
import json
import os
import sqlite3
import stat
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest


@pytest.fixture
def storage_module(monkeypatch):
    directory = Path(__file__).resolve().parents[1] / "scripts" / "player_preview"
    monkeypatch.syspath_prepend(str(directory))
    spec = importlib.util.spec_from_file_location(
        "manager_storage", directory / "manager_storage.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_new_manager_has_no_active_version_or_workspace(storage_module, tmp_path):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    state = service.state()
    assert state["release_id"] is state["workspace_id"] is None
    assert type(state["revision"]) is int and state["revision"] == 0
    assert len(state["nonce"]) == 32


def test_deactivate_only_clears_exact_active_pointer_and_preserves_data(storage_module, tmp_path):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    release = installed(service, tmp_path)
    workspace = service.create_workspace()
    data = service.workspace_path(workspace["workspace_id"]) / "keep.txt"
    data.write_bytes(b"self-authored business bytes, retained")
    before = activate(service, release, workspace)
    after = service.deactivate(
        release["release_id"], expected_revision=before["revision"], expected_nonce=before["nonce"]
    )
    assert after["release_id"] is after["workspace_id"] is None
    assert after["revision"] == before["revision"] + 1 and after["nonce"] != before["nonce"]
    assert data.read_bytes() == b"self-authored business bytes, retained"
    assert service.list_releases() == [release]
    assert service.workspace(workspace["workspace_id"]) == workspace
    with pytest.raises(ValueError):
        service.deactivate(
            release["release_id"],
            expected_revision=before["revision"],
            expected_nonce=before["nonce"],
        )


@pytest.mark.parametrize("wrong", ["release", "nonce", "revision", "bool", "float"])
def test_deactivate_rejects_stale_or_typed_invalid_cas(storage_module, tmp_path, wrong):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    release = installed(service, tmp_path)
    workspace = service.create_workspace()
    state = activate(service, release, workspace)
    identity = "f" * 32 if wrong == "release" else release["release_id"]
    revision = {"revision": state["revision"] + 1, "bool": True, "float": 1.0}.get(
        wrong, state["revision"]
    )
    nonce = "f" * 32 if wrong == "nonce" else state["nonce"]
    with pytest.raises(ValueError):
        service.deactivate(identity, expected_revision=revision, expected_nonce=nonce)
    assert service.state() == state


def test_activation_does_not_accept_incomplete_maintenance_claim(storage_module, tmp_path):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    release = installed(service, tmp_path)
    workspace = service.create_workspace()
    path = service.release_path(release["release_id"])
    (path / "program-installation-claim.json").write_text('{"untrusted":true}')
    state = service.state()
    with pytest.raises(ValueError):
        activate(service, release, workspace)
    assert service.state() == state


def test_workspace_restore_is_a_real_new_copy(storage_module, tmp_path):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    source = tmp_path / "original"
    source.mkdir()
    (source / "settings.json").write_bytes(b'{"authored":true}\n')
    workspace = service.create_workspace(source)
    snapshot = service.snapshot_workspace(workspace["workspace_id"])
    restored = service.restore_snapshot(snapshot["snapshot_id"])
    first = service.workspace_path(workspace["workspace_id"]) / "settings.json"
    second = service.workspace_path(restored["workspace_id"]) / "settings.json"
    assert first.read_bytes() == second.read_bytes()
    assert first.stat().st_ino != second.stat().st_ino
    second.write_bytes(b"authored new data")
    assert first.read_bytes() == b'{"authored":true}\n'


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def bundle(tmp_path, label="a", *, mutate=None):
    files = {
        name: ("Self-authored storage fixture " + label + " / " + name).encode()
        for name in (
            "install.py",
            "start.py",
            "preview_common.py",
            "Install-Maple.cmd",
            "Start-Workbench.cmd",
            "Start-Practice.cmd",
            "README.txt",
            "requirements-player.txt",
            "requirements-runtime.txt",
            "requirements-workbench.txt",
            "acceptance/wheel-smoke.json",
            "maple_vision_platform-0.13.0-py3-none-any.whl",
        )
    }
    wheel = "maple_vision_platform-0.13.0-py3-none-any.whl"
    manifest = {
        "schema_version": 1,
        "kind": "maple_player_preview",
        "scope": "project_owned_synthetic_practice",
        "target_platform": "Windows",
        "real_client_execution": False,
        "source_checkout": {
            "commit": sha(label.encode())[:40],
            "tree": sha((label + "tree").encode())[:40],
            "tracked_dirty": False,
        },
        "package": {
            "name": "maple-vision-platform",
            "version": "0.13.0",
            "wheel": wheel,
            "wheel_sha256": sha(files[wheel]),
        },
        "prerequisites": {
            "python": "3.12",
            "python_bits": 64,
            "tk_required": True,
            "dependency_install_requires_network": True,
        },
        "files": [
            {"path": name, "sha256": sha(raw), "bytes": len(raw)}
            for name, raw in sorted(files.items())
        ],
    }
    if mutate is not None:
        mutate(files, manifest)
    files["manifest.json"] = encoded(manifest)
    path = tmp_path / (label + ".zip")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    return path, sha(path.read_bytes())


def installed(service, tmp_path, label="a"):
    path, digest = bundle(tmp_path, label)
    release = service.import_release(path, digest)
    root = service.release_path(release["release_id"])
    # A fake installation receipt is only for the storage unit seam. No native
    # verification, venv creation or installed Windows behavior is claimed.
    (root / "installation.json").write_bytes(
        encoded(
            {
                "installed": True,
                "package": release["package"],
                "source_checkout": release["source_checkout"],
            }
        )
    )
    python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    python.parent.mkdir(parents=True)
    python.write_bytes(b"Self-authored non-executable interpreter fixture")
    return release


def activate(service, release, workspace, state=None):
    state = state or service.state()
    return service.activate(
        release["release_id"],
        workspace["workspace_id"],
        expected_revision=state["revision"],
        expected_nonce=state["nonce"],
    )


def test_distinct_release_directories_stay_fixed_and_same_bundle_is_idempotent(
    storage_module, tmp_path
):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    first = installed(service, tmp_path, "a")
    first_path = service.release_path(first["release_id"])
    original = first_path.stat().st_ino
    second = installed(service, tmp_path, "b")
    path, digest = tmp_path / "a.zip", first["bundle_sha256"]
    assert service.import_release(path, digest) == first
    assert first["package"]["version"] == second["package"]["version"]
    assert first["package"]["wheel_sha256"] != second["package"]["wheel_sha256"]
    assert first_path == service.release_path(first["release_id"])
    assert first_path.stat().st_ino == original
    assert first_path != service.release_path(second["release_id"])
    assert len(service.list_releases()) == 2


def test_repacked_identical_code_does_not_become_second_version(storage_module, tmp_path):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    path, digest = bundle(tmp_path)
    service.import_release(path, digest)
    with zipfile.ZipFile(path, "a") as archive:
        archive.comment = b"repack"
    with pytest.raises(ValueError):
        service.import_release(path, sha(path.read_bytes()))
    # Same exact code with a different legal ZIP encoding also stays one version.
    with zipfile.ZipFile(path) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, raw in reversed(list(files.items())):
            archive.writestr(name, raw)
    with pytest.raises(ValueError, match="already registered"):
        service.import_release(path, sha(path.read_bytes()))
    assert len(service.list_releases()) == 1


@pytest.mark.parametrize(
    "change", ["sha", "traversal", "unregistered", "payload", "case", "symlink", "duplicate"]
)
def test_untrusted_archives_do_not_publish_or_change_state(storage_module, tmp_path, change):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    before = service.state()

    def mutate(files, manifest):
        if change == "traversal":
            files["../escape.txt"] = b"bad"
        elif change == "unregistered":
            files["extra.txt"] = b"bad"
        elif change == "payload":
            files["start.py"] = b"changed"
        elif change == "case":
            files["START.PY"] = files["start.py"]

    path, digest = bundle(tmp_path, mutate=mutate)
    if change in {"symlink", "duplicate"}:
        with zipfile.ZipFile(path, "a") as archive:
            if change == "symlink":
                item = zipfile.ZipInfo("link")
                item.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(item, "../escape")
            else:
                with pytest.warns(UserWarning, match="Duplicate"):
                    archive.writestr("start.py", b"changed")
        digest = sha(path.read_bytes())
    if change == "sha":
        digest = "0" * 64
    with pytest.raises((ValueError, OSError, zipfile.BadZipFile)):
        service.import_release(path, digest)
    assert service.state() == before
    assert service.list_releases() == []
    assert list((service.root / "releases").iterdir()) == []
    assert not (service.root / "escape.txt").exists()


@pytest.mark.parametrize(
    "field,value", [("revision", False), ("revision", 0.0), ("nonce", "0" * 32)]
)
def test_activation_rejects_non_integer_or_stale_nonce(storage_module, tmp_path, field, value):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    release, workspace = installed(service, tmp_path), service.create_workspace()
    before = service.state()
    command = dict(before)
    command[field] = value
    with pytest.raises(ValueError):
        activate(service, release, workspace, command)
    assert service.state() == before


def test_activation_cas_is_atomic_across_instances_and_old_nonce_cannot_replay(
    storage_module, tmp_path
):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    release, workspace = installed(service, tmp_path), service.create_workspace()
    before = service.state()

    def change(_):
        other = storage_module.ManagerStorage(service.root)
        try:
            return activate(other, release, workspace, before)
        except storage_module.ManagerStorageConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(change, range(2)))
    assert sum(value is not None for value in results) == 1
    assert service.state()["revision"] == 1
    with pytest.raises(storage_module.ManagerStorageConflict):
        activate(service, release, workspace, before)


def test_a_to_b_to_a_restore_never_overwrites_b_or_reuses_old_data(storage_module, tmp_path):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    a, b = installed(service, tmp_path, "a"), installed(service, tmp_path, "b")
    original = service.create_workspace()
    data = service.workspace_path(original["workspace_id"])
    (data / "config.txt").write_bytes(b"authored A")
    activate(service, a, original)
    snapshot = service.snapshot_workspace(original["workspace_id"])
    new = service.restore_snapshot(snapshot["snapshot_id"])
    activate(service, b, new)
    b_data = service.workspace_path(new["workspace_id"])
    (b_data / "config.txt").write_bytes(b"authored B only")
    recovered = service.restore_snapshot(snapshot["snapshot_id"])
    activate(service, a, recovered)
    assert (
        service.workspace_path(recovered["workspace_id"]) / "config.txt"
    ).read_bytes() == b"authored A"
    assert (b_data / "config.txt").read_bytes() == b"authored B only"
    assert len({original["workspace_id"], new["workspace_id"], recovered["workspace_id"]}) == 3
    assert service.state()["revision"] == 3
    assert recovered["tasks_automatically_started"] is False
    assert recovered["ready_for_user_acceptance"] is False


def test_uninstalled_or_changed_release_cannot_activate(storage_module, tmp_path):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    path, digest = bundle(tmp_path)
    release = service.import_release(path, digest)
    workspace = service.create_workspace()
    with pytest.raises((OSError, ValueError)):
        activate(service, release, workspace)
    root = service.release_path(release["release_id"])
    (root / "start.py").write_bytes(b"altered code")
    with pytest.raises(ValueError):
        service.release_path(release["release_id"])
    assert service.state()["revision"] == 0


def practice_database(module, root):
    root.mkdir(parents=True, exist_ok=True)
    path = root / "feedback-practice" / "practice.sqlite3"
    path.parent.mkdir()
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE practice_sessions (" + module._TABLES["practice_sessions"] + ")")
        db.execute(
            "INSERT INTO practice_sessions VALUES (?,?,?)",
            ("a" * 32, "authored raw JSON", "b" * 64),
        )
        db.commit()
    return path


def test_sqlite_backup_includes_committed_wal_and_preserves_raw_rows(storage_module, tmp_path):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    source = tmp_path / "source"
    database = practice_database(storage_module, source)
    with closing(sqlite3.connect(database)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("UPDATE practice_sessions SET receipt=?", ('{ "not": "reserialized" }\n',))
        writer.commit()
        assert Path(str(database) + "-wal").stat().st_size > 0
        copied = service.create_workspace(source)
        path = service.workspace_path(copied["workspace_id"]) / "feedback-practice/practice.sqlite3"
        with closing(sqlite3.connect(path)) as reader:
            assert (
                reader.execute("SELECT receipt FROM practice_sessions").fetchone()[0]
                == '{ "not": "reserialized" }\n'
            )
        assert not Path(str(path) + "-wal").exists()
    snapshot = service.snapshot_workspace(copied["workspace_id"])
    restored = service.restore_snapshot(snapshot["snapshot_id"])
    frozen = service.snapshot_path(snapshot["snapshot_id"]) / "feedback-practice/practice.sqlite3"
    restored_path = (
        service.workspace_path(restored["workspace_id"]) / "feedback-practice/practice.sqlite3"
    )
    assert frozen.read_bytes() == restored_path.read_bytes()
    assert frozen.stat().st_ino != restored_path.stat().st_ino


@pytest.mark.parametrize("mutation", ["path", "version", "table", "trigger", "column"])
def test_unknown_databases_are_refused_without_upgrading(storage_module, tmp_path, mutation):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    source = tmp_path / "source"
    database = practice_database(storage_module, source)
    with closing(sqlite3.connect(database)) as db:
        if mutation == "version":
            db.execute("PRAGMA user_version=9")
        elif mutation == "table":
            db.execute("CREATE TABLE unexpected(id TEXT)")
        elif mutation == "trigger":
            db.execute(
                "CREATE TRIGGER unexpected AFTER UPDATE ON practice_sessions BEGIN SELECT 1; END"
            )
        elif mutation == "column":
            db.execute("ALTER TABLE practice_sessions ADD COLUMN unexpected TEXT")
        db.commit()
    if mutation == "path":
        database.rename(source / "unrecognized.sqlite")
    with pytest.raises(ValueError, match="Unknown"):
        service.create_workspace(source)
    assert service.list_workspaces() == []


def test_actual_current_workbench_schema_is_copyable_without_running_tasks(
    storage_module, tmp_path
):
    from maple_vision.acceptance_workbench import AcceptanceWorkbench
    from maple_vision.desktop_observation_workbench import DesktopObservationWorkbench
    from maple_vision.feedback_practice_workbench import FeedbackPracticeWorkbench
    from maple_vision.workbench import Workbench

    source = tmp_path / "source"
    workbench = Workbench(source)
    workbench.close()
    assert DesktopObservationWorkbench(source).close()["closed"]
    AcceptanceWorkbench(source / "acceptance")
    FeedbackPracticeWorkbench(source / "feedback-practice")
    service = storage_module.ManagerStorage(tmp_path / "manager")
    result = service.create_workspace(source)
    assert {row["path"] for row in result["sqlite"]} == {
        "sessions.sqlite",
        "owner.sqlite",
        "desktop-observations/owner.sqlite",
        "acceptance/acceptance.sqlite",
        "feedback-practice/practice.sqlite3",
    }
    assert (
        next(row for row in result["sqlite"] if row["path"] == "acceptance/acceptance.sqlite")[
            "user_version"
        ]
        == 2
    )


def test_environment_case_copy_snapshot_restore_keeps_fixed_bytes_without_sampling(
    storage_module, tmp_path
):
    from uuid import uuid4

    from maple_vision.acceptance_observations import AcceptanceObservations
    from maple_vision.acceptance_workbench import AcceptanceWorkbench
    from maple_vision.environment_snapshot import EnvironmentSnapshotWorkbench
    from maple_vision.feedback_practice_workbench import FeedbackPracticeWorkbench

    source = tmp_path / "source"
    acceptance = AcceptanceWorkbench(source / "acceptance")
    samples = []

    def sample():
        samples.append(acceptance.current_environment())
        return samples[-1]

    producer = EnvironmentSnapshotWorkbench(
        acceptance.root / "environment-snapshots",
        sample,
        binding_verifier=lambda command: observations._verify_environment_binding(command),
    )
    observations = AcceptanceObservations(
        acceptance, FeedbackPracticeWorkbench(source / "feedback-practice"), environment=producer
    )
    ledger_id = acceptance.create()["ledger"]["ledger_id"]
    case = observations.create_case(
        ledger_id, case_id="UA02", expected_revision=0, request_id=uuid4().hex
    )
    result = observations.perform(
        ledger_id,
        case["case_session_id"],
        action="capture_environment",
        request_id=uuid4().hex,
        expected_case_revision=0,
        payload={"confirmed": True},
    )
    assert len(samples) == 1 and result["case_session"]["association_status"] == "partial"
    original = {
        p.relative_to(source).as_posix(): p.read_bytes() for p in source.rglob("*") if p.is_file()
    }
    database_name = "acceptance/environment-snapshots/environment.sqlite3"
    with closing(sqlite3.connect(source / database_name)) as db:
        original_rows = db.execute("SELECT * FROM environment_operations").fetchall()
    service = storage_module.ManagerStorage(tmp_path / "manager")
    copied = service.create_workspace(source)
    assert (
        next(row for row in copied["sqlite"] if row["path"] == database_name)["user_version"] == 1
    )
    snapshot = service.snapshot_workspace(copied["workspace_id"])
    restored = service.restore_snapshot(snapshot["snapshot_id"])
    destination = service.workspace_path(restored["workspace_id"])
    frozen = service.snapshot_path(snapshot["snapshot_id"])
    for name, raw in original.items():
        assert (source / name).read_bytes() == raw
        if not name.endswith((".sqlite", ".sqlite3")):
            assert (destination / name).read_bytes() == raw
    with closing(sqlite3.connect(destination / database_name)) as db:
        assert db.execute("SELECT * FROM environment_operations").fetchall() == original_rows
    assert (destination / database_name).read_bytes() == (frozen / database_name).read_bytes()
    assert (destination / database_name).stat().st_ino != (frozen / database_name).stat().st_ino

    def forbidden(*args):
        pytest.fail("restored historical access sampled or verified current environment")

    reopened_acceptance = AcceptanceWorkbench(destination / "acceptance")
    reopened = AcceptanceObservations(
        reopened_acceptance,
        FeedbackPracticeWorkbench(destination / "feedback-practice"),
        environment=EnvironmentSnapshotWorkbench(
            destination / "acceptance/environment-snapshots", forbidden, binding_verifier=forbidden
        ),
    )
    assert reopened.environment_detail(ledger_id, case["case_session_id"]) == result
    assert reopened.get_case(ledger_id, case["case_session_id"]) == result["case_session"]
    assert reopened_acceptance.get(ledger_id)["ledger"]["history"] == []
    assert len(samples) == 1 and restored["tasks_automatically_started"] is False


@pytest.mark.parametrize("mutation", ["path", "version", "table", "trigger", "column", "unique"])
def test_environment_storage_rejects_unknown_database_without_changing_source(
    storage_module, tmp_path, mutation
):
    source = tmp_path / "source"
    database = source / "acceptance/environment-snapshots/environment.sqlite3"
    database.parent.mkdir(parents=True)
    schema = storage_module._TABLES["environment_operations"]
    if mutation == "unique":
        schema = schema.replace(" UNIQUE", "")
    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE environment_operations (" + schema + ")")
        db.execute("PRAGMA user_version=" + ("2" if mutation == "version" else "1"))
        if mutation == "table":
            db.execute("CREATE TABLE unexpected(id TEXT)")
        elif mutation == "trigger":
            db.execute(
                "CREATE TRIGGER unexpected AFTER UPDATE ON environment_operations "
                "BEGIN SELECT 1; END"
            )
        elif mutation == "column":
            db.execute("ALTER TABLE environment_operations ADD COLUMN unexpected TEXT")
        db.commit()
    if mutation == "path":
        database = database.rename(source / "environment.sqlite3")
    before = database.read_bytes()
    service = storage_module.ManagerStorage(tmp_path / "manager")
    with pytest.raises(ValueError, match="Unknown"):
        service.create_workspace(source)
    assert database.read_bytes() == before and service.list_workspaces() == []


def test_observation_owner_lease_blocks_copy_then_closed_copy_snapshot_restore_succeed(
    storage_module, tmp_path
):
    from maple_vision.desktop_observation_workbench import (
        DesktopObservationConflict,
        DesktopObservationWorkbench,
    )

    source = tmp_path / "source"
    observer = DesktopObservationWorkbench(source)
    owner_name = "desktop-observations/owner.sqlite"
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            storage_module._copy_tree(source, tmp_path / "held-copy")
        # A failed copy must not release the actual running observer's lease.
        with pytest.raises(DesktopObservationConflict, match="已有只读观察服务占用"):
            DesktopObservationWorkbench(source)
    finally:
        assert observer.close()["closed"]
    original_owner = (source / owner_name).read_bytes()
    sentinel = source / "desktop-observations" / ("a" * 32) / "request.json"
    sentinel.parent.mkdir()
    sentinel.write_bytes(b'{"authored":"preserved interrupted observation"}\n')
    expected = sentinel.read_bytes()
    service = storage_module.ManagerStorage(tmp_path / "manager")
    copied = service.create_workspace(source)
    database = next(row for row in copied["sqlite"] if row["path"] == owner_name)
    assert database["user_version"] == 0 and database["rows"] == 0
    assert (source / owner_name).read_bytes() == original_owner
    snapshot = service.snapshot_workspace(copied["workspace_id"])
    restored = service.restore_snapshot(snapshot["snapshot_id"])
    frozen = service.snapshot_path(snapshot["snapshot_id"])
    destination = service.workspace_path(restored["workspace_id"])
    assert (destination / owner_name).read_bytes() == (frozen / owner_name).read_bytes()
    assert (destination / owner_name).stat().st_ino != (frozen / owner_name).stat().st_ino
    assert (destination / sentinel.relative_to(source)).read_bytes() == expected
    with closing(sqlite3.connect(destination / owner_name)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (0,)
        assert db.execute("SELECT name FROM sqlite_master").fetchall() == []
    reopened = DesktopObservationWorkbench(destination)
    assert reopened.catalog()["sessions"][0]["state"] == "interrupted"
    assert reopened.close()["closed"]


def test_confirmed_preview_survives_copy_snapshot_restore_without_native_reads(
    storage_module, tmp_path
):
    from PIL import Image

    from maple_vision.desktop_observation_series import ObservationSeriesConfig
    from maple_vision.desktop_observation_workbench import DesktopObservationWorkbench
    from maple_vision.desktop_window import WindowIdentity

    class AuthoredDesktop:
        identity = WindowIdentity(
            71, 72, 73, 134413202275462011, "Authored", "Backup source", (0, 0, 64, 48), 96
        )
        ns = 1_000_000_000
        captures = 0

        def clock(self):
            return self.ns

        def wait(self, seconds):
            self.ns += round(seconds * 1_000_000_000)

        def list_windows(self):
            return (self.identity,)

        def describe(self, handle):
            assert handle == self.identity.handle
            return self.identity

        def foreground_handle(self):
            return self.identity.handle

        def capture(self, identity):
            assert identity == self.identity
            self.captures += 1
            self.ns += 1_000_000
            return Image.new("RGB", (64, 48), (self.captures, 15, 23))

    source = tmp_path / "source"
    backend = AuthoredDesktop()
    observer = DesktopObservationWorkbench(
        source,
        backend_factory=lambda: backend,
        clock=backend.clock,
        wait=backend.wait,
        config=ObservationSeriesConfig(max_frames=1),
    )
    try:
        selected = observer.list_windows()["windows"][0]
        pending = observer.preview(selected["selection_token"])
        observer._worker.join(5)
        assert not observer._worker.is_alive()
        preview = observer.preview_detail(pending["id"])
        original_png = observer.preview_image(preview["id"])
        accepted = observer.start(
            preview["id"], confirmation_token=preview["confirmation_token"], confirmed=True
        )
        observer._worker.join(5)
        assert not observer._worker.is_alive()
        completed = observer.detail(accepted["id"])
        assert completed["verified"] and completed["completed_frames"] == 1
        assert backend.captures == 2
        confirmation = observer.saved_preview(completed["id"])
    finally:
        observer.close()
        if observer._worker is not None:
            observer._worker.join(5)
            assert not observer._worker.is_alive()
        if observer._reaper is not None:
            observer._reaper.join(5)
    original = {
        path.relative_to(source): path.read_bytes()
        for path in (observer.root / completed["id"]).rglob("*")
        if path.is_file()
    }
    service = storage_module.ManagerStorage(tmp_path / "manager")
    copied = service.create_workspace(source)
    snapshot = service.snapshot_workspace(copied["workspace_id"])
    restored = service.restore_snapshot(snapshot["snapshot_id"])

    def forbidden():
        pytest.fail("copy, restore or historical preview read invoked a native backend")

    for destination in (
        service.workspace_path(copied["workspace_id"]),
        service.snapshot_path(snapshot["snapshot_id"]),
        service.workspace_path(restored["workspace_id"]),
    ):
        assert all((destination / name).read_bytes() == raw for name, raw in original.items())
        reopened = DesktopObservationWorkbench(destination, backend_factory=forbidden)
        try:
            assert reopened.catalog()["active_id"] is None
            assert reopened.detail(completed["id"])["verified"] is True
            assert reopened.saved_preview(completed["id"]) == confirmation
            assert reopened.saved_member(completed["id"], "preview.png") == (
                original_png,
                "image/png",
            )
        finally:
            assert reopened.close()["closed"]
        assert all((destination / name).read_bytes() == raw for name, raw in original.items())
    assert all((source / name).read_bytes() == raw for name, raw in original.items())
    assert backend.captures == 2


def test_key_profile_sources_and_versions_survive_closed_copy_snapshot_restore(
    storage_module, tmp_path, monkeypatch
):
    from uuid import uuid4

    from PIL import Image

    from maple_vision import desktop_observation_workbench, desktop_window
    from maple_vision.catalog import canonical_json
    from maple_vision.desktop_observation_workbench import DesktopObservationWorkbench
    from maple_vision.desktop_window import WindowIdentity
    from maple_vision.input_bindings import (
        InputBindingProfile,
        confirm_input_profile,
        load_input_profile_confirmation,
    )
    from maple_vision.key_profile_history import KeyProfileHistory

    class AuthoredDesktop:
        identity = WindowIdentity(
            71, 72, 73, 134413202275462011, "Authored", "Key history", (0, 0, 320, 192), 96
        )
        ns = 1_000_000_000
        captures = 0

        def clock(self):
            return self.ns

        def wait(self, seconds):
            self.ns += round(seconds * 1_000_000_000)

        def list_windows(self):
            return (self.identity,)

        def describe(self, handle):
            assert handle == self.identity.handle
            return self.identity

        def foreground_handle(self):
            return self.identity.handle

        def capture(self, identity):
            assert identity == self.identity
            self.captures += 1
            self.ns += 1_000_000
            return Image.new("RGB", (320, 192), (self.captures, 15, 23))

    source = tmp_path / "source"
    backend = AuthoredDesktop()
    observer = DesktopObservationWorkbench(
        source, backend_factory=lambda: backend, clock=backend.clock, wait=backend.wait
    )
    history = KeyProfileHistory(source)
    confirmations = []
    versions = []
    legacy = source / "legacy-confirmations"
    legacy.mkdir()
    try:
        selected = observer.list_windows()["windows"][0]
        pending = observer.preview(selected["selection_token"])
        observer._worker.join(5)
        assert not observer._worker.is_alive()
        preview = observer.preview_detail(pending["id"])
        original_png = observer.preview_image(preview["id"])
        saved_source, created = history.save_source(
            {
                "request_id": uuid4().hex,
                "preview_id": preview["id"],
                "expected_window_sha256": preview["window_sha256"],
                "expected_png_sha256": sha(original_png),
                "confirmed": True,
            },
            observer.fixed_preview_source,
        )
        assert created and saved_source["image"]["png_sha256"] == sha(original_png)
        image = {
            "sha256": sha(original_png),
            "bytes": len(original_png),
            "media_type": "image/png",
            "width": 320,
            "height": 192,
        }
        grid = {
            "schema_version": 1,
            "row": "ASDFGHJKL",
            "anchors": [{"key": "A", "x": 64, "y": 64}, {"key": "L", "x": 224, "y": 64}],
            "algorithm_candidate_keys": ["A", "S"],
            "confirmed_content_keys": ["A", "S", "D"],
            "user_reviewed": True,
        }
        for revision, (key, review) in enumerate((("A", None), ("D", grid)), 1):
            profile = InputBindingProfile.from_key_map("作者按键样例", {key: "普通攻击"})
            confirmation = confirm_input_profile(
                profile, "browser_selected_image_digest", image, review
            )
            raw = canonical_json(confirmation).encode("utf-8")
            # Existing schema-1/2 files keep their original byte form and meaning.
            legacy_file = legacy / f"schema-{revision}.json"
            legacy_file.write_bytes(
                (json.dumps(confirmation, ensure_ascii=False, indent=2) + "\n")
                .replace("\n", "\r\n")
                .encode("utf-8")
            )
            version, created = history.save_version(
                {
                    "request_id": uuid4().hex,
                    "profile_id": None if not versions else versions[0]["profile_id"],
                    "parent_revision": revision - 1,
                    "source_id": saved_source["id"],
                    "expected_source_sha256": saved_source["source_sha256"],
                    "confirmation": confirmation,
                    "context": {
                        "role_label": profile.profile_id,
                        "client_version": None,
                        "layout_version": "作者布局",
                    },
                    "confirmed": True,
                }
            )
            assert created and version["revision"] == revision
            assert version["confirmation"] == confirmation
            assert version["confirmation_sha256"] == sha(raw)
            assert version["confirmation_bytes"] == len(raw)
            assert confirmation["schema_version"] == revision
            assert confirmation["source_image"]["image_bytes_uploaded"] is False
            assert version["source_bytes_saved"] is True
            assert history.confirmation(version["id"]) == raw
            versions.append(version)
            confirmations.append((profile, confirmation, raw, legacy_file.relative_to(source)))
        catalog = history.catalog()
        assert catalog["profiles"][0]["latest_revision"] == 2
        assert versions[1]["parent_version_id"] == versions[0]["id"]
        assert versions[1]["parent_version_sha256"] == versions[0]["version_sha256"]
        assert backend.captures == 1
    finally:
        history.close()
        assert observer.close()["closed"]

    def retained_bytes(root):
        return {
            path.relative_to(root): path.read_bytes()
            for directory in (root / "key-profile-library", root / "legacy-confirmations")
            for path in directory.rglob("*")
            if path.is_file()
        }

    original = retained_bytes(source)
    service = storage_module.ManagerStorage(tmp_path / "manager")
    copied = service.create_workspace(source)
    snapshot = service.snapshot_workspace(copied["workspace_id"])
    restored = service.restore_snapshot(snapshot["snapshot_id"])
    copies = (
        (service.workspace_path(copied["workspace_id"]), copied),
        (service.snapshot_path(snapshot["snapshot_id"]), snapshot),
        (service.workspace_path(restored["workspace_id"]), restored),
    )
    for destination, receipt in copies:
        raw_receipt = (destination.parent / "receipt.json").read_bytes()
        assert sha(raw_receipt) == receipt["manifest_sha256"]
        recorded = json.loads(raw_receipt)
        files = {row["path"]: (row["bytes"], row["sha256"]) for row in recorded["files"]}
        assert len(files) == receipt["files"]
        assert all(files[name.as_posix()] == (len(raw), sha(raw)) for name, raw in original.items())
        assert receipt["tasks_automatically_started"] is False

    def forbidden(*args, **kwargs):
        pytest.fail("historical key-profile access invoked a native backend or live owner check")

    monkeypatch.setattr(desktop_window, "NativeWindowsBackend", forbidden)
    monkeypatch.setattr(desktop_observation_workbench, "NativeWindowsBackend", forbidden)
    # These are current-code storage copies; no old A program opens a newer workspace.
    for destination, _receipt in copies:
        assert retained_bytes(destination) == original
        for name in original:
            assert not (source / name).samefile(destination / name)
            assert (destination / name).stat().st_nlink == 1
        reopened_observer = DesktopObservationWorkbench(destination, backend_factory=forbidden)
        reopened = KeyProfileHistory(destination, owner_check=forbidden)
        try:
            assert reopened_observer.catalog()["active_id"] is None
            assert reopened.catalog() == catalog
            assert reopened.source(saved_source["id"]) == saved_source
            assert reopened.source_image(saved_source["id"]) == original_png
            for version, (profile, confirmation, raw, legacy_name) in zip(
                versions, confirmations, strict=True
            ):
                assert reopened.version(version["id"]) == version
                assert reopened.confirmation(version["id"]) == raw
                assert load_input_profile_confirmation(destination / legacy_name) == (
                    profile,
                    confirmation,
                )
            for document in (catalog, saved_source, *versions):
                assert document["reference_only"] is True
                assert document["execution_authorized"] is False
        finally:
            reopened.close()
            assert reopened_observer.close()["closed"]
        assert retained_bytes(destination) == original
    assert retained_bytes(source) == original
    assert backend.captures == 1


@pytest.mark.parametrize("mutation", ["version", "table", "view", "different_owner_path"])
def test_observation_owner_allowlist_rejects_unknown_schema_or_other_paths(
    storage_module, tmp_path, mutation
):
    from maple_vision.desktop_observation_workbench import DesktopObservationWorkbench

    source = tmp_path / "source"
    assert DesktopObservationWorkbench(source).close()["closed"]
    owner = source / "desktop-observations/owner.sqlite"
    with closing(sqlite3.connect(owner)) as db:
        if mutation == "version":
            db.execute("PRAGMA user_version=1")
        elif mutation == "table":
            db.execute("CREATE TABLE unexpected(id TEXT)")
        elif mutation == "view":
            db.execute("CREATE VIEW unexpected AS SELECT 1 AS id")
        db.commit()
    if mutation == "different_owner_path":
        other = source / "elsewhere" / "owner.sqlite"
        other.parent.mkdir()
        owner = owner.rename(other)
    before = owner.read_bytes()
    service = storage_module.ManagerStorage(tmp_path / "manager")
    with pytest.raises(ValueError, match="Unknown"):
        service.create_workspace(source)
    assert service.list_workspaces() == [] and service.list_snapshots() == []
    assert owner.read_bytes() == before


def test_snapshot_replacement_and_source_byte_race_are_not_silently_rebound(
    storage_module, tmp_path, monkeypatch
):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    source = tmp_path / "source"
    source.mkdir()
    (source / "proof.txt").write_bytes(b"original")
    work = service.create_workspace(source)
    snapshot = service.snapshot_workspace(work["workspace_id"])
    path = service.snapshot_path(snapshot["snapshot_id"]) / "proof.txt"
    path.write_bytes(b"replaced")
    with pytest.raises(ValueError, match="bytes changed"):
        service.restore_snapshot(snapshot["snapshot_id"])
    original_read = storage_module._read
    calls = 0

    def replace(path, maximum):
        nonlocal calls
        raw = original_read(path, maximum)
        if path == source / "proof.txt":
            calls += 1
            if calls == 1:
                path.write_bytes(b"replaced")
        return raw

    monkeypatch.setattr(storage_module, "_read", replace)
    with pytest.raises(ValueError, match="changed"):
        service.create_workspace(source)
    assert len(service.list_workspaces()) == 1


@pytest.mark.parametrize("kind", ["file", "directory", "hardlink"])
def test_links_are_never_copied(storage_module, tmp_path, kind):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    source = tmp_path / "source"
    source.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "private.txt"
    target.write_bytes(b"authored outside")
    try:
        if kind == "hardlink":
            os.link(target, source / "link.txt")
        elif kind == "directory":
            (source / "link").symlink_to(outside, target_is_directory=True)
        else:
            (source / "link.txt").symlink_to(target)
    except OSError:
        pytest.skip("The OS does not permit this authored link")
    with pytest.raises(ValueError, match="link"):
        service.create_workspace(source)
    assert target.read_bytes() == b"authored outside"


def test_residual_stage_and_orphan_generation_consume_capacity(
    storage_module, tmp_path, monkeypatch
):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    monkeypatch.setattr(storage_module, "MAX_WORKSPACES", 2)
    (service.root / "workspaces" / ".stage-interrupted").mkdir()
    (service.root / "workspaces" / ("a" * 32)).mkdir()
    with pytest.raises(ValueError, match="capacity"):
        service.create_workspace()
    assert service.list_workspaces() == []


@pytest.mark.parametrize("constant", ["MAX_TREE_BYTES", "MAX_FILE_BYTES", "MAX_TREE_PATHS"])
def test_workspace_budgets_are_actual_and_prepublication(
    storage_module, tmp_path, monkeypatch, constant
):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    source = tmp_path / "source"
    source.mkdir()
    (source / "a").write_bytes(b"authored")
    (source / "b").write_bytes(b"authored")
    monkeypatch.setattr(storage_module, constant, 1)
    with pytest.raises(ValueError):
        service.create_workspace(source)
    assert service.list_workspaces() == []
    assert not list((service.root / "workspaces").iterdir())


def test_atomic_publication_never_replaces_an_existing_empty_directory(
    storage_module, tmp_path, monkeypatch
):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    publish = storage_module._publish
    collided = []

    def collide(stage, target):
        target.mkdir()
        collided.append((target, target.stat().st_ino))
        publish(stage, target)

    monkeypatch.setattr(storage_module, "_publish", collide)
    with pytest.raises(FileExistsError):
        service.create_workspace()
    assert service.list_workspaces() == []
    assert collided[0][0].stat().st_ino == collided[0][1]


def test_reparse_attributes_are_rejected_without_requiring_windows(storage_module):
    class AuthoredJunction:
        st_mode = stat.S_IFDIR | 0o755
        st_file_attributes = 0x400

    assert storage_module._not_link(AuthoredJunction()) is False


def test_stage_bytes_are_rechecked_after_receipt_write_before_publish(
    storage_module, tmp_path, monkeypatch
):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    source = tmp_path / "source"
    source.mkdir()
    (source / "proof.txt").write_bytes(b"original")
    write = storage_module._write

    def change(path, raw):
        write(path, raw)
        if path.name == "receipt.json":
            (path.parent / "data" / "proof.txt").write_bytes(b"replaced")

    monkeypatch.setattr(storage_module, "_write", change)
    with pytest.raises(ValueError, match="bytes changed"):
        service.create_workspace(source)
    assert service.list_workspaces() == []
    assert not list((service.root / "workspaces").iterdir())
    assert (source / "proof.txt").read_bytes() == b"original"


def test_orphan_database_sidecar_is_not_silently_omitted(storage_module, tmp_path):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    source = tmp_path / "source"
    source.mkdir()
    (source / "sessions.sqlite-wal").write_bytes(b"authored orphan saved bytes")
    with pytest.raises(ValueError, match="sidecar"):
        service.create_workspace(source)
    assert service.list_workspaces() == []


def test_manager_constructor_rejects_sidecar_links_before_sqlite_open(
    storage_module, tmp_path, monkeypatch
):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    outside = tmp_path / "outside"
    outside.write_bytes(b"authored unrelated file")
    try:
        Path(str(service.database) + "-journal").symlink_to(outside)
    except OSError:
        pytest.skip("OS does not permit authored symlinks")

    def no_open(*args, **kwargs):
        raise AssertionError("SQLite must not be opened through a sidecar link")

    monkeypatch.setattr(storage_module.sqlite3, "connect", no_open)
    with pytest.raises(ValueError, match="link"):
        storage_module.ManagerStorage(service.root)
    assert outside.read_bytes() == b"authored unrelated file"


def test_captured_release_manifest_cannot_switch_between_reads(
    storage_module, tmp_path, monkeypatch
):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    path, digest = bundle(tmp_path)
    release = service.import_release(path, digest)
    original = storage_module.verify_bundle

    def swap(root):
        manifest = json.loads((root / "manifest.json").read_bytes())
        (root / "start.py").write_bytes(b"changed but rehashed launch code")
        for row in manifest["files"]:
            if row["path"] == "start.py":
                row["sha256"] = sha((root / "start.py").read_bytes())
                row["bytes"] = (root / "start.py").stat().st_size
        (root / "manifest.json").write_bytes(encoded(manifest))
        return original(root)

    monkeypatch.setattr(storage_module, "verify_bundle", swap)
    with pytest.raises(ValueError, match="manifest|changed"):
        service.release_path(release["release_id"])


def test_explicit_reinstallation_preserves_failure_and_same_code_identity(storage_module, tmp_path):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    path, digest = bundle(tmp_path)
    first = service.import_release(path, digest)
    original = service.release_path(first["release_id"])
    (original / ".venv").mkdir()
    (original / ".venv" / "interrupted.txt").write_bytes(b"authored interrupted installation")
    (original / "install-failure.txt").write_bytes(b"authored offline dependency failure")
    assert service.import_release(path, digest) == first
    second = service.import_release(path, digest, new_installation_attempt=True)
    assert second["same_code_as"] == first["release_id"]
    assert second["code_id"] == first["code_id"]
    assert second["release_id"] != first["release_id"]
    assert not (service.release_path(second["release_id"]) / ".venv").exists()
    assert (original / "install-failure.txt").read_bytes() == b"authored offline dependency failure"
    assert service.state()["release_id"] is None


@pytest.mark.parametrize("value", [1, 0, "true", None])
def test_reinstallation_requires_a_strict_boolean(storage_module, tmp_path, value):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    path, digest = bundle(tmp_path)
    with pytest.raises(ValueError, match="boolean"):
        service.import_release(path, digest, new_installation_attempt=value)
    assert service.list_releases() == []


def test_explicit_reinstallation_requires_a_previously_registered_exact_archive(
    storage_module, tmp_path
):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    path, digest = bundle(tmp_path)
    with pytest.raises(ValueError, match="same registered bundle"):
        service.import_release(path, digest, new_installation_attempt=True)


@pytest.mark.parametrize("damaged", ["bundle/start.py", "bundle/manifest.json", "archive.zip"])
def test_explicit_reinstallation_can_replace_corrupt_payload_only_in_a_new_directory(
    storage_module, tmp_path, damaged
):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    path, digest = bundle(tmp_path)
    original_archive = path.read_bytes()
    first = service.import_release(path, digest)
    old = service.root / "releases" / first["release_id"]
    (old / damaged).write_bytes(b"authored damaged prior installation bytes")
    retained = {
        item.relative_to(old).as_posix(): item.read_bytes()
        for item in old.rglob("*")
        if item.is_file()
    }
    active = service.state()

    with pytest.raises(ValueError):
        service.import_release(path, digest)
    second = service.import_release(path, digest, new_installation_attempt=True)

    assert second["release_id"] != first["release_id"]
    assert second["same_code_as"] == first["release_id"]
    assert second["code_id"] == first["code_id"]
    assert second["source_checkout"] == first["source_checkout"]
    assert second["package"] == first["package"]
    assert second["bundle_sha256"] == digest
    assert service.release(second["release_id"]) == second
    assert (service.release_path(second["release_id"]).parent / "archive.zip").read_bytes() == (
        original_archive
    )
    assert {
        item.relative_to(old).as_posix(): item.read_bytes()
        for item in old.rglob("*")
        if item.is_file()
    } == retained
    assert path.read_bytes() == original_archive
    assert service.state() == active


@pytest.mark.parametrize("changed", ["source_checkout", "package", "code_id", "schema_version"])
def test_reinstallation_checks_complete_registration_against_the_fresh_archive(
    storage_module, tmp_path, changed
):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    path, digest = bundle(tmp_path)
    first = service.import_release(path, digest)
    old = service.root / "releases" / first["release_id"]
    receipt_path = old / "receipt.json"
    receipt = json.loads(receipt_path.read_bytes())
    if changed == "source_checkout":
        receipt[changed]["commit"] = "f" * 40
    elif changed == "package":
        receipt[changed]["version"] = "0.13.1"
    elif changed == "schema_version":
        receipt[changed] = True
    else:
        receipt[changed] = "f" * 64
    raw = encoded(receipt)
    receipt_path.write_bytes(raw)
    with closing(sqlite3.connect(service.database)) as db:
        db.execute(
            "UPDATE entries SET raw=?,sha256=? WHERE kind='releases' AND id=?",
            (raw.decode(), sha(raw), first["release_id"]),
        )
        db.commit()

    with pytest.raises(ValueError):
        service.import_release(path, digest, new_installation_attempt=True)
    assert {item.name for item in (service.root / "releases").iterdir()} == {first["release_id"]}


def test_reinstallation_rejects_changed_registration_bytes_and_bad_new_input(
    storage_module, tmp_path
):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    path, digest = bundle(tmp_path)
    original_archive = path.read_bytes()
    first = service.import_release(path, digest)
    old = service.root / "releases" / first["release_id"]
    (old / "bundle/start.py").write_bytes(b"authored damaged prior payload")
    receipt_path = old / "receipt.json"
    saved_receipt = receipt_path.read_bytes()
    receipt_path.write_bytes(saved_receipt + b"\n")
    with pytest.raises(ValueError, match="receipt bytes changed"):
        service.import_release(path, digest, new_installation_attempt=True)
    receipt_path.write_bytes(saved_receipt)
    path.write_bytes(b"authored invalid replacement ZIP")
    for supplied_digest in (digest, sha(path.read_bytes())):
        with pytest.raises(ValueError):
            service.import_release(path, supplied_digest, new_installation_attempt=True)
    path.write_bytes(original_archive)
    assert {item.name for item in (service.root / "releases").iterdir()} == {first["release_id"]}
    assert (old / "bundle/start.py").read_bytes() == b"authored damaged prior payload"


def test_sqlite_writer_after_captured_snapshot_is_detected(storage_module, tmp_path, monkeypatch):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    source = tmp_path / "source"
    database = practice_database(storage_module, source)
    copy = storage_module._database_copy

    def append(*args):
        result = copy(*args)
        with closing(sqlite3.connect(database)) as writer:
            writer.execute("UPDATE practice_sessions SET receipt='authored concurrent change'")
            writer.commit()
        return result

    monkeypatch.setattr(storage_module, "_database_copy", append)
    with pytest.raises(ValueError, match="writer changed"):
        service.create_workspace(source)
    assert service.list_workspaces() == []


def test_failed_database_commit_preserves_published_orphan_and_consumes_capacity(
    storage_module, tmp_path, monkeypatch
):
    service = storage_module.ManagerStorage(tmp_path / "manager")
    monkeypatch.setattr(storage_module, "MAX_WORKSPACES", 1)
    save = service._save

    def interrupted(*args):
        save(*args)
        raise OSError("authored failure before registry commit")

    monkeypatch.setattr(service, "_save", interrupted)
    with pytest.raises(OSError, match="authored failure"):
        service.create_workspace()
    assert service.list_workspaces() == []
    orphan = list((service.root / "workspaces").iterdir())
    assert len(orphan) == 1 and (orphan[0] / "receipt.json").is_file()
    monkeypatch.setattr(service, "_save", save)
    with pytest.raises(ValueError, match="capacity"):
        service.create_workspace()
    with pytest.raises(KeyError):
        service.workspace_path(orphan[0].name)


def test_legacy_acceptance_database_is_copied_without_automatic_migration(storage_module, tmp_path):
    from maple_vision.acceptance_workbench import AcceptanceWorkbench

    source = tmp_path / "source"
    acceptance = AcceptanceWorkbench(source / "acceptance")
    identity = acceptance.create()["ledger"]["ledger_id"]
    with closing(sqlite3.connect(acceptance.ledger.database)) as connection:
        for table in (
            "acceptance_case_operations",
            "acceptance_case_events",
            "acceptance_case_sessions",
        ):
            connection.execute("DROP TABLE " + table)
        connection.execute("PRAGMA user_version=1")
        connection.commit()
        expected = connection.execute(
            "SELECT * FROM acceptance_ledgers WHERE id=?", (identity,)
        ).fetchone()
    service = storage_module.ManagerStorage(tmp_path / "manager")
    result = service.create_workspace(source)
    database = service.workspace_path(result["workspace_id"]) / "acceptance/acceptance.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
        assert (
            connection.execute(
                "SELECT * FROM acceptance_ledgers WHERE id=?", (identity,)
            ).fetchone()
            == expected
        )
