"""Authored orchestration failures, not installed-version or Windows evidence.

The storage layer copies real fixture bytes and SQLite databases. Runtime effects
are explicit fakes so these tests cannot claim actual A/B installation or rollback.
"""

import hashlib
import importlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_player_manager_storage import bundle

HELPERS = Path(__file__).parents[1] / "scripts/player_preview"
sys.path.insert(0, str(HELPERS))
manager_module = importlib.import_module("version_manager")
runtime_module = importlib.import_module("manager_runtime")
storage_module = importlib.import_module("manager_storage")
preview_common = importlib.import_module("preview_common")


def authored_release(tmp_path, label, version):
    def change(files, manifest):
        manifest["package"]["version"] = version
        if version == "0.14.0":
            manifest["version_manager"] = preview_common.VERSION_MANAGER_CONTRACT
            for name in preview_common._MANAGER_HELPERS:
                files[name] = ("Self-authored non-executed helper fixture: " + name).encode()
            manifest["files"] = [
                {"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                for name, raw in sorted(files.items())
            ]

    return bundle(tmp_path, label, mutate=change)[0]


def acceptance_database(path, version):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        for name in ("acceptance_ledgers", "acceptance_results"):
            db.execute(
                "CREATE TABLE IF NOT EXISTS " + name + " (" + storage_module._TABLES[name] + ")"
            )
        if version == 2:
            for name in (
                "acceptance_case_sessions",
                "acceptance_case_events",
                "acceptance_case_operations",
            ):
                db.execute(
                    "CREATE TABLE IF NOT EXISTS " + name + " (" + storage_module._TABLES[name] + ")"
                )
        db.execute("PRAGMA user_version=" + str(version))
        db.commit()


class AuthoredRuntime:
    def __init__(self, root):
        self.root = root
        self.child = None
        self.ready = None
        self.open = False
        self.busy = False
        self.fail_install = False
        self.fail_start = False
        self.calls = []

    def install(self, location, release, directory):
        self.calls.append(("install", release["package"]["version"]))
        if self.fail_install:
            (location / "manager-install-failure.json").write_text('{"failed":true}')
            raise runtime_module.ManagerFailure("authored installation failure")
        python = runtime_module.environment_python(location)
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_bytes(b"authored non-executable interpreter; never run")
        identity = {
            "version": release["package"]["version"],
            "capabilities": {
                "acceptance_copy_migration_to_v2": release["package"]["version"] == "0.14.0"
            },
        }
        receipt = {
            "installed": True,
            "package": release["package"],
            "source_checkout": release["source_checkout"],
            "installed_identity": identity,
        }
        (location / "installation.json").write_bytes(runtime_module.canonical(receipt))
        return receipt

    def directory(self, path, *, create=False):
        return runtime_module.safe_directory(path, create=create)

    def migrate(self, location, release, workspace, directory):
        self.calls.append(("migrate", release["package"]["version"]))
        assert release["package"]["version"] == "0.14.0"
        acceptance_database(workspace / "acceptance/acceptance.sqlite", 2)
        return {"performed": True, "engineering_fake": True}

    def start(self, location, release, workspace, instance):
        self.calls.append(("start", release["package"]["version"]))
        if self.fail_start:
            (instance / "authored_failed.json").write_text(
                json.dumps(
                    {
                        "state": "failed",
                        "graceful": False,
                        "owned_process_exited": True,
                        "was_started": True,
                        "engineering_fake": True,
                    }
                )
            )
            raise runtime_module.ManagerFailure("authored startup failure")
        database = workspace / "acceptance/acceptance.sqlite"
        expected_schema = 1 if release["package"]["version"] == "0.13.0" else 2
        if database.exists():
            with closing(sqlite3.connect(database)) as db:
                assert db.execute("PRAGMA user_version").fetchone()[0] == expected_schema
        else:
            acceptance_database(database, expected_schema)
        self.ready = {
            "instance_id": instance.name,
            "workspace": str(workspace),
            "bundle": str(location),
            "pid": 123,
            "identity": {"version": release["package"]["version"]},
            "url": "http://127.0.0.1:4567/",
            "admission_open": False,
        }
        self.child = object()
        self.open = False
        return self.ready

    def activate(self):
        assert self.child is not None
        self.open = True
        return self.status()

    def status(self):
        if self.child is None:
            return {
                "state": "stopped",
                "url": None,
                "instance_id": None,
                "version": None,
                "busy_jobs": [],
            }
        return {
            "state": "running",
            "url": self.ready["url"] if self.open else None,
            "instance_id": self.ready["instance_id"],
            "version": self.ready["identity"]["version"],
            "busy_jobs": [{"id": "authored", "state": "running"}] if self.busy else [],
            "admission_open": self.open,
        }

    def stop(self):
        self.calls.append(("stop", self.ready["identity"]["version"]))
        if self.busy:
            raise runtime_module.ManagerBusy("authored busy job")
        receipt = {
            "graceful": True,
            "parent_disconnected": False,
            "instance_id": self.ready["instance_id"],
        }
        self.child = self.ready = None
        self.open = False
        return receipt

    def release_exited_handle(self):
        assert self.child is None

    def close(self):
        if self.child:
            raise runtime_module.ManagerBusy("still owns a running child")

    @staticmethod
    def recovered_exit(instance):
        if (instance / "unknown-launch").exists():
            return None
        if (instance / "authored_failed.json").exists():
            return json.loads((instance / "authored_failed.json").read_text())
        return {"state": "not_launched", "graceful": False}


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(manager_module, "RuntimeController", AuthoredRuntime)
    service = manager_module.VersionManager(tmp_path / "manager")
    yield service
    if service.runtime.child is not None:
        service.runtime.busy = False
        confirm(service, "stop")
    service.close()


def confirm(service, action, plan=None):
    if plan is None:
        plan = getattr(service, "plan_" + action)()
    return getattr(service, action)(plan["token"], plan["expected_revision"])


def install(service, path):
    return confirm(service, "install_and_switch", service.plan_import(path))


def authored_legacy_source(tmp_path, *, schema=1):
    """A storage-contract fixture, not evidence of a real previous application."""
    source = tmp_path / "旧工作台 独立数据"
    source.mkdir()
    (source / "owner.sqlite").write_bytes(b"")
    with closing(sqlite3.connect(source / "sessions.sqlite")) as db:
        for table in ("jobs", "key_steps", "sims"):
            db.execute("CREATE TABLE " + table + " (" + storage_module._TABLES[table] + ")")
        db.execute(
            "INSERT INTO jobs VALUES (?,?,?,?,?,?,?)",
            ("old-task", "run", "finished", "2026-12-01", '{"seed":7}', '{"steps":3}', None),
        )
        db.commit()
    acceptance_database(source / "acceptance/acceptance.sqlite", schema)
    (source / "saved-output.txt").write_bytes(b"authored completed source artifact")
    return source


def legacy_source_bytes(source):
    return {
        path.relative_to(source).as_posix(): path.read_bytes()
        for path in source.rglob("*")
        if path.is_file()
    }


def test_legacy_import_copies_new_generation_without_claiming_source_snapshot(manager, tmp_path):
    initial = install(manager, authored_release(tmp_path, "b", "0.14.0"))
    target = initial["active_release"]["release_id"]
    old_workspace = initial["active_workspace"]["workspace_id"]
    old_data = manager.storage.workspace_path(old_workspace)
    (old_data / "managed-only.txt").write_text("existing managed data")
    source = authored_legacy_source(tmp_path)
    original = legacy_source_bytes(source)
    before = manager.storage.state()
    plan = manager.plan_import_legacy(target, source)
    assert manager.storage.state() == before
    assert len(manager.storage.list_workspaces()) == 1
    assert manager.storage.list_snapshots() == []
    assert plan["legacy_import"]["producer_version"] is None
    assert plan["legacy_import"]["normal_stop_snapshot"] is False
    assert plan["legacy_import"]["record_counts"] == {
        "tasks": 1,
        "completed_tasks": 1,
        "ledgers": 0,
    }
    imported = confirm(manager, "import_legacy", plan)
    workspace = imported["active_workspace"]["workspace_id"]
    assert workspace != old_workspace
    assert imported["active_release"]["release_id"] == target
    assert imported["runtime"]["state"] == "stopped"
    receipt = manager.storage.workspace(workspace)
    assert receipt["snapshot_id"] is None and receipt["source_workspace_id"] is None
    assert receipt["manifest_scope"] == "creation_copy"
    copied = manager.storage.workspace_path(workspace)
    assert (copied / "saved-output.txt").read_bytes() == original["saved-output.txt"]
    assert not (copied / "managed-only.txt").exists()
    assert (old_data / "managed-only.txt").read_text() == "existing managed data"
    with closing(sqlite3.connect(copied / "sessions.sqlite")) as db:
        assert db.execute("SELECT id,state FROM jobs").fetchall() == [("old-task", "finished")]
    with closing(sqlite3.connect(copied / "acceptance/acceptance.sqlite")) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
    assert legacy_source_bytes(source) == original
    assert len(manager.storage.list_releases()) == 1
    assert {row["source_workspace_id"] for row in manager.storage.list_snapshots()} == {
        old_workspace
    }
    phases = [e["data"]["phase"] for e in manager._events() if e["kind"] == "operation_phase"]
    assert phases.index("legacy_source_verified_unchanged") < phases.index("snapshot_created")


def test_legacy_source_changed_after_review_fails_before_new_generation(manager, tmp_path):
    initial = install(manager, authored_release(tmp_path, "b", "0.14.0"))
    source = authored_legacy_source(tmp_path)
    plan = manager.plan_import_legacy(initial["active_release"]["release_id"], source)
    active = manager.storage.state()
    (source / "saved-output.txt").write_text("changed after review")
    with pytest.raises(ValueError):
        confirm(manager, "import_legacy", plan)
    assert manager.storage.state() == active
    assert len(manager.storage.list_workspaces()) == 1
    assert manager.storage.list_snapshots() == []
    assert manager.status()["last_operation"]["phase"] == "legacy_source_capture"
    assert manager.status()["last_operation"]["state"] == "failed"


def test_legacy_source_changed_after_copy_does_not_activate(manager, tmp_path, monkeypatch):
    initial = install(manager, authored_release(tmp_path, "b", "0.14.0"))
    source = authored_legacy_source(tmp_path)
    plan = manager.plan_import_legacy(initial["active_release"]["release_id"], source)
    active = manager.storage.state()
    create = manager.storage.create_workspace_from_capture

    def changed(data, manifest):
        copied = create(data, manifest)
        (source / "saved-output.txt").write_text("independent writer changed the source")
        return copied

    monkeypatch.setattr(manager.storage, "create_workspace_from_capture", changed)
    with pytest.raises(ValueError):
        confirm(manager, "import_legacy", plan)
    assert manager.storage.state() == active
    assert len(manager.storage.list_workspaces()) == 2
    assert manager.storage.list_snapshots() == []
    assert manager.status()["last_operation"]["phase"] == "legacy_source_capture"
    assert not any(
        event["kind"] == "operation_phase"
        and event["data"]["phase"] == "legacy_source_verified_unchanged"
        for event in manager._events()
    )


@pytest.mark.parametrize("failure", ["migration", "startup"])
def test_legacy_import_preserves_source_and_active_pointer_on_target_failure(
    manager, tmp_path, monkeypatch, failure
):
    initial = install(manager, authored_release(tmp_path, "b", "0.14.0"))
    source = authored_legacy_source(tmp_path)
    original = legacy_source_bytes(source)
    plan = manager.plan_import_legacy(initial["active_release"]["release_id"], source)
    active = manager.storage.state()
    if failure == "startup":
        manager.runtime.fail_start = True
    else:

        def fail(*args):
            raise runtime_module.ManagerFailure("authored copy migration failure")

        monkeypatch.setattr(manager.runtime, "migrate", fail)
    with pytest.raises(runtime_module.ManagerFailure):
        confirm(manager, "import_legacy", plan)
    assert manager.storage.state() == active
    assert legacy_source_bytes(source) == original
    assert len(manager.storage.list_workspaces()) == 2
    assert manager.status()["last_operation"]["phase"] == (
        "migration" if failure == "migration" else "startup_verification"
    )
    assert manager.status()["last_operation"]["state"] == "failed"


def test_repeated_legacy_confirmation_cannot_allocate_or_replay(manager, tmp_path):
    initial = install(manager, authored_release(tmp_path, "b", "0.14.0"))
    source = authored_legacy_source(tmp_path)
    plan = manager.plan_import_legacy(initial["active_release"]["release_id"], source)
    confirm(manager, "import_legacy", plan)
    active = manager.storage.state()
    workspaces = manager.storage.list_workspaces()
    snapshots = manager.storage.list_snapshots()
    calls = list(manager.runtime.calls)
    with pytest.raises(runtime_module.ManagerConflict, match="stale"):
        confirm(manager, "import_legacy", plan)
    assert manager.storage.state() == active
    assert manager.storage.list_workspaces() == workspaces
    assert manager.storage.list_snapshots() == snapshots
    assert manager.runtime.calls == calls


def test_busy_manager_refuses_legacy_review_before_reading_source(manager, tmp_path, monkeypatch):
    initial = install(manager, authored_release(tmp_path, "b", "0.14.0"))
    confirm(manager, "start")
    manager.runtime.busy = True

    def unexpected(*args, **kwargs):
        pytest.fail("busy source review must not inspect external data")

    monkeypatch.setattr(manager_module, "inspect_legacy_source", unexpected)
    with pytest.raises(runtime_module.ManagerConflict):
        manager.plan_import_legacy(initial["active_release"]["release_id"], tmp_path / "missing")
    assert len(manager.storage.list_workspaces()) == 1
    assert manager.storage.list_snapshots() == []


def test_legacy_v2_source_cannot_be_opened_by_old_a(manager, tmp_path):
    initial = install(manager, authored_release(tmp_path, "a", "0.13.0"))
    source = authored_legacy_source(tmp_path, schema=2)
    plan = manager.plan_import_legacy(initial["active_release"]["release_id"], source)
    active = manager.storage.state()
    with pytest.raises(runtime_module.ManagerConflict, match="新记录格式"):
        confirm(manager, "import_legacy", plan)
    assert manager.storage.state() == active
    assert len(manager.storage.list_workspaces()) == 1
    assert manager.storage.list_snapshots() == []


def test_legacy_source_inside_manager_storage_is_not_external(manager, tmp_path):
    initial = install(manager, authored_release(tmp_path, "b", "0.14.0"))
    active = manager.storage.state()
    with pytest.raises(ValueError, match="管理器"):
        manager.plan_import_legacy(
            initial["active_release"]["release_id"],
            Path(initial["active_workspace"]["data_path"]),
        )
    assert manager.storage.state() == active
    assert len(manager.storage.list_workspaces()) == 1


def test_authored_a_b_a_preserves_original_and_newer_data_with_real_independent_copies(
    manager, tmp_path
):
    first = install(manager, authored_release(tmp_path, "a", "0.13.0"))
    release_a = first["active_release"]["release_id"]
    workspace_a = Path(first["active_workspace"]["data_path"])
    (workspace_a / "owned.txt").write_text("A data")
    confirm(manager, "start")
    second = install(manager, authored_release(tmp_path, "b", "0.14.0"))
    release_b = second["active_release"]["release_id"]
    workspace_b = Path(second["active_workspace"]["data_path"])
    assert workspace_a != workspace_b
    assert (workspace_b / "owned.txt").read_text() == "A data"
    (workspace_b / "owned.txt").write_text("B new data")
    assert (workspace_a / "owned.txt").read_text() == "A data"
    assert second["runtime"]["state"] == "stopped" and second["runtime"]["url"] is None
    assert manager.runtime.calls.count(("migrate", "0.14.0")) == 1

    restored = confirm(manager, "switch_release", manager.plan_switch(release_a))
    workspace_a2 = Path(restored["active_workspace"]["data_path"])
    assert workspace_a2 not in (workspace_a, workspace_b)
    assert (workspace_a2 / "owned.txt").read_text() == "A data"
    assert (workspace_b / "owned.txt").read_text() == "B new data"
    assert ("migrate", "0.13.0") not in manager.runtime.calls
    with closing(sqlite3.connect(workspace_a2 / "acceptance/acceptance.sqlite")) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1

    returned = confirm(manager, "switch_release", manager.plan_switch(release_b))
    workspace_b2 = Path(returned["active_workspace"]["data_path"])
    assert workspace_b2 not in (workspace_a, workspace_b, workspace_a2)
    assert (workspace_b2 / "owned.txt").read_text() == "B new data"
    assert all(row["ready_for_user_acceptance"] is False for row in returned["releases"])


def test_busy_own_job_refuses_switch_without_snapshot_or_active_pointer_change(manager, tmp_path):
    install(manager, authored_release(tmp_path, "a", "0.13.0"))
    confirm(manager, "start")
    old = manager.storage.state()
    manager.runtime.busy = True
    plan = manager.plan_import(authored_release(tmp_path, "b", "0.14.0"))
    with pytest.raises(runtime_module.ManagerBusy):
        confirm(manager, "install_and_switch", plan)
    assert manager.storage.state() == old
    assert manager.storage.list_snapshots() == []
    assert manager.runtime.status()["state"] == "running"
    assert manager.runtime.status()["busy_jobs"]
    assert manager.status()["last_operation"]["state"] == "failed"


@pytest.mark.parametrize("phase", ["install", "start"])
def test_failed_candidate_is_retained_without_becoming_active(manager, tmp_path, phase):
    initial = install(manager, authored_release(tmp_path, "a", "0.13.0"))
    old = manager.storage.state()
    confirm(manager, "start")
    setattr(manager.runtime, "fail_" + phase, True)
    plan = manager.plan_import(authored_release(tmp_path, "b", "0.14.0"))
    with pytest.raises(runtime_module.ManagerFailure):
        confirm(manager, "install_and_switch", plan)
    assert manager.storage.state() == old
    assert (
        manager.status()["active_release"]["release_id"] == initial["active_release"]["release_id"]
    )
    assert len(manager.storage.list_releases()) == 2
    if phase == "install":
        assert manager.runtime.status()["state"] == "running"
    else:
        assert manager.runtime.status()["state"] == "stopped"
        assert len(manager.storage.list_workspaces()) == 2


def test_stale_and_consumed_confirmation_cannot_reexecute(manager, tmp_path):
    first = manager.plan_import(authored_release(tmp_path, "a", "0.13.0"))
    newer = manager.plan_import(tmp_path / "a.zip")
    with pytest.raises(runtime_module.ManagerConflict, match="stale"):
        confirm(manager, "install_and_switch", first)
    assert manager.runtime.calls == []
    confirm(manager, "install_and_switch", newer)
    calls = list(manager.runtime.calls)
    with pytest.raises(runtime_module.ManagerConflict, match="consumed"):
        confirm(manager, "install_and_switch", newer)
    assert manager.runtime.calls == calls


def test_exact_revision_rejects_boolean_and_storage_nonce_drift(manager, tmp_path):
    plan = manager.plan_import(authored_release(tmp_path, "a", "0.13.0"))
    with pytest.raises(ValueError, match="exact"):
        manager.install_and_switch(plan["token"], True)
    with closing(sqlite3.connect(manager.storage.database)) as db:
        raw = json.loads(db.execute("SELECT raw FROM active").fetchone()[0])
        raw["nonce"] = "a" * 32
        encoded = runtime_module.canonical(raw)
        db.execute(
            "UPDATE active SET raw=?,sha256=?",
            (encoded.decode(), hashlib.sha256(encoded).hexdigest()),
        )
        db.commit()
    with pytest.raises(runtime_module.ManagerConflict, match="changed"):
        confirm(manager, "install_and_switch", plan)
    assert manager.runtime.calls == []


def test_explicit_same_code_reinstall_has_new_directory_and_no_second_code_identity(
    manager, tmp_path
):
    path = authored_release(tmp_path, "a", "0.13.0")
    first = manager.plan_import(path)
    same = manager.plan_import(path)
    retry = manager.plan_import(path, new_installation_attempt=True)
    assert same["target_release"]["release_id"] == first["target_release"]["release_id"]
    assert retry["target_release"]["release_id"] != same["target_release"]["release_id"]
    assert retry["target_release"]["code_id"] == first["target_release"]["code_id"]
    assert retry["target_release"]["same_code_as"] == first["target_release"]["release_id"]
    assert retry["new_installation_attempt"] is True


def test_only_one_manager_owns_directory_and_it_can_move_to_single_worker_thread(manager):
    with pytest.raises(sqlite3.OperationalError):
        manager_module.VersionManager(manager.root)
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1) as executor:
        assert executor.submit(manager.status).result()["revision"] == 0


