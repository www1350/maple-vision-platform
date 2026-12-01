"""Authored normalized frames exercise D08 without decoding or running a task."""

import copy
import hashlib
import io
import json
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from fractions import Fraction
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin

import maple_vision.acceptance_workbench as acceptance_module
import maple_vision.feedback_bundle as feedback_module
from maple_vision.acceptance_workbench import AcceptanceWorkbench
from maple_vision.catalog import canonical_json
from maple_vision.feedback_bundle import FeedbackConflict
from maple_vision.workbench_api import create_app

ORIGIN = "http://127.0.0.1"
PRIVATE = "AUTHORED_PRIVATE_SOURCE_MARKER"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(value):
    return (canonical_json(value) + "\n").encode()


def authored_binding(plan):
    return {
        "release_configuration": copy.deepcopy(plan["release_configuration"]),
        "environment": {"scope": "authored_recording_feedback_test"},
        "support_combination": None,
        "window_identity": None,
        "key_profile": None,
    }


def authored_recording(root, *, pts=True, count=6, source_start=2**53):
    root.mkdir(parents=True)
    (root / "frames").mkdir()
    frames = []
    origin_pts = 2**53 + 11
    for sequence in range(count):
        with Image.new("RGB", (8, 6), (20 + sequence, 80, 160)) as image:
            metadata = PngImagePlugin.PngInfo()
            metadata.add_text("nickname", PRIVATE)
            stream = io.BytesIO()
            image.save(stream, format="PNG", pnginfo=metadata)
            raw = stream.getvalue()
            relative = f"frames/{sequence:06d}.png"
            (root / relative).write_bytes(raw)
            value = origin_pts + sequence * 3003 + (sequence % 2)
            frame = {
                "sequence": sequence,
                "timestamp_ms": round(Fraction(value - origin_pts, 90_000) * 1000)
                if pts
                else round(sequence * 1000 / 20),
                "file": relative,
                "sha256": sha(raw),
                "rgb_sha256": sha(image.tobytes()),
                "source_name": f"video-frame-{source_start + sequence:06d}",
                "source_sha256": None,
                "width": 8,
                "height": 6,
            }
            if pts:
                frame["pts"] = value
            frames.append(frame)
    manifest = {
        "schema_version": 3 if source_start else (2 if pts else 1),
        "kind": "offline_recording",
        "scope": "user_supplied_recording",
        "source_kind": "mp4",
        "source_uri": "urn:authored:" + PRIVATE,
        "permission": "self_authored",
        "license": PRIVATE,
        "source_name": PRIVATE + ".mp4",
        "source_sha256": sha(b"authored unneeded video"),
        "source_hash_basis": "mp4_file",
        "fps": None if pts else 20.0,
        "timebase": "video_presentation_ticks" if pts else "nominal_fps_video_metadata",
        "frame_count": count,
        "width": 8,
        "height": 6,
        "max_frames": count,
        "total_source_frames": None,
        "truncated": False,
        "completion_reason": "decoder_stopped",
        "frames": frames,
    }
    if pts:
        manifest["video_clock"] = {"stream_index": 0, "numerator": 1, "denominator": 90_000}
    if source_start:
        manifest["source_start_frame"] = source_start
    manifest["session_id"] = sha(canonical_json(manifest).encode())
    (root / "manifest.json").write_bytes(encoded(manifest))
    return manifest


@contextmanager
def configured_app(tmp_path, **recording_options):
    root = tmp_path / "recordings" / "private-session-name"
    manifest = authored_recording(root, **recording_options)
    service = AcceptanceWorkbench(tmp_path / "acceptance", binding_provider=authored_binding)
    app = create_app(tmp_path / "workbench", recordings=root.parent, acceptance_service=service)
    with TestClient(app, base_url=ORIGIN) as http:
        ledger = http.post("/api/acceptance/ledgers", json={}).json()["ledger"]
        yield SimpleNamespace(
            root=root,
            manifest=manifest,
            service=service,
            app=app,
            http=http,
            ledger=ledger,
            session_id=manifest["session_id"],
            base=f"/api/acceptance/ledgers/{ledger['ledger_id']}/feedback",
        )


@pytest.fixture
def configured(tmp_path):
    with configured_app(tmp_path) as value:
        yield value


def project(value, *, start=1, count=3, revision=None):
    return value.http.post(
        value.base + "/recording-projections",
        json={
            "session_id": value.session_id,
            "expected_revision": value.ledger["revision"] if revision is None else revision,
            "start_sequence": start,
            "frame_count": count,
        },
    )


