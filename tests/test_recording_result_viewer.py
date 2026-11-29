"""Independent saved-artifact fixtures for the read-only recording result viewer.

These archives are authored test data, not outputs from an actual model run.  The
fixture creates source PNGs, trace rows, a GIF and reference reports separately;
it deliberately never calls tracking, inference, scoring or training helpers.
"""

import hashlib
import io
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from PIL import __version__ as pillow_version

from maple_vision.actor_selection import ActorSelectionConfig
from maple_vision.catalog import canonical_json
from maple_vision.recording_result_viewer import RecordingResults
from maple_vision.recordings import import_recording
from maple_vision.state_estimation import StateConfig
from maple_vision.workbench_api import create_app

ORIGIN = "http://127.0.0.1"
TARGET = [12, 22, 24, 46]
OTHER = [66, 20, 78, 46]
TITLE = "Independent two-person saved archive"
ACTOR_VERSION = "geometric-selected-actor-v1"
EVALUATION_VERSION = "selected-actor-reference-evaluation-v1"


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _digest(document):
    return _sha(canonical_json(document).encode("utf-8"))


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path, document):
    path.write_bytes((canonical_json(document) + "\n").encode("utf-8"))


def _source_identity(manifest):
    return {
        **{
            key: manifest[key]
            for key in (
                "session_id",
                "source_kind",
                "source_name",
                "source_uri",
                "permission",
                "license",
                "source_sha256",
                "source_hash_basis",
                "frame_count",
                "width",
                "height",
                "fps",
                "timebase",
                "truncated",
                "completion_reason",
            )
        },
        "manifest_sha256": _digest(manifest),
        "source_start_frame": 5,
        "source_end_frame": 7,
        "source_start_timestamp_ms": 250,
        "video_clock": None,
    }


def _frame_identity(manifest, sequence):
    return {
        "sequence": sequence,
        "source_sequence": sequence + 5,
        "timestamp_ms": sequence * 50,
        "source_timestamp_ms": (sequence + 5) * 50,
        "pts": None,
        "rgb_sha256": manifest["frames"][sequence]["rgb_sha256"],
    }


def _trace(manifest, window_id, selection_id):
    rows = []
    for sequence in range(3):
        now = sequence * 50
        source_id = f"recording-window:{window_id}"
        detections = [
            {"class_id": "player", "bbox": box, "confidence": 0.95}
            for box in ((TARGET, OTHER) if sequence == 0 else (OTHER,) if sequence == 2 else ())
        ]
        tracks = []
        for number, box in enumerate((TARGET, OTHER), 1):
            observed = sequence == 0 or (sequence == 2 and number == 2)
            measured_sequence = sequence if observed else 0
            tracks.append(
                {
                    "track_id": f"track-1-{number}",
                    "class_id": "player",
                    "bbox": box,
                    "confidence": 0.95,
                    "source_id": source_id,
                    "source_sequence": 5 + measured_sequence,
                    "observed_at_ms": measured_sequence * 50,
                    "expires_at_ms": measured_sequence * 50 + 400,
                    "observed_this_frame": observed,
                    "association": "new"
                    if sequence == 0
                    else "matched"
                    if observed
                    else "unobserved",
                    "identity_uncertain": False,
                    "candidate_ids": [],
                    "velocity_px_per_second": [0.0, 0.0] if sequence == 2 and number == 2 else None,
                }
            )
        belief = {
            "schema_version": 1,
            "observation": {
                "sequence": sequence + 5,
                "timestamp_ms": now,
                "status": "unknown",
                "confidence": 0.95 if detections else 0.0,
                "detections": detections,
                "hp_ratio": None,
                "mp_ratio": None,
                "map_id": None,
                "dialogue_visible": None,
                "source_id": source_id,
            },
            "actionable": False,
            "reason": "fresh_detection_hypotheses",
            "now_ms": now,
            "epoch": 1,
            "fields": [
                {
                    "name": name,
                    "value": None,
                    "status": "unknown",
                    "confidence": 0.0,
                    "source_id": None,
                    "source_sequence": None,
                    "observed_at_ms": None,
                    "expires_at_ms": None,
                    "observed_this_frame": False,
                }
                for name in (
                    "player_bbox",
                    "hp_ratio",
                    "mp_ratio",
                    "map_id",
                    "dialogue_visible",
                    "inventory",
                    "skills",
                    "buffs",
                )
            ],
            "tracks": tracks,
            "last_accepted_sequence": None,
            "last_accepted_timestamp_ms": None,
        }
        item = manifest["frames"][sequence]
        identity = _frame_identity(manifest, sequence)
        rows.append(
            {
                "schema_version": 1,
                "session_id": manifest["session_id"],
                "tracking_window_id": window_id,
                **{key: value for key, value in identity.items() if key != "rgb_sha256"},
                "source_start_frame": 5,
                "video_clock": None,
                "timebase": manifest["timebase"],
                "frame_sha256": item["sha256"],
                "frame_rgb_sha256": item["rgb_sha256"],
                "source_name": item["source_name"],
                "source_sha256": manifest["source_sha256"],
                "source_frame_sha256": item["source_sha256"],
                "belief": belief,
                "actor_selection": {
                    "schema_version": 1,
                    "status": "selected" if sequence == 0 else "invalidated",
                    "actor_track_id": "track-1-1" if sequence == 0 else None,
                    "reason": "anchor_selected" if sequence == 0 else "selected_actor_missing",
                    "source_id": source_id,
                    "source_sequence": sequence + 5,
                    "timestamp_ms": now,
                    "now_ms": now,
                    "epoch": 1,
                    "selection_id": selection_id,
                    "belief_sha256": _digest(belief),
                    "read_only": True,
                    "actionable": False,
                    "owner_identity_verified": False,
                    "action_execution": "none",
                },
            }
        )
    return rows


