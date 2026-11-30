"""Independent negative controls for adding crops without relabeling history."""

import builtins
import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from test_recording_collection import build, collection_case, sha, write

from maple_vision.catalog import canonical_json
from maple_vision.recording_canvas_inputs import materialize_collection_position_inputs

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    SPEC = importlib.util.spec_from_file_location(
        "semantic_input_audit_under_test", SCRIPTS / "audit_recording_semantic_inputs.py"
    )
    assert SPEC and SPEC.loader
    audit = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(audit)
finally:
    sys.path.remove(str(SCRIPTS))


def expansion(tmp_path, *, erase=False, val=False, change_old=False):
    case = collection_case(tmp_path)
    baseline = tmp_path / "baseline"
    build(case, baseline)
    source_id = "second" if val else "first"
    original = case["references"][source_id]
    annotation = copy.deepcopy(original["document"])
    annotation["reviewer"] = "second-reviewer"
    annotation["region"] = [8, 4, 32, 24]
    annotation["frames"] = annotation["frames"][:1]
    frame = annotation["frames"][0]
    frame["association_coverage"] = "partial"
    frame["note"] = "Independently authored smaller training ROI"
    if erase:
        frame["objects"] = []
        frame["associations"] = []
    path = tmp_path / "added-annotations.json"
    write(path, annotation)
    reference = copy.deepcopy(
        next(row for row in case["document"]["references"] if row["reference_id"] == source_id)
    )
    reference.update(
        reference_id="added",
        annotations_sha256=sha(path.read_bytes()),
        previous_use=["new-semantic-review"],
    )
    case["document"]["references"].append(reference)
    case["document"]["selections"].append(
        {
            "reference_id": "added",
            "source_sequences": [0],
            "omission_reason": "Only one reviewed crop",
        }
    )
    case["binding_document"]["references"].append(
        {"reference_id": "added", "path": str(original["recording"]), "annotations": str(path)}
    )
    if change_old:
        case["document"]["references"][0]["previous_use"] = ["rewritten-history"]
    write(case["assignment"], case["document"])
    write(case["bindings"], case["binding_document"])
    collection = tmp_path / "expanded"
    build(case, collection)
    sample_id = sha(
        canonical_json(
            {
                "source_sha256": annotation["source_sha256"],
                "source_sequence": 0,
                "region": annotation["region"],
            }
        ).encode()
    )
    review = {
        "schema_version": 1,
        "kind": "recording_semantic_counterexample_review",
        "baseline_collection_manifest_sha256": sha((baseline / "manifest.json").read_bytes()),
        "entries": [
            {
                "sample_id": sample_id,
                "reference_id": "added",
                "source_sha256": annotation["source_sha256"],
                "source_sequence": 0,
                "region": annotation["region"],
                "annotations_sha256": sha(path.read_bytes()),
                "reviewer": "independent-test-reviewer",
                "semantic_tags": ["body_caption_context"],
                "notes": "A smaller crop must not erase already reviewed objects.",
            }
        ],
        "unchanged_validation": True,
        "independent_session_evaluation": False,
    }
    review_path = tmp_path / "review.json"
    write(review_path, review)
    return baseline, collection, review_path


def test_real_collection_superset_and_independent_pixels_without_native_imports(
    tmp_path, monkeypatch
):
    baseline, collection, review = expansion(tmp_path)
    inputs = tmp_path / "inputs"
    materialize_collection_position_inputs(collection, inputs)
    before = {
        str(path): sha(path.read_bytes())
        for root in (baseline, collection, inputs)
        for path in root.rglob("*")
        if path.is_file()
    }
    original_import = builtins.__import__

    def no_native(name, *args, **kwargs):
        if name.split(".")[0] in {"torch", "ultralytics", "onnx", "onnxruntime"}:
            pytest.fail(f"semantic input audit attempted a model import: {name}")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_native)
    result = audit.run(baseline, collection, inputs, review, tmp_path / "audit")
    assert result["passed"] is True and result["checks"]["failed"] == 0
    assert result["samples"] == {
        "baseline": 3,
        "candidate": 4,
        "added_train": 1,
        "train": 3,
        "val": 1,
    }
    assert result["retained_object_checks"] == 2
    assert result["position_oracle"]["variant_frames"] == 16
    assert result["semantic_truth_automatically_proven"] is False
    assert result["evidence_boundaries"]["real_image_model_calls"] == 0
    assert json.loads((tmp_path / "audit/audit.json").read_bytes()) == result
    assert all(sha(Path(path).read_bytes()) == expected for path, expected in before.items())
    with pytest.raises(FileExistsError):
        audit.run(baseline, collection, inputs, review, tmp_path / "audit")


@pytest.mark.parametrize(
    "change,match",
    [("erase", "erases"), ("val", "training source"), ("change_old", "preserved")],
)
def test_self_consistent_but_semantically_invalid_expansions_fail(tmp_path, change, match):
    baseline, collection, review = expansion(tmp_path, **{change: True})
    # Both datasets pass their own structural validators; the cross-version
    # audit must reject leakage, lost reviewed targets and rewritten history.
    assert audit.validate_recording_collection(baseline)
    assert audit.validate_recording_collection(collection)
    with pytest.raises(ValueError, match=match):
        audit.check_expansion(baseline, collection, review)


@pytest.mark.parametrize(
    "change",
    ["baseline", "missing", "duplicate", "wrong_region", "bool_schema", "false_independence"],
)
def test_review_identity_and_scope_cannot_be_self_declared(tmp_path, change):
    baseline, collection, review = expansion(tmp_path)
    document = json.loads(review.read_bytes())
    if change == "baseline":
        document["baseline_collection_manifest_sha256"] = "0" * 64
    elif change == "missing":
        document["entries"] = []
    elif change == "duplicate":
        document["entries"].append(copy.deepcopy(document["entries"][0]))
    elif change == "wrong_region":
        document["entries"][0]["region"][0] += 1
    elif change == "bool_schema":
        document["schema_version"] = True
    else:
        document["independent_session_evaluation"] = True
    write(review, document)
    with pytest.raises(ValueError):
        audit.check_expansion(baseline, collection, review)
