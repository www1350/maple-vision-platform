"""Archive-level adversarial cases built from authored records, never private data."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import stat
import zipfile

import pytest

from maple_vision.catalog import canonical_json
from maple_vision.saved_text_geometry import audit_saved_actor_text_archive

ROOT = "actor-text-evidence-v1/"
PRIVATE_SENTINEL = "private-authored-marker-C:/Users/Example/nickname"
SOURCE_ID = "recording-window:" + PRIVATE_SENTINEL


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def encoded(value) -> bytes:
    return canonical_json(value).encode()


def digest(label: str) -> str:
    return sha(label.encode())


def native(*, conflict: bool) -> str:
    rows = [
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
    ]
    for level in range(1, 5):
        hierarchy = [1] * level + [0] * (5 - level)
        geometry = [20, 20, 50, 20] if level == 4 else [0, 0, 100, 60]
        rows.append("\t".join(map(str, [level, *hierarchy, *geometry, -1, ""])))
    rows.append(
        "\t".join(
            map(str, [5, 1, 1, 1, 1, 1, 19 if conflict else 24, 24, 11, 8, 80, PRIVATE_SENTINEL])
        )
    )
    return "\n".join(rows) + "\n"


def make_crop(box, index, *, conflict):
    raw = native(conflict=conflict)
    return {
        "caption_index": index,
        "bbox": box,
        "crop_bbox": box,
        "crop_rgb_sha256": digest("crop:" + str(box)),
        "processed_width": 100,
        "processed_height": 60,
        "processed_png_bytes": 123,
        "processed_rgb_sha256": digest("processed:" + str(box)),
        "processed_png_sha256": digest("png:" + str(box)),
        "raw_tsv": raw,
        "raw_tsv_sha256": sha(raw.encode()),
        "ocr_operational_success": True,
        "ocr_status": "invalid_tsv" if conflict else "success",
        "tsv_valid": not conflict,
        "native_argv": [PRIVATE_SENTINEL],
    }


def evidence(context, boxes, *, oracle, conflict):
    detections = [] if oracle else [{"class_id": "actor_body", "bbox": [5, 30, 15, 50]}]
    detections.extend({"class_id": "actor_caption", "bbox": box} for box in boxes)
    observation = {
        "sequence": context["source_sequence"],
        "timestamp_ms": context["timestamp_ms"],
        "source_id": context["source_id"],
        "detections": detections,
    }
    observation_hash = sha(encoded(observation))
    config = {"scale": 4, "border_pixels": 10}
    metadata = {"config": config, "config_sha256": sha(encoded(config))}
    context = {**context, "observation_sha256": observation_hash}
    return {
        "source_context": context,
        "observation": observation,
        "observation_sha256": observation_hash,
        "source_id": context["source_id"],
        "source_sequence": context["source_sequence"],
        "timestamp_ms": context["timestamp_ms"],
        "frame_rgb_sha256": context["frame_rgb_sha256"],
        "read_only": True,
        "actionable": False,
        "owner_identity_verified": False,
        "roles_inferred": False,
        "action_execution": "none",
        "identity_metadata": metadata,
        "identity_metadata_sha256": sha(encoded(metadata)),
        "caption_candidates": [
            make_crop(box, index if oracle else index + 1, conflict=conflict)
            for index, box in enumerate(boxes)
        ],
        "ocr_calls": len(boxes),
        "metadata_calls": int(bool(boxes)),
        "status": "saved_extraction_complete",
    }


def authored(*, double_primary=False, identical_bytes=False):
    name = "authored_group"
    parent = {
        "inputs": [
            {
                "recording_name": name,
                "source_sha256": digest("video"),
                "manifest_raw_sha256": digest("manifest"),
                "tracking_report_sha256": digest("tracking"),
                "tracks_sha256": digest("tracks"),
                "frames": [],
            }
        ]
    }
    group = parent["inputs"][0]
    bindings = {key: value for key, value in group.items() if key != "frames"}
    bindings["frames"] = []
    frames, references, oracles = [], [], []
    for index, sequence in enumerate((11, 12)):
        facts = {
            "sequence": index,
            "source_sequence": sequence,
            "timestamp_ms": index * 100,
            "pts": index * 3,
            "rgb_sha256": digest("RGB" + str(sequence)),
            "file_sha256": digest("PNG" + str(sequence)),
        }
        group["frames"].append(facts)
        context = {
            "schema_version": 1,
            "source_id": SOURCE_ID,
            "source_sha256": group["source_sha256"],
            "manifest_sha256": group["manifest_raw_sha256"],
            "source_sequence": sequence,
            "timestamp_ms": facts["timestamp_ms"],
            "frame_width": 100,
            "frame_height": 80,
            "frame_rgb_sha256": facts["rgb_sha256"],
        }
        box = [10, 20 + 20 * index, 30, 30 + 20 * index]
        primary_boxes = ([box, [40, 20, 60, 30]] if double_primary else [box]) if index == 0 else []
        primary = evidence(context, primary_boxes, oracle=False, conflict=True)
        if double_primary and identical_bytes and index == 0:
            primary["caption_candidates"][1]["processed_png_sha256"] = primary[
                "caption_candidates"
            ][0]["processed_png_sha256"]
        manual = {
            "line_id": "authored-line",
            "bbox_xyxy": box,
            "exact_text": None,
            "readability": "unreadable" if index == 0 else "occluded",
            "unique_nickname_verified": False,
            "notes": PRIVATE_SENTINEL,
        }
        references.append(
            {
                "original_video_sha256": group["source_sha256"],
                "recording_manifest_sha256": group["manifest_raw_sha256"],
                "source_sequence": sequence,
                "local_sequence": index,
                "timestamp_ms": facts["timestamp_ms"],
                "pts": facts["pts"],
                "png_sha256": facts["file_sha256"],
                "rgb_sha256": facts["rgb_sha256"],
                "width": 100,
                "height": 80,
                "unreviewed_background_is_negative": False,
                "groups": [{"lines": [manual]}],
            }
        )
        oracles.append(
            {
                "kind": "manual_line_crop_oracle",
                "source_sequence": sequence,
                "manual_line_mapping": [
                    {**manual, "caption_index": 0, "group_index": 0, "line_index": 0}
                ],
                "evidence": evidence(context, [box], oracle=True, conflict=index == 0),
                "included_in_primary_metrics": False,
                "role_or_transcription_passed_to_extractor": False,
            }
        )
        frames.append({**facts, "evidence": primary})
        bindings["frames"].append(
            {
                **facts,
                "png_sha256": facts["file_sha256"],
                "width": 100,
                "height": 80,
                "source_context": primary["source_context"],
                "observation_sha256": primary["observation_sha256"],
            }
        )
    reference_raw = encoded({"frames": references})
    for oracle in oracles:
        oracle["reference_sha256"] = sha(reference_raw)
    saved = {
        "source_sequences": [11, 12],
        "manifest_raw_sha256": group["manifest_raw_sha256"],
        "source": {"source_sha256": group["source_sha256"], "source_uri": PRIVATE_SENTINEL},
        "frames": frames,
    }
    files = {
        "input-bindings.json": encoded([bindings]),
        "reference/review.json": reference_raw,
        "primary/" + name + ".json": encoded(saved),
        "recomputed/" + name + ".json": encoded(saved),
        **{
            f"manual-line-oracle/{name}-{row['source_sequence']}.json": encoded(row)
            for row in oracles
        },
    }
    events = []

    def event(phase, stage, kind, **values):
        events.append(
            {
                "event_number": len(events) + 1,
                "phase": phase,
                "stage": stage,
                "event": kind,
                **values,
            }
        )

    serial = 0
    for phase in ("primary", "recompute", "oracle"):
        for index, frame in enumerate(frames):
            stage = (
                phase
                + "-"
                + name
                + ("-" + str(frame["source_sequence"]) if phase == "oracle" else "")
            )
            saved_evidence = oracles[index]["evidence"] if phase == "oracle" else frame["evidence"]
            identity = {"source_id": SOURCE_ID, "source_sequence": frame["source_sequence"]}
            event(phase, stage, "frame_started", **identity)
            calls = []
            if saved_evidence["metadata_calls"]:
                calls.append(("metadata_calls", None, b"authored native metadata", "version.txt"))
            calls.extend(
                ("ocr_calls", crop["processed_png_sha256"], crop["raw_tsv"].encode(), "tsv")
                for crop in saved_evidence["caption_candidates"]
            )
            for counter, png_hash, output, suffix in calls:
                serial += 1
                event(
                    phase,
                    stage,
                    "native_started",
                    native_id=serial,
                    counter=counter,
                    input_png_sha256=png_hash,
                    argv=[PRIVATE_SENTINEL],
                )
                path = f"native-output/{serial:04d}.{suffix}"
                files[path] = output
                event(
                    phase,
                    stage,
                    "native_completed",
                    native_id=serial,
                    output_file=path,
                    output_sha256=sha(output),
                )
            event(
                phase,
                stage,
                "frame_completed",
                **identity,
                **{key: saved_evidence[key] for key in ("ocr_calls", "metadata_calls", "status")},
            )
    files["events.jsonl"] = b"\n".join(encoded(row) for row in events) + b"\n"
    parent_raw = encoded(parent)
    scope = {
        "kind": "saved_actor_text_geometry_audit_protocol",
        "parent_experiment": {
            "protocol_sha256": sha(parent_raw),
            "amendment_sha256": digest("amendment"),
            "implementation_commit": "a" * 40,
        },
        "source_frames": {name: [11, 12]},
        "coverage": {
            "source_frames": 2,
            "primary_crop_records": 2 if double_primary else 1,
            "oracle_crop_records": 2,
            "reference_lines": 2,
            "recomputation_crop_records_for_identity_only": 2 if double_primary else 1,
        },
        "budgets": {
            **dict.fromkeys(
                (
                    "new_ocr_calls",
                    "new_model_calls",
                    "state_updates",
                    "selector_updates",
                    "observation_replays",
                    "native_version_queries",
                ),
                0,
            ),
            "actual_saved_data_audit_runs": 1,
        },
        "known_before_audit_from_closed_public_report": {
            "primary_parser_accepted": 0,
            "primary_parser_rejected": 2 if double_primary else 1,
            "oracle_parser_accepted": 1,
            "oracle_parser_rejected": 1,
            "word_rows_outside_native_parent_line": 3 if double_primary else 2,
            "maximum_processed_pixel_overhang": 1,
        },
    }
    receipt = {
        **scope["parent_experiment"],
        "source_commit": "a" * 40,
        "reference_sha256": sha(reference_raw),
        "execution_completed": True,
    }
    return {"files": files, "scope": scope, "parent": parent_raw, "receipt": receipt}


def pack(fixture, *, seal=True, additional=()):
    files = dict(fixture["files"])
    receipt = copy.deepcopy(fixture["receipt"])
    if seal or "files_sha256" not in receipt:
        receipt["files_sha256"] = {path: sha(raw) for path, raw in files.items()}
        fixture["receipt"]["files_sha256"] = receipt["files_sha256"]
    files["execution-receipt.json"] = encoded(receipt)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, raw in files.items():
            archive.writestr(ROOT + name, raw)
        for name, raw in additional:
            archive.writestr(name, raw)
    raw = stream.getvalue()
    fixture["scope"]["input_archive"] = {"sha256": sha(raw), "bytes": len(raw)}
    return raw


def run(fixture):
    return audit_saved_actor_text_archive(pack(fixture), fixture["scope"], fixture["parent"])


def edit_json(fixture, path, mutate):
    data = json.loads(fixture["files"][path])
    mutate(data)
    fixture["files"][path] = encoded(data)


def edit_events(fixture, mutate):
    events = [json.loads(line) for line in fixture["files"]["events.jsonl"].splitlines()]
    mutate(events)
    for index, event in enumerate(events, 1):
        event["event_number"] = index
    fixture["files"]["events.jsonl"] = b"\n".join(encoded(row) for row in events) + b"\n"


def test_full_authored_archive_keeps_denominators_unknown_pixels_and_null_text():
    result = run(authored())
    public = result["public_summary"]
    assert public["status"] == "completed"
    assert public["frame_count"] == 2
    assert public["channels"]["primary"]["crop_records"] == 1
    assert public["channels"]["oracle"]["crop_records"] == 2
    assert public["channels"]["primary"]["word_line_conflicts"] == 1
    assert public["channels"]["oracle"]["word_line_conflicts"] == 1
    assert public["recomputation_identity_only_crop_records"] == 1
    assert public["zero_caption_primary_frames"] == 1
    assert public["duplicate_input_groups"] == 1
    assert public["duplicate_input_records"] == 2
    assert public["reference"]["exact_text_nonnull"] == 0
    assert public["reference"]["text_accuracy"] is None
    assert public["reference"]["text_accuracy_denominator"] is None
    assert public["pixel_evidence"]["status"] == "unavailable_in_archive"
    assert not any(public["diagnostic_calls"].values())
    assert public["ready_for_user_acceptance"] is False
    assert public["native_tsv_semantics"] == "unsupported_or_unknown"
    assert public["archived_native_invocations"] == {
        "primary_ocr": 1,
        "oracle_ocr": 2,
        "recomputation_ocr_identity_only": 1,
        "metadata_version_queries": 4,
        "total": 8,
        "new_invocations_performed_by_this_audit": 0,
    }
    assert public["conflict_geometry"]["primary"] == {
        "word_rows": 1,
        "inside_processed_image": 1,
        "inside_content_excluding_padding": 1,
        "outside_processed_image": 0,
        "overlap_padding_inside_image": 0,
        "affine_containment_relation_preserved": 1,
        "positive_overhang_sides": {"left": 1, "top": 0, "right": 0, "bottom": 0},
        "counts_describe_saved_native_boxes_only": True,
    }
    assert public["manual_region_geometry"] == {
        "scope": "saved_primary_crops_vs_partial_manual_reference_boxes",
        "reference_line_records": 2,
        "contained_by_at_least_one_primary_crop": 1,
        "intersects_but_not_contained": 0,
        "no_primary_crop_intersection": 1,
        "pixel_content_verified": False,
        "detection_accuracy": None,
        "text_accuracy": None,
    }
    assert PRIVATE_SENTINEL not in canonical_json(public)
    assert PRIVATE_SENTINEL in canonical_json(result["private_diagnostic"])
    assert all(not row["source_pixels_verified"] for row in result["private_diagnostic"]["frames"])
    assert all(row["native_process_completed"] for row in result["private_diagnostic"]["records"])
    assert result["private_diagnostic"]["frames"][1]["manual_region_coverage"][0]["relations"] == []


def test_historical_difference_is_reported_without_tuning_or_changing_native_box():
    fixture = authored()
    fixture["scope"]["known_before_audit_from_closed_public_report"][
        "maximum_processed_pixel_overhang"
    ] = 12
    result = run(fixture)
    assert result["public_summary"]["status"] == "completed_with_historical_discrepancies"
    comparison = result["public_summary"]["historical_comparison"][
        "maximum_processed_pixel_overhang"
    ]
    assert comparison == {"historical": 12, "observed": 1, "matches": False}
    word = result["private_diagnostic"]["records"][0]["geometry"]["rows"][-1]
    assert word["signed_overhang"] == [1, -4, -40, -8]
    assert word["parent_line_bbox"] == [20, 20, 70, 40]


def test_identical_native_bytes_at_different_source_positions_use_explicit_saved_order():
    result = run(authored(double_primary=True, identical_bytes=True))
    records = [
        row for row in result["private_diagnostic"]["records"] if row["channel"] == "primary"
    ]
    assert [row["native_id"] for row in records] == [2, 3]
    assert [row["caption_order"] for row in records] == [0, 1]
    assert all(
        row["native_association_basis"] == "frozen_producer_caption_order" for row in records
    )
    assert all(row["equivalent_byte_native_ids_in_frame"] == [2, 3] for row in records)
    assert records[0]["crop_bbox"] != records[1]["crop_bbox"]
    assert (
        records[0]["geometry"]["rows"][-1]["unclipped_inverse_bbox_rational"]
        != records[1]["geometry"]["rows"][-1]["unclipped_inverse_bbox_rational"]
    )
    assert result["public_summary"]["duplicate_input_groups"] == 1
    assert result["public_summary"]["duplicate_input_records"] == 2


def test_swapped_native_inputs_cannot_be_rematched_to_crop_by_hash():
    fixture = authored(double_primary=True)

    def swap(events):
        first, second = [
            row for row in events if row["phase"] == "primary" and row.get("counter") == "ocr_calls"
        ]
        first["input_png_sha256"], second["input_png_sha256"] = (
            second["input_png_sha256"],
            first["input_png_sha256"],
        )

    edit_events(fixture, swap)
    with pytest.raises(ValueError, match="frozen native invocation order"):
        run(fixture)


def test_frame_cannot_complete_before_its_native_call_completes():
    fixture = authored()

    def swap(events):
        index = next(index for index, row in enumerate(events) if row["event"] == "frame_completed")
        events[index - 1], events[index] = events[index], events[index - 1]

    edit_events(fixture, swap)
    with pytest.raises(ValueError, match="frame completion"):
        run(fixture)


@pytest.mark.parametrize("changed", ["archive", "parent", "declared_size", "budget"])
def test_frozen_input_or_scope_drift_is_rejected(changed):
    fixture = authored()
    raw = pack(fixture)
    parent = fixture["parent"]
    if changed == "archive":
        raw += b"drift"
    elif changed == "parent":
        parent += b" "
    elif changed == "declared_size":
        fixture["scope"]["input_archive"]["bytes"] += 1
    else:
        fixture["scope"]["budgets"]["new_ocr_calls"] = 1
    with pytest.raises(ValueError):
        audit_saved_actor_text_archive(raw, fixture["scope"], parent)


def test_sealed_file_hash_is_checked_even_with_rebound_outer_archive():
    fixture = authored()
    pack(fixture)
    fixture["files"]["input-bindings.json"] += b" "
    raw = pack(fixture, seal=False)
    with pytest.raises(ValueError, match="sealed file"):
        audit_saved_actor_text_archive(raw, fixture["scope"], fixture["parent"])


@pytest.mark.parametrize(
    "path", ["primary/extra.json", "recomputed/extra.json", "manual-line-oracle/extra.json"]
)
def test_extra_channel_report_cannot_disappear_from_coverage(path):
    fixture = authored()
    fixture["files"][path] = b"{}"
    with pytest.raises(ValueError, match="extra or missing channel"):
        run(fixture)


@pytest.mark.parametrize(
    "path",
    [
        "primary/authored_group.json",
        "recomputed/authored_group.json",
        "manual-line-oracle/authored_group-12.json",
    ],
)
def test_missing_channel_report_fails_before_partial_result(path):
    fixture = authored()
    del fixture["files"][path]
    with pytest.raises(ValueError, match="extra or missing channel"):
        run(fixture)


def test_byte_only_recomputation_does_not_reserialize_to_hide_a_difference():
    fixture = authored()
    fixture["files"]["recomputed/authored_group.json"] += b" "
    with pytest.raises(ValueError, match="recomputation differs"):
        run(fixture)


@pytest.mark.parametrize(
    "field,value",
    [("source_id", "foreign"), ("source_sequence", 99), ("input_png_sha256", "f" * 64)],
)
def test_native_event_must_bind_to_same_stage_frame_and_processed_input(field, value):
    fixture = authored()

    def mutate(events):
        if field == "input_png_sha256":
            row = next(
                row
                for row in events
                if row["event"] == "native_started" and row["counter"] == "ocr_calls"
            )
            row[field] = value
        else:
            for row in events:
                if (
                    row["phase"] == "primary"
                    and row["event"] in {"frame_started", "frame_completed"}
                    and row["source_sequence"] == 11
                ):
                    row[field] = value

    edit_events(fixture, mutate)
    with pytest.raises(ValueError):
        run(fixture)


@pytest.mark.parametrize(
    "kind",
    [
        "omit_empty_frame",
        "extra_native",
        "duplicate_frame",
        "wrong_recompute_input",
        "wrong_counter",
        "native_failure",
    ],
)
def test_complete_native_ledger_cannot_drop_empty_frames_or_extra_calls(kind):
    fixture = authored()

    def mutate(events):
        if kind == "omit_empty_frame":
            events[:] = [
                row
                for row in events
                if not (row["phase"] == "primary" and row.get("source_sequence") == 12)
            ]
        elif kind == "duplicate_frame":
            frame_events = [
                copy.deepcopy(row)
                for row in events
                if row["phase"] == "primary" and row.get("source_sequence") == 12
            ]
            events.extend(frame_events)
        elif kind == "wrong_recompute_input":
            next(
                row
                for row in events
                if row["phase"] == "recompute" and row.get("counter") == "ocr_calls"
            )["input_png_sha256"] = "f" * 64
        elif kind == "wrong_counter":
            next(row for row in events if row["event"] == "frame_completed")["ocr_calls"] += 1
        elif kind == "native_failure":
            next(row for row in events if row["event"] == "native_completed")["event"] = (
                "native_failed"
            )
        else:
            start = copy.deepcopy(next(row for row in events if row.get("counter") == "ocr_calls"))
            complete = copy.deepcopy(
                next(
                    row
                    for row in events
                    if row["event"] == "native_completed" and row["native_id"] == start["native_id"]
                )
            )
            start["native_id"] = complete["native_id"] = 20
            path = "native-output/0020.tsv"
            fixture["files"][path] = fixture["files"][complete["output_file"]]
            complete["output_file"] = path
            insert = next(
                index for index, row in enumerate(events) if row["event"] == "frame_completed"
            )
            events[insert:insert] = [start, complete]

    edit_events(fixture, mutate)
    with pytest.raises(ValueError):
        run(fixture)


@pytest.mark.parametrize(
    "field,value",
    [
        ("crop_bbox", [11, 20, 30, 30]),
        ("processed_width", 99),
        ("raw_tsv_sha256", "f" * 64),
        ("ocr_operational_success", False),
        ("tsv_valid", True),
    ],
)
def test_saved_crop_geometry_hash_or_historical_status_drift_fails(field, value):
    fixture = authored()
    path = "primary/authored_group.json"
    edit_json(
        fixture,
        path,
        lambda report: report["frames"][0]["evidence"]["caption_candidates"][0].update(
            {field: value}
        ),
    )
    fixture["files"]["recomputed/authored_group.json"] = fixture["files"][path]
    with pytest.raises(ValueError):
        run(fixture)


@pytest.mark.parametrize(
    "mutation", ["invent_text", "identity", "negative", "missing_frame", "foreign_hash"]
)
def test_reference_null_text_partial_coverage_and_source_identity_are_enforced(mutation):
    fixture = authored()

    def mutate(reference):
        if mutation == "invent_text":
            reference["frames"][0]["groups"][0]["lines"][0]["exact_text"] = PRIVATE_SENTINEL
        elif mutation == "identity":
            reference["frames"][0]["groups"][0]["lines"][0]["unique_nickname_verified"] = True
        elif mutation == "negative":
            reference["frames"][0]["unreviewed_background_is_negative"] = True
        elif mutation == "missing_frame":
            reference["frames"].pop()
        else:
            reference["frames"][0]["original_video_sha256"] = "f" * 64

    edit_json(fixture, "reference/review.json", mutate)
    fixture["receipt"]["reference_sha256"] = sha(fixture["files"]["reference/review.json"])
    with pytest.raises(ValueError):
        run(fixture)


@pytest.mark.parametrize(
    "name",
    [
        "../escape.txt",
        "/absolute.txt",
        "C:/secret.txt",
        "a/../b.txt",
        "a\\b.txt",
        "a//b.txt",
        "a/./b.txt",
    ],
)
def test_archive_paths_cannot_escape_or_normalize_silently(name):
    fixture = authored()
    stored_name = name.replace("\\", "/")
    raw = pack(fixture, additional=[(stored_name, b"private")])
    if stored_name != name:
        # ZipInfo normalizes backslashes while writing on Windows.  Rewrite the two
        # equal-length local/central directory names so every OS reads the same
        # hostile raw archive rather than testing its own ZIP writer behavior.
        normalized = stored_name.encode()
        hostile = name.encode()
        assert raw.count(normalized) == 2
        raw = raw.replace(normalized, hostile)
        fixture["scope"]["input_archive"] = {"sha256": sha(raw), "bytes": len(raw)}
    with pytest.raises(ValueError, match="unsafe saved archive"):
        audit_saved_actor_text_archive(raw, fixture["scope"], fixture["parent"])


def test_archive_symlink_is_never_followed_or_extracted():
    fixture = authored()
    info = zipfile.ZipInfo("authored-link")
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    raw = pack(fixture, additional=[(info, b"/private/source")])
    with pytest.raises(ValueError, match="nonregular"):
        audit_saved_actor_text_archive(raw, fixture["scope"], fixture["parent"])


def test_casefold_collision_in_zip_is_rejected():
    fixture = authored()
    raw = pack(fixture, additional=[("actor-text-evidence-v1/INPUT-BINDINGS.JSON", b"[]")])
    with pytest.raises(ValueError, match="duplicate"):
        audit_saved_actor_text_archive(raw, fixture["scope"], fixture["parent"])


@pytest.mark.parametrize("suffix", ["tsv", "version.txt"])
def test_unreferenced_native_output_fails_complete_accounting(suffix):
    fixture = authored()
    fixture["files"]["native-output/9999." + suffix] = b"orphan authored output"
    with pytest.raises(ValueError, match="native output inventory"):
        run(fixture)


def test_public_historical_projection_rejects_arbitrary_string_values():
    fixture = authored()
    fixture["scope"]["known_before_audit_from_closed_public_report"][
        "maximum_processed_pixel_overhang"
    ] = PRIVATE_SENTINEL
    with pytest.raises(ValueError, match="bounded saved geometry integer"):
        run(fixture)


def test_unbound_image_file_does_not_establish_source_pixels():
    fixture = authored()
    fixture["files"]["unbound.png"] = b"not-a-bound-source-image"
    result = run(fixture)["public_summary"]["pixel_evidence"]
    assert result["image_members"] == 1
    assert result["status"] == "not_bound_or_verified_by_this_metadata_audit"
    assert result["source_pixels_verified"] is False
    assert result["crop_pixels_verified"] is False
    assert result["processed_pixels_verified"] is False
    assert result["geometry_overlays_created"] is False
