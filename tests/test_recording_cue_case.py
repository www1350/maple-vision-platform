"""Independent guards for the frozen case reproducer and its scoring denominator."""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture
def case_runner(monkeypatch, tmp_path):
    path = Path(__file__).resolve().parents[1] / "scripts" / "verify_recording_cue_case.py"
    spec = importlib.util.spec_from_file_location("independent_recording_cue_case", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    case = tmp_path / "authored-case"
    case.mkdir()
    source = tmp_path / "authored-source.mp4"
    source.write_bytes(b"Authored test bytes; decoding must never be reached.")
    inputs = {
        "actor-labels.json": {"frames": []},
        "evaluation-protocol.json": {
            "source": {"sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
        },
        "source-manifest.json": {"frame_count": 0},
    }
    hashes = {}
    for name, document in inputs.items():
        content = (json.dumps(document) + "\n").encode()
        (case / name).write_bytes(content)
        hashes[name] = hashlib.sha256(content).hexdigest()
    (case / "reference-freeze.json").write_text(json.dumps({"files": hashes}))
    monkeypatch.setattr(module, "CASE", case)

    def forbidden(*args, **kwargs):
        pytest.fail("source import or inference ran before frozen input verification")

    for function in (
        "import_recording",
        "create_recording_actor_cue",
        "track_recording",
        "benchmark_actor_recording",
        "FrozenCueDetector",
        "OnnxDetector",
    ):
        monkeypatch.setattr(module, function, forbidden)
    return module, case, source, tmp_path / "output-must-not-exist"


@pytest.mark.parametrize(
    "changed_name", ["actor-labels.json", "evaluation-protocol.json", "source-manifest.json"]
)
def test_changed_frozen_input_is_rejected_before_import_inference_or_output(
    case_runner, changed_name
):
    module, case, source, output = case_runner
    path = case / changed_name
    # Even a semantically equivalent JSON edit changes the frozen input bytes.
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match=f"frozen case input differs: {changed_name}"):
        module.run(source, output)
    assert not output.exists()


def test_incomplete_reference_freeze_cannot_start_reproduction(case_runner):
    module, case, source, output = case_runner
    path = case / "reference-freeze.json"
    freeze = json.loads(path.read_text())
    del freeze["files"]["source-manifest.json"]
    path.write_text(json.dumps(freeze))
    with pytest.raises(ValueError, match="reference freeze must bind all case inputs"):
        module.run(source, output)
    assert not output.exists()


def test_explicit_case_override_still_verifies_frozen_inputs_before_work(case_runner):
    module, case, source, output = case_runner
    explicit_case = case.with_name("explicit-case")
    case.rename(explicit_case)
    labels = explicit_case / "actor-labels.json"
    labels.write_bytes(labels.read_bytes() + b" ")
    # CASE now points at a nonexistent directory. Only the explicit override
    # can reach this file, and it must retain the same preflight integrity gate.
    with pytest.raises(ValueError, match="frozen case input differs: actor-labels.json"):
        module.run(source, output, case=explicit_case)
    assert not output.exists()


def test_implementation_change_during_pipeline_rejects_final_summary(case_runner, monkeypatch):
    module, case, source, output = case_runner
    project = case.parent / "authored-project"
    implementation = project / "src/maple_vision/actor_cue.py"
    implementation.parent.mkdir(parents=True)
    implementation.write_text("VERSION = 1\n")
    script = project / "scripts/verify_recording_cue_case.py"
    script.parent.mkdir()
    script.write_text("# authored script identity for the regression\n")
    monkeypatch.setattr(module, "ROOT", project)
    monkeypatch.setattr(module, "__file__", str(script))

    protocol_path = case / "evaluation-protocol.json"
    protocol = json.loads(protocol_path.read_text())
    protocol.update(
        {
            "import": {
                "source_uri": "urn:authored:source",
                "permission": "self_authored",
                "license": "CC0",
                "presentation_time": True,
                "start_frame": 0,
                "max_frames": 1,
                "session_id": "authored-session",
            },
            "anchor": {
                "source_sequence": 0,
                "actor_bbox": [0, 0, 4, 4],
                "cue_bbox": [0, 4, 4, 8],
                "reviewer": "authored reviewer",
                "subject": "authored subject",
            },
            "matching": {"config": {}},
            "evaluation": {"actor_iou_threshold": 0.5},
            "scope": "authored-integrity-regression",
            "limitations": [],
        }
    )
    protocol_path.write_text(json.dumps(protocol))
    freeze_path = case / "reference-freeze.json"
    freeze = json.loads(freeze_path.read_text())
    freeze["files"]["evaluation-protocol.json"] = hashlib.sha256(
        protocol_path.read_bytes()
    ).hexdigest()
    freeze_path.write_text(json.dumps(freeze))
    executed = []

    def import_pixels(source_path, destination, **kwargs):
        executed.append("import")
        destination.mkdir()
        (destination / "manifest.json").write_bytes((case / "source-manifest.json").read_bytes())
        return {"session_id": "authored-session"}

    def create_cue(recording, destination, **kwargs):
        destination.write_text("{}")
        return {}

    def track(recording, replay, **kwargs):
        executed.append("track")
        replay.mkdir()
        for name in ("report.json", "tracks.jsonl", "preview.gif"):
            (replay / name).write_bytes(b"authored stand-in; not actual inference evidence")

    def benchmark(recording, replay, labels, destination, **kwargs):
        executed.append("score")
        score = {"diagnostics": [], "metrics": {}, "outcomes": {}, "continuity": {}}
        destination.write_text(json.dumps(score))
        # An actual file bound by the normal hash helper changes while the
        # pipeline is running. We do not replace or stub that helper.
        implementation.write_text("VERSION = 2\n")
        return score

    monkeypatch.setattr(module, "import_recording", import_pixels)
    monkeypatch.setattr(module, "create_recording_actor_cue", create_cue)
    monkeypatch.setattr(module, "create_recording_actor_selection", lambda *args, **kwargs: {})
    monkeypatch.setattr(module, "track_recording", track)
    monkeypatch.setattr(module, "benchmark_actor_recording", benchmark)
    monkeypatch.setattr(module, "FrozenCueDetector", lambda *args: object())
    monkeypatch.setattr(module, "OnnxDetector", lambda *args: object())

    with pytest.raises(ValueError, match="implementation files changed during evaluation"):
        module.run(source, output)
    assert executed == ["import", "track", "score", "track", "score", "track", "score"]
    assert output.is_dir()
    assert not (output / "summary.json").exists()


def test_post_anchor_summary_excludes_calibration_and_preserves_uncertainty(case_runner):
    module, _, _, _ = case_runner
    rows = [
        (100, "visible", "correct_target"),
        (101, "visible", "correct_target"),
        (102, "uncertain", "reference_uncertain"),
        (103, "visible", "missed_visible_target"),
        (104, "visible", "correct_target"),
        (105, None, "unreviewed"),
    ]
    benchmark = {
        "diagnostics": [
            {"source_sequence": sequence, "reference_visibility": visibility, "outcome": outcome}
            for sequence, visibility, outcome in rows
        ],
        "metrics": {"visible_target_frames": 4, "correct_target_frames": 3, "target_recall": 0.75},
        "outcomes": {
            "correct_target": 3,
            "missed_visible_target": 1,
            "reference_uncertain": 1,
            "unreviewed": 1,
        },
        "continuity": {"longest_correct_target_run_frames": 2},
    }
    summary = module._summarize(benchmark, anchor=100)
    assert summary["post_anchor"] == {
        "frames": 5,
        "visible_target_frames": 3,
        "correct_target_frames": 2,
        "target_recall": 2 / 3,
        "outcome_counts": {
            "correct_target": 2,
            "missed_visible_target": 1,
            "reference_uncertain": 1,
            "unreviewed": 1,
        },
    }
    assert summary["all_frame_metrics"] == benchmark["metrics"]
    assert summary["all_frame_outcomes"] == benchmark["outcomes"]
    assert summary["continuity"] == benchmark["continuity"]


def test_post_anchor_summary_does_not_turn_zero_visible_denominator_into_perfection(case_runner):
    module, _, _, _ = case_runner
    benchmark = {
        "diagnostics": [
            {"source_sequence": 10, "reference_visibility": "visible", "outcome": "correct_target"},
            {
                "source_sequence": 11,
                "reference_visibility": "uncertain",
                "outcome": "reference_uncertain",
            },
        ],
        "metrics": {"target_recall": 1},
        "outcomes": {"correct_target": 1, "reference_uncertain": 1},
        "continuity": {},
    }
    post_anchor = module._summarize(benchmark, anchor=10)["post_anchor"]
    assert post_anchor["frames"] == 1
    assert post_anchor["visible_target_frames"] == 0
    assert post_anchor["correct_target_frames"] == 0
    assert post_anchor["target_recall"] is None
