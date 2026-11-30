"""Independently exercise the prediction/scoring snapshot boundary.

Only authored fixture pixels are used. The source change occurs after complete
prediction verification and before benchmark source acquisition; neither model
inference nor a game recording is involved.
"""

import hashlib
import json

import pytest
from test_recording_actor_continuity import saved as saved

import maple_vision.recording_actor_continuity as continuity_module
from maple_vision.catalog import canonical_json
from maple_vision.recording_actor_continuity import (
    analyze_recording_actor_continuity,
    benchmark_recording_actor_continuity,
)
from maple_vision.recording_actor_evaluation import _labels
from maple_vision.recordings import _validated_manifest


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("change", ["raw_bytes_only", "source_and_reference_session"])
def test_scoring_snapshot_must_match_the_already_verified_prediction(
    saved, tmp_path, monkeypatch, change
):
    recording, replay, labels, detector = saved
    prediction_path = tmp_path / "prediction.json"
    analyze_recording_actor_continuity(recording, replay, prediction_path)
    verify = continuity_module.verify_recording_actor_continuity
    changed = []

    def replace_after_verification(*args):
        prediction = verify(*args)
        manifest_path = recording / "manifest.json"
        original_raw = manifest_path.read_bytes()
        assert _sha(original_raw) == prediction["input_hashes"]["manifest_sha256"]
        manifest = json.loads(original_raw)
        original_session = manifest["session_id"]

        if change == "raw_bytes_only":
            # The JSON value and source identity remain identical, but the
            # verified input bytes no longer match the second snapshot.
            manifest_path.write_bytes(original_raw + b" \n")
        else:
            # Both replacement manifest and independent reference are valid
            # in isolation. Unchanged pixels/times must not hide the new
            # provenance/session from the prediction/source binding.
            manifest["source_uri"] = "urn:authored:replaced-after-prediction"
            identity = {key: value for key, value in manifest.items() if key != "session_id"}
            manifest["session_id"] = _sha(canonical_json(identity).encode("utf-8"))
            manifest_path.write_text(canonical_json(manifest) + "\n", encoding="utf-8")
            reference = json.loads(labels.read_bytes())
            reference["session_id"] = manifest["session_id"]
            reference["manifest_sha256"] = _sha(canonical_json(manifest).encode("utf-8"))
            labels.write_text(canonical_json(reference) + "\n", encoding="utf-8")
            assert manifest["session_id"] != original_session
            assert prediction["source"]["session_id"] == original_session

        # Rule out a malformed replacement as the reason for rejection.
        validated = _validated_manifest(recording)
        assert validated == manifest
        _labels(labels.read_bytes(), validated)
        assert _sha(manifest_path.read_bytes()) != prediction["input_hashes"]["manifest_sha256"]
        changed.append(change)
        return prediction

    monkeypatch.setattr(
        continuity_module, "verify_recording_actor_continuity", replace_after_verification
    )
    output = tmp_path / "must-not-publish.json"
    with pytest.raises(ValueError, match="verified prediction (manifest|source)"):
        benchmark_recording_actor_continuity(recording, replay, prediction_path, labels, output)

    assert changed == [change]
    assert not output.exists()
    assert detector.calls == 10
