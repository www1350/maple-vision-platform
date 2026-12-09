"""Real file/HTTP persistence and authored capture boundaries, not native qualification."""

import hashlib
import io
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from maple_vision import key_profile_history as history
from maple_vision.catalog import canonical_json
from maple_vision.desktop_observation_workbench import DesktopObservationWorkbench
from maple_vision.desktop_window import WindowIdentity
from maple_vision.input_bindings import InputBindingProfile, confirm_input_profile
from maple_vision.key_profile_history import KeyProfileError, KeyProfileHistory
from maple_vision.workbench_api import create_app


def uid(value):
    return f"{value:032x}"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def files(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def authored_source():
    window = asdict(
        WindowIdentity(
            handle=71,
            process_id=72,
            thread_id=74,
            process_started_100ns=134413202275462011,
            class_name="Authored",
            title="Same title",
            client_bounds=(-30, 50, 290, 242),
            dpi=96,
        )
    )
    window["client_bounds"] = list(window["client_bounds"])
    with Image.new("RGB", (320, 192), (17, 43, 81)) as image, io.BytesIO() as buffer:
        image.save(buffer, format="PNG")
        raw = buffer.getvalue()
        pixels = sha(image.tobytes())
    exact_window = (
        json.dumps(window, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()
    return {
        "preview_id": uid(50),
        "preview_state_at_save": "expired",
        "captured_at_utc": "2026-12-10T00:00:00+00:00",
        "capture_elapsed_ms": 19,
        "window": window,
        "window_sha256": sha(exact_window),
        "image": {
            "png_sha256": sha(raw),
            "rgb_sha256": pixels,
            "bytes": len(raw),
            "width": 320,
            "height": 192,
        },
    }, raw


def source_command(number=1):
    source, _ = authored_source()
    return {
        "request_id": uid(number),
        "preview_id": source["preview_id"],
        "expected_window_sha256": source["window_sha256"],
        "expected_png_sha256": source["image"]["png_sha256"],
        "confirmed": True,
    }


def confirmation(*, image=None, key="J", role="测试区 / 角色甲", reviewed=False):
    profile = InputBindingProfile.from_key_map(role, {key: "lucky_seven"})
    if image is None:
        return confirm_input_profile(profile, "live_window_manual_comparison")
    source = {
        "sha256": image["png_sha256"],
        "bytes": image["bytes"],
        "media_type": "image/png",
        "width": image["width"],
        "height": image["height"],
    }
    review = (
        None
        if not reviewed
        else {
            "schema_version": 1,
            "row": "ASDFGHJKL",
            "anchors": [{"key": "A", "x": 40, "y": 90}, {"key": "L", "x": 200, "y": 90}],
            "algorithm_candidate_keys": ["A", "G"],
            "confirmed_content_keys": ["A", "F"],
            "user_reviewed": True,
        }
    )
    return confirm_input_profile(profile, "browser_selected_image_digest", source, review)


def version_command(
    number=10, *, source=None, prior=None, key="J", role="测试区 / 角色甲", reviewed=False
):
    return {
        "request_id": uid(number),
        "profile_id": None if prior is None else prior["profile_id"],
        "parent_revision": 0 if prior is None else prior["revision"],
        "source_id": None if source is None else source["id"],
        "expected_source_sha256": None if source is None else source["source_sha256"],
        "confirmation": confirmation(
            image=None if source is None else source["image"], key=key, role=role, reviewed=reviewed
        ),
        "context": {"role_label": role, "client_version": None, "layout_version": None},
        "confirmed": True,
    }


def failure(code, action):
    with pytest.raises(KeyProfileError) as caught:
        action()
    assert caught.value.code == code


def test_constructor_and_empty_history_never_create_or_sample(tmp_path):
    before = files(tmp_path)
    store = KeyProfileHistory(tmp_path)
    assert store.catalog()["sources"] == store.catalog()["profiles"] == []
    failure("not_found", lambda: store.source(uid(1)))
    failure("not_found", lambda: store.version(uid(1)))
    assert files(tmp_path) == before
    assert not store.directory.exists()


def test_source_and_two_receipt_schemas_survive_long_edit_and_passive_reopen(tmp_path):
    store = KeyProfileHistory(tmp_path)
    material, png = authored_source()
    calls = []

    def snapshot(*args):
        calls.append(args)
        return deepcopy(material), png

    source, made = store.save_source(source_command(), snapshot)
    assert made and len(calls) == 1
    assert source["preview_state_at_save"] == "expired"
    assert source["window"]["process_started_100ns"] == "134413202275462011"
    assert "confirmation_token" not in source
    original = version_command(source=source)
    first, _ = store.save_version(original)
    changed = version_command(11, source=source, prior=first, key="F", reviewed=True)
    second, _ = store.save_version(changed)
    assert first["confirmation"]["schema_version"] == 1
    assert second["confirmation"]["schema_version"] == 2
    assert second["confirmation"]["key_grid_review"]["player_review"]["added_keys"] == ["F"]
    assert second["parent_version_sha256"] == first["version_sha256"]
    assert first["confirmation"]["source_image"]["image_bytes_uploaded"] is False
    assert first["source_bytes_saved"] is True
    assert first["context"]["client_version"] is None
    before = files(store.directory)
    store.close()
    reopened = KeyProfileHistory(tmp_path)
    assert reopened.source(source["id"]) == source
    assert reopened.source_image(source["id"]) == png
    for version in (first, second):
        assert reopened.version(version["id"]) == version
        assert (
            reopened.confirmation(version["id"]) == canonical_json(version["confirmation"]).encode()
        )
        assert version["reference_only"] is True and version["execution_authorized"] is False
    assert files(store.directory) == before
    assert calls == [
        (material["preview_id"], material["window_sha256"], material["image"]["png_sha256"])
    ]


def test_same_source_request_uses_saved_result_after_preview_is_gone(tmp_path):
    store = KeyProfileHistory(tmp_path)
    command = source_command()
    first, _ = store.save_source(command, lambda *_: authored_source())
    before = files(store.directory)

    def forbidden(*_):
        pytest.fail("idempotent retry read the obsolete preview")

    assert store.save_source(command, forbidden) == (first, False)
    command["expected_png_sha256"] = "d" * 64
    failure("request_conflict", lambda: store.save_source(command, forbidden))
    assert files(store.directory) == before


def test_cas_and_role_binding_reject_without_writes_but_original_request_remains_idempotent(
    tmp_path,
):
    store = KeyProfileHistory(tmp_path)
    original = version_command()
    first, _ = store.save_version(original)
    second, _ = store.save_version(version_command(11, prior=first, key="F"))
    before = files(store.directory)
    failure("revision_conflict", lambda: store.save_version(version_command(12, prior=first)))
    failure(
        "revision_conflict",
        lambda: store.save_version(version_command(13, prior=second, role="另一角色")),
    )
    assert store.save_version(original) == (first, False)
    altered = deepcopy(original)
    altered["context"]["layout_version"] = "另一个布局"
    failure("request_conflict", lambda: store.save_version(altered))
    assert files(store.directory) == before


def test_two_store_objects_cannot_both_publish_the_same_parent_revision(tmp_path):
    left, right = KeyProfileHistory(tmp_path), KeyProfileHistory(tmp_path)
    parent, _ = left.save_version(version_command())

    def save(store, number):
        try:
            return store.save_version(version_command(number, prior=parent))[0]
        except KeyProfileError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda args: save(*args), [(left, 11), (right, 12)]))
    assert sum(isinstance(result, dict) for result in results) == 1
    assert results.count("revision_conflict") == 1
    assert left.catalog()["inventory"]["version_slots"] == 2


@pytest.mark.parametrize(
    "field,value",
    [
        ("sha256", "0" * 64),
        ("bytes", 1),
        ("width", 319),
        ("height", 191),
        ("media_type", "image/jpeg"),
    ],
)
def test_archived_source_requires_exact_original_image_fields(tmp_path, field, value):
    store = KeyProfileHistory(tmp_path)
    source, _ = store.save_source(source_command(), lambda *_: authored_source())
    command = version_command(source=source)
    image = {
        key: command["confirmation"]["source_image"][key]
        for key in ("sha256", "bytes", "media_type", "width", "height")
    }
    image[field] = value
    command["confirmation"] = confirm_input_profile(
        InputBindingProfile.from_key_map(command["context"]["role_label"], {"J": "lucky_seven"}),
        "browser_selected_image_digest",
        image,
    )
    before = files(store.directory)
    failure("source_mismatch", lambda: store.save_version(command))
    assert files(store.directory) == before


def test_legacy_image_digest_can_be_saved_without_claiming_original_image_bytes(tmp_path):
    command = version_command()
    image = {
        "sha256": "d" * 64,
        "bytes": 100,
        "width": 20,
        "height": 30,
        "media_type": "image/jpeg",
    }
    command["confirmation"] = confirm_input_profile(
        InputBindingProfile.from_key_map(command["context"]["role_label"], {"J": "lucky_seven"}),
        "browser_selected_image_digest",
        image,
    )
    store = KeyProfileHistory(tmp_path)
    version, _ = store.save_version(command)
    assert version["source_bytes_saved"] is False
    assert version["source_id"] is version["source_sha256"] is None
    assert version["confirmation"] == command["confirmation"]
    assert not any(path.suffix == ".png" for path in store.directory.iterdir())


@pytest.mark.parametrize(
    "change",
    [
        lambda value: value.update(confirmed=1),
        lambda value: value.update(parent_revision=False),
        lambda value: value.update(source_id=uid(1)),
        lambda value: value.update(unexpected="private path"),
        lambda value: value["context"].update(client_version=""),
        lambda value: value["context"].update(role_label="not the receipt role"),
    ],
)
def test_invalid_commands_do_not_create_storage(tmp_path, change):
    command = version_command()
    change(command)
    store = KeyProfileHistory(tmp_path)
    failure("invalid_request", lambda: store.save_version(command))
    assert not store.directory.exists()


def test_partial_source_counts_capacity_and_retry_never_reads_preview(tmp_path, monkeypatch):
    store = KeyProfileHistory(tmp_path)
    calls = []

    def unavailable(*_):
        calls.append(1)
        raise ValueError("private native diagnostic")

    failure("source_unavailable", lambda: store.save_source(source_command(), unavailable))
    before = files(store.directory)
    failure("operation_incomplete", lambda: store.save_source(source_command(), unavailable))
    monkeypatch.setattr(history, "MAX_SOURCES", 1)
    failure("storage_full", lambda: store.save_source(source_command(2), unavailable))
    assert store.catalog()["inventory"]["source_slots"] == 1
    assert store.catalog()["inventory"]["unknown_entries"] == 1
    assert calls == [1] and files(store.directory) == before


def test_store_close_waits_for_admitted_copy_and_disallows_later_saves(tmp_path):
    store = KeyProfileHistory(tmp_path)
    entered, release, closed = threading.Event(), threading.Event(), threading.Event()

    def blocking(*_):
        entered.set()
        assert release.wait(5)
        return authored_source()

    with ThreadPoolExecutor(max_workers=2) as executor:
        saving = executor.submit(store.save_source, source_command(), blocking)
        assert entered.wait(5)
        closing = executor.submit(lambda: (store.close(), closed.set()))
        assert not closed.wait(0.05)
        release.set()
        saved, _ = saving.result(5)
        closing.result(5)
    assert store.source(saved["id"]) == saved
    failure("storage_unavailable", lambda: store.save_version(version_command()))


class AuthoredClock:
    def __init__(self):
        self.now = 10_000_000_000
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            return self.now

    def wait(self, seconds):
        with self.lock:
            self.now += round(seconds * 1_000_000_000)
        time.sleep(0)


class AuthoredDesktop:
    def __init__(self, clock):
        self.clock = clock
        data, _ = authored_source()
        value = data["window"]
        self.identity = WindowIdentity(**{**value, "client_bounds": tuple(value["client_bounds"])})
        self.captures = self.enumerations = self.descriptions = 0

    def list_windows(self):
        self.enumerations += 1
        return (self.identity,)

    def describe(self, handle):
        self.descriptions += 1
        return self.identity if handle == self.identity.handle else None

    def foreground_handle(self):
        return self.identity.handle

    def capture(self, identity):
        assert identity == self.identity
        self.captures += 1
        self.clock.wait(0.001)
        return Image.new("RGB", (320, 192), (17, 43, 81))


def ready_preview(http):
    selected = http.post("/api/desktop-observation/windows", json={}).json()["windows"][0]
    response = http.post(
        "/api/desktop-observation/previews", json={"selection_token": selected["selection_token"]}
    )
    assert response.status_code == 202
    identity = response.json()["id"]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        value = http.get(f"/api/desktop-observation/previews/{identity}").json()
        if value["terminal"]:
            assert value["state"] == "ready"
            return value
        time.sleep(0.001)
    pytest.fail("bounded authored capture did not finish")


def test_real_http_archive_of_expired_preview_never_renews_token_or_samples_on_read(tmp_path):
    clock = AuthoredClock()
    backend = AuthoredDesktop(clock)
    observer = DesktopObservationWorkbench(
        tmp_path, backend_factory=lambda: backend, clock=clock, wait=clock.wait
    )
    with TestClient(
        create_app(tmp_path, desktop_observation_service=observer), base_url="http://localhost"
    ) as http:
        preview = ready_preview(http)
        token = preview["confirmation_token"]
        clock.wait(31)
        counts = backend.captures, backend.enumerations, backend.descriptions
        body = {
            "request_id": uid(1),
            "preview_id": preview["id"],
            "expected_window_sha256": preview["window_sha256"],
            "expected_png_sha256": preview["image"]["png_sha256"],
            "confirmed": True,
        }
        response = http.post("/api/key-profiles/sources", json=body)
        assert response.status_code == 201, response.text
        source = response.json()
        assert source["preview_state_at_save"] == "expired"
        after = http.get(f"/api/desktop-observation/previews/{preview['id']}").json()
        assert after["state"] == "expired" and after["confirmation_token"] is None
        denied = http.post(
            "/api/desktop-observation/start",
            json={"preview_id": preview["id"], "confirmation_token": token, "confirmed": True},
        )
        assert denied.status_code == 409
        assert (backend.captures, backend.enumerations, backend.descriptions) == counts
        response = http.post("/api/key-profiles/versions", json=version_command(source=source))
        assert response.status_code == 201, response.text
        version = response.json()
        assert version["source_bytes_saved"] is True
        assert http.get(
            f"/api/key-profiles/sources/{source['id']}/image.png"
        ).content == observer.preview_image(preview["id"])
        assert http.post("/api/desktop-observation/windows", json={}).status_code == 200
        repeated = http.post("/api/key-profiles/sources", json=body)
        assert repeated.status_code == 200 and repeated.json() == source
    before = files(tmp_path / "key-profile-library")

    def forbidden():
        pytest.fail("historical archive GET constructed a capture backend")

    reopened = DesktopObservationWorkbench(tmp_path, backend_factory=forbidden)
    with TestClient(
        create_app(tmp_path, desktop_observation_service=reopened), base_url="http://localhost"
    ) as http:
        assert http.get(f"/api/key-profiles/versions/{version['id']}").json() == version
        assert http.get(f"/api/key-profiles/sources/{source['id']}").json() == source
        raw = http.get(f"/api/key-profiles/versions/{version['id']}/confirmation.json").content
        assert sha(raw) == version["confirmation_sha256"]
        assert http.get("/api/key-profiles").json()["inventory"]["unknown_entries"] == 0
    assert backend.captures == 1
    assert files(tmp_path / "key-profile-library") == before


def test_ready_source_snapshot_does_not_consume_or_extend_approval(tmp_path):
    clock = AuthoredClock()
    backend = AuthoredDesktop(clock)
    observer = DesktopObservationWorkbench(
        tmp_path, backend_factory=lambda: backend, clock=clock, wait=clock.wait
    )
    try:
        token = observer.list_windows()["windows"][0]["selection_token"]
        pending = observer.preview(token)
        observer._worker.join(5)
        original = observer.preview_detail(pending["id"])
        clock.wait(11)
        before = observer.preview_detail(pending["id"])
        metadata, png = observer.fixed_preview_source(
            original["id"], original["window_sha256"], original["image"]["png_sha256"]
        )
        after = observer.preview_detail(original["id"])
        assert before == after
        assert after["confirmation_token"] == original["confirmation_token"]
        assert after["expires_in_ms"] < original["expires_in_ms"]
        assert "confirmation_token" not in metadata and sha(png) == original["image"]["png_sha256"]
        assert backend.captures == 1
    finally:
        observer.close()


def test_http_rejects_duplicate_keys_spoofed_size_and_cross_origin_without_writing(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        body = version_command()
        raw = json.dumps(body).replace('"confirmed": true', '"confirmed": true, "confirmed": true')
        rejected = http.post(
            "/api/key-profiles/versions", content=raw, headers={"Content-Type": "application/json"}
        )
        assert rejected.status_code == 422 and rejected.json()["code"] == "invalid_request"
        assert (
            http.post(
                "/api/key-profiles/versions", json=body, headers={"Origin": "http://other.invalid"}
            ).status_code
            == 403
        )
        oversized = b" " * (history.MAX_REQUEST_BYTES + 1)
        response = http.post(
            "/api/key-profiles/versions",
            content=oversized,
            headers={"Content-Type": "application/json", "Content-Length": "1"},
        )
        assert response.status_code == 422 and response.json()["code"] == "invalid_request"
        assert not (tmp_path / "key-profile-library").exists()


def test_bad_optional_library_does_not_block_existing_workbench_or_confirmation(tmp_path):
    (tmp_path / "key-profile-library").write_text("unrecognized preserved file")
    with TestClient(create_app(tmp_path), base_url="http://localhost") as http:
        assert http.get("/").status_code == 200
        assert http.get("/api/jobs").json() == []
        assert http.get("/api/key-profiles").json()["code"] == "storage_unavailable"
        response = http.post(
            "/api/input-profile/confirmation",
            json={
                "schema_version": 1,
                "profile": InputBindingProfile.from_key_map(
                    "existing", {"J": "lucky_seven"}
                ).manifest(),
                "comparison_source": "live_window_manual_comparison",
                "source_image": None,
                "user_confirmed": True,
                "automatic_skill_recognition": False,
            },
        )
        assert response.status_code == 200
    assert (tmp_path / "key-profile-library").read_text() == "unrecognized preserved file"


@pytest.mark.parametrize("phase", ["request.json", "png", "source.json", "committed.json"])
def test_real_process_interruption_retains_partial_and_never_replays_snapshot(tmp_path, phase):
    script = """
import os,sys
from pathlib import Path
from maple_vision.key_profile_history import KeyProfileHistory
from test_key_profile_history import authored_source,source_command
root=Path(sys.argv[1]); phase=sys.argv[2]
store=KeyProfileHistory(root)
write=store._write
def interrupted(access,name,raw):
    write(access,name,raw)
    if name == 'source-' + '0'*31 + '1.' + phase: os._exit(23)
store._write=interrupted
def snapshot(*_):
    (root/'snapshot-counter').write_bytes(b'one')
    return authored_source()
store.save_source(source_command(),snapshot)
"""
    environment = dict(os.environ)
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(Path(__file__).parents[1] / "src"), str(Path(__file__).parent)]
    )
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), phase],
        env=environment,
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 23, result.stderr.decode()
    before = files(tmp_path)
    store = KeyProfileHistory(tmp_path)

    def forbidden(*_):
        pytest.fail("reopened partial request replayed the source read")

    if phase == "committed.json":
        saved, created = store.save_source(source_command(), forbidden)
        assert not created and saved["reference_only"] is True
    else:
        failure("operation_incomplete", lambda: store.save_source(source_command(), forbidden))
        assert store.catalog()["inventory"]["unknown_entries"] == 1
    assert (tmp_path / "snapshot-counter").exists() == (phase != "request.json")
    assert files(tmp_path) == before


