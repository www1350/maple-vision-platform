"""D08 previews and local ZIPs of explicitly selected, already saved evidence.

This module never replays, infers, captures, uploads or qualifies a release.
PNG output is a fresh RGB image with opaque pixel masks and no original metadata.
Text output contains selected lines/scalars only. Credential/name/path fields are
excluded conservatively; this is not a universal secret detector. A person must
review the exact derived files and explicitly confirm their frozen preview.
"""

from __future__ import annotations

import hashlib
import io
import math
import os
import re
import stat
import zipfile
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from PIL import Image, ImageDraw

from .catalog import canonical_json, strict_json
from .local_files import publish_new

MAX_SOURCES = 128
MAX_SELECTED = 32
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_MANIFEST_BYTES = 512 * 1024
MAX_SELECTION_BYTES = 256 * 1024
MAX_CONTEXT_BYTES = 8 * 1024
MAX_IMAGE_PIXELS = 16_777_216
MAX_TOTAL_IMAGE_PIXELS = 33_554_432
MAX_IMAGE_SIDE = 8192
MAX_TEXT_LINES = 4096
MAX_FIELDS = 4096
MAX_SELECTED_FIELDS = 256
MAX_LINE_BYTES = 65_536
MAX_MASKS = 128
MAX_PREVIEWS = 128
_HEX = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[0-9a-f]{32}")
_KINDS = {".png": "png", ".json": "json", ".jsonl": "jsonl", ".txt": "text", ".log": "text"}
_EXTENSIONS = {"png": ".png", "json": ".json", "jsonl": ".jsonl", "text": ".txt"}
_MEDIA = {
    "png": "image/png",
    "json": "application/json",
    "jsonl": "application/x-ndjson",
    "text": "text/plain; charset=utf-8",
}
_PRIVATE_KEYS = {
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "accesstoken",
    "refreshtoken",
    "apikey",
    "accesskey",
    "privatekey",
    "authorization",
    "cookie",
    "credential",
    "credentials",
    "sessionkey",
    "username",
    "name",
    "displayname",
    "fullname",
    "realname",
    "screenname",
    "loginname",
    "authheader",
    "account",
    "email",
    "phone",
    "chat",
    "nickname",
    "playername",
    "charactername",
    "windowtitle",
    "processtitle",
    "processpath",
    "executable",
    "filepath",
    "filename",
    "basename",
    "directory",
    "folder",
    "path",
    "login",
    "名字",
    "昵称",
    "姓名",
    "账号",
    "密码",
    "聊天",
    "令牌",
    "密钥",
}
_PRIVATE_FAMILIES = (
    "password",
    "credential",
    "secret",
    "token",
    "apikey",
    "accesskey",
    "privatekey",
    "authorization",
    "authheader",
    "cookie",
    "account",
    "username",
    "displayname",
    "fullname",
    "realname",
    "screenname",
    "loginname",
    "nickname",
    "playername",
    "charactername",
    "email",
    "phone",
    "filepath",
    "filename",
    "windowtitle",
    "processtitle",
    "windowcaption",
)
_SAFE_LABELS = {
    "timestamp",
    "timestamp_ms",
    "time_ms",
    "sequence",
    "source_sequence",
    "frame",
    "frame_index",
    "revision",
    "status",
    "state",
    "event",
    "kind",
    "phase",
    "code",
    "reason",
    "message",
    "duration_ms",
    "elapsed_ms",
    "timeout_ms",
    "count",
    "bytes",
    "width",
    "height",
    "x",
    "y",
    "confidence",
    "verified",
    "success",
    "blocking",
    "actionable",
    "remaining_steps",
    "schema_version",
    "source_line",
}
_SECRET_LINE = re.compile(
    r"(?i)(?:password|passwd|pwd|api[_ -]?key|access[_ -]?key|secret|token|"
    r"authorization|cookie|credential|密码|令牌|密钥)['\"]?\s*[:=]|"
    r"\bbearer\s+\S+|-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|"
    r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@"
)
_SCOPE = "selected_saved_evidence_projection_not_complete_original"
_SELECTION_KEYS = {
    "source_id",
    "expected_sha256",
    "rectangles",
    "line_numbers",
    "json_fields",
    "redact_literals",
}
_CONTEXT_KEYS = {
    "context_scope",
    "ledger_id",
    "ledger_revision",
    "plan_sha256",
    "binding_sha256",
    "entry_revisions",
}
_RUN_CONTEXT_KEYS = _CONTEXT_KEYS | {"saved_run_projection_ids"}
_RECORDING_CONTEXT_KEYS = _RUN_CONTEXT_KEYS | {"recording_projection"}
_PRACTICE_CONTEXT_KEYS = {
    "context_scope",
    "practice_id",
    "practice",
    "observed_environment",
    "ready_for_user_acceptance",
}
_PRACTICE_ASSETS = {
    "diagnostic": ("json", None, ["scene-start", "target-wait"]),
    "events": ("json", None, ["scene-start", "target-wait"]),
    "start-frame": ("png", 0, ["scene-start"]),
    "wait-frame": ("png", 1, ["target-wait"]),
}
_PRACTICE_EVENTS = [
    {
        "event_id": "scene-start",
        "sequence": 0,
        "illustrated_time_ms": "0",
        "frame_asset_id": "start-frame",
        "code": "example_start",
    },
    {
        "event_id": "target-wait",
        "sequence": 1,
        "illustrated_time_ms": "1000",
        "frame_asset_id": "wait-frame",
        "code": "example_target_wait",
    },
]
_SAFE_PACKAGE_VERSION = re.compile(
    r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(?:(?:a|b|rc|\.post|\.dev)[0-9]{1,4})?"
)


