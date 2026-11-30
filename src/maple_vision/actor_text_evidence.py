"""Source-bound local OCR words and lines, without identity or role inference.

Every current raw caption is retained, including low-confidence candidates.
This module does not select a person, recognize ownership, cache old text, or
recover a lost track. OCR success means the command and TSV were valid, not
that its text or its geometric body association is correct.
"""

from __future__ import annotations

import csv
import io
import math
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

import PIL
from PIL import Image, ImageOps

from .catalog import canonical_json, strict_json
from .recording_candidates import MAX_CANDIDATES, CandidatePairingConfig, pair_actor_candidates
from .scene import ImageFrame
from .state_estimation import _integer, _number, _observation_dict, _text
from .vision import VisualObservation

ACTOR_TEXT_EVIDENCE_ALGORITHM_VERSION = "source-bound-caption-lines-tesseract-v1"
MAX_FRAME_PIXELS = 8_388_608
MAX_TSV_BYTES = 8 * 1024 * 1024
MAX_TSV_ROWS = 4096
MAX_WORDS = 512
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_LANGUAGE = re.compile(r"[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*\Z")
_TSV_FIELDS = {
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
}


def _digest(value: object) -> str:
    return sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _hash_file(path: Path) -> dict[str, object]:
    digest = sha256()
    length = 0
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
            length += len(block)
    return {"path": str(path), "sha256": digest.hexdigest(), "bytes": length}


def actor_text_observation_sha256(observation: VisualObservation) -> str:
    if type(observation) is not VisualObservation:
        raise ValueError("actor text requires a VisualObservation")
    observation.__post_init__()
    return _digest(_observation_dict(observation))


@dataclass(frozen=True)
class ActorTextFrameContext:
    source_id: str
    source_sha256: str
    manifest_sha256: str
    source_sequence: int
    timestamp_ms: int
    frame_width: int
    frame_height: int
    frame_rgb_sha256: str
    observation_sha256: str

    def __post_init__(self) -> None:
        _text(self.source_id, "actor text source_id", 256)
        for name in ("source_sha256", "manifest_sha256", "frame_rgb_sha256", "observation_sha256"):
            if not isinstance(getattr(self, name), str) or not _SHA.fullmatch(getattr(self, name)):
                raise ValueError("invalid actor text " + name)
        for name in ("source_sequence", "timestamp_ms"):
            _integer(getattr(self, name), name, 0, 2**53 - 1)
        for name in ("frame_width", "frame_height"):
            _integer(getattr(self, name), name, 1, MAX_FRAME_PIXELS)
        if self.frame_width * self.frame_height > MAX_FRAME_PIXELS:
            raise ValueError("actor text frame exceeds pixel budget")

    def to_dict(self) -> dict[str, object]:
        return {"schema_version": 1, **asdict(self)}

    @classmethod
    def from_dict(cls, value: object) -> ActorTextFrameContext:
        fields = set(cls.__dataclass_fields__) | {"schema_version"}
        if (
            not isinstance(value, dict)
            or set(value) != fields
            or type(value["schema_version"]) is not int
            or value["schema_version"] != 1
        ):
            raise ValueError("invalid actor text frame context")
        return cls(**{key: item for key, item in value.items() if key != "schema_version"})


@dataclass(frozen=True)
class ActorTextEvidenceConfig:
    language: str = "eng"
    scale: int = 4
    border_pixels: int = 10
    psm: int = 6
    max_caption_crops: int = 16
    max_processed_pixels: int = 4_194_304
    timeout_seconds: float = 5.0

    def __post_init__(self) -> None:
        if (
            not isinstance(self.language, str)
            or len(self.language) > 128
            or not _LANGUAGE.fullmatch(self.language)
        ):
            raise ValueError("invalid actor text OCR language")
        languages = self.language.split("+")
        if len(set(languages)) != len(languages):
            raise ValueError("duplicate actor text OCR language")
        _integer(self.scale, "scale", 4, 4)
        _integer(self.border_pixels, "border_pixels", 10, 10)
        _integer(self.psm, "psm", 6, 6)
        _integer(self.max_caption_crops, "max_caption_crops", 1, 128)
        _integer(self.max_processed_pixels, "max_processed_pixels", 1, 16_777_216)
        object.__setattr__(
            self, "timeout_seconds", _number(self.timeout_seconds, "timeout_seconds", 0.1, 30)
        )

    def to_dict(self) -> dict[str, object]:
        return {"schema_version": 1, **asdict(self)}

    @classmethod
    def from_dict(cls, value: object) -> ActorTextEvidenceConfig:
        if (
            not isinstance(value, dict)
            or set(value) != set(cls().to_dict())
            or type(value["schema_version"]) is not int
            or value["schema_version"] != 1
        ):
            raise ValueError("invalid actor text evidence configuration")
        return cls(**{key: item for key, item in value.items() if key != "schema_version"})


