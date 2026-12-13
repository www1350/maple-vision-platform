"""Bounded, read-only visual similarity triage for frozen recording splits."""

from __future__ import annotations

import argparse
import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from PIL import Image

from .catalog import canonical_json
from .local_files import read_regular
from .recording_holdout import _MAX_PLAN, _window, preflight_recording_holdout
from .recordings import MAX_FRAME_BYTES, _png

SAMPLES_PER_WINDOW = 16
THUMBNAIL_SIDE = 8
MAX_MEAN_CHANNEL_DIFFERENCE = 6
MAX_REVIEW_PAIRS = 100


def sample_indices(count: int) -> list[int]:
    """Include both endpoints; do not use model predictions or labels to sample."""
    size = min(count, SAMPLES_PER_WINDOW)
    if size <= 1:
        return list(range(size))
    return [i * (count - 1) // (size - 1) for i in range(size)]


def thumbnail(width: int, height: int, rgb: bytes) -> bytes:
    image = Image.frombytes("RGB", (width, height), rgb)
    return image.resize((THUMBNAIL_SIDE, THUMBNAIL_SIDE), Image.Resampling.BOX).tobytes()


def channel_difference(left: bytes, right: bytes) -> int:
    return sum(abs(a - b) for a, b in zip(left, right, strict=True))


def screen_recording_similarity(
    plan: Path,
    recordings: Mapping[str, Path],
    *,
    plan_sha256: str,
    videos: Mapping[str, Path] | None = None,
) -> dict[str, Any]:
    """Return candidate review pairs, never an independence or admission verdict."""
    preflight = preflight_recording_holdout(
        plan, recordings, plan_sha256=plan_sha256, videos=videos
    )
    roots = dict(recordings)
    samples: list[tuple[str, str, int, bytes]] = []
    coverage = []
    for row in sorted(preflight["windows"], key=lambda item: item["window_id"]):
        name = row["window_id"]
        manifest = _window(roots[name], row)
        indices = sample_indices(manifest["frame_count"])
        start = manifest.get("source_start_frame", 0)
        coverage.append(
            {
                "window_id": name,
                "split": row["split"],
                "total_frames": manifest["frame_count"],
                "sampled_source_frames": [start + index for index in indices],
            }
        )
        for index in indices:
            frame = manifest["frames"][index]
            data = read_regular(
                roots[name] / frame["file"], MAX_FRAME_BYTES, "recording frame"
            )
            if hashlib.sha256(data).hexdigest() != frame["sha256"]:
                raise ValueError("sample PNG changed during screening")
            width, height, rgb = _png(data)
            if (
                (width, height) != (manifest["width"], manifest["height"])
                or hashlib.sha256(rgb).hexdigest() != frame["rgb_sha256"]
            ):
                raise ValueError("sample RGB changed during screening")
            samples.append((name, row["split"], start + index, thumbnail(width, height, rgb)))

    # At most 32 windows * 16 samples. Keep exact integer distances and
    # report every comparison in the denominator, even when output is capped.
    pairs = []
    compared = 0
    channels = THUMBNAIL_SIDE**2 * 3
    for i, (name, split, index, pixels) in enumerate(samples):
        for other, other_split, other_index, other_pixels in samples[i + 1 :]:
            if split == other_split:
                continue
            compared += 1
            distance = channel_difference(pixels, other_pixels)
            if distance <= MAX_MEAN_CHANNEL_DIFFERENCE * channels:
                pairs.append((distance, name, index, other, other_index))
    pairs.sort()
    for row in preflight["windows"]:
        _window(roots[row["window_id"]], row)
    if (
        hashlib.sha256(read_regular(plan, _MAX_PLAN, "holdout plan")).hexdigest()
        != plan_sha256
    ):
        raise ValueError("holdout plan changed during screening")
    return {
        "schema_version": 1,
        "kind": "recording_similarity_screen",
        "domain": preflight["domain"],
        "plan_sha256": plan_sha256,
        "method": "box_rgb_8x8_sampled_l1",
        "samples_per_window_limit": SAMPLES_PER_WINDOW,
        "channel_count": channels,
        "max_mean_channel_difference": MAX_MEAN_CHANNEL_DIFFERENCE,
        "coverage": coverage,
        "sampled_cross_split_pairs_compared": compared,
        "candidate_pair_count": len(pairs),
        "candidate_pairs_truncated": len(pairs) > MAX_REVIEW_PAIRS,
        "candidate_pairs": [
            {
                "left_window_id": name,
                "left_source_frame": index,
                "right_window_id": other,
                "right_source_frame": other_index,
                "channel_difference_sum": distance,
            }
            for distance, name, index, other, other_index in pairs[:MAX_REVIEW_PAIRS]
        ],
        "exhaustive_near_duplicate_exclusion": False,
        "independent_holdout_claimed": False,
        "new_model_calls": 0,
        "action_execution": "none",
        "ready_for_user_acceptance": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument(
        "--window", nargs=2, action="append", required=True, metavar=("ID", "DIR")
    )
    parser.add_argument("--video", nargs=2, action="append", metavar=("SHA256", "FILE"))
    args = parser.parse_args()
    roots = {name: Path(path) for name, path in args.window}
    videos = {key: Path(path) for key, path in args.video} if args.video else None
    if len(roots) != len(args.window) or (videos is not None and len(videos) != len(args.video)):
        parser.error("duplicate input binding")
    try:
        report = screen_recording_similarity(
            args.plan, roots, plan_sha256=args.plan_sha256, videos=videos
        )
    except (OSError, ValueError):
        parser.error("screening input failed validation")
    print(canonical_json(report))


if __name__ == "__main__":
    main()
