"""Independent reproduction guards using authored bytes and no real video evidence."""

import hashlib
import importlib.util
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

INPUTS = {
    "actor-labels.json",
    "source-manifest.json",
    "actor-selection.json",
    "evaluation-protocol.json",
}
VARIANTS = ("synthetic_palette", "supplied_synthetic_lifecycle_onnx", "frozen_rgb_cue")
BASELINES = {
    "summary.json",
    "evaluation-protocol.json",
    "actor-selection.json",
    "actor-labels.json",
    "source-manifest.json",
    *(f"{variant}-benchmark.json" for variant in VARIANTS),
}
SECTIONS = {
    "calibration_frame": 2231,
    "visible_before_uncertainty": [2232, 2269],
    "uncertain_range": [2270, 2294],
    "visible_after_uncertainty": [2295, 2304],
    "actor_iou_threshold": 0.5,
}


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(path, value):
    path.write_text(json.dumps(value, sort_keys=True) + "\n")


def _freeze(case):
    _write(case / "reference-freeze.json", {"files": {name: _sha(case / name) for name in INPUTS}})


def _protocol_update(case, update):
    path = case / "evaluation-protocol.json"
    protocol = json.loads(path.read_text())
    update(protocol)
    _write(path, protocol)
    _freeze(case)


def _authored_benchmark():
    # Deliberately successful pre-anchor and calibration rows must not inflate
    # the 48-frame post-anchor denominator or its 23 authored correct outcomes.
    rows = []
    for sequence in range(2220, 2305):
        if 2270 <= sequence <= 2294:
            visibility, outcome = "uncertain", "reference_uncertain"
        else:
            visibility = "visible"
            correct = sequence <= 2251 or 2295 <= sequence <= 2297
            outcome = "correct_target" if correct else "missed_visible_target"
        rows.append(
            {"source_sequence": sequence, "reference_visibility": visibility, "outcome": outcome}
        )
    return {
        "diagnostics": rows,
        "metrics": {
            "visible_target_frames": 60,
            "correct_target_frames": 35,
            "target_recall": 35 / 60,
        },
        "outcomes": dict(Counter(row["outcome"] for row in rows)),
        "continuity": {"longest_correct_target_run_frames": 32},
    }