class FeedbackConflict(ValueError):
    """The reviewed preview or its saved source has changed, or output exists."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _encoded(value: object, limit: int, label: str) -> bytes:
    try:
        raw = (canonical_json(value) + "\n").encode("utf-8")
        strict_json(raw.decode("utf-8"))
    except (UnicodeError, RecursionError, TypeError, ValueError) as exc:
        raise ValueError(label + " must be bounded strict JSON") from exc
    if len(raw) > limit:
        raise ValueError(label + " exceeds its byte limit")
    return raw


def _object(value: object, label: str, keys: set[str] | None = None) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError(label + " must be an object")
    if keys is not None and set(value) != keys:
        raise ValueError(label + " has invalid fields")
    return value


def _integer(value: object, minimum: int, maximum: int, label: str) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("invalid " + label)
    return value


def _digest(value: object) -> str:
    if not isinstance(value, str) or _HEX.fullmatch(value) is None:
        raise ValueError("invalid feedback SHA-256")
    return value


def _identity(value: object) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise ValueError("invalid feedback identifier")
    return value


def _relative(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 512
        or any(ord(char) < 32 or char in "\\:" for char in value)
        or PurePosixPath(value).is_absolute()
        or PurePosixPath(value).as_posix() != value
        or len(value.split("/")) > 12
    ):
        raise ValueError("invalid feedback evidence path")
    for part in value.split("/"):
        reserved = part.split(".", 1)[0].lower()
        if (
            part in {".", ".."}
            or part.endswith((".", " "))
            or reserved
            in {
                "con",
                "prn",
                "aux",
                "nul",
                *(f"com{x}" for x in range(1, 10)),
                *(f"lpt{x}" for x in range(1, 10)),
            }
        ):
            raise ValueError("invalid feedback evidence path")
    return value


def _not_link(info: os.stat_result) -> bool:
    return not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400)


def _directories(path: Path, *, missing: bool = False) -> tuple[tuple[int, int], ...]:
    fingerprints = []
    for item in reversed([path, *path.parents]):
        try:
            info = item.lstat()
        except FileNotFoundError:
            if missing:
                break
            raise ValueError("feedback directory is missing") from None
        if not _not_link(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("feedback directories must not be links or special files")
        fingerprints.append((info.st_dev, info.st_ino))
    return tuple(fingerprints)


def _read(path: Path, limit: int) -> bytes:
    """Reject symlink parents and changing/nonregular files, including FIFO races."""
    parents = _directories(path.parent)
    try:
        before = path.lstat()
        if not _not_link(before) or not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError("feedback file is not a bounded regular file")
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_BINARY", 0)
        )
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or opened.st_size > limit:
                raise ValueError("feedback file is not a bounded regular file")
            raw = stream.read(limit + 1)
            after_read = os.fstat(stream.fileno())
        after = path.lstat()
    except OSError as exc:
        raise FeedbackConflict("feedback evidence is missing or unreadable") from exc
    identities = [
        (x.st_dev, x.st_ino, x.st_size, x.st_mtime_ns) for x in (before, opened, after_read, after)
    ]
    if (
        len(raw) > limit
        or len(raw) != opened.st_size
        or len(set(identities)) != 1
        or not _not_link(after)
        or parents != _directories(path.parent)
    ):
        raise FeedbackConflict("feedback evidence changed while being read")
    return raw


def _mkdir(path: Path) -> None:
    for item in reversed([path, *path.parents]):
        if not item.exists():
            _directories(item.parent)
            item.mkdir(exist_ok=True)
        _directories(item)


def _publish(
    path: Path,
    data: bytes,
    limit: int,
    label: str,
    parent_identity: tuple[tuple[int, int], ...],
) -> None:
    if _directories(path.parent) != parent_identity:
        raise FeedbackConflict("feedback output directory changed")
    publish_new(path, data, limit, label)
    if _directories(path.parent) != parent_identity:
        raise FeedbackConflict("feedback output directory changed during publication")


def _text(raw: bytes) -> str:
    if len(raw) > MAX_TEXT_BYTES:
        raise ValueError("feedback text exceeds its byte limit")
    try:
        result = raw.decode("utf-8")
    except UnicodeError as exc:
        raise ValueError("feedback text must be UTF-8") from exc
    if "\x00" in result:
        raise ValueError("feedback text contains a NUL")
    return result


def _lines(raw: bytes) -> list[str]:
    rows = _text(raw).split("\n")
    if rows and rows[-1] == "":
        rows.pop()
    rows = [row.removesuffix("\r") for row in rows]
    if len(rows) > MAX_TEXT_LINES or any(len(row.encode("utf-8")) > MAX_LINE_BYTES for row in rows):
        raise ValueError("feedback text exceeds line limits")
    return rows


def _json(raw: bytes) -> Any:
    try:
        return strict_json(_text(raw))
    except (ValueError, RecursionError) as exc:
        raise ValueError("feedback source must be strict bounded JSON") from exc


def _json_rows(raw: bytes, kind: str) -> list[tuple[int, Any]]:
    if kind == "json":
        return [(1, _json(raw))]
    rows = _lines(raw)
    return [(index, _json(row.encode("utf-8"))) for index, row in enumerate(rows, 1)]


def _private(parts: Sequence[str]) -> bool:
    for part in parts:
        # Covers common snake/camel/header variants without publishing their
        # values. This remains a conservative family filter, not a universal
        # privacy classifier; unrecognized values still require explicit review.
        normalized = re.sub(r"[\W_]+", "", part).casefold()
        if (
            normalized in _PRIVATE_KEYS
            or normalized.endswith("path")
            or any(word in normalized for word in _PRIVATE_FAMILIES)
        ):
            return True
    return False


def _pointer(parts: Sequence[str]) -> str:
    return "".join("/" + part.replace("~", "~0").replace("/", "~1") for part in parts)


def _parts(value: object) -> list[str]:
    if not isinstance(value, str) or len(value) > 512 or (value and not value.startswith("/")):
        raise ValueError("invalid JSON field pointer")
    if re.search(r"~(?![01])", value):
        raise ValueError("invalid JSON field pointer escape")
    parts = (
        [part.replace("~1", "/").replace("~0", "~") for part in value.split("/")[1:]]
        if value
        else []
    )
    if len(parts) > 32:
        raise ValueError("feedback JSON exceeds nesting limit")
    return parts


def _leaf(value: Any, parts: Sequence[str]) -> Any:
    current = value
    try:
        for part in parts:
            if isinstance(current, dict):
                current = current[part]
            elif isinstance(current, list) and re.fullmatch(r"0|[1-9][0-9]*", part):
                current = current[int(part)]
            else:
                raise ValueError("selected JSON field does not exist")
    except (KeyError, IndexError, ValueError) as exc:
        raise ValueError("selected JSON field does not exist") from exc
    if isinstance(current, dict | list):
        raise ValueError("only individual JSON scalar fields may be selected")
    return current


def _fields(value: Any, line: int) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    pending: list[tuple[Any, list[str]]] = [(value, [])]
    visited = 0
    while pending:
        current, parts = pending.pop()
        visited += 1
        if len(parts) > 32 or visited + len(pending) > MAX_FIELDS:
            raise ValueError("feedback JSON exceeds field/nesting limits")
        if isinstance(current, dict):
            if visited + len(pending) + len(current) > MAX_FIELDS:
                raise ValueError("feedback JSON exceeds field/nesting limits")
            pending.extend((child, [*parts, key]) for key, child in reversed(list(current.items())))
        elif isinstance(current, list):
            if visited + len(pending) + len(current) > MAX_FIELDS:
                raise ValueError("feedback JSON exceeds field/nesting limits")
            pending.extend(
                (child, [*parts, str(index)]) for index, child in reversed(list(enumerate(current)))
            )
        else:
            blocked = _private(parts) or (
                isinstance(current, str) and _SECRET_LINE.search(current) is not None
            )
            result.append(
                {
                    "line": line,
                    "pointer": _pointer(parts),
                    "label": _pointer(parts) or "根字段",
                    "value": None if blocked else current,
                    "selectable": not blocked,
                    "reason": "credential_or_private_field" if blocked else None,
                }
            )
    return result


def _redactions(value: object) -> list[str]:
    if (
        not isinstance(value, list)
        or len(value) > 64
        or any(
            not isinstance(item, str) or not item or len(item) > 1024 or "\x00" in item
            for item in value
        )
    ):
        raise ValueError("invalid literal redactions")
    if len(set(value)) != len(value):
        raise ValueError("duplicate literal redactions")
    return sorted(value, key=lambda item: (-len(item), item))


def _redact(value: str, literals: Sequence[str]) -> str:
    for literal in literals:
        value = value.replace(literal, "[已遮盖]")
    return value


def _png(raw: bytes) -> Image.Image:
    try:
        with Image.open(io.BytesIO(raw)) as image:
            width, height = image.size
            if (
                image.format != "PNG"
                or getattr(image, "n_frames", 1) != 1
                or not 0 < width <= MAX_IMAGE_SIDE
                or not 0 < height <= MAX_IMAGE_SIDE
                or width * height > MAX_IMAGE_PIXELS
            ):
                raise ValueError("feedback PNG exceeds image limits or is animated")
            image.verify()
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
            rgba = image.convert("RGBA")
            result = Image.new("RGB", image.size, (255, 255, 255))
            result.paste(rgba, (0, 0), rgba.getchannel("A"))
            return result
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("feedback source is not a valid bounded PNG") from exc


def _rectangles(value: object, width: int, height: int) -> list[dict[str, int]]:
    if not isinstance(value, list) or len(value) > MAX_MASKS:
        raise ValueError("invalid PNG redaction rectangles")
    result = []
    for row in value:
        item = _object(row, "redaction rectangle", {"x", "y", "width", "height"})
        x = _integer(item["x"], 0, width - 1, "redaction x")
        y = _integer(item["y"], 0, height - 1, "redaction y")
        w = _integer(item["width"], 1, width - x, "redaction width")
        h = _integer(item["height"], 1, height - y, "redaction height")
        result.append({"x": x, "y": y, "width": w, "height": h})
    return result


def _decimal_integer(value: object, minimum: int, maximum: int, label: str) -> int:
    if (
        not isinstance(value, str)
        or len(value) > 40
        or re.fullmatch(r"-?(?:0|[1-9][0-9]*)", value) is None
    ):
        raise ValueError("invalid " + label)
    number = int(value)
    if str(number) != value or not minimum <= number <= maximum:
        raise ValueError("invalid " + label)
    return number


def _recording_ranges(sequences: Sequence[int]) -> list[dict[str, int]]:
    ranges: list[dict[str, int]] = []
    for sequence in sequences:
        if ranges and ranges[-1]["end_exclusive"] == sequence:
            ranges[-1]["end_exclusive"] += 1
        else:
            ranges.append({"start": sequence, "end_exclusive": sequence + 1})
    return ranges


def _recording_context(value: object) -> dict[str, Any]:
    item = _object(
        value,
        "recording feedback context",
        {
            "projection_id",
            "session_id",
            "source_manifest_sha256",
            "capture_sha256",
            "frame_count",
            "source_start_frame",
            "projection_range",
            "included_ranges",
            "omitted_ranges",
            "timing",
            "frames",
        },
    )
    for field in ("projection_id", "session_id", "source_manifest_sha256", "capture_sha256"):
        _digest(item[field])
    count = _integer(item["frame_count"], 1, 10_000, "recording frame count")
    source_start = _decimal_integer(item["source_start_frame"], 0, 2**53, "source start frame")
    projection_range = _object(
        item["projection_range"], "recording projection range", {"start", "end_exclusive"}
    )
    start = _integer(projection_range["start"], 0, count - 1, "recording range start")
    end = _integer(
        projection_range["end_exclusive"],
        start + 1,
        min(start + 16, count),
        "recording range end",
    )
    timing = _object(
        item["timing"],
        "recording timing",
        {"accuracy", "timebase", "fps", "video_clock", "session_origin"},
    )
    origin = _object(
        timing["session_origin"],
        "recording time origin",
        {"sequence", "source_frame_index", "timestamp_ms", "pts"},
    )
    _integer(origin["sequence"], 0, 0, "recording origin sequence")
    if origin["source_frame_index"] != str(source_start) or origin["timestamp_ms"] != "0":
        raise ValueError("recording time origin changed")
    clock = None
    origin_pts = None
    rate = None
    if timing["accuracy"] == "source_pts":
        spec = _object(
            timing["video_clock"], "recording clock", {"stream_index", "numerator", "denominator"}
        )
        _integer(spec["stream_index"], 0, 2**31 - 1, "recording stream index")
        clock = Fraction(
            _integer(spec["numerator"], 1, 2**31 - 1, "recording clock numerator"),
            _integer(spec["denominator"], 1, 2**31 - 1, "recording clock denominator"),
        )
        origin_pts = _decimal_integer(origin["pts"], -(2**63), 2**63 - 1, "recording origin PTS")
        if timing["timebase"] != "video_presentation_ticks" or timing["fps"] is not None:
            raise ValueError("recording PTS clock changed")
    elif timing["accuracy"] == "nominal_fps_only":
        fps = timing["fps"]
        if (
            type(fps) not in (int, float)
            or not math.isfinite(fps)
            or not 0.1 <= fps <= 240
            or timing["timebase"] not in {"nominal_fps_user", "nominal_fps_video_metadata"}
            or timing["video_clock"] is not None
            or origin["pts"] is not None
        ):
            raise ValueError("invalid recording nominal clock")
        rate = float(fps)
    else:
        raise ValueError("invalid recording timing accuracy")
    frames = item["frames"]
    if not isinstance(frames, list) or not 1 <= len(frames) <= 16:
        raise ValueError("invalid recording feedback frame mapping")
    sequences = []
    source_ids = set()
    previous_pts = None
    for value in frames:
        frame = _object(
            value,
            "recording feedback frame",
            {"source_id", "sequence", "source_frame_index", "timestamp_ms", "pts"},
        )
        source_id = _digest(frame["source_id"])
        sequence = _integer(frame["sequence"], start, end - 1, "recording sequence")
        if source_id in source_ids:
            raise ValueError("duplicate recording feedback source")
        source_ids.add(source_id)
        sequences.append(sequence)
        if frame["source_frame_index"] != str(source_start + sequence):
            raise ValueError("recording source frame index changed")
        timestamp = _decimal_integer(frame["timestamp_ms"], 0, 2**128 - 1, "recording timestamp")
        if clock is not None and origin_pts is not None:
            pts = _decimal_integer(frame["pts"], -(2**63), 2**63 - 1, "recording PTS")
            if (
                (sequence == 0 and pts != origin_pts)
                or (sequence > 0 and pts <= origin_pts)
                or (previous_pts is not None and pts <= previous_pts)
                or timestamp != round((pts - origin_pts) * clock * 1000)
            ):
                raise ValueError("recording frame PTS/timestamp mapping changed")
            previous_pts = pts
        elif rate is None or frame["pts"] is not None or timestamp != round(sequence * 1000 / rate):
            raise ValueError("recording nominal timestamp mapping changed")
    if sequences != sorted(set(sequences)):
        raise ValueError("recording feedback sequences must be unique and sorted")
    included = _recording_ranges(sequences)
    omitted = _recording_ranges([number for number in range(count) if number not in sequences])
    if canonical_json(item["included_ranges"]) != canonical_json(included) or canonical_json(
        item["omitted_ranges"]
    ) != canonical_json(omitted):
        raise ValueError("recording feedback included/omitted ranges changed")
    return item


def _practice_environment(value: object) -> dict[str, Any]:
    """A deliberately small environment vocabulary; no host/user/path strings."""
    item = _object(
        value,
        "practice observed environment",
        {
            "operating_system",
            "architecture",
            "python_implementation",
            "python_version",
            "package_name",
            "package_version",
        },
    )
    if (
        item["operating_system"] not in ("Windows", "Linux", "Darwin", "other")
        or item["architecture"] not in ("x86_64", "x86", "arm64", "arm", "other")
        or item["python_implementation"] not in ("CPython", "PyPy", "other")
        or not isinstance(item["python_version"], str)
        or re.fullmatch(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}", item["python_version"]) is None
        or item["package_name"] != "maple-vision-platform"
    ):
        raise ValueError("invalid practice observed environment")
    version = item["package_version"]
    if version is not None and (
        not isinstance(version, str) or _SAFE_PACKAGE_VERSION.fullmatch(version) is None
    ):
        raise ValueError("practice package version is not safely exportable")
    return _object(strict_json(canonical_json(item)), "practice observed environment")


def _practice_context(item: dict[str, Any]) -> None:
    if set(item) != _PRACTICE_CONTEXT_KEYS or item["ready_for_user_acceptance"] is not False:
        raise ValueError("invalid practice feedback context fields")
    _identity(item["practice_id"])
    _practice_environment(item["observed_environment"])
    practice = _object(
        item["practice"],
        "practice feedback scenario",
        {
            "example_id",
            "source_manifest_sha256",
            "capture_sha256",
            "scope",
            "selected_assets",
            "omitted_asset_ids",
            "events",
            "event_links_are_source_associations_only",
            "is_execution_attempt",
            "real_client_result",
            "claims_action_success",
            "attempt_denominator_contribution",
        },
    )
    if (
        practice["example_id"] != "target-wait-v1"
        or practice["scope"] != "self_authored_feedback_practice"
        or practice["event_links_are_source_associations_only"] is not True
        or any(
            practice[key] is not False
            for key in ("is_execution_attempt", "real_client_result", "claims_action_success")
        )
        or canonical_json(practice["events"]) != canonical_json(_PRACTICE_EVENTS)
    ):
        raise ValueError("practice scenario is not the fixed authored example")
    _integer(practice["attempt_denominator_contribution"], 0, 0, "practice attempt contribution")
    _digest(practice["source_manifest_sha256"])
    _digest(practice["capture_sha256"])
    assets = practice["selected_assets"]
    if not isinstance(assets, list) or not 1 <= len(assets) <= len(_PRACTICE_ASSETS):
        raise ValueError("practice feedback needs bounded selected assets")
    asset_ids, source_ids = [], set()
    for value in assets:
        asset = _object(
            value,
            "selected practice asset",
            {"source_id", "asset_id", "kind", "frame_sequence", "event_ids", "coverage"},
        )
        asset_id = asset["asset_id"]
        if not isinstance(asset_id, str) or asset_id not in _PRACTICE_ASSETS:
            raise ValueError("unknown practice asset")
        kind, frame, events = _PRACTICE_ASSETS[asset_id]
        if canonical_json(
            [asset["kind"], asset["frame_sequence"], asset["event_ids"], asset["coverage"]]
        ) != canonical_json(
            [
                kind,
                frame,
                events,
                "visible_pixels_only" if kind == "png" else "selected_fields_only",
            ]
        ):
            raise ValueError("practice asset role or coverage changed")
        source_id = _digest(asset["source_id"])
        if source_id in source_ids:
            raise ValueError("duplicate practice source")
        source_ids.add(source_id)
        asset_ids.append(asset_id)
    if sorted(set(asset_ids)) != asset_ids:
        raise ValueError("practice assets must be unique and sorted")
    omitted = sorted(set(_PRACTICE_ASSETS) - set(asset_ids))
    if canonical_json(practice["omitted_asset_ids"]) != canonical_json(omitted):
        raise ValueError("practice omitted asset inventory changed")


def _context_sources(context: dict[str, Any] | None, entries: Sequence[dict[str, Any]]) -> None:
    if context is None:
        return
    selected = {_digest(row.get("source_id")): row for row in entries}
    if context.get("context_scope") == "owned_desktop_feedback_only":
        assets = context["owned_desktop"]["selected_assets"]
        if set(selected) != {asset["source_id"] for asset in assets}:
            raise FeedbackConflict("owned desktop context does not match selected sources")
        for asset in assets:
            if selected[asset["source_id"]].get("kind") != asset["kind"]:
                raise FeedbackConflict("owned desktop context has a different selected media kind")
    if "practice" in context:
        assets = context["practice"]["selected_assets"]
        if set(selected) != {asset["source_id"] for asset in assets}:
            raise FeedbackConflict("practice context does not match the selected source inventory")
        for asset in assets:
            if selected[asset["source_id"]].get("kind") != asset["kind"]:
                raise FeedbackConflict("practice asset is not the selected media kind")
    for frame in context.get("recording_projection", {}).get("frames", []):
        source = selected.get(frame["source_id"])
        if source is None or source.get("kind") != "png":
            raise FeedbackConflict("recording timing does not name a selected PNG source")


def _context(value: object) -> dict[str, Any] | None:
    if value is None:
        return None
    item = _object(value, "feedback context")
    _encoded(item, MAX_CONTEXT_BYTES, "feedback context")
    if item.get("context_scope") == "owned_desktop_feedback_only":
        from .owned_desktop_feedback import validate_owned_desktop_feedback_context

        return validate_owned_desktop_feedback_context(item)
    if item.get("context_scope") == "feedback_practice_only":
        _practice_context(item)
        return _object(strict_json(canonical_json(item)), "feedback context")
    if set(item) not in (_CONTEXT_KEYS, _RUN_CONTEXT_KEYS, _RECORDING_CONTEXT_KEYS):
        raise ValueError("invalid feedback context fields")
    if item["context_scope"] not in {
        "acceptance_record_only",
        "acceptance_record_and_saved_run_projection",
        "acceptance_record_and_recording_projection",
    }:
        raise ValueError("invalid feedback context scope")
    _identity(item["ledger_id"])
    revision = _integer(item["ledger_revision"], 0, 10_000, "ledger revision")
    _digest(item["plan_sha256"])
    _digest(item["binding_sha256"])
    revisions = item["entry_revisions"]
    if not isinstance(revisions, list) or len(revisions) > 1024:
        raise ValueError("invalid feedback entry revisions")
    for number in revisions:
        _integer(number, 1, revision, "entry revision")
    if sorted(set(revisions)) != revisions:
        raise ValueError("feedback entry revisions must be unique and sorted")
    projection_ids = item.get("saved_run_projection_ids")
    if item["context_scope"] == "acceptance_record_only":
        if set(item) != _CONTEXT_KEYS:
            raise ValueError("acceptance-only feedback cannot bind run projections")
    else:
        recording = item["context_scope"] == "acceptance_record_and_recording_projection"
        if not recording and set(item) != _RUN_CONTEXT_KEYS:
            raise ValueError("invalid saved run feedback context fields")
        if (
            not isinstance(projection_ids, list)
            or len(projection_ids) > 128
            or (not recording and not projection_ids)
        ):
            raise ValueError("invalid saved run projection identities")
        for identity in projection_ids:
            _digest(identity)
        if sorted(set(projection_ids)) != projection_ids:
            raise ValueError("saved run projection identities must be unique and sorted")
    if item["context_scope"] == "acceptance_record_and_recording_projection":
        if set(item) != _RECORDING_CONTEXT_KEYS:
            raise ValueError("recording feedback context is incomplete")
        _recording_context(item["recording_projection"])
    elif "recording_projection" in item:
        raise ValueError("recording feedback scope is missing")
    return _object(
        strict_json(_encoded(item, MAX_CONTEXT_BYTES, "feedback context").decode()),
        "feedback context",
    )


def _source_lines(value: object) -> list[int]:
    if not isinstance(value, list) or not value:
        raise FeedbackConflict("feedback projection needs source lines")
    for number in value:
        _integer(number, 1, MAX_TEXT_LINES, "projection source line")
    if sorted(set(value)) != value:
        raise FeedbackConflict("feedback projection source lines changed")
    return value


def _plain_rgb_png(content: bytes, width: int, height: int) -> None:
    """Reject metadata/hidden payloads without requiring one encoder's bytes."""
    if not content.startswith(b"\x89PNG\r\n\x1a\n"):
        raise FeedbackConflict("feedback PNG signature changed")
    expected_header = width.to_bytes(4, "big") + height.to_bytes(4, "big") + b"\x08\x02\x00\x00\x00"
    expected_pixels = height * (width * 3 + 1)  # RGB8 rows plus PNG filter bytes.
    decoder = zlib.decompressobj()
    position, chunks, inflated = 8, 0, 0
    header = data = end_seen = False
    while position < len(content):
        chunks += 1
        if chunks > 1024 or len(content) - position < 12:
            raise FeedbackConflict("feedback PNG chunk limits changed")
        length = int.from_bytes(content[position : position + 4], "big")
        end = position + 12 + length
        if end > len(content):
            raise FeedbackConflict("feedback PNG chunk is incomplete")
        tag = content[position + 4 : position + 8]
        payload = content[position + 8 : end - 4]
        crc = zlib.crc32(payload, zlib.crc32(tag)) & 0xFFFFFFFF
        if crc != int.from_bytes(content[end - 4 : end], "big"):
            raise FeedbackConflict("feedback PNG chunk checksum changed")
        if tag == b"IHDR":
            if chunks != 1 or payload != expected_header:
                raise FeedbackConflict("feedback PNG must contain only visible RGB8 pixels")
            header = True
        elif tag == b"IDAT":
            if not header:
                raise FeedbackConflict("feedback PNG chunk order changed")
            data = True
            try:
                decoded = decoder.decompress(payload, expected_pixels - inflated + 1)
            except zlib.error as exc:
                raise FeedbackConflict("feedback PNG pixel stream changed") from exc
            inflated += len(decoded)
            if inflated > expected_pixels or decoder.unused_data or decoder.unconsumed_tail:
                raise FeedbackConflict("feedback PNG contains excess or hidden pixel-stream bytes")
        elif tag == b"IEND":
            if payload or not data or end != len(content):
                raise FeedbackConflict("feedback PNG contains extra or missing chunks")
            end_seen = True
        else:
            raise FeedbackConflict("feedback PNG contains metadata or unsupported chunks")
        position = end
    if not end_seen or not decoder.eof or inflated != expected_pixels:
        raise FeedbackConflict("feedback PNG pixel stream is incomplete")