def _run_command(arguments: list[str], *, data: bytes | None, timeout_seconds: float) -> bytes:
    environment = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    try:
        completed = subprocess.run(
            arguments,
            input=data,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
            shell=False,
            env=environment,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("actor text OCR command timed out") from exc
    except OSError as exc:
        raise ValueError("actor text OCR command could not execute") from exc
    if len(completed.stdout) > MAX_TSV_BYTES or len(completed.stderr) > MAX_TSV_BYTES:
        raise ValueError("actor text OCR output exceeded its byte budget")
    if completed.returncode:
        error = completed.stderr.decode("utf-8", errors="replace")[:500]
        raise ValueError(f"actor text OCR command failed ({completed.returncode}): {error}")
    return bytes(completed.stdout)


def _crop_bounds(
    frame: ImageFrame, bbox: tuple[float, float, float, float]
) -> tuple[int, int, int, int]:
    left, top, right, bottom = bbox
    if not 0 <= left < right <= frame.width or not 0 <= top < bottom <= frame.height:
        raise ValueError("caption bbox is outside the original frame")
    return math.floor(left), math.floor(top), math.ceil(right), math.ceil(bottom)


def _prepare_crop(
    frame: ImageFrame, bounds: tuple[int, int, int, int], config: ActorTextEvidenceConfig
) -> tuple[bytes, dict[str, object]]:
    left, top, right, bottom = bounds
    raw = b"".join(
        frame.pixels[(y * frame.width + left) * 3 : (y * frame.width + right) * 3]
        for y in range(top, bottom)
    )
    crop = Image.frombytes("RGB", (right - left, bottom - top), raw)
    scaled = crop.resize(
        (crop.width * config.scale, crop.height * config.scale), Image.Resampling.NEAREST
    )
    processed = ImageOps.expand(
        ImageOps.invert(scaled), border=config.border_pixels, fill=(255, 255, 255)
    )
    stream = io.BytesIO()
    processed.save(stream, format="PNG")
    png = stream.getvalue()
    return png, {
        "crop_bbox": list(bounds),
        "crop_rgb_sha256": sha256(raw).hexdigest(),
        "processed_width": processed.width,
        "processed_height": processed.height,
        "processed_rgb_sha256": sha256(processed.tobytes()).hexdigest(),
        "processed_png_sha256": sha256(png).hexdigest(),
        "processed_png_bytes": len(png),
    }


def _parse_lines(
    raw: bytes, bounds: tuple[int, int, int, int], config: ActorTextEvidenceConfig
) -> dict[str, Any]:
    if len(raw) > MAX_TSV_BYTES:
        raise ValueError("actor text TSV exceeds byte budget")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("actor text TSV is not UTF-8") from exc
    # Tesseract emits literal text fields, not CSV-escaped quoted strings.
    reader = csv.DictReader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE, strict=True)
    if (
        reader.fieldnames is None
        or set(reader.fieldnames) != _TSV_FIELDS
        or len(reader.fieldnames) != len(_TSV_FIELDS)
    ):
        raise ValueError("actor text TSV has missing, extra or duplicate columns")
    left, top, right, bottom = bounds
    pad, scale = config.border_pixels, config.scale
    width, height = (right - left) * scale + 2 * pad, (bottom - top) * scale + 2 * pad
    seen: set[tuple[int, ...]] = set()
    lines: dict[tuple[int, ...], dict[str, Any]] = {}
    words: list[dict[str, Any]] = []
    try:
        for row_number, row in enumerate(reader, 1):
            if (
                row_number > MAX_TSV_ROWS
                or set(row) != _TSV_FIELDS
                or any(value is None for value in row.values())
            ):
                raise ValueError("actor text TSV row malformed or row budget exceeded")
            numbers = {}
            for field in _TSV_FIELDS - {"conf", "text"}:
                if not re.fullmatch(r"[0-9]+", row[field]):
                    raise ValueError("actor text TSV has an invalid integer")
                numbers[field] = int(row[field])
            level = numbers["level"]
            hierarchy = tuple(
                numbers[key] for key in ("page_num", "block_num", "par_num", "line_num", "word_num")
            )
            if (
                not 1 <= level <= 5
                or any(value <= 0 for value in hierarchy[:level])
                or any(hierarchy[level:])
            ):
                raise ValueError("actor text TSV has malformed hierarchy")
            key = (level, *hierarchy[:level])
            if key in seen or (level > 1 and (level - 1, *hierarchy[: level - 1]) not in seen):
                raise ValueError("actor text TSV duplicate hierarchy or missing parent")
            seen.add(key)
            x, y, w, h = (numbers[k] for k in ("left", "top", "width", "height"))
            if not 0 <= x < x + w <= width or not 0 <= y < y + h <= height:
                raise ValueError("actor text TSV bbox is outside processed image")
            confidence = float(row["conf"])
            if not math.isfinite(confidence) or not -1 <= confidence <= 100:
                raise ValueError("actor text TSV confidence is invalid")
            value = row["text"]
            if len(value) > 4096 or any(
                ord(character) < 32 or ord(character) == 127 for character in value
            ):
                raise ValueError("actor text TSV text exceeds limits or contains controls")
            line_key = hierarchy[:4]
            in_content = pad <= x < x + w <= width - pad and pad <= y < y + h <= height - pad
            original_bbox = (
                [
                    left + (x - pad) / scale,
                    top + (y - pad) / scale,
                    left + (x + w - pad) / scale,
                    top + (y + h - pad) / scale,
                ]
                if in_content
                else None
            )
            if level == 4:
                lines[line_key] = {
                    "key": dict(
                        zip(("page_num", "block_num", "par_num", "line_num"), line_key, strict=True)
                    ),
                    "processed_bbox": [x, y, x + w, y + h],
                    "raw_tsv_text": value,
                    "bbox": original_bbox,
                    "coordinate_status": "inside_content"
                    if in_content
                    else "rejected_padding_overlap",
                    "word_indices": [],
                    "role": "unclassified",
                }
            if level != 5:
                continue
            line_box = lines[line_key]["processed_bbox"]
            if not (
                line_box[0] <= x < x + w <= line_box[2] and line_box[1] <= y < y + h <= line_box[3]
            ):
                raise ValueError("actor text TSV word bbox is outside its parent line")
            if len(words) >= MAX_WORDS:
                raise ValueError("actor text TSV word budget exceeded")
            words.append(
                {
                    "key": dict(
                        zip(
                            ("page_num", "block_num", "par_num", "line_num", "word_num"),
                            hierarchy,
                            strict=True,
                        )
                    ),
                    "text": value,
                    "confidence": confidence / 100 if confidence >= 0 else None,
                    "raw_confidence": confidence,
                    "processed_bbox": [x, y, x + w, y + h],
                    "bbox": original_bbox,
                    "coordinate_status": "inside_content"
                    if in_content
                    else "rejected_padding_overlap",
                    "text_status": "observed_unverified"
                    if in_content and confidence >= 0 and value.strip()
                    else "unknown",
                }
            )
            lines[line_key]["word_indices"].append(len(words) - 1)
    except (csv.Error, TypeError, OverflowError) as exc:
        raise ValueError("actor text TSV is malformed") from exc
    grouped = []
    for _, line in sorted(lines.items()):
        indices = sorted(line["word_indices"], key=lambda i: words[i]["key"]["word_num"])
        line["word_indices"] = indices
        line["text_parts"] = [words[i]["text"] for i in indices]
        line["display_text"] = " ".join(line["text_parts"])
        line["display_text_is_derived_word_join"] = True
        line["text_status"] = (
            "observed_unverified"
            if line["coordinate_status"] == "inside_content"
            and indices
            and all(words[i]["text_status"] == "observed_unverified" for i in indices)
            else "unknown"
        )
        boxes = [words[i]["bbox"] for i in indices]
        line["word_union_bbox"] = (
            [
                min(b[0] for b in boxes),
                min(b[1] for b in boxes),
                max(b[2] for b in boxes),
                max(b[3] for b in boxes),
            ]
            if boxes and all(b is not None for b in boxes)
            else None
        )
        grouped.append(line)
    observed = any(word["text_status"] == "observed_unverified" for word in words)
    rejected = any(item["coordinate_status"] != "inside_content" for item in [*words, *grouped])
    return {
        "words": words,
        "lines": grouped,
        "text_status": "unknown"
        if rejected
        else "observed_unverified"
        if observed
        else "blank_unknown",
        "rejected_word_count": sum(word["coordinate_status"] != "inside_content" for word in words),
    }


