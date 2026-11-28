"""Source-bound, independently annotated recording crops for detection research.

This schema keeps real recording provenance separate from synthetic fixture data.
Only completely reviewed train/validation frames become training inputs; identity
associations remain review evidence and never enter YOLO labels.
"""

from __future__ import annotations

import hashlib
import io
import re
import shutil
from collections import Counter
from fractions import Fraction
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

from PIL import Image

from .catalog import canonical_json, strict_json, validate_provenance
from .local_files import read_regular
from .recordings import (
    _FRAME_KEYS,
    _MANIFEST_KEYS,
    _WINDOW_KEYS,
    MAX_FRAME_BYTES,
    _fps,
    _name,
    _png,
    _timestamp,
    _validated_manifest,
)

RECORDING_DETECTION_CLASSES = ("player", "actor_caption")
MAX_ANNOTATION_BYTES = 16 * 1024 * 1024
MAX_DATASET_BYTES = 1024 * 1024 * 1024
MAX_DATASET_PIXELS = 1_000_000_000
MAX_ANNOTATED_FRAMES = 5000
MAX_OBJECTS = 256
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z", re.ASCII)
_ANNOTATION_FIELDS = {
    "schema_version",
    "kind",
    "domain",
    "reviewer",
    "session_id",
    "source_sha256",
    "manifest_sha256",
    "region",
    "frames",
}
_FRAME_FIELDS = {
    "source_sequence",
    "frame_rgb_sha256",
    "split",
    "complete_classes",
    "objects",
    "associations",
    "association_coverage",
    "note",
}
_SPLITS = ("train", "val", "evaluation", "excluded")
_DATASET_FIELDS = {
    "schema_version",
    "kind",
    "scope",
    "split_unit",
    "classes",
    "region",
    "session_id",
    "source_sha256",
    "source_manifest_sha256",
    "source_manifest_file_sha256",
    "annotations_sha256",
    "data_yaml_sha256",
    "samples",
    "omitted_frames",
}
_SAMPLE_FIELDS = {
    "source_sequence",
    "split",
    "source_image",
    "source_image_sha256",
    "source_rgb_sha256",
    "image",
    "image_sha256",
    "image_rgb_sha256",
    "label",
    "label_sha256",
    "width",
    "height",
    "objects",
    "class_counts",
}


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _hash(value: object, label: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError(f"{label} must be a lowercase SHA256")
    return value


def _integer(value: object, label: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{label} must be an integer in [{minimum}, {maximum}]")
    return value


def _text(value: object, label: str, *, empty: bool = False, maximum: int = 1024) -> str:
    if (
        not isinstance(value, str)
        or (not empty and not value.strip())
        or len(value) > maximum
        or any(ord(character) < 32 for character in value)
    ):
        raise ValueError(f"invalid {label}")
    return value


def _document(raw: bytes, label: str) -> dict[str, Any]:
    try:
        value = strict_json(raw.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise ValueError(f"invalid {label} JSON") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def _no_symlinks(path: Path) -> None:
    path = path.absolute()
    if any(item.is_symlink() for item in (path, *path.parents)):
        raise ValueError("recording dataset paths must not contain symlinks")


def _new_destination(output: Path, *inputs: Path) -> Path:
    _no_symlinks(output)
    if output.exists():
        raise FileExistsError(f"output already exists: {output}")
    destination = output.absolute()
    resolved = destination.resolve()
    if any(
        resolved.is_relative_to(path.resolve()) or path.resolve().is_relative_to(resolved)
        for path in inputs
    ):
        raise ValueError("write recording dataset/training output outside its inputs")
    return destination


def _box(value: object, bounds: tuple[int, int, int, int], label: str) -> list[int]:
    if (
        not isinstance(value, list)
        or len(value) != 4
        or any(type(number) is not int for number in value)
        or not bounds[0] <= value[0] < value[2] <= bounds[2]
        or not bounds[1] <= value[1] < value[3] <= bounds[3]
    ):
        raise ValueError(f"{label} must be an integer bbox inside the reviewed region")
    return value


def _source_metadata(raw: bytes) -> dict[str, Any]:
    """Check archived source identity without requiring omitted evaluation pixels.

    The builder fully validates the recording before archiving this manifest. A
    standalone dataset checks the manifest's internal identity and every selected
    source image, not the unmaterialized frames and not source authenticity.
    """
    value = _document(raw, "source recording manifest")
    if (
        type(value.get("schema_version")) is not int
        or value["schema_version"] not in (1, 2, 3)
        or value.get("kind") != "offline_recording"
        or value.get("scope") != "user_supplied_recording"
    ):
        raise ValueError("unsupported archived recording source")
    version = value["schema_version"]
    exact = value.get("timebase") == "video_presentation_ticks"
    fields = _MANIFEST_KEYS | (_WINDOW_KEYS if version == 3 else set())
    if exact:
        fields = fields | {"video_clock"}
    if set(value) != fields or (version == 1 and exact) or (version == 2 and not exact):
        raise ValueError("archived source schema fields and clock differ")
    _hash(value.get("session_id"), "source session")
    _hash(value.get("source_sha256"), "source video hash")
    if (
        _sha(canonical_json({k: v for k, v in value.items() if k != "session_id"}).encode())
        != value["session_id"]
    ):
        raise ValueError("archived recording session identity differs")
    validate_provenance(
        _text(value.get("source_uri"), "source URI", maximum=4096),
        _text(value.get("permission"), "source permission"),
        _text(value.get("license"), "source license", maximum=4096),
    )
    width = _integer(value.get("width"), "source width", 1, 8192)
    height = _integer(value.get("height"), "source height", 1, 8192)
    if width * height > 16 * 1024 * 1024:
        raise ValueError("source frame exceeds the pixel budget")
    count = _integer(value.get("frame_count"), "source frame count", 1, 10000)
    start = _integer(value.get("source_start_frame", 0), "source start frame", 0, 2**53)
    if version == 3 and start == 0:
        raise ValueError("recording window schema requires a positive source start")
    if count > _integer(value.get("max_frames"), "maximum source frames", 1, 10000):
        raise ValueError("source frame count exceeds the declared window")
    if type(value.get("truncated")) is not bool:
        raise ValueError("source truncation flag must be boolean")
    _name(value.get("source_name"))
    hinted = value["total_source_frames"]
    if hinted is not None:
        _integer(hinted, "total source frames", 1, 2**53)
    kind = value["source_kind"]
    if kind == "png_directory":
        if (
            exact
            or value["source_hash_basis"] != "selected_png_inputs"
            or value["timebase"] != "nominal_fps_user"
            or hinted is None
            or hinted < start + count
            or value["truncated"] != (hinted > start + count)
            or value["completion_reason"]
            != ("frame_limit" if hinted > start + count else "directory_complete")
        ):
            raise ValueError("archived PNG source provenance or timeline differs")
    elif kind == "mp4":
        if (
            value["source_hash_basis"] != "mp4_file"
            or (
                not exact
                and value["timebase"] not in {"nominal_fps_user", "nominal_fps_video_metadata"}
            )
            or value["completion_reason"]
            != ("frame_limit" if value["truncated"] else "decoder_stopped")
        ):
            raise ValueError("archived MP4 source provenance or timeline differs")
    else:
        raise ValueError("unsupported archived source kind")
    clock = None
    rate = None
    if exact:
        spec = value["video_clock"]
        if (
            kind != "mp4"
            or value["fps"] is not None
            or not isinstance(spec, dict)
            or set(spec) != {"stream_index", "numerator", "denominator"}
        ):
            raise ValueError("invalid archived video presentation clock")
        _integer(spec["stream_index"], "stream index", 0, 2**31 - 1)
        clock = Fraction(
            _integer(spec["numerator"], "clock numerator", 1, 2**31 - 1),
            _integer(spec["denominator"], "clock denominator", 1, 2**31 - 1),
        )
    else:
        rate = _fps(value["fps"])
    frames = value.get("frames")
    if not isinstance(frames, list) or len(frames) != count:
        raise ValueError("archived source frame inventory differs")
    first_pts = previous_pts = 0
    source_names: set[str] = set()
    for index, frame in enumerate(frames):
        if (
            not isinstance(frame, dict)
            or set(frame) != (_FRAME_KEYS | {"pts"} if exact else _FRAME_KEYS)
            or type(frame.get("sequence")) is not int
            or frame["sequence"] != index
            or frame.get("file") != f"frames/{index:06d}.png"
            or type(frame.get("width")) is not int
            or frame["width"] != width
            or type(frame.get("height")) is not int
            or frame["height"] != height
        ):
            raise ValueError("archived source frame identity differs")
        _hash(frame.get("sha256"), "source image hash")
        _hash(frame.get("rgb_sha256"), "source RGB hash")
        name = _name(frame["source_name"])
        if name in source_names or (
            version == 3 and kind == "mp4" and name != f"video-frame-{start + index:06d}"
        ):
            raise ValueError("archived source frame names differ")
        source_names.add(name)
        if kind == "png_directory":
            _hash(frame["source_sha256"], "original PNG hash")
        elif frame["source_sha256"] is not None:
            raise ValueError("MP4 frame source hash must be null")
        if clock is not None:
            pts = _integer(frame["pts"], "source PTS", -(2**63), 2**63 - 1)
            if index == 0:
                first_pts = pts
            elif pts <= previous_pts:
                raise ValueError("archived source PTS must increase")
            previous_pts = pts
            expected_time = round((pts - first_pts) * clock * 1000)
        else:
            assert rate is not None
            expected_time = _timestamp(index, rate)
        if type(frame["timestamp_ms"]) is not int or frame["timestamp_ms"] != expected_time:
            raise ValueError("archived source timestamp differs from its clock")
    if kind == "png_directory":
        original_pngs = [
            {"name": frame["source_name"], "sha256": frame["source_sha256"]} for frame in frames
        ]
        if _sha(canonical_json(original_pngs).encode()) != value["source_sha256"]:
            raise ValueError("archived PNG source aggregate hash differs")
    return value


def _annotations(raw: bytes, manifest: dict[str, Any]) -> dict[str, Any]:
    value = _document(raw, "recording detection annotations")
    if (
        set(value) != _ANNOTATION_FIELDS
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or value["kind"] != "recording_detection_annotations"
        or value["domain"] != "authorized_recordings"
        or value["session_id"] != manifest["session_id"]
        or value["source_sha256"] != manifest["source_sha256"]
        or value["manifest_sha256"] != _sha(canonical_json(manifest).encode())
    ):
        raise ValueError("recording annotation schema or source identity differs")
    _text(value["reviewer"], "annotation reviewer", maximum=128)
    region = _box(value["region"], (0, 0, manifest["width"], manifest["height"]), "region")
    frames = value["frames"]
    if not isinstance(frames, list) or not 1 <= len(frames) <= MAX_ANNOTATED_FRAMES:
        raise ValueError("annotations need a bounded nonempty frame inventory")
    previous = -1
    seen_hash_splits: dict[str, str] = {}
    for frame in frames:
        if not isinstance(frame, dict) or set(frame) != _FRAME_FIELDS:
            raise ValueError("invalid recording annotation frame fields")
        sequence = _integer(frame["source_sequence"], "source sequence", 0, 2**53)
        local = sequence - manifest.get("source_start_frame", 0)
        if sequence <= previous or not 0 <= local < manifest["frame_count"]:
            raise ValueError(
                "annotated source frames must be unique, ordered and inside the recording"
            )
        previous = sequence
        rgb_hash = _hash(frame["frame_rgb_sha256"], "annotated RGB hash")
        if rgb_hash != manifest["frames"][local]["rgb_sha256"]:
            raise ValueError("annotated frame RGB differs from source")
        split = frame["split"]
        if not isinstance(split, str) or split not in _SPLITS:
            raise ValueError("invalid recording annotation split")
        if split != "excluded":
            if rgb_hash in seen_hash_splits and seen_hash_splits[rgb_hash] != split:
                raise ValueError("identical source RGB leaked across annotation splits")
            seen_hash_splits[rgb_hash] = split
        complete = frame["complete_classes"]
        if (
            not isinstance(complete, list)
            or any(not isinstance(item, str) for item in complete)
            or len(set(complete)) != len(complete)
            or not set(complete) <= set(RECORDING_DETECTION_CLASSES)
        ):
            raise ValueError("complete_classes must be a unique supported class subset")
        _text(frame["note"], "frame review note", empty=True)
        if frame["association_coverage"] not in ("complete", "partial"):
            raise ValueError("association coverage must be complete or partial")
        objects = frame["objects"]
        if not isinstance(objects, list) or len(objects) > MAX_OBJECTS:
            raise ValueError("annotated objects exceed the bounded frame inventory")
        identities: dict[str, str] = {}
        for item in objects:
            if not isinstance(item, dict) or set(item) != {"object_id", "class_id", "bbox"}:
                raise ValueError("invalid detection annotation object fields")
            identity = item["object_id"]
            if (
                not isinstance(identity, str)
                or _ID.fullmatch(identity) is None
                or identity in identities
            ):
                raise ValueError("annotation object IDs must be unique short ASCII identifiers")
            category = item["class_id"]
            if category not in RECORDING_DETECTION_CLASSES:
                raise ValueError("unsupported recording detection class")
            _box(item["bbox"], (region[0], region[1], region[2], region[3]), "object bbox")
            identities[identity] = category
        associations = frame["associations"]
        if not isinstance(associations, list) or len(associations) > MAX_OBJECTS:
            raise ValueError("invalid annotation association inventory")
        players: set[str] = set()
        captions: set[str] = set()
        for association in associations:
            if not isinstance(association, dict) or set(association) != {"player_id", "caption_id"}:
                raise ValueError("invalid annotation association fields")
            player, caption = association["player_id"], association["caption_id"]
            if (
                not isinstance(player, str)
                or not isinstance(caption, str)
                or identities.get(player) != "player"
                or identities.get(caption) != "actor_caption"
                or player in players
                or caption in captions
            ):
                raise ValueError("associations must uniquely reference a player and actor_caption")
            players.add(player)
            captions.add(caption)
    return value


def _recording_inputs(
    recording: Path, annotations: Path
) -> tuple[dict[str, Any], bytes, dict[str, Any], bytes]:
    _no_symlinks(recording)
    _no_symlinks(annotations)
    raw_manifest = read_regular(
        recording / "manifest.json", MAX_ANNOTATION_BYTES, "recording manifest"
    )
    manifest = _validated_manifest(recording)
    if canonical_json(_source_metadata(raw_manifest)) != canonical_json(manifest):
        raise ValueError("recording manifest changed during annotation validation")
    raw_annotations = read_regular(annotations, MAX_ANNOTATION_BYTES, "recording annotations")
    document = _annotations(raw_annotations, manifest)
    if (
        read_regular(recording / "manifest.json", MAX_ANNOTATION_BYTES, "recording manifest")
        != raw_manifest
        or read_regular(annotations, MAX_ANNOTATION_BYTES, "recording annotations")
        != raw_annotations
    ):
        raise ValueError("recording manifest changed during annotation validation")
    return manifest, raw_manifest, document, raw_annotations


def validate_recording_annotations(recording: Path, annotation_path: Path) -> dict[str, Any]:
    """Validate source pixels and a strict, ordered subset of independent reviews."""
    return _recording_inputs(Path(recording), Path(annotation_path))[2]


def _data_yaml() -> dict[str, object]:
    return {
        "path": ".",
        "train": "images/train",
        "val": "images/val",
        "names": list(RECORDING_DETECTION_CLASSES),
    }


def _label(frame: dict[str, Any], region: list[int]) -> bytes:
    left, top, right, bottom = region
    width, height = right - left, bottom - top
    lines = []
    for item in frame["objects"]:
        x1, y1, x2, y2 = item["bbox"]
        values = (
            (x1 + x2 - 2 * left) / (2 * width),
            (y1 + y2 - 2 * top) / (2 * height),
            (x2 - x1) / width,
            (y2 - y1) / height,
        )
        lines.append(
            f"{RECORDING_DETECTION_CLASSES.index(item['class_id'])} "
            + " ".join(f"{value:.12g}" for value in values)
        )
    return ("\n".join(lines) + ("\n" if lines else "")).encode()


def _png_bytes(width: int, height: int, pixels: bytes, region: list[int]) -> tuple[bytes, bytes]:
    image = Image.frombytes("RGB", (width, height), pixels).crop(
        (region[0], region[1], region[2], region[3])
    )
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue(), image.tobytes()


def _paths(sequence: int, split: str) -> dict[str, str]:
    name = f"{sequence:08d}"
    return {
        "source_image": f"sources/{name}.png",
        "image": f"images/{split}/{name}.png",
        "label": f"labels/{split}/{name}.txt",
    }


def _write(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(raw)


def _encoded(value: object) -> bytes:
    return (canonical_json(value) + "\n").encode()


def _complete_samples(document: dict[str, Any]) -> list[dict[str, Any]]:
    selected = [frame for frame in document["frames"] if frame["split"] in ("train", "val")]
    if {frame["split"] for frame in selected} != {"train", "val"}:
        raise ValueError("recording dataset requires nonempty train and val splits")
    if any(
        set(frame["complete_classes"]) != set(RECORDING_DETECTION_CLASSES) for frame in selected
    ):
        raise ValueError("training frames need complete review of both detection classes")
    return selected


def _inventory(root: Path) -> set[str]:
    _no_symlinks(root)
    if not root.is_dir():
        raise ValueError("recording dataset must be a regular directory")
    files: set[str] = set()
    for path in root.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("recording dataset contains a symlink or non-regular entry")
        if path.is_file():
            files.add(path.relative_to(root).as_posix())
    return files


def create_recording_dataset(recording: Path, annotations: Path, output: Path) -> dict[str, object]:
    """Create complete reviewed train/val crops; omit evaluation/excluded pixels."""
    recording, annotations = Path(recording), Path(annotations)
    destination = _new_destination(Path(output), recording, annotations)
    manifest, raw_manifest, document, raw_annotations = _recording_inputs(recording, annotations)
    selected = _complete_samples(document)
    region = document["region"]
    if (
        len(selected)
        * (
            manifest["width"] * manifest["height"]
            + (region[2] - region[0]) * (region[3] - region[1])
        )
        > MAX_DATASET_PIXELS
    ):
        raise ValueError("recording dataset exceeds the total pixel budget")
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(mkdtemp(prefix=f".{destination.name}-", dir=destination.parent))
    try:
        _write(stage / "source-manifest.json", raw_manifest)
        _write(stage / "annotations.json", raw_annotations)
        data = _encoded(_data_yaml())
        _write(stage / "data.yaml", data)
        samples = []
        for frame in selected:
            sequence, split = frame["source_sequence"], frame["split"]
            item = manifest["frames"][sequence - manifest.get("source_start_frame", 0)]
            source = read_regular(recording / item["file"], MAX_FRAME_BYTES, "source PNG")
            width, height, pixels = _png(source)
            if _sha(source) != item["sha256"] or _sha(pixels) != item["rgb_sha256"]:
                raise ValueError("source frame changed while building the dataset")
            crop, crop_pixels = _png_bytes(width, height, pixels, region)
            label = _label(frame, region)
            paths = _paths(sequence, split)
            for key, raw in (("source_image", source), ("image", crop), ("label", label)):
                _write(stage / paths[key], raw)
            counts = Counter(item["class_id"] for item in frame["objects"])
            samples.append(
                {
                    "source_sequence": sequence,
                    "split": split,
                    **paths,
                    "source_image_sha256": _sha(source),
                    "source_rgb_sha256": _sha(pixels),
                    "image_sha256": _sha(crop),
                    "image_rgb_sha256": _sha(crop_pixels),
                    "label_sha256": _sha(label),
                    "width": region[2] - region[0],
                    "height": region[3] - region[1],
                    "objects": len(frame["objects"]),
                    "class_counts": {name: counts[name] for name in RECORDING_DETECTION_CLASSES},
                }
            )
        result = {
            "schema_version": 1,
            "kind": "recording_detection_dataset",
            "scope": "authorized_recordings",
            "split_unit": "temporal_windows_development",
            "classes": list(RECORDING_DETECTION_CLASSES),
            "region": region,
            "session_id": manifest["session_id"],
            "source_sha256": manifest["source_sha256"],
            "source_manifest_sha256": document["manifest_sha256"],
            "source_manifest_file_sha256": _sha(raw_manifest),
            "annotations_sha256": _sha(raw_annotations),
            "data_yaml_sha256": _sha(data),
            "samples": samples,
            "omitted_frames": [
                {"source_sequence": frame["source_sequence"], "split": frame["split"]}
                for frame in document["frames"]
                if frame["split"] not in ("train", "val")
            ],
        }
        _write(stage / "manifest.json", _encoded(result))
        summary = validate_recording_dataset(stage)
        if (
            read_regular(annotations, MAX_ANNOTATION_BYTES, "recording annotations")
            != raw_annotations
            or read_regular(recording / "manifest.json", MAX_ANNOTATION_BYTES, "recording manifest")
            != raw_manifest
        ):
            raise ValueError("source manifest or annotations changed during dataset creation")
        for frame in selected:
            local = frame["source_sequence"] - manifest.get("source_start_frame", 0)
            item = manifest["frames"][local]
            current = read_regular(recording / item["file"], MAX_FRAME_BYTES, "source PNG")
            if _sha(current) != item["sha256"]:
                raise ValueError("source frame changed during dataset creation")
        # Reserve the destination rather than overwrite a racing writer.
        destination.mkdir()
        try:
            for child in sorted(stage.iterdir(), key=lambda path: path.name == "manifest.json"):
                child.rename(destination / child.name)
        except BaseException:
            shutil.rmtree(destination)
            raise
        return {**summary, "output": str(destination)}
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def validate_recording_dataset(path: Path) -> dict[str, object]:
    """Recheck original pixels, exact crop pixels and labels without original paths."""
    root = Path(path)
    actual = _inventory(root)
    raw_dataset = read_regular(
        root / "manifest.json", MAX_ANNOTATION_BYTES, "recording dataset manifest"
    )
    dataset = _document(raw_dataset, "recording dataset manifest")
    if (
        set(dataset) != _DATASET_FIELDS
        or type(dataset.get("schema_version")) is not int
        or dataset["schema_version"] != 1
        or dataset["kind"] != "recording_detection_dataset"
        or dataset["scope"] != "authorized_recordings"
        or dataset["split_unit"] != "temporal_windows_development"
        or dataset["classes"] != list(RECORDING_DETECTION_CLASSES)
    ):
        raise ValueError("unsupported recording dataset schema")
    raw_source = read_regular(
        root / "source-manifest.json", MAX_ANNOTATION_BYTES, "archived source manifest"
    )
    source = _source_metadata(raw_source)
    raw_annotations = read_regular(
        root / "annotations.json", MAX_ANNOTATION_BYTES, "archived annotations"
    )
    document = _annotations(raw_annotations, source)
    region = document["region"]
    _box(dataset["region"], (0, 0, source["width"], source["height"]), "dataset region")
    if any(
        dataset[key] != expected
        for key, expected in {
            "region": region,
            "session_id": source["session_id"],
            "source_sha256": source["source_sha256"],
            "source_manifest_sha256": document["manifest_sha256"],
            "source_manifest_file_sha256": _sha(raw_source),
            "annotations_sha256": _sha(raw_annotations),
        }.items()
    ):
        raise ValueError("recording dataset source or annotation identity differs")
    raw_data = read_regular(root / "data.yaml", 64 * 1024, "recording data YAML")
    if raw_data != _encoded(_data_yaml()) or dataset["data_yaml_sha256"] != _sha(raw_data):
        raise ValueError("recording dataset training configuration differs")
    selected = _complete_samples(document)
    samples = dataset["samples"]
    if not isinstance(samples, list) or len(samples) != len(selected):
        raise ValueError("recording dataset sample inventory differs from reviews")
    omitted = [
        {"source_sequence": frame["source_sequence"], "split": frame["split"]}
        for frame in document["frames"]
        if frame["split"] not in ("train", "val")
    ]
    if canonical_json(dataset["omitted_frames"]) != canonical_json(omitted):
        raise ValueError("recording dataset omitted-frame inventory differs")
    expected_files = {"manifest.json", "source-manifest.json", "annotations.json", "data.yaml"}
    split_frames: Counter[str] = Counter()
    counts: dict[str, Counter[str]] = {split: Counter() for split in ("train", "val")}
    seen_crops: dict[str, str] = {}
    total_bytes = sum(len(raw) for raw in (raw_dataset, raw_source, raw_annotations, raw_data))
    file_hashes = {
        "manifest.json": _sha(raw_dataset),
        "source-manifest.json": _sha(raw_source),
        "annotations.json": _sha(raw_annotations),
        "data.yaml": _sha(raw_data),
    }
    total_pixels = 0
    for sample, review in zip(samples, selected, strict=True):
        if not isinstance(sample, dict) or set(sample) != _SAMPLE_FIELDS:
            raise ValueError("invalid recording dataset sample fields")
        sequence, split = review["source_sequence"], review["split"]
        paths = _paths(sequence, split)
        if (
            type(sample["source_sequence"]) is not int
            or sample["source_sequence"] != sequence
            or sample["split"] != split
            or any(sample[key] != value for key, value in paths.items())
        ):
            raise ValueError("recording dataset sample source/split/path differs")
        expected_files.update(paths.values())
        item = source["frames"][sequence - source.get("source_start_frame", 0)]
        original = read_regular(root / paths["source_image"], MAX_FRAME_BYTES, "dataset source PNG")
        crop = read_regular(root / paths["image"], MAX_FRAME_BYTES, "dataset crop PNG")
        label = read_regular(root / paths["label"], 64 * 1024, "dataset YOLO labels")
        width, height, pixels = _png(original)
        crop_width, crop_height, crop_pixels = _png(crop)
        source_hash, source_rgb = _sha(original), _sha(pixels)
        if (
            source_hash != item["sha256"]
            or source_rgb != item["rgb_sha256"]
            or (width, height) != (source["width"], source["height"])
        ):
            raise ValueError("dataset original PNG differs from recording source")
        _, expected_pixels = _png_bytes(width, height, pixels, region)
        if (crop_width, crop_height) != (
            region[2] - region[0],
            region[3] - region[1],
        ) or crop_pixels != expected_pixels:
            raise ValueError("dataset crop pixels do not match the reviewed source region")
        if label != _label(review, region):
            raise ValueError(
                "dataset YOLO labels differ from independent original-coordinate annotations"
            )
        image_rgb = _sha(crop_pixels)
        if image_rgb in seen_crops and seen_crops[image_rgb] != split:
            raise ValueError("identical cropped RGB leaked across train/val splits")
        seen_crops[image_rgb] = split
        category_counts = Counter(item["class_id"] for item in review["objects"])
        expected_values = {
            "source_image_sha256": source_hash,
            "source_rgb_sha256": source_rgb,
            "image_sha256": _sha(crop),
            "image_rgb_sha256": image_rgb,
            "label_sha256": _sha(label),
            "width": crop_width,
            "height": crop_height,
            "objects": len(review["objects"]),
            "class_counts": {name: category_counts[name] for name in RECORDING_DETECTION_CLASSES},
        }
        if (
            any(sample[key] != value for key, value in expected_values.items())
            or any(type(sample[key]) is not int for key in ("width", "height", "objects"))
            or not isinstance(sample["class_counts"], dict)
            or any(type(value) is not int for value in sample["class_counts"].values())
        ):
            raise ValueError("recording dataset sample hashes, dimensions or counts differ")
        split_frames[split] += 1
        counts[split].update(category_counts)
        total_bytes += len(original) + len(crop) + len(label)
        file_hashes.update(
            {
                paths["source_image"]: source_hash,
                paths["image"]: _sha(crop),
                paths["label"]: _sha(label),
            }
        )
        total_pixels += width * height + crop_width * crop_height
        if total_bytes > MAX_DATASET_BYTES or total_pixels > MAX_DATASET_PIXELS:
            raise ValueError("recording dataset exceeds its total pixel/byte budget")
    if actual != expected_files:
        raise ValueError("recording dataset contains extra or missing files")
    for relative, expected in file_hashes.items():
        current = read_regular(root / relative, MAX_FRAME_BYTES, "validated dataset file")
        if _sha(current) != expected:
            raise ValueError("recording dataset file changed during validation")
    if _inventory(root) != expected_files:
        raise ValueError("recording dataset file inventory changed during validation")
    return {
        "schema_version": 1,
        "validated": True,
        "scope": "authorized_recordings",
        "split_unit": "temporal_windows_development",
        "classes": list(RECORDING_DETECTION_CLASSES),
        "frames": len(samples),
        "split_frames": dict(split_frames),
        "class_counts": {
            split: {name: counts[split][name] for name in RECORDING_DETECTION_CLASSES}
            for split in ("train", "val")
        },
        "region": region,
        "session_id": source["session_id"],
        "source_sha256": source["source_sha256"],
        "annotations_sha256": _sha(raw_annotations),
        "manifest_sha256": _sha(raw_dataset),
        "source_manifest_sha256": document["manifest_sha256"],
        "omitted_frames": omitted,
        "omitted_pixels_materialized": False,
        "independent_session_evaluation": False,
    }
