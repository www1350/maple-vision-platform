"""Privacy-bounded feedback projections of an already sealed owned window run.

Only the public review and exact PNG bytes leave this module. It neither owns
a producer nor creates an execution or acceptance record. Capture timestamps
remain canonical decimal text, including values beyond JavaScript precision.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from .catalog import canonical_json, strict_json

SCOPE = "project_owned_native_desktop_visual_loop"
CONTEXT_SCOPE = "owned_desktop_feedback_only"
MAX_SELECTED = 16
MAX_FRAMES = 60
MAX_METADATA_BYTES = 64 * 1024
MAX_REVIEW_BYTES = 512 * 1024
MAX_CLOCK = 2**63 - 1
_ID = re.compile(r"[0-9a-f]{32}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_DECIMAL = re.compile(r"(?:0|[1-9][0-9]{0,18})\Z")
_REASON = re.compile(r"[A-Za-z][A-Za-z0-9_:-]{0,239}\Z")
_EFFECTS = {"SUCCESS", "LIKELY_SUCCESS", "UNKNOWN", "FAILED", "TIMEOUT"}
_COUNTS = {"move": 40, "cast": 1, "frames": 60, "unconfirmed": 41, "capture_attempts": 60}
_SUMMARY_KEYS = {
    "id",
    "run_id",
    "scope",
    "manifest_sha256",
    "review_sha256",
    "projection_sha256",
    "result_status",
    "counts",
    "cast_effect_statuses",
}
_ASSET_KEYS = {
    "file",
    "kind",
    "sha256",
    "bytes",
    "frame_sequence",
    "capture_started_ns",
    "captured_monotonic_ns",
    "width",
    "height",
}
_SELECTED_KEYS = {
    "source_id",
    "kind",
    "frame_sequence",
    "capture_started_ns",
    "captured_monotonic_ns",
}


@dataclass(frozen=True)
class CapturedOwnedDesktopFeedback:
    metadata: dict[str, Any]
    files: dict[str, bytes]


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _encoded(value: object) -> bytes:
    return canonical_json(value).encode("utf-8")


def _object(value: object, keys: set[str], label: str) -> dict[str, Any]:
    if type(value) is not dict or set(value) != keys:
        raise ValueError("invalid owned desktop feedback " + label)
    return value


def _integer(value: object, low: int, high: int, label: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError("invalid owned desktop feedback " + label)
    return value


def _identity(value: object) -> str:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("invalid owned desktop feedback identity")
    return value


def _digest(value: object) -> str:
    if type(value) is not str or _HASH.fullmatch(value) is None:
        raise ValueError("invalid owned desktop feedback digest")
    return value


def _clock(value: object) -> int:
    if type(value) is not str or _DECIMAL.fullmatch(value) is None:
        raise ValueError("owned desktop feedback clock must be canonical decimal text")
    return _integer(int(value), 0, MAX_CLOCK, "clock")


def _counts(value: object) -> dict[str, Any]:
    item = _object(value, set(_COUNTS), "counts")
    for key, limit in _COUNTS.items():
        _integer(item[key], 0, limit, key)
    if item["frames"] > item["capture_attempts"]:
        raise ValueError("owned desktop feedback invents captured frames")
    return item


def _cast_effects(value: object) -> None:
    # The current producer deliberately cannot establish visible cast damage.
    if type(value) is not list or len(value) > 1 or any(item != "UNKNOWN" for item in value):
        raise ValueError("owned desktop feedback must retain unknown cast effects")


def _summary(item: dict[str, Any]) -> None:
    _identity(item["id"])
    _identity(item["run_id"])
    for key in ("manifest_sha256", "review_sha256", "projection_sha256"):
        _digest(item[key])
    if item["scope"] != SCOPE or item["result_status"] not in ("prefix_saved", "stopped", "failed"):
        raise ValueError("owned desktop feedback has an invalid producer or result scope")
    _counts(item["counts"])
    _cast_effects(item["cast_effect_statuses"])


def _reason(value: object) -> None:
    if value is not None and (
        type(value) is not str
        or _REASON.fullmatch(value) is None
        or re.search(r"[a-fA-F0-9]{32}", value) is not None
    ):
        raise ValueError("owned desktop feedback reason is not a public machine code")


def _review(value: object) -> dict[str, Any]:
    item = _object(
        value,
        {
            "schema_version",
            "id",
            "run_id",
            "scope",
            "result_status",
            "reason",
            "counts",
            "execution_prefix_verified",
            "cast_effect_statuses",
            "frames",
            "steps",
            "real_client_result",
            "ready_for_user_acceptance",
        },
        "public review",
    )
    _integer(item["schema_version"], 1, 1, "review schema")
    _identity(item["id"])
    _identity(item["run_id"])
    if (
        item["scope"] != SCOPE
        or item["result_status"] not in ("prefix_saved", "stopped", "failed")
        or type(item["execution_prefix_verified"]) is not bool
        or item["real_client_result"] is not False
        or item["ready_for_user_acceptance"] is not False
    ):
        raise ValueError("owned desktop public review scope changed")
    _reason(item["reason"])
    counts = _counts(item["counts"])
    _cast_effects(item["cast_effect_statuses"])
    frames = item["frames"]
    if type(frames) is not list or len(frames) != counts["frames"]:
        raise ValueError("owned desktop public frame inventory changed")
    previous = -1
    for sequence, value in enumerate(frames):
        frame = _object(
            value,
            {
                "sequence",
                "png_sha256",
                "width",
                "height",
                "capture_started_ns",
                "captured_monotonic_ns",
            },
            "public frame",
        )
        _integer(frame["sequence"], sequence, sequence, "frame sequence")
        _digest(frame["png_sha256"])
        _integer(frame["width"], 320, 320, "frame width")
        _integer(frame["height"], 192, 192, "frame height")
        started, finished = (
            _clock(frame["capture_started_ns"]),
            _clock(frame["captured_monotonic_ns"]),
        )
        if started < previous or finished < started:
            raise ValueError("owned desktop public frame clock changed")
        previous = finished
    steps = item["steps"]
    if type(steps) is not list or len(steps) > MAX_FRAMES:
        raise ValueError("owned desktop public steps exceed the fixed prefix")
    for sequence, value in enumerate(steps):
        step = _object(
            value,
            {
                "sequence",
                "action_kind",
                "direction",
                "skill",
                "disposition",
                "reason",
                "visual_effect_status",
                "before_frame",
                "after_frame",
            },
            "public step",
        )
        _integer(step["sequence"], sequence, sequence, "step sequence")
        if step["action_kind"] not in (None, "move", "cast"):
            raise ValueError("invalid owned desktop public action")
        if step["direction"] is not None:
            _integer(step["direction"], -1, 1, "action direction")
        if step["skill"] not in (None, "basic", "lucky_seven"):
            raise ValueError("invalid owned desktop public skill")
        if step["action_kind"] is None and (
            step["direction"] is not None or step["skill"] is not None
        ):
            raise ValueError("missing owned desktop action cannot invent parameters")
        if step["disposition"] not in ("applied", "rejected", "unconfirmed", "not_dispatched"):
            raise ValueError("invalid owned desktop public disposition")
        effect = step["visual_effect_status"]
        if effect is not None and (type(effect) is not str or effect not in _EFFECTS):
            raise ValueError("invalid owned desktop public visual effect")
        if step["action_kind"] == "cast" and effect not in (None, "UNKNOWN"):
            raise ValueError("owned desktop cast effect cannot be promoted")
        _reason(step["reason"])
        before = _integer(step["before_frame"], 0, len(frames) - 1, "before frame")
        if step["after_frame"] is not None:
            _integer(step["after_frame"], before + 1, len(frames) - 1, "after frame")
    return item


def validate_owned_desktop_feedback_metadata(value: object) -> dict[str, Any]:
    """Validate and detach the allowlisted receipt, including its typed digest."""
    item = _object(
        value,
        _SUMMARY_KEYS
        | {
            "schema_version",
            "kind",
            "assets",
            "real_client_result",
            "ready_for_user_acceptance",
            "attempt_denominator_contribution",
        },
        "projection metadata",
    )
    _integer(item["schema_version"], 1, 1, "projection schema")
    _summary(item)
    if (
        item["kind"] != "owned_desktop_feedback_projection"
        or item["real_client_result"] is not False
        or item["ready_for_user_acceptance"] is not False
    ):
        raise ValueError("owned desktop feedback projection scope changed")
    _integer(item["attempt_denominator_contribution"], 0, 0, "attempt contribution")
    assets = item["assets"]
    if type(assets) is not list or len(assets) != item["counts"]["frames"] + 1:
        raise ValueError("owned desktop feedback asset inventory changed")
    previous = -1
    for index, value in enumerate(assets):
        asset = _object(value, _ASSET_KEYS, "asset")
        _digest(asset["sha256"])
        _integer(asset["bytes"], 1, 16 * 1024 * 1024, "asset bytes")
        if index == 0:
            if (
                asset["file"] != "review.json"
                or asset["kind"] != "json"
                or asset["sha256"] != item["review_sha256"]
                or asset["bytes"] > MAX_REVIEW_BYTES
                or any(
                    asset[key] is not None
                    for key in (
                        "frame_sequence",
                        "capture_started_ns",
                        "captured_monotonic_ns",
                        "width",
                        "height",
                    )
                )
            ):
                raise ValueError("owned desktop feedback review asset changed")
        else:
            sequence = index - 1
            if asset["file"] != f"frame-{sequence:06d}.png" or asset["kind"] != "png":
                raise ValueError("owned desktop feedback PNG name or kind changed")
            _integer(asset["frame_sequence"], sequence, sequence, "asset sequence")
            _integer(asset["width"], 320, 320, "asset width")
            _integer(asset["height"], 192, 192, "asset height")
            start, finish = (
                _clock(asset["capture_started_ns"]),
                _clock(asset["captured_monotonic_ns"]),
            )
            if start < previous or finish < start:
                raise ValueError("owned desktop feedback asset clock changed")
            previous = finish
    if (
        _sha(_encoded({key: data for key, data in item.items() if key != "projection_sha256"}))
        != item["projection_sha256"]
    ):
        raise ValueError("owned desktop feedback projection digest changed")
    raw = _encoded(item)
    if len(raw) > MAX_METADATA_BYTES:
        raise ValueError("owned desktop feedback metadata exceeds its byte limit")
    detached: dict[str, Any] = strict_json(raw.decode("utf-8"))
    return detached


def build_owned_desktop_feedback(
    identity: str,
    result: dict[str, Any],
    review: dict[str, Any],
    frames: dict[str, bytes],
) -> CapturedOwnedDesktopFeedback:
    """Project an already bound, single passive capture; never read a path."""
    _identity(identity)
    public = _review(review)
    if (
        public["id"] != identity
        or result.get("verified") is not True
        or any(
            canonical_json(public[key]) != canonical_json(result[key])
            for key in ("id", "run_id", "scope", "result_status", "reason", "counts")
        )
    ):
        raise ValueError("owned desktop feedback is not bound to its registered result")
    raw = (
        json.dumps(
            public, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        + b"\n"
    )
    if len(raw) > MAX_REVIEW_BYTES or _sha(raw) != result["review_sha256"]:
        raise ValueError("owned desktop feedback public review bytes changed")
    files = {"review.json": raw}
    assets: list[dict[str, Any]] = [
        {
            "file": "review.json",
            "kind": "json",
            "sha256": _sha(raw),
            "bytes": len(raw),
            "frame_sequence": None,
            "capture_started_ns": None,
            "captured_monotonic_ns": None,
            "width": None,
            "height": None,
        }
    ]
    if set(frames) != {f"frames/{frame['sequence']:06d}.png" for frame in public["frames"]}:
        raise ValueError("owned desktop feedback captured PNG inventory changed")
    for frame in public["frames"]:
        content = frames[f"frames/{frame['sequence']:06d}.png"]
        if type(content) is not bytes or _sha(content) != frame["png_sha256"]:
            raise ValueError("owned desktop feedback captured PNG bytes changed")
        name = f"frame-{frame['sequence']:06d}.png"
        files[name] = content
        assets.append(
            {
                "file": name,
                "kind": "png",
                "sha256": _sha(content),
                "bytes": len(content),
                "frame_sequence": frame["sequence"],
                "capture_started_ns": frame["capture_started_ns"],
                "captured_monotonic_ns": frame["captured_monotonic_ns"],
                "width": frame["width"],
                "height": frame["height"],
            }
        )
    metadata = {
        "schema_version": 1,
        "kind": "owned_desktop_feedback_projection",
        "id": identity,
        "run_id": public["run_id"],
        "scope": SCOPE,
        "manifest_sha256": result["manifest_sha256"],
        "review_sha256": result["review_sha256"],
        "result_status": public["result_status"],
        "counts": public["counts"],
        "cast_effect_statuses": public["cast_effect_statuses"],
        "assets": assets,
        "real_client_result": False,
        "ready_for_user_acceptance": False,
        "attempt_denominator_contribution": 0,
    }
    metadata["projection_sha256"] = _sha(_encoded(metadata))
    return CapturedOwnedDesktopFeedback(validate_owned_desktop_feedback_metadata(metadata), files)


def owned_desktop_feedback_summary(metadata: dict[str, Any]) -> dict[str, Any]:
    checked = validate_owned_desktop_feedback_metadata(metadata)
    return {key: checked[key] for key in sorted(_SUMMARY_KEYS)}


def validate_owned_desktop_feedback_context(value: object) -> dict[str, Any]:
    """Strict standalone feedback context; no ledger, attempt or private source."""
    item = _object(
        value,
        {
            "context_scope",
            "owned_desktop",
            "is_execution_attempt",
            "attempt_denominator_contribution",
            "real_client_result",
            "ready_for_user_acceptance",
        },
        "context",
    )
    if item["context_scope"] != CONTEXT_SCOPE or any(
        item[key] is not False
        for key in ("is_execution_attempt", "real_client_result", "ready_for_user_acceptance")
    ):
        raise ValueError("owned desktop feedback context scope changed")
    _integer(item["attempt_denominator_contribution"], 0, 0, "context attempt contribution")
    source = _object(
        item["owned_desktop"],
        _SUMMARY_KEYS | {"selected_assets", "omitted_frame_sequences", "review_selected"},
        "context source",
    )
    _summary(source)
    selected = source["selected_assets"]
    if type(selected) is not list or not 1 <= len(selected) <= MAX_SELECTED:
        raise ValueError("owned desktop feedback selection exceeds its fixed limit")
    identities: list[str] = []
    frames: list[int] = []
    reviews = 0
    for value in selected:
        asset = _object(value, _SELECTED_KEYS, "selected asset")
        identities.append(_digest(asset["source_id"]))
        if asset["kind"] == "json":
            reviews += 1
            if any(
                asset[key] is not None
                for key in ("frame_sequence", "capture_started_ns", "captured_monotonic_ns")
            ):
                raise ValueError("owned desktop public review is not a frame")
        elif asset["kind"] == "png":
            frames.append(
                _integer(
                    asset["frame_sequence"], 0, source["counts"]["frames"] - 1, "selected frame"
                )
            )
            if _clock(asset["captured_monotonic_ns"]) < _clock(asset["capture_started_ns"]):
                raise ValueError("owned desktop selected frame clock changed")
        else:
            raise ValueError("owned desktop feedback only admits a public review or PNG")
    if sorted(set(identities)) != identities or len(set(frames)) != len(frames) or reviews > 1:
        raise ValueError("owned desktop feedback selected inventory is duplicated or unordered")
    if type(source["review_selected"]) is not bool or source["review_selected"] != (reviews == 1):
        raise ValueError("owned desktop feedback review selection changed")
    omitted = sorted(set(range(source["counts"]["frames"])) - set(frames))
    if canonical_json(source["omitted_frame_sequences"]) != canonical_json(omitted):
        raise ValueError("owned desktop feedback omitted frame inventory changed")
    raw = _encoded(item)
    if len(raw) > 8 * 1024:
        raise ValueError("owned desktop feedback context exceeds the existing byte limit")
    detached: dict[str, Any] = strict_json(raw.decode("utf-8"))
    return detached