def _actor_benchmark(root, manifest, report, rows):
    """Hand-author historical scoring data, including two visible target misses."""
    labels = {
        "schema_version": 1,
        "kind": "recording_actor_labels",
        "session_id": manifest["session_id"],
        "source_sha256": manifest["source_sha256"],
        "manifest_sha256": _digest(manifest),
        "domain": "authored_fixture",
        "reviewer": "independent static archive",
        "subject": "left blue figure",
        "frames": [
            {
                **_frame_identity(manifest, sequence),
                "review": {
                    "visibility": "visible",
                    "actor_bbox": TARGET,
                    "other_actors": [{"actor_id": "red", "bbox": OTHER}],
                    "note": "Both independently drawn figures remain visible.",
                },
            }
            for sequence in range(3)
        ],
    }
    _write(root / "labels.json", labels)
    configuration = {
        "algorithm_version": EVALUATION_VERSION,
        "detector_metadata": report["detector_metadata"],
        "state_config": report["state_config"],
        "actor_selection_analysis": report["actor_selection_analysis"],
        "actor_iou_threshold": 0.5,
    }
    diagnostics = []
    for sequence, row in enumerate(rows):
        selected = sequence == 0
        review = labels["frames"][sequence]["review"]
        diagnostics.append(
            {
                **_frame_identity(manifest, sequence),
                "review_status": "reviewed",
                "review_note": review["note"],
                "reference_visibility": "visible",
                "review_actor_bbox": TARGET,
                "review_other_actors": review["other_actors"],
                "selection": {
                    "status": row["actor_selection"]["status"],
                    "reason": row["actor_selection"]["reason"],
                    "track_id": "track-1-1" if selected else None,
                    "bbox": TARGET if selected else None,
                },
                "reference_match": {
                    "status": "unique" if selected else "none",
                    "actor_id": "target" if selected else None,
                    "matched_actor_ids": ["target"] if selected else [],
                    "references": [
                        {
                            "actor_id": "target",
                            "bbox": TARGET,
                            "iou": 1.0 if selected else None,
                            "meets_threshold": selected,
                        },
                        {
                            "actor_id": "red",
                            "bbox": OTHER,
                            "iou": 0.0 if selected else None,
                            "meets_threshold": False,
                        },
                    ],
                },
                "outcome": "correct_target" if selected else "missed_visible_target",
            }
        )
    interval = {
        "start_sequence": 0,
        "end_sequence": 0,
        "start_source_sequence": 5,
        "end_source_sequence": 5,
        "start_source_timestamp_ms": 250,
        "end_source_timestamp_ms": 250,
        "frames": 1,
    }
    benchmark = {
        "schema_version": 1,
        "kind": "recording_actor_benchmark",
        "algorithm_version": EVALUATION_VERSION,
        "scope": "single_imported_recording_window",
        "declared_domain": "authored_fixture",
        "reviewer": labels["reviewer"],
        "subject": labels["subject"],
        "frames": 3,
        "evaluation_status": "evaluated",
        "actor_iou_threshold": 0.5,
        "coverage": {
            "reviewed": 3,
            "unreviewed": 0,
            "visible": 3,
            "not_visible": 0,
            "uncertain": 0,
        },
        "selection_status_counts": {"waiting": 0, "selected": 1, "invalidated": 2},
        "outcomes": {
            "correct_target": 1,
            "wrong_other_actor": 0,
            "localization_mismatch": 0,
            "ambiguous_reference_match": 0,
            "missed_visible_target": 2,
            "correct_abstention_not_visible": 0,
            "selected_when_not_visible": 0,
            "unreviewed": 0,
            "reference_uncertain": 0,
        },
        "metrics": {
            "visible_target_frames": 3,
            "correct_target_frames": 1,
            "selected_visible_target_frames": 1,
            "target_recall": 1 / 3,
            "visible_selection_coverage": 1 / 3,
            "not_visible_frames": 0,
            "selected_when_not_visible_frames": 0,
            "not_visible_selection_rate": None,
            "reviewed_decidable_frames": 3,
            "selected_decidable_frames": 1,
            "selection_coverage": 1 / 3,
            "correct_abstention_not_visible_frames": 0,
        },
        "continuity": {
            "eligible_adjacent_identity_pairs": 0,
            "reference_identity_changes": 0,
            "longest_correct_target_run_frames": 1,
            "longest_correct_target_interval": interval,
            "correct_target_intervals": [interval],
        },
        "diagnostics": diagnostics,
        "source": {
            "session_id": manifest["session_id"],
            "source_sha256": manifest["source_sha256"],
            "manifest_sha256": _digest(manifest),
            "timebase": manifest["timebase"],
            "video_clock": None,
        },
        "bindings": {
            "manifest_raw_sha256": _sha((root / "source" / "manifest.json").read_bytes()),
            "labels_sha256": _sha((root / "labels.json").read_bytes()),
            "tracking_report_sha256": _sha((root / "replay" / "report.json").read_bytes()),
            "tracks_sha256": report["tracks_sha256"],
            "preview_sha256": report["preview_sha256"],
            "tracking_window_id": report["tracking_window_id"],
            **configuration,
            "configuration_sha256": _digest(configuration),
        },
        # Deliberately authored historical metadata: never performed in this fixture.
        "verification": {
            "verified": True,
            "session_id": manifest["session_id"],
            "tracking_window_id": report["tracking_window_id"],
            "frames_verified": 3,
            "actor_selection_recomputed": True,
            "fixture_only": True,
        },
        "read_only": True,
        "actionable": False,
        "action_execution": "none",
        "owner_identity_verified": False,
        "action_success_evaluated": False,
        "limitations": ["Independently authored archive fixture; no actual model run."],
    }
    _write(root / "score.json", benchmark)
    return benchmark


