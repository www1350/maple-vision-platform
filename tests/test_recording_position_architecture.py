"""Pure architecture-audit contracts with native entry stopped by a stub.

No model construction, training, native geometry audit or published acceptance
report is performed by these tests. Callback rows are explicitly simulated.
"""

import importlib.util
import sys
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest
import yaml
from test_recording_collection_input import _make_collection

from maple_vision.recording_canvas_inputs import (
    materialize_collection_canvas_inputs,
    materialize_collection_position_inputs,
)

SCRIPT = Path(__file__).parents[1] / "scripts/audit_recording_position_architecture.py"
SPEC = importlib.util.spec_from_file_location("position_architecture_contract_test", SCRIPT)
assert SPEC and SPEC.loader
audit = importlib.util.module_from_spec(SPEC)
sys.path.insert(0, str(SCRIPT.parent))
try:
    SPEC.loader.exec_module(audit)
finally:
    sys.path.pop(0)


@pytest.fixture(scope="module")
def authored_inputs(tmp_path_factory):
    root = tmp_path_factory.mktemp("position-architecture-inputs")
    collection, _, _, _, _ = _make_collection(root, empty_samples=((0, 1),))
    derived = root / "position"
    receipt = materialize_collection_position_inputs(collection, derived)
    config = root / "fixed-model.yaml"
    config.write_text(yaml.safe_dump(audit.EXPECTED_CONFIG), encoding="utf-8")
    return collection, derived, receipt, config


def test_target_inventory_includes_every_slot_and_negative_view(authored_inputs):
    _, root, receipt, _ = authored_inputs
    rows = audit.variant_target_rows(root, receipt)
    assert len(rows) == 11
    assert sum(len(row) for row in rows) == 12
    assert sum(len(row) == 0 for row in rows) == 5
    assert all(row.dtype == np.float32 and row.shape[1] == 5 for row in rows)
    assert audit.input_inventory(receipt) == {
        "base_frames": 3,
        "base_split_counts": {"train": 2, "val": 1},
        "variant_frames": 11,
        "variant_split_counts": {"train": 10, "val": 1},
        "base_loader_order_sha256": receipt["base_loader_order_sha256"],
    }


def test_direct_float32_loss_oracle_omits_legacy_format_roundtrip():
    normalized = np.array(
        [
            [0.2171875, 0.215625, 0.003125, 0.00625],
            [0.36601737, 0.4486735, 0.063687235, 0.44235673],
        ],
        dtype=np.float32,
    )
    before = normalized.tobytes()
    actual = audit.independent_loss_boxes(normalized)
    # These IEEE754 encodings distinguish direct scaling from the old
    # xywh->xyxy->xywh->normalize route: second-row y1 differs by one ULP.
    assert actual.view(np.uint32).tolist() == [
        [1121766604, 1121556890, 1121976320, 1121976320],
        [1126897874, 1122563195, 1129034864, 1135311721],
    ]
    assert normalized.tobytes() == before
    assert audit.independent_loss_boxes(np.empty((0, 4))).shape == (0, 4)


@pytest.mark.parametrize(
    "value", [np.zeros(4), np.zeros((1, 5)), np.zeros((1, 1, 4)), [[0, 0, 1, float("nan")]]]
)
def test_direct_target_oracle_rejects_malformed_shape_or_nonfinite(value):
    with pytest.raises(ValueError):
        audit.independent_loss_boxes(value)


def simulated_callbacks(receipt):
    observations, records, calls = [], [], []
    for variant in receipt["variants"]:
        observations.append(
            {
                **{
                    key: variant[key]
                    for key in (
                        "variant_id",
                        "base_sample_id",
                        "sample_id",
                        "slot_id",
                        "split",
                        "objects",
                    )
                },
                "native_target_shape": [variant["objects"], 6],
                "native_loss_shape": [variant["objects"], 5],
                "independent_loss_targets_agree": True,
            }
        )
        calls.append(
            {"variant_id": variant["variant_id"], "object_id": None, "operation": "loss_preprocess"}
        )
        for target in variant["targets"]:
            identity = {"variant_id": variant["variant_id"], "object_id": target["object_id"]}
            records.append(identity)
            calls.append({**identity, "operation": "select_candidates_in_gts"})
            calls.extend([{**identity, "operation": "bbox2dist"} for _ in range(2)])
    return observations, records, calls


