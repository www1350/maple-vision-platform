"""Bounded, passive diagnostics of saved native TSV and source metadata.

No extractor, model, production TSV parser, selector or native runtime is
imported. Native boxes are observations, not claims about producer semantics,
text correctness or identity. The public projection contains only fixed keys,
validated digests, numeric aggregates and explicit limitations.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import stat
import zipfile
from collections import Counter
from fractions import Fraction
from pathlib import PurePosixPath
from typing import Any

MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_MEMBERS = 512
MAX_MEMBER_BYTES = 8 * 1024 * 1024
MAX_TSV_BYTES = 8 * 1024 * 1024
MAX_TSV_ROWS = 4096
MAX_EVENTS = 4096
MAX_FRAMES = 128
MAX_CROPS = 256
MAX_PROCESSED_PIXELS = 4_194_304
MAX_DIAGNOSTIC_ROWS = 65_536
_ROOT = "actor-text-evidence-v1/"
_FIELDS = (
    "level",
    "page_num",
    "block_num",
    "par_num",
    "line_num",
    "word_num",
    "left",
    "top",
    "width",
    "height",
    "conf",
    "text",
)
_HIERARCHY = ("page_num", "block_num", "par_num", "line_num", "word_num")
_ZERO = {
    "new_ocr_calls": 0,
    "new_model_calls": 0,
    "state_updates": 0,
    "selector_updates": 0,
    "observation_replays": 0,
    "native_version_queries": 0,
}


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical_json(value: object) -> str:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("saved JSON has a duplicate key")
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise ValueError("saved JSON has a nonfinite number")


def _digest(value: object) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("invalid saved geometry digest")
    return value


def _source_id(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 256 or any(ord(c) < 32 for c in value):
        raise ValueError("invalid saved source identifier")
    return value


def _integer(value: object, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("invalid bounded saved geometry integer")
    return value


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError("saved geometry requires an object")
    return value


def _array(value: object, maximum: int) -> list[Any]:
    if not isinstance(value, list) or len(value) > maximum:
        raise ValueError("saved geometry array exceeds its bound")
    return value


def _same(actual: object, expected: object, label: str) -> None:
    if _canonical_json(actual) != _canonical_json(expected):
        raise ValueError("saved geometry binding mismatch: " + label)


def _json(raw: bytes) -> Any:
    if len(raw) > MAX_MEMBER_BYTES:
        raise ValueError("saved geometry JSON exceeds byte bound")
    try:
        return json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_invalid_constant
        )
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError("saved geometry JSON is invalid") from exc


def _bbox(value: object, *, integral: bool = False) -> list[int | float]:
    if not isinstance(value, list | tuple) or len(value) != 4:
        raise ValueError("invalid saved geometry bounding box")
    box = []
    for item in value:
        if type(item) not in ({int} if integral else {int, float}):
            raise ValueError("invalid saved geometry coordinate type")
        if not 0 <= item <= 65536 or not math.isfinite(item):
            raise ValueError("invalid saved geometry coordinate")
        box.append(item)
    if not (box[0] < box[2] and box[1] < box[3]):
        raise ValueError("empty saved geometry bounding box")
    return box


def _contains(outer: list[Any], inner: list[Any]) -> bool:
    return bool(
        outer[0] <= inner[0] < inner[2] <= outer[2] and outer[1] <= inner[1] < inner[3] <= outer[3]
    )


def _inverse(box: list[int], bounds: list[int], scale: int, padding: int) -> list[Fraction]:
    return [
        Fraction(bounds[index % 2]) + Fraction(value - padding, scale)
        for index, value in enumerate(box)
    ]


def inspect_native_tsv(
    raw: bytes, crop_bbox: list[int], *, scale: int = 4, padding: int = 10
) -> dict[str, Any]:
    """Read original native rows; diagnose conflicts without repairing any box."""
    if not isinstance(raw, bytes) or len(raw) > MAX_TSV_BYTES:
        raise ValueError("native TSV exceeds byte bound")
    _bbox(crop_bbox, integral=True)
    scale = _integer(scale, 1, 16)
    padding = _integer(padding, 0, 4096)
    width = (crop_bbox[2] - crop_bbox[0]) * scale + padding * 2
    height = (crop_bbox[3] - crop_bbox[1]) * scale + padding * 2
    if width * height > MAX_PROCESSED_PIXELS:
        raise ValueError("processed geometry exceeds pixel budget")
    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        raise ValueError("native TSV must be UTF-8") from exc
    physical_rows = text.splitlines()
    if len(physical_rows) > MAX_TSV_ROWS + 1 or any(not row for row in physical_rows):
        raise ValueError("native TSV blank row or row budget exceeded")
    reader = csv.DictReader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE, strict=True)
    if (
        reader.fieldnames is None
        or len(reader.fieldnames) != len(_FIELDS)
        or set(reader.fieldnames) != set(_FIELDS)
    ):
        raise ValueError("native TSV columns are missing or duplicated")
    rows: list[dict[str, Any]] = []
    by_key: dict[tuple[int, ...], list[dict[str, Any]]] = {}
    try:
        for number, item in enumerate(reader, 1):
            if (
                number > MAX_TSV_ROWS
                or set(item) != set(_FIELDS)
                or any(value is None for value in item.values())
            ):
                raise ValueError("native TSV malformed row or row budget exceeded")
            numbers = {}
            for field in _FIELDS[:-2]:
                value = item[field]
                if len(value) > 10 or re.fullmatch(r"[0-9]+", value) is None:
                    raise ValueError("native TSV integer is invalid")
                numbers[field] = _integer(int(value), 0, 1_000_000)
            level = _integer(numbers["level"], 1, 5)
            hierarchy = [numbers[key] for key in _HIERARCHY]
            if any(value <= 0 for value in hierarchy[:level]) or any(hierarchy[level:]):
                raise ValueError("native TSV hierarchy fields are invalid")
            try:
                score = float(item["conf"])
            except ValueError as exc:
                raise ValueError("native TSV confidence is invalid") from exc
            if not math.isfinite(score) or not -1 <= score <= 100:
                raise ValueError("native TSV confidence is invalid")
            value = item["text"]
            if len(value) > 4096 or any(ord(char) < 32 or ord(char) == 127 for char in value):
                raise ValueError("native TSV text exceeds bounds or has controls")
            x, y, w, h = [numbers[key] for key in ("left", "top", "width", "height")]
            box = [x, y, x + w, y + h]
            in_image = _contains([0, 0, width, height], box)
            in_content = _contains([padding, padding, width - padding, height - padding], box)
            projected = _inverse(box, crop_bbox, scale, padding)
            row = {
                "row_number": number,
                "tsv_line_number": reader.line_num,
                "level": level,
                "key": hierarchy[:level],
                "processed_bbox": box,
                "text": value,
                "text_sha256": _sha(value.encode("utf-8")),
                "raw_confidence": score,
                "inside_processed_image": in_image,
                "inside_content": in_content,
                "source_bbox_rational": [
                    {"numerator": point.numerator, "denominator": point.denominator}
                    for point in projected
                ]
                if in_content
                else None,
                "unclipped_inverse_bbox_rational": [
                    {"numerator": point.numerator, "denominator": point.denominator}
                    for point in projected
                ],
                "source_coordinate_valid": in_content,
                "parent_line_row_number": None,
                "parent_line_bbox": None,
                "signed_overhang": None,
                "word_within_parent_line": None,
                "affine_containment_preserved": None,
                "issues": [],
            }
            rows.append(row)
            by_key.setdefault((level, *hierarchy[:level]), []).append(row)
    except (csv.Error, OverflowError) as exc:
        raise ValueError("native TSV is malformed") from exc
    counts = Counter(
        {
            key: 0
            for key in (
                "rows",
                "words",
                "lines",
                "word_line_conflicts",
                "outside_processed_rows",
                "padding_overlap_words",
                "missing_parent_rows",
                "duplicate_hierarchy_rows",
            )
        }
    )
    maximum = 0
    valid: dict[int, bool] = {}
    for row in rows:
        level, key = row["level"], row["key"]
        counts["rows"] += 1
        counts["words"] += level == 5
        counts["lines"] += level == 4
        if not row["inside_processed_image"]:
            counts["outside_processed_rows"] += 1
            row["issues"].append("outside_processed_image")
        if level == 5 and row["inside_processed_image"] and not row["inside_content"]:
            counts["padding_overlap_words"] += 1
            row["issues"].append("padding_overlap")
        unique = len(by_key[(level, *key)]) == 1
        if not unique:
            counts["duplicate_hierarchy_rows"] += 1
            row["issues"].append("duplicate_hierarchy")
        parent = None
        if level > 1:
            candidates = by_key.get((level - 1, *key[:-1]), [])
            if (
                len(candidates) == 1
                and candidates[0]["row_number"] < row["row_number"]
                and valid.get(candidates[0]["row_number"], False)
            ):
                parent = candidates[0]
            else:
                counts["missing_parent_rows"] += 1
                row["issues"].append("missing_or_ambiguous_parent")
        valid[row["row_number"]] = unique and (level == 1 or parent is not None)
        if level != 5 or parent is None:
            continue
        line, word = parent["processed_bbox"], row["processed_bbox"]
        overhang = [line[0] - word[0], line[1] - word[1], word[2] - line[2], word[3] - line[3]]
        contained = _contains(line, word)
        row.update(
            parent_line_row_number=parent["row_number"],
            parent_line_bbox=list(line),
            signed_overhang=overhang,
            word_within_parent_line=contained,
            affine_containment_preserved=contained
            == _contains(
                _inverse(line, crop_bbox, scale, padding), _inverse(word, crop_bbox, scale, padding)
            ),
        )
        if not contained:
            counts["word_line_conflicts"] += 1
            row["issues"].append("native_word_outside_parent_line")
        maximum = max(maximum, *overhang)
    return {
        "schema_valid": not counts["missing_parent_rows"]
        and not counts["duplicate_hierarchy_rows"],
        "rows": rows,
        "counts": dict(counts),
        "maximum_positive_overhang": maximum,
        "processed_width": width,
        "processed_height": height,
        "producer_semantics": "unsupported_or_unknown",
        "source_pixels_verified": False,
    }


def _relative(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 512 or "\\" in value or ":" in value:
        raise ValueError("unsafe saved archive member")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or any(
            part in {".", ".."} or part.endswith((".", " ")) or any(ord(char) < 32 for char in part)
            for part in value.split("/")
        )
    ):
        raise ValueError("unsafe saved archive member")
    return value


def _archive(raw: bytes) -> dict[str, bytes]:
    if not isinstance(raw, bytes) or len(raw) > MAX_ARCHIVE_BYTES:
        raise ValueError("saved archive exceeds compressed budget")
    captured = {}
    seen = set()
    total = 0
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
            entries = bundle.infolist()
            if not 1 <= len(entries) <= MAX_MEMBERS:
                raise ValueError("saved archive member count exceeds budget")
            for item in entries:
                # ZipInfo.filename is normalized with os.sep by Python.  On Windows
                # that would turn an unsafe raw backslash into a valid-looking slash
                # before our POSIX archive-name check.  orig_filename preserves the
                # decoded member name received from the central directory.
                name = _relative(item.orig_filename)
                if (
                    name.casefold() in seen
                    or item.is_dir()
                    or item.flag_bits & 1
                    or stat.S_IFMT(item.external_attr >> 16) not in {0, stat.S_IFREG}
                ):
                    raise ValueError("saved archive duplicate, encrypted or nonregular member")
                seen.add(name.casefold())
                total += item.file_size
                if not 0 <= item.file_size <= MAX_MEMBER_BYTES or total > MAX_TOTAL_BYTES:
                    raise ValueError("saved archive exceeds expansion budget")
                with bundle.open(item) as stream:
                    content = stream.read(MAX_MEMBER_BYTES + 1)
                if len(content) != item.file_size:
                    raise ValueError("saved archive member size changed")
                captured[name] = content
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise ValueError("saved archive cannot be read safely") from exc
    return captured


def _member(files: dict[str, bytes], name: str) -> bytes:
    try:
        return files[_ROOT + _relative(name)]
    except KeyError as exc:
        raise ValueError("saved archive is missing a required record") from exc


def _document(files: dict[str, bytes], name: str) -> dict[str, Any]:
    return _object(_json(_member(files, name)))


def _contexts(
    files: dict[str, bytes], scope: dict[str, Any], parent: dict[str, Any]
) -> dict[tuple[str, int], dict[str, Any]]:
    declared = _object(scope["source_frames"])
    groups = _array(parent["inputs"], MAX_FRAMES)
    bindings = _array(_json(_member(files, "input-bindings.json")), MAX_FRAMES)
    if len(bindings) != len(groups) or {row["recording_name"] for row in groups} != set(declared):
        raise ValueError("saved geometry group coverage differs")
    bound = {}
    for item in bindings:
        row = _object(item)
        name = row.get("recording_name")
        if (
            not isinstance(name, str)
            or re.fullmatch(r"[a-z0-9_-]{1,80}", name) is None
            or name in bound
        ):
            raise ValueError("saved geometry group identity is invalid or repeated")
        bound[name] = row
    result = {}
    for group in groups:
        name = group["recording_name"]
        captured = bound[name]
        for field in (
            "source_sha256",
            "manifest_raw_sha256",
            "tracking_report_sha256",
            "tracks_sha256",
        ):
            _same(_digest(captured[field]), _digest(group[field]), field)
        frames = _array(group["frames"], MAX_FRAMES)
        actual = _array(captured["frames"], MAX_FRAMES)
        _same([frame["source_sequence"] for frame in frames], declared[name], "declared frames")
        if len(frames) != len(actual):
            raise ValueError("saved geometry frame coverage differs")
        for expected, saved in zip(frames, actual, strict=True):
            sequence = _integer(expected["source_sequence"], 0, 2**53)
            key = (name, sequence)
            if key in result:
                raise ValueError("saved geometry repeated frame")
            for field in ("sequence", "source_sequence", "timestamp_ms", "pts", "rgb_sha256"):
                _same(saved[field], expected[field], "frame " + field)
            _same(saved["png_sha256"], expected["file_sha256"], "frame PNG digest")
            context = _object(saved["source_context"])
            for field, value in {
                "source_sha256": group["source_sha256"],
                "manifest_sha256": group["manifest_raw_sha256"],
                "source_sequence": sequence,
                "timestamp_ms": expected["timestamp_ms"],
                "frame_rgb_sha256": expected["rgb_sha256"],
                "frame_width": saved["width"],
                "frame_height": saved["height"],
                "observation_sha256": saved["observation_sha256"],
            }.items():
                _same(context[field], value, "source context " + field)
            _integer(context["frame_width"], 1, 65536)
            _integer(context["frame_height"], 1, 65536)
            _digest(context["observation_sha256"])
            _source_id(context["source_id"])
            result[key] = {"context": context, "registered": expected, "group": group}
    return result


def _native_events(files: dict[str, bytes]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    lines = _member(files, "events.jsonl").splitlines()
    if len(lines) > MAX_EVENTS or any(not line for line in lines):
        raise ValueError("saved native event budget or row shape invalid")
    opened: dict[int, dict[str, Any]] = {}
    completed = []
    closed_frames = []
    seen_frames = set()
    active: dict[tuple[str, str], tuple[str, int]] = {}
    active_call: int | None = None
    for number, line in enumerate(lines, 1):
        row = _object(_json(line))
        _same(row["event_number"], number, "event sequence")
        phase, stage, event = row["phase"], row["stage"], row["event"]
        if event == "frame_started":
            key = (phase, stage)
            frame_key = (phase, row["source_id"], row["source_sequence"])
            if (
                bool(active)
                or frame_key in seen_frames
                or phase not in {"primary", "recompute", "oracle"}
            ):
                raise ValueError("saved native frame overlap")
            seen_frames.add(frame_key)
            active[key] = (_source_id(row["source_id"]), _integer(row["source_sequence"], 0, 2**53))
        elif event == "frame_completed":
            key = (phase, stage)
            if active_call is not None or active.pop(key, None) != (
                row["source_id"],
                row["source_sequence"],
            ):
                raise ValueError("saved native frame completion differs")
            closed_frames.append(row)
        elif event == "native_started":
            serial = _integer(row["native_id"], 1, MAX_EVENTS)
            if (
                serial != len(opened) + 1
                or active_call is not None
                or phase not in {"primary", "recompute", "oracle"}
            ):
                raise ValueError("saved native call identity invalid")
            if row["counter"] not in {"ocr_calls", "metadata_calls"}:
                raise ValueError("saved native call type invalid")
            if (phase, stage) not in active:
                raise ValueError("saved native call is not bound to a frame")
            opened[serial] = {**row, "frame": active[(phase, stage)]}
            active_call = serial
        elif event == "native_completed":
            serial = _integer(row["native_id"], 1, MAX_EVENTS)
            original = opened.get(serial)
            if (
                original is None
                or original.get("completed")
                or active_call != serial
                or (original["phase"], original["stage"]) != (phase, stage)
                or active.get((phase, stage)) != original["frame"]
            ):
                raise ValueError("saved native completion is missing or repeated")
            expected_file = f"native-output/{serial:04d}." + (
                "tsv" if original["counter"] == "ocr_calls" else "version.txt"
            )
            _same(row["output_file"], expected_file, "native output filename")
            native = _member(files, row["output_file"])
            _same(_sha(native), _digest(row["output_sha256"]), "native output")
            original["completed"] = True
            active_call = None
            completed.append(
                {
                    **original,
                    "output_sha256": row["output_sha256"],
                    "output_file": row["output_file"],
                    "output": native,
                }
            )
        elif event == "native_failed":
            raise ValueError("saved native process failure differs from registered corpus")
    if active or active_call is not None or len(opened) != len(completed):
        raise ValueError("saved native event ledger is incomplete")
    if {name for name in files if name.startswith(_ROOT + "native-output/")} != {
        _ROOT + row["output_file"] for row in completed
    }:
        raise ValueError("saved native output inventory has orphan or missing files")
    return completed, closed_frames


def _references(
    files: dict[str, bytes],
    contexts: dict[tuple[str, int], dict[str, Any]],
    receipt: dict[str, Any],
) -> tuple[dict[tuple[str, int], list[dict[str, Any]]], dict[str, int]]:
    raw = _member(files, "reference/review.json")
    _same(_sha(raw), _digest(receipt["reference_sha256"]), "reference digest")
    reference = _object(_json(raw))
    result = {}
    readability: Counter[str] = Counter()
    frames = _array(reference["frames"], MAX_FRAMES)
    if len(frames) != len(contexts):
        raise ValueError("saved manual reference frame coverage differs")
    for frame in frames:
        matches = [
            key
            for key, value in contexts.items()
            if (
                value["context"]["source_sha256"],
                value["context"]["source_sequence"],
                value["context"]["manifest_sha256"],
            )
            == (
                frame["original_video_sha256"],
                frame["source_sequence"],
                frame["recording_manifest_sha256"],
            )
        ]
        if len(matches) != 1 or matches[0] in result:
            raise ValueError("saved manual reference is foreign or repeated")
        key = matches[0]
        saved = contexts[key]
        for field, expected in {
            "png_sha256": saved["registered"]["file_sha256"],
            "rgb_sha256": saved["context"]["frame_rgb_sha256"],
            "width": saved["context"]["frame_width"],
            "height": saved["context"]["frame_height"],
            "local_sequence": saved["registered"]["sequence"],
            "timestamp_ms": saved["registered"]["timestamp_ms"],
            "pts": saved["registered"]["pts"],
        }.items():
            _same(frame[field], expected, "manual frame " + field)
        if frame.get("unreviewed_background_is_negative") is not False:
            raise ValueError("partial reference must not claim unreviewed background negatives")
        manual: list[dict[str, Any]] = []
        ids = set()
        for group_index, group in enumerate(_array(frame["groups"], MAX_CROPS)):
            for line_index, line in enumerate(_array(group["lines"], MAX_CROPS)):
                line_id = _source_id(line["line_id"])
                if (
                    (group_index, line_id) in ids
                    or line.get("exact_text") is not None
                    or line.get("unique_nickname_verified") is not False
                ):
                    raise ValueError(
                        "saved manual reference changed or gained invented text/identity"
                    )
                ids.add((group_index, line_id))
                box = _bbox(line["bbox_xyxy"])
                if not _contains([0, 0, frame["width"], frame["height"]], box):
                    raise ValueError("saved manual reference leaves its frame")
                category = line["readability"]
                if category not in {"unreadable", "occluded"}:
                    raise ValueError("saved manual readability differs from fixed null-text scope")
                readability[category] += 1
                manual.append(
                    {
                        **line,
                        "caption_index": len(manual),
                        "group_index": group_index,
                        "line_index": line_index,
                    }
                )
        if len(manual) > 16:
            raise ValueError("saved manual frame exceeds fixed crop budget")
        result[key] = manual
    return result, dict(readability)


def _evidence_frame(
    evidence: dict[str, Any], bound: dict[str, Any], *, oracle: bool
) -> list[dict[str, Any]]:
    context = _object(evidence["source_context"])
    expected = bound["context"]
    if set(context) != set(expected):
        raise ValueError("saved source context fields differ")
    for field in expected:
        if field != "observation_sha256" or not oracle:
            _same(context[field], expected[field], "evidence context " + field)
    observed = _object(evidence["observation"])
    observed_sha = _sha(_canonical_json(observed).encode("utf-8"))
    _same(evidence["observation_sha256"], observed_sha, "evidence observation")
    _same(context["observation_sha256"], observed_sha, "context observation")
    for field in ("source_id", "source_sequence", "timestamp_ms"):
        _same(evidence[field], context[field], "evidence " + field)
    _same(evidence["frame_rgb_sha256"], context["frame_rgb_sha256"], "evidence RGB")
    _same(observed["sequence"], context["source_sequence"], "observation sequence")
    _same(observed["timestamp_ms"], context["timestamp_ms"], "observation timestamp")
    _same(observed["source_id"], context["source_id"], "observation source")
    for key in ("actionable", "owner_identity_verified", "roles_inferred"):
        if evidence[key] is not False:
            raise ValueError("saved evidence scope has changed")
    if evidence["read_only"] is not True or evidence["action_execution"] != "none":
        raise ValueError("saved evidence action scope has changed")
    metadata = _object(evidence["identity_metadata"])
    _same(
        evidence["identity_metadata_sha256"],
        _sha(_canonical_json(metadata).encode()),
        "saved runtime metadata",
    )
    config = _object(metadata["config"])
    if (
        type(config["scale"]) is not int
        or config["scale"] != 4
        or type(config["border_pixels"]) is not int
        or config["border_pixels"] != 10
    ):
        raise ValueError("saved preprocessing differs from fixed scope")
    _same(metadata["config_sha256"], _sha(_canonical_json(config).encode()), "saved runtime config")
    detections = _array(observed["detections"], 128)
    expected_indices = [
        index for index, row in enumerate(detections) if row["class_id"] == "actor_caption"
    ]
    crops = _array(evidence["caption_candidates"], 16)
    _same(
        [row["caption_index"] for row in crops], expected_indices, "complete raw caption inventory"
    )
    _same(evidence["ocr_calls"], len(crops), "saved OCR count")
    _same(evidence["metadata_calls"], int(bool(crops)), "saved version-query count")
    for crop in crops:
        box = _bbox(crop["bbox"])
        _same(box, detections[crop["caption_index"]]["bbox"], "raw caption geometry")
        expected_crop = [
            math.floor(box[0]),
            math.floor(box[1]),
            math.ceil(box[2]),
            math.ceil(box[3]),
        ]
        _same(crop["crop_bbox"], expected_crop, "outward integer crop")
        if not _contains([0, 0, context["frame_width"], context["frame_height"]], expected_crop):
            raise ValueError("saved crop lies outside original frame")
        _same(
            crop["processed_width"],
            (expected_crop[2] - expected_crop[0]) * 4 + 20,
            "processed width",
        )
        _same(
            crop["processed_height"],
            (expected_crop[3] - expected_crop[1]) * 4 + 20,
            "processed height",
        )
        for field in (
            "crop_rgb_sha256",
            "processed_rgb_sha256",
            "processed_png_sha256",
            "raw_tsv_sha256",
        ):
            _digest(crop[field])
        _integer(crop["processed_png_bytes"], 1, MAX_MEMBER_BYTES)
        if crop["ocr_operational_success"] is not True or crop["ocr_status"] not in {
            "success",
            "invalid_tsv",
        }:
            raise ValueError("saved native process status differs from fixed scope")
        _same(crop["tsv_valid"], crop["ocr_status"] == "success", "historical parser status")
        if not isinstance(crop["raw_tsv"], str):
            raise ValueError("saved TSV bytes missing")
        _same(_sha(crop["raw_tsv"].encode("utf-8")), crop["raw_tsv_sha256"], "saved TSV digest")
    return crops


def _coverage(crops: list[dict[str, Any]], manual: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for index, line in enumerate(manual):
        box = [Fraction(str(value)) for value in line["bbox_xyxy"]]
        area = (box[2] - box[0]) * (box[3] - box[1])
        relations = []
        for crop in crops:
            other = crop["crop_bbox"]
            overlap = max(Fraction(0), min(box[2], other[2]) - max(box[0], other[0])) * max(
                Fraction(0), min(box[3], other[3]) - max(box[1], other[1])
            )
            fraction = overlap / area
            relations.append(
                {
                    "caption_index": crop["caption_index"],
                    "contains_reference_bbox": _contains(other, box),
                    "intersection_fraction": {
                        "numerator": fraction.numerator,
                        "denominator": fraction.denominator,
                    },
                }
            )
        result.append({"manual_line_index": index, "relations": relations})
    return result


def audit_saved_actor_text_archive(
    archive: bytes, protocol: dict[str, Any], parent_protocol: bytes
) -> dict[str, Any]:
    """Audit one captured archive. Caller owns the one-run freeze/publication gate."""
    scope = _object(protocol)
    if scope.get("kind") != "saved_actor_text_geometry_audit_protocol":
        raise ValueError("unsupported saved geometry scope")
    for budget_key in _ZERO:
        _same(scope["budgets"][budget_key], 0, "zero-call scope")
    _same(scope["budgets"]["actual_saved_data_audit_runs"], 1, "single-run scope")
    _same(_sha(archive), _digest(scope["input_archive"]["sha256"]), "archive digest")
    _same(
        len(archive),
        _integer(scope["input_archive"]["bytes"], 1, MAX_ARCHIVE_BYTES),
        "archive size",
    )
    _same(
        _sha(parent_protocol),
        _digest(scope["parent_experiment"]["protocol_sha256"]),
        "parent protocol digest",
    )
    parent = _object(_json(parent_protocol))
    files = _archive(archive)
    receipt = _document(files, "execution-receipt.json")
    for field in ("protocol_sha256", "amendment_sha256"):
        _same(receipt[field], scope["parent_experiment"][field], "sealed " + field)
    _same(
        receipt["source_commit"],
        scope["parent_experiment"]["implementation_commit"],
        "sealed implementation",
    )
    for name, digest in _object(receipt["files_sha256"]).items():
        _same(_sha(_member(files, name)), _digest(digest), "sealed file")
    contexts = _contexts(files, scope, parent)
    _same(len(contexts), scope["coverage"]["source_frames"], "frame count")
    manual, readability = _references(files, contexts, receipt)
    _same(
        sum(map(len, manual.values())), scope["coverage"]["reference_lines"], "reference line count"
    )
    events, event_frames = _native_events(files)
    expected_files = {
        "primary/": {_ROOT + "primary/" + name + ".json" for name in scope["source_frames"]},
        "recomputed/": {_ROOT + "recomputed/" + name + ".json" for name in scope["source_frames"]},
        "manual-line-oracle/": {
            _ROOT + f"manual-line-oracle/{name}-{sequence}.json"
            for name, sequences in scope["source_frames"].items()
            for sequence in sequences
        },
    }
    for prefix, expected_names in expected_files.items():
        if {name for name in files if name.startswith(_ROOT + prefix)} != expected_names:
            raise ValueError("saved archive has extra or missing channel reports")
    records: list[dict[str, Any]] = []
    frames: list[dict[str, Any]] = []
    used: set[int] = set()
    channel_counts: dict[str, Counter[str]] = {
        channel: Counter() for channel in ("primary", "oracle")
    }
    historical: dict[str, Counter[str]] = {channel: Counter() for channel in ("primary", "oracle")}
    source_keys: dict[tuple[Any, ...], list[str]] = {}
    recomputed_crops = 0
    seen_primary: set[tuple[str, int]] = set()
    for group in parent["inputs"]:
        name = group["recording_name"]
        raw = _member(files, "primary/" + name + ".json")
        if raw != _member(files, "recomputed/" + name + ".json"):
            raise ValueError("saved recomputation differs; no recomputation is authorized")
        saved = _object(_json(raw))
        _same(saved["source_sequences"], scope["source_frames"][name], "report source frame list")
        _same(saved["manifest_raw_sha256"], group["manifest_raw_sha256"], "report manifest")
        for field in ("source_sha256",):
            _same(saved["source"][field], group[field], "report source")
        report_frames = _array(saved["frames"], MAX_FRAMES)
        if len(report_frames) != len(scope["source_frames"][name]):
            raise ValueError("saved report frame coverage differs")
        for frame in report_frames:
            key = (name, frame["source_sequence"])
            if key not in contexts or key in seen_primary:
                raise ValueError("saved report has foreign or repeated frame")
            seen_primary.add(key)
            bound = contexts[key]
            for field in ("sequence", "source_sequence", "timestamp_ms", "pts", "rgb_sha256"):
                _same(frame[field], bound["registered"][field], "report frame " + field)
            primary = _evidence_frame(_object(frame["evidence"]), bound, oracle=False)
            oracle_path = f"manual-line-oracle/{name}-{key[1]}.json"
            oracle_report = _document(files, oracle_path)
            _same(oracle_report["source_sequence"], key[1], "oracle source sequence")
            _same(
                oracle_report["reference_sha256"], receipt["reference_sha256"], "oracle reference"
            )
            _same(oracle_report["manual_line_mapping"], manual[key], "oracle manual mapping")
            if (
                oracle_report["included_in_primary_metrics"] is not False
                or oracle_report["role_or_transcription_passed_to_extractor"] is not False
            ):
                raise ValueError("oracle scope was merged or supplied reference text")
            oracle = _evidence_frame(_object(oracle_report["evidence"]), bound, oracle=True)
            _same(
                [item["bbox"] for item in oracle],
                [item["bbox_xyxy"] for item in manual[key]],
                "oracle observation boxes",
            )
            recomputed_crops += len(primary)
            aligned_calls = {}
            for phase, evidence in (
                ("primary", frame["evidence"]),
                ("recompute", frame["evidence"]),
                ("oracle", oracle_report["evidence"]),
            ):
                expected_stage = phase + "-" + name + (f"-{key[1]}" if phase == "oracle" else "")
                frame_events = [
                    event
                    for event in event_frames
                    if event["phase"] == phase
                    and event["stage"] == expected_stage
                    and (event["source_id"], event["source_sequence"])
                    == (bound["context"]["source_id"], key[1])
                ]
                if len(frame_events) != 1:
                    raise ValueError("saved extraction event is missing or duplicated")
                for field in ("ocr_calls", "metadata_calls", "status"):
                    _same(
                        frame_events[0][field], evidence[field], "saved extraction receipt " + field
                    )
                frame_calls = [
                    event
                    for event in events
                    if event["phase"] == phase
                    and event["stage"] == expected_stage
                    and event["frame"] == (bound["context"]["source_id"], key[1])
                ]
                _same(
                    [event["counter"] for event in frame_calls],
                    ["metadata_calls"] * evidence["metadata_calls"]
                    + ["ocr_calls"] * evidence["ocr_calls"],
                    "saved native invocation order",
                )
                if any(
                    event["input_png_sha256"] is not None
                    for event in frame_calls[: evidence["metadata_calls"]]
                ):
                    raise ValueError("saved metadata invocation unexpectedly has pixels")
                ordered_ocr = frame_calls[evidence["metadata_calls"] :]
                for crop, call in zip(evidence["caption_candidates"], ordered_ocr, strict=True):
                    if call["input_png_sha256"] != crop["processed_png_sha256"] or call[
                        "output"
                    ] != crop["raw_tsv"].encode("utf-8"):
                        raise ValueError("saved crop differs from frozen native invocation order")
                    used.add(call["native_id"])
                aligned_calls[phase] = ordered_ocr
            frame_record = {
                "frame_index": len(frames),
                "group": name,
                "source_sequence": key[1],
                "primary_crop_count": len(primary),
                "oracle_crop_count": len(oracle),
                "source_context": bound["context"],
                "source_pixels_verified": False,
                "manual_region_coverage": _coverage(primary, manual[key]),
            }
            frames.append(frame_record)
            for channel, crops in (("primary", primary), ("oracle", oracle)):
                for crop_order, crop in enumerate(crops):
                    raw_tsv = crop["raw_tsv"].encode("utf-8")
                    native = aligned_calls[channel][crop_order]
                    diagnostic = inspect_native_tsv(raw_tsv, crop["crop_bbox"])
                    record_id = f"{channel}-{channel_counts[channel]['crop_records']:04d}"
                    identity = (
                        bound["context"]["source_sha256"],
                        key[1],
                        tuple(crop["crop_bbox"]),
                        crop["processed_png_sha256"],
                    )
                    source_keys.setdefault(identity, []).append(record_id)
                    counts = channel_counts[channel]
                    counts["crop_records"] += 1
                    counts.update(diagnostic["counts"])
                    counts["conflict_crops"] += bool(diagnostic["counts"]["word_line_conflicts"])
                    counts["hierarchy_invalid_crops"] += not diagnostic["schema_valid"]
                    counts["maximum_positive_overhang"] = max(
                        counts["maximum_positive_overhang"], diagnostic["maximum_positive_overhang"]
                    )
                    if sum(row["rows"] for row in channel_counts.values()) > MAX_DIAGNOSTIC_ROWS:
                        raise ValueError("saved diagnostic exceeds total native row budget")
                    historical[channel][crop["ocr_status"]] += 1
                    records.append(
                        {
                            "record_id": record_id,
                            "channel": channel,
                            "frame_index": frame_record["frame_index"],
                            "caption_index": crop["caption_index"],
                            "caption_order": crop_order,
                            "native_id": native["native_id"],
                            "native_association_basis": "frozen_producer_caption_order",
                            "equivalent_byte_native_ids_in_frame": [
                                call["native_id"]
                                for call in aligned_calls[channel]
                                if call["input_png_sha256"] == crop["processed_png_sha256"]
                                and call["output"] == raw_tsv
                            ],
                            "historical_parser_status": crop["ocr_status"],
                            "native_process_completed": True,
                            "crop_bbox": crop["crop_bbox"],
                            "crop_rgb_sha256": crop["crop_rgb_sha256"],
                            "processed_png_sha256": crop["processed_png_sha256"],
                            "raw_tsv_sha256": crop["raw_tsv_sha256"],
                            "pixel_hashes_are_archived_claims_only": True,
                            "geometry": diagnostic,
                        }
                    )
    if seen_primary != set(contexts):
        raise ValueError("saved report omitted a registered frame")
    _same(len(event_frames), len(contexts) * 3, "saved extraction event coverage")
    for channel in ("primary", "oracle"):
        _same(
            channel_counts[channel]["crop_records"],
            scope["coverage"][channel + "_crop_records"],
            "channel coverage",
        )
    _same(
        recomputed_crops,
        scope["coverage"]["recomputation_crop_records_for_identity_only"],
        "recompute identity coverage",
    )
    expected_calls = {
        "primary": channel_counts["primary"]["crop_records"],
        "oracle": channel_counts["oracle"]["crop_records"],
        "recompute": recomputed_crops,
    }
    for phase, count in expected_calls.items():
        actual = [
            event for event in events if event["phase"] == phase and event["counter"] == "ocr_calls"
        ]
        _same(len(actual), count, "native event coverage")
        if any(event["native_id"] not in used for event in actual):
            raise ValueError("unmatched native OCR invocation")
    image_count = sum(
        PurePosixPath(name).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
        for name in files
    )
    prior = scope["known_before_audit_from_closed_public_report"]
    observed = {
        "primary_parser_accepted": historical["primary"]["success"],
        "primary_parser_rejected": historical["primary"]["invalid_tsv"],
        "oracle_parser_accepted": historical["oracle"]["success"],
        "oracle_parser_rejected": historical["oracle"]["invalid_tsv"],
        "word_rows_outside_native_parent_line": sum(
            row["word_line_conflicts"] for row in channel_counts.values()
        ),
        "maximum_processed_pixel_overhang": max(
            row["maximum_positive_overhang"] for row in channel_counts.values()
        ),
    }
    comparisons = {
        key: {
            "historical": _integer(prior[key], 0, 1_000_000),
            "observed": value,
            "matches": prior[key] == value,
        }
        for key, value in observed.items()
    }
    conflict_breakdown = {}
    for channel in ("primary", "oracle"):
        conflicts = [
            row
            for record in records
            if record["channel"] == channel
            for row in record["geometry"]["rows"]
            if row["word_within_parent_line"] is False
        ]
        conflict_breakdown[channel] = {
            "word_rows": len(conflicts),
            "inside_processed_image": sum(row["inside_processed_image"] for row in conflicts),
            "inside_content_excluding_padding": sum(row["inside_content"] for row in conflicts),
            "outside_processed_image": sum(not row["inside_processed_image"] for row in conflicts),
            "overlap_padding_inside_image": sum(
                row["inside_processed_image"] and not row["inside_content"] for row in conflicts
            ),
            "affine_containment_relation_preserved": sum(
                row["affine_containment_preserved"] is True for row in conflicts
            ),
            "positive_overhang_sides": {
                side: sum(row["signed_overhang"][index] > 0 for row in conflicts)
                for index, side in enumerate(("left", "top", "right", "bottom"))
            },
            "counts_describe_saved_native_boxes_only": True,
        }
    relations = [line["relations"] for frame in frames for line in frame["manual_region_coverage"]]
    manual_coverage = {
        "scope": "saved_primary_crops_vs_partial_manual_reference_boxes",
        "reference_line_records": len(relations),
        "contained_by_at_least_one_primary_crop": sum(
            any(row["contains_reference_bbox"] for row in lines) for lines in relations
        ),
        "intersects_but_not_contained": sum(
            not any(row["contains_reference_bbox"] for row in lines)
            and any(row["intersection_fraction"]["numerator"] > 0 for row in lines)
            for lines in relations
        ),
        "no_primary_crop_intersection": sum(
            not any(row["intersection_fraction"]["numerator"] > 0 for row in lines)
            for lines in relations
        ),
        "pixel_content_verified": False,
        "detection_accuracy": None,
        "text_accuracy": None,
    }
    public = {
        "schema_version": 1,
        "kind": "saved_actor_text_geometry_audit_summary",
        "status": (
            "completed_with_unresolved_hierarchy"
            if any(row["hierarchy_invalid_crops"] for row in channel_counts.values())
            else (
                "completed"
                if all(row["matches"] for row in comparisons.values())
                else "completed_with_historical_discrepancies"
            )
        ),
        "archive_sha256": _sha(archive),
        "archive_bytes": len(archive),
        "archive_members": len(files),
        "archive_uncompressed_bytes": sum(map(len, files.values())),
        "frame_count": len(frames),
        "channels": {key: dict(value) for key, value in channel_counts.items()},
        "historical_parser_statuses": {key: dict(value) for key, value in historical.items()},
        "historical_comparison": comparisons,
        "conflict_geometry": conflict_breakdown,
        "manual_region_geometry": manual_coverage,
        "archived_native_invocations": {
            "primary_ocr": expected_calls["primary"],
            "oracle_ocr": expected_calls["oracle"],
            "recomputation_ocr_identity_only": expected_calls["recompute"],
            "metadata_version_queries": sum(
                event["counter"] == "metadata_calls" for event in events
            ),
            "total": len(events),
            "new_invocations_performed_by_this_audit": 0,
        },
        "recomputation_identity_only_crop_records": recomputed_crops,
        "recomputation_reports_byte_identical": True,
        "reference": {
            "line_count": sum(readability.values()),
            "readability": readability,
            "exact_text_nonnull": 0,
            "unreviewed_background_is_negative": False,
            "text_accuracy": None,
            "text_accuracy_denominator": None,
        },
        "duplicate_input_groups": sum(len(value) > 1 for value in source_keys.values()),
        "duplicate_input_records": sum(
            len(value) for value in source_keys.values() if len(value) > 1
        ),
        "zero_caption_primary_frames": sum(frame["primary_crop_count"] == 0 for frame in frames),
        "pixel_evidence": {
            "image_members": image_count,
            "source_pixels_verified": False,
            "crop_pixels_verified": False,
            "processed_pixels_verified": False,
            "status": "unavailable_in_archive"
            if image_count == 0
            else "not_bound_or_verified_by_this_metadata_audit",
            "geometry_overlays_created": False,
        },
        "native_tsv_semantics": "unsupported_or_unknown",
        "diagnostic_calls": dict(_ZERO),
        "old_results_modified": False,
        "owner_identity_verified": False,
        "model_promoted": False,
        "actionable": False,
        "action_execution": "none",
        "ready_for_user_acceptance": False,
    }
    return {
        "public_summary": public,
        "private_diagnostic": {
            "schema_version": 1,
            "frames": frames,
            "records": records,
            "duplicate_inputs": [value for value in source_keys.values() if len(value) > 1],
            "sealed_file_inventory": {name: _sha(raw) for name, raw in files.items()},
            "public_summary": public,
        },
    }
