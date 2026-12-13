"""Self-authored fixtures only; similarity screening is not model evaluation."""

import hashlib
import json

from PIL import Image

from maple_vision.catalog import canonical_json
from maple_vision.recording_similarity import (
    channel_difference,
    sample_indices,
    screen_recording_similarity,
    thumbnail,
)
from maple_vision.recordings import import_recording


def digest(data):
    return hashlib.sha256(data).hexdigest()


def test_sampling_endpoints_and_integer_distance():
    assert sample_indices(1) == [0]
    assert sample_indices(4) == [0, 1, 2, 3]
    indices = sample_indices(2197)
    assert len(indices) == len(set(indices)) == 16
    assert indices[0] == 0 and indices[-1] == 2196
    base = thumbnail(64, 48, bytes([20, 30, 40]) * (64 * 48))
    close = thumbnail(64, 48, bytes([23, 33, 43]) * (64 * 48))
    assert len(base) == 192
    assert channel_difference(base, close) == 3 * 192


def test_cross_split_candidates_and_full_denominator(tmp_path):
    rows = []
    roots = {}
    for name, split, values in (
        ("dev", "train", [20, 21, 200]),
        ("held", "test", [22, 23, 150]),
    ):
        source = tmp_path / (name + "-private")
        source.mkdir()
        for i, value in enumerate(values):
            Image.new("RGB", (64, 48), (value,) * 3).save(source / f"{i}.png")
        root = roots[name] = tmp_path / name
        import_recording(
            source,
            root,
            source_uri="urn:self:similarity-screen",
            permission="self_authored",
            license="CC0-1.0",
            fps=10,
        )
        raw = (root / "manifest.json").read_bytes()
        rows.append(
            {
                "window_id": name,
                "split": split,
                "capture_session": name,
                "scene_group": name,
                "development_exposed": split != "test",
                "source_sha256": json.loads(raw)["source_sha256"],
                "manifest_file_sha256": digest(raw),
            }
        )
    plan = tmp_path / "plan.json"
    raw = canonical_json(
        {
            "schema_version": 1,
            "kind": "recording_holdout_plan",
            "domain": "authored_fixture",
            "windows": rows,
        }
    ).encode()
    plan.write_bytes(raw)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    report = screen_recording_similarity(plan, roots, plan_sha256=digest(raw))
    assert report["sampled_cross_split_pairs_compared"] == 9
    assert report["candidate_pair_count"] == 4
    assert report["candidate_pairs"][0]["channel_difference_sum"] == 192
    assert report["coverage"][0]["sampled_source_frames"] == [0, 1, 2]
    assert report["exhaustive_near_duplicate_exclusion"] is False
    assert report["independent_holdout_claimed"] is False
    assert report["ready_for_user_acceptance"] is False
    assert "private" not in canonical_json(report)
    assert {p: p.read_bytes() for p in before} == before