def _validate_derived(entry: dict[str, Any], content: bytes) -> int:
    """Validate the persisted public projection, without reopening raw media."""
    kind = entry["kind"]
    transform = _object(entry["transform"], "feedback transform")
    if transform.get("original_included") is not False:
        raise FeedbackConflict("feedback projection must not contain original files")
    if kind == "png":
        _object(
            transform,
            "PNG transform",
            {"kind", "rectangles", "metadata_removed", "original_included"},
        )
        width = _integer(entry["width"], 1, MAX_IMAGE_SIDE, "preview width")
        height = _integer(entry["height"], 1, MAX_IMAGE_SIDE, "preview height")
        if (
            transform["kind"] != "fresh_rgb_png_with_opaque_masks"
            or transform["metadata_removed"] is not True
            or width * height > MAX_IMAGE_PIXELS
        ):
            raise FeedbackConflict("feedback PNG transform changed")
        masks = _rectangles(transform["rectangles"], width, height)
        _plain_rgb_png(content, width, height)
        with _png(content) as image:
            if image.size != (width, height):
                raise FeedbackConflict("feedback preview dimensions changed")
            for mask in masks:
                x, y, w, h = (mask[key] for key in ("x", "y", "width", "height"))
                with image.crop((x, y, x + w, y + h)) as region:
                    if region.getbbox() is not None:
                        raise FeedbackConflict("feedback PNG mask pixels changed")
        return width * height
    if kind == "text":
        _object(
            transform,
            "text transform",
            {
                "kind",
                "source_lines",
                "omitted_lines",
                "literal_redaction_count",
                "original_included",
            },
        )
        if transform["kind"] != "selected_text_lines":
            raise FeedbackConflict("feedback text transform changed")
        numbers = _source_lines(transform["source_lines"])
        _integer(transform["omitted_lines"], 0, MAX_TEXT_LINES, "omitted line count")
        lines = _lines(content)
        if len(numbers) != len(lines) or any(
            not line.startswith(f"[{number}] ") or _SECRET_LINE.search(line)
            for number, line in zip(numbers, lines, strict=True)
        ):
            raise FeedbackConflict("feedback text projection changed")
    else:
        _object(
            transform,
            "JSON transform",
            {
                "kind",
                "selected_field_count",
                "source_lines",
                "original_keys_and_structure_included",
                "literal_redaction_count",
                "original_included",
            },
        )
        if (
            transform["kind"] != "selected_json_scalar_fields"
            or transform["original_keys_and_structure_included"] is not False
        ):
            raise FeedbackConflict("feedback JSON transform changed")
        numbers = _source_lines(transform["source_lines"])
        count = _integer(
            transform["selected_field_count"], 1, MAX_SELECTED_FIELDS, "selected field count"
        )
        rows = [value for _, value in _json_rows(content, kind)]
        if len(rows) != len(numbers):
            raise FeedbackConflict("feedback JSON source lines changed")
        field_ids: set[str] = set()
        for number, row in zip(numbers, rows, strict=True):
            row = _object(row, "feedback JSON projection", {"source_line", "fields"})
            if type(row["source_line"]) is not int or row["source_line"] != number:
                raise FeedbackConflict("feedback JSON source line changed")
            fields = row["fields"]
            if not isinstance(fields, list) or not fields:
                raise FeedbackConflict("feedback JSON projected fields changed")
            for field in fields:
                item = _object(field, "feedback projected field", {"field_id", "label", "value"})
                if (
                    not isinstance(item["field_id"], str)
                    or item["field_id"] in field_ids
                    or not isinstance(item["label"], str)
                    or item["label"] not in (_SAFE_LABELS | {"selected_field"})
                    or isinstance(item["value"], dict | list)
                    or (isinstance(item["value"], str) and _SECRET_LINE.search(item["value"]))
                ):
                    raise FeedbackConflict("feedback JSON projected field changed")
                field_ids.add(item["field_id"])
        if field_ids != {f"field-{index:04d}" for index in range(1, count + 1)}:
            raise FeedbackConflict("feedback JSON projected field inventory changed")
        canonical = b"".join(_encoded(row, MAX_TEXT_BYTES, "JSON projection") for row in rows)
        if canonical != content:
            raise FeedbackConflict("feedback JSON projection encoding changed")
    _integer(transform["literal_redaction_count"], 0, 64, "literal redaction count")
    return 0