def _archive(tmp_path, *, benchmark=False):
    workspace = tmp_path / "installed-workspace"
    root = workspace / "recording-results"
    root.mkdir(parents=True)
    inputs = tmp_path / "input-png"
    inputs.mkdir()
    for index in range(8):
        with Image.new("RGB", (96, 64), (14, 19, 28)) as image:
            draw = ImageDraw.Draw(image)
            draw.rectangle((0, 52, 95, 63), fill=(40, 65, 34))
            for box, color in ((TARGET, (40, 130, 225)), (OTHER, (225, 60, 70))):
                left, top, right, bottom = box
                draw.rectangle((left, top, right - 1, bottom - 1), fill=color)
            draw.rectangle((index * 3, 2, index * 3 + 1, 4), fill=(240, 220, 100))
            image.save(inputs / f"{index:04d}.png")
    source = root / "source"
    import_recording(
        inputs,
        source,
        source_uri="urn:self:independent-static-result-viewer",
        permission="self_authored",
        license="CC0",
        fps=20,
        start_frame=5,
        max_frames=3,
    )
    manifest = _read(source / "manifest.json")
    source_identity = _source_identity(manifest)
    config = StateConfig().to_dict()
    actor_spec = {
        "schema_version": 1,
        "kind": "recording_actor_selection",
        "source": source_identity,
        "anchor": {
            "schema_version": 1,
            "source_sequence": 5,
            "timestamp_ms": 0,
            "rgb_sha256": manifest["frames"][0]["rgb_sha256"],
            "bbox": [float(value) for value in TARGET],
            "reviewer": "independent static archive",
            "subject": "left blue figure",
        },
        "config": ActorSelectionConfig().to_dict(),
    }
    metadata = {
        "implementation": "authored.StaticArchive",
        "scope": "unspecified_custom_detector",
        "method": "manual_static_archive",
        "model_sha256": None,
        "model_identity_bound": False,
        "observation_adapter": "DetectorOnlyPerception.observe",
        "max_detections": config["max_detections"],
    }
    window_id = _digest(
        {
            "recording_manifest": manifest,
            "state_config": config,
            "detector_metadata": metadata,
            "retain_detection_hypotheses": True,
            "actor_selection": {
                "algorithm_version": ACTOR_VERSION,
                "specification": actor_spec,
                "retain_multiple_player_hypotheses": True,
            },
        }
    )
    selection_id = _digest(
        {
            "algorithm_version": ACTOR_VERSION,
            "anchor": actor_spec["anchor"],
            "config": actor_spec["config"],
            "state_config": config,
        }
    )
    rows = _trace(manifest, window_id, selection_id)
    replay = root / "replay"
    replay.mkdir()
    (replay / "tracks.jsonl").write_bytes(
        b"".join((canonical_json(row) + "\n").encode("utf-8") for row in rows)
    )
    rendered = []
    for index, item in enumerate(manifest["frames"]):
        canvas = Image.new("RGB", (720, 656), (12, 20, 30))
        with Image.open(source / item["file"]) as image:
            with image.resize((576, 384), Image.Resampling.NEAREST) as enlarged:
                canvas.paste(enlarged, (12, 12))
        draw = ImageDraw.Draw(canvas)
        draw.text((12, 420), f"Authored saved artifact {index}: no inference run", fill="white")
        if index == 0:
            draw.rectangle((84, 144, 156, 288), outline=(255, 230, 40), width=3)
        rendered.append(canvas)
    try:
        rendered[0].save(
            replay / "preview.gif",
            save_all=True,
            append_images=rendered[1:],
            duration=50,
            loop=0,
            disposal=2,
            optimize=False,
        )
    finally:
        for image in rendered:
            image.close()
    mapping = []
    with Image.open(replay / "preview.gif") as preview:
        for index in range(3):
            preview.seek(index)
            with preview.convert("RGB") as rgb:
                pixel_hash = _sha(rgb.tobytes())
            identity = _frame_identity(manifest, index)
            mapping.append(
                {
                    **{key: value for key, value in identity.items() if key != "rgb_sha256"},
                    "frame_rgb_sha256": identity["rgb_sha256"],
                    "rendered_rgb_sha256": pixel_hash,
                    "duration_ms": 50,
                }
            )
    files = {name: _sha((replay / name).read_bytes()) for name in ("tracks.jsonl", "preview.gif")}
    report = {
        "schema_version": 1,
        "kind": "recording_tracking_replay",
        "mode": "read_only",
        "scope": "single_imported_recording_window",
        "perception_mode": "detector_only",
        "session_id": manifest["session_id"],
        "source_sha256": manifest["source_sha256"],
        "source": source_identity,
        "tracking_window_id": window_id,
        "identity_scope": "window_local_only",
        "state_config": config,
        "detector_metadata": metadata,
        "retain_detection_hypotheses": True,
        "model_identity_bound": False,
        "frames_processed": 3,
        "frames_with_detections": 2,
        "frames_with_tracks": 3,
        "status_counts": {"unknown": 3},
        "detections_by_class": {"player": 3},
        "association_counts": {"new": 2, "unobserved": 3, "matched": 1},
        "preview_frames": 3,
        "preview": {
            "requested_stride": 1,
            "max_frames": 3,
            "effective_stride": 1,
            "sequences": [0, 1, 2],
            "mapping": mapping,
            "width": 720,
            "height": 656,
            "timing": "source_intervals_centisecond_quantized_capped_10_to_655350_ms",
            "renderer": "recording_selected_actor_overlay_v1",
            "pillow_version": pillow_version,
        },
        "tracks_sha256": files["tracks.jsonl"],
        "preview_sha256": files["preview.gif"],
        "files": files,
        "action_execution": "none",
        "accuracy_metrics_available": False,
        "effect_success_rate": None,
        "timing_accuracy": "nominal_fps_only",
        "limitations": ["Independently authored archive fixture; no inference performed."],
        "retain_multiple_player_hypotheses": True,
        "actor_selection_analysis": {
            "schema_version": 1,
            "algorithm_version": ACTOR_VERSION,
            "specification": actor_spec,
            "frames_processed": 3,
            "status_counts": {"selected": 1, "invalidated": 2},
            "reason_counts": {"anchor_selected": 1, "selected_actor_missing": 2},
            "identity_scope": "explicit_anchor_then_uninterrupted_geometric_track",
            "owner_identity_verified": False,
            "actionable": False,
        },
    }
    _write(replay / "report.json", report)
    benchmark_report = _actor_benchmark(root, manifest, report, rows) if benchmark else None
    catalog = {
        "schema_version": 1,
        "kind": "recording_result_catalog",
        "entries": [
            {
                "title": TITLE,
                "recording": "source",
                "replay": "replay",
                "benchmarks": [{"report": "score.json", "labels": "labels.json"}]
                if benchmark
                else [],
            }
        ],
    }
    _write(root / "index.json", catalog)
    return {
        "workspace": workspace,
        "root": root,
        "manifest": manifest,
        "report": report,
        "rows": rows,
        "catalog": catalog,
        "benchmark": benchmark_report,
    }


