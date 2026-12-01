"""Pixel-source binding for the closed saved actor-text geometry diagnostic.

This module is deliberately passive.  It decodes only explicitly referenced
frames, rebuilds the already-declared crop transform, and compares hashes that
were saved before this investigation.  It never imports an OCR, detector,
tracking, selection, replay, or control implementation.
"""

from __future__ import annotations

import hashlib
import importlib
import io
import json
import re
import stat
import zipfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from PIL import Image, ImageDraw, ImageOps

MAX_PACKAGE_BYTES = 16 * 1024 * 1024
MAX_PACKAGE_MEMBERS = 128
MAX_PACKAGE_MEMBER_BYTES = 8 * 1024 * 1024
MAX_PACKAGE_EXPANDED_BYTES = 64 * 1024 * 1024
MAX_DIAGNOSTIC_BYTES = 8 * 1024 * 1024
MAX_SOURCE_BYTES = 2 * 1024 * 1024 * 1024
MAX_FRAMES = 8
MAX_RECORDS = 56
MAX_FRAME_PIXELS_TOTAL = 67_108_864
MAX_PROCESSED_PIXELS_TOTAL = 67_108_864
MAX_DIMENSION = 65_536
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_ZERO_CALLS = {
    "ocr_calls": 0,
    "model_calls": 0,
    "training_runs": 0,
    "state_updates": 0,
    "selector_calls": 0,
    "observation_replay_calls": 0,
    "game_input_calls": 0,
    "native_version_queries": 0,
}


class PixelSourceBlocked(ValueError):
    """A fixed input could not be bound without substitution or repair."""

    def __init__(self, code: str) -> None:
        if not re.fullmatch(r"[a-z0-9_]{1,80}", code):
            raise ValueError("invalid blocked reason code")
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class DecodedFrame:
    sequence: int
    width: int
    height: int
    rgb: bytes

    def __post_init__(self) -> None:
        if type(self.sequence) is not int or self.sequence < 0:
            raise ValueError("invalid decoded frame sequence")
        if (
            type(self.width) is not int
            or type(self.height) is not int
            or not 1 <= self.width <= MAX_DIMENSION
            or not 1 <= self.height <= MAX_DIMENSION
            or not isinstance(self.rgb, bytes)
            or len(self.rgb) != self.width * self.height * 3
        ):
            raise ValueError("invalid decoded RGB frame")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _digest(value: object) -> str:
    if not isinstance(value, str) or _SHA.fullmatch(value) is None:
        raise PixelSourceBlocked("invalid_digest")
    return value


def _integer(value: object, minimum: int, maximum: int, code: str) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise PixelSourceBlocked(code)
    return value


def _object(value: object, code: str) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise PixelSourceBlocked(code)
    return value


def _array(value: object, maximum: int, code: str) -> list[Any]:
    if not isinstance(value, list) or len(value) > maximum:
        raise PixelSourceBlocked(code)
    return value