def _manifest(raw: bytes, identity: str) -> dict[str, Any]:
    result = _object(
        strict_json(raw.decode("utf-8")),
        "feedback manifest",
        {
            "schema_version",
            "kind",
            "preview_id",
            "scope",
            "context_scope",
            "context",
            "files",
            "excluded_source_count",
            "original_files_included",
            "source_paths_included",
            "automatic_secret_detection_complete",
            "privacy_review_required",
            "model_calls",
            "replay_calls",
            "external_upload",
            "ready_for_user_acceptance",
        },
    )
    if (
        type(result["schema_version"]) is not int
        or result["schema_version"] != 1
        or result["kind"] != "local_saved_evidence_feedback"
        or result["preview_id"] != identity
        or result["scope"] != _SCOPE
        or any(
            result[key] is not False
            for key in (
                "original_files_included",
                "source_paths_included",
                "automatic_secret_detection_complete",
                "external_upload",
                "ready_for_user_acceptance",
            )
        )
        or result["privacy_review_required"] is not True
        or type(result["model_calls"]) is not int
        or result["model_calls"] != 0
        or type(result["replay_calls"]) is not int
        or result["replay_calls"] != 0
    ):
        raise FeedbackConflict("feedback manifest scope or identity changed")
    context = _context(result["context"])
    if result["context_scope"] != (
        "selected_saved_evidence_only" if context is None else context["context_scope"]
    ):
        raise FeedbackConflict("feedback manifest context changed")
    entries = result["files"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_SELECTED:
        raise FeedbackConflict("feedback manifest file inventory changed")
    _context_sources(context, [_object(entry, "feedback manifest entry") for entry in entries])
    _integer(result["excluded_source_count"], 0, MAX_SOURCES, "excluded source count")
    return result


def _entry(value: object, index: int) -> tuple[dict[str, Any], str]:
    entry = _object(value, "feedback preview file")
    keys = {
        "file_id",
        "archive_path",
        "media_type",
        "bytes",
        "sha256",
        "source_id",
        "source_sha256",
        "source_bytes",
        "kind",
        "transform",
    }
    kind = entry.get("kind")
    if (
        not isinstance(kind, str)
        or kind not in _EXTENSIONS
        or set(entry) != (keys | ({"width", "height"} if kind == "png" else set()))
    ):
        raise FeedbackConflict("feedback preview file fields changed")
    file_id = f"file-{index:04d}"
    filename = file_id + _EXTENSIONS[kind]
    if (
        entry["file_id"] != file_id
        or entry["archive_path"] != "evidence/" + filename
        or entry["media_type"] != _MEDIA[kind]
    ):
        raise FeedbackConflict("feedback preview filename changed")
    _digest(entry["source_id"])
    _digest(entry["source_sha256"])
    _digest(entry["sha256"])
    _integer(entry["source_bytes"], 0, MAX_FILE_BYTES, "source bytes")
    _integer(entry["bytes"], 0, MAX_FILE_BYTES, "output bytes")
    return entry, filename


@dataclass(frozen=True)
class _Source:
    source_id: str
    path: str
    kind: str
    raw: bytes

    @property
    def sha256(self) -> str:
        return _sha(self.raw)


class FeedbackStore:
    """Explicit saved evidence allowlist and immutable local feedback previews."""

    def __init__(self, evidence_root: Path, storage_root: Path, source_paths: Sequence[str]):
        self.evidence_root = Path(evidence_root).absolute()
        self.storage_root = Path(storage_root).absolute()
        if ".." in self.evidence_root.parts or ".." in self.storage_root.parts:
            raise ValueError("feedback roots must be normalized paths")
        self._root_directories = _directories(self.evidence_root)
        self._storage_directories = _directories(self.storage_root, missing=True)
        if self.evidence_root.is_relative_to(self.storage_root):
            raise ValueError("feedback storage cannot contain the evidence root")
        if not isinstance(source_paths, list | tuple) or len(source_paths) > MAX_SOURCES:
            raise ValueError("feedback source inventory exceeds its limit")
        self._sources: dict[str, str] = {}
        self._kinds: dict[str, str] = {}
        seen = set()
        for candidate in source_paths:
            relative = _relative(candidate)
            key = os.path.normcase(str(self.evidence_root / relative))
            if key in seen:
                raise ValueError("duplicate feedback source path")
            seen.add(key)
            if (self.evidence_root / relative).is_relative_to(self.storage_root):
                raise ValueError("feedback output cannot become its own source")
            kind = _KINDS.get(PurePosixPath(relative).suffix.lower())
            if kind is None:
                raise ValueError("unsupported feedback source format")
            identity = _sha(b"maple-feedback-source-v1\0" + relative.encode("utf-8"))
            self._sources[identity] = relative
            self._kinds[identity] = kind

    def _storage(self, *, create: bool = False) -> None:
        fingerprints = _directories(self.storage_root, missing=not create)
        if fingerprints[: len(self._storage_directories)] != self._storage_directories:
            raise FeedbackConflict("feedback storage root changed")

    def _prepare_storage(self, parent: Path) -> None:
        self._storage()
        _mkdir(parent)
        self._storage(create=True)

    def _capture(self, source_id: object, expected_sha256: object = None) -> _Source:
        identity = _digest(source_id)
        if identity not in self._sources:
            raise KeyError("unknown feedback source")
        if _directories(self.evidence_root) != self._root_directories:
            raise FeedbackConflict("feedback evidence root changed")
        kind = self._kinds[identity]
        raw = _read(
            self.evidence_root / self._sources[identity],
            MAX_FILE_BYTES if kind == "png" else MAX_TEXT_BYTES,
        )
        snapshot = _Source(identity, self._sources[identity], kind, raw)
        if expected_sha256 is not None and snapshot.sha256 != _digest(expected_sha256):
            raise FeedbackConflict("feedback source differs from the reviewed version")
        return snapshot

    def _information(self, source: _Source) -> dict[str, Any]:
        result = {
            "source_id": source.source_id,
            "source_path": source.path,
            "local_label": source.path,
            "kind": source.kind,
            "media_type": _MEDIA[source.kind],
            "sha256": source.sha256,
            "bytes": len(source.raw),
        }
        if source.kind == "png":
            with _png(source.raw) as image:
                result.update(width=image.width, height=image.height)
        return result

    def source_identity(self, source_id: str) -> dict[str, Any]:
        return self._information(self._capture(source_id))

    def inventory(self) -> dict[str, Any]:
        sources = []
        total = 0
        for identity in sorted(self._sources, key=self._sources.__getitem__):
            source = self._capture(identity)
            total += len(source.raw)
            if total > MAX_TOTAL_BYTES:
                raise ValueError("feedback source inventory exceeds total byte limit")
            sources.append(self._information(source))
        return {
            "sources": sources,
            "scope": _SCOPE,
            "limits": {
                "sources": MAX_SOURCES,
                "selected_sources": MAX_SELECTED,
                "file_bytes": MAX_FILE_BYTES,
                "total_bytes": MAX_TOTAL_BYTES,
                "text_bytes": MAX_TEXT_BYTES,
                "image_pixels": MAX_IMAGE_PIXELS,
                "total_image_pixels": MAX_TOTAL_IMAGE_PIXELS,
            },
            "text_default": "no_lines_or_fields_selected",
            "privacy_review_required": True,
            "automatic_secret_detection_complete": False,
            "external_upload": False,
            "ready_for_user_acceptance": False,
        }

    def read_source(self, source_id: str, expected_sha256: str) -> tuple[bytes, str]:
        """Local PNG review only; text uses bounded fields with protected values hidden."""
        source = self._capture(source_id, expected_sha256)
        if source.kind != "png":
            raise ValueError("use source_detail to review text fields")
        with _png(source.raw) as image:
            output = io.BytesIO()
            image.save(output, format="PNG")
        data = output.getvalue()
        if len(data) > MAX_FILE_BYTES:
            raise ValueError("feedback PNG review exceeds output byte limit")
        return data, _MEDIA["png"]

    def source_detail(self, source_id: str, expected_sha256: str) -> dict[str, Any]:
        source = self._capture(source_id, expected_sha256)
        result = self._information(source)
        if source.kind == "text":
            result["lines"] = [
                {
                    "line": index,
                    "text": "[受保护内容]" if _SECRET_LINE.search(line) else line,
                    "selectable": _SECRET_LINE.search(line) is None,
                    "reason": "credential_line" if _SECRET_LINE.search(line) else None,
                }
                for index, line in enumerate(_lines(source.raw), 1)
            ]
        elif source.kind in {"json", "jsonl"}:
            fields = []
            for line, value in _json_rows(source.raw, source.kind):
                fields.extend(_fields(value, line))
                if len(fields) > MAX_FIELDS:
                    raise ValueError("feedback JSON exceeds field count limit")
            result["fields"] = fields
        return result

    def _transform(
        self, source: _Source, selection: dict[str, Any]
    ) -> tuple[bytes, dict[str, Any], dict[str, int]]:
        for key in ("rectangles", "line_numbers", "json_fields", "redact_literals"):
            if key in selection and not isinstance(selection[key], list):
                raise ValueError("feedback transform selections must be arrays")
        rectangles = selection.get("rectangles", [])
        line_numbers = selection.get("line_numbers", [])
        json_fields = selection.get("json_fields", [])
        literals = _redactions(selection.get("redact_literals", []))
        if source.kind == "png":
            if line_numbers or json_fields or literals:
                raise ValueError("text selections do not apply to PNG files")
            with _png(source.raw) as image:
                masks = _rectangles(rectangles, image.width, image.height)
                painter = ImageDraw.Draw(image)
                for mask in masks:
                    x, y, width, height = (mask[key] for key in ("x", "y", "width", "height"))
                    painter.rectangle((x, y, x + width - 1, y + height - 1), fill=(0, 0, 0))
                output = io.BytesIO()
                image.save(output, format="PNG")
                dimensions = {"width": image.width, "height": image.height}
            return (
                output.getvalue(),
                {
                    "kind": "fresh_rgb_png_with_opaque_masks",
                    "rectangles": masks,
                    "metadata_removed": True,
                    "original_included": False,
                },
                dimensions,
            )
        if rectangles:
            raise ValueError("PNG rectangles do not apply to text files")
        if source.kind == "text":
            if (
                json_fields
                or not isinstance(line_numbers, list)
                or not 1 <= len(line_numbers) <= 512
            ):
                raise ValueError("select individual text lines explicitly")
            lines = _lines(source.raw)
            for number in line_numbers:
                _integer(number, 1, len(lines), "selected text line")
            if len(set(line_numbers)) != len(line_numbers):
                raise ValueError("duplicate text line selection")
            projected_lines = []
            for number in sorted(line_numbers):
                value = lines[number - 1]
                if _SECRET_LINE.search(value):
                    raise ValueError("credential-bearing text lines cannot be included")
                projected_lines.append(f"[{number}] " + _redact(value, literals))
            raw = ("\n".join(projected_lines) + "\n").encode("utf-8")
            return (
                raw,
                {
                    "kind": "selected_text_lines",
                    "source_lines": sorted(line_numbers),
                    "omitted_lines": len(lines) - len(line_numbers),
                    "literal_redaction_count": len(literals),
                    "original_included": False,
                },
                {},
            )
        if (
            line_numbers
            or not isinstance(json_fields, list)
            or not 1 <= len(json_fields) <= MAX_SELECTED_FIELDS
        ):
            raise ValueError("select individual JSON scalar fields explicitly")
        rows = dict(_json_rows(source.raw, source.kind))
        field_count = 0
        for line, value in rows.items():
            field_count += len(_fields(value, line))
            if field_count > MAX_FIELDS:
                raise ValueError("feedback JSON exceeds field count limit")
        selected: dict[int, list[dict[str, Any]]] = {}
        seen = set()
        for index, field in enumerate(json_fields, 1):
            item = _object(field, "JSON selection", {"line", "pointer"})
            line = _integer(item["line"], 1, MAX_TEXT_LINES, "JSON source line")
            parts = _parts(item["pointer"])
            if line not in rows or (line, item["pointer"]) in seen:
                raise ValueError("missing or duplicate JSON field selection")
            seen.add((line, item["pointer"]))
            value = _leaf(rows[line], parts)
            if _private(parts) or (isinstance(value, str) and _SECRET_LINE.search(value)):
                raise ValueError("credential or private JSON fields cannot be included")
            if isinstance(value, str):
                value = _redact(value, literals)
            label = parts[-1] if parts and parts[-1] in _SAFE_LABELS else "selected_field"
            selected.setdefault(line, []).append(
                {"field_id": f"field-{index:04d}", "label": label, "value": value}
            )
        projected = [{"source_line": line, "fields": selected[line]} for line in sorted(selected)]
        if source.kind == "json":
            raw = _encoded(projected[0], MAX_TEXT_BYTES, "selected JSON")
        else:
            raw = b"".join(_encoded(row, MAX_TEXT_BYTES, "selected JSON line") for row in projected)
        return (
            raw,
            {
                "kind": "selected_json_scalar_fields",
                "selected_field_count": len(json_fields),
                "source_lines": sorted(selected),
                "original_keys_and_structure_included": False,
                "literal_redaction_count": len(literals),
                "original_included": False,
            },
            {},
        )

    def preview(
        self, selections: Sequence[dict[str, Any]], *, context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if not isinstance(selections, list | tuple) or not 1 <= len(selections) <= MAX_SELECTED:
            raise ValueError("select a bounded nonempty set of feedback sources")
        _encoded(selections, MAX_SELECTION_BYTES, "feedback selection")
        frozen_context = _context(context)
        captured = []
        outputs: dict[str, bytes] = {}
        files = []
        selected_ids = set()
        input_bytes = output_bytes = pixels = 0
        for index, row in enumerate(selections, 1):
            selection = _object(row, "feedback selection")
            if (
                not {"source_id", "expected_sha256"} <= set(selection)
                or set(selection) - _SELECTION_KEYS
            ):
                raise ValueError("invalid feedback selection fields")
            source = self._capture(selection["source_id"], selection["expected_sha256"])
            if source.source_id in selected_ids:
                raise ValueError("duplicate feedback source selection")
            selected_ids.add(source.source_id)
            captured.append(source)
            input_bytes += len(source.raw)
            if input_bytes > MAX_TOTAL_BYTES:
                raise ValueError("feedback selection exceeds total input byte limit")
            raw, transform, dimensions = self._transform(source, selection)
            pixels += dimensions.get("width", 0) * dimensions.get("height", 0)
            output_bytes += len(raw)
            if (
                pixels > MAX_TOTAL_IMAGE_PIXELS
                or len(raw) > MAX_FILE_BYTES
                or output_bytes > MAX_TOTAL_BYTES
            ):
                raise ValueError("feedback selection exceeds output/image limits")
            file_id = f"file-{index:04d}"
            filename = file_id + _EXTENSIONS[source.kind]
            outputs[filename] = raw
            files.append(
                {
                    "file_id": file_id,
                    "archive_path": "evidence/" + filename,
                    "media_type": _MEDIA[source.kind],
                    "bytes": len(raw),
                    "sha256": _sha(raw),
                    "source_id": source.source_id,
                    "source_sha256": source.sha256,
                    "source_bytes": len(source.raw),
                    "kind": source.kind,
                    "transform": transform,
                    **dimensions,
                }
            )
        _context_sources(frozen_context, files)
        identity = uuid4().hex
        manifest = {
            "schema_version": 1,
            "kind": "local_saved_evidence_feedback",
            "preview_id": identity,
            "scope": _SCOPE,
            "context_scope": "selected_saved_evidence_only"
            if frozen_context is None
            else frozen_context["context_scope"],
            "context": frozen_context,
            "files": files,
            "excluded_source_count": len(self._sources) - len(files),
            "original_files_included": False,
            "source_paths_included": False,
            "automatic_secret_detection_complete": False,
            "privacy_review_required": True,
            "model_calls": 0,
            "replay_calls": 0,
            "external_upload": False,
            "ready_for_user_acceptance": False,
        }
        manifest_raw = _encoded(manifest, MAX_MANIFEST_BYTES, "feedback manifest")
        if output_bytes + len(manifest_raw) > MAX_TOTAL_BYTES:
            raise ValueError("feedback preview exceeds total output byte limit")
        for source in captured:
            self._capture(source.source_id, source.sha256)
        parent = self.storage_root / "previews"
        self._prepare_storage(parent)
        existing = [path for path in parent.iterdir() if path.name and _ID.fullmatch(path.name)]
        if len(existing) >= MAX_PREVIEWS:
            raise ValueError("feedback preview storage is full")
        destination = parent / identity
        destination.mkdir()
        destination_identity = _directories(destination)
        # No failure cleanup follows mutable paths. Partial outputs have no
        # valid receipt and cannot be served; local originals are never touched.
        for name, raw in outputs.items():
            _publish(
                destination / name,
                raw,
                MAX_FILE_BYTES,
                "feedback preview asset",
                destination_identity,
            )
        _publish(
            destination / "manifest.json",
            manifest_raw,
            MAX_MANIFEST_BYTES,
            "feedback preview manifest",
            destination_identity,
        )
        for source in captured:
            self._capture(source.source_id, source.sha256)
        receipt = {
            "schema_version": 1,
            "preview_id": identity,
            "preview_sha256": _sha(manifest_raw),
        }
        _publish(
            destination / "receipt.json",
            _encoded(receipt, MAX_MANIFEST_BYTES, "preview receipt"),
            MAX_MANIFEST_BYTES,
            "feedback preview receipt",
            destination_identity,
        )
        return self.get_preview(identity)

    def _load(self, preview_id: str) -> tuple[dict[str, Any], bytes, dict[str, bytes]]:
        self._storage()
        identity = _identity(preview_id)
        directory = self.storage_root / "previews" / identity
        _directories(directory)
        try:
            receipt = _object(
                strict_json(_read(directory / "receipt.json", MAX_MANIFEST_BYTES).decode("utf-8")),
                "feedback receipt",
                {"schema_version", "preview_id", "preview_sha256"},
            )
            raw = _read(directory / "manifest.json", MAX_MANIFEST_BYTES)
        except (UnicodeError, RecursionError) as exc:
            raise FeedbackConflict("feedback preview is unreadable") from exc
        if (
            type(receipt["schema_version"]) is not int
            or receipt["schema_version"] != 1
            or receipt["preview_id"] != identity
            or _digest(receipt["preview_sha256"]) != _sha(raw)
        ):
            raise FeedbackConflict("feedback preview manifest changed")
        manifest = _manifest(raw, identity)
        entries = manifest["files"]
        assets = {}
        sources = set()
        total = len(raw)
        source_total = pixels = 0
        for index, value in enumerate(entries, 1):
            entry, filename = _entry(value, index)
            kind = entry["kind"]
            source_id = _digest(entry["source_id"])
            if source_id in sources:
                raise FeedbackConflict("duplicate feedback preview source")
            sources.add(source_id)
            source = self._capture(source_id, entry["source_sha256"])
            source_size = _integer(entry["source_bytes"], 0, MAX_FILE_BYTES, "source bytes")
            if source.kind != kind or len(source.raw) != source_size:
                raise FeedbackConflict("feedback preview source metadata changed")
            source_total += source_size
            if source_total > MAX_TOTAL_BYTES:
                raise FeedbackConflict("feedback preview source byte limit exceeded")
            content = _read(directory / filename, MAX_FILE_BYTES)
            if len(content) != _integer(
                entry["bytes"], 0, MAX_FILE_BYTES, "feedback output bytes"
            ) or _sha(content) != _digest(entry["sha256"]):
                raise FeedbackConflict("feedback preview asset changed")
            pixels += _validate_derived(entry, content)
            if pixels > MAX_TOTAL_IMAGE_PIXELS:
                raise FeedbackConflict("feedback preview pixel limit exceeded")
            total += len(content)
            if total > MAX_TOTAL_BYTES:
                raise FeedbackConflict("feedback preview exceeds total byte limit")
            assets[filename] = content
        expected = {*assets, "manifest.json", "receipt.json"}
        if {path.name for path in directory.iterdir()} != expected:
            raise FeedbackConflict("feedback preview has unexpected or missing files")
        return manifest, raw, assets

    def get_preview(self, preview_id: str) -> dict[str, Any]:
        manifest, raw, _ = self._load(preview_id)
        return {
            "preview_id": manifest["preview_id"],
            "preview_sha256": _sha(raw),
            "files": manifest["files"],
            "manifest": manifest,
            "context": manifest["context"],
            "scope": _SCOPE,
            "review_required": True,
            "external_upload": False,
            "ready_for_user_acceptance": False,
        }

    def read_preview_asset(self, preview_id: str, file_id: str) -> tuple[bytes, str]:
        manifest, _, assets = self._load(preview_id)
        for entry in manifest["files"]:
            if entry["file_id"] == file_id:
                return assets[PurePosixPath(entry["archive_path"]).name], entry["media_type"]
        raise KeyError("unknown feedback preview file")

    def export(
        self, preview_id: str, expected_preview_sha256: str, confirmed: bool
    ) -> dict[str, Any]:
        if type(confirmed) is not bool or confirmed is not True:
            raise ValueError("explicit review confirmation is required")
        manifest, raw, assets = self._load(preview_id)
        if _sha(raw) != _digest(expected_preview_sha256):
            raise FeedbackConflict("feedback preview differs from the confirmed version")
        output = io.BytesIO()
        with zipfile.ZipFile(
            output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as bundle:
            for name, content in [
                ("manifest.json", raw),
                *[
                    (entry["archive_path"], assets[PurePosixPath(entry["archive_path"]).name])
                    for entry in manifest["files"]
                ],
            ]:
                info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                bundle.writestr(info, content)
        data = output.getvalue()
        if len(data) > MAX_TOTAL_BYTES:
            raise ValueError("feedback ZIP exceeds byte limit")
        _, current_raw, current_assets = self._load(preview_id)
        if current_raw != raw or current_assets != assets:
            raise FeedbackConflict("feedback preview changed during export")
        parent = self.storage_root / "exports"
        self._prepare_storage(parent)
        parent_identity = _directories(parent)
        path = parent / (preview_id + ".zip")
        receipt_path = parent / (preview_id + ".json")
        if receipt_path.exists() or receipt_path.is_symlink():
            raise FeedbackConflict("feedback export already exists")
        receipt = {
            "export_id": preview_id,
            "preview_id": preview_id,
            "sha256": _sha(data),
            "bytes": len(data),
            "manifest_sha256": _sha(raw),
            "scope": _SCOPE,
            "external_upload": False,
            "ready_for_user_acceptance": False,
        }
        try:
            _publish(path, data, MAX_TOTAL_BYTES, "feedback ZIP", parent_identity)
        except FileExistsError as exc:
            raise FeedbackConflict("feedback export already exists") from exc
        # The receipt is the publication marker. A failed write leaves an
        # inaccessible uncommitted ZIP; never unlink a possibly replaced file.
        _, final_raw, final_assets = self._load(preview_id)
        if final_raw != raw or final_assets != assets:
            raise FeedbackConflict("feedback preview changed during export publication")
        _publish(
            receipt_path,
            _encoded(receipt, MAX_MANIFEST_BYTES, "feedback export receipt"),
            MAX_MANIFEST_BYTES,
            "feedback export receipt",
            parent_identity,
        )
        return receipt

    def read_export(self, export_id: str) -> tuple[bytes, str]:
        """Return the verified captured bytes; later source drift cannot alter them."""
        self._storage()
        identity = _identity(export_id)
        parent = self.storage_root / "exports"
        receipt = _object(
            strict_json(_read(parent / (identity + ".json"), MAX_MANIFEST_BYTES).decode("utf-8")),
            "feedback export receipt",
            {
                "export_id",
                "preview_id",
                "sha256",
                "bytes",
                "manifest_sha256",
                "scope",
                "external_upload",
                "ready_for_user_acceptance",
            },
        )
        path = parent / (identity + ".zip")
        data = _read(path, MAX_TOTAL_BYTES)
        if (
            receipt["export_id"] != identity
            or receipt["preview_id"] != identity
            or receipt["scope"] != _SCOPE
            or receipt["external_upload"] is not False
            or receipt["ready_for_user_acceptance"] is not False
            or _integer(receipt["bytes"], 0, MAX_TOTAL_BYTES, "export bytes") != len(data)
            or _digest(receipt["sha256"]) != _sha(data)
        ):
            raise FeedbackConflict("saved feedback export changed")
        manifest_sha = _digest(receipt["manifest_sha256"])
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as bundle:
                if bundle.comment or any(item.extra or item.comment for item in bundle.infolist()):
                    raise FeedbackConflict("saved feedback ZIP contains unexpected metadata")
                if bundle.getinfo("manifest.json").file_size > MAX_MANIFEST_BYTES:
                    raise FeedbackConflict("saved feedback export manifest exceeds limits")
                with bundle.open("manifest.json") as source:
                    manifest_bytes = source.read(MAX_MANIFEST_BYTES + 1)
                if len(manifest_bytes) > MAX_MANIFEST_BYTES or _sha(manifest_bytes) != manifest_sha:
                    raise FeedbackConflict("saved feedback export manifest changed")
                manifest = _manifest(manifest_bytes, identity)
                entries = [
                    _entry(value, index)[0] for index, value in enumerate(manifest["files"], 1)
                ]
                expected = ["manifest.json", *(entry["archive_path"] for entry in entries)]
                if bundle.namelist() != expected:
                    raise FeedbackConflict("saved feedback ZIP file inventory changed")
                total = len(manifest_bytes)
                source_total = pixels = 0
                sources = set()
                for entry in entries:
                    if entry["source_id"] in sources:
                        raise FeedbackConflict("saved feedback ZIP repeats a source")
                    sources.add(entry["source_id"])
                    source_total += entry["source_bytes"]
                    name = entry["archive_path"]
                    if bundle.getinfo(name).file_size != entry["bytes"]:
                        raise FeedbackConflict("saved feedback ZIP asset size changed")
                    with bundle.open(name) as asset:
                        content = asset.read(MAX_FILE_BYTES + 1)
                    if len(content) != entry["bytes"] or _sha(content) != entry["sha256"]:
                        raise FeedbackConflict("saved feedback ZIP asset changed")
                    total += len(content)
                    pixels += _validate_derived(entry, content)
                    if (
                        total > MAX_TOTAL_BYTES
                        or source_total > MAX_TOTAL_BYTES
                        or pixels > MAX_TOTAL_IMAGE_PIXELS
                    ):
                        raise FeedbackConflict("saved feedback ZIP exceeds resource limits")
                # No self-extracting prefix or appended bytes/comments are part
                # of this format. The empty-comment end record is exactly 22 bytes.
                if not data.startswith(b"PK\x03\x04") or data[-22:-18] != b"PK\x05\x06":
                    raise FeedbackConflict("saved feedback ZIP contains extra framing bytes")
        except (OSError, KeyError, UnicodeError, RecursionError, zipfile.BadZipFile) as exc:
            raise FeedbackConflict("saved feedback export is unreadable") from exc
        return data, "application/zip"

    def export_path(self, export_id: str) -> Path:
        """A local convenience only; HTTP callers must serve read_export's bytes."""
        self.read_export(export_id)
        return self.storage_root / "exports" / (_identity(export_id) + ".zip")