def test_restart_preserves_current_generation_without_replaying_old_operations(
    manager, tmp_path, monkeypatch
):
    initial = install(manager, authored_release(tmp_path, "a", "0.13.0"))
    manager.close()
    restored = manager_module.VersionManager(manager.root)
    try:
        assert restored.runtime.calls == []
        assert restored.status()["active_workspace"] == initial["active_workspace"]
        assert restored.status()["runtime"]["state"] == "stopped"
    finally:
        restored.close()


def test_unknown_prior_launch_is_not_adopted_using_pid_or_port(manager, tmp_path):
    initial = install(manager, authored_release(tmp_path, "a", "0.13.0"))
    identity = "d" * 32
    directory = manager.root / "runtime/instances" / identity
    directory.mkdir()
    (directory / "unknown-launch").write_text("authored unknown child outcome")
    manager._append(
        "runtime_launch_requested",
        {
            "operation_id": "e" * 32,
            "instance_id": identity,
            "release_id": initial["active_release"]["release_id"],
            "version": "0.13.0",
            "workspace_id": initial["active_workspace"]["workspace_id"],
        },
    )
    state = manager.status()
    assert state["runtime"]["state"] == "unowned_pending" and state["runtime"]["url"] is None
    calls = list(manager.runtime.calls)
    with pytest.raises(runtime_module.ManagerConflict, match="PID"):
        manager.plan_start()
    assert manager.runtime.calls == calls


