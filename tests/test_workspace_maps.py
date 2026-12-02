"""Project-owned authored map persistence; no native-client or user acceptance claim."""

import ctypes
import errno
import hashlib
import importlib.util
import json
import os
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from maple_vision import workspace_maps
from maple_vision.catalog import canonical_json
from maple_vision.map_pack import load_map_pack
from maple_vision.workbench import Workbench
from maple_vision.workbench_api import create_app

SAMPLE = Path(__file__).resolve().parents[1] / "examples/maps/dead-forest-drill.json"


def save(http, raw):
    return http.post(
        "/api/map-studio/maps", content=raw, headers={"Content-Type": "application/json"}
    )


def changed(n):
    value = json.loads(SAMPLE.read_bytes())
    value["maps"][0]["spawn_x"] += n
    return json.dumps(value).encode()


def test_saved_maps_are_selectable_after_restart_without_examples(tmp_path):
    pack = load_map_pack(SAMPLE)
    workspace = tmp_path / "workspace"
    with TestClient(create_app(workspace), base_url="http://localhost") as http:
        response = save(http, SAMPLE.read_bytes())
        assert response.status_code == 201, response.text
        saved = response.json()
        identity = saved["selection_id"]
        assert saved["manifest"] == pack.manifest()
        assert http.get("/api/content").json()["maps"][identity] == list(pack.map_ids)
        assert http.get(f"/api/map-studio/maps/{identity}").json() == pack.manifest()
    with TestClient(create_app(workspace), base_url="http://localhost") as http:
        content = http.get("/api/content").json()
        assert content["maps"][identity] == list(pack.map_ids)
        assert content["workspace_maps"]["entries"][0]["content_sha256"] == pack.content_sha256
        response = http.post("/api/sessions", json={"job": "assassin", "map_id": identity})
        assert response.status_code == 201, response.text
        assert response.json()["ground_truth"]["map_id"] == pack.entry_map


def test_same_version_new_content_is_a_separate_selection_and_original_is_immutable(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        first = save(http, SAMPLE.read_bytes())
        assert first.status_code == 201, first.text
        duplicate = save(http, SAMPLE.read_bytes())
        assert duplicate.status_code == 200, duplicate.text
        revised = json.loads(SAMPLE.read_bytes())
        revised["maps"][0]["spawn_x"] += 1
        second = save(http, json.dumps(revised))
        assert second.status_code == 201, second.text
        a, b = first.json(), second.json()
        assert a["selection_id"] != b["selection_id"]
        assert duplicate.json()["selection_id"] == a["selection_id"]
        assert a["manifest"]["content"]["version"] == b["manifest"]["content"]["version"]
        assert http.get(f"/api/map-studio/maps/{a['selection_id']}").json() == a["manifest"]
        assert {a["selection_id"], b["selection_id"]} <= set(
            http.get("/api/content").json()["maps"]
        )


def test_save_validates_actual_bytes_before_creating_a_selectable_file(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        raw = SAMPLE.read_bytes()
        duplicate = raw.replace(b'"schema_version": 1', b'"schema_version": 1, "schema_version": 1')
        response = save(http, duplicate)
        assert response.status_code == 422, response.text
        assert save(http, b"\xff").status_code == 422
        assert save(http, b" " * (128 * 1024) + raw).status_code == 413
        assert (
            http.post(
                "/api/map-studio/maps",
                content=b" " * (128 * 1024) + raw,
                headers={"Content-Type": "application/json", "Content-Length": "1"},
            ).status_code
            == 413
        )
        assert save(http, rb'{"\uD800":1,"\uD800":2}').status_code == 422
        assert (
            http.post(
                "/api/map-studio/maps",
                content=raw,
                headers={"Origin": "http://unrelated.invalid", "Content-Type": "application/json"},
            ).status_code
            == 403
        )
        assert http.get("/api/content").json()["maps"] == {"builtin": ["meadow", "cavern"]}
        assert not (tmp_path / "map-library").exists()


def test_queue_binds_server_selected_bytes_even_after_saved_source_is_gone(tmp_path):
    manager = Workbench(tmp_path)
    blocked, release = threading.Event(), threading.Event()

    def hold_worker():
        blocked.set()
        assert release.wait(10)

    manager.executor.submit(hold_worker)
    assert blocked.wait(5)
    try:
        original = manager.save_map(SAMPLE.read_bytes())
        original_manifest = original["manifest"]
        config = {
            "job": "assassin",
            "map_id": original["selection_id"],
            "model": "pixel",
            "seed": 7,
            "max_steps": 4,
            "fault": "none",
            "_map_pack": {"injected": True},
        }
        job = manager.submit("run", config)
        before = manager.job(job)
        assert before["state"] == "queued"
        assert before["config"]["_map_pack"] == original_manifest
        assert config["_map_pack"] == {"injected": True}
        newer = manager.save_map(changed(1))
        original["manifest"]["content"]["maps"][0]["spawn_x"] = 299
        path = (
            tmp_path / "map-library" / (before["config"]["_map_pack"]["content_sha256"] + ".json")
        )
        path.unlink()
        assert original["selection_id"] not in manager.maps
        assert newer["selection_id"] in manager.maps
        assert manager.job(job) == before
        release.set()
        manager.executor.submit(lambda: None).result(timeout=15)
        finished = manager.detail(job)
        assert finished["state"] == "finished", finished
        assert finished["result"]["map_pack"] == before["config"]["_map_pack"]
        replay = manager.submit("replay", {"source": job})
        manager.executor.submit(lambda: None).result(timeout=15)
        assert manager.detail(replay)["outcome"] == "verified"
        assert manager.job(job)["config"] == before["config"]
    finally:
        release.set()
        manager.close()


def test_builtin_selection_cannot_receive_a_caller_supplied_map_snapshot(tmp_path):
    manager = Workbench(tmp_path)
    try:
        identity = manager.submit(
            "run",
            {
                "job": "assassin",
                "map_id": "builtin",
                "model": "pixel",
                "seed": 0,
                "max_steps": 1,
                "fault": "none",
                "_map_pack": load_map_pack(SAMPLE).manifest(),
            },
        )
        manager.executor.submit(lambda: None).result(timeout=15)
        assert manager.job(identity)["config"]["_map_pack"] is None
        assert manager.detail(identity)["result"].get("map_pack") is None
    finally:
        manager.close()


def test_concurrent_http_saves_enforce_real_file_limit_without_overwriting(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        for n in range(15):
            assert save(http, changed(n)).status_code == 201
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda n: save(http, changed(n)), (15, 16)))
        assert sorted(response.status_code for response in responses) == [201, 409]
        content = http.get("/api/content").json()
        entries = content["workspace_maps"]["entries"]
        assert len(entries) == 16
        assert set(content["maps"]) == set(content["mission_options"])
        assert len(list((tmp_path / "map-library").iterdir())) == 32
        assert save(http, changed(0)).status_code == 200


def test_concurrent_same_content_is_one_publication(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _: save(http, SAMPLE.read_bytes()), range(4)))
        assert sorted(response.status_code for response in responses) == [200, 200, 200, 201]
        assert len({response.json()["selection_id"] for response in responses}) == 1
        assert len(list((tmp_path / "map-library").iterdir())) == 2