def sources_for(value, sequences):
    inventory = value.http.get(value.base).json()
    projection = inventory["recording_projections"][0]
    sources = {row["source_id"]: row for row in inventory["sources"]}
    return [
        sources[frame["source_id"]]
        for frame in projection["frames"]
        if frame["sequence"] in sequences
    ]


def preview(value, sources, *, revision=None):
    return value.http.post(
        value.base + "/previews",
        json={
            "expected_revision": value.ledger["revision"] if revision is None else revision,
            "selections": [
                {
                    "source_id": row["source_id"],
                    "expected_sha256": row["sha256"],
                    "rectangles": [{"x": 1, "y": 1, "width": 2, "height": 2}],
                }
                for row in sources
            ],
        },
    )


def export(value, result):
    return value.http.post(
        value.base + "/exports",
        json={
            "preview_id": result["preview_id"],
            "expected_preview_sha256": result["preview_sha256"],
            "confirmed": True,
        },
    )


def test_catalog_and_projection_are_safe_exact_and_do_not_execute_or_add_attempts(
    configured, monkeypatch
):
    value = configured

    def forbidden(*args, **kwargs):
        pytest.fail("recording feedback invoked an importer, model, observation or task")

    for target in (
        "maple_vision.recordings.import_recording",
        "maple_vision.recordings.observe_recording",
        "maple_vision.recordings._presentation_frames",
        "maple_vision.recordings._video_frames",
        "maple_vision.workbench.Workbench.submit",
        "maple_vision.lab.run_episode",
        "maple_vision.workbench_api.build_recording_actor_selection",
    ):
        monkeypatch.setattr(target, forbidden)
    before = value.service.ledger.get(value.ledger["ledger_id"])
    tasks = value.http.get("/api/saved-run-evidence").json()
    catalog = value.http.get(value.base + "/recordings").json()
    assert catalog["configured"] is True and len(catalog["sessions"]) == 1
    session = catalog["sessions"][0]
    assert session["session_id"] == value.session_id
    assert session["source_manifest_sha256"] == sha((value.root / "manifest.json").read_bytes())
    assert session["source_start_frame"] == str(2**53)
    assert session["timing"]["session_origin"]["pts"] == str(2**53 + 11)
    assert PRIVATE not in canonical_json(catalog) and str(value.root) not in canonical_json(catalog)
    created = project(value)
    assert created.status_code == 201, created.text
    receipt = created.json()
    assert receipt["kind"] == "acceptance_recording_projection"
    assert receipt["capture"]["is_execution_attempt"] is False
    assert project(value).json() == receipt
    inventory = value.http.get(value.base).json()
    assert inventory["saved_run_projection_ids"] == []
    assert len(inventory["sources"]) == 3
    assert [row["sequence"] for row in inventory["recording_projections"][0]["frames"]] == [1, 2, 3]
    for source, frame in zip(inventory["sources"], receipt["capture"]["frames"], strict=True):
        assert source["sha256"] == frame["sha256"]
        assert frame["sha256"] == sha(
            (value.root / f"frames/{frame['sequence']:06d}.png").read_bytes()
        )
    assert value.service.ledger.get(value.ledger["ledger_id"]) == before
    assert value.http.get("/api/saved-run-evidence").json() == tasks
    assert value.http.get("/api/jobs").json() == []
    assert inventory["ready_for_user_acceptance"] is False


def test_actual_masked_png_zip_and_exact_selected_time_mapping(configured):
    value = configured
    originals = {path.name: path.read_bytes() for path in (value.root / "frames").iterdir()}
    assert project(value).status_code == 201
    selected = sources_for(value, {1, 3})
    response = preview(value, selected)
    assert response.status_code == 201, response.text
    result = response.json()
    context = result["context"]["recording_projection"]
    assert context["projection_range"] == {"start": 1, "end_exclusive": 4}
    assert context["included_ranges"] == [
        {"start": 1, "end_exclusive": 2},
        {"start": 3, "end_exclusive": 4},
    ]
    assert context["omitted_ranges"] == [
        {"start": 0, "end_exclusive": 1},
        {"start": 2, "end_exclusive": 3},
        {"start": 4, "end_exclusive": 6},
    ]
    assert [row["source_id"] for row in context["frames"]] == [row["source_id"] for row in selected]
    for frame in context["frames"]:
        original = value.manifest["frames"][frame["sequence"]]
        assert frame["source_frame_index"] == str(2**53 + frame["sequence"])
        assert frame["pts"] == str(original["pts"])
        assert frame["timestamp_ms"] == str(original["timestamp_ms"])
    assets = {}
    for entry in result["files"]:
        raw = value.http.get(
            value.base + f"/previews/{result['preview_id']}/files/{entry['file_id']}"
        ).content
        with Image.open(io.BytesIO(raw)) as image:
            assert image.getpixel((1, 1)) == (0, 0, 0)
            assert image.getpixel((0, 0))[1:] == (80, 160)
            assert "nickname" not in image.info
        assets[entry["archive_path"]] = raw
    completed = export(value, result)
    assert completed.status_code == 201, completed.text
    download = value.http.get(completed.json()["download_url"])
    with zipfile.ZipFile(io.BytesIO(download.content)) as bundle:
        assert set(bundle.namelist()) == {"manifest.json", *assets}
        manifest = json.loads(bundle.read("manifest.json"))
        assert manifest == result["manifest"]
        assert PRIVATE.encode() not in bundle.read("manifest.json")
        assert str(value.root).encode() not in bundle.read("manifest.json")
        for name, raw in assets.items():
            assert bundle.read(name) == raw
    assert {path.name: path.read_bytes() for path in (value.root / "frames").iterdir()} == originals
    assert value.service.ledger.get(value.ledger["ledger_id"])["history"] == []


