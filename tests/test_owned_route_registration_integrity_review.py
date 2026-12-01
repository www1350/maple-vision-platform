"""Independent review of the 2026-12-01 01:17:45 UTC candidate snapshot.

All fixtures are authored sealed-byte engineering data.  They never execute a
route, simulator, replay, model, OCR process, or external client.  These checks
do not establish actual task performance or user acceptance.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
from pathlib import Path

import pytest

from maple_vision import owned_route_evidence as evidence
from maple_vision.catalog import canonical_json

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
_ATTEMPT = "1" * 32


def _json_bytes(value: object) -> bytes:
    return (canonical_json(value) + "\n").encode("utf-8")


@pytest.fixture
def sealed_authored_route(tmp_path: Path, monkeypatch) -> Path:
    # Isolate module constants so the alias counterexamples cannot contaminate
    # later tests.  Their mutation is the behavior under review, not a fixture.
    monkeypatch.setattr(evidence, "PRODUCER", copy.deepcopy(evidence.PRODUCER))
    monkeypatch.setattr(evidence, "_ZERO_OPERATIONS", copy.deepcopy(evidence._ZERO_OPERATIONS))
    monkeypatch.setattr(evidence, "_DERIVED_NAMESPACE", copy.deepcopy(evidence._DERIVED_NAMESPACE))
    root = tmp_path / "authored-route"
    root.mkdir()
    (root / "frames").mkdir()
    evidence.write_attempt_identity(root, _ATTEMPT)
    for name in (
        "initial-state.json",
        "runtime-config.json",
        "map-pack.json",
        "class-package.json",
        "input-bindings.json",
        "input-binding-confirmation.json",
        "final-state.json",
    ):
        (root / name).write_bytes(_json_bytes({"authored_engineering_fixture": True}))
    (root / "trace.jsonl").write_bytes(
        _json_bytes({"source_sequence": 0, "saved_marker": "registered-A"})
        + _json_bytes({"source_sequence": 1, "saved_marker": "registered-A"})
    )
    (root / "frames/000000.png").write_bytes(_PNG)
    (root / "final.png").write_bytes(_PNG)
    (root / "preview.gif").write_bytes(b"GIF89a-authored-sealed-bytes")
    summary = {
        "schema_version": 2,
        "scope": "project_owned_live_closed_loop_execution",
        "attempt_id": _ATTEMPT,
        "producer": copy.deepcopy(evidence.PRODUCER),
        "status": "taken_over",
        "reason": "authored_engineering_fixture",
    }
    (root / "summary.json").write_bytes(_json_bytes(summary))
    (root / "player-review.json").write_bytes(
        _json_bytes(
            {
                "schema_version": 3,
                "scope": "project_owned_live_synthetic_route",
                "attempt_id": _ATTEMPT,
                "producer": copy.deepcopy(evidence.PRODUCER),
                "execution": summary,
                "status": "taken_over",
                "evidence_manifest": "evidence-manifest.json",
            }
        )
    )
    evidence.seal_owned_live_route(root, _ATTEMPT, "taken_over")
    assert evidence.verify_owned_live_route_evidence(root)["verified"] is True
    return root


def test_capture_and_projection_retain_exact_authored_saved_bytes(sealed_authored_route):
    root = sealed_authored_route
    captured = evidence.capture_owned_route(root)
    receipt = captured.receipt
    assert receipt["attempt_id"] == _ATTEMPT
    assert receipt["attempt_denominator_contribution"] == 1
    assert receipt["producer"]["real_client_result"] is False
    assert receipt["execution_context"] is None
    assert receipt["trace"]["rows"] == 2
    assert receipt["screenshots"]["available_sequences"] == [0]
    for name, raw in captured.files.items():
        assert raw == (root / name).read_bytes()
    assert (
        receipt["source_manifest"]["sha256"]
        == hashlib.sha256(captured.files["evidence-manifest.json"]).hexdigest()
    )
    projection, assets = evidence.collect_owned_route_projection_assets(
        root, receipt, trace_offset=1, trace_limit=1, frame_sequences=[0, 1]
    )
    assert projection["trace"]["rows"] == [{"source_sequence": 1, "saved_marker": "registered-A"}]
    assert projection["screenshots"][1] == {
        "sequence": 1,
        "available": False,
        "reason": "not_saved",
    }
    assert assets == {
        "source-manifest.json": captured.files["evidence-manifest.json"],
        "summary.json": captured.files["summary.json"],
        "frame-000000.png": _PNG,
    }


@pytest.mark.parametrize(
    "kwargs",
    [
        {"trace_offset": -1},
        {"trace_offset": True},
        {"trace_limit": 0},
        {"trace_limit": 65},
        {"trace_limit": True},
        {"frame_sequences": list(range(17))},
        {"frame_sequences": [True]},
        {"frame_sequences": [0, 0]},
        {"frame_sequences": [1000000]},
    ],
)
def test_projection_rejects_invalid_bounded_requests(sealed_authored_route, kwargs):
    receipt = evidence.capture_owned_route(sealed_authored_route).receipt
    with pytest.raises(ValueError):
        evidence.project_owned_route(sealed_authored_route, receipt, **kwargs)


@pytest.mark.parametrize("name", ["trace.jsonl", "summary.json", "frames/000000.png"])
def test_existing_source_drift_is_rejected_before_projection(sealed_authored_route, name):
    receipt = evidence.capture_owned_route(sealed_authored_route).receipt
    changed = sealed_authored_route / name
    changed.write_bytes(changed.read_bytes() + b" ")
    with pytest.raises(ValueError):
        evidence.project_owned_route(sealed_authored_route, receipt, frame_sequences=[0])


@pytest.mark.parametrize("collect_assets", [False, True], ids=["d07-view", "d08-assets"])
@pytest.mark.parametrize("same_length", [False, True], ids=["changed-size", "same-size"])
def test_projection_never_returns_unregistered_trace_after_capture(
    sealed_authored_route, monkeypatch, collect_assets, same_length
):
    root = sealed_authored_route
    receipt = evidence.capture_owned_route(root).receipt
    capture = evidence.capture_owned_route
    captured_calls = []
    original_trace = (root / "trace.jsonl").read_bytes()
    replacement = (
        original_trace.replace(b"registered-A", b"registered-B")
        if same_length
        else _json_bytes({"source_sequence": 0, "saved_marker": "UNREGISTERED-B"})
    )
    assert replacement != original_trace
    assert (len(replacement) == len(original_trace)) is same_length

    def capture_then_replace_trace(path):
        result = capture(path)
        captured_calls.append(result.receipt["registration_sha256"])
        (root / "trace.jsonl").write_bytes(replacement)
        return result

    monkeypatch.setattr(evidence, "capture_owned_route", capture_then_replace_trace)
    try:
        if collect_assets:
            projection, _ = evidence.collect_owned_route_projection_assets(root, receipt)
        else:
            projection = evidence.project_owned_route(root, receipt)
    except ValueError:
        # Rejection of drift is valid; use of the already verified snapshot A
        # would also be valid.  Presenting B under A's receipt is never valid.
        assert captured_calls
        return
    assert captured_calls
    assert projection["trace"]["rows"] == [
        {"source_sequence": 0, "saved_marker": "registered-A"},
        {"source_sequence": 1, "saved_marker": "registered-A"},
    ], "trace bytes changed after capture but were presented under the original receipt"
    assert projection["trace"]["available_range"]["end_exclusive"] == receipt["trace"]["rows"]


@pytest.mark.parametrize(
    ("field_path", "replacement"),
    [
        (("schema_version",), True),
        (("attempt_denominator_contribution",), True),
        (("source_manifest", "schema_version"), True),
        (("producer", "real_client_result"), 0),
        (("operations_performed", "model_calls"), False),
        (("screenshots", "final_png_available"), 1),
    ],
)
def test_registration_rejects_changed_json_types_despite_python_numeric_equality(
    sealed_authored_route, field_path, replacement
):
    original = evidence.capture_owned_route(sealed_authored_route).receipt
    modified = copy.deepcopy(original)
    target = modified
    for field in field_path[:-1]:
        target = target[field]
    target[field_path[-1]] = replacement
    assert modified == original  # Exposes exactly the Python equality hazard.
    assert canonical_json(modified) != canonical_json(original)
    assert modified["registration_sha256"] == original["registration_sha256"]
    with pytest.raises(evidence.OwnedRouteEvidenceConflict):
        evidence.validate_owned_route_registration(sealed_authored_route, modified)


@pytest.mark.parametrize("field", ["producer", "operations_performed"])
def test_mutating_a_returned_receipt_cannot_change_global_verification_contract(
    sealed_authored_route, field
):
    captured = evidence.capture_owned_route(sealed_authored_route)
    expected_producer = copy.deepcopy(evidence.PRODUCER)
    expected_operations = copy.deepcopy(evidence._ZERO_OPERATIONS)
    if field == "producer":
        captured.receipt[field]["real_client_result"] = True
    else:
        captured.receipt[field]["model_calls"] = 99
    assert evidence.PRODUCER == expected_producer, "returned receipt aliases global PRODUCER"
    assert evidence._ZERO_OPERATIONS == expected_operations, (
        "returned receipt aliases global operation counters"
    )
    # Existing valid sealed bytes must remain verifiable after a caller edits
    # its own receipt copy.
    assert evidence.verify_owned_live_route_evidence(sealed_authored_route)["verified"] is True


def test_projection_trace_rows_are_same_strict_json_as_captured_bytes(sealed_authored_route):
    captured = evidence.capture_owned_route(sealed_authored_route)
    projection = evidence.project_owned_route(sealed_authored_route, captured.receipt)
    assert projection["trace"]["rows"] == [
        json.loads(line) for line in captured.files["trace.jsonl"].splitlines()
    ]


@pytest.mark.parametrize(
    ("field", "key", "replacement"),
    [
        ("producer", "real_client_result", True),
        ("operations_performed_by_sealing", "model_calls", 99),
        ("derived_namespace", "part_of_sealed_execution", True),
    ],
)
def test_seal_return_is_detached_from_global_contract_and_saved_bytes(
    sealed_authored_route, field, key, replacement
):
    root = sealed_authored_route
    manifest_path = root / "evidence-manifest.json"
    manifest_path.unlink()
    returned = evidence.seal_owned_live_route(root, _ATTEMPT, "taken_over")
    saved_bytes = manifest_path.read_bytes()
    original_contract = copy.deepcopy(
        (evidence.PRODUCER, evidence._ZERO_OPERATIONS, evidence._DERIVED_NAMESPACE)
    )
    returned[field][key] = replacement
    assert (evidence.PRODUCER, evidence._ZERO_OPERATIONS, evidence._DERIVED_NAMESPACE) == (
        original_contract
    )
    assert manifest_path.read_bytes() == saved_bytes
    assert evidence.verify_owned_live_route_evidence(root)["verified"] is True


def test_verification_return_is_detached_from_global_contract(sealed_authored_route):
    result = evidence.verify_owned_live_route_evidence(sealed_authored_route)
    original = copy.deepcopy(evidence.PRODUCER)
    result["producer"]["real_client_result"] = True
    assert evidence.PRODUCER == original
    assert evidence.verify_owned_live_route_evidence(sealed_authored_route)["producer"] == original


@pytest.mark.parametrize(
    ("field", "key", "replacement"),
    [
        ("producer", "real_client_result", True),
        ("source_manifest", "sha256", "0" * 64),
        ("result", "status", "completed"),
    ],
)
def test_projection_return_is_detached_from_registered_receipt(
    sealed_authored_route, field, key, replacement
):
    receipt = evidence.capture_owned_route(sealed_authored_route).receipt
    original = copy.deepcopy(receipt)
    result = evidence.project_owned_route(sealed_authored_route, receipt)
    result[field][key] = replacement
    assert receipt == original
    evidence.validate_owned_route_registration(sealed_authored_route, receipt)


def test_review_execution_rejects_nested_bool_integer_alias_after_valid_resealing(
    sealed_authored_route,
):
    root = sealed_authored_route
    original_summary_bytes = (root / "summary.json").read_bytes()
    summary = json.loads(original_summary_bytes)
    review_path = root / "player-review.json"
    review = json.loads(review_path.read_bytes())
    review["execution"]["producer"]["real_client_result"] = 0
    assert review["execution"] == summary
    assert canonical_json(review["execution"]) != canonical_json(summary)
    review_path.write_bytes(_json_bytes(review))
    (root / "evidence-manifest.json").unlink()
    evidence.seal_owned_live_route(root, _ATTEMPT, "taken_over")
    assert (root / "summary.json").read_bytes() == original_summary_bytes
    with pytest.raises(ValueError, match="identities disagree"):
        evidence.capture_owned_route(root)
