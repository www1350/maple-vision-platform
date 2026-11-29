"""Independent self-authored oracle for the finite position input contract.

``prepare`` creates three reviewed train views and two separate-source val views.
``native`` performs one five-epoch engineering fit in a create-only directory.
It observes the actual model, loss and metric boundaries without modifying them.
This is not a real-recording experiment, candidate selection or promotion gate.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import subprocess
import sys
from collections import Counter
from contextlib import ExitStack
from fractions import Fraction
from functools import wraps
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

SLOTS = ("center", "nw", "ne", "sw", "se")
CONTRACT = "project_canvas320_position_v1"
STAGES = ("train", "epoch_validation", "final_validation")
EPOCHS = 5


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def write_json(path: Path, value: Any) -> None:
    with path.open("x", encoding="utf-8") as stream:
        stream.write(canonical(value) + "\n")


def inventory(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): sha(path.read_bytes())
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def oracle_padding(width: int, height: int, slot: str) -> tuple[int, int]:
    """Author the mathematical contract without calling any production geometry."""
    if type(width) is not int or type(height) is not int:
        raise ValueError("oracle dimensions must be integers")
    if not 1 <= width <= 320 or not 1 <= height <= 320 or slot not in SLOTS:
        raise ValueError("oracle geometry is outside its fixed contract")
    sx, sy = 320 - width, 320 - height
    center_x, center_y = sx // 2, sy // 2
    placements = (
        (center_x, center_y),
        (max(0, center_x - 32), max(0, center_y - 32)),
        (min(sx, center_x + 32), max(0, center_y - 32)),
        (max(0, center_x - 32), min(sy, center_y + 32)),
        (min(sx, center_x + 32), min(sy, center_y + 32)),
    )
    return placements[SLOTS.index(slot)]


def oracle_pixels(crop: np.ndarray, slot: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    height, width, channels = crop.shape
    if channels != 3 or crop.dtype != np.uint8:
        raise ValueError("oracle expects RGB uint8 pixels")
    left, top = oracle_padding(width, height, slot)
    canvas = np.full((320, 320, 3), 114, dtype=np.uint8)
    canvas[top : top + height, left : left + width] = crop
    model = np.asarray(Image.fromarray(canvas).resize((512, 512), Image.Resampling.BILINEAR))
    tensor = np.ascontiguousarray(model.transpose(2, 0, 1), dtype=np.float32)
    tensor /= np.float32(255)
    return canvas, model, tensor


def oracle_targets(
    objects: list[dict[str, Any]], region: list[int], slot: str
) -> list[dict[str, Any]]:
    """Exact rational projection of the independently authored original boxes."""
    left, top, right, bottom = region
    px, py = oracle_padding(right - left, bottom - top, slot)
    projected = []
    for item in objects:
        x1, y1, x2, y2 = item["bbox"]
        box = [
            Fraction(value * 8, 5)
            for value in (x1 - left + px, y1 - top + py, x2 - left + px, y2 - top + py)
        ]
        normalized = [
            (box[0] + box[2]) / 1024,
            (box[1] + box[3]) / 1024,
            (box[2] - box[0]) / 512,
            (box[3] - box[1]) / 512,
        ]
        projected.append(
            {
                "object_id": item["object_id"],
                "class_id": item["class_id"],
                "class_index": ("player", "actor_caption").index(item["class_id"]),
                "source_bbox": item["bbox"],
                "canonical_bbox": [float(value) for value in box],
                "normalized_xywh": [float(value) for value in normalized],
            }
        )
    return projected


def oracle_slot(base_id: str, epoch: int) -> str:
    return SLOTS[(epoch + int(base_id[:8], 16) % 5) % 5]


def _objects(region: list[int], kind: str) -> list[dict[str, Any]]:
    left, top, right, bottom = region
    if kind == "empty":
        return []
    if kind == "body_only":
        return [{"object_id": "body", "class_id": "player", "bbox": [left, top, left + 1, top + 1]}]
    return [
        {
            "object_id": "body_a",
            "class_id": "player",
            "bbox": [left + 5, top + 3, left + 25, top + 28],
        },
        {
            "object_id": "caption_a",
            "class_id": "actor_caption",
            "bbox": [left, top + 29, left + 32, top + 36],
        },
        {
            "object_id": "body_b",
            "class_id": "player",
            "bbox": [right - 23, bottom - 35, right, bottom - 8],
        },
        {
            "object_id": "caption_b",
            "class_id": "actor_caption",
            "bbox": [right - 38, bottom - 7, right, bottom],
        },
    ]


def prepare_fixture(output: Path) -> dict[str, Any]:
    """Create this script's authored pixels and labels; no model import or call."""
    import yaml

    from maple_vision.recording_collection import create_recording_collection
    from maple_vision.recordings import import_recording

    if output.exists():
        raise FileExistsError(output)
    output.mkdir(parents=True)
    references, groups, selections, bindings, authored = [], [], [], [], {}
    cases = (
        ("train", [7, 9, 192, 110], ("paired", "body_only", "empty")),
        ("val", [11, 13, 206, 124], ("paired", "empty")),
    )
    for source_index, (split, region, kinds) in enumerate(cases):
        reference_id = f"oracle_source_{source_index}"
        directory = output / reference_id
        images = directory / "pngs"
        images.mkdir(parents=True)
        rows = []
        for sequence, kind in enumerate(kinds):
            yy, xx = np.indices((150, 230))
            pixels = np.stack(
                (
                    (xx * 3 + yy + source_index * 37 + sequence * 11) % 256,
                    (xx + yy * 5 + source_index * 29 + sequence * 19) % 256,
                    (xx * 7 + yy * 3 + source_index * 17 + sequence * 23) % 256,
                ),
                axis=-1,
            ).astype(np.uint8)
            image = Image.fromarray(pixels)
            draw = ImageDraw.Draw(image)
            objects = _objects(region, kind)
            for index, item in enumerate(objects):
                x1, y1, x2, y2 = item["bbox"]
                draw.rectangle(
                    (x1, y1, x2 - 1, y2 - 1),
                    fill=(230, 35 + index * 15, 70)
                    if item["class_id"] == "player"
                    else (30, 80 + index * 15, 240),
                )
            image.save(images / f"{sequence:04d}.png")
            rows.append(
                {
                    "source_sequence": sequence,
                    "split": "excluded",
                    "complete_classes": ["player", "actor_caption"],
                    "objects": objects,
                    "associations": [
                        {"player_id": "body_a", "caption_id": "caption_a"},
                        {"player_id": "body_b", "caption_id": "caption_b"},
                    ]
                    if kind == "paired"
                    else [],
                    "association_coverage": "partial" if kind == "body_only" else "complete",
                    "note": f"Self-authored {kind}; no real recording pixels",
                }
            )
        recording = directory / "recording"
        import_recording(
            images,
            recording,
            source_uri=f"urn:test:position-canvas-oracle:{source_index}",
            permission="explicit_permission",
            license="Self-authored engineering fixture",
            fps=20,
        )
        source_raw = (recording / "manifest.json").read_bytes()
        source = json.loads(source_raw)
        for row, frame in zip(rows, source["frames"], strict=True):
            row["frame_rgb_sha256"] = frame["rgb_sha256"]
        annotations = {
            "schema_version": 1,
            "kind": "recording_detection_annotations",
            "domain": "authorized_recordings",
            "reviewer": "independent-position-canvas-fixture-author",
            "session_id": source["session_id"],
            "source_sha256": source["source_sha256"],
            "manifest_sha256": sha(canonical(source).encode()),
            "region": region,
            "frames": rows,
        }
        annotation_path = directory / "annotations.json"
        write_json(annotation_path, annotations)
        references.append(
            {
                "reference_id": reference_id,
                "kind": "recording_reference",
                "source_sha256": source["source_sha256"],
                "session_id": source["session_id"],
                "source_manifest_sha256": sha(canonical(source).encode()),
                "source_manifest_file_sha256": sha(source_raw),
                "annotations_sha256": sha(annotation_path.read_bytes()),
                "dataset_manifest_sha256": None,
                "previous_use": ["reference_only"],
            }
        )
        groups.append(
            {
                "group_id": f"oracle_group_{source_index}",
                "source_sha256s": [source["source_sha256"]],
                "split": split,
                "reason": "Independent authored source fixture; development engineering only",
                "reviewer": "independent-position-canvas-fixture-author",
            }
        )
        selections.append(
            {
                "reference_id": reference_id,
                "source_sequences": list(range(len(rows))),
                "omission_reason": "All authored fixture frames selected",
            }
        )
        bindings.append(
            {
                "reference_id": reference_id,
                "path": str(recording),
                "annotations": str(annotation_path),
            }
        )
        for row in rows:
            base_id = sha(
                canonical(
                    {
                        "source_sha256": source["source_sha256"],
                        "source_sequence": row["source_sequence"],
                        "region": region,
                    }
                ).encode()
            )
            authored[base_id] = {
                "base_sample_id": base_id,
                "reference_id": reference_id,
                "split": split,
                "source_sequence": row["source_sequence"],
                "original_image": str(
                    (images / f"{row['source_sequence']:04d}.png").relative_to(output)
                ),
                "region": region,
                "source_review": row,
            }
    write_json(
        output / "assignment.json",
        {
            "schema_version": 1,
            "kind": "recording_collection_assignment",
            "scope": "development",
            "split_unit": "source_groups_development",
            "classes": ["player", "actor_caption"],
            "reviewer": "independent-position-canvas-fixture-author",
            "references": references,
            "source_groups": groups,
            "selections": selections,
            "independent_session_evaluation": False,
        },
    )
    write_json(
        output / "bindings.json",
        {"schema_version": 1, "kind": "recording_collection_bindings", "references": bindings},
    )
    create_recording_collection(
        output / "assignment.json", output / "bindings.json", output / "collection"
    )
    config = yaml.safe_load((Path(__file__).parents[1] / "configs/tiny-yolo.yaml").read_text())
    config["nc"] = 2
    (output / "model.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    result = {
        "schema_version": 1,
        "kind": "independent_position_canvas_fixture",
        "scope": "self_authored_engineering_only",
        "input_contract": CONTRACT,
        "train_base_frames": 3,
        "val_base_frames": 2,
        "epochs": EPOCHS,
        "batch": 2,
        "nominal_batch_size": 2,
        "expected_train_exposures": 15,
        "expected_optimizer_updates": 10,
        "expected_epoch_val_exposures": 10,
        "expected_final_val_exposures": 2,
        "seed": 29,
        "authored": authored,
        "files": inventory(output),
        "real_recording_pixels_used": False,
        "native_training_started": False,
    }
    write_json(output / "fixture.json", result)
    return result


