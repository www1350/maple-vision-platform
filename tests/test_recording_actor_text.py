"""Independent authored observations test OCR/source integration, not game accuracy."""

import hashlib
import json

import pytest
from PIL import Image

import maple_vision.actor_text_evidence as text_module
import maple_vision.recording_actor_text as adapter
from maple_vision.catalog import canonical_json
from maple_vision.cli import main
from maple_vision.contracts import Detection
from maple_vision.recording_tracking import track_recording
from maple_vision.recordings import import_recording


class AuthoredDetector:
    def __init__(self):
        self.enabled = True
        self.calls = 0

    def detect(self, frame):
        assert self.enabled, "saved-observation OCR must never run the old detector"
        self.calls += 1
        return (
            Detection("player", (10, 10, 24, 32), 0.95),
            Detection("actor_caption", (8, 34, 29, 42), 0.8),
            Detection("player", (27, 10, 41, 32), 0.05),
        )


class RecordedExtractor:
    """A counting boundary double; actual native OCR has separate tests."""

    def __init__(self, **kwargs):
        self.calls = 0
        self.callback = None
        self.identity = {"scope": "authored-extractor-boundary", "generation": 1}

    @property
    def identity_metadata(self):
        return dict(self.identity)

    def extract(self, frame, observation, *, source_context):
        self.calls += 1
        if self.callback:
            self.callback()
        return {
            "status": "unverified_text",
            "ocr_calls": 1,
            "metadata_calls": 1,
            "processed_pixels": 160,
            "caption_candidates": [{"raw_index": 1, "text": "authored fixture only"}],
            "source_context": source_context.to_dict(),
            "all_confidences": [item.confidence for item in observation.detections],
            "pixel_sha256": hashlib.sha256(frame.pixels).hexdigest(),
            "source_sequence": frame.sequence,
        }


def _write(path, value):
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")


