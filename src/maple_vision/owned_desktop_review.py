"""Bounded public projections of one verified owned-desktop evidence snapshot.

This reader never starts a producer, reconstructs a scene or changes a saved
effect. Private evidence and local member names remain outside the public
review. The service may bind the returned member metadata to its own frame
responses; it must return the bytes it checks against those hashes.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .owned_desktop_evidence import read_verified_owned_desktop_loop

_PUBLIC_REASON = re.compile(r"[A-Za-z][A-Za-z0-9_:-]{0,239}\Z")
_PRIVATE_TOKEN = re.compile(r"[a-fA-F0-9]{32}")


def _reason(value: object) -> str | None:
    # Reasons are machine codes in the producer. Do not expose arbitrary
    # exception text, paths or a retained private token through this field.
    if (
        type(value) is str
        and _PUBLIC_REASON.fullmatch(value) is not None
        and _PRIVATE_TOKEN.search(value) is None
    ):
        return value
    return None


def _action(step: dict[str, Any]) -> tuple[str | None, int | None, str | None]:
    for name in ("command", "intent", "decision"):
        source = step.get(name)
        if type(source) is not dict or type(source.get("action")) is not dict:
            continue
        action = source["action"]
        kind = action.get("kind")
        if type(kind) is not str or kind not in ("move", "cast"):
            return None, None, None
        direction = action.get("direction")
        if type(direction) is not int or not -1 <= direction <= 1:
            direction = None
        skill = action.get("skill")
        if type(skill) is not str or skill not in ("basic", "lucky_seven"):
            skill = None
        return kind, direction, skill
    return None, None, None


def _step_reason(step: dict[str, Any]) -> str | None:
    if step.get("failure_reason") is not None:
        return _reason(step["failure_reason"])
    if step["disposition"] in ("applied", "rejected"):
        return _reason(step["receipt"]["reason"])
    # An invalid or late receipt retained on an unconfirmed step is not an
    # execution acknowledgement. Show an actual refusal or decision only.
    for name in ("dispatch", "input_dispatch", "decision"):
        value = step.get(name)
        if type(value) is dict and (name == "decision" or value.get("accepted") is False):
            return _reason(value.get("reason"))
    return None


def build_owned_desktop_review(output: Path) -> dict[str, Any]:
    """Read and verify once, then project those exact bytes without writing.

    The new UI requires the producer's saved capture-attempt count. Legacy
    seals without that optional field retain their original verifier support,
    but cannot provide this review by guessing a missing counter.
    """
    return capture_owned_desktop_review(output)[0]


def capture_owned_desktop_review(output: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Project and retain only PNG bytes from the same passive verification.

    The private captured evidence (including the independent oracle) never
    leaves this function. Consumers must not reopen a PNG after this capture.
    """
    receipt, files = read_verified_owned_desktop_loop(output)
    summary: dict[str, Any] = json.loads(files["summary.json"])
    if "capture_attempt_count" not in summary:
        raise ValueError("owned desktop review requires the saved capture attempt count")

    frames: list[dict[str, Any]] = []
    members: list[dict[str, Any]] = []
    for frame in summary["frames"]:
        raw = files[frame["path"]]
        digest = hashlib.sha256(raw).hexdigest()
        frames.append(
            {
                "sequence": frame["sequence"],
                "png_sha256": digest,
                "width": frame["width"],
                "height": frame["height"],
                "capture_started_ns": str(frame["capture_started_ns"]),
                "captured_monotonic_ns": str(frame["captured_monotonic_ns"]),
            }
        )
        members.append(
            {
                "sequence": frame["sequence"],
                "path": frame["path"],
                "bytes": len(raw),
                "sha256": digest,
            }
        )

    steps: list[dict[str, Any]] = []
    for step in summary["steps"]:
        kind, direction, skill = _action(step)
        effect = step["effect"]
        steps.append(
            {
                "sequence": step["sequence"],
                "action_kind": kind,
                "direction": direction,
                "skill": skill,
                "disposition": step["disposition"],
                "reason": _step_reason(step),
                "visual_effect_status": None if effect is None else effect["status"],
                "before_frame": step["before_frame"],
                "after_frame": step["after_frame"],
            }
        )

    review = {
        "schema_version": 1,
        "run_id": receipt["run_id"],
        "scope": receipt["producer"],
        "result_status": receipt["status"],
        "reason": _reason(receipt["reason"]),
        "counts": {
            "move": receipt["move_count"],
            "cast": receipt["cast_count"],
            "frames": receipt["capture_count"],
            "unconfirmed": receipt["unconfirmed_count"],
            "capture_attempts": summary["capture_attempt_count"],
        },
        "execution_prefix_verified": receipt["execution_prefix_verified"],
        "cast_effect_statuses": list(receipt["cast_effect_statuses"]),
        "frames": frames,
        "steps": steps,
        "real_client_result": False,
        "ready_for_user_acceptance": False,
    }
    projection = {
        "manifest_sha256": hashlib.sha256(files["manifest.json"]).hexdigest(),
        "review": review,
        "frame_members": members,
    }
    return projection, {member["path"]: files[member["path"]] for member in members}