@pytest.mark.parametrize("source_start", [0, 9])
def test_legacy_and_window_nominal_timing_never_invents_pts(tmp_path, source_start):
    with configured_app(tmp_path, pts=False, source_start=source_start) as value:
        response = project(value)
        assert response.status_code == 201, response.text
        result = preview(value, sources_for(value, {1})).json()
        context = result["context"]["recording_projection"]
        assert context["timing"]["accuracy"] == "nominal_fps_only"
        assert context["timing"]["video_clock"] is None
        assert context["frames"][0]["pts"] is None
        assert context["frames"][0]["timestamp_ms"] == "50"
        assert context["frames"][0]["source_frame_index"] == str(source_start + 1)


@pytest.mark.parametrize(
    "changes",
    [
        {"recording_path": "/tmp/forbidden"},
        {"session_id": "a" * 32},
        {"start_sequence": True},
        {"frame_count": False},
        {"frame_count": 17},
        {"start_sequence": -1},
        {"frame_count": 0},
        {"expected_revision": True},
    ],
)
def test_recording_http_requires_configured_identity_and_strict_bounded_selection(
    configured, changes
):
    body = {
        "session_id": configured.session_id,
        "expected_revision": 0,
        "start_sequence": 0,
        "frame_count": 1,
    }
    body.update(changes)
    assert (
        configured.http.post(configured.base + "/recording-projections", json=body).status_code
        == 422
    )
    assert configured.http.get(configured.base).json()["recording_projections"] == []


def test_unknown_session_and_out_of_range_selection_are_rejected(configured):
    response = configured.http.post(
        configured.base + "/recording-projections",
        json={
            "session_id": "0" * 64,
            "expected_revision": 0,
            "start_sequence": 0,
            "frame_count": 1,
        },
    )
    assert response.status_code == 404
    assert project(configured, start=5, count=2).status_code == 422


def test_stale_revision_and_cross_ledger_preview_cannot_export(configured):
    value = configured
    assert project(value).status_code == 201
    selected = sources_for(value, {1})
    result = preview(value, selected).json()
    other = value.service.create()["ledger"]
    wrong = f"/api/acceptance/ledgers/{other['ledger_id']}/feedback"
    # A different ledger has no such preview; retain the existing invalid-
    # request response rather than creating or importing another ledger's data.
    assert value.http.get(wrong + f"/previews/{result['preview_id']}").status_code == 422
    assert (
        value.http.post(
            wrong + "/previews",
            json={
                "expected_revision": 0,
                "selections": [
                    {
                        "source_id": selected[0]["source_id"],
                        "expected_sha256": selected[0]["sha256"],
                    }
                ],
            },
        ).status_code
        == 404
    )
    value.service.ledger.record_developer_result(
        value.ledger["ledger_id"],
        "G07",
        "blocked",
        expected_revision=0,
        note="Authored concurrent history append",
    )
    assert project(value, start=0, count=1).status_code == 409
    assert export(value, result).status_code == 409


def test_two_recording_projections_cannot_be_combined_in_one_preview(configured):
    value = configured
    assert project(value, start=0, count=1).status_code == 201
    assert project(value, start=1, count=1).status_code == 201
    sources = value.http.get(value.base).json()["sources"]
    assert preview(value, sources).status_code == 409


@pytest.mark.parametrize("changed", ["frame", "manifest_format"])
def test_changed_configured_source_is_rejected_before_publication(configured, changed):
    value = configured
    if changed == "frame":
        path = value.root / "frames/000001.png"
        path.write_bytes(path.read_bytes() + b"changed")
    else:
        path = value.root / "manifest.json"
        path.write_text(json.dumps(value.manifest, indent=2), encoding="utf-8")
    response = project(value)
    assert response.status_code == 409, response.text
    assert value.http.get(value.base).json()["recording_projections"] == []