class ActorTextEvidenceExtractor:
    """One stateless frame extraction; constructor reads files but invokes no OCR."""

    def __init__(
        self, *, binary: Path, tessdata_dir: Path, config: ActorTextEvidenceConfig | None = None
    ) -> None:
        if config is not None and type(config) is not ActorTextEvidenceConfig:
            raise ValueError("invalid actor text configuration type")
        self._config = ActorTextEvidenceConfig.from_dict(
            (config or ActorTextEvidenceConfig()).to_dict()
        )
        self._config_json = canonical_json(self._config.to_dict())
        supplied, supplied_data = Path(binary), Path(tessdata_dir)
        if not supplied.is_absolute() or not supplied_data.is_absolute():
            raise ValueError("actor text requires explicit absolute binary and tessdata paths")
        self._binary, self._tessdata_dir = (
            supplied.resolve(strict=True),
            supplied_data.resolve(strict=True),
        )
        if (
            not self._binary.is_file()
            or not os.access(self._binary, os.X_OK)
            or not self._tessdata_dir.is_dir()
        ):
            raise ValueError("actor text needs a local executable and tessdata directory")
        if os.name == "nt" and self._binary.suffix.lower() != ".exe":
            raise ValueError("actor text Windows executable must be an exe")
        self._models = {
            language: self._tessdata_dir / (language + ".traineddata")
            for language in self._config.language.split("+")
        }
        if any(path.is_symlink() or not path.is_file() for path in self._models.values()):
            raise ValueError("actor text requires each explicit regular traineddata file")
        self._runtime_json = canonical_json(self._runtime_files())
        self._identity_json = canonical_json(
            {
                "algorithm_version": ACTOR_TEXT_EVIDENCE_ALGORITHM_VERSION,
                "config": self._config.to_dict(),
                "config_sha256": _digest(self._config.to_dict()),
                "runtime_files": strict_json(self._runtime_json),
                "pillow_version": PIL.__version__,
                "native_ocr": {
                    "oem": 1,
                    "output": "tessedit_create_tsv=1",
                    "text_output": "tessedit_create_txt=0",
                    "environment_overrides": {"OMP_THREAD_LIMIT": "1"},
                    "dynamic_library_attestation": False,
                },
                "preprocessing": {
                    "crop": "floor_left_top_ceil_right_bottom_strict_in_bounds",
                    "scale": 4,
                    "resampling": "nearest",
                    "inversion": "rgb_255_minus_value",
                    "border_processed_pixels": 10,
                    "border_rgb": [255, 255, 255],
                },
                "text_normalization": "none",
                "expected_name_hints": False,
                "roles_inferred": False,
                "cross_frame_text_cache": False,
                "max_raw_geometry_candidates": MAX_CANDIDATES,
                "geometry_config": CandidatePairingConfig(min_confidence=0.0).to_dict(),
            }
        )

    @property
    def config(self) -> ActorTextEvidenceConfig:
        return ActorTextEvidenceConfig.from_dict(self._config.to_dict())

    @property
    def identity_metadata(self) -> dict[str, Any]:
        value = strict_json(self._identity_json)
        assert isinstance(value, dict)
        return value

    def _runtime_files(self) -> dict[str, object]:
        return {
            "binary": _hash_file(self._binary),
            "tessdata_dir": str(self._tessdata_dir),
            "traineddata": {
                language: _hash_file(path) for language, path in sorted(self._models.items())
            },
        }

    def _check_runtime(self) -> None:
        if (
            type(self._config) is not ActorTextEvidenceConfig
            or canonical_json(self._config.to_dict()) != self._config_json
        ):
            raise ValueError("actor text runtime configuration changed")
        try:
            valid = (
                self._binary.is_file()
                and not self._binary.is_symlink()
                and os.access(self._binary, os.X_OK)
                and all(not path.is_symlink() and path.is_file() for path in self._models.values())
                and canonical_json(self._runtime_files()) == self._runtime_json
            )
        except OSError as exc:
            raise ValueError("actor text runtime files changed or unavailable") from exc
        if not valid:
            raise ValueError("actor text runtime files changed")

    def extract(
        self,
        frame: ImageFrame,
        observation: VisualObservation,
        *,
        source_context: ActorTextFrameContext,
    ) -> dict[str, Any]:
        if type(frame) is not ImageFrame or type(source_context) is not ActorTextFrameContext:
            raise ValueError("actor text requires a frame and explicit frame context")
        frame.__post_init__()
        source_context.__post_init__()
        observation_hash = actor_text_observation_sha256(observation)
        actual = (
            observation.source_id,
            frame.sequence,
            frame.timestamp_ms,
            frame.width,
            frame.height,
            sha256(frame.pixels).hexdigest(),
            observation_hash,
        )
        expected = (
            source_context.source_id,
            source_context.source_sequence,
            source_context.timestamp_ms,
            source_context.frame_width,
            source_context.frame_height,
            source_context.frame_rgb_sha256,
            source_context.observation_sha256,
        )
        if (
            actual != expected
            or observation.sequence != frame.sequence
            or observation.timestamp_ms != frame.timestamp_ms
        ):
            raise ValueError("actor text source, frame or observation binding differs")
        self._check_runtime()
        geometry_budget_ok = len(observation.detections) <= MAX_CANDIDATES
        if geometry_budget_ok:
            pairing = pair_actor_candidates(
                observation.detections, config=CandidatePairingConfig(min_confidence=0.0)
            )
        else:
            caption_indices = [
                i
                for i, detection in enumerate(observation.detections)
                if detection.class_id == "actor_caption"
            ]
            pairing = {
                "status": "budget_unknown",
                "player_indices": [
                    i
                    for i, detection in enumerate(observation.detections)
                    if detection.class_id == "player"
                ],
                "caption_indices": caption_indices,
                "relations": [],
                "caption_competition": [
                    {"caption_index": i, "candidate_player_indices": None} for i in caption_indices
                ],
                "identity_verified": False,
                "ocr_performed": False,
            }
        relations = {
            r["caption_index"]: r["player_index"]
            for r in pairing["relations"]
            if r["status"] == "spatial_hypothesis"
        }
        captions = []
        requested_pixels = 0
        for item in pairing["caption_competition"]:
            index = item["caption_index"]
            detection = observation.detections[index]
            record: dict[str, Any] = {
                "caption_index": index,
                "bbox": list(detection.bbox),
                "confidence": detection.confidence,
                "candidate_player_indices": item["candidate_player_indices"],
                "associated_player_index": relations.get(index),
                "association_status": "spatial_hypothesis" if index in relations else "unknown",
                "crop_bbox": None,
                "crop_error": None,
                "ocr_status": "not_run",
                "ocr_operational_success": False,
                "tsv_valid": None,
                "text_status": "unknown",
                "text_correctness": "unverified",
                "words": [],
                "lines": [],
                "raw_tsv": None,
                "raw_tsv_sha256": None,
            }
            try:
                bounds = _crop_bounds(frame, detection.bbox)
                record["crop_bbox"] = list(bounds)
                requested_pixels += (
                    (bounds[2] - bounds[0]) * self._config.scale + 2 * self._config.border_pixels
                ) * ((bounds[3] - bounds[1]) * self._config.scale + 2 * self._config.border_pixels)
            except ValueError as exc:
                record["crop_error"] = str(exc)
                record["ocr_status"] = "invalid_crop"
            captions.append(record)
        budget_ok = (
            geometry_budget_ok
            and len(captions) <= self._config.max_caption_crops
            and requested_pixels <= self._config.max_processed_pixels
        )
        result: dict[str, Any] = {
            "schema_version": 1,
            "kind": "actor_text_evidence",
            "algorithm_version": ACTOR_TEXT_EVIDENCE_ALGORITHM_VERSION,
            "source_context": source_context.to_dict(),
            "manifest_hash_basis": "raw_manifest_bytes",
            "frame_rgb_sha256": actual[5],
            "observation_sha256": observation_hash,
            "observation": _observation_dict(observation),
            "source_id": observation.source_id,
            "source_sequence": frame.sequence,
            "timestamp_ms": frame.timestamp_ms,
            "identity_metadata": self.identity_metadata,
            "identity_metadata_sha256": sha256(self._identity_json.encode("utf-8")).hexdigest(),
            "geometry": pairing,
            "geometry_scope": "raw_candidates_without_ocr_or_identity",
            "caption_candidates": captions,
            "budget": {
                "requested_crops": len(captions),
                "requested_processed_pixels": requested_pixels,
                "max_caption_crops": self._config.max_caption_crops,
                "max_processed_pixels": self._config.max_processed_pixels,
                "raw_detection_count": len(observation.detections),
                "max_raw_geometry_candidates": MAX_CANDIDATES,
                "within_budget": budget_ok,
            },
            "metadata_calls": 0,
            "ocr_calls": 0,
            "processed_pixels": 0,
            "engine_version": None,
            "engine_version_output_sha256": None,
            "status": "completed",
            "text_correctness": "unverified",
            "read_only": True,
            "actionable": False,
            "identity_verified": False,
            "owner_identity_verified": False,
            "roles_inferred": False,
            "action_execution": "none",
        }
        if not budget_ok:
            result["status"] = "budget_unknown"
            for record in captions:
                record["ocr_status"] = "budget_unknown"
            self._check_runtime()
            return result
        if not any(record["crop_bbox"] is not None for record in captions):
            result["status"] = "no_captions" if not captions else "invalid_crops"
            self._check_runtime()
            return result
        try:
            self._check_runtime()
            result["metadata_calls"] = 1
            try:
                banner = _run_command(
                    [str(self._binary), "--version"],
                    data=None,
                    timeout_seconds=self._config.timeout_seconds,
                )
            finally:
                self._check_runtime()
            version = banner.decode("utf-8").splitlines()[0] if banner else ""
            if not version.lower().startswith("tesseract "):
                raise ValueError("actor text executable did not identify itself as Tesseract")
            result["engine_version"], result["engine_version_output_sha256"] = (
                version,
                sha256(banner).hexdigest(),
            )
        except (ValueError, UnicodeDecodeError) as exc:
            self._check_runtime()
            result["status"], result["runtime_error"] = "metadata_failed", str(exc)
            return result
        for record in captions:
            if record["crop_bbox"] is None:
                continue
            bounds = (
                record["crop_bbox"][0],
                record["crop_bbox"][1],
                record["crop_bbox"][2],
                record["crop_bbox"][3],
            )
            png, processed = _prepare_crop(frame, bounds, self._config)
            record.update(processed)
            arguments = [
                str(self._binary),
                "stdin",
                "stdout",
                "--oem",
                "1",
                "-l",
                self._config.language,
                "--psm",
                str(self._config.psm),
                "--tessdata-dir",
                str(self._tessdata_dir),
                "-c",
                "tessedit_create_tsv=1",
                "-c",
                "tessedit_create_txt=0",
            ]
            record["native_argv"] = arguments
            self._check_runtime()
            result["ocr_calls"] += 1
            result["processed_pixels"] += (
                (bounds[2] - bounds[0]) * self._config.scale + 2 * self._config.border_pixels
            ) * ((bounds[3] - bounds[1]) * self._config.scale + 2 * self._config.border_pixels)
            try:
                try:
                    raw = _run_command(
                        arguments, data=png, timeout_seconds=self._config.timeout_seconds
                    )
                finally:
                    self._check_runtime()
                record["ocr_operational_success"] = True
                record["raw_tsv_sha256"] = sha256(raw).hexdigest()
                record["raw_tsv"] = raw.decode("utf-8")
                record.update(_parse_lines(raw, bounds, self._config))
                record["tsv_valid"], record["ocr_status"] = True, "success"
            except (ValueError, UnicodeDecodeError) as exc:
                self._check_runtime()
                record["tsv_valid"] = False if record["ocr_operational_success"] else None
                record["ocr_status"] = (
                    "invalid_tsv" if record["ocr_operational_success"] else "command_failed"
                )
                record["error"] = str(exc)
        if any(record["ocr_status"] != "success" for record in captions):
            result["status"] = "partial_failure"
        self._check_runtime()
        return result