def test_active_pointer_cas_failure_occurs_after_candidate_normally_stopped(
    manager, tmp_path, monkeypatch
):
    install(manager, authored_release(tmp_path, "a", "0.13.0"))
    old = manager.storage.state()
    plan = manager.plan_import(authored_release(tmp_path, "b", "0.14.0"))

    def fail(*args, **kwargs):
        assert manager.runtime.status()["state"] == "stopped"
        raise runtime_module.ManagerConflict("authored CAS conflict")

    monkeypatch.setattr(manager.storage, "activate", fail)
    with pytest.raises(runtime_module.ManagerConflict, match="CAS"):
        confirm(manager, "install_and_switch", plan)
    assert manager.storage.state() == old
    assert manager.runtime.status()["state"] == "stopped"
    assert manager.status()["last_operation"]["phase"] == "activation"


@pytest.mark.parametrize("relative", ["runtime", "runtime/operations", "runtime/instances"])
def test_runtime_directories_cannot_publish_through_preexisting_links(tmp_path, relative):
    root, outside = tmp_path / "manager", tmp_path / "unrelated"
    root.mkdir()
    outside.mkdir()
    alias = root / relative
    alias.parent.mkdir(parents=True, exist_ok=True)
    try:
        alias.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("OS cannot create authored symlinks")
    service = None
    try:
        with pytest.raises(ValueError):
            service = manager_module.VersionManager(root)
            if relative.endswith("instances"):
                service._launch(
                    "a" * 32,
                    {"release_id": "b" * 32, "package": {"version": "0.13.0"}},
                    {"workspace_id": "c" * 32},
                )
            else:
                service._directory("a" * 32, "install")
        assert list(outside.iterdir()) == [], "managed runtime must not write outside its own root"
    finally:
        if service is not None:
            service.close()


