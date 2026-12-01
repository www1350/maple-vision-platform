"""Independent allowlist and exact-clock checks for the exported D08 context."""

import copy
import hashlib
from fractions import Fraction

import pytest

from maple_vision import feedback_bundle as feedback
from maple_vision.catalog import canonical_json


def context():
    origin = 2**53 + 11
    source_start = 2**53
    frames = [
        {
            "source_id": hashlib.sha256(f"authored-frame-{sequence}".encode()).hexdigest(),
            "sequence": sequence,
            "source_frame_index": str(source_start + sequence),
            "timestamp_ms": str(round(Fraction(sequence, 90_000) * 1000)),
            "pts": str(origin + sequence),
        }
        for sequence in range(9984, 10000)
    ]
    return {
        "context_scope": "acceptance_record_and_recording_projection",
        "ledger_id": "a" * 32,
        "ledger_revision": 0,
        "plan_sha256": "b" * 64,
        "binding_sha256": "c" * 64,
        "entry_revisions": [],
        "saved_run_projection_ids": [],
        "recording_projection": {
            "projection_id": "d" * 64,
            "session_id": "e" * 64,
            "source_manifest_sha256": "f" * 64,
            "capture_sha256": "1" * 64,
            "frame_count": 10000,
            "source_start_frame": str(source_start),
            "projection_range": {"start": 9984, "end_exclusive": 10000},
            "included_ranges": [{"start": 9984, "end_exclusive": 10000}],
            "omitted_ranges": [{"start": 0, "end_exclusive": 9984}],
            "timing": {
                "accuracy": "source_pts",
                "timebase": "video_presentation_ticks",
                "fps": None,
                "video_clock": {"stream_index": 0, "numerator": 1, "denominator": 90_000},
                "session_origin": {
                    "sequence": 0,
                    "source_frame_index": str(source_start),
                    "timestamp_ms": "0",
                    "pts": str(origin),
                },
            },
            "frames": frames,
        },
    }


def test_sixteen_exact_large_integer_mappings_fit_original_context_budget_and_detach():
    supplied = context()
    assert len(canonical_json(supplied).encode()) < feedback.MAX_CONTEXT_BYTES == 8192
    result = feedback._context(supplied)
    assert result == supplied
    assert len({row["timestamp_ms"] for row in result["recording_projection"]["frames"]}) < 16
    supplied["recording_projection"]["frames"][0]["pts"] = "0"
    assert result == context()


@pytest.mark.parametrize(
    "change",
    [
        lambda row: row["frames"][0].update(pts=2**53 + 11),
        lambda row: row["frames"][0].update(timestamp_ms=111),
        lambda row: row["frames"][0].update(source_frame_index=2**53 + 9984),
        lambda row: row["frames"][0].update(source_frame_index="09007199254750976"),
        lambda row: row["frames"][0].update(
            pts=row["timing"]["session_origin"]["pts"], timestamp_ms="0"
        ),
        lambda row: row["frames"][1].update(pts=row["frames"][0]["pts"]),
        lambda row: row["frames"][1].update(source_id=row["frames"][0]["source_id"]),
        lambda row: row["frames"][0].update(sequence=True),
        lambda row: row["timing"]["video_clock"].update(numerator=True),
        lambda row: row["timing"]["video_clock"].update(denominator=90_000.0),
        lambda row: row["timing"]["video_clock"].update(stream_index=False),
        lambda row: row["timing"]["session_origin"].update(sequence=False),
        lambda row: row["timing"].update(fps=20),
        lambda row: row["timing"].update(timebase="invented_timing"),
        lambda row: row.update(source_name="private-nickname.mp4"),
        lambda row: row.update(source_uri="file:///private.mp4"),
        lambda row: row["frames"].pop(),
        lambda row: row["included_ranges"][0].update(start=9983),
        lambda row: row["omitted_ranges"][0].update(start=False),
    ],
)
def test_recording_context_rejects_type_aliases_private_fields_and_forged_time(change):
    supplied = context()
    change(supplied["recording_projection"])
    with pytest.raises(ValueError):
        feedback._context(supplied)


def test_recording_context_cannot_bypass_original_eight_kibibyte_budget():
    supplied = context()
    supplied["ledger_revision"] = 10000
    supplied["entry_revisions"] = list(range(1000, 2024))
    assert len(canonical_json(supplied).encode()) > feedback.MAX_CONTEXT_BYTES
    with pytest.raises(ValueError, match="feedback context exceeds"):
        feedback._context(supplied)


@pytest.mark.parametrize("change", ["missing", "text"])
def test_recording_frame_mapping_must_refer_to_actual_selected_png_entries(change):
    supplied = context()
    entries = [
        {"source_id": row["source_id"], "kind": "png"}
        for row in supplied["recording_projection"]["frames"]
    ]
    feedback._context_sources(supplied, entries)
    if change == "missing":
        entries.pop()
    else:
        entries[0]["kind"] = "text"
    with pytest.raises(feedback.FeedbackConflict):
        feedback._context_sources(supplied, entries)


def test_original_context_schemas_remain_exact_and_do_not_acquire_recording_fields():
    plain = {
        key: value
        for key, value in context().items()
        if key not in {"recording_projection", "saved_run_projection_ids"}
    }
    plain["context_scope"] = "acceptance_record_only"
    assert feedback._context(plain) == plain
    run = copy.deepcopy(plain)
    run.update(
        context_scope="acceptance_record_and_saved_run_projection",
        saved_run_projection_ids=["2" * 64],
    )
    assert feedback._context(run) == run
    assert feedback._context(None) is None