def test_changed_source_isolated_from_healthy_history_without_decoder_bomb(tmp_path):
    import zlib

    store = KeyProfileHistory(tmp_path)
    source, _ = store.save_source(source_command(), lambda *_: authored_source())
    healthy, _ = store.save_version(version_command())
    prefix = store.directory / ("source-" + source["id"])
    png_path = Path(str(prefix) + ".png")
    png = bytearray(png_path.read_bytes())
    png[16:24] = (20_000).to_bytes(4, "big") * 2
    png[29:33] = zlib.crc32(png[12:29]).to_bytes(4, "big")
    png_path.write_bytes(png)
    metadata_path = Path(str(prefix) + ".source.json")
    metadata = json.loads(metadata_path.read_bytes())
    metadata["image"]["png_sha256"] = sha(png)
    metadata_path.write_text(canonical_json(metadata), encoding="utf-8")
    request_path = Path(str(prefix) + ".request.json")
    request = json.loads(request_path.read_bytes())
    request["expected_png_sha256"] = sha(png)
    request_path.write_text(canonical_json(request), encoding="utf-8")
    commit_path = Path(str(prefix) + ".committed.json")
    commit = json.loads(commit_path.read_bytes())
    for member, path in [
        ("png", png_path),
        ("source.json", metadata_path),
        ("request.json", request_path),
    ]:
        raw = path.read_bytes()
        commit["files"][member] = {"bytes": len(raw), "sha256": sha(raw)}
    commit_path.write_text(canonical_json(commit), encoding="utf-8")
    before = files(store.directory)
    assert store.catalog()["inventory"]["unknown_entries"] == 1
    assert store.version(healthy["id"]) == healthy
    with pytest.raises(KeyProfileError):
        store.source_image(source["id"])
    assert files(store.directory) == before