def test_catalog_cannot_observe_half_published_registration(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost") as http:
        manager = app.state.manager
        publish_started, read_started, release = (threading.Event() for _ in range(3))
        original_publish = manager.workspace_maps._publish
        original_snapshot = manager.workspace_maps.snapshot

        def hold_publication(raw, pack, directory):
            publish_started.set()
            assert release.wait(10)
            return original_publish(raw, pack, directory)

        def observe_snapshot():
            read_started.set()
            return original_snapshot()

        monkeypatch.setattr(manager.workspace_maps, "_publish", hold_publication)
        monkeypatch.setattr(manager.workspace_maps, "snapshot", observe_snapshot)
        with ThreadPoolExecutor(max_workers=2) as pool:
            saved = pool.submit(save, http, SAMPLE.read_bytes())
            assert publish_started.wait(5)
            read = pool.submit(http.get, "/api/content")
            try:
                assert read_started.wait(5)
                assert not read.done()
            finally:
                release.set()
            result = saved.result(timeout=10).json()
            catalog = read.result(timeout=10).json()
        assert result["selection_id"] in catalog["maps"]
        assert set(catalog["maps"]) == set(catalog["mission_options"])


def test_pending_files_occupy_quota_but_never_become_map_choices(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace_maps, "MAX_WORKSPACE_MAP_FILES", 3)
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        first = save(http, SAMPLE.read_bytes()).json()
        pending = tmp_path / "map-library/.pending-interrupted"
        pending.write_bytes(changed(1))
        assert save(http, changed(2)).status_code == 409
        content = http.get("/api/content").json()
        assert set(content["maps"]) == {"builtin", first["selection_id"]}
        assert save(http, SAMPLE.read_bytes()).status_code == 200
        assert pending.read_bytes() == changed(1)


def test_combined_byte_limit_includes_existing_non_catalog_files(tmp_path, monkeypatch):
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        first = save(http, SAMPLE.read_bytes()).json()
        length = sum(path.stat().st_size for path in (tmp_path / "map-library").iterdir())
        monkeypatch.setattr(workspace_maps, "MAX_WORKSPACE_MAP_BYTES", length + 2)
        (tmp_path / "map-library/.pending-old").write_bytes(b"xx")
        assert save(http, changed(1)).status_code == 409
        assert save(http, SAMPLE.read_bytes()).status_code == 200
        assert set(http.get("/api/content").json()["maps"]) == {"builtin", first["selection_id"]}


@pytest.mark.parametrize("failure", ["write", "receipt_write", "post_publish_verify"])
def test_storage_failure_preserves_previous_maps_and_leaves_no_selectable_partial(
    tmp_path, monkeypatch, failure
):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost") as http:
        first = save(http, SAMPLE.read_bytes()).json()
        before = {path.name: path.read_bytes() for path in (tmp_path / "map-library").iterdir()}
        store = app.state.manager.workspace_maps
        original_read = store._read
        original_fsync, sync_calls = os.fsync, 0

        def fail_write(descriptor):
            nonlocal sync_calls
            sync_calls += 1
            if failure == "write" or sync_calls == 2:
                raise OSError(errno.ENOSPC, "authored full disk")
            return original_fsync(descriptor)

        def fail_new_read(name, info):
            if name not in before:
                raise workspace_maps.WorkspaceMapConflict("authored post-publication failure")
            return original_read(name, info)

        with monkeypatch.context() as patch:
            if failure in {"write", "receipt_write"}:
                patch.setattr(workspace_maps.os, "fsync", fail_write)
            else:
                patch.setattr(store, "_read", fail_new_read)
            assert save(http, changed(1)).status_code == 409
        after = {path.name: path.read_bytes() for path in (tmp_path / "map-library").iterdir()}
        assert {name: after[name] for name in before} == before
        residual = set(after) - set(before)
        assert len(residual) == (1 if failure == "write" else 2)
        assert all(name.startswith(".pending-") for name in residual)
        assert set(http.get("/api/content").json()["maps"]) == {"builtin", first["selection_id"]}


def test_replaced_saved_bytes_are_not_admitted_or_repaired_in_place(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        first = save(http, SAMPLE.read_bytes()).json()
        target = tmp_path / "map-library" / (first["content_sha256"] + ".json")
        target.write_bytes(changed(1))
        catalog = http.get("/api/content").json()
        assert first["selection_id"] not in catalog["maps"]
        assert catalog["workspace_maps"]["unavailable"][0]["selection_id"] == first["selection_id"]
        assert save(http, SAMPLE.read_bytes()).status_code == 409
        assert http.get(f"/api/map-studio/maps/{first['selection_id']}").status_code == 409
        assert target.read_bytes() == changed(1)


def test_preexisting_linked_map_directory_never_reads_or_writes_outside_workspace(tmp_path):
    workspace, outside = tmp_path / "workspace", tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    (outside / "keep.txt").write_bytes(b"preserve")
    try:
        (workspace / "map-library").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("host does not permit creation of directory symlinks")
    with TestClient(create_app(workspace), base_url="http://localhost") as http:
        assert save(http, SAMPLE.read_bytes()).status_code == 409
        catalog = http.get("/api/content").json()
        assert catalog["workspace_maps"]["problem"]
        assert catalog["maps"] == {"builtin": ["meadow", "cavern"]}
    assert [path.name for path in outside.iterdir()] == ["keep.txt"]
    assert (outside / "keep.txt").read_bytes() == b"preserve"


def test_hardlinked_map_file_is_not_read_or_overwritten(tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_bytes(SAMPLE.read_bytes())
    workspace = tmp_path / "workspace"
    directory = workspace / "map-library"
    directory.mkdir(parents=True)
    digest = load_map_pack(SAMPLE).content_sha256
    try:
        os.link(outside, directory / (digest + ".json"))
    except OSError:
        pytest.skip("host filesystem does not support hard links")
    with TestClient(create_app(workspace), base_url="http://localhost") as http:
        assert save(http, SAMPLE.read_bytes()).status_code == 409
        assert http.get("/api/content").json()["workspace_maps"]["entries"] == []
    assert outside.read_bytes() == SAMPLE.read_bytes()


def test_opened_map_directory_replacement_is_rejected_without_touching_either_copy(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        first = save(http, SAMPLE.read_bytes()).json()
        directory = tmp_path / "map-library"
        retained = tmp_path / "retained-map-library"
        directory.rename(retained)
        directory.mkdir()
        assert save(http, changed(1)).status_code == 409
        assert http.get("/api/content").json()["workspace_maps"]["problem"]
        assert list(directory.iterdir()) == []
        assert len(list(retained.iterdir())) == 2
        assert (
            load_map_pack(retained / (first["content_sha256"] + ".json")).manifest()
            == first["manifest"]
        )


@pytest.mark.skipif(os.name == "nt", reason="POSIX flags; Windows pins native directory handles")
@pytest.mark.parametrize(
    ("flag", "operation"),
    [("O_DIRECTORY", "directory"), ("O_NOFOLLOW", "directory"), ("O_NOFOLLOW", "stage")],
)
def test_missing_posix_protection_flags_cannot_create_a_directory_or_stage(
    tmp_path, monkeypatch, flag, operation
):
    store = workspace_maps.WorkspaceMaps(tmp_path)
    if operation == "stage":
        with store._publication_directory() as directory:
            monkeypatch.delattr(workspace_maps.os, flag)
            with pytest.raises(AttributeError, match=flag):
                directory.create_stage()
        assert list(store.directory.iterdir()) == []
    else:
        monkeypatch.delattr(workspace_maps.os, flag)
        with pytest.raises(AttributeError, match=flag):
            store.save(SAMPLE.read_bytes())
        assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX directory replacement race; Windows denies rename through pinned handles",
)
def test_directory_swapped_at_stage_creation_cannot_write_to_external_target(tmp_path, monkeypatch):
    manager = Workbench(tmp_path / "workspace")
    outside = tmp_path / "outside"
    outside.mkdir()
    retained = tmp_path / "retained-owned-directory"
    real_mkstemp, real_open = tempfile.mkstemp, os.open
    swapped = False

    def replace_directory():
        nonlocal swapped
        if swapped:
            return
        swapped = True
        manager.workspace_maps.directory.rename(retained)
        manager.workspace_maps.directory.symlink_to(outside, target_is_directory=True)

    def before_mkstemp(*args, **kwargs):
        replace_directory()
        return real_mkstemp(*args, **kwargs)

    def before_open(path, flags, *args, **kwargs):
        if Path(path).name.startswith(".pending-"):
            replace_directory()
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(tempfile, "mkstemp", before_mkstemp)
    monkeypatch.setattr(os, "open", before_open)
    try:
        with pytest.raises(workspace_maps.WorkspaceMapConflict):
            manager.save_map(SAMPLE.read_bytes())
        assert swapped
        assert list(outside.iterdir()) == []
        assert manager.workspace_maps.snapshot().public["entries"] == []
    finally:
        manager.close()


def test_replaced_stage_inode_is_not_published_or_deleted_as_our_stage(tmp_path, monkeypatch):
    manager = Workbench(tmp_path)
    original_rename = workspace_maps._DirectoryAccess.rename
    captured = {}

    def replace_stage(access, source, target):
        if captured or workspace_maps._FILE.fullmatch(target) is None:
            return original_rename(access, source, target)
        stage = access.path / source
        retained = stage.with_name(".pending-retained-owned")
        original = stage.read_bytes()
        stage.rename(retained)
        stage.write_bytes(original)
        captured.update(original=original, replacement=workspace_maps._identity(stage.stat()))
        return original_rename(access, source, target)

    monkeypatch.setattr(workspace_maps._DirectoryAccess, "rename", replace_stage)
    try:
        with pytest.raises(workspace_maps.WorkspaceMapConflict):
            manager.save_map(SAMPLE.read_bytes())
        retained = [
            path
            for path in manager.workspace_maps.directory.iterdir()
            if workspace_maps._identity(path.stat()) == captured["replacement"]
        ]
        assert len(retained) == 1
        assert retained[0].read_bytes() == captured["original"]
        assert manager.workspace_maps.snapshot().public["entries"] == []
        assert all(path.stat().st_nlink == 1 for path in manager.workspace_maps.directory.iterdir())
    finally:
        manager.close()


def test_target_replaced_after_publish_is_not_granted_rollback_deletion_authority(
    tmp_path, monkeypatch
):
    manager = Workbench(tmp_path)
    original_rename = workspace_maps._DirectoryAccess.rename
    captured = {}

    def replace_published_target(access, source, target):
        original_rename(access, source, target)
        if workspace_maps._FILE.fullmatch(target) is None:
            return
        published = access.path / target
        retained = access.path / ".pending-retained-published"
        published.rename(retained)
        foreign = b"authored independent replacement that the writer does not own"
        published.write_bytes(foreign)
        captured.update(raw=foreign, identity=workspace_maps._identity(published.stat()))

    monkeypatch.setattr(workspace_maps._DirectoryAccess, "rename", replace_published_target)
    try:
        with pytest.raises(workspace_maps.WorkspaceMapConflict):
            manager.save_map(SAMPLE.read_bytes())
        retained = [
            path
            for path in manager.workspace_maps.directory.iterdir()
            if workspace_maps._identity(path.stat()) == captured["identity"]
        ]
        assert len(retained) == 1
        assert retained[0].read_bytes() == captured["raw"]
        assert manager.workspace_maps.snapshot().public["entries"] == []
    finally:
        manager.close()


def test_windows_directory_hold_uses_pointer_width_handle_and_denies_delete_sharing(
    tmp_path, monkeypatch
):
    calls, closed = [], []
    handle = 2**40 + 3

    class Function:
        def __init__(self, implementation):
            self.implementation = implementation

        def __call__(self, *args):
            return self.implementation(*args)

    create = Function(lambda *args: calls.append(args) or handle)
    close = Function(lambda value: closed.append(value) or 1)
    kernel = SimpleNamespace(CreateFileW=create, CloseHandle=close)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: kernel, raising=False)
    with workspace_maps._hold_windows_directory(tmp_path):
        assert not closed
    assert calls == [(str(tmp_path), 0x81, 3, None, 3, 0x02200000, None)]
    assert create.restype is ctypes.c_void_p
    assert close.argtypes == [ctypes.c_void_p]
    assert closed == [handle]
    with pytest.raises(RuntimeError):
        with workspace_maps._hold_windows_directory(tmp_path):
            raise RuntimeError("authored cancellation")
    assert closed == [handle, handle]


@pytest.mark.skipif(os.name != "nt", reason="requires actual Windows directory sharing semantics")
def test_windows_publication_holds_ancestors_and_directory_against_rename(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    manager = Workbench(root)
    original = workspace_maps._DirectoryAccess.create_stage
    attempts = []

    def check_holds(access):
        for path in (root, manager.workspace_maps.directory):
            with pytest.raises(OSError):
                path.rename(path.with_name(path.name + "-moved"))
            attempts.append(path.name)
        return original(access)

    monkeypatch.setattr(workspace_maps._DirectoryAccess, "create_stage", check_holds)
    try:
        saved = manager.save_map(SAMPLE.read_bytes())
        assert saved["selection_id"] in manager.maps
        assert attempts == ["workspace", "map-library"] * 2
    finally:
        manager.close()
    # The handles were released; normal owner shutdown does not leave a directory lock.
    root.rename(tmp_path / "after-normal-close")


def test_real_version_manager_snapshot_restore_keeps_saved_maps_without_schema_change(
    tmp_path, monkeypatch
):
    scripts = Path(__file__).resolve().parents[1] / "scripts/player_preview"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location(
        "workspace_map_manager_storage", scripts / "manager_storage.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    storage = module.ManagerStorage(tmp_path / "manager")
    workspace = storage.create_workspace()
    root = storage.workspace_path(workspace["workspace_id"])
    producer = Workbench(root)
    try:
        first = producer.save_map(SAMPLE.read_bytes())
        producer.save_map(changed(1))
    finally:
        producer.close()
    original = {path.name: path.read_bytes() for path in (root / "map-library").iterdir()}
    snapshot = storage.snapshot_workspace(workspace["workspace_id"])
    restored = storage.restore_snapshot(snapshot["snapshot_id"])
    copied = storage.workspace_path(restored["workspace_id"])
    assert copied != root
    assert {path.name: path.read_bytes() for path in (copied / "map-library").iterdir()} == original
    with TestClient(create_app(copied), base_url="http://localhost") as http:
        assert first["selection_id"] in http.get("/api/content").json()["maps"]
        assert save(http, changed(2)).status_code == 201
    assert {path.name: path.read_bytes() for path in (root / "map-library").iterdir()} == original
    assert (
        len(list((storage.snapshot_path(snapshot["snapshot_id"]) / "map-library").iterdir())) == 4
    )


@pytest.mark.parametrize("changed", [None, "fd", "path", "birthtime"])
def test_read_uses_common_identity_across_windows_stat_apis_but_keeps_change_checks(
    tmp_path, monkeypatch, changed
):
    manager = Workbench(tmp_path)
    try:
        saved = manager.save_map(SAMPLE.read_bytes())
        store = manager.workspace_maps
        target = store.directory / (saved["content_sha256"] + ".json")
        expected = target.lstat()
        real_fstat, real_lstat = os.fstat, Path.lstat
        fd_calls = 0

        def authored_view(info, *, ctime=None, birthtime=123):
            fields = {
                name: getattr(info, name)
                for name in (
                    "st_dev",
                    "st_ino",
                    "st_mode",
                    "st_nlink",
                    "st_size",
                    "st_mtime_ns",
                    "st_ctime_ns",
                    "st_file_attributes",
                )
                if hasattr(info, name)
            }
            if ctime is not None:
                fields["st_ctime_ns"] = ctime
            fields["st_birthtime_ns"] = birthtime
            return SimpleNamespace(**fields)

        expected_view = authored_view(expected)

        def by_fd(descriptor):
            nonlocal fd_calls
            fd_calls += 1
            ctime = expected.st_ctime_ns + 1_000_000_000
            if changed == "fd" and fd_calls >= 2:
                ctime += 1
            return authored_view(
                real_fstat(descriptor),
                ctime=ctime,
                birthtime=124 if changed == "birthtime" else 123,
            )

        def by_path(path):
            info = real_lstat(path)
            if path == target:
                ctime = expected.st_ctime_ns + (1 if changed == "path" else 0)
                return authored_view(info, ctime=ctime)
            return info

        monkeypatch.setattr(os, "fstat", by_fd)
        monkeypatch.setattr(Path, "lstat", by_path)
        if changed is None:
            assert store._read(target.name, expected_view).manifest() == saved["manifest"]
        else:
            with pytest.raises(workspace_maps.WorkspaceMapConflict):
                store._read(target.name, expected_view)
    finally:
        manager.close()


def test_completed_map_has_a_bounded_content_receipt_and_two_single_link_files(tmp_path):
    store = workspace_maps.WorkspaceMaps(tmp_path)
    saved = store.save(SAMPLE.read_bytes())
    paths = list(store.directory.iterdir())
    assert len(paths) == 2
    assert all(path.stat().st_nlink == 1 for path in paths)
    raw = (store.directory / (saved["content_sha256"] + ".json")).read_bytes()
    receipt_raw = next(store.directory.glob(".committed-*.json")).read_bytes()
    assert len(receipt_raw) <= 256
    assert json.loads(receipt_raw) == {
        "schema_version": 1,
        "content_sha256": saved["content_sha256"],
        "map_sha256": hashlib.sha256(raw).hexdigest(),
        "map_bytes": len(raw),
    }
    assert not list(store.directory.glob(".pending-*"))


def test_raw_only_development_file_is_retained_without_automatic_admission(tmp_path):
    store = workspace_maps.WorkspaceMaps(tmp_path)
    store.directory.mkdir()
    pack = load_map_pack(SAMPLE)
    target = store.directory / (pack.content_sha256 + ".json")
    raw = canonical_json(pack.to_dict()).encode()
    target.write_bytes(raw)
    identity = workspace_maps._identity(target.stat())
    assert store.snapshot().public["entries"] == []
    with pytest.raises(workspace_maps.WorkspaceMapConflict, match="尚未完成"):
        store.get("workspace-" + pack.content_sha256)
    with pytest.raises(workspace_maps.WorkspaceMapConflict):
        store.save(SAMPLE.read_bytes())
    assert list(store.directory.iterdir()) == [target]
    assert target.read_bytes() == raw
    assert workspace_maps._identity(target.stat()) == identity


@pytest.mark.parametrize(
    "damage", ["partial", "oversize", "boolean_schema", "boolean_bytes", "hash", "extra"]
)
def test_changed_receipt_is_not_admitted_or_repaired_in_place(tmp_path, damage):
    store = workspace_maps.WorkspaceMaps(tmp_path)
    saved = store.save(SAMPLE.read_bytes())
    target = store.directory / (saved["content_sha256"] + ".json")
    original = target.read_bytes()
    receipt = next(store.directory.glob(".committed-*.json"))
    value = json.loads(receipt.read_bytes())
    if damage == "partial":
        raw = b'{"schema_version":'
    elif damage == "oversize":
        raw = b" " * 257
    else:
        if damage == "boolean_schema":
            value["schema_version"] = True
        elif damage == "boolean_bytes":
            value["map_bytes"] = True
        elif damage == "hash":
            value["map_sha256"] = "0" * 64
        else:
            value["extra"] = "not permitted"
        raw = canonical_json(value).encode()
    receipt.write_bytes(raw)
    assert workspace_maps.WorkspaceMaps(tmp_path).snapshot().public["entries"] == []
    with pytest.raises(workspace_maps.WorkspaceMapConflict):
        store.get(saved["selection_id"])
    with pytest.raises(workspace_maps.WorkspaceMapConflict):
        store.save(SAMPLE.read_bytes())
    assert target.read_bytes() == original
    assert receipt.read_bytes() == raw


def test_failed_payload_retention_still_requires_commit_after_workbench_restart(
    tmp_path, monkeypatch
):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost") as http:
        first = save(http, SAMPLE.read_bytes()).json()
        store = app.state.manager.workspace_maps
        original_read, original_rename = store._read, workspace_maps._DirectoryAccess.rename

        def fail_new_read(name, info):
            if name != first["content_sha256"] + ".json":
                raise workspace_maps.WorkspaceMapConflict("authored payload verification failure")
            return original_read(name, info)

        def fail_retention(access, source, target):
            if target.startswith(".pending-failed-"):
                raise PermissionError(errno.EACCES, "authored retention failure")
            return original_rename(access, source, target)

        with monkeypatch.context() as patch:
            patch.setattr(store, "_read", fail_new_read)
            patch.setattr(workspace_maps._DirectoryAccess, "rename", fail_retention)
            response = save(http, changed(1))
            assert response.status_code == 409
            assert "save_state" not in response.json()
        retained = {path.name: path.read_bytes() for path in store.directory.iterdir()}
        assert len(retained) == 4
        target = next(
            name
            for name in retained
            if workspace_maps._FILE.fullmatch(name) and name != first["content_sha256"] + ".json"
        )
        assert ".committed-" + target not in retained
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        assert set(http.get("/api/content").json()["maps"]) == {"builtin", first["selection_id"]}
        assert http.get("/api/map-studio/maps/workspace-" + target[:-5]).status_code == 409
        assert save(http, changed(1)).status_code == 409
        monkeypatch.setattr(workspace_maps, "MAX_WORKSPACE_MAP_FILES", 4)
        assert save(http, changed(2)).status_code == 409
        assert save(http, SAMPLE.read_bytes()).status_code == 200
    assert {
        path.name: path.read_bytes() for path in (tmp_path / "map-library").iterdir()
    } == retained


def test_external_replace_at_retention_boundary_preserves_actual_foreign_inode(
    tmp_path, monkeypatch
):
    store = workspace_maps.WorkspaceMaps(tmp_path)
    foreign = tmp_path / "independent-original.bin"
    raw = b"independent replacement must be preserved"
    foreign.write_bytes(raw)
    identity = workspace_maps._identity(foreign.stat())
    ready, replaced = threading.Event(), threading.Event()
    captured, errors = {}, []
    original_rename = workspace_maps._DirectoryAccess.rename

    def external_actor():
        try:
            assert ready.wait(5)
            os.replace(foreign, captured["path"])
            assert workspace_maps._identity(captured["path"].stat()) == identity
        except BaseException as error:
            errors.append(error)
        finally:
            replaced.set()

    def fail_verification(name, info):
        raise workspace_maps.WorkspaceMapConflict("authored failure before receipt publication")

    def pause_retention(access, source, target):
        if target.startswith(".pending-failed-"):
            captured["path"] = access.path / source
            ready.set()
            assert replaced.wait(5)
        return original_rename(access, source, target)

    actor = threading.Thread(target=external_actor)
    actor.start()
    monkeypatch.setattr(store, "_read", fail_verification)
    monkeypatch.setattr(workspace_maps._DirectoryAccess, "rename", pause_retention)
    try:
        with pytest.raises(workspace_maps.WorkspaceMapConflict):
            store.save(SAMPLE.read_bytes())
    finally:
        ready.set()
        actor.join(6)
    assert not actor.is_alive() and not errors
    kept = [
        path
        for path in store.directory.iterdir()
        if workspace_maps._identity(path.stat()) == identity
    ]
    assert len(kept) == 1 and kept[0].read_bytes() == raw
    assert workspace_maps.WorkspaceMaps(tmp_path).snapshot().public["entries"] == []


@pytest.mark.parametrize("replacement", [b'{"schema_version":', b" " * 257])
def test_receipt_replaced_at_rename_is_preserved_and_never_reported_saved(
    tmp_path, monkeypatch, replacement
):
    app = create_app(tmp_path)
    foreign = tmp_path / "independent-receipt.bin"
    foreign.write_bytes(replacement)
    identity = workspace_maps._identity(foreign.stat())
    original_rename = workspace_maps._DirectoryAccess.rename

    def replace_receipt(access, source, target):
        if target.startswith(".committed-"):
            os.replace(foreign, access.path / source)
        return original_rename(access, source, target)

    with monkeypatch.context() as patch:
        patch.setattr(workspace_maps._DirectoryAccess, "rename", replace_receipt)
        with TestClient(app, base_url="http://localhost") as http:
            response = save(http, SAMPLE.read_bytes())
            assert response.status_code == 409
            assert "save_state" not in response.json()
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        assert http.get("/api/content").json()["workspace_maps"]["entries"] == []
    kept = [
        path
        for path in (tmp_path / "map-library").iterdir()
        if workspace_maps._identity(path.stat()) == identity
    ]
    assert len(kept) == 1 and kept[0].read_bytes() == replacement


def test_io_after_receipt_rename_reports_unconfirmed_without_rollback_or_retry(
    tmp_path, monkeypatch
):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost") as http:
        store = app.state.manager.workspace_maps
        original = store._read_bytes

        def unknown_receipt(name, info, maximum):
            if name.startswith(".committed-"):
                raise PermissionError(errno.EACCES, "authored receipt read failure")
            return original(name, info, maximum)

        with monkeypatch.context() as patch:
            patch.setattr(store, "_read_bytes", unknown_receipt)
            response = save(http, SAMPLE.read_bytes())
            assert response.status_code == 409
            assert response.json()["save_state"] == "unconfirmed"
            assert "未确认" in response.json()["detail"]
            assert "未保存" not in response.json()["detail"]
        retained = {path.name: path.read_bytes() for path in store.directory.iterdir()}
        assert len(retained) == 2 and not any(name.startswith(".pending-") for name in retained)
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        assert len(http.get("/api/content").json()["workspace_maps"]["entries"]) == 1
        assert save(http, SAMPLE.read_bytes()).status_code == 200
    assert {
        path.name: path.read_bytes() for path in (tmp_path / "map-library").iterdir()
    } == retained


def test_verified_commit_remains_saved_when_directory_close_fails(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost") as http:
        store = app.state.manager.workspace_maps
        original = store._publication_directory

        @contextmanager
        def fail_after_close():
            with original() as directory:
                yield directory
            raise OSError(errno.EIO, "authored late close error")

        with monkeypatch.context() as patch:
            patch.setattr(store, "_publication_directory", fail_after_close)
            response = save(http, SAMPLE.read_bytes())
            assert response.status_code == 201
            assert response.json()["created"] is True
            assert "storage_warning" in response.json()
            selected = response.json()["selection_id"]
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        assert selected in http.get("/api/content").json()["maps"]
        assert save(http, SAMPLE.read_bytes()).status_code == 200


def test_receipt_rename_that_took_effect_before_io_error_is_not_rolled_back(tmp_path, monkeypatch):
    original_rename = workspace_maps._DirectoryAccess.rename
    retained_attempts = []

    def uncertain_rename(access, source, target):
        if target.startswith(".pending-failed-"):
            retained_attempts.append(target)
            raise PermissionError(errno.EACCES, "authored retention refusal")
        original_rename(access, source, target)
        if target.startswith(".committed-"):
            raise OSError(errno.EIO, "authored error after actual atomic rename")

    with monkeypatch.context() as patch:
        patch.setattr(workspace_maps._DirectoryAccess, "rename", uncertain_rename)
        with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
            response = save(http, SAMPLE.read_bytes())
            assert response.status_code == 409
            assert response.json()["save_state"] == "unconfirmed"
            assert "未保存" not in response.json()["detail"]
    assert retained_attempts == []
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        assert len(http.get("/api/content").json()["workspace_maps"]["entries"]) == 1
        assert save(http, SAMPLE.read_bytes()).status_code == 200


def test_receipt_bytes_are_reserved_before_any_stage_is_created(tmp_path, monkeypatch):
    measured = tmp_path / "measured"
    measured.mkdir()
    store = workspace_maps.WorkspaceMaps(measured)
    store.save(SAMPLE.read_bytes())
    required = sum(path.stat().st_size for path in store.directory.iterdir())
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    attempt = workspace_maps.WorkspaceMaps(fresh)
    monkeypatch.setattr(workspace_maps, "MAX_WORKSPACE_MAP_BYTES", required - 1)
    with pytest.raises(workspace_maps.WorkspaceMapConflict, match="已满"):
        attempt.save(SAMPLE.read_bytes())
    assert list(attempt.directory.iterdir()) == []
    monkeypatch.setattr(workspace_maps, "MAX_WORKSPACE_MAP_BYTES", required)
    assert attempt.save(SAMPLE.read_bytes())["created"] is True


def test_atomic_rename_never_overwrites_an_existing_destination(tmp_path):
    store = workspace_maps.WorkspaceMaps(tmp_path)
    with store._publication_directory() as directory:
        source, target = directory.path / "source", directory.path / "target"
        source.write_bytes(b"new")
        target.write_bytes(b"independent")
        identity = workspace_maps._identity(target.stat())
        with pytest.raises(FileExistsError):
            directory.rename(source.name, target.name)
        assert source.read_bytes() == b"new"
        assert target.read_bytes() == b"independent"
        assert workspace_maps._identity(target.stat()) == identity


def test_cached_directory_metadata_does_not_replace_real_map_file_identity(tmp_path, monkeypatch):
    manager = Workbench(tmp_path / "workspace")
    library = manager.workspace_maps.directory
    actual_scandir = os.scandir

    class EntryView:
        def __init__(self, entry):
            self.name = entry.name
            self.entry = entry

        def stat(self, *, follow_symlinks=True):
            actual = self.entry.stat(follow_symlinks=follow_symlinks)
            values = {name: getattr(actual, name) for name in dir(actual) if name.startswith("st_")}
            # CPython's Windows DirEntry.stat does not populate these three fields.
            values.update(st_dev=0, st_ino=0, st_nlink=0)
            return SimpleNamespace(**values)

    class DirectoryView:
        def __init__(self, entries):
            self.entries = entries

        def __enter__(self):
            self.entries.__enter__()
            return self

        def __exit__(self, *args):
            return self.entries.__exit__(*args)

        def __iter__(self):
            return self

        def __next__(self):
            return EntryView(next(self.entries))

    def projected_scandir(path):
        entries = actual_scandir(path)
        if not isinstance(path, int) and Path(path) == library:
            return DirectoryView(entries)
        return entries

    monkeypatch.setattr(workspace_maps.os, "scandir", projected_scandir)
    try:
        first = manager.save_map(SAMPLE.read_bytes())
        selected = first["selection_id"]
        saved = library / (first["content_sha256"] + ".json")
        original = saved.read_bytes()
        with os.scandir(library) as entries:
            projected = next(entries).stat(follow_symlinks=False)
        assert (projected.st_dev, projected.st_ino, projected.st_nlink) == (0, 0, 0)
        assert selected in manager.maps
        assert manager.workspace_maps.get(selected).manifest() == first["manifest"]
        repeated = manager.save_map(SAMPLE.read_bytes())
        assert repeated["selection_id"] == selected and repeated["created"] is False
        assert saved.read_bytes() == original

        alias = tmp_path / "retained-hardlink.json"
        os.link(saved, alias)
        assert saved.lstat().st_nlink == 2
        assert selected not in manager.maps
        with pytest.raises(workspace_maps.WorkspaceMapConflict):
            manager.workspace_maps.get(selected)
        with pytest.raises(workspace_maps.WorkspaceMapConflict):
            manager.save_map(SAMPLE.read_bytes())
        assert saved.read_bytes() == alias.read_bytes() == original
        assert saved.lstat().st_nlink == 2
    finally:
        manager.close()