def test_new_copy_uses_latest_saved_data_across_repeated_installs(manager, tmp_path):
    archive = authored_release(tmp_path, "a", "0.13.0")
    original = install(manager, archive)
    original_id = original["active_release"]["release_id"]
    newer = install(manager, authored_release(tmp_path, "b", "0.14.0"))
    newer_id = newer["active_release"]["release_id"]

    second = confirm(
        manager, "install_and_switch", manager.plan_import(archive, new_installation_attempt=True)
    )
    (Path(second["active_workspace"]["data_path"]) / "owned.txt").write_text("older second A")
    confirm(manager, "switch_release", manager.plan_switch(newer_id))
    restored = confirm(manager, "switch_release", manager.plan_switch(original_id))
    (Path(restored["active_workspace"]["data_path"]) / "owned.txt").write_text("latest original A")
    confirm(manager, "switch_release", manager.plan_switch(newer_id))

    plan = manager.plan_import(archive, new_installation_attempt=True)
    snapshot = manager.storage.snapshot_path(plan["restore_snapshot_id"])
    assert (snapshot / "owned.txt").read_text() == "latest original A"


def test_proven_failed_b_start_can_explicitly_recover_a_without_copying_failed_b(manager, tmp_path):
    first = install(manager, authored_release(tmp_path, "a", "0.13.0"))
    second = install(manager, authored_release(tmp_path, "b", "0.14.0"))
    original_b = Path(second["active_workspace"]["data_path"])
    (original_b / "new-b-data.txt").write_bytes(b"authored B record retained after failed start")
    snapshot_ids = [item["snapshot_id"] for item in manager.storage.list_snapshots()]
    manager.runtime.fail_start = True
    with pytest.raises(runtime_module.ManagerFailure):
        confirm(manager, "start")
    manager.runtime.fail_start = False
    plan = manager.plan_switch(first["active_release"]["release_id"])
    assert plan["recovery_mode"] == "restore_saved_version_preserve_failed_generation"
    assert plan["source_generation_verified_for_copy"] is False
    restored = confirm(manager, "switch_release", plan)
    assert restored["active_release"]["package"]["version"] == "0.13.0"
    assert [item["snapshot_id"] for item in manager.storage.list_snapshots()] == snapshot_ids
    assert (
        original_b / "new-b-data.txt"
    ).read_bytes() == b"authored B record retained after failed start"
    assert not (Path(restored["active_workspace"]["data_path"]) / "new-b-data.txt").exists()
    preserved = restored["preserved_failed_generations"][-1]
    assert preserved["workspace_id"] == second["active_workspace"]["workspace_id"]
    assert preserved["snapshot_created"] is False and preserved["return_ready"] is False
    with pytest.raises(runtime_module.ManagerConflict, match="retained"):
        manager.plan_switch(second["active_release"]["release_id"])


@pytest.mark.parametrize("damage", ["installation", "bundle_file", "interpreter"])
def test_invalid_b_is_listed_without_locking_out_healthy_a_recovery(manager, tmp_path, damage):
    first = install(manager, authored_release(tmp_path, "a", "0.13.0"))
    second = install(manager, authored_release(tmp_path, "b", "0.14.0"))
    location = manager.storage.release_path(second["active_release"]["release_id"])
    if damage == "installation":
        (location / "installation.json").write_bytes(b"{")
    elif damage == "bundle_file":
        (location / "README.txt").unlink()
    else:
        runtime_module.environment_python(location).unlink()
    state = manager.status()
    assert state["active_release"]["integrity_state"] == "invalid"
    assert state["active_release"]["installation_state"] == "invalid"
    assert any(
        item["release_id"] == first["active_release"]["release_id"]
        and item["integrity_state"] == "valid"
        for item in state["releases"]
    )
    plan = manager.plan_switch(first["active_release"]["release_id"])
    assert plan["recovery_mode"] == "restore_saved_version_preserve_failed_generation"
    assert (
        confirm(manager, "switch_release", plan)["active_release"]["package"]["version"] == "0.13.0"
    )


@pytest.mark.parametrize("condition", ["live_invalid", "failed_alive", "unknown"])
def test_fault_recovery_never_accepts_live_or_unknown_ownership(
    manager, tmp_path, monkeypatch, condition
):
    a = install(manager, authored_release(tmp_path, "a", "0.13.0"))
    b = install(manager, authored_release(tmp_path, "b", "0.14.0"))
    location = manager.storage.release_path(b["active_release"]["release_id"])
    (location / "README.txt").unlink()
    identity = "f" * 32
    directory = manager.root / "runtime/instances" / identity
    directory.mkdir()
    if condition == "unknown":
        (directory / "unknown-launch").write_bytes(b"authored unknown instance")
    else:
        manager.runtime.ready = {
            "instance_id": identity,
            "identity": {"version": "0.14.0"},
            "url": "http://127.0.0.1:4567/",
        }
        manager.runtime.child = SimpleNamespace(process=SimpleNamespace(poll=lambda: None))
        manager.runtime.open = True
    manager._append(
        "runtime_launch_requested",
        {
            "instance_id": identity,
            "release_id": b["active_release"]["release_id"],
            "version": "0.14.0",
            "workspace_id": b["active_workspace"]["workspace_id"],
        },
    )
    try:
        with monkeypatch.context() as patch:
            if condition == "failed_alive":
                patch.setattr(
                    manager.runtime,
                    "status",
                    lambda: {
                        "state": "failed",
                        "instance_id": identity,
                        "version": "0.14.0",
                        "url": None,
                        "busy_jobs": [],
                        "admission_open": False,
                    },
                )
            before = manager.storage.state()
            with pytest.raises(runtime_module.ManagerConflict):
                manager.plan_switch(a["active_release"]["release_id"])
            assert manager.storage.state() == before
    finally:
        # Explicitly release only the authored non-process test object.
        manager.runtime.child = manager.runtime.ready = None