def load_oracles(root: Path) -> dict[tuple[str, str], dict[str, Any]]:
    fixture = json.loads((root / "fixture.json").read_bytes())
    for relative, digest in fixture["files"].items():
        if sha((root / relative).read_bytes()) != digest:
            raise ValueError(f"authored fixture changed: {relative}")
    result = {}
    for base_id, sample in fixture["authored"].items():
        with Image.open(root / sample["original_image"]) as original:
            full = np.asarray(original.convert("RGB"))
        left, top, right, bottom = sample["region"]
        crop = full[top:bottom, left:right]
        for slot in SLOTS if sample["split"] == "train" else ("center",):
            canvas, rgb, tensor = oracle_pixels(crop, slot)
            result[base_id, slot] = {
                "sample": sample,
                "canvas": canvas,
                "rgb": rgb,
                "tensor": tensor,
                "targets": oracle_targets(
                    sample["source_review"]["objects"], sample["region"], slot
                ),
            }
    return result


def assert_derived_oracle(root: Path, derived: Path) -> dict[str, Any]:
    """Check saved variants against original authored pixels and integer boxes."""
    oracles = load_oracles(root)
    manifest = json.loads((derived / "manifest.json").read_bytes())
    if manifest["schema_version"] != 2 or manifest["contract"] != CONTRACT:
        raise ValueError("new explicit input contract was not retained")
    seen = set()
    for variant in manifest["variants"]:
        key = (variant["base_sample_id"], variant["slot_id"])
        if key in seen or key not in oracles:
            raise ValueError("variant duplicates or unknown authored base")
        seen.add(key)
        wanted = oracles[key]
        with Image.open(derived / variant["image"]) as image:
            np.testing.assert_array_equal(np.asarray(image), wanted["rgb"])
        assert variant["canvas_rgb_sha256"] == sha(wanted["canvas"].tobytes())
        assert variant["image_rgb_sha256"] == sha(wanted["rgb"].tobytes())
        assert variant["float32_tensor_sha256"] == sha(wanted["tensor"].tobytes())
        assert len(variant["targets"]) == len(wanted["targets"])
        for actual, target in zip(variant["targets"], wanted["targets"], strict=True):
            for name in ("object_id", "class_id", "class_index", "source_bbox"):
                assert actual[name] == target[name]
            np.testing.assert_allclose(
                actual["canonical_bbox"], target["canonical_bbox"], rtol=0, atol=1e-12
            )
            np.testing.assert_allclose(
                actual["normalized_xywh"], target["normalized_xywh"], rtol=0, atol=1e-15
            )
    assert seen == set(oracles)
    assert len(manifest["samples"]) == len(manifest["base_samples"]) == 5
    assert len(seen) == 17
    return {"passed": True, "base_frames": 5, "variants_checked": len(seen)}


