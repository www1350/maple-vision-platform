"""Independent pixel fixtures exercise the saved-observation integration boundary."""

import hashlib
import json

import numpy as np
import pytest
from PIL import Image

import maple_vision.recording_actor_continuity as continuity_module
from maple_vision.catalog import canonical_json
from maple_vision.cli import main
from maple_vision.contracts import Detection
from maple_vision.recording_actor_continuity import (
    analyze_recording_actor_continuity,
    benchmark_recording_actor_continuity,
    verify_recording_actor_continuity,
)
from maple_vision.recording_actor_evaluation import create_actor_label_template
from maple_vision.recording_tracking import build_recording_actor_selection, track_recording
from maple_vision.recordings import import_recording

BODY = (16, 20, 32, 44)


class PixelBodyDetector:
    """Find an authored red body; the corner pixel encodes fixture confidence only."""

    def __init__(self):
        self.calls = 0
        self.enabled = True

    def detect(self, frame):
        if not self.enabled:
            raise AssertionError("continuity replay must not call a detector")
        self.calls += 1
        rgb = np.frombuffer(frame.pixels, dtype=np.uint8).reshape(frame.height, frame.width, 3)
        mask = (rgb[:, :, 0] > 200) & (rgb[:, :, 1] < 100)
        ys, xs = np.where(mask)
        confidence = 0.6 if rgb[0, 0, 0] else 0.95
        return (
            Detection(
                "player",
                (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1),
                confidence,
            ),
        )


def _write(path, value):
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")


@pytest.fixture
def saved(tmp_path):
    images = tmp_path / "pixels"
    images.mkdir()
    for index in range(10):
        pixels = np.zeros((64, 80, 3), dtype=np.uint8)
        pixels[20:44, 16:32] = (220, 40, 20)
        pixels[20:44:2, 16:32] = (250, 70, 50)
        if index in {1, 5, 6}:
            pixels[0, 0] = (255, 255, 255)
        Image.fromarray(pixels).save(images / f"{index:03d}.png")
    recording, replay = tmp_path / "recording", tmp_path / "tracking"
    import_recording(
        images,
        recording,
        source_uri="urn:authored:continuity-integration",
        permission="self_authored",
        license="CC0",
        fps=30,
        max_frames=10,
    )
    specification = build_recording_actor_selection(
        recording,
        source_sequence=0,
        bbox=BODY,
        reviewer="authored fixture",
        subject="red striped figure",
        initialization={
            "mode": "fresh_current_observation",
            "algorithm_version": "manual-anchor-fresh-state-v1",
        },
    )
    detector = PixelBodyDetector()
    track_recording(recording, replay, detector, actor_selection=specification)
    assert detector.calls == 10
    detector.enabled = False
    labels = tmp_path / "identity.json"
    reference = create_actor_label_template(recording, labels)
    reference.update(
        domain="authored_fixture", reviewer="independent fixture author", subject="red"
    )
    for index, frame in enumerate(reference["frames"]):
        frame["review"] = {
            "visibility": "uncertain" if index == 9 else "visible",
            "actor_bbox": None if index == 9 else list(BODY),
            "other_actors": [],
            "note": "Authored engineering case, not real-domain evidence",
        }
    _write(labels, reference)
    return recording, replay, labels, detector


def test_saved_observations_recompute_old_chain_and_new_candidate_without_models(saved, tmp_path):
    recording, replay, _, detector = saved
    original = {path: path.read_bytes() for path in replay.iterdir() if path.is_file()}
    output = tmp_path / "continuity.json"
    result = analyze_recording_actor_continuity(recording, replay, output)
    assert result["status_counts"] == {"selected": 5, "suspended": 5}
    assert result["verification_scope"]["historical_beliefs_recomputed"] == 10
    assert result["verification_scope"]["historical_selections_recomputed"] == 10
    assert result["verification_scope"]["new_model_calls"] == 0
    assert result["verification_scope"]["detector_reinference"] is False
    assert result["ready_for_user_acceptance"] is False
    assert all(
        row["selection"]["actor_track_id"] is None
        for row in result["frames"]
        if row["selection"]["status"] == "suspended"
    )
    assert verify_recording_actor_continuity(recording, replay, output) == result
    assert detector.calls == 10
    assert all(path.read_bytes() == raw for path, raw in original.items())


def test_benchmark_keeps_pause_confirmation_and_uncertain_frames(saved, tmp_path):
    recording, replay, labels, _ = saved
    prediction = tmp_path / "continuity.json"
    analyze_recording_actor_continuity(recording, replay, prediction)
    benchmark = benchmark_recording_actor_continuity(
        recording, replay, prediction, labels, tmp_path / "benchmark.json"
    )
    full = benchmark["sections"]["all_frames"]
    post = benchmark["sections"]["strict_post_anchor"]
    assert full["coverage"] == {"frames": 10, "reviewed": 10, "uncertain": 1, "visible": 9}
    assert full["metrics"]["correct_target_frames"] == 4
    assert full["outcomes"]["missed_visible_target"] == 5
    assert full["selected_reference_visibility"]["uncertain"] == 1
    assert post["metrics"]["visible_target_frames"] == 8
    assert post["metrics"]["correct_target_frames"] == 3
    assert benchmark["longest_contiguous_correct_frames"] == 2
    assert benchmark["model_promoted"] is False