def test_frozen_projection_remains_readable_without_original_recording(configured):
    value = configured
    assert project(value).status_code == 201
    selected = sources_for(value, {1})
    (value.root / "frames/000001.png").unlink()
    result = preview(value, selected)
    assert result.status_code == 201, result.text
    assert export(value, result.json()).status_code == 201
    assert project(value, start=0, count=1).status_code == 409


def test_forged_consistent_preview_clock_is_rejected_against_frozen_receipt(configured):
    value = configured
    assert project(value).status_code == 201
    result = preview(value, sources_for(value, {1})).json()
    directory = (
        value.service.root
        / "feedback"
        / value.ledger["ledger_id"]
        / "previews"
        / result["preview_id"]
    )
    manifest = json.loads((directory / "manifest.json").read_bytes())
    mapping = manifest["context"]["recording_projection"]
    mapping["timing"]["session_origin"]["pts"] = str(
        int(mapping["timing"]["session_origin"]["pts"]) + 1
    )
    for frame in mapping["frames"]:
        frame["pts"] = str(int(frame["pts"]) + 1)
    # The altered origin and frame PTS remain arithmetically self-consistent.
    feedback_module._context(manifest["context"])
    raw = encoded(manifest)
    (directory / "manifest.json").write_bytes(raw)
    receipt = json.loads((directory / "receipt.json").read_bytes())
    receipt["preview_sha256"] = sha(raw)
    (directory / "receipt.json").write_bytes(encoded(receipt))
    assert value.http.get(value.base + f"/previews/{result['preview_id']}").status_code == 409


def test_recording_projection_count_limit_preserves_existing_idempotency(configured, monkeypatch):
    value = configured
    monkeypatch.setattr(acceptance_module, "MAX_RECORDING_PROJECTIONS", 1)
    first = project(value, start=0, count=1).json()
    assert project(value, start=1, count=1).status_code == 409
    assert project(value, start=0, count=1).json() == first
    assert len(value.http.get(value.base).json()["recording_projections"]) == 1


def test_recording_projection_publication_is_atomic_and_serializes_capacity(
    configured, monkeypatch
):
    value = configured
    monkeypatch.setattr(acceptance_module, "MAX_RECORDING_PROJECTIONS", 1)
    entered = threading.Event()
    release = threading.Event()
    publish = acceptance_module.publish_new

    def paused(path, *args):
        if path.name == "frame-000001.png":
            entered.set()
            assert release.wait(5)
        return publish(path, *args)

    monkeypatch.setattr(acceptance_module, "publish_new", paused)
    with ThreadPoolExecutor(max_workers=2) as pool:
        creating = pool.submit(project, value, start=1, count=1)
        assert entered.wait(5)
        try:
            inventory = value.http.get(value.base).json()
            competing = pool.submit(project, value, start=2, count=1)
            assert inventory["recording_projections"] == []
        finally:
            release.set()
        assert creating.result(timeout=5).status_code == 201
        assert competing.result(timeout=5).status_code == 409
    assert len(value.http.get(value.base).json()["recording_projections"]) == 1


def test_failed_recording_stage_cleans_only_own_files(configured, monkeypatch):
    value = configured
    assert project(value, start=0, count=1).status_code == 201
    before = value.http.get(value.base).json()
    parent = value.service.root / "recording-projections"
    unrelated = parent / "projection-unrelated"
    unrelated.mkdir()
    (unrelated / "keep.txt").write_bytes(b"other request")
    entries = set(parent.iterdir())
    publish = acceptance_module.publish_new

    def corrupt(path, raw, *args):
        publish(path, raw, *args)
        if path.name == "frame-000001.png":
            path.write_bytes((value.root / "frames/000002.png").read_bytes())

    monkeypatch.setattr(acceptance_module, "publish_new", corrupt)
    with pytest.raises(FeedbackConflict):
        value.service.create_recording_projection(
            value.ledger["ledger_id"],
            session_id=value.session_id,
            expected_revision=0,
            start_sequence=1,
            frame_count=1,
        )
    assert set(parent.iterdir()) == entries
    assert (unrelated / "keep.txt").read_bytes() == b"other request"
    assert value.http.get(value.base).json() == before