def test_simulated_callback_contract_covers_all_targets_and_empty_variants(authored_inputs):
    receipt = authored_inputs[2]
    observations, records, callbacks = simulated_callbacks(receipt)
    audit.validate_native_inventory(receipt, observations, records, callbacks)
    assert len(observations) == 11 and len(records) == 12
    assert len(callbacks) == 11 + 3 * 12


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_empty",
        "missing_object",
        "duplicate_callback",
        "wrong_slot",
        "extra_operation",
        "empty_target_shape",
    ],
)
def test_simulated_callback_missing_duplicate_or_wrong_slot_fails(authored_inputs, mutation):
    receipt = authored_inputs[2]
    observations, records, callbacks = simulated_callbacks(receipt)
    if mutation == "missing_empty":
        observations = [item for item in observations if item["objects"]]
    elif mutation == "missing_object":
        records.pop()
    elif mutation == "duplicate_callback":
        callbacks.append(deepcopy(callbacks[0]))
    elif mutation == "wrong_slot":
        observations[0]["slot_id"] = "invalid"
    elif mutation == "extra_operation":
        callbacks.append({**callbacks[0], "operation": "image_forward"})
    elif mutation == "empty_target_shape":
        item = next(item for item in observations if not item["objects"])
        item["native_loss_shape"] = [1, 5]
    with pytest.raises(ValueError):
        audit.validate_native_inventory(receipt, observations, records, callbacks)


def test_run_validates_inputs_before_entering_native_stub_without_publishing(
    authored_inputs, tmp_path, monkeypatch
):
    collection, derived, _, config = authored_inputs
    calls = []

    @contextmanager
    def stopped_native(directory):
        calls.append(str(directory))
        raise RuntimeError("pure test stops before native construction")
        yield  # pragma: no cover

    monkeypatch.setattr(audit, "_offline_runtime", stopped_native)
    output = tmp_path / "not-created/audit.json"
    with pytest.raises(RuntimeError, match="pure test stops"):
        audit.run(collection, derived, config, output)
    assert len(calls) == 1
    assert not output.parent.exists()


def test_existing_output_is_never_reused_or_overwritten(tmp_path, monkeypatch):
    output = tmp_path / "audit.json"
    output.write_bytes(b"prior immutable result")

    def forbidden(*args, **kwargs):
        pytest.fail("existing-output refusal reached input/native validation")

    monkeypatch.setattr(audit, "validate_recording_collection", forbidden)
    monkeypatch.setattr(audit, "_offline_runtime", forbidden)
    with pytest.raises(FileExistsError):
        audit.run(
            tmp_path / "absent", tmp_path / "absent-input", tmp_path / "absent-config", output
        )
    assert output.read_bytes() == b"prior immutable result"


def test_wrong_architecture_rejected_before_any_input_or_native_operation(tmp_path, monkeypatch):
    config = tmp_path / "different.yaml"
    changed = deepcopy(audit.EXPECTED_CONFIG)
    changed["reg_max"] = 8
    config.write_text(yaml.safe_dump(changed), encoding="utf-8")

    def forbidden(*args, **kwargs):
        pytest.fail("wrong architecture reached input/native validation")

    monkeypatch.setattr(audit, "validate_recording_collection", forbidden)
    monkeypatch.setattr(audit, "_offline_runtime", forbidden)
    with pytest.raises(ValueError, match="only the one selected"):
        audit.run(tmp_path / "absent", tmp_path / "absent-input", config, tmp_path / "audit.json")


def test_old_centered_receipt_cannot_impersonate_all_variant_audit(authored_inputs, tmp_path):
    collection = authored_inputs[0]
    output = tmp_path / "old-center"
    receipt = materialize_collection_canvas_inputs(collection, output)
    with pytest.raises(ValueError, match="explicit input contract"):
        audit.variant_target_rows(output, receipt)
