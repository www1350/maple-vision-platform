"""Project-owned authored map persistence; no native-client or user acceptance claim."""

import ctypes
import errno
import importlib.util
import json
import os
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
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
        for n in range(31):
            assert save(http, changed(n)).status_code == 201
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda n: save(http, changed(n)), (31, 32)))
        assert sorted(response.status_code for response in responses) == [201, 409]
        content = http.get("/api/content").json()
        entries = content["workspace_maps"]["entries"]
        assert len(entries) == 32
        assert set(content["maps"]) == set(content["mission_options"])
        assert len(list((tmp_path / "map-library").iterdir())) == 32
        assert save(http, changed(0)).status_code == 200


def test_concurrent_same_content_is_one_publication(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _: save(http, SAMPLE.read_bytes()), range(4)))
        assert sorted(response.status_code for response in responses) == [200, 200, 200, 201]
        assert len({response.json()["selection_id"] for response in responses}) == 1
        assert len(list((tmp_path / "map-library").iterdir())) == 1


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
    monkeypatch.setattr(workspace_maps, "MAX_WORKSPACE_MAP_FILES", 2)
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
    length = len(canonical_json(load_map_pack(SAMPLE).to_dict()).encode())
    monkeypatch.setattr(workspace_maps, "MAX_WORKSPACE_MAP_BYTES", length + 2)
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        first = save(http, SAMPLE.read_bytes()).json()
        (tmp_path / "map-library/.pending-old").write_bytes(b"xx")
        assert save(http, changed(1)).status_code == 409
        assert save(http, SAMPLE.read_bytes()).status_code == 200
        assert set(http.get("/api/content").json()["maps"]) == {"builtin", first["selection_id"]}


@pytest.mark.parametrize("failure", ["write", "post_publish_verify"])
def test_storage_failure_preserves_previous_maps_and_leaves_no_selectable_partial(
    tmp_path, monkeypatch, failure
):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost") as http:
        first = save(http, SAMPLE.read_bytes()).json()
        before = {path.name: path.read_bytes() for path in (tmp_path / "map-library").iterdir()}
        store = app.state.manager.workspace_maps
        original_read = store._read

        def fail_write(_):
            raise OSError(errno.ENOSPC, "authored full disk")

        def fail_new_read(name, info):
            if name not in before:
                raise workspace_maps.WorkspaceMapConflict("authored post-publication failure")
            return original_read(name, info)

        with monkeypatch.context() as patch:
            if failure == "write":
                patch.setattr(workspace_maps.os, "fsync", fail_write)
            else:
                patch.setattr(store, "_read", fail_new_read)
            assert save(http, changed(1)).status_code == 409
        assert {
            path.name: path.read_bytes() for path in (tmp_path / "map-library").iterdir()
        } == before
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
        assert len(list(retained.iterdir())) == 1
        assert (
            load_map_pack(retained / (first["content_sha256"] + ".json")).manifest()
            == first["manifest"]
        )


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
    real_link = os.link
    captured = {}

    def replace_stage(source, target, *args, **kwargs):
        stage = Path(source)
        if not stage.is_absolute():
            stage = manager.workspace_maps.directory / stage
        retained = stage.with_name(".pending-retained-owned")
        original = stage.read_bytes()
        stage.rename(retained)
        stage.write_bytes(original)
        captured.update(stage=stage, original=original, replacement=stage.stat().st_ino)
        return real_link(source, target, *args, **kwargs)

    monkeypatch.setattr(os, "link", replace_stage)
    try:
        with pytest.raises(workspace_maps.WorkspaceMapConflict):
            manager.save_map(SAMPLE.read_bytes())
        assert captured["stage"].stat().st_ino == captured["replacement"]
        assert captured["stage"].read_bytes() == captured["original"]
        assert manager.workspace_maps.snapshot().public["entries"] == []
        # An unknown replacement is not ours to delete. Its shared hard link
        # fails admission and the failed directory is preserved for inspection.
        targets = list(manager.workspace_maps.directory.glob("*.json"))
        assert len(targets) == 1
        assert targets[0].stat().st_ino == captured["replacement"]
    finally:
        manager.close()


def test_target_replaced_after_link_is_not_granted_rollback_deletion_authority(
    tmp_path, monkeypatch
):
    manager = Workbench(tmp_path)
    original_link = workspace_maps._DirectoryAccess.link
    captured = {}

    def replace_published_target(access, source, target):
        original_link(access, source, target)
        published = access.path / target
        retained = access.path / ".pending-retained-published"
        published.rename(retained)
        foreign = b"authored independent replacement that the writer does not own"
        published.write_bytes(foreign)
        captured.update(path=published, raw=foreign, identity=published.stat().st_ino)

    monkeypatch.setattr(workspace_maps._DirectoryAccess, "link", replace_published_target)
    try:
        with pytest.raises(workspace_maps.WorkspaceMapConflict):
            manager.save_map(SAMPLE.read_bytes())
        assert captured["path"].stat().st_ino == captured["identity"]
        assert captured["path"].read_bytes() == captured["raw"]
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
        assert attempts == ["workspace", "map-library"]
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
        len(list((storage.snapshot_path(snapshot["snapshot_id"]) / "map-library").iterdir())) == 2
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