@pytest.fixture
def flow_case(monkeypatch, tmp_path):
    path = Path(__file__).resolve().parents[1] / "scripts" / "verify_recording_flow_case.py"
    spec = importlib.util.spec_from_file_location("independent_recording_flow_case", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    case = tmp_path / "authored-case"
    baseline = tmp_path / "authored-baseline"
    case.mkdir()
    baseline.mkdir()
    source = tmp_path / "authored-source.mp4"
    source.write_bytes(b"Authored test bytes; no video decoding or actual inference is permitted.")
    manifest = {
        "session_id": "authored-session",
        "frame_count": 85,
        "frames": [{"sequence": sequence} for sequence in range(85)],
    }
    shared = {
        "actor-labels.json": {"frames": [], "note": "Authored references, never real labels"},
        "source-manifest.json": manifest,
        "actor-selection.json": {"config": {"min_confidence": 0.7}},
    }
    for name, document in shared.items():
        _write(case / name, document)
        (baseline / name).write_bytes((case / name).read_bytes())
    _write(baseline / "summary.json", {"note": "Authored historical stand-in"})
    _write(baseline / "evaluation-protocol.json", {"note": "Authored historical protocol"})
    for variant in VARIANTS:
        _write(baseline / f"{variant}-benchmark.json", _authored_benchmark())
    protocol = {
        "source": {"sha256": _sha(source)},
        "baselines": {name: _sha(baseline / name) for name in BASELINES},
        "import": {
            "source_uri": "urn:authored:flow-test",
            "permission": "self_authored",
            "license": "CC0",
            "presentation_time": True,
            "start_frame": 2220,
            "max_frames": 85,
            "session_id": "authored-session",
        },
        "anchor": {
            "source_sequence": 2231,
            "actor_bbox": [451, 222, 474, 252],
            "reviewer": "authored reviewer",
            "subject": "authored subject",
        },
        "config": module.ActorFlowConfig().to_dict(),
        "evaluation": SECTIONS,
        "scope": "authored-reproducer-regression",
        "limitations": ["No real evidence is read by this test."],
    }
    _write(case / "evaluation-protocol.json", protocol)
    _freeze(case)
    monkeypatch.setattr(module, "CASE", case)
    monkeypatch.setattr(module, "BASELINE", baseline)

    # The normal implementation hasher reads genuine temporary files; tests
    # never alter production sources and do not replace the integrity helper.
    project = tmp_path / "authored-project"
    implementation = project / "src/maple_vision/actor_flow.py"
    implementation.parent.mkdir(parents=True)
    implementation.write_text("VERSION = 1\n")
    script = project / "scripts/verify_recording_flow_case.py"
    script.parent.mkdir()
    script.write_text("# authored reproducer identity\n")
    monkeypatch.setattr(module, "ROOT", project)
    monkeypatch.setattr(module, "__file__", str(script))

    def forbidden(*args, **kwargs):
        pytest.fail("import or inference ran before frozen input verification")

    for name in (
        "import_recording",
        "create_recording_actor_flow",
        "track_recording",
        "benchmark_actor_recording",
        "ActorFlowDetector",
        "_validated_manifest",
        "_load_frame",
    ):
        monkeypatch.setattr(module, name, forbidden)
    return SimpleNamespace(
        module=module,
        case=case,
        baseline=baseline,
        source=source,
        output=tmp_path / "output",
        implementation=implementation,
        script=script,
        manifest=manifest,
    )


def _wire_pipeline(fixture, monkeypatch, *, after_score=None, diagnostic_differs=False):
    module = fixture.module
    instances = []
    events = []

    class AuthoredDetector:
        def __init__(self, recording, specification):
            assert recording == fixture.output / "recording"
            assert specification == fixture.output / "actor-flow.json"
            self.ordinal = len(instances)
            self.sequences = []
            instances.append(self)

        def detect(self, frame):
            assert frame.sequence == len(self.sequences), (
                "detector reused or traversed out of order"
            )
            self.sequences.append(frame.sequence)
            if frame.sequence not in (11, 12):
                return ()
            confidence = 1.0 if frame.sequence == 11 else 0.6
            if diagnostic_differs and self.ordinal == 2:
                confidence -= 0.01
            return (SimpleNamespace(class_id=0, bbox=(451, 222, 474, 252), confidence=confidence),)

        @property
        def diagnostic_state(self):
            return {"seen_frames": len(self.sequences), "status": "authored-test-state"}

    def import_pixels(source, recording, **kwargs):
        events.append("import")
        assert source == fixture.source
        recording.mkdir()
        (recording / "manifest.json").write_bytes(
            (fixture.case / "source-manifest.json").read_bytes()
        )
        return {"session_id": "authored-session"}

    def create_flow(recording, destination, **kwargs):
        events.append("calibrate")
        assert kwargs["source_sequence"] == 2231
        assert kwargs["actor_bbox"] == (451, 222, 474, 252)
        specification = {"kind": "authored-no-inference-flow"}
        _write(destination, specification)
        return specification

    def track(recording, replay, *, detector, actor_selection, **kwargs):
        events.append("track")
        assert not detector.sequences
        assert actor_selection == json.loads((fixture.case / "actor-selection.json").read_text())
        replay.mkdir()
        tracks = []
        for item in fixture.manifest["frames"]:
            sequence = item["sequence"]
            detections = detector.detect(SimpleNamespace(sequence=sequence))
            status = "pending" if sequence < 11 else "selected" if sequence == 11 else "invalidated"
            tracks.append(
                {
                    "sequence": sequence,
                    "source_sequence": 2220 + sequence,
                    "frame_rgb_sha256": "authored-frame-digest",
                    "belief": {
                        "observation": {
                            "detections": [
                                {
                                    "class_id": d.class_id,
                                    "bbox": list(d.bbox),
                                    "confidence": d.confidence,
                                }
                                for d in detections
                            ]
                        }
                    },
                    "actor_selection": {"status": status, "source_sequence": 2220 + sequence},
                }
            )
        (replay / "tracks.jsonl").write_text("".join(json.dumps(row) + "\n" for row in tracks))
        _write(replay / "report.json", {"kind": "authored-report"})
        (replay / "preview.gif").write_bytes(b"authored preview stand-in")

    def benchmark(recording, replay, labels, destination, *, detector, **kwargs):
        events.append("benchmark")
        assert labels == fixture.case / "actor-labels.json"
        assert not detector.sequences
        for item in fixture.manifest["frames"]:
            detector.detect(SimpleNamespace(sequence=item["sequence"]))
        score = _authored_benchmark()
        _write(destination, score)
        if after_score is not None:
            after_score()
        return score

    monkeypatch.setattr(module, "import_recording", import_pixels)
    monkeypatch.setattr(module, "create_recording_actor_flow", create_flow)
    monkeypatch.setattr(module, "track_recording", track)
    monkeypatch.setattr(module, "benchmark_actor_recording", benchmark)
    monkeypatch.setattr(module, "ActorFlowDetector", AuthoredDetector)
    monkeypatch.setattr(module, "_validated_manifest", lambda recording: fixture.manifest)
    monkeypatch.setattr(module, "_load_frame", lambda recording, item: SimpleNamespace(**item))
    return instances, events


def test_input_and_historical_file_sets_are_exact(flow_case):
    assert flow_case.module.INPUT_FILES == INPUTS
    assert flow_case.module.BASELINE_FILES == BASELINES
    assert flow_case.module.VARIANTS == VARIANTS


@pytest.mark.parametrize("name", sorted(INPUTS))
def test_changed_case_bytes_rejected_before_output_or_import(flow_case, name):
    path = flow_case.case / name
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match=f"frozen case input differs: {name}"):
        flow_case.module.run(flow_case.source, flow_case.output)
    assert not flow_case.output.exists()