@pytest.fixture
def saved(tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    for index in range(3):
        Image.new("RGB", (64, 48), (20 + index, 40, 60)).save(frames / f"{index:03d}.png")
    recording, replay = tmp_path / "recording", tmp_path / "replay"
    import_recording(
        frames,
        recording,
        source_uri="urn:authored:line-aware-text",
        permission="self_authored",
        license="CC0",
        fps=30,
        max_frames=3,
    )
    detector = AuthoredDetector()
    track_recording(recording, replay, detector)
    detector.enabled = False
    assert detector.calls == 3
    return recording, replay, detector


def test_selected_saved_frames_preserve_all_raw_candidates_without_old_replays(
    saved, tmp_path, monkeypatch
):
    recording, replay, detector = saved
    from maple_vision.actor_selection import ActorSelector
    from maple_vision.state_estimation import TemporalStateEstimator

    def forbidden(*args, **kwargs):
        raise AssertionError("historical state and selector must not be replayed")

    monkeypatch.setattr(ActorSelector, "update", forbidden)
    monkeypatch.setattr(TemporalStateEstimator, "update", forbidden)
    before = {
        p: p.read_bytes() for root in (recording, replay) for p in root.rglob("*") if p.is_file()
    }
    extractor = RecordedExtractor()
    output = tmp_path / "text.json"
    report = adapter.analyze_recording_actor_text(
        recording, replay, output, extractor=extractor, source_sequences=[0, 2]
    )
    assert extractor.calls == 2
    assert report["source_sequences"] == [0, 2]
    assert report["execution"] == {
        "ocr_calls": 2,
        "metadata_calls": 2,
        "processed_pixels": 320,
        "detector_reinference": False,
        "historical_state_updates": 0,
        "historical_selector_updates": 0,
        "reference_labels_read": False,
    }
    assert report["frames"][0]["evidence"]["all_confidences"] == [0.95, 0.8, 0.05]
    assert report["actionable"] is False and report["ready_for_user_acceptance"] is False
    fresh = RecordedExtractor()
    assert adapter.verify_recording_actor_text(recording, replay, output, extractor=fresh) == report
    assert fresh.calls == 2 and detector.calls == 3
    assert all(p.read_bytes() == raw for p, raw in before.items())


@pytest.mark.parametrize("sequences", [[], [2, 0], [1, 1], [True], [-1], [3], list(range(129))])
def test_invalid_selected_sequences_never_start_ocr(saved, tmp_path, sequences):
    recording, replay, _ = saved
    extractor = RecordedExtractor()
    with pytest.raises(ValueError, match="source frames"):
        adapter.analyze_recording_actor_text(
            recording,
            replay,
            tmp_path / "text.json",
            extractor=extractor,
            source_sequences=sequences,
        )
    assert extractor.calls == 0


def test_missing_original_rows_cannot_be_hidden_by_selecting_another_frame(saved, tmp_path):
    recording, replay, _ = saved
    tracks = replay / "tracks.jsonl"
    rows = [json.loads(line) for line in tracks.read_text().splitlines()]
    rows[2]["belief"]["observation"]["sequence"] = 999
    tracks.write_text("".join(canonical_json(row) + "\n" for row in rows))
    report_path = replay / "report.json"
    report = json.loads(report_path.read_text())
    digest = hashlib.sha256(tracks.read_bytes()).hexdigest()
    report["tracks_sha256"] = report["files"]["tracks.jsonl"] = digest
    _write(report_path, report)
    extractor = RecordedExtractor()
    with pytest.raises(ValueError, match="observation sequence"):
        adapter.analyze_recording_actor_text(
            recording, replay, tmp_path / "text.json", extractor=extractor, source_sequences=[0]
        )
    assert extractor.calls == 0


def test_runtime_mismatch_rejected_before_verification_ocr(saved, tmp_path):
    recording, replay, _ = saved
    output = tmp_path / "text.json"
    adapter.analyze_recording_actor_text(
        recording, replay, output, extractor=RecordedExtractor(), source_sequences=[0]
    )
    other = RecordedExtractor()
    other.identity["generation"] = 2
    with pytest.raises(ValueError, match="runtime"):
        adapter.verify_recording_actor_text(recording, replay, output, extractor=other)
    assert other.calls == 0


def test_changed_saved_prediction_is_not_accepted_as_a_new_ocr_result(saved, tmp_path):
    recording, replay, _ = saved
    output = tmp_path / "text.json"
    report = adapter.analyze_recording_actor_text(
        recording, replay, output, extractor=RecordedExtractor(), source_sequences=[0]
    )
    report["frames"][0]["evidence"]["caption_candidates"][0]["text"] = "invented nickname"
    _write(output, report)
    with pytest.raises(ValueError, match="full OCR recomputation"):
        adapter.verify_recording_actor_text(
            recording, replay, output, extractor=RecordedExtractor()
        )


def test_source_bytes_changed_during_extraction_publish_no_report(saved, tmp_path):
    recording, replay, _ = saved
    extractor = RecordedExtractor()
    manifest = recording / "manifest.json"
    extractor.callback = lambda: manifest.write_bytes(manifest.read_bytes() + b" ")
    output = tmp_path / "text.json"
    with pytest.raises(ValueError, match="input changed"):
        adapter.analyze_recording_actor_text(
            recording, replay, output, extractor=extractor, source_sequences=[0]
        )
    assert not output.exists()


def test_verification_reuses_the_prechecked_snapshot_before_any_ocr(saved, tmp_path, monkeypatch):
    recording, replay, _ = saved
    output = tmp_path / "text.json"
    adapter.analyze_recording_actor_text(
        recording, replay, output, extractor=RecordedExtractor(), source_sequences=[0]
    )
    original = adapter._inputs

    def swapped_after_snapshot(*args):
        snapshot = original(*args)
        path = recording / "manifest.json"
        path.write_bytes(path.read_bytes() + b" ")
        return snapshot

    monkeypatch.setattr(adapter, "_inputs", swapped_after_snapshot)
    extractor = RecordedExtractor()
    with pytest.raises(ValueError, match="input changed"):
        adapter.verify_recording_actor_text(recording, replay, output, extractor=extractor)
    assert extractor.calls == 0


def test_create_only_and_input_directory_protection_precede_ocr(saved, tmp_path):
    recording, replay, _ = saved
    extractor = RecordedExtractor()
    for output, error in (
        (recording / "text.json", ValueError),
        (replay / "report.json", FileExistsError),
    ):
        with pytest.raises(error):
            adapter.analyze_recording_actor_text(
                recording, replay, output, extractor=extractor, source_sequences=[0]
            )
    assert extractor.calls == 0


def test_cli_calls_explicit_ocr_path_and_reports_separate_call_counts(
    saved, tmp_path, monkeypatch, capsys
):
    recording, replay, _ = saved
    monkeypatch.setattr(text_module, "ActorTextEvidenceExtractor", RecordedExtractor)
    common = [
        str(recording),
        str(replay),
        "--ocr-binary",
        str(tmp_path / "binary"),
        "--tessdata-dir",
        str(tmp_path),
    ]
    output = tmp_path / "text.json"
    assert (
        main(
            [
                "recording",
                "actor-text",
                *common,
                "--source-frames",
                "0",
                "2",
                "--output",
                str(output),
            ]
        )
        == 0
    )
    summary = json.loads(capsys.readouterr().out)
    assert summary["execution"]["ocr_calls"] == 2
    assert summary["owner_identity_verified"] is False
    assert "authored fixture only" not in json.dumps(summary)
    assert main(["recording", "verify-actor-text", *common, str(output)]) == 0
    assert json.loads(capsys.readouterr().out)["recomputed"] is True
