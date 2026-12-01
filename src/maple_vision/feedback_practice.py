"""Fixed, public, self-authored material for the UA12 feedback exercise.

This reader only decodes the packaged example's existing bytes.  Its illustrated
events are not observations of this computer, a task run, or user acceptance.
No source path, release identity, or arbitrary resource can be supplied by a caller.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from copy import deepcopy
from dataclasses import dataclass
from importlib.resources import files
from typing import Any

from .catalog import canonical_json, strict_json

EXAMPLE_ID = "target-wait-v1"
PRACTICE_SCOPE = "self_authored_feedback_practice"
_RESOURCE_SHA256 = "515ad80c233a77ef45a8f981ea28bfb1014ca75f9ccae629ec7ce8a98189ee70"
_FALSE_FLAGS = (
    "is_execution_attempt",
    "real_client_result",
    "claims_action_success",
    "ready_for_user_acceptance",
)
_OPERATIONS = (
    "simulator_runs",
    "model_calls",
    "observation_runs",
    "video_decodes",
    "replays",
    "game_inputs",
)
_ASSET_FIELDS = {
    "asset_id",
    "file",
    "kind",
    "media_type",
    "label",
    "sha256",
    "bytes",
    "frame_sequence",
    "event_ids",
    "width",
    "height",
}
_ASSET_LAYOUT = (
    ("start-frame", "frame-000.png", "png", 0, ("scene-start",)),
    ("wait-frame", "frame-001.png", "png", 1, ("target-wait",)),
    ("events", "events.json", "json", None, ("scene-start", "target-wait")),
    ("diagnostic", "diagnostic.json", "json", None, ("scene-start", "target-wait")),
)
_EVENT_LAYOUT = (
    ("scene-start", "start-frame", "0", "example_start"),
    ("target-wait", "wait-frame", "1000", "example_target_wait"),
)


class FeedbackPracticeConflict(ValueError):
    """Packaged practice bytes or their fixed identity no longer match."""


@dataclass(frozen=True)
class CapturedFeedbackPractice:
    metadata: dict[str, Any]
    files: dict[str, bytes]


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _object(value: object, fields: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("invalid feedback practice " + label)
    return value


def _text(value: object, maximum: int, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > maximum
        or any(ord(character) < 32 for character in value)
    ):
        raise ValueError("invalid feedback practice " + label)
    return value


def _boundaries() -> dict[str, Any]:
    return {
        **{name: False for name in _FALSE_FLAGS},
        "attempt_denominator_contribution": 0,
        "operations_performed": {name: 0 for name in _OPERATIONS},
    }


def _resource_bytes() -> bytes:
    # Function-local dependency avoids a cycle with future feedback context code.
    from . import feedback_bundle

    resource = files("maple_vision").joinpath(
        "resources", "feedback-practice", "target-wait-v1.json"
    )
    with resource.open("rb") as stream:
        raw = stream.read(feedback_bundle.MAX_MANIFEST_BYTES + 1)
    if (
        not isinstance(raw, bytes)
        or len(raw) > feedback_bundle.MAX_MANIFEST_BYTES
        or _sha(raw) != _RESOURCE_SHA256
    ):
        raise FeedbackPracticeConflict("packaged feedback practice bytes differ from this version")
    return raw


def _events(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) != len(_EVENT_LAYOUT):
        raise ValueError("invalid feedback practice event inventory")
    result = []
    for sequence, (entry, expected) in enumerate(zip(value, _EVENT_LAYOUT, strict=True)):
        event = _object(
            entry,
            {"event_id", "sequence", "illustrated_time_ms", "frame_asset_id", "code", "label"},
            "event",
        )
        identity, frame_id, milliseconds, code = expected
        if (
            type(event["sequence"]) is not int
            or event["sequence"] != sequence
            or event["event_id"] != identity
            or event["frame_asset_id"] != frame_id
            or event["illustrated_time_ms"] != milliseconds
            or event["code"] != code
        ):
            raise ValueError("feedback practice event/frame correspondence changed")
        _text(event["label"], 200, "event label")
        result.append(deepcopy(event))
    return result


def _capture(raw: bytes) -> CapturedFeedbackPractice:
    from . import feedback_bundle

    boundary = _boundaries()
    manifest = _object(
        strict_json(raw.decode("utf-8")),
        {
            "schema_version",
            "kind",
            "example_id",
            "title",
            "description",
            "scope",
            "license",
            "assets",
            "events",
            *boundary,
        },
        "manifest",
    )
    if (
        type(manifest["schema_version"]) is not int
        or manifest["schema_version"] != 1
        or manifest["kind"] != "feedback_practice_package"
        or manifest["example_id"] != EXAMPLE_ID
        or manifest["scope"] != PRACTICE_SCOPE
        or manifest["license"] != "CC0-1.0"
        or canonical_json({name: manifest[name] for name in boundary}) != canonical_json(boundary)
    ):
        raise ValueError("feedback practice source identity or scope changed")
    _text(manifest["title"], 200, "title")
    _text(manifest["description"], 2000, "description")
    events = _events(manifest["events"])
    inventory = manifest["assets"]
    if (
        not isinstance(inventory, list)
        or len(inventory) != len(_ASSET_LAYOUT)
        or len(inventory) > min(feedback_bundle.MAX_SOURCES, feedback_bundle.MAX_SELECTED)
    ):
        raise ValueError("feedback practice asset inventory exceeds its contract")
    assets = []
    captured: dict[str, bytes] = {}
    total_bytes = total_pixels = 0
    for entry, expected in zip(inventory, _ASSET_LAYOUT, strict=True):
        asset = _object(entry, _ASSET_FIELDS | {"data_base64"}, "asset")
        identity, filename, kind, sequence, event_ids = expected
        if (
            asset["asset_id"] != identity
            or asset["file"] != filename
            or asset["kind"] != kind
            or asset["media_type"] != ("image/png" if kind == "png" else "application/json")
            or canonical_json(asset["frame_sequence"]) != canonical_json(sequence)
            or canonical_json(asset["event_ids"]) != canonical_json(list(event_ids))
        ):
            raise ValueError("feedback practice asset/event correspondence changed")
        _text(asset["label"], 200, "asset label")
        limit = min(
            feedback_bundle.MAX_FILE_BYTES,
            feedback_bundle.MAX_FILE_BYTES if kind == "png" else feedback_bundle.MAX_TEXT_BYTES,
        )
        encoded = asset["data_base64"]
        if (
            not isinstance(encoded, str)
            or len(encoded) > 4 * ((limit + 2) // 3)
            or type(asset["bytes"]) is not int
            or not 0 < asset["bytes"] <= limit
        ):
            raise ValueError("feedback practice asset exceeds its byte limit")
        contents = base64.b64decode(encoded, validate=True)
        if (
            base64.b64encode(contents).decode("ascii") != encoded
            or len(contents) != asset["bytes"]
            or _sha(contents) != asset["sha256"]
            or len(contents) > limit
        ):
            raise ValueError("feedback practice asset bytes differ from its manifest")
        total_bytes += len(contents)
        if total_bytes > feedback_bundle.MAX_TOTAL_BYTES:
            raise ValueError("feedback practice assets exceed the total byte limit")
        if kind == "png":
            with feedback_bundle._png(contents) as image:
                if (
                    type(asset["width"]) is not int
                    or type(asset["height"]) is not int
                    or (asset["width"], asset["height"]) != image.size
                ):
                    raise ValueError("feedback practice image dimensions differ from its manifest")
                total_pixels += image.width * image.height
            if total_pixels > feedback_bundle.MAX_TOTAL_IMAGE_PIXELS:
                raise ValueError("feedback practice images exceed the total pixel limit")
        else:
            if asset["width"] is not None or asset["height"] is not None:
                raise ValueError("feedback practice JSON cannot claim image dimensions")
            # Use the exact feedback JSON field/depth limits before offering the example.
            value = feedback_bundle._json(contents)
            feedback_bundle._fields(value, 1)
            if not isinstance(value, dict) or (
                type(value.get("schema_version")) is not int
                or value["schema_version"] != 1
                or value.get("scope") != PRACTICE_SCOPE
                or value.get("is_execution_attempt") is not False
                or value.get("real_client_result") is not False
            ):
                raise ValueError("feedback practice document scope changed")
            if identity == "events":
                if value.get("kind") != "feedback_practice_events" or canonical_json(
                    value.get("events")
                ) != canonical_json(events):
                    raise ValueError("feedback practice document event mapping changed")
            elif (
                value.get("kind") != "feedback_practice_diagnostic"
                or canonical_json(value.get("event_ids")) != canonical_json(list(event_ids))
                or value.get("not_observed_on_this_computer") is not True
                or value.get("ready_for_user_acceptance") is not False
            ):
                raise ValueError("feedback practice diagnostic identity changed")
        captured[filename] = contents
        assets.append({name: deepcopy(asset[name]) for name in sorted(_ASSET_FIELDS)})
    metadata = {
        "schema_version": 1,
        "kind": "feedback_practice_capture",
        "example_id": EXAMPLE_ID,
        "title": manifest["title"],
        "description": manifest["description"],
        "scope": PRACTICE_SCOPE,
        "source_manifest_sha256": _sha(raw),
        "source_manifest_bytes": len(raw),
        "assets": assets,
        "events": events,
        "total_file_bytes": total_bytes,
        "total_image_pixels": total_pixels,
        **boundary,
    }
    metadata["capture_sha256"] = _sha(canonical_json(metadata).encode("utf-8"))
    if len(canonical_json(metadata).encode("utf-8")) > feedback_bundle.MAX_MANIFEST_BYTES:
        raise ValueError("feedback practice metadata exceeds its byte limit")
    return CapturedFeedbackPractice(metadata, captured)


def capture_feedback_practice(example_id: str) -> CapturedFeedbackPractice:
    """Capture the one packaged example; never accept a path or execute its illustration."""
    if not isinstance(example_id, str) or example_id != EXAMPLE_ID:
        raise ValueError("unknown packaged feedback practice example")
    try:
        return _capture(_resource_bytes())
    except (OSError, UnicodeError, ValueError, RecursionError, binascii.Error) as exc:
        raise FeedbackPracticeConflict(
            "packaged feedback practice is invalid or unavailable"
        ) from exc


def validate_feedback_practice_metadata(value: object) -> dict[str, Any]:
    """Bind a detached saved receipt to this fixed package, not just its own recomputed hash."""
    from . import feedback_bundle

    try:
        raw = canonical_json(value).encode("utf-8")
        if len(raw) > feedback_bundle.MAX_MANIFEST_BYTES:
            raise ValueError("feedback practice metadata exceeds its byte limit")
        expected = capture_feedback_practice(EXAMPLE_ID).metadata
        if canonical_json(expected).encode("utf-8") != raw:
            raise ValueError("saved feedback practice metadata differs from this example")
        result: dict[str, Any] = strict_json(raw.decode("utf-8"))
        return result
    except (UnicodeError, ValueError, TypeError, RecursionError) as exc:
        raise FeedbackPracticeConflict("saved feedback practice metadata changed") from exc


def feedback_practice_catalog() -> dict[str, Any]:
    """Describe the verified public example without creating any local session or result."""
    metadata = capture_feedback_practice(EXAMPLE_ID).metadata
    example = {
        key: metadata[key]
        for key in (
            "example_id",
            "title",
            "description",
            "scope",
            "source_manifest_sha256",
            "source_manifest_bytes",
            "is_execution_attempt",
            "real_client_result",
            "ready_for_user_acceptance",
        )
    }
    example.update(
        asset_count=len(metadata["assets"]),
        event_count=len(metadata["events"]),
        assets=[
            {key: asset[key] for key in ("asset_id", "kind", "label")}
            for asset in metadata["assets"]
        ],
        events=[
            {key: event[key] for key in ("event_id", "label", "frame_asset_id")}
            for event in metadata["events"]
        ],
    )
    return {
        "schema_version": 1,
        "kind": "feedback_practice_catalog",
        "examples": [example],
        "ready_for_user_acceptance": False,
    }