@pytest.mark.parametrize("name", sorted(BASELINES))
def test_changed_history_rejected_before_output_or_import(flow_case, name):
    path = flow_case.baseline / name
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="historical baseline inputs differ"):
        flow_case.module.run(flow_case.source, flow_case.output)
    assert not flow_case.output.exists()


@pytest.mark.parametrize("extra", [False, True], ids=["missing", "extra"])
def test_reference_freeze_requires_exact_file_set(flow_case, extra):
    path = flow_case.case / "reference-freeze.json"
    freeze = json.loads(path.read_text())
    if extra:
        freeze["files"]["undeclared.json"] = "0" * 64
    else:
        del freeze["files"]["actor-selection.json"]
    _write(path, freeze)
    with pytest.raises(ValueError, match="reference freeze must bind all flow case inputs"):
        flow_case.module.run(flow_case.source, flow_case.output)
    assert not flow_case.output.exists()


@pytest.mark.parametrize("extra", [False, True], ids=["missing", "extra"])
def test_protocol_requires_exact_historical_file_set(flow_case, extra):
    def change(protocol):
        if extra:
            protocol["baselines"]["undeclared.json"] = "0" * 64
        else:
            del protocol["baselines"]["summary.json"]

    _protocol_update(flow_case.case, change)
    with pytest.raises(ValueError, match="protocol must bind all historical baseline inputs"):
        flow_case.module.run(flow_case.source, flow_case.output)
    assert not flow_case.output.exists()


@pytest.mark.parametrize(
    "name", ["actor-labels.json", "actor-selection.json", "source-manifest.json"]
)
def test_even_refrozen_flow_references_must_equal_historical_bytes(flow_case, name):
    path = flow_case.case / name
    path.write_bytes(path.read_bytes() + b" ")
    _freeze(flow_case.case)
    with pytest.raises(
        ValueError, match="flow and baseline reference/selection inputs must remain identical"
    ):
        flow_case.module.run(flow_case.source, flow_case.output)
    assert not flow_case.output.exists()


def test_changed_source_rejected_before_output_or_import(flow_case):
    flow_case.source.write_bytes(b"different authored source bytes")
    with pytest.raises(ValueError, match="source video differs from the frozen flow case"):
        flow_case.module.run(flow_case.source, flow_case.output)
    assert not flow_case.output.exists()


def test_explicit_case_override_retains_preflight_integrity(flow_case):
    explicit = flow_case.case.with_name("explicit-case")
    flow_case.case.rename(explicit)
    path = explicit / "actor-labels.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="frozen case input differs: actor-labels.json"):
        flow_case.module.run(flow_case.source, flow_case.output, case=explicit)
    assert not flow_case.output.exists()