def test_failed_b_dead_own_handle_is_recorded_and_released_before_recovery(
    manager, tmp_path, monkeypatch
):
    a = install(manager, authored_release(tmp_path, "a", "0.13.0"))
    install(manager, authored_release(tmp_path, "b", "0.14.0"))
    confirm(manager, "start")
    identity = manager.runtime.ready["instance_id"]
    finished = []
    dead = SimpleNamespace(
        process=SimpleNamespace(poll=lambda: 1), finish=lambda: finished.append(True)
    )
    manager.runtime.child = dead
    original_status = manager.runtime.status

    def status():
        if manager.runtime.child is dead:
            return {
                "state": "failed",
                "instance_id": identity,
                "version": "0.14.0",
                "url": None,
                "busy_jobs": [],
            }
        return original_status()

    monkeypatch.setattr(manager.runtime, "status", status)
    monkeypatch.setattr(
        manager.runtime,
        "release_exited_handle",
        lambda: runtime_module.RuntimeController.release_exited_handle(manager.runtime),
    )
    result = confirm(
        manager, "switch_release", manager.plan_switch(a["active_release"]["release_id"])
    )
    assert finished == [True]
    assert result["active_release"]["package"]["version"] == "0.13.0"
    assert result["runtime"]["state"] == "stopped"
    observed = [item for item in manager._events() if item["kind"] == "runtime_exit_observed"]
    assert observed[-1]["data"]["receipt"]["graceful"] is False
    assert observed[-1]["data"]["receipt"]["owned_process_exited"] is True


def test_repair_uses_existing_normal_b_snapshot_without_reading_damaged_b_bundle(manager, tmp_path):
    a_path = authored_release(tmp_path, "a", "0.13.0")
    b_path = authored_release(tmp_path, "b", "0.14.0")
    a = install(manager, a_path)
    b = install(manager, b_path)
    b_id = b["active_release"]["release_id"]
    (Path(b["active_workspace"]["data_path"]) / "saved-b.txt").write_bytes(b"B saved record")
    confirm(manager, "switch_release", manager.plan_switch(a["active_release"]["release_id"]))
    b_normal = next(
        row["snapshot_id"]
        for row in manager.status()["retained_versions"]
        if row["release_id"] == b_id
    )
    active_b = confirm(manager, "switch_release", manager.plan_switch(b_id))
    damaged_bundle = manager.storage.release_path(b_id)
    (damaged_bundle / "README.txt").unlink()
    confirm(manager, "switch_release", manager.plan_switch(a["active_release"]["release_id"]))
    review = manager.plan_import(b_path)
    assert review["target_release"]["integrity_state"] == "invalid"
    assert review["target_release"]["identity_scope"] == "registered_bundle_identity"
    assert review["restore_snapshot_id"] == b_normal
    repair = manager.plan_import(b_path, new_installation_attempt=True)
    assert repair["restore_snapshot_id"] == b_normal
    assert repair["target_release"]["release_id"] != b_id
    assert repair["target_release"]["code_id"] == b["active_release"]["code_id"]
    repaired = confirm(manager, "install_and_switch", repair)
    assert (
        Path(repaired["active_workspace"]["data_path"]) / "saved-b.txt"
    ).read_bytes() == b"B saved record"
    assert Path(active_b["active_workspace"]["data_path"]).is_dir()
    assert not (damaged_bundle / "README.txt").exists()


@pytest.mark.parametrize("new_attempt", [False, True])
def test_used_failed_b_without_normal_snapshot_cannot_fall_back_to_current_a(
    manager, tmp_path, new_attempt
):
    a = install(manager, authored_release(tmp_path, "a", "0.13.0"))
    b_zip = authored_release(tmp_path, "b", "0.14.0")
    b = install(manager, b_zip)
    b_data = Path(b["active_workspace"]["data_path"])
    (b_data / "only-b.txt").write_bytes(b"authored unsnapshotted B history")
    manager.runtime.fail_start = True
    with pytest.raises(runtime_module.ManagerFailure):
        confirm(manager, "start")
    manager.runtime.fail_start = False
    restored = confirm(
        manager, "switch_release", manager.plan_switch(a["active_release"]["release_id"])
    )
    a_data = Path(restored["active_workspace"]["data_path"])
    (a_data / "only-current-a.txt").write_bytes(b"current A history")
    before = manager.storage.state()
    releases = manager.storage.list_releases()
    calls = list(manager.runtime.calls)
    with pytest.raises(runtime_module.ManagerConflict, match="正常快照"):
        manager.plan_import(b_zip, new_installation_attempt=new_attempt)
    assert manager.storage.state() == before
    assert manager.storage.list_releases() == releases
    assert manager.runtime.calls == calls
    assert (b_data / "only-b.txt").read_bytes() == b"authored unsnapshotted B history"
    assert (a_data / "only-current-a.txt").read_bytes() == b"current A history"


@pytest.mark.parametrize("failed_phase", ["install", "start"])
def test_first_b_not_activated_retry_can_still_migrate_normal_a(manager, tmp_path, failed_phase):
    a = install(manager, authored_release(tmp_path, "a", "0.13.0"))
    (Path(a["active_workspace"]["data_path"]) / "saved-a.txt").write_bytes(b"authored A data")
    b_zip = authored_release(tmp_path, "b", "0.14.0")
    setattr(manager.runtime, "fail_" + failed_phase, True)
    failed = manager.plan_import(b_zip)
    with pytest.raises(runtime_module.ManagerFailure):
        confirm(manager, "install_and_switch", failed)
    assert manager.storage.state()["release_id"] == a["active_release"]["release_id"]
    setattr(manager.runtime, "fail_" + failed_phase, False)
    retry = manager.plan_import(b_zip, new_installation_attempt=True)
    assert retry["restore_snapshot_id"] is None
    assert retry["target_release"]["code_id"] == failed["target_release"]["code_id"]
    assert retry["target_release"]["release_id"] != failed["target_release"]["release_id"]
    completed = confirm(manager, "install_and_switch", retry)
    assert completed["active_release"]["package"]["version"] == "0.14.0"
    assert (
        Path(completed["active_workspace"]["data_path"]) / "saved-a.txt"
    ).read_bytes() == b"authored A data"


class AuthoredOwnedRuntime(AuthoredRuntime):
    """Real ownership and storage around explicitly non-executed program bytes."""

    def install(self, location, release, directory):
        programs = importlib.import_module("manager_programs")
        if (location / "installation.json").exists():
            self.calls.append(("install", release["package"]["version"]))
            return json.loads((location / "installation.json").read_bytes())
        claim = programs.begin_installation_ownership(
            location, release, operation_id=directory.parent.name
        )
        receipt = super().install(location, release, directory)
        module = location / ".venv" / "authored-package" / "__init__.py"
        module.parent.mkdir()
        module.write_bytes(b"# authored package, never imported by the fixture\n")
        (module.parent / "data.bin").write_bytes(b"authored package bytes")
        identity = {
            **receipt["installed_identity"],
            "prefix": str(location / ".venv"),
            "python": str(runtime_module.environment_python(location)),
            "module": str(module),
            "package_tree_sha256": hashlib.sha256(module.read_bytes()).hexdigest(),
            "package_files": 1,
            "runner_sha256": hashlib.sha256(b"authored runtime effect").hexdigest(),
        }
        receipt = {
            **receipt,
            "schema_version": 1,
            "manager_installed": True,
            "scope": release["scope"],
            "installed_identity": identity,
            "ready_for_user_acceptance": False,
        }
        (location / "installation.json").write_bytes(runtime_module.canonical(receipt))
        programs.complete_installation_ownership(location, release, claim, identity)
        return receipt


