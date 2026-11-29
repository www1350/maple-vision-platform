"""Independent arithmetic over saved selections and unchanged actor references.

No production scorer, state estimator, detector, model or image decoder is imported.
The arithmetic does not assign a new identity or modify any reference.
"""

from collections import Counter
from math import isfinite

OUTCOMES = (
    "correct_target",
    "wrong_other_actor",
    "missed_visible_target",
    "ambiguous_reference_match",
    "localization_mismatch",
    "selected_when_not_visible",
    "correct_abstention_not_visible",
    "reference_uncertain",
    "unreviewed",
)
VISIBILITIES = ("visible", "not_visible", "uncertain")
STATUSES = ("waiting", "selected", "invalidated")


def divide(numerator, denominator):
    return numerator / denominator if denominator else None


def box(value):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ValueError("invalid saved/reference bbox")
    if any(type(item) not in (int, float) or not isfinite(item) for item in value):
        raise ValueError("bbox contains a non-finite or non-numeric coordinate")
    left, top, right, bottom = value
    if left < 0 or top < 0 or right <= left or bottom <= top:
        raise ValueError("bbox is not a positive xyxy rectangle")
    return left, top, right, bottom


def iou(first, second):
    left_a, top_a, right_a, bottom_a = box(first)
    left_b, top_b, right_b, bottom_b = box(second)
    intersection = max(0, min(right_a, right_b) - max(left_a, left_b)) * max(
        0, min(bottom_a, bottom_b) - max(top_a, top_b)
    )
    area_a = (right_a - left_a) * (bottom_a - top_a)
    area_b = (right_b - left_b) * (bottom_b - top_b)
    union = area_a + area_b - intersection
    return intersection / union


def selected_measurement(row):
    selection = row["actor_selection"]
    status, identity = selection["status"], selection["actor_track_id"]
    if status not in STATUSES:
        raise ValueError("unsupported saved selection status")
    selected = None
    if status == "selected":
        matches = [
            track
            for track in row["belief"]["tracks"]
            if track["track_id"] == identity
            and track["class_id"] == "player"
            and track["observed_this_frame"] is True
        ]
        if len(matches) != 1:
            raise ValueError("saved selection does not identify one current player track")
        selected = matches[0]["bbox"]
        box(selected)
    elif identity is not None:
        raise ValueError("unselected frame declares a player identity")
    return {
        "status": status,
        "reason": selection["reason"],
        "track_id": identity,
        "bbox": selected,
    }


def frame_result(reference, row, threshold):
    selection = selected_measurement(row)
    review = reference["review"]
    references, matches = [], []
    if review is not None:
        if review["visibility"] not in VISIBILITIES:
            raise ValueError("unsupported unchanged reference visibility")
        candidates = []
        if review["visibility"] == "visible":
            candidates.append({"actor_id": "target", "bbox": review["actor_bbox"]})
        elif review["actor_bbox"] is not None:
            raise ValueError("uncertain or nonvisible reference claims a target bbox")
        candidates.extend(review["other_actors"])
        identities = [candidate["actor_id"] for candidate in candidates]
        if len(set(identities)) != len(identities):
            raise ValueError("reference contains repeated actor IDs")
        for candidate in candidates:
            box(candidate["bbox"])
            measured = (
                iou(selection["bbox"], candidate["bbox"]) if selection["bbox"] is not None else None
            )
            meets = measured is not None and measured >= threshold
            references.append(
                {
                    "actor_id": candidate["actor_id"],
                    "bbox": candidate["bbox"],
                    "iou": measured,
                    "meets_threshold": meets,
                }
            )
            if meets:
                matches.append(candidate["actor_id"])
    if review is None:
        match_status, outcome = "unreviewed", "unreviewed"
    elif review["visibility"] == "uncertain":
        match_status, outcome = "reference_uncertain", "reference_uncertain"
    else:
        match_status = {0: "none", 1: "unique"}.get(len(matches), "ambiguous")
        if review["visibility"] == "not_visible":
            outcome = (
                "selected_when_not_visible"
                if selection["status"] == "selected"
                else "correct_abstention_not_visible"
            )
        elif selection["status"] != "selected":
            outcome = "missed_visible_target"
        elif match_status == "ambiguous":
            outcome = "ambiguous_reference_match"
        elif match_status == "none":
            outcome = "localization_mismatch"
        else:
            outcome = "correct_target" if matches[0] == "target" else "wrong_other_actor"
    return {
        **{key: value for key, value in reference.items() if key != "review"},
        "review_status": "reviewed" if review is not None else "unreviewed",
        "review_note": review["note"] if review is not None else None,
        "reference_visibility": review["visibility"] if review is not None else None,
        "review_actor_bbox": review["actor_bbox"] if review is not None else None,
        "review_other_actors": review["other_actors"] if review is not None else None,
        "selection": selection,
        "reference_match": {
            "status": match_status,
            "actor_id": matches[0] if match_status == "unique" else None,
            "matched_actor_ids": matches,
            "references": references,
        },
        "outcome": outcome,
    }