@pytest.fixture
def archive(tmp_path):
    return _archive(tmp_path)


@pytest.fixture
def scored_archive(tmp_path):
    return _archive(tmp_path, benchmark=True)


def _ready(service):
    catalog = service.catalog()
    assert catalog["ready"], catalog["error"]
    assert catalog["configured"]
    assert catalog["inference_performed"] is False
    assert len(catalog["results"]) == 1
    return catalog["results"][0]["id"]


def _snapshot(root):
    return {
        str(path.relative_to(root)): _sha(path.read_bytes())
        for path in root.rglob("*")
        if path.is_file()
    }


def _catalog_with_entries(archive, count):
    catalog = deepcopy(archive["catalog"])
    template = catalog["entries"][0]
    catalog["entries"] = [
        {**deepcopy(template), "title": f"{TITLE} {index + 1:02d}"} for index in range(count)
    ]
    _write(archive["root"] / "index.json", catalog)
    return catalog


def test_saved_trace_is_viewed_without_inference_or_writes(scored_archive, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Opening saved results must not run inference or scoring")

    monkeypatch.setattr("maple_vision.onnx_detector.OnnxDetector.__init__", forbidden)
    monkeypatch.setattr("maple_vision.state_estimation.TemporalStateEstimator.update", forbidden)
    monkeypatch.setattr("maple_vision.recording_tracking.track_recording", forbidden)
    monkeypatch.setattr("maple_vision.recording_tracking.verify_recording_tracking", forbidden)
    monkeypatch.setattr(
        "maple_vision.recording_actor_evaluation.verify_recording_tracking", forbidden
    )
    monkeypatch.setattr(
        "maple_vision.recording_actor_evaluation.benchmark_actor_recording", forbidden
    )
    root = scored_archive["root"]
    before = _snapshot(root)
    service = RecordingResults(root)
    identity = _ready(service)
    detail = service.detail(identity)
    assert detail["tracking_report"] == scored_archive["report"]
    assert detail["source"]["source_start_frame"] == 5
    assert detail["checks"]["inference_performed"] is False
    assert detail["checks"]["metrics_recomputed"] is False
    benchmark = detail["benchmarks"][0]
    assert "diagnostics" not in benchmark["report"]
    assert benchmark["report"]["verification"]["verified"] is True
    assert benchmark["checks"]["saved_verification_is_current_verification"] is False
    assert benchmark["checks"]["inference_performed"] is False
    assert benchmark["checks"]["metrics_recomputed"] is False
    assert benchmark["report"]["metrics"]["target_recall"] == 1 / 3
    assert benchmark["report"]["metrics"]["not_visible_selection_rate"] is None
    frame = service.frame(identity, 1)
    assert frame["tracking"] == scored_archive["rows"][1]
    assert frame["tracking"]["source_sequence"] == 6
    assert frame["tracking"]["timestamp_ms"] == 50
    assert frame["tracking"]["source_timestamp_ms"] == 300
    assert frame["tracking"]["belief"]["observation"]["status"] == "unknown"
    assert frame["tracking"]["actor_selection"]["status"] == "invalidated"
    assert frame["benchmarks"][0]["diagnostic"]["outcome"] == "missed_visible_target"
    assert frame["benchmarks"][0]["reference"]["actor_bbox"] == TARGET
    assert {"no_detections", "target_unavailable", "missed_visible_target"} <= set(frame["issues"])
    with Image.open(io.BytesIO(service.image(identity, 1))) as image:
        assert image.size == (96, 64)
        assert (
            _sha(image.convert("RGB").tobytes())
            == scored_archive["manifest"]["frames"][1]["rgb_sha256"]
        )
    assert service.preview(identity) == (root / "replay" / "preview.gif").read_bytes()
    assert service.reload()["ready"]
    assert _snapshot(root) == before


def test_result_return_values_cannot_mutate_the_registered_snapshot(archive):
    service = RecordingResults(archive["root"])
    identity = _ready(service)
    service.catalog()["results"][0]["title"] = "changed"
    service.detail(identity)["tracking_report"]["source"]["source_start_frame"] = 999
    service.frame(identity, 0)["tracking"]["belief"]["tracks"][0]["bbox"][0] = 90
    assert service.catalog()["results"][0]["title"] == TITLE
    assert service.detail(identity)["source"]["source_start_frame"] == 5
    assert service.frame(identity, 0)["tracking"]["belief"]["tracks"][0]["bbox"] == TARGET


def test_normal_workbench_startup_opens_fixed_workspace_catalog(scored_archive):
    before = _snapshot(scored_archive["root"])
    with TestClient(create_app(scored_archive["workspace"]), base_url=ORIGIN) as http:
        response = http.get("/api/recording-results")
        assert response.status_code == 200, response.text
        catalog = response.json()
        assert catalog["ready"], catalog["error"]
        identity = catalog["results"][0]["id"]
        prefix = f"/api/recording-results/{identity}"
        detail = http.get(prefix)
        assert detail.status_code == 200, detail.text
        assert detail.json()["checks"]["inference_performed"] is False
        frame = http.get(prefix + "/frames/2")
        assert frame.status_code == 200, frame.text
        assert frame.json()["tracking"]["source_sequence"] == 7
        assert frame.json()["benchmarks"][0]["diagnostic"]["outcome"] == "missed_visible_target"
        picture = http.get(prefix + "/frames/2/image")
        assert picture.status_code == 200, picture.text
        assert picture.headers["content-type"].startswith("image/png")
        assert picture.content.startswith(b"\x89PNG")
        preview = http.get(prefix + "/preview")
        assert preview.status_code == 200
        assert preview.headers["content-type"].startswith("image/gif")
        assert preview.content == (scored_archive["root"] / "replay" / "preview.gif").read_bytes()
        assert http.post("/api/recording-results/reload", json={}).json()["ready"]
        assert http.get("/api/content").status_code == 200
    assert _snapshot(scored_archive["root"]) == before


@pytest.mark.parametrize("count", [18, 32])
def test_multiple_saved_results_are_reachable_and_read_only(scored_archive, count):
    expected = _catalog_with_entries(scored_archive, count)
    before = _snapshot(scored_archive["root"])
    with TestClient(create_app(scored_archive["workspace"]), base_url=ORIGIN) as http:
        catalog = http.get("/api/recording-results").json()
        assert catalog["ready"], catalog["error"]
        assert len(catalog["results"]) == count
        assert len({item["id"] for item in catalog["results"]}) == count
        assert [item["title"] for item in catalog["results"]] == [
            item["title"] for item in expected["entries"]
        ]
        for item in catalog["results"]:
            prefix = f"/api/recording-results/{item['id']}"
            detail = http.get(prefix)
            assert detail.status_code == 200, detail.text
            assert detail.json()["title"] == item["title"]
            assert detail.json()["checks"]["inference_performed"] is False
            assert detail.json()["checks"]["metrics_recomputed"] is False
            frame = http.get(prefix + "/frames/2")
            assert frame.status_code == 200, frame.text
            assert frame.json()["tracking"]["source_sequence"] == 7
            assert frame.json()["benchmarks"][0]["diagnostic"]["outcome"] == "missed_visible_target"
        for item in (catalog["results"][0], catalog["results"][-1]):
            prefix = f"/api/recording-results/{item['id']}"
            picture = http.get(prefix + "/frames/2/image")
            assert picture.status_code == 200, picture.text
            assert (
                picture.content
                == (scored_archive["root"] / "source/frames/000002.png").read_bytes()
            )
            preview = http.get(prefix + "/preview")
            assert preview.status_code == 200, preview.text
            assert preview.content == (scored_archive["root"] / "replay/preview.gif").read_bytes()
        assert http.post("/api/recording-results/reload", json={}).json() == catalog
    assert _snapshot(scored_archive["root"]) == before


def test_thirty_three_results_are_rejected_and_clear_the_previous_catalog(archive):
    _catalog_with_entries(archive, 32)
    service = RecordingResults(archive["root"])
    assert service.catalog()["ready"]
    assert len(service.catalog()["results"]) == 32
    _catalog_with_entries(archive, 33)
    rejected = service.reload()
    assert rejected["configured"]
    assert rejected["ready"] is False
    assert rejected["results"] == []
    assert "entry count" in rejected["error"]


def test_multiple_results_still_enforce_the_cumulative_byte_budget(scored_archive, monkeypatch):
    _catalog_with_entries(scored_archive, 18)
    root = scored_archive["root"]
    before = _snapshot(root)
    entry_bytes = sum(
        (root / path).stat().st_size
        for path in (
            "replay/report.json",
            "replay/tracks.jsonl",
            "replay/preview.gif",
            "score.json",
            "labels.json",
        )
    )
    with TestClient(create_app(scored_archive["workspace"]), base_url=ORIGIN) as http:
        assert http.get("/api/recording-results").json()["ready"]
        # All files fit individually; the eighteenth entry crosses the combined
        # budget. A small limit exercises the guard without a large allocation.
        monkeypatch.setattr(
            "maple_vision.recording_result_viewer.MAX_DISPLAY_BYTES", 17 * entry_bytes
        )
        rejected = http.post("/api/recording-results/reload", json={}).json()
        assert rejected["ready"] is False
        assert rejected["results"] == []
        assert "budget" in rejected["error"]
        assert http.get("/api/content").status_code == 200
    assert _snapshot(root) == before


def test_missing_catalog_does_not_scan_sibling_directories_or_stop_workbench(tmp_path):
    workspace = tmp_path / "workspace"
    (tmp_path / "index.json").write_text('{"kind":"unrelated"}', encoding="utf-8")
    with TestClient(create_app(workspace), base_url=ORIGIN) as http:
        response = http.get("/api/recording-results")
        assert response.status_code == 200, response.text
        assert response.json()["configured"] is False
        assert response.json()["ready"] is False
        assert response.json()["results"] == []
        assert response.json()["error"] is None
        assert http.get("/api/content").status_code == 200


@pytest.mark.parametrize("payload", [{"path": "/tmp"}, {"root": ".."}, {"entries": []}])
def test_reload_http_never_accepts_paths_or_catalog_documents(archive, payload):
    with TestClient(create_app(archive["workspace"]), base_url=ORIGIN) as http:
        response = http.post("/api/recording-results/reload", json=payload)
        assert response.status_code == 422, response.text
        assert http.get("/api/recording-results").json()["ready"]


@pytest.mark.parametrize("path", ["-1", "3", "9999", "not-an-integer"])
def test_frame_http_rejects_out_of_range_or_noninteger_ids(archive, path):
    with TestClient(create_app(archive["workspace"]), base_url=ORIGIN) as http:
        catalog = http.get("/api/recording-results").json()
        identity = catalog["results"][0]["id"]
        for suffix in ("", "/image"):
            response = http.get(f"/api/recording-results/{identity}/frames/{path}{suffix}")
            assert response.status_code in {404, 422}, response.text
        assert http.get("/api/recording-results/" + "0" * 64).status_code == 404


@pytest.mark.parametrize(
    "value",
    [
        "../source",
        "/tmp",
        "C:/source",
        "source/../source",
        "source\\frames",
        "./source",
        "source/",
        "",
    ],
)
def test_catalog_rejects_noncanonical_and_escaping_paths(archive, value):
    catalog = deepcopy(archive["catalog"])
    catalog["entries"][0]["recording"] = value
    _write(archive["root"] / "index.json", catalog)
    result = RecordingResults(archive["root"]).catalog()
    assert result["configured"]
    assert not result["ready"]
    assert result["results"] == []
    assert result["error"]


@pytest.mark.parametrize(
    "variant",
    [
        "top-extra",
        "entry-extra",
        "boolean-schema",
        "wrong-kind",
        "empty-entries",
        "duplicate-entry",
    ],
)
def test_catalog_strict_fields_and_entry_inventory(archive, variant):
    catalog = deepcopy(archive["catalog"])
    if variant == "top-extra":
        catalog["path"] = "/tmp"
    elif variant == "entry-extra":
        catalog["entries"][0]["model"] = "unused.onnx"
    elif variant == "boolean-schema":
        catalog["schema_version"] = True
    elif variant == "wrong-kind":
        catalog["kind"] = "recording_tracking_replay"
    elif variant == "empty-entries":
        catalog["entries"] = []
    else:
        catalog["entries"].append(deepcopy(catalog["entries"][0]))
    _write(archive["root"] / "index.json", catalog)
    result = RecordingResults(archive["root"]).catalog()
    assert not result["ready"]
    assert result["results"] == []
    assert result["error"]


@pytest.mark.parametrize(
    "relative", ["index.json", "source", "source/frames/000000.png", "replay/preview.gif"]
)
def test_catalog_rejects_symlinks_in_each_input_tree(archive, tmp_path, relative):
    path = archive["root"] / relative
    target = tmp_path / "outside-input"
    path.rename(target)
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as exc:
        pytest.skip(f"symbolic links unavailable: {exc}")
    result = RecordingResults(archive["root"]).catalog()
    assert not result["ready"]
    assert result["results"] == []
    assert result["error"]


def test_catalog_root_cannot_be_a_symlink(archive):
    root = archive["root"]
    moved = root.with_name("elsewhere")
    root.rename(moved)
    try:
        root.symlink_to(moved, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symbolic links unavailable: {exc}")
    result = RecordingResults(root).catalog()
    assert not result["ready"]
    assert result["error"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("session_id", "f" * 64),
        ("source_sha256", "f" * 64),
        ("tracking_window_id", "f" * 64),
        ("frames_processed", 2),
        ("tracks_sha256", "f" * 64),
        ("preview_sha256", "f" * 64),
    ],
)
def test_saved_report_requires_source_window_counts_and_file_bindings(archive, field, value):
    report = deepcopy(archive["report"])
    report[field] = value
    _write(archive["root"] / "replay" / "report.json", report)
    result = RecordingResults(archive["root"]).catalog()
    assert not result["ready"]
    assert result["error"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("source_sequence", 99),
        ("frame_rgb_sha256", "e" * 64),
        ("timestamp_ms", 123),
        ("source_timestamp_ms", 50),
    ],
)
def test_rehashed_trace_still_requires_exact_source_frame_identity(archive, field, value):
    rows = deepcopy(archive["rows"])
    rows[1][field] = value
    replay = archive["root"] / "replay"
    raw = b"".join((canonical_json(row) + "\n").encode("utf-8") for row in rows)
    (replay / "tracks.jsonl").write_bytes(raw)
    report = deepcopy(archive["report"])
    report["tracks_sha256"] = _sha(raw)
    report["files"]["tracks.jsonl"] = _sha(raw)
    _write(replay / "report.json", report)
    result = RecordingResults(archive["root"]).catalog()
    assert not result["ready"]
    assert result["error"]