def mixed_saved_sources(value):
    """Stub only already-captured run bytes; retain the real projection service."""
    raw = (value.root / "frames/000000.png").read_bytes()

    def run_assets(attempt_id, *, trace_offset, trace_limit, frame_sequences):
        owned = attempt_id == "b" * 32
        producer = {
            "kind": "owned_live_route_execution" if owned else "workbench_offline_run",
            "scope": "project_owned_live_synthetic_route"
            if owned
            else "project_owned_synthetic_fixture",
            "real_client_result": False,
        }
        if owned:
            producer["surface"] = "project_owned_window_or_headless_test"
        manifest = encoded({"authored_run_fixture": True, "attempt_id": attempt_id})
        projection = {
            "kind": "owned_live_route_projection" if owned else "saved_workbench_run_projection",
            "attempt_id": attempt_id,
            "registration_sha256": sha(attempt_id.encode()),
            "producer": producer,
            "source_manifest": {"sha256": sha(manifest)},
            "result": {"status": "completed"},
            "trace": {"rows": [], "requested": {"offset": trace_offset, "limit": trace_limit}},
            "screenshots": [
                {"sequence": 0, "available": True, "sha256": sha(raw), "bytes": len(raw)}
            ],
            "scope": "read_only_saved_bytes_no_replay_or_reinference",
        }
        return projection, {
            "summary.json": encoded({"status": "completed"}),
            "source-manifest.json": manifest,
            "frame-000000.png": raw,
        }

    value.service._saved_run_projection_assets_provider = run_assets
    (value.service.root / "ordinary.txt").write_bytes(b"Authored ordinary saved evidence.")
    value.ledger = value.service.ledger.record_developer_result(
        value.ledger["ledger_id"], "G07", "passed", expected_revision=0, evidence=["ordinary.txt"]
    )
    receipts = [
        value.service.create_saved_run_projection(
            value.ledger["ledger_id"],
            attempt_id=identity,
            expected_revision=1,
            trace_offset=0,
            trace_limit=1,
            frame_sequences=[0],
        )
        for identity in ("a" * 32, "b" * 32)
    ]
    assert [row["schema_version"] for row in receipts] == [1, 2]
    assert project(value, start=1, count=2).status_code == 201
    return receipts


def test_recording_and_both_run_schemas_share_budget_and_remain_mixable(configured, monkeypatch):
    value = configured
    receipts = mixed_saved_sources(value)
    before_ledger = value.service.ledger.get(value.ledger["ledger_id"])
    monkeypatch.setattr(feedback_module, "MAX_SOURCES", 13)
    before = value.http.get(value.base).json()
    assert len(before["sources"]) == 13
    assert len(before["saved_run_projections"]) == 2
    assert len(before["recording_projections"]) == 1
    assert project(value, start=3, count=1).status_code == 422
    with pytest.raises(ValueError, match="source inventory"):
        value.service.create_saved_run_projection(
            value.ledger["ledger_id"],
            attempt_id="a" * 32,
            expected_revision=1,
            trace_offset=1,
            trace_limit=1,
            frame_sequences=[0],
        )
    assert value.http.get(value.base).json() == before
    for receipt in receipts:
        assert (
            value.service.create_saved_run_projection(
                value.ledger["ledger_id"],
                attempt_id=receipt["attempt_id"],
                expected_revision=1,
                trace_offset=0,
                trace_limit=1,
                frame_sequences=[0],
            )
            == receipt
        )
    chosen_recording = sources_for(value, {1})
    chosen_runs = [
        row
        for row in before["sources"]
        if row["kind"] == "png" and row["source_path"].startswith("saved-run-projections/")
    ]
    response = preview(value, [*chosen_recording, *chosen_runs])
    assert response.status_code == 201, response.text
    context = response.json()["context"]
    assert context["saved_run_projection_ids"] == sorted(row["projection_id"] for row in receipts)
    assert len(context["recording_projection"]["frames"]) == 1
    assert value.service.ledger.get(value.ledger["ledger_id"]) == before_ledger
    assert value.http.get("/api/saved-run-evidence").json()["attempt_denominator"] == 0


def test_recording_projection_checks_actual_combined_byte_budget(configured, monkeypatch):
    value = configured
    mixed_saved_sources(value)
    inventory = value.http.get(value.base).json()
    total = sum(row["bytes"] for row in inventory["sources"])
    additional = len((value.root / "frames/000003.png").read_bytes())
    monkeypatch.setattr(feedback_module, "MAX_TOTAL_BYTES", total + additional - 1)
    before = value.http.get(value.base).json()
    response = project(value, start=3, count=1)
    assert response.status_code == 422, response.text
    assert "total byte limit" in response.json()["detail"]
    assert value.http.get(value.base).json() == before
    assert not list((value.service.root / "recording-projections").glob("projection-*"))
