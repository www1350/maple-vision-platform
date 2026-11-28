"""Reproduce or validate the two frozen, source-bound development references.

Run from the project checkout with PYTHONPATH=src and its pinned Python runtime.
Inputs and outputs are local; no detector, trainer or game process is used.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from maple_vision.catalog import canonical_json
from maple_vision.recording_dataset import validate_recording_annotations
from maple_vision.recordings import import_recording

CASES = {
    "source-i": {
        "manifest": "source-i-source-manifest.json",
        "annotations": "source-i-annotations.json",
        "annotation_sha256": "8e21806f92f9f7a454a838046c54bfc819fb4ee94631d6990dd89d710850d18a",
        "manifest_canonical_sha256": (
            "5dbfb65df7eeb9ef167adc45a3d7ee9f32d8645f0a0f340042544bb9d10f76e4"
        ),
    },
    "source-ii": {
        "manifest": "source-ii-source-manifest.json",
        "annotations": "source-ii-annotations.json",
        "annotation_sha256": "aa87cd19a6bb34cb3a4005b6d32b936c5cd62551993b6486becc9ca87bdc5e89",
        "manifest_canonical_sha256": (
            "83049081fd14ac6f840733396332b79ec765aae65b1d55611b2a4557d9ba44cb"
        ),
    },
}


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def canonical_sha256(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def frozen_inputs(reports: Path, name: str) -> tuple[dict, Path]:
    case = CASES[name]
    manifest = json.loads((reports / case["manifest"]).read_text(encoding="utf-8"))
    annotations = reports / case["annotations"]
    if canonical_sha256(manifest) != case["manifest_canonical_sha256"]:
        raise ValueError(f"{name}: frozen source manifest differs")
    if file_sha256(annotations) != case["annotation_sha256"]:
        raise ValueError(f"{name}: frozen annotations differ")
    return manifest, annotations


def validate_existing(reports: Path, name: str, recording: Path) -> dict:
    expected, annotations = frozen_inputs(reports, name)
    actual = json.loads((recording / "manifest.json").read_text(encoding="utf-8"))
    if canonical_sha256(actual) != canonical_sha256(expected):
        raise ValueError(
            f"{name}: reproduced manifest differs; check source name and decoder/PNG versions"
        )
    labels = validate_recording_annotations(recording, annotations)
    return {
        "source": name,
        "session_id": actual["session_id"],
        "source_sha256": actual["source_sha256"],
        "imported_frames": actual["frame_count"],
        "annotated_frames": len(labels["frames"]),
        "player_boxes": sum(
            obj["class_id"] == "player" for frame in labels["frames"] for obj in frame["objects"]
        ),
        "actor_caption_boxes": sum(
            obj["class_id"] == "actor_caption"
            for frame in labels["frames"]
            for obj in frame["objects"]
        ),
        "all_splits_excluded": all(frame["split"] == "excluded" for frame in labels["frames"]),
        "source_bound_validation": "passed",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--source-i", type=Path)
    parser.add_argument("--source-ii", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--recording-i", type=Path)
    parser.add_argument("--recording-ii", type=Path)
    args = parser.parse_args()

    if args.recording_i is not None or args.recording_ii is not None:
        if args.recording_i is None or args.recording_ii is None:
            parser.error("validation requires both --recording-i and --recording-ii")
        if any(value is not None for value in (args.source_i, args.source_ii, args.output)):
            parser.error(
                "existing-recording validation cannot be combined with source/output arguments"
            )
        recordings = {"source-i": args.recording_i, "source-ii": args.recording_ii}
    else:
        if any(value is None for value in (args.source_i, args.source_ii, args.output)):
            parser.error("reproduction requires --source-i, --source-ii and --output")
        sources = {"source-i": args.source_i, "source-ii": args.source_ii}
        manifests = {}
        for name, source in sources.items():
            manifest, _ = frozen_inputs(args.reports, name)
            if source.name != manifest["source_name"]:
                raise ValueError(
                    f"{name}: retain the original source filename {manifest['source_name']!r}"
                )
            if file_sha256(source) != manifest["source_sha256"]:
                raise ValueError(f"{name}: original MP4 SHA256 differs")
            manifests[name] = manifest
        args.output.mkdir(parents=True, exist_ok=False)
        recordings = {}
        for name, source in sources.items():
            manifest = manifests[name]
            destination = args.output / name
            import_recording(
                source,
                destination,
                source_uri=manifest["source_uri"],
                permission=manifest["permission"],
                license=manifest["license"],
                presentation_time=True,
                start_frame=manifest["source_start_frame"],
                max_frames=manifest["frame_count"],
            )
            recordings[name] = destination

    result = {
        "kind": "frozen_multiplayer_reference_reproduction",
        "sources": [
            validate_existing(args.reports, name, recording)
            for name, recording in recordings.items()
        ],
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