@pytest.mark.parametrize("mode", ["symlink", "hardlink", "directory_replacement"])
def test_links_and_directory_replacement_never_become_valid_history(tmp_path, mode):
    store = KeyProfileHistory(tmp_path)
    version, _ = store.save_version(version_command())
    original = files(store.directory)
    if mode == "directory_replacement":
        retained = tmp_path / "retained"
        store.directory.rename(retained)
        store.directory.mkdir()
    else:
        path = store.directory / ("version-" + version["id"] + ".confirmation.json")
        retained = tmp_path / "retained.json"
        path.rename(retained)
        try:
            if mode == "symlink":
                path.symlink_to(retained)
            else:
                os.link(retained, path)
        except OSError as exc:
            pytest.skip(f"filesystem does not permit the authored link: {exc.errno}")
    failure("storage_unavailable", store.catalog)
    failure("storage_unavailable", lambda: store.save_version(version_command(11, prior=version)))
    if mode == "directory_replacement":
        assert files(retained) == original
        assert files(store.directory) == {}
    else:
        assert retained.read_bytes() == canonical_json(version["confirmation"]).encode()


def test_released_actual_owner_lease_refuses_writes_but_not_passive_history(tmp_path):
    import sqlite3

    lease = sqlite3.connect(tmp_path / "owner.sqlite")
    lease.execute("BEGIN EXCLUSIVE")

    def owner():
        if not lease.in_transaction:
            raise ValueError("private lease details")

    store = KeyProfileHistory(tmp_path, owner_check=owner)
    version, _ = store.save_version(version_command())
    lease.close()
    before = files(store.directory)
    failure("storage_unavailable", lambda: store.save_version(version_command(11, prior=version)))
    assert store.version(version["id"]) == version
    assert files(store.directory) == before