@pytest.fixture
def maintenance_manager(tmp_path, monkeypatch):
    monkeypatch.setattr(manager_module, "RuntimeController", AuthoredOwnedRuntime)
    service = manager_module.VersionManager(tmp_path / "maintenance-manager")
    yield service
    if service._closed:
        return
    if service.runtime.child is not None:
        service.runtime.busy = False
        confirm(service, "stop")
    service.close()


def test_legacy_program_without_installation_time_claim_cannot_be_authorized_by_scan(
    manager, tmp_path
):
    state = install(manager, authored_release(tmp_path, "legacy", "0.13.0"))
    target = state["active_release"]
    assert target["program_ownership"]["state"] == "unsupported"
    assert target["can_remove_program"] is False
    location = manager.storage.release_path(target["release_id"])
    before = runtime_module.environment_python(location).read_bytes()
    with pytest.raises(runtime_module.ManagerConflict):
        manager.plan_remove_program(target["release_id"])
    assert runtime_module.environment_python(location).read_bytes() == before
    assert not (location / "program-installation-claim.json").exists()


def test_remove_active_program_normally_snapshots_and_reinstall_recovers_same_code_data(
    maintenance_manager, tmp_path
):
    service = maintenance_manager
    archive = authored_release(tmp_path, "owned-a", "0.13.0")
    state = install(service, archive)
    target = state["active_release"]
    data = Path(state["active_workspace"]["data_path"])
    (data / "settings.json").write_bytes(b'{"authored_setting":7}\n')
    (data / "saved-feedback.zip").write_bytes(b"authored saved feedback identity")
    program_root = Path(target["program_ownership"]["program_root"])
    material = service.storage.release_path(target["release_id"])
    media_before = (material / "README.txt").read_bytes()
    confirm(service, "start")
    plan = service.plan_remove_program(target["release_id"])
    assert plan["snapshot_before_removal"] is True
    assert plan["program_removal_mode"] == "normal_snapshot"
    assert plan["source_workspace_id"] == state["active_workspace"]["workspace_id"]
    removed = confirm(service, "remove_program", plan)
    assert removed["active_release"] is removed["active_workspace"] is None
    assert removed["runtime"]["state"] == "stopped"
    old = next(row for row in removed["releases"] if row["release_id"] == target["release_id"])
    assert old["program_ownership"]["state"] == "removed"
    assert old["installed"] is False and old["can_reinstall"] is True
    assert not program_root.exists()
    assert (material / "README.txt").read_bytes() == media_before
    assert (material / "installation.json").is_file()
    assert (material.parent / "archive.zip").read_bytes() == archive.read_bytes()
    assert (data / "saved-feedback.zip").read_bytes() == b"authored saved feedback identity"
    retained = next(
        row for row in removed["retained_versions"] if row["release_id"] == target["release_id"]
    )
    assert retained["return_ready"] is False
    assert retained["data_path"] == str(data)
    assert retained["data_directory_available"] is True
    assert retained["data_manifest_scope"] == "creation_copy"
    assert retained["snapshot_verified"] is True
    assert Path(retained["snapshot_path"]).is_dir()
    root = service.root
    calls = list(service.runtime.calls)
    service.close()
    restarted = manager_module.VersionManager(root)
    try:
        reopened = restarted.status()
        assert reopened["releases"][0]["program_ownership"]["state"] == "removed"
        assert reopened["retained_versions"] == removed["retained_versions"]
        assert restarted.runtime.calls == []
        with pytest.raises(runtime_module.ManagerConflict, match="active"):
            restarted.plan_start()
        registered = restarted.storage.list_releases()
        wrong_archive = authored_release(tmp_path, "different-code-same-version", "0.13.0")
        with pytest.raises(runtime_module.ManagerConflict, match="原 ZIP"):
            restarted.plan_reinstall(target["release_id"], wrong_archive)
        assert restarted.storage.list_releases() == registered
        restore = restarted.plan_reinstall(target["release_id"], archive)
        assert restore["target_release"]["release_id"] != target["release_id"]
        assert restore["target_release"]["code_id"] == target["code_id"]
        assert restore["restore_snapshot_id"] == retained["snapshot_id"]
        recovered = confirm(restarted, "reinstall", restore)
        restored_data = Path(recovered["active_workspace"]["data_path"])
        assert restored_data != data
        assert (restored_data / "settings.json").read_bytes() == b'{"authored_setting":7}\n'
        assert (
            restored_data / "saved-feedback.zip"
        ).read_bytes() == b"authored saved feedback identity"
        assert recovered["runtime"]["state"] == "stopped"
        assert (data / "settings.json").read_bytes() == b'{"authored_setting":7}\n'
        assert not program_root.exists()
        assert calls[-1] == ("stop", "0.13.0")
    finally:
        restarted.close()


def test_busy_after_remove_confirmation_preserves_program_active_pointer_and_data(
    maintenance_manager, tmp_path
):
    service = maintenance_manager
    state = install(service, authored_release(tmp_path, "busy-owned", "0.13.0"))
    confirm(service, "start")
    plan = service.plan_remove_program(state["active_release"]["release_id"])
    active = service.storage.state()
    snapshots = service.storage.list_snapshots()
    service.runtime.busy = True
    with pytest.raises(runtime_module.ManagerBusy):
        confirm(service, "remove_program", plan)
    assert service.storage.state() == active
    assert service.storage.list_snapshots() == snapshots
    assert Path(plan["program_removal"]["program_root"]).is_dir()
    service.runtime.busy = False


@pytest.mark.parametrize("change", ["known_bytes", "unknown_file"])
def test_changed_program_after_review_is_rejected_before_stop_or_pointer_change(
    maintenance_manager, tmp_path, change
):
    service = maintenance_manager
    state = install(service, authored_release(tmp_path, "changed-owned", "0.13.0"))
    confirm(service, "start")
    plan = service.plan_remove_program(state["active_release"]["release_id"])
    root = Path(plan["program_removal"]["program_root"])
    changed = root / ("authored-package/data.bin" if change == "known_bytes" else "unknown.txt")
    changed.write_bytes(b"must not delete these changed bytes")
    active = service.storage.state()
    calls = list(service.runtime.calls)
    with pytest.raises(ValueError):
        confirm(service, "remove_program", plan)
    assert changed.read_bytes() == b"must not delete these changed bytes"
    assert service.storage.state() == active and service.runtime.calls == calls


def test_remove_deactivation_cas_failure_keeps_all_program_files(
    maintenance_manager, tmp_path, monkeypatch
):
    service = maintenance_manager
    state = install(service, authored_release(tmp_path, "cas-owned", "0.13.0"))
    target = state["active_release"]
    plan = service.plan_remove_program(target["release_id"])
    active = service.storage.state()

    def reject(*args, **kwargs):
        raise storage_module.ManagerStorageConflict("authored deactivation CAS failure")

    monkeypatch.setattr(service.storage, "deactivate", reject)
    with pytest.raises(ValueError, match="CAS"):
        confirm(service, "remove_program", plan)
    assert service.storage.state() == active
    assert Path(target["program_ownership"]["program_root"]).is_dir()
    assert service.status()["releases"][0]["program_ownership"]["state"] == "installed"
    assert len(service.storage.list_snapshots()) == 1


