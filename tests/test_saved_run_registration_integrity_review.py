"""Independent saved-byte integrity regressions for the offline producer.

The bundles below are authored engineering data, not executed task results.
No simulator, model, OCR, replay, or external client is involved.
"""

from __future__ import annotations

import base64
import copy
import hashlib
from pathlib import Path

import pytest

from maple_vision import saved_run_evidence as evidence
from maple_vision.catalog import canonical_json

_ATTEMPT = "2" * 32
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
_AUTHORED_CONTEXT = {
    "selection": {"job": "authored_fixture", "config": {"seed": 7}},
    "observed_environment": {"scope": "authored_engineering_only"},
}


def _json_bytes(value: object) -> bytes:
    return (canonical_json(value) + "\n").encode("utf-8")


def _author_offline_bundle(parent: Path) -> Path:
    root = parent / "authored-offline-run"
    root.mkdir()
    (root / "frames").mkdir()
    files = {
        "initial-state.json": _json_bytes({"authored_engineering_fixture": True, "step": 0}),
        "final-state.json": _json_bytes({"authored_engineering_fixture": True, "step": 2}),
        "summary.json": _json_bytes(
            {"status": "completed", "reason": "authored_engineering_fixture"}
        ),
        "trace.jsonl": (
            _json_bytes({"source_sequence": 0, "saved_marker": "registered-A"})
            + _json_bytes({"source_sequence": 1, "saved_marker": "registered-A"})
        ),
        "final.png": _PNG,
        "frames/000000.png": _PNG,
        "frames/000008.png": _PNG,
    }
    for name, raw in files.items():
        (root / name).write_bytes(raw)
    manifest = {
        "schema_version": 2,
        "kind": "offline-run-bundle",
        "files": {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()},
    }
    (root / "manifest.json").write_bytes(_json_bytes(manifest))
    return root


@pytest.fixture
def authored_offline_bundle(tmp_path: Path) -> Path:
    return _author_offline_bundle(tmp_path)


def test_capture_and_projection_keep_exact_authored_bytes(authored_offline_bundle):
    root = authored_offline_bundle
    captured = evidence.capture_saved_run(root, _ATTEMPT, None)
    receipt = captured.receipt
    assert receipt["schema_version"] == 1
    assert receipt["attempt_id"] == _ATTEMPT
    assert receipt["attempt_denominator_contribution"] == 1
    assert receipt["submission_context"] is None
    assert receipt["historical_context_policy"] == "unknown_not_backfilled"
    assert receipt["producer"]["real_client_result"] is False
    assert receipt["screenshots"]["saved_interval"] == 8
    assert receipt["screenshots"]["available_sequences"] == [0, 8]
    for row in receipt["files"]:
        raw = (root / row["path"]).read_bytes()
        assert (row["sha256"], row["bytes"]) == (hashlib.sha256(raw).hexdigest(), len(raw))
    projection, assets = evidence.collect_saved_projection_assets(
        root, receipt, trace_offset=1, trace_limit=1, frame_sequences=[0, 1, 8]
    )
    assert projection["trace"]["rows"] == [{"source_sequence": 1, "saved_marker": "registered-A"}]
    assert projection["screenshots"][1] == {
        "sequence": 1,
        "available": False,
        "reason": "not_saved",
    }
    assert assets == {
        "source-manifest.json": (root / "manifest.json").read_bytes(),
        "summary.json": (root / "summary.json").read_bytes(),
        "frame-000000.png": _PNG,
        "frame-000008.png": _PNG,
    }


@pytest.mark.parametrize("name", ["trace.jsonl", "summary.json", "frames/000000.png"])
def test_preexisting_saved_source_drift_is_rejected(authored_offline_bundle, name):
    receipt = evidence.capture_saved_run(authored_offline_bundle, _ATTEMPT, None).receipt
    source = authored_offline_bundle / name
    source.write_bytes(source.read_bytes() + b" ")
    with pytest.raises(evidence.SavedRunEvidenceConflict):
        evidence.project_saved_run(authored_offline_bundle, receipt, frame_sequences=[0])