def test_reference_changes_do_not_enter_predictions(saved, tmp_path):
    recording, replay, labels, _ = saved
    prediction = tmp_path / "continuity.json"
    original = analyze_recording_actor_continuity(recording, replay, prediction)
    reference = json.loads(labels.read_text())
    for frame in reference["frames"]:
        frame["review"] = {
            "visibility": "visible",
            "actor_bbox": [50, 20, 66, 44],
            "other_actors": [{"actor_id": "other", "bbox": list(BODY)}],
            "note": "Intentionally different independent reference for isolation check",
        }
    _write(labels, reference)
    benchmark = benchmark_recording_actor_continuity(
        recording, replay, prediction, labels, tmp_path / "changed-reference.json"
    )
    assert benchmark["sections"]["all_frames"]["outcomes"]["wrong_other_actor"] == 5
    assert verify_recording_actor_continuity(recording, replay, prediction) == original


def test_output_tampering_is_detected_by_full_recomputation(saved, tmp_path):
    recording, replay, _, _ = saved
    output = tmp_path / "continuity.json"
    result = analyze_recording_actor_continuity(recording, replay, output)
    result["frames"][0]["selected_bbox"][0] += 1
    _write(output, result)
    with pytest.raises(ValueError, match="complete recomputed continuity report"):
        verify_recording_actor_continuity(recording, replay, output)


def test_prediction_changed_during_reference_scoring_is_not_published(saved, tmp_path, monkeypatch):
    recording, replay, labels, _ = saved
    prediction = tmp_path / "continuity.json"
    analyze_recording_actor_continuity(recording, replay, prediction)
    parse_labels = continuity_module._labels

    def changed_during_label_read(raw, manifest):
        value = json.loads(prediction.read_text())
        value["model_promoted"] = True
        _write(prediction, value)
        return parse_labels(raw, manifest)

    monkeypatch.setattr(continuity_module, "_labels", changed_during_label_read)
    output = tmp_path / "not-published.json"
    with pytest.raises(ValueError, match="prediction unchanged during evaluation"):
        benchmark_recording_actor_continuity(recording, replay, prediction, labels, output)
    assert not output.exists()


def test_saved_state_tampering_rejected_even_when_file_hash_is_updated(saved, tmp_path):
    recording, replay, _, _ = saved
    rows_path = replay / "tracks.jsonl"
    rows = [json.loads(line) for line in rows_path.read_text().splitlines()]
    rows[4]["belief"]["tracks"][0]["velocity_px_per_second"] = [1.0, 0.0]
    raw = b"".join((canonical_json(row) + "\n").encode() for row in rows)
    rows_path.write_bytes(raw)
    report_path = replay / "report.json"
    report = json.loads(report_path.read_text())
    report["tracks_sha256"] = hashlib.sha256(raw).hexdigest()
    report["files"]["tracks.jsonl"] = report["tracks_sha256"]
    _write(report_path, report)
    with pytest.raises(ValueError, match="evidence differs|recomputed historical belief"):
        analyze_recording_actor_continuity(recording, replay, tmp_path / "candidate.json")


def test_changed_pixels_and_input_aliases_are_rejected(saved, tmp_path):
    recording, replay, _, _ = saved
    with pytest.raises(ValueError, match="outside input"):
        analyze_recording_actor_continuity(recording, replay, replay / "new.json")
    manifest = json.loads((recording / "manifest.json").read_text())
    # Locate the PNG through the manifest rather than relying on an incidental name.
    frame_path = recording / manifest["frames"][2]["file"]
    image = Image.open(frame_path).convert("RGB")
    image.putpixel((17, 21), (0, 255, 0))
    image.save(frame_path)
    with pytest.raises(ValueError):
        analyze_recording_actor_continuity(recording, replay, tmp_path / "changed.json")


def test_cli_developer_entry_round_trip(saved, tmp_path, capsys):
    recording, replay, labels, _ = saved
    output = tmp_path / "cli-continuity.json"
    assert (
        main(
            ["recording", "actor-continuity", str(recording), str(replay), "--output", str(output)]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["new_model_calls"] == 0
    assert (
        main(["recording", "verify-actor-continuity", str(recording), str(replay), str(output)])
        == 0
    )
    assert json.loads(capsys.readouterr().out)["verified"] is True
    assert (
        main(
            [
                "recording",
                "benchmark-actor-continuity",
                str(recording),
                str(replay),
                str(output),
                "--labels",
                str(labels),
                "--output",
                str(tmp_path / "cli-benchmark.json"),
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["sections"]["all_frames"]["coverage"]["visible"] == 9


def test_create_only_report_preserves_existing_file(saved, tmp_path):
    recording, replay, _, _ = saved
    output = tmp_path / "exists.json"
    output.write_text("preserve me", encoding="utf-8")
    with pytest.raises(FileExistsError):
        analyze_recording_actor_continuity(recording, replay, output)
    assert output.read_text() == "preserve me"