def test_remove_inactive_program_preserves_other_owned_idle_instance(maintenance_manager, tmp_path):
    service = maintenance_manager
    first = install(service, authored_release(tmp_path, "inactive-a", "0.13.0"))
    current = install(service, authored_release(tmp_path, "active-b", "0.14.0"))
    confirm(service, "start")
    plan = service.plan_remove_program(first["active_release"]["release_id"])
    assert plan["source_release"]["release_id"] == current["active_release"]["release_id"]
    assert plan["target_release"]["release_id"] == first["active_release"]["release_id"]
    assert plan["snapshot_before_removal"] is False
    calls, active = list(service.runtime.calls), service.storage.state()
    result = confirm(service, "remove_program", plan)
    assert result["runtime"]["state"] == "running"
    assert service.runtime.calls == calls and service.storage.state() == active


def test_failed_generation_removal_preserves_data_without_inventing_a_normal_snapshot(
    maintenance_manager, tmp_path
):
    service = maintenance_manager
    archive = authored_release(tmp_path, "failed-owned", "0.13.0")
    state = install(service, archive)
    target = state["active_release"]
    data = Path(state["active_workspace"]["data_path"])
    (data / "unsnapshotted-data.txt").write_bytes(b"unverified generation remains private")
    service.runtime.fail_start = True
    with pytest.raises(runtime_module.ManagerFailure):
        confirm(service, "start")
    service.runtime.fail_start = False
    plan = service.plan_remove_program(target["release_id"])
    assert plan["program_removal_mode"] == "preserve_failed_generation"
    assert plan["snapshot_before_removal"] is False
    before = service.storage.list_snapshots()
    result = confirm(service, "remove_program", plan)
    assert service.storage.list_snapshots() == before == []
    assert result["preserved_failed_generations"][-1]["snapshot_created"] is False
    assert result["preserved_failed_generations"][-1]["return_ready"] is False
    assert (
        data / "unsnapshotted-data.txt"
    ).read_bytes() == b"unverified generation remains private"
    registrations = service.storage.list_releases()
    with pytest.raises(runtime_module.ManagerConflict, match="正常快照"):
        service.plan_reinstall(target["release_id"], archive)
    assert service.storage.list_releases() == registrations


def test_removal_confirmation_is_single_use_and_bound_to_the_exact_manager_revision(
    maintenance_manager, tmp_path
):
    service = maintenance_manager
    state = install(service, authored_release(tmp_path, "stale-owned", "0.13.0"))
    target = state["active_release"]["release_id"]
    old = service.plan_remove_program(target)
    current = service.plan_remove_program(target)
    with pytest.raises(runtime_module.ManagerConflict, match="stale"):
        confirm(service, "remove_program", old)
    confirm(service, "remove_program", current)
    with pytest.raises(runtime_module.ManagerConflict, match="stale"):
        confirm(service, "remove_program", current)


def test_unverified_previous_owned_exit_blocks_remove_without_acquiring_or_killing_process(
    maintenance_manager, tmp_path, monkeypatch
):
    service = maintenance_manager
    state = install(service, authored_release(tmp_path, "unknown-owned", "0.13.0"))
    target = state["active_release"]
    active = service.storage.state()
    before = list(service.runtime.calls)
    monkeypatch.setattr(service, "_exit_for", lambda *args: None)
    status = service.status()
    assert status["runtime"]["state"] == "unowned_pending"
    assert status["active_release"]["can_remove_program"] is False
    with pytest.raises(runtime_module.ManagerConflict):
        service.plan_remove_program(target["release_id"])
    assert Path(target["program_ownership"]["program_root"]).is_dir()
    assert service.storage.state() == active and service.runtime.calls == before


def test_partial_removal_reopens_without_replay_and_new_confirmation_uses_same_snapshot(
    maintenance_manager, tmp_path, monkeypatch
):
    service = maintenance_manager
    programs = importlib.import_module("manager_programs")
    state = install(service, authored_release(tmp_path, "partial-owned", "0.13.0"))
    target = state["active_release"]
    data = Path(state["active_workspace"]["data_path"])
    (data / "saved-result.txt").write_bytes(b"authored record retained on partial removal")
    real_remove = programs._remove_entry
    attempted = []

    def fail_second(bundle, entry, quarantine):
        attempted.append(entry["path"])
        if len(attempted) == 2:
            raise PermissionError("authored second-file sharing failure")
        return real_remove(bundle, entry, quarantine)

    monkeypatch.setattr(programs, "_remove_entry", fail_second)
    with pytest.raises(runtime_module.ManagerFailure, match="未全部完成"):
        confirm(service, "remove_program", service.plan_remove_program(target["release_id"]))
    partial = service.status()
    assert partial["active_release"] is partial["active_workspace"] is None
    row = next(item for item in partial["releases"] if item["release_id"] == target["release_id"])
    assert row["program_ownership"]["state"] == "partial"
    assert row["program_ownership"]["removed_files"] == 1
    assert len(attempted) == 2
    snapshots = service.storage.list_snapshots()
    assert len(snapshots) == 1
    assert (
        data / "saved-result.txt"
    ).read_bytes() == b"authored record retained on partial removal"
    service.close()
    restarted = manager_module.VersionManager(service.root)
    try:
        restored_status = restarted.status()
        assert len(attempted) == 2
        assert restored_status["releases"][0]["program_ownership"]["state"] == "partial"
        assert restored_status["last_operation"]["state"] == "failed"
        retry = restarted.plan_remove_program(target["release_id"])
        assert retry["program_removal_mode"] == "inactive_preserved"
        assert retry["snapshot_before_removal"] is False
        assert (
            retry["program_removal"]["remaining_files"]
            == row["program_ownership"]["remaining_files"]
        )
        monkeypatch.setattr(programs, "_remove_entry", real_remove)
        finished = confirm(restarted, "remove_program", retry)
        assert finished["releases"][0]["program_ownership"]["state"] == "removed"
        assert restarted.storage.list_snapshots() == snapshots
        assert (data / "saved-result.txt").is_file()
    finally:
        restarted.close()


def test_interruption_between_actual_delete_and_receipt_stays_unknown_after_reopen(
    maintenance_manager, tmp_path, monkeypatch
):
    service = maintenance_manager
    programs = importlib.import_module("manager_programs")
    state = install(service, authored_release(tmp_path, "interrupted-owned", "0.13.0"))
    target = state["active_release"]
    real_save = programs._Store.save
    failures = []

    def fail_event(store, name, *args, **kwargs):
        if name.endswith("/events/000001.json"):
            failures.append(name)
            raise OSError("authored interruption before removal fact publication")
        return real_save(store, name, *args, **kwargs)

    monkeypatch.setattr(programs._Store, "save", fail_event)
    with pytest.raises(OSError, match="interruption"):
        confirm(service, "remove_program", service.plan_remove_program(target["release_id"]))
    assert len(failures) == 1
    status = service.status()
    assert status["active_release"] is None
    assert status["releases"][0]["program_ownership"]["state"] == "unknown"
    assert status["releases"][0]["can_remove_program"] is False
    assert status["releases"][0]["program_ownership"]["removed_files"] == 0
    service.close()
    restarted = manager_module.VersionManager(service.root)
    try:
        assert restarted.status()["releases"][0]["program_ownership"]["state"] == "unknown"
        with pytest.raises(runtime_module.ManagerConflict):
            restarted.plan_remove_program(target["release_id"])
        assert len(failures) == 1 and restarted.runtime.calls == []
    finally:
        restarted.close()