def test_rehashed_preview_must_match_saved_rendered_pixels(archive):
    replay = archive["root"] / "replay"
    frames = []
    with Image.open(replay / "preview.gif") as preview:
        for sequence in range(3):
            preview.seek(sequence)
            image = preview.convert("RGB")
            image.putpixel((0, 0), (255, 0, 255))
            frames.append(image)
    try:
        frames[0].save(
            replay / "preview.gif",
            save_all=True,
            append_images=frames[1:],
            duration=50,
            loop=0,
            disposal=2,
            optimize=False,
        )
    finally:
        for image in frames:
            image.close()
    report = deepcopy(archive["report"])
    digest = _sha((replay / "preview.gif").read_bytes())
    report["preview_sha256"] = digest
    report["files"]["preview.gif"] = digest
    _write(replay / "report.json", report)
    result = RecordingResults(archive["root"]).catalog()
    assert not result["ready"]
    assert result["error"]


def test_changed_input_pixel_is_rejected_after_snapshot_registration(archive):
    service = RecordingResults(archive["root"])
    identity = _ready(service)
    image_path = archive["root"] / "source" / archive["manifest"]["frames"][1]["file"]
    with Image.open(image_path) as original:
        image = original.convert("RGB")
    with image:
        image.putpixel((0, 0), (255, 255, 255))
        image.save(image_path)
    with pytest.raises(ValueError):
        service.image(identity, 1)
    result = service.reload()
    assert not result["ready"]
    assert result["results"] == []