def verify_legacy_bytes(root: Path, legacy_source: Path, current_source: Path) -> dict[str, Any]:
    """Compare original default output bytes across two source checkouts.

    Implementation file hashes truthfully differ after adding the new branch;
    only that manifest metadata is removed for semantic comparison. Every PNG,
    label, data file, original default sample identity and other field is exact.
    """
    outputs = []
    for label, source in (("legacy", legacy_source), ("current", current_source)):
        output = root / f"legacy-byte-control-{label}"
        if output.exists():
            raise FileExistsError(output)
        env = {**os.environ, "PYTHONPATH": str(source)}
        command = (
            "from pathlib import Path; "
            "from maple_vision.recording_canvas_inputs import "
            "materialize_collection_canvas_inputs; "
            "import sys; materialize_collection_canvas_inputs(Path(sys.argv[1]),Path(sys.argv[2]))"
        )
        completed = subprocess.run(
            [sys.executable, "-c", command, str(root / "collection"), str(output)],
            env=env,
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        (root / f"legacy-byte-control-{label}.log").write_text(
            completed.stdout + completed.stderr, encoding="utf-8"
        )
        if completed.returncode:
            raise RuntimeError(f"legacy control {label} exited {completed.returncode}")
        outputs.append(output)
    original, current = [inventory(path) for path in outputs]
    assert set(original) == set(current)
    data_files = set(original) - {"manifest.json"}
    assert all(original[name] == current[name] for name in data_files)
    manifests = [json.loads((path / "manifest.json").read_bytes()) for path in outputs]
    implementation = [item.pop("implementation_sha256") for item in manifests]
    assert manifests[0] == manifests[1]
    result = {
        "passed": True,
        "default_contract": "project_canvas320_v1",
        "byte_identical_non_manifest_files": len(data_files),
        "manifest_equal_except_truthful_implementation_hashes": True,
        "implementation_sha256": implementation,
        "native_training_invocations": 0,
    }
    write_json(root / "legacy-byte-control.json", result)
    return result


def run_native(root: Path) -> dict[str, Any]:
    """Run exactly one fit; persist boundary observations even when it fails."""
    import torch

    import maple_vision.recording_canvas_runtime as runtime
    from maple_vision.recording_training import train_recording_collection_yolo
    from maple_vision.training import _offline_runtime

    training = root / "training"
    if training.exists() or (root / "native-start.json").exists():
        raise FileExistsError("this fixture already has a native attempt")
    oracles = load_oracles(root)
    state: dict[str, Any] = {"stage": None, "epoch": None}
    observed: dict[str, Any] = {
        "schema_version": 1,
        "kind": "independent_position_actual_native_observations",
        "scope": "self_authored_engineering_only",
        "network": {stage: [] for stage in STAGES},
        "target_batches": {stage: [] for stage in STAGES},
        "loss_batches": [],
        "base_batches": [],
        "training_invocations": 1,
        "real_recording_pixels_used": False,
    }
    source_root = Path(runtime.__file__).parent
    source_names = (
        "recording_canvas_inputs.py",
        "recording_canvas_runtime.py",
        "recording_source_canvas.py",
        "recording_training.py",
        "training.py",
    )
    source_binding = {name: sha((source_root / name).read_bytes()) for name in source_names}
    write_json(
        root / "native-start.json",
        {
            "training_invocations": 1,
            "epochs": 5,
            "train_base_frames": 3,
            "batch": 2,
            "seed": 29,
            "fixture_sha256": sha((root / "fixture.json").read_bytes()),
            "model_config_sha256": sha((root / "model.yaml").read_bytes()),
            "independent_verifier_sha256": sha(Path(__file__).read_bytes()),
            "implementation_sha256": source_binding,
        },
    )
    with _offline_runtime(root / "inspect-native"):
        validator_class = importlib.import_module("ultralytics.engine.validator").BaseValidator
        metric_class = importlib.import_module(
            "ultralytics.models.yolo.detect.val"
        ).DetectionValidator
        detection_class = importlib.import_module("ultralytics.nn.tasks").DetectionModel
    original_factory = runtime.build_canvas_input_trainer
    original_validation = validator_class.__call__
    original_metrics = metric_class.update_metrics
    original_loss = detection_class.loss

    def identities(batch: dict[str, Any], stage: str) -> list[tuple[str, str]]:
        names = [Path(name).stem for name in batch["im_file"]]
        slots = [
            oracle_slot(name, state["epoch"]) if stage == "train" else "center" for name in names
        ]
        keys = list(zip(names, slots, strict=True))
        assert len(keys) == len(set(keys))
        assert all(key in oracles for key in keys)
        return keys

    def inspect_targets(batch: dict[str, Any], stage: str, *, loss: bool = False) -> dict[str, Any]:
        keys = identities(batch, stage)
        classes = batch["cls"].detach().cpu().numpy()
        boxes = batch["bboxes"].detach().cpu().numpy()
        indices = batch["batch_idx"].detach().cpu().numpy()
        assert classes.shape == (len(classes), 1)
        assert boxes.shape == (len(classes), 4)
        assert indices.shape == (len(classes),)
        assert np.all(indices == np.floor(indices))
        assert np.all((indices >= 0) & (indices < len(keys)))
        samples = []
        for index, key in enumerate(keys):
            wanted = oracles[key]
            assert wanted["sample"]["split"] == ("train" if stage == "train" else "val")
            target = wanted["targets"]
            wanted_classes = np.asarray(
                [[item["class_index"]] for item in target], dtype=np.float32
            )
            wanted_classes = wanted_classes.reshape((-1, 1))
            wanted_boxes = np.asarray(
                [item["normalized_xywh"] for item in target], dtype=np.float32
            )
            wanted_boxes = wanted_boxes.reshape((-1, 4))
            selection = indices == index
            np.testing.assert_array_equal(classes[selection], wanted_classes)
            np.testing.assert_allclose(boxes[selection], wanted_boxes, rtol=0, atol=2e-7)
            samples.append(
                {
                    "base_sample_id": key[0],
                    "slot_id": key[1],
                    "classes": classes[selection].tolist(),
                    "bboxes": boxes[selection].tolist(),
                }
            )
        receipt = {
            "epoch_index": state["epoch"] if stage == "train" else None,
            "samples": samples,
            "cls_sha256": sha(np.ascontiguousarray(classes, dtype="<f4").tobytes()),
            "bboxes_sha256": sha(np.ascontiguousarray(boxes, dtype="<f4").tobytes()),
            "batch_idx_sha256": sha(np.ascontiguousarray(indices, dtype="<f4").tobytes()),
            "batch_idx": indices.tolist(),
        }
        if not loss:
            observed["target_batches"][stage].append(receipt)
        return receipt

    def native_forward(module: Any, args: tuple[Any, ...]) -> None:
        if not isinstance(module, detection_class) or not args:
            return
        payload = args[0]
        if isinstance(payload, dict):
            stage, tensor = "train", payload["img"]
            keys = identities(payload, stage)
            inspect_targets(payload, stage)
        elif state["stage"] is not None:
            stage, tensor, keys = state["stage"], payload, None
            if not torch.count_nonzero(tensor):
                return  # Native backend zero warmup is not a source observation.
        else:
            return
        assert tensor.dtype == torch.float32 and tensor.device.type == "cpu"
        assert tuple(tensor.shape[1:]) == (3, 512, 512)
        for index, actual in enumerate(tensor.detach().contiguous().numpy()):
            if keys is None:
                matches = [
                    key
                    for key, wanted in oracles.items()
                    if wanted["sample"]["split"] == "val"
                    and np.array_equal(actual, wanted["tensor"])
                ]
                assert len(matches) == 1
                key = matches[0]
            else:
                key = keys[index]
            np.testing.assert_array_equal(actual, oracles[key]["tensor"])
            observed["network"][stage].append(
                {
                    "base_sample_id": key[0],
                    "slot_id": key[1],
                    "epoch_index": state["epoch"] if stage == "train" else None,
                    "float32_chw_sha256": sha(actual.tobytes()),
                }
            )

    def instrumented_factory(derived_root: Path, receipt: dict[str, Any]) -> Any:
        trainer = original_factory(derived_root, receipt)
        original_preprocess = trainer.preprocess_batch

        @wraps(original_preprocess)
        def preprocess(self: Any, batch: dict[str, Any]) -> dict[str, Any]:
            state["epoch"] = self.epoch
            observed["base_batches"].append(
                {
                    "epoch_index": self.epoch,
                    "base_sample_ids": [Path(p).stem for p in batch["im_file"]],
                }
            )
            return original_preprocess(self, batch)

        trainer.preprocess_batch = preprocess
        return trainer

    @wraps(original_validation)
    def validation(self: Any, trainer: Any = None, model: Any = None, **kwargs: Any) -> Any:
        previous = state["stage"]
        state["stage"] = "epoch_validation" if trainer is not None else "final_validation"
        try:
            return original_validation(self, trainer=trainer, model=model, **kwargs)
        finally:
            state["stage"] = previous

    @wraps(original_metrics)
    def metric_targets(self: Any, predictions: Any, batch: dict[str, Any]) -> Any:
        inspect_targets(batch, "epoch_validation" if self.training else "final_validation")
        return original_metrics(self, predictions, batch)

    @wraps(original_loss)
    def loss(self: Any, batch: dict[str, Any], preds: Any = None) -> Any:
        receipt = inspect_targets(batch, "train", loss=True) if self.training else None
        result = original_loss(self, batch, preds)
        if receipt is not None:
            total, components = result
            assert torch.isfinite(total).all()
            assert all(torch.isfinite(value).all() for value in components.values())
            observed["loss_batches"].append(
                {**receipt, "total_loss": total.detach().cpu().tolist(), "finite": True}
            )
        return result

    with ExitStack() as stack:
        stack.enter_context(
            patch.object(runtime, "build_canvas_input_trainer", instrumented_factory)
        )
        stack.enter_context(patch.object(validator_class, "__call__", validation))
        stack.enter_context(patch.object(metric_class, "update_metrics", metric_targets))
        stack.enter_context(patch.object(detection_class, "loss", loss))
        hook = torch.nn.modules.module.register_module_forward_pre_hook(native_forward)
        try:
            result = train_recording_collection_yolo(
                root / "collection",
                training,
                root / "model.yaml",
                epochs=EPOCHS,
                image_size=512,
                batch=2,
                nominal_batch_size=2,
                seed=29,
                threads=2,
                input_contract=CONTRACT,
            )
        finally:
            hook.remove()
            write_json(root / "native-observations.json", observed)
    assert result["training_progress"]["optimizer_steps"] == 10
    assert result["training_progress"]["epochs_completed"] == 5
    assert source_binding == {name: sha((source_root / name).read_bytes()) for name in source_names}
    expected_train = {
        (key[0], epoch, oracle_slot(key[0], epoch))
        for key, value in oracles.items()
        if value["sample"]["split"] == "train"
        for epoch in range(5)
    }
    actual_train = Counter(
        (item["base_sample_id"], item["epoch_index"], item["slot_id"])
        for item in observed["network"]["train"]
    )
    assert actual_train == Counter({key: 1 for key in expected_train})
    for stage, repetitions in (("epoch_validation", 5), ("final_validation", 1)):
        expected_val = {
            key[0]: repetitions
            for key, value in oracles.items()
            if value["sample"]["split"] == "val"
        }
        assert (
            Counter(item["base_sample_id"] for item in observed["network"][stage]) == expected_val
        )
        assert all(item["slot_id"] == "center" for item in observed["network"][stage])
    assert len(observed["loss_batches"]) == len(observed["base_batches"]) == 10
    pipeline = result["input_pipeline"]
    schedule = pipeline["training_schedule"]
    assert schedule == pipeline["model_entry_training_schedule"]
    assert len(schedule) == 10
    assert pipeline["target_array_encoding"] == "little_endian_float32_c_order"
    assert pipeline["training_base_batch_order_sha256"] == sha(
        canonical(observed["base_batches"]).encode()
    )
    for row, independently_seen, loss_seen, base_batch in zip(
        schedule,
        observed["target_batches"]["train"],
        observed["loss_batches"],
        observed["base_batches"],
        strict=True,
    ):
        assert row["epoch_index"] == independently_seen["epoch_index"]
        assert row["base_sample_ids"] == base_batch["base_sample_ids"]
        assert row["slot_ids"] == [sample["slot_id"] for sample in independently_seen["samples"]]
        for name in ("cls_sha256", "bboxes_sha256", "batch_idx_sha256"):
            assert row[name] == independently_seen[name] == loss_seen[name]
        assert row["float32_chw_sha256s"] == [
            sha(oracles[(base, slot)]["tensor"].tobytes())
            for base, slot in zip(row["base_sample_ids"], row["slot_ids"], strict=True)
        ]
    for stage in STAGES:
        network_keys = Counter(
            (item["base_sample_id"], item["slot_id"]) for item in observed["network"][stage]
        )
        target_keys = Counter(
            (sample["base_sample_id"], sample["slot_id"])
            for batch in observed["target_batches"][stage]
            for sample in batch["samples"]
        )
        assert network_keys == target_keys
    derived_result = assert_derived_oracle(root, training / "project_inputs")
    receipt = {
        "schema_version": 1,
        "kind": "independent_position_canvas_native_fixture_result",
        "passed": True,
        "training_invocations": 1,
        "epochs": 5,
        "optimizer_updates": 10,
        "network_counts": {key: len(value) for key, value in observed["network"].items()},
        "loss_batches": 10,
        "implementation_unchanged_during_training": True,
        "target_batches": {key: len(value) for key, value in observed["target_batches"].items()},
        "derived_oracle": derived_result,
        "training_report_sha256": sha((training / "training.json").read_bytes()),
        "observations_sha256": sha((root / "native-observations.json").read_bytes()),
        "real_recording_quality_evaluated": False,
        "model_promoted": False,
    }
    write_json(root / "native-verification.json", receipt)
    return receipt


def run_export(root: Path) -> dict[str, Any]:
    """One export and two val-source center calls; reuse the completed fit only."""
    import onnxruntime

    from maple_vision.recording_canvas_detector import RecordingPositionCanvasDetector
    from maple_vision.recording_canvas_model import export_canvas_yolo, load_canvas_model
    from maple_vision.recordings import iter_recording

    if not json.loads((root / "native-verification.json").read_bytes())["passed"]:
        raise ValueError("independent native input check did not pass")
    if (root / "export-start.json").exists() or (root / "model").exists():
        raise FileExistsError("this fixture already has an export attempt")
    oracles = load_oracles(root)
    expected = {key: value for key, value in oracles.items() if value["sample"]["split"] == "val"}
    observations: dict[str, list[dict[str, Any]]] = {"export_zero": [], "val_center": []}
    phase = {"value": "export_zero"}
    original_run = onnxruntime.InferenceSession.run
    write_json(root / "export-start.json", {"export_operations": 1, "expected_source_calls": 2})

    @wraps(original_run)
    def inspect(session: Any, names: Any, feeds: Any, *args: Any, **kwargs: Any) -> Any:
        assert len(feeds) == 1
        tensor = next(iter(feeds.values()))
        assert tensor.shape == (1, 3, 512, 512) and tensor.dtype == np.float32
        current = phase["value"]
        if current == "export_zero":
            assert not tensor.any()
            identity = None
        else:
            matches = [
                key for key, value in expected.items() if np.array_equal(tensor[0], value["tensor"])
            ]
            assert len(matches) == 1
            identity = list(matches[0])
        observations[current].append(
            {"identity": identity, "float32_chw_sha256": sha(tensor[0].tobytes())}
        )
        return original_run(session, names, feeds, *args, **kwargs)

    model = root / "model"
    try:
        with patch.object(onnxruntime.InferenceSession, "run", inspect):
            export_canvas_yolo(root / "training", model)
            envelope = load_canvas_model(model / "model.onnx", model / "recording-model.json")
            assert envelope["contract"] == CONTRACT and envelope["schema_version"] == 2
            phase["value"] = "val_center"
            recording = root / "oracle_source_1/recording"
            detector = RecordingPositionCanvasDetector(
                recording,
                model / "model.onnx",
                model / "recording-model.json",
                region=(11, 13, 206, 124),
            )
            assert detector.identity_metadata["input_contract"] == CONTRACT
            for frame in iter_recording(recording):
                detector.detect(frame)
    finally:
        write_json(root / "export-observations.json", observations)
    assert len(observations["export_zero"]) == 1
    assert len(observations["val_center"]) == 2
    assert {tuple(item["identity"]) for item in observations["val_center"]} == set(expected)
    receipt = {
        "schema_version": 1,
        "kind": "independent_position_canvas_export_fixture_result",
        "passed": True,
        "export_operations": 1,
        "training_repeated": False,
        "actual_onnx_calls": {key: len(value) for key, value in observations.items()},
        "observations_sha256": sha((root / "export-observations.json").read_bytes()),
        "model_sha256": sha((model / "model.onnx").read_bytes()),
        "envelope_sha256": sha((model / "recording-model.json").read_bytes()),
        "real_recording_quality_evaluated": False,
        "model_promoted": False,
    }
    write_json(root / "export-verification.json", receipt)
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare", "native", "export", "derived", "legacy"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--derived", type=Path)
    parser.add_argument("--legacy-source", type=Path)
    parser.add_argument("--current-source", type=Path)
    args = parser.parse_args()
    root = args.output.resolve()
    if args.phase == "prepare":
        result = prepare_fixture(root)
        print(
            canonical(
                {key: value for key, value in result.items() if key not in {"authored", "files"}}
            )
        )
    elif args.phase == "native":
        print(canonical(run_native(root)))
    elif args.phase == "export":
        print(canonical(run_export(root)))
    elif args.phase == "derived":
        if args.derived is None:
            parser.error("derived requires --derived")
        print(canonical(assert_derived_oracle(root, args.derived)))
    else:
        if args.legacy_source is None or args.current_source is None:
            parser.error("legacy requires both source checkout paths")
        print(canonical(verify_legacy_bytes(root, args.legacy_source, args.current_source)))


if __name__ == "__main__":
    main()