def _pairs(values: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in values:
        if key in result:
            raise PixelSourceBlocked("duplicate_json_key")
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise PixelSourceBlocked("nonfinite_json_number")


def strict_json_bytes(raw: bytes, *, maximum: int = MAX_DIAGNOSTIC_BYTES) -> Any:
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= maximum:
        raise PixelSourceBlocked("json_byte_budget")
    try:
        return json.loads(
            raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_invalid_constant
        )
    except PixelSourceBlocked:
        raise
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise PixelSourceBlocked("invalid_json") from exc


def canonical_json_bytes(value: object) -> bytes:
    try:
        return (
            json.dumps(
                value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            )
            + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise PixelSourceBlocked("invalid_json_value") from exc


def _safe_member_name(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not value
        or len(value) > 512
        or "\\" in value
        or ":" in value
        or path.is_absolute()
        or path.as_posix() != value
        or any(
            part in {"", ".", ".."}
            or part.endswith((".", " "))
            or any(ord(character) < 32 for character in part)
            for part in value.split("/")
        )
    ):
        raise PixelSourceBlocked("unsafe_parent_package_member")
    return value


def _package_members(raw: bytes) -> dict[str, bytes]:
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_PACKAGE_BYTES:
        raise PixelSourceBlocked("parent_package_byte_budget")
    captured: dict[str, bytes] = {}
    seen: set[str] = set()
    expanded = 0
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if not 1 <= len(entries) <= MAX_PACKAGE_MEMBERS:
                raise PixelSourceBlocked("parent_package_member_budget")
            for entry in entries:
                name = _safe_member_name(entry.orig_filename)
                folded = name.casefold()
                expanded += entry.file_size
                if (
                    folded in seen
                    or entry.is_dir()
                    or entry.flag_bits & 1
                    or stat.S_IFMT(entry.external_attr >> 16) not in {0, stat.S_IFREG}
                    or not 0 <= entry.file_size <= MAX_PACKAGE_MEMBER_BYTES
                    or expanded > MAX_PACKAGE_EXPANDED_BYTES
                ):
                    raise PixelSourceBlocked("invalid_parent_package_member")
                seen.add(folded)
                with archive.open(entry) as stream:
                    content = stream.read(MAX_PACKAGE_MEMBER_BYTES + 1)
                if len(content) != entry.file_size:
                    raise PixelSourceBlocked("parent_package_member_changed")
                captured[name] = content
    except PixelSourceBlocked:
        raise
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise PixelSourceBlocked("invalid_parent_package") from exc
    return captured


def _unique_member_by_sha(members: dict[str, bytes], digest: str, code: str) -> bytes:
    matches = [raw for raw in members.values() if _sha(raw) == digest]
    if len(matches) != 1:
        raise PixelSourceBlocked(code)
    return matches[0]


def load_parent_diagnostic(
    package_raw: bytes, protocol: dict[str, Any]
) -> tuple[bytes, dict[str, Any]]:
    """Bind the exact parent package, receipt, summary, and private diagnostic."""
    parent = _object(protocol.get("parent_scope"), "invalid_parent_scope")
    package = _object(parent.get("private_package"), "invalid_parent_package_binding")
    if _sha(package_raw) != _digest(package.get("sha256")) or len(package_raw) != _integer(
        package.get("bytes"), 1, MAX_PACKAGE_BYTES, "parent_package_size_mismatch"
    ):
        raise PixelSourceBlocked("parent_package_binding_mismatch")
    members = _package_members(package_raw)
    receipt_raw = _unique_member_by_sha(
        members, _digest(parent.get("execution_receipt_sha256")), "parent_receipt_not_unique"
    )
    summary_raw = _unique_member_by_sha(
        members, _digest(parent.get("public_summary_sha256")), "parent_summary_not_unique"
    )
    receipt = _object(strict_json_bytes(receipt_raw), "invalid_parent_receipt")
    outputs = _object(receipt.get("outputs"), "invalid_parent_outputs")
    diagnostic_binding = _object(
        outputs.get("private-diagnostic.json"), "missing_parent_diagnostic_binding"
    )
    summary_binding = _object(outputs.get("public-summary.json"), "missing_parent_summary_binding")
    if summary_binding.get("sha256") != _sha(summary_raw) or summary_binding.get("bytes") != len(
        summary_raw
    ):
        raise PixelSourceBlocked("parent_summary_binding_mismatch")
    diagnostic_raw = _unique_member_by_sha(
        members,
        _digest(diagnostic_binding.get("sha256")),
        "parent_diagnostic_not_unique",
    )
    if diagnostic_binding.get("bytes") != len(diagnostic_raw):
        raise PixelSourceBlocked("parent_diagnostic_size_mismatch")
    diagnostic = _object(strict_json_bytes(diagnostic_raw), "invalid_parent_diagnostic")
    summary = strict_json_bytes(summary_raw)
    if canonical_json_bytes(diagnostic.get("public_summary")) != canonical_json_bytes(summary):
        raise PixelSourceBlocked("embedded_parent_summary_mismatch")
    return diagnostic_raw, receipt


def _source_hash(path: Path) -> str:
    digest = hashlib.sha256()
    total = 0
    try:
        with path.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                total += len(block)
                if total > MAX_SOURCE_BYTES:
                    raise PixelSourceBlocked("source_byte_budget")
                digest.update(block)
    except OSError as exc:
        raise PixelSourceBlocked("source_unavailable") from exc
    return digest.hexdigest()


def decode_referenced_video_frames(path: Path, sequences: set[int]) -> dict[int, DecodedFrame]:
    """Decode exact zero-based video frames; discarded codec dependencies are not substitutes."""
    if (
        not sequences
        or len(sequences) > MAX_FRAMES
        or any(type(value) is not int or value < 0 for value in sequences)
    ):
        raise PixelSourceBlocked("invalid_source_frame_selection")
    try:
        av = importlib.import_module("av")
    except ImportError as exc:
        raise PixelSourceBlocked("video_decoder_unavailable") from exc
    selected: dict[int, DecodedFrame] = {}
    try:
        with (
            path.open("rb") as source,
            av.open(
                source,
                mode="r",
                format="mov",
                options={"protocol_whitelist": "file,pipe", "enable_drefs": "0"},
            ) as container,
        ):
            if not container.streams.video:
                raise PixelSourceBlocked("source_has_no_video")
            stream = container.streams.video[0]
            maximum = max(sequences)
            for sequence, decoded in enumerate(container.decode(stream)):
                if sequence in sequences:
                    image = decoded.to_image().convert("RGB")
                    selected[sequence] = DecodedFrame(
                        sequence, image.width, image.height, image.tobytes()
                    )
                if sequence >= maximum:
                    break
    except PixelSourceBlocked:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        raise PixelSourceBlocked("source_decode_failed") from exc
    if set(selected) != sequences:
        raise PixelSourceBlocked("referenced_frame_unavailable")
    return selected


def _bbox(value: object, width: int, height: int) -> tuple[int, int, int, int]:
    if (
        not isinstance(value, list)
        or len(value) != 4
        or any(type(item) is not int for item in value)
    ):
        raise PixelSourceBlocked("invalid_crop_bbox")
    left, top, right, bottom = value
    if not 0 <= left < right <= width or not 0 <= top < bottom <= height:
        raise PixelSourceBlocked("crop_out_of_bounds")
    return left, top, right, bottom


def _crop_rgb(frame: DecodedFrame, box: tuple[int, int, int, int]) -> bytes:
    left, top, right, bottom = box
    return b"".join(
        frame.rgb[(row * frame.width + left) * 3 : (row * frame.width + right) * 3]
        for row in range(top, bottom)
    )


def _processed(crop: bytes, box: tuple[int, int, int, int]) -> tuple[Image.Image, bytes]:
    left, top, right, bottom = box
    source = Image.frombytes("RGB", (right - left, bottom - top), crop)
    scaled = source.resize((source.width * 4, source.height * 4), Image.Resampling.NEAREST)
    processed = ImageOps.expand(ImageOps.invert(scaled), border=10, fill=(255, 255, 255))
    output = io.BytesIO()
    processed.save(output, format="PNG")
    return processed, output.getvalue()


def _overlay(processed: Image.Image, geometry: object) -> bytes:
    diagnostic = _object(geometry, "invalid_saved_geometry")
    rows = _array(diagnostic.get("rows"), 4096, "saved_geometry_row_budget")
    overlay = processed.copy()
    draw = ImageDraw.Draw(overlay)
    for row in rows:
        item = _object(row, "invalid_saved_geometry_row")
        level = _integer(item.get("level"), 1, 5, "invalid_saved_geometry_level")
        box = item.get("processed_bbox")
        if (
            not isinstance(box, list)
            or len(box) != 4
            or any(type(value) is not int for value in box)
        ):
            raise PixelSourceBlocked("invalid_saved_processed_bbox")
        if not (
            0 <= box[0] < box[2] <= processed.width and 0 <= box[1] < box[3] <= processed.height
        ):
            raise PixelSourceBlocked("saved_processed_bbox_out_of_bounds")
        color = (255, 0, 255) if level == 5 else ((255, 128, 0) if level == 4 else (0, 255, 255))
        draw.rectangle((box[0], box[1], box[2] - 1, box[3] - 1), outline=color, width=1)
    stream = io.BytesIO()
    overlay.save(stream, format="PNG")
    return stream.getvalue()


FrameLoader = Callable[[Path, set[int]], dict[int, DecodedFrame]]


def audit_actor_text_pixel_sources(
    diagnostic_raw: bytes,
    protocol_raw: bytes,
    sources: dict[str, Path],
    *,
    frame_loader: FrameLoader = decode_referenced_video_frames,
) -> dict[str, Any]:
    """Reconstruct every fixed saved crop and return private/public projections."""
    protocol = _object(strict_json_bytes(protocol_raw, maximum=128 * 1024), "invalid_protocol")
    if (
        protocol.get("kind") != "actor_text_pixel_source_contract_protocol"
        or protocol.get("schema_version") != 1
    ):
        raise PixelSourceBlocked("unsupported_protocol")
    budgets = _object(protocol.get("budgets"), "invalid_protocol_budgets")
    if any(protocol.get("forbidden_operations", {}).get(key) != 0 for key in _ZERO_CALLS):
        raise PixelSourceBlocked("nonzero_forbidden_budget")
    if budgets.get("private_executions") != 1:
        raise PixelSourceBlocked("invalid_private_execution_budget")
    reconstruction = _object(
        protocol.get("pixel_reconstruction_contract"), "invalid_reconstruction_contract"
    )
    expected_reconstruction = {
        "source_frame_identity": "video_sha256_plus_stored_frame_sequence_plus_decoded_rgb_sha256",
        "crop_bbox": "stored_integer_source_bbox_without_refit_or_expansion",
        "resize": "nearest_scale_4",
        "color_transform": "rgb_channelwise_invert",
        "padding": "10_white_processed_pixels_on_each_side",
        "comparison": (
            "exact_processed_rgb_bytes_and_exact_png_bytes_when_the_parent_stored_claim_"
            "defines_that_encoding"
        ),
        "native_line_and_word_boxes": "unchanged_saved_processed_coordinates",
        "source_rounding_or_tolerance_fitting": False,
        "adjacent_frame_substitution": False,
    }
    if reconstruction != expected_reconstruction:
        raise PixelSourceBlocked("reconstruction_contract_drift")
    forbidden = _object(protocol.get("forbidden_operations"), "invalid_forbidden_operations")
    for key in (
        "text_transcription_or_correction",
        "threshold_or_box_changes",
        "old_parser_result_rewrite",
        "owner_identity_claim",
        "model_promotion",
    ):
        if forbidden.get(key) is not False:
            raise PixelSourceBlocked("forbidden_operation_enabled")
    maximum_frames = _integer(
        budgets.get("decoded_distinct_frames_max"), 1, MAX_FRAMES, "invalid_frame_budget"
    )
    maximum_records = _integer(
        budgets.get("classified_crop_records_max"), 1, MAX_RECORDS, "invalid_record_budget"
    )
    diagnostic = _object(strict_json_bytes(diagnostic_raw), "invalid_parent_diagnostic")
    if (
        set(diagnostic)
        != {
            "schema_version",
            "frames",
            "records",
            "duplicate_inputs",
            "sealed_file_inventory",
            "public_summary",
        }
        or diagnostic.get("schema_version") != 1
    ):
        raise PixelSourceBlocked("unexpected_parent_diagnostic_schema")
    frames = _array(diagnostic["frames"], maximum_frames, "parent_frame_budget")
    records = _array(diagnostic["records"], maximum_records, "parent_record_budget")
    fixed = _object(protocol.get("fixed_selection"), "invalid_fixed_selection")
    expected_primary = _integer(
        fixed.get("primary_crop_records"), 0, MAX_RECORDS, "invalid_primary_count"
    )
    expected_oracle = _integer(
        fixed.get("manual_line_oracle_crop_records"), 0, MAX_RECORDS, "invalid_oracle_count"
    )
    if len(frames) != maximum_frames or len(records) != expected_primary + expected_oracle:
        raise PixelSourceBlocked("fixed_inventory_mismatch")

    authorized_rows = _array(protocol.get("authorized_sources"), 2, "authorized_source_budget")
    authorized: dict[str, str] = {}
    for row in authorized_rows:
        item = _object(row, "invalid_authorized_source")
        digest = _digest(item.get("sha256"))
        source_id = item.get("source_id")
        if not isinstance(source_id, str) or not source_id or digest in authorized:
            raise PixelSourceBlocked("duplicate_authorized_source")
        authorized[digest] = source_id
    if set(sources) - set(authorized) or len(sources) > len(authorized):
        raise PixelSourceBlocked("unexpected_source_file")

    frame_rows: dict[int, dict[str, Any]] = {}
    source_targets: dict[str, set[int]] = {}
    for expected_index, row in enumerate(frames):
        parent_frame = _object(row, "invalid_parent_frame")
        if parent_frame.get("frame_index") != expected_index or expected_index in frame_rows:
            raise PixelSourceBlocked("invalid_parent_frame_index")
        context = _object(parent_frame.get("source_context"), "missing_source_context")
        digest = _digest(context.get("source_sha256"))
        if digest not in authorized:
            raise PixelSourceBlocked("unauthorized_source_digest")
        sequence = _integer(context.get("source_sequence"), 0, 2**53 - 1, "invalid_source_sequence")
        if parent_frame.get("source_sequence") != sequence:
            raise PixelSourceBlocked("source_sequence_binding_mismatch")
        _digest(context.get("frame_rgb_sha256"))
        width = _integer(context.get("frame_width"), 1, MAX_DIMENSION, "invalid_frame_width")
        height = _integer(context.get("frame_height"), 1, MAX_DIMENSION, "invalid_frame_height")
        if width * height > MAX_FRAME_PIXELS_TOTAL:
            raise PixelSourceBlocked("frame_pixel_budget")
        frame_rows[expected_index] = parent_frame
        source_targets.setdefault(digest, set()).add(sequence)
    if set(source_targets) != set(sources):
        raise PixelSourceBlocked("required_source_mapping_mismatch")

    decoded: dict[tuple[str, int], DecodedFrame] = {}
    source_receipts = []
    total_frame_pixels = 0
    for digest in sorted(source_targets):
        path = Path(sources[digest])
        if not path.is_file() or path.is_symlink() or _source_hash(path) != digest:
            raise PixelSourceBlocked("source_file_binding_mismatch")
        selected = frame_loader(path, source_targets[digest])
        if set(selected) != source_targets[digest]:
            raise PixelSourceBlocked("decoder_selection_mismatch")
        if _source_hash(path) != digest:
            raise PixelSourceBlocked("source_changed_during_decode")
        for sequence, decoded_frame in selected.items():
            if decoded_frame.sequence != sequence:
                raise PixelSourceBlocked("decoded_sequence_mismatch")
            decoded[(digest, sequence)] = decoded_frame
            total_frame_pixels += decoded_frame.width * decoded_frame.height
        source_receipts.append(
            {"source_sha256": digest, "referenced_frame_count": len(source_targets[digest])}
        )
    if len(decoded) != len(frames) or total_frame_pixels > MAX_FRAME_PIXELS_TOTAL:
        raise PixelSourceBlocked("decoded_frame_budget")

    frame_private = []
    for index, saved in frame_rows.items():
        context = saved["source_context"]
        frame_key = (context["source_sha256"], context["source_sequence"])
        decoded_frame = decoded[frame_key]
        if (
            decoded_frame.width != context["frame_width"]
            or decoded_frame.height != context["frame_height"]
            or _sha(decoded_frame.rgb) != context["frame_rgb_sha256"]
        ):
            raise PixelSourceBlocked("source_frame_binding_mismatch")
        frame_private.append(
            {
                "frame_index": index,
                "source_sha256": frame_key[0],
                "source_sequence": frame_key[1],
                "width": decoded_frame.width,
                "height": decoded_frame.height,
                "frame_rgb_sha256": _sha(decoded_frame.rgb),
            }
        )

    channel_counts: Counter[str] = Counter()
    frame_channel_counts: Counter[tuple[int, str]] = Counter()
    claim_matches: Counter[str] = Counter()
    mismatches: Counter[str] = Counter()
    private_records = []
    overlays: dict[str, bytes] = {}
    seen_record_ids: set[str] = set()
    total_processed_pixels = 0
    for record in records:
        saved = _object(record, "invalid_parent_record")
        record_id = saved.get("record_id")
        if (
            not isinstance(record_id, str)
            or re.fullmatch(r"(?:primary|oracle)-[0-9]{4}", record_id) is None
        ):
            raise PixelSourceBlocked("invalid_parent_record_id")
        if record_id in seen_record_ids:
            raise PixelSourceBlocked("duplicate_parent_record_id")
        seen_record_ids.add(record_id)
        channel = saved.get("channel")
        if channel not in {"primary", "oracle"} or not record_id.startswith(channel + "-"):
            raise PixelSourceBlocked("invalid_parent_channel")
        frame_index = _integer(saved.get("frame_index"), 0, len(frames) - 1, "invalid_record_frame")
        context = frame_rows[frame_index]["source_context"]
        decoded_frame = decoded[(context["source_sha256"], context["source_sequence"])]
        box = _bbox(saved.get("crop_bbox"), decoded_frame.width, decoded_frame.height)
        crop = _crop_rgb(decoded_frame, box)
        processed, png = _processed(crop, box)
        total_processed_pixels += processed.width * processed.height
        if total_processed_pixels > MAX_PROCESSED_PIXELS_TOTAL:
            raise PixelSourceBlocked("processed_pixel_budget")
        actual_crop = _sha(crop)
        actual_png = _sha(png)
        expected_crop = _digest(saved.get("crop_rgb_sha256"))
        expected_png = _digest(saved.get("processed_png_sha256"))
        crop_match = actual_crop == expected_crop
        png_match = actual_png == expected_png
        claim_matches["crop_rgb"] += crop_match
        claim_matches["processed_png"] += png_match
        mismatches["crop_rgb"] += not crop_match
        mismatches["processed_png"] += not png_match
        channel_counts[channel] += 1
        frame_channel_counts[(frame_index, channel)] += 1
        overlay = _overlay(processed, saved.get("geometry"))
        overlays[record_id + ".png"] = overlay
        private_records.append(
            {
                "record_id": record_id,
                "channel": channel,
                "frame_index": frame_index,
                "crop_bbox": list(box),
                "expected_crop_rgb_sha256": expected_crop,
                "actual_crop_rgb_sha256": actual_crop,
                "crop_rgb_matches": crop_match,
                "expected_processed_png_sha256": expected_png,
                "actual_processed_png_sha256": actual_png,
                "processed_png_matches": png_match,
                "actual_processed_rgb_sha256": _sha(processed.tobytes()),
                "overlay_png_sha256": _sha(overlay),
                "overlay_png_bytes": len(overlay),
            }
        )
    if channel_counts != Counter(primary=expected_primary, oracle=expected_oracle):
        raise PixelSourceBlocked("channel_inventory_mismatch")
    for frame_index, frame in frame_rows.items():
        if frame_channel_counts[(frame_index, "primary")] != frame.get(
            "primary_crop_count"
        ) or frame_channel_counts[(frame_index, "oracle")] != frame.get("oracle_crop_count"):
            raise PixelSourceBlocked("frame_crop_inventory_mismatch")
    if len(overlays) > _integer(
        budgets.get("private_overlays_max"), 0, MAX_RECORDS, "invalid_overlay_budget"
    ):
        raise PixelSourceBlocked("overlay_budget")
    mismatch_total = sum(mismatches.values())
    status = "complete_match" if mismatch_total == 0 else "complete_discrepancy"
    public = {
        "schema_version": 1,
        "kind": "actor_text_pixel_source_public_summary",
        "protocol_id": protocol.get("protocol_id"),
        "status": status,
        "source_files": source_receipts,
        "frame_count": len(frames),
        "crop_records": dict(channel_counts),
        "saved_claim_matches": dict(claim_matches),
        "saved_claim_mismatches": dict(mismatches),
        "fixed_transform": {
            "crop_bbox": "stored_integer_source_bbox",
            "resize": "nearest_scale_4",
            "color_transform": "rgb_channelwise_invert",
            "padding": "10_white_processed_pixels_on_each_side",
        },
        "diagnostic_calls": dict(_ZERO_CALLS),
        "source_pixels_verified": True,
        "crop_pixels_verified": True,
        "processed_saved_claims_verified": True,
        "text_accuracy_measured": False,
        "owner_identity_verified": False,
        "actionable": False,
        "real_client_result": False,
        "ready_for_user_acceptance": False,
        "action_execution": "none",
    }
    if len(canonical_json_bytes(public)) > _integer(
        budgets.get("public_summary_bytes_max"), 1, 65536, "invalid_public_summary_budget"
    ):
        raise PixelSourceBlocked("public_summary_budget")
    return {
        "public_summary": public,
        "private_diagnostic": {
            "schema_version": 1,
            "kind": "actor_text_pixel_source_private_diagnostic",
            "status": status,
            "parent_private_diagnostic_sha256": _sha(diagnostic_raw),
            "frames": frame_private,
            "records": private_records,
            "overlay_inventory": {
                name: {"sha256": _sha(raw), "bytes": len(raw)}
                for name, raw in sorted(overlays.items())
            },
            "diagnostic_calls": dict(_ZERO_CALLS),
            "old_results_modified": False,
        },
        "overlays": overlays,
    }