def test_changed_preview_is_rejected_after_snapshot_registration(archive):
    service = RecordingResults(archive["root"])
    identity = _ready(service)
    path = archive["root"] / "replay" / "preview.gif"
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(ValueError):
        service.preview(identity)


def test_invalid_reload_clears_old_results_and_preserves_other_workbench_pages(archive):
    with TestClient(create_app(archive["workspace"]), base_url=ORIGIN) as http:
        catalog = http.get("/api/recording-results").json()
        identity = catalog["results"][0]["id"]
        report = deepcopy(archive["report"])
        report["source"]["source_start_frame"] = 0
        _write(archive["root"] / "replay" / "report.json", report)
        # Until explicit reload the JSON views are the previously checked snapshot.
        assert (
            http.get(f"/api/recording-results/{identity}").json()["source"]["source_start_frame"]
            == 5
        )
        response = http.post("/api/recording-results/reload", json={})
        assert response.status_code == 200, response.text
        assert not response.json()["ready"]
        assert response.json()["results"] == []
        assert response.json()["error"]
        assert http.get(f"/api/recording-results/{identity}").status_code == 404
        assert http.get("/api/content").status_code == 200


def test_overlapping_reload_cannot_restore_an_older_snapshot_after_failure(archive, monkeypatch):
    service = RecordingResults(archive["root"])
    identity = _ready(service)
    loaded, release, later_started, later_finished = (threading.Event() for _ in range(4))
    original_load = service._load

    def paused_load(entry):
        result = original_load(entry)
        if not loaded.is_set():
            loaded.set()
            assert release.wait(5), "earlier reload was never released"
        return result

    def later_reload():
        later_started.set()
        try:
            return service.reload()
        finally:
            later_finished.set()

    monkeypatch.setattr(service, "_load", paused_load)
    with ThreadPoolExecutor(max_workers=2) as workers:
        earlier = workers.submit(service.reload)
        try:
            assert loaded.wait(5), "earlier reload did not read its valid snapshot"
            report = deepcopy(archive["report"])
            report["frames_processed"] = 99
            _write(archive["root"] / "replay" / "report.json", report)
            later = workers.submit(later_reload)
            assert later_started.wait(5)
            # Reloads publish in a serial order: the later request cannot finish
            # while the earlier checked snapshot is still waiting to publish.
            assert not later_finished.wait(0.1)
        finally:
            release.set()
        assert earlier.result(timeout=5)["ready"]
        invalid = later.result(timeout=5)
    assert not invalid["ready"]
    assert invalid["results"] == []
    assert "frames_processed" in invalid["error"]
    assert service.catalog() == invalid
    with pytest.raises(KeyError):
        service.detail(identity)