@pytest.mark.parametrize("collect_assets", [False, True], ids=["d07-view", "d08-assets"])
@pytest.mark.parametrize("same_length", [False, True], ids=["changed-size", "same-size"])
def test_projection_never_returns_unregistered_trace_after_capture(
    authored_offline_bundle, monkeypatch, collect_assets, same_length
):
    root = authored_offline_bundle
    receipt = evidence.capture_saved_run(root, _ATTEMPT, None).receipt
    capture = evidence.capture_saved_run
    captured_calls = []
    original = (root / "trace.jsonl").read_bytes()
    replacement = (
        original.replace(b"registered-A", b"registered-B")
        if same_length
        else _json_bytes({"source_sequence": 0, "saved_marker": "UNREGISTERED-B"})
    )
    assert replacement != original
    assert (len(replacement) == len(original)) is same_length

    def capture_then_replace_trace(*args, **kwargs):
        result = capture(*args, **kwargs)
        captured_calls.append(result.receipt["registration_sha256"])
        (root / "trace.jsonl").write_bytes(replacement)
        return result

    monkeypatch.setattr(evidence, "capture_saved_run", capture_then_replace_trace)
    try:
        if collect_assets:
            projection, _ = evidence.collect_saved_projection_assets(root, receipt)
        else:
            projection = evidence.project_saved_run(root, receipt)
    except ValueError:
        # Rejecting drift or serving already verified bytes A is acceptable.
        assert captured_calls
        return
    assert captured_calls
    assert projection["trace"]["rows"] == [
        {"source_sequence": 0, "saved_marker": "registered-A"},
        {"source_sequence": 1, "saved_marker": "registered-A"},
    ], "trace B must not be projected under the original registered receipt A"
    assert projection["trace"]["available_range"]["end_exclusive"] == receipt["trace"]["rows"]


@pytest.mark.parametrize(
    ("field_path", "replacement"),
    [
        (("schema_version",), True),
        (("attempt_denominator_contribution",), True),
        (("source_manifest", "schema_version"), 2.0),
        (("producer", "real_client_result"), 0),
        (("operations_performed", "model_calls"), False),
        (("screenshots", "final_png_available"), 1),
    ],
)
def test_registration_rejects_json_type_changes_that_python_treats_as_equal(
    authored_offline_bundle, field_path, replacement
):
    original = evidence.capture_saved_run(authored_offline_bundle, _ATTEMPT, None).receipt
    modified = copy.deepcopy(original)
    target = modified
    for field in field_path[:-1]:
        target = target[field]
    target[field_path[-1]] = replacement
    assert modified == original
    assert canonical_json(modified) != canonical_json(original)
    assert modified["registration_sha256"] == original["registration_sha256"]
    with pytest.raises(evidence.SavedRunEvidenceConflict):
        evidence.validate_registration(authored_offline_bundle, modified)


@pytest.mark.parametrize(
    ("field", "key", "replacement"),
    [
        ("producer", "real_client_result", True),
        ("source_manifest", "sha256", "0" * 64),
        ("result", "status", "taken_over"),
    ],
)
def test_projection_return_is_detached_from_registered_receipt(
    authored_offline_bundle, field, key, replacement
):
    receipt = evidence.capture_saved_run(authored_offline_bundle, _ATTEMPT, None).receipt
    original = copy.deepcopy(receipt)
    projection = evidence.project_saved_run(authored_offline_bundle, receipt)
    projection[field][key] = replacement
    assert receipt == original
    evidence.validate_registration(authored_offline_bundle, receipt)


@pytest.mark.parametrize("change_input", [False, True], ids=["output-to-input", "input-to-output"])
def test_capture_submission_context_is_an_independent_snapshot(
    authored_offline_bundle, change_input
):
    context = copy.deepcopy(_AUTHORED_CONTEXT)
    captured = evidence.capture_saved_run(authored_offline_bundle, _ATTEMPT, context)
    original_receipt = copy.deepcopy(captured.receipt)
    original_context = copy.deepcopy(context)
    if change_input:
        context["selection"]["config"]["seed"] = 99
        assert captured.receipt == original_receipt
        assert captured.receipt_json == canonical_json(captured.receipt)
    else:
        captured.receipt["submission_context"]["selection"]["config"]["seed"] = 99
        assert context == original_context


@pytest.mark.parametrize(
    ("context", "expected_sha256"),
    [
        (None, "bd38c74dd7420309a203e8e8647a5c082b8669615e988a467e8f7375c022ed3f"),
        (
            _AUTHORED_CONTEXT,
            "26be5591654c26861c8954f8e77acf47fd745a347dc5a493b7f80682fabb28e2",
        ),
    ],
    ids=["unknown-context", "captured-context"],
)
def test_valid_schema_one_receipt_bytes_match_before_fix_baseline(
    authored_offline_bundle, context, expected_sha256
):
    # These hashes were measured from the authored fixture before any repair,
    # at saved_run_evidence.py SHA 11a88bacb617e89806de496d14332920a4ec6c010dc193d6e5bf934c744acda3.
    captured = evidence.capture_saved_run(authored_offline_bundle, _ATTEMPT, copy.deepcopy(context))
    assert captured.receipt["schema_version"] == 1
    assert hashlib.sha256(captured.receipt_json.encode("utf-8")).hexdigest() == expected_sha256
    evidence.validate_registration(authored_offline_bundle, captured.receipt)