def summarize(diagnostics):
    visibility, outcomes, statuses, selected_visibility = (Counter() for _ in range(4))
    reviewed = 0
    previous_match = None
    adjacent = changes = 0
    intervals = []
    active_interval = None
    for entry in diagnostics:
        reviewed += entry["review_status"] == "reviewed"
        visibility[entry["reference_visibility"]] += 1
        outcomes[entry["outcome"]] += 1
        statuses[entry["selection"]["status"]] += 1
        if entry["selection"]["status"] == "selected":
            selected_visibility[entry["reference_visibility"]] += 1
        match = entry["reference_match"]
        if match["status"] == "unique":
            current = (entry["source_sequence"], match["actor_id"])
            if previous_match is not None and previous_match[0] + 1 == current[0]:
                adjacent += 1
                changes += current[1] != previous_match[1]
            previous_match = current
        else:
            previous_match = None
        if entry["outcome"] == "correct_target":
            if (
                active_interval is None
                or active_interval["end_source_sequence"] + 1 != entry["source_sequence"]
            ):
                if active_interval is not None:
                    intervals.append(active_interval)
                active_interval = {
                    "start_sequence": entry["sequence"],
                    "end_sequence": entry["sequence"],
                    "start_source_sequence": entry["source_sequence"],
                    "end_source_sequence": entry["source_sequence"],
                    "start_source_timestamp_ms": entry["source_timestamp_ms"],
                    "end_source_timestamp_ms": entry["source_timestamp_ms"],
                    "frames": 1,
                }
            else:
                active_interval["end_sequence"] = entry["sequence"]
                active_interval["end_source_sequence"] = entry["source_sequence"]
                active_interval["end_source_timestamp_ms"] = entry["source_timestamp_ms"]
                active_interval["frames"] += 1
        elif active_interval is not None:
            intervals.append(active_interval)
            active_interval = None
    if active_interval is not None:
        intervals.append(active_interval)
    longest = max(intervals, key=lambda interval: interval["frames"], default=None)
    visible, not_visible = visibility["visible"], visibility["not_visible"]
    decidable = visible + not_visible
    selected_decidable = selected_visibility["visible"] + selected_visibility["not_visible"]
    return {
        "frames": len(diagnostics),
        "coverage": {
            "reviewed": reviewed,
            "unreviewed": len(diagnostics) - reviewed,
            **{name: visibility[name] for name in VISIBILITIES},
        },
        "selection_status_counts": {name: statuses[name] for name in STATUSES},
        "outcomes": {name: outcomes[name] for name in OUTCOMES},
        "metrics": {
            "visible_target_frames": visible,
            "correct_target_frames": outcomes["correct_target"],
            "selected_visible_target_frames": selected_visibility["visible"],
            "target_recall": divide(outcomes["correct_target"], visible),
            "visible_selection_coverage": divide(selected_visibility["visible"], visible),
            "not_visible_frames": not_visible,
            "selected_when_not_visible_frames": outcomes["selected_when_not_visible"],
            "not_visible_selection_rate": divide(
                outcomes["selected_when_not_visible"], not_visible
            ),
            "reviewed_decidable_frames": decidable,
            "selected_decidable_frames": selected_decidable,
            "selection_coverage": divide(selected_decidable, decidable),
            "correct_abstention_not_visible_frames": outcomes["correct_abstention_not_visible"],
        },
        "continuity": {
            "eligible_adjacent_identity_pairs": adjacent,
            "reference_identity_changes": changes,
            "longest_correct_target_run_frames": longest["frames"] if longest else 0,
            "longest_correct_target_interval": longest,
            "correct_target_intervals": intervals,
        },
    }


def analyze(labels, rows, *, threshold, anchor):
    if type(threshold) not in (int, float) or not 0 < threshold <= 1:
        raise ValueError("invalid registered actor IoU threshold")
    if len(labels["frames"]) != len(rows):
        raise ValueError("the saved trace does not cover every unchanged reference frame")
    diagnostics = [
        frame_result(reference, row, threshold)
        for reference, row in zip(labels["frames"], rows, strict=True)
    ]
    scopes = {
        "full_window": diagnostics,
        "before_anchor": [entry for entry in diagnostics if entry["source_sequence"] < anchor],
        "anchor": [entry for entry in diagnostics if entry["source_sequence"] == anchor],
        "strictly_after_anchor": [
            entry for entry in diagnostics if entry["source_sequence"] > anchor
        ],
    }
    first_invalidation = next(
        (
            {
                "source_sequence": entry["source_sequence"],
                "reason": entry["selection"]["reason"],
            }
            for entry in diagnostics
            if entry["selection"]["status"] == "invalidated"
        ),
        None,
    )
    first_visible_failure = next(
        (
            {
                "source_sequence": entry["source_sequence"],
                "outcome": entry["outcome"],
                "selection_status": entry["selection"]["status"],
                "selection_reason": entry["selection"]["reason"],
            }
            for entry in diagnostics
            if entry["source_sequence"] >= anchor
            and entry["reference_visibility"] == "visible"
            and entry["outcome"] != "correct_target"
        ),
        None,
    )
    return {
        **{name: summarize(entries) for name, entries in scopes.items()},
        "diagnostics": diagnostics,
        "first_invalidation": first_invalidation,
        "first_visible_failure_at_or_after_anchor": first_visible_failure,
    }