def test_oversized_gif_header_does_not_stop_other_workbench_pages(archive):
    replay = archive["root"] / "replay"
    raw = bytearray((replay / "preview.gif").read_bytes())
    # GIF logical-screen dimensions trigger Pillow's bomb guard before the
    # viewer can enforce its smaller decoded-pixel budget. No large allocation.
    raw[6:10] = b"\xff\xff\xff\xff"
    (replay / "preview.gif").write_bytes(raw)
    report = deepcopy(archive["report"])
    report["preview"].update(width=65535, height=65535)
    report["preview_sha256"] = report["files"]["preview.gif"] = _sha(raw)
    _write(replay / "report.json", report)
    before = _snapshot(archive["root"])
    with TestClient(create_app(archive["workspace"]), base_url=ORIGIN) as http:
        response = http.get("/api/recording-results")
        assert response.status_code == 200, response.text
        assert not response.json()["ready"]
        assert response.json()["results"] == []
        assert "exceeds limit" in response.json()["error"]
        assert http.get("/api/content").status_code == 200
    assert _snapshot(archive["root"]) == before


@pytest.mark.parametrize(
    "field",
    [
        "labels_sha256",
        "manifest_raw_sha256",
        "tracking_report_sha256",
        "tracks_sha256",
        "preview_sha256",
        "tracking_window_id",
    ],
)
def test_actor_benchmark_requires_its_exact_historical_input_bindings(scored_archive, field):
    report = deepcopy(scored_archive["benchmark"])
    report["bindings"][field] = "a" * 64
    _write(scored_archive["root"] / "score.json", report)
    result = RecordingResults(scored_archive["root"]).catalog()
    assert not result["ready"]
    assert result["error"]