def test_partial_version_reserves_its_profile_and_cannot_replay_after_reopen(tmp_path, monkeypatch):
    store = KeyProfileHistory(tmp_path)
    first, _ = store.save_version(version_command())
    command = version_command(11, prior=first)
    write = store._write

    def interrupted(access, name, raw):
        write(access, name, raw)
        if name == "version-" + uid(11) + ".confirmation.json":
            raise OSError("private failure after durable confirmation")

    monkeypatch.setattr(store, "_write", interrupted)
    failure("operation_incomplete", lambda: store.save_version(command))
    before = files(store.directory)
    reopened = KeyProfileHistory(tmp_path)
    failure("operation_incomplete", lambda: reopened.save_version(command))
    failure("history_invalid", lambda: reopened.save_version(version_command(12, prior=first)))
    assert reopened.version(first["id"]) == first
    assert reopened.catalog()["inventory"]["unknown_entries"] == 1
    assert files(store.directory) == before


def test_replacement_during_publication_cannot_redirect_writes(tmp_path, monkeypatch):
    store = KeyProfileHistory(tmp_path)
    retained = tmp_path / "retained"
    rename = history._DirectoryAccess.rename
    attempted = []

    def replace(access, source, target):
        if not attempted:
            attempted.append(True)
            store.directory.rename(retained)
            store.directory.mkdir()
        rename(access, source, target)

    monkeypatch.setattr(history._DirectoryAccess, "rename", replace)
    with pytest.raises(KeyProfileError):
        store.save_version(version_command())
    assert attempted == [True]
    if retained.exists():
        assert not list(store.directory.iterdir())
        assert not any(path.name.endswith("committed.json") for path in retained.iterdir())
    else:
        # Windows directory handles forbid the attempted rename itself.
        assert not any(path.name.endswith("committed.json") for path in store.directory.iterdir())