def unavailable_data_directory(data, tmp_path, change):
    """Keep the old bytes elsewhere; never delete or follow the external sentinel."""
    data.rename(tmp_path / "preserved-original-data")
    external = tmp_path / "external-data"
    external.mkdir()
    (external / "sentinel.txt").write_bytes(b"external bytes must remain unchanged")
    if change == "regular_file":
        data.write_bytes(b"replacement is not a workspace directory")
    elif change == "link":
        try:
            data.symlink_to(external, target_is_directory=True)
        except OSError:
            pytest.skip("Host does not allow authored directory symlinks")
    return external


@pytest.mark.parametrize("change", ["missing", "regular_file", "link"])
def test_reinstall_recovers_verified_snapshot_when_original_workspace_is_unavailable(
    maintenance_manager, tmp_path, change
):
    service = maintenance_manager
    archive = authored_release(tmp_path, "unavailable-original", "0.13.0")
    state = install(service, archive)
    release_id = state["active_release"]["release_id"]
    workspace_id = state["active_workspace"]["workspace_id"]
    data = Path(state["active_workspace"]["data_path"])
    (data / "settings.json").write_bytes(b'{"authored_setting":7}\n')
    (data / "saved-feedback.zip").write_bytes(b"authored saved feedback identity")
    removed = confirm(service, "remove_program", service.plan_remove_program(release_id))
    snapshot_id = removed["retained_versions"][0]["snapshot_id"]
    external = unavailable_data_directory(data, tmp_path, change)
    service.close()

    restarted = manager_module.VersionManager(service.root)
    try:
        status = restarted.status()
        assert status["releases"][0]["can_reinstall"] is True
        assert status["retained_versions"][0]["data_directory_available"] is False
        assert status["retained_versions"][0]["snapshot_verified"] is True
        plan = restarted.plan_reinstall(release_id, archive)
        assert plan["restore_snapshot_id"] == snapshot_id
        detail = next(row for row in plan["retained_data"] if row["workspace_id"] == workspace_id)
        assert detail["data_directory_available"] is False and detail["data_path"] is None
        restored = confirm(restarted, "reinstall", plan)
        new_data = Path(restored["active_workspace"]["data_path"])
        assert new_data != data
        assert (new_data / "settings.json").read_bytes() == b'{"authored_setting":7}\n'
        assert (new_data / "saved-feedback.zip").read_bytes() == b"authored saved feedback identity"
        assert restored["runtime"]["state"] == "stopped"
        assert restarted.runtime.open is False
        assert (external / "sentinel.txt").read_bytes() == b"external bytes must remain unchanged"
        assert (
            tmp_path / "preserved-original-data" / "settings.json"
        ).read_bytes() == b'{"authored_setting":7}\n'
        if change == "link":
            assert data.is_symlink()
        elif change == "regular_file":
            assert data.read_bytes() == b"replacement is not a workspace directory"
        else:
            assert not data.exists()
    finally:
        restarted.close()


@pytest.mark.parametrize("change", ["missing", "regular_file", "link"])
def test_unavailable_older_workspace_does_not_block_healthy_program_removal(
    maintenance_manager, tmp_path, change
):
    service = maintenance_manager
    old = install(service, authored_release(tmp_path, "older-unavailable", "0.13.0"))
    current = install(service, authored_release(tmp_path, "healthy-current", "0.14.0"))
    old_id = old["active_workspace"]["workspace_id"]
    current_id = current["active_workspace"]["workspace_id"]
    old_data = Path(old["active_workspace"]["data_path"])
    current_data = Path(current["active_workspace"]["data_path"])
    (current_data / "current-data.txt").write_bytes(b"healthy current data")
    external = unavailable_data_directory(old_data, tmp_path, change)
    plan = service.plan_remove_program(current["active_release"]["release_id"])
    details = {row["workspace_id"]: row for row in plan["retained_data"]}
    assert details[old_id]["data_directory_available"] is False
    assert details[old_id]["data_path"] is None
    assert details[current_id]["data_directory_available"] is True
    assert details[current_id]["data_path"] == str(current_data)
    result = confirm(service, "remove_program", plan)
    assert result["active_release"] is None
    assert (current_data / "current-data.txt").read_bytes() == b"healthy current data"
    assert (external / "sentinel.txt").read_bytes() == b"external bytes must remain unchanged"


@pytest.mark.parametrize("change", ["missing", "changed"])
def test_reinstall_refuses_unverified_snapshot_before_allocating_release(
    maintenance_manager, tmp_path, change
):
    service = maintenance_manager
    archive = authored_release(tmp_path, "damaged-snapshot", "0.13.0")
    state = install(service, archive)
    release_id = state["active_release"]["release_id"]
    data = Path(state["active_workspace"]["data_path"])
    (data / "settings.json").write_bytes(b'{"authored_setting":7}\n')
    removed = confirm(service, "remove_program", service.plan_remove_program(release_id))
    snapshot_path = Path(removed["retained_versions"][0]["snapshot_path"])
    if change == "missing":
        snapshot_path.rename(tmp_path / "preserved-snapshot")
    else:
        (snapshot_path / "settings.json").write_bytes(b"changed snapshot bytes")
    registered = service.storage.list_releases()
    calls = list(service.runtime.calls)
    with pytest.raises(runtime_module.ManagerConflict, match="快照"):
        service.plan_reinstall(release_id, archive)
    assert service.storage.list_releases() == registered
    assert service.runtime.calls == calls
    assert (data / "settings.json").read_bytes() == b'{"authored_setting":7}\n'


def test_reinstall_preflights_untrusted_history_before_allocating_release(
    maintenance_manager, tmp_path
):
    service = maintenance_manager
    archive = authored_release(tmp_path, "history-preflight", "0.13.0")
    state = install(service, archive)
    release_id = state["active_release"]["release_id"]
    confirm(service, "remove_program", service.plan_remove_program(release_id))
    unretained = service.storage.create_workspace()
    receipt = service.root / "workspaces" / unretained["workspace_id"] / "receipt.json"
    receipt.write_bytes(b"changed historical workspace receipt")
    registered = service.storage.list_releases()
    assert service.status()["releases"][0]["can_reinstall"] is True
    for _ in range(2):
        with pytest.raises(storage_module.ManagerStorageConflict, match="receipt"):
            service.plan_reinstall(release_id, archive)
        assert service.storage.list_releases() == registered


@pytest.mark.parametrize("budget", ["events", "operations"])
def test_reinstall_preflights_exhausted_manager_budget_before_allocating_release(
    maintenance_manager, tmp_path, monkeypatch, budget
):
    service = maintenance_manager
    archive = authored_release(tmp_path, "budget-preflight", "0.13.0")
    state = install(service, archive)
    release_id = state["active_release"]["release_id"]
    confirm(service, "remove_program", service.plan_remove_program(release_id))
    registered = service.storage.list_releases()
    events = service._events()
    if budget == "events":
        monkeypatch.setattr(manager_module, "MAX_EVENTS", len(events))
    else:
        count = sum(event["kind"] == "operation_requested" for event in events)
        monkeypatch.setattr(manager_module, "MAX_OPERATIONS", count)
    with pytest.raises(runtime_module.ManagerConflict, match="full|exhausted"):
        service.plan_reinstall(release_id, archive)
    assert service.storage.list_releases() == registered