@pytest.mark.parametrize(
    "variant",
    [
        "wrong-source",
        "wrong-verification-window",
        "wrong-verification-count",
        "wrong-diagnostic-pixels",
        "wrong-diagnostic-sequence",
        "extra-catalog-field",
        "incomplete-projection-paths",
    ],
)
def test_saved_benchmark_identity_inventory_and_catalog_are_checked(scored_archive, variant):
    root = scored_archive["root"]
    report = deepcopy(scored_archive["benchmark"])
    catalog = deepcopy(scored_archive["catalog"])
    if variant == "wrong-source":
        report["source"]["session_id"] = "a" * 64
    elif variant == "wrong-verification-window":
        report["verification"]["tracking_window_id"] = "b" * 64
    elif variant == "wrong-verification-count":
        report["verification"]["frames_verified"] = 1
    elif variant == "wrong-diagnostic-pixels":
        report["diagnostics"][1]["rgb_sha256"] = "c" * 64
    elif variant == "wrong-diagnostic-sequence":
        report["diagnostics"][1]["source_sequence"] = 5
    elif variant == "extra-catalog-field":
        catalog["entries"][0]["benchmarks"][0]["model"] = "unused.onnx"
    else:
        catalog["entries"][0]["benchmarks"][0]["collection"] = "collection"
    _write(root / "score.json", report)
    _write(root / "index.json", catalog)
    result = RecordingResults(root).catalog()
    assert not result["ready"]
    assert result["error"]


def test_label_bytes_cannot_change_under_the_saved_benchmark(scored_archive):
    root = scored_archive["root"]
    labels = _read(root / "labels.json")
    labels["frames"][1]["review"]["actor_bbox"] = OTHER
    _write(root / "labels.json", labels)
    result = RecordingResults(root).catalog()
    assert not result["ready"]
    assert result["error"]


@pytest.mark.parametrize(
    "variant", ["configuration-hash", "missing-actor-spec", "algorithm-version"]
)
def test_actor_benchmark_configuration_receipt_must_be_complete(scored_archive, variant):
    report = deepcopy(scored_archive["benchmark"])
    if variant == "configuration-hash":
        report["bindings"]["configuration_sha256"] = "d" * 64
    elif variant == "missing-actor-spec":
        del report["bindings"]["actor_selection_analysis"]
    else:
        report["algorithm_version"] = "different-evaluation-version"
    _write(scored_archive["root"] / "score.json", report)
    result = RecordingResults(scored_archive["root"]).catalog()
    assert not result["ready"]
    assert result["error"]


def test_malformed_catalog_does_not_stop_normal_workbench_startup(archive):
    (archive["root"] / "index.json").write_bytes(b'{"schema_version":1,"entries":[')
    with TestClient(create_app(archive["workspace"]), base_url=ORIGIN) as http:
        response = http.get("/api/recording-results")
        assert response.status_code == 200, response.text
        assert response.json()["configured"]
        assert not response.json()["ready"]
        assert response.json()["results"] == []
        assert response.json()["error"]
        assert http.get("/api/content").status_code == 200