def test_summary_excludes_preanchor_and_calibration_and_preserves_uncertain_interval(flow_case):
    benchmark = _authored_benchmark()
    summary = flow_case.module._summarize(benchmark, SECTIONS)
    assert summary["post_anchor"] == {
        "frames": 73,
        "visible_target_frames": 48,
        "uncertain_target_frames": 25,
        "correct_target_frames": 23,
        "target_recall": 23 / 48,
        "outcome_counts": {
            "correct_target": 23,
            "missed_visible_target": 25,
            "reference_uncertain": 25,
        },
    }
    expected = {
        "before_uncertainty": (38, 38, 0, 20, 20 / 38),
        "uncertain": (25, 0, 25, 0, None),
        "after_uncertainty": (10, 10, 0, 3, 3 / 10),
    }
    for name, values in expected.items():
        segment = summary[name]
        assert (
            tuple(
                segment[key]
                for key in (
                    "frames",
                    "visible_target_frames",
                    "uncertain_target_frames",
                    "correct_target_frames",
                    "target_recall",
                )
            )
            == values
        )
    assert summary["uncertain"]["outcome_counts"] == {"reference_uncertain": 25}
    assert summary["all_frame_metrics"] == benchmark["metrics"]
    assert summary["all_frame_outcomes"] == benchmark["outcomes"]
    assert summary["continuity"] == benchmark["continuity"]


@pytest.mark.parametrize(
    "rows",
    [[], [{"reference_visibility": "uncertain", "outcome": "reference_uncertain"}]],
    ids=["empty", "uncertain-only"],
)
def test_segment_without_visible_references_has_no_recall(flow_case, rows):
    summary = flow_case.module._segment_summary(rows)
    assert summary["frames"] == len(rows)
    assert summary["visible_target_frames"] == 0
    assert summary["correct_target_frames"] == 0
    assert summary["target_recall"] is None


def test_each_full_pass_gets_fresh_detector_and_summary_preserves_evidence_limits(
    flow_case, monkeypatch
):
    instances, events = _wire_pipeline(flow_case, monkeypatch)
    result = flow_case.module.run(flow_case.source, flow_case.output)
    assert events == ["import", "calibrate", "track", "benchmark"]
    assert len(instances) == 3
    assert len({id(instance) for instance in instances}) == 3
    assert all(instance.sequences == list(range(85)) for instance in instances)
    assert result["diagnostic_pass_matches_recorded_detections"] is True
    assert result["flow_final_diagnostic"] == {"seen_frames": 85, "status": "authored-test-state"}
    assert result["selection_first_invalidated"] == {
        "status": "invalidated",
        "source_sequence": 2232,
    }
    assert result["low_confidence_detection_source_frames"] == [2232]
    assert result["detection_frames"] == 2
    assert result["calibration_frames"] == [2231]
    for name in (
        "historical_baselines_reinferred_in_this_run",
        "identity_during_uncertain_frames_established",
        "automatic_reidentification_implemented",
        "held_out_session_evaluated",
    ):
        assert result[name] is False
    assert result["action_execution"] == "none"
    assert set(result["historical_baselines"]) == set(VARIANTS)
    for name, expected in result["files_sha256"].items():
        assert _sha(flow_case.output / name) == expected
    assert json.loads((flow_case.output / "summary.json").read_text()) == result


@pytest.mark.parametrize("file_attribute", ["implementation", "script"])
def test_implementation_changes_during_evaluation_prevent_summary(
    flow_case, monkeypatch, file_attribute
):
    path = getattr(flow_case, file_attribute)

    def change():
        path.write_bytes(path.read_bytes() + b"# changed while evaluating\n")

    instances, events = _wire_pipeline(flow_case, monkeypatch, after_score=change)
    with pytest.raises(ValueError, match="implementation files changed during evaluation"):
        flow_case.module.run(flow_case.source, flow_case.output)
    assert events == ["import", "calibrate", "track", "benchmark"]
    assert len(instances) == 3
    assert not (flow_case.output / "summary.json").exists()


@pytest.mark.parametrize("location", ["case", "baseline", "freeze"])
def test_frozen_input_changes_during_evaluation_prevent_summary(flow_case, monkeypatch, location):
    path = (
        flow_case.case / "reference-freeze.json"
        if location == "freeze"
        else getattr(flow_case, location) / "actor-labels.json"
    )

    def change():
        path.write_bytes(path.read_bytes() + b" ")

    _wire_pipeline(flow_case, monkeypatch, after_score=change)
    with pytest.raises(
        ValueError, match="frozen case or baseline inputs changed during evaluation"
    ):
        flow_case.module.run(flow_case.source, flow_case.output)
    assert not (flow_case.output / "summary.json").exists()


def test_diagnostic_pass_must_reproduce_verified_detections(flow_case, monkeypatch):
    instances, _ = _wire_pipeline(flow_case, monkeypatch, diagnostic_differs=True)
    with pytest.raises(
        ValueError, match="diagnostic pass differs from verified detection trajectory"
    ):
        flow_case.module.run(flow_case.source, flow_case.output)
    assert len(instances) == 3
    assert not (flow_case.output / "summary.json").exists()
