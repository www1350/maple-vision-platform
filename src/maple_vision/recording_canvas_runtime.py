"""Local native training adapters for the explicit project RGB input contract.

No Ultralytics classes are replaced globally. Optional native dependencies are
imported only by the factory, inside the recording trainer's offline runtime.
Each observed batch is also checked by a one-shot, local model-entry hook.
The original project_pil_v1 runtime remains byte-identical and is not patched.
"""

import hashlib
import importlib
import io
from copy import copy, deepcopy
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from .catalog import canonical_json, strict_json
from .local_files import read_regular
from .recording_canvas_inputs import _no_links, _tree_without_links
from .recording_dataset import (
    MAX_ANNOTATION_BYTES,
    RECORDING_DETECTION_CLASSES,
    _hash,
)
from .recording_source_canvas import canvas_input_spec
from .recordings import MAX_FRAME_BYTES

_AUDITED_ULTRALYTICS = "8.4.218"
_STAGES = ("train", "epoch_validation", "final_validation")
_TARGET_ATOL = 2e-7


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _position_target_hashes(classes: Any, boxes: Any, indices: Any) -> dict[str, str]:
    """Hash the actual CPU target arrays with an explicit portable encoding."""
    if (
        any(
            not isinstance(value, np.ndarray) or value.dtype != np.float32
            for value in (classes, boxes, indices)
        )
        or classes.shape != (len(indices), 1)
        or boxes.shape != (len(indices), 4)
        or indices.shape != (len(indices),)
        or any(not np.isfinite(value).all() for value in (classes, boxes, indices))
    ):
        raise ValueError("position input target arrays require finite float32 N1/N4/N shapes")
    return {
        name: _sha(np.ascontiguousarray(value, dtype="<f4").tobytes())
        for name, value in (
            ("cls_sha256", classes),
            ("bboxes_sha256", boxes),
            ("batch_idx_sha256", indices),
        )
    }


def build_canvas_input_trainer(derived_root: Path, input_receipt: dict[str, Any]) -> type[Any]:
    """Return a private CPU trainer using verified canonical PNGs for every split.

    ``input_receipt`` is the successful materializer/validator receipt, including
    its manifest hash and original-integer-box-derived targets. The raw recording
    snapshot is never used as this trainer's image source.
    """
    torch = importlib.import_module("torch")
    ultralytics = importlib.import_module("ultralytics")
    if ultralytics.__version__ != _AUDITED_ULTRALYTICS:
        raise ValueError(
            f"project_canvas320_v1 requires audited Ultralytics {_AUDITED_ULTRALYTICS}"
        )
    dataset_module = importlib.import_module("ultralytics.data.dataset")
    augment_module = importlib.import_module("ultralytics.data.augment")
    train_module = importlib.import_module("ultralytics.models.yolo.detect.train")
    val_module = importlib.import_module("ultralytics.models.yolo.detect.val")

    _no_links(Path(derived_root))
    root = Path(derived_root).resolve()
    implementation_sha256 = _sha(
        read_regular(Path(__file__), 256 * 1024, "project input runtime implementation")
    )
    evidence = deepcopy(input_receipt)
    position = evidence.get("contract") == "project_canvas320_position_v1"
    if position:
        from .recording_source_canvas import (
            position_canvas_geometry,
            position_canvas_input_spec,
            position_slot,
        )

        input_spec = position_canvas_input_spec()
    else:
        input_spec = canvas_input_spec()
    if (
        type(evidence.get("schema_version")) is not int
        or evidence.get("schema_version") != (2 if position else 1)
        or evidence.get("contract")
        != ("project_canvas320_position_v1" if position else "project_canvas320_v1")
        or evidence.get("kind") != "recording_collection_canvas_inputs"
        or evidence.get("validated") is not True
        or evidence.get("classes") != list(RECORDING_DETECTION_CLASSES)
        or canonical_json(evidence.get("input_spec")) != canonical_json(input_spec)
    ):
        raise ValueError("project input trainer requires a validated project_canvas320_v1 receipt")
    collection = evidence["kind"] == "recording_collection_canvas_inputs"
    manifest_bytes = read_regular(
        root / "manifest.json", MAX_ANNOTATION_BYTES, "project input manifest"
    )
    manifest = strict_json(manifest_bytes.decode("utf-8"))
    receipt_fields = {
        "validated",
        "manifest_sha256",
        "frames",
        "split_frames",
        "class_counts",
        "omitted_canonical_views_materialized" if collection else "omitted_pixels_materialized",
        "independent_session_evaluation",
    }
    if (
        not isinstance(manifest, dict)
        or _sha(manifest_bytes) != evidence.get("manifest_sha256")
        or set(evidence) != set(manifest) | receipt_fields
        or any(
            canonical_json(evidence[key]) != canonical_json(value)
            for key, value in manifest.items()
        )
    ):
        raise ValueError("project input receipt differs from its bound manifest")
    reference_identities: dict[str, dict[str, Any]] = {}
    group_identities: dict[str, dict[str, Any]] = {}
    if collection:
        if (
            evidence.get("scope") != "development"
            or evidence.get("split_unit") != "source_groups_development"
            or not isinstance(evidence.get("references"), list)
            or not isinstance(evidence.get("source_groups"), list)
        ):
            raise ValueError("project input collection provenance is incomplete")
        _hash(evidence.get("source_collection_manifest_sha256"), "source collection manifest")
        _hash(evidence.get("assignment_sha256"), "collection assignment")
        for reference in evidence["references"]:
            reference_id = reference["reference_id"]
            if reference_id in reference_identities:
                raise ValueError("project input collection repeats a reference identity")
            reference_identities[reference_id] = reference
        assigned_sources: set[str] = set()
        for group in evidence["source_groups"]:
            group_id = group["group_id"]
            if (
                group_id in group_identities
                or group["split"] not in {"train", "val"}
                or assigned_sources.intersection(group["source_sha256s"])
            ):
                raise ValueError("project input collection source groups overlap or differ")
            assigned_sources.update(group["source_sha256s"])
            group_identities[group_id] = group
        if assigned_sources != {item["source_sha256"] for item in reference_identities.values()}:
            raise ValueError("project input collection source grouping is incomplete")
    size = evidence.get("image_size")
    if type(size) is not int or size != 512:
        raise ValueError("project input trainer requires a fixed 512 square size")
    samples = evidence.get("samples")
    if not isinstance(samples, list) or not samples:
        raise ValueError("project input trainer requires canonical samples")
    by_file: dict[str, dict[str, Any]] = {}
    expected_files = {"manifest.json", "data.yaml"}
    for sample in samples:
        if (
            sample["split"] not in {"train", "val"}
            or sample["width"] != size
            or sample["height"] != size
            or len(sample["targets"]) != sample["objects"]
        ):
            raise ValueError("project input sample dimensions or target counts disagree")
        if collection:
            reference = reference_identities.get(sample.get("reference_id"))
            group = group_identities.get(sample.get("group_id"))
            if (
                reference is None
                or group is None
                or sample.get("source_sha256") != reference["source_sha256"]
                or sample.get("session_id") != reference["session_id"]
                or sample.get("region") != reference["region"]
                or sample["source_sha256"] not in group["source_sha256s"]
                or sample["split"] != group["split"]
                or sample.get("original_split") not in {"train", "val", "evaluation", "excluded"}
            ):
                raise ValueError("project input sample differs from its collection identity")
            identity = {
                "source_sha256": sample["source_sha256"],
                "source_sequence": sample["source_sequence"],
                "region": sample["region"],
            }
            sample_id = _sha(canonical_json(identity).encode())
            if (
                sample.get("sample_id") != sample_id
                or sample["image"] != f"images/{sample['split']}/{sample_id}.png"
                or sample["label"] != f"labels/{sample['split']}/{sample_id}.txt"
            ):
                raise ValueError("project input collection sample identity or paths differ")
        for field in ("image", "label"):
            relative = Path(sample[field])
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("project input paths must remain within their private root")
            expected_files.add(relative.as_posix())
        filename = str((root / sample["image"]).resolve())
        if filename in by_file:
            raise ValueError("project input contains repeated image paths")
        by_file[filename] = sample
    split_files = {
        split: {name for name, sample in by_file.items() if sample["split"] == split}
        for split in ("train", "val")
    }
    if not all(split_files.values()):
        raise ValueError("project input requires both train and validation samples")
    variants_by_base_slot: dict[tuple[str, str], dict[str, Any]] = {}
    all_samples = list(samples)
    base_loader_order: dict[str, list[str]] = {}
    if position:
        variants = evidence.get("variants")
        base_metadata = evidence.get("base_samples")
        by_id = {sample["sample_id"]: sample for sample in samples}
        expected_order = {
            split: [by_file[name]["sample_id"] for name in sorted(split_files[split])]
            for split in ("train", "val")
        }
        if (
            not isinstance(variants, list)
            or not isinstance(base_metadata, list)
            or len(base_metadata) != len(samples)
            or {item.get("base_sample_id") for item in base_metadata} != set(by_id)
            or evidence.get("base_loader_order") != expected_order
            or evidence.get("base_loader_order_sha256")
            != _sha(canonical_json(expected_order).encode())
        ):
            raise ValueError("position input base identities or loader order differ")
        for variant in variants:
            base = by_id.get(variant.get("base_sample_id"))
            slot = variant.get("slot_id")
            expected_slots = (
                ("center", "nw", "ne", "sw", "se")
                if base is not None and base["split"] == "train"
                else ("center",)
            )
            if (
                base is None
                or slot not in expected_slots
                or (base["sample_id"], slot) in variants_by_base_slot
                or variant.get("variant_id") != variant.get("sample_id")
                or variant.get("image")
                != f"variants/images/{base['split']}/{variant['sample_id']}.png"
                or variant.get("label")
                != f"variants/labels/{base['split']}/{variant['sample_id']}.txt"
                or any(
                    variant.get(key) != base[key]
                    for key in (
                        "reference_id",
                        "source_sha256",
                        "session_id",
                        "region",
                        "group_id",
                        "original_split",
                        "source_sequence",
                        "split",
                        "source_image",
                        "source_image_sha256",
                        "source_rgb_sha256",
                        "source_crop",
                        "source_crop_sha256",
                        "source_crop_rgb_sha256",
                        "width",
                        "height",
                        "objects",
                        "class_counts",
                    )
                )
            ):
                raise ValueError("position input variant identity, provenance or slot differs")
            _hash(variant["sample_id"], "position variant identity")
            _hash(variant.get("float32_tensor_sha256"), "position variant tensor")
            left, top, right, bottom = base["region"]
            geometry = position_canvas_geometry(right - left, bottom - top, slot)
            expected_targets = []
            for target in base["targets"]:
                x1, y1, x2, y2 = target["source_bbox"]
                projected = [
                    (x1 - left + geometry.pad_left) * geometry.scale_x,
                    (y1 - top + geometry.pad_top) * geometry.scale_y,
                    (x2 - left + geometry.pad_left) * geometry.scale_x,
                    (y2 - top + geometry.pad_top) * geometry.scale_y,
                ]
                expected_targets.append(
                    {
                        **target,
                        "canonical_bbox": projected,
                        "normalized_xywh": [
                            (projected[0] + projected[2]) / (2 * size),
                            (projected[1] + projected[3]) / (2 * size),
                            (projected[2] - projected[0]) / size,
                            (projected[3] - projected[1]) / size,
                        ],
                    }
                )
            if canonical_json(variant.get("transform")) != canonical_json(
                geometry.to_dict()
            ) or canonical_json(variant.get("targets")) != canonical_json(expected_targets):
                raise ValueError("position variant geometry or complete projected targets differ")
            for field in ("image", "label"):
                if variant[field] in expected_files:
                    raise ValueError("position input repeats a derivative path")
                expected_files.add(variant[field])
            variants_by_base_slot[base["sample_id"], slot] = variant
        expected_keys = {
            (sample["sample_id"], slot)
            for sample in samples
            for slot in (
                ("center", "nw", "ne", "sw", "se") if sample["split"] == "train" else ("center",)
            )
        }
        if set(variants_by_base_slot) != expected_keys:
            raise ValueError(
                "position input must contain exactly the five train and center val slots"
            )
        all_samples.extend(variants)
    if (
        evidence["frames"] != len(samples)
        or evidence["split_frames"] != {split: len(files) for split, files in split_files.items()}
        or evidence["class_counts"]
        != {
            split: {
                name: sum(
                    sample["class_counts"][name] for sample in samples if sample["split"] == split
                )
                for name in RECORDING_DETECTION_CLASSES
            }
            for split in ("train", "val")
        }
        or evidence[
            "omitted_canonical_views_materialized" if collection else "omitted_pixels_materialized"
        ]
        is not False
        or evidence["independent_session_evaluation"] is not False
    ):
        raise ValueError("project input receipt summary differs from canonical samples")

    expected_directories = {
        parent.as_posix()
        for filename in expected_files
        for parent in Path(filename).parents
        if parent != Path(".")
    }

    cache_hashes: dict[str, str] = {}

    def check_files() -> None:
        _tree_without_links(root)
        found = set()
        for path in root.rglob("*"):
            if path.is_symlink():
                raise ValueError("project input cannot contain symlinks")
            if path.is_file():
                found.add(path.relative_to(root).as_posix())
            elif not path.is_dir() or path.relative_to(root).as_posix() not in expected_directories:
                raise ValueError("project input contains an unexpected filesystem entry")
        if found != expected_files | set(cache_hashes):
            raise ValueError("project input file inventory changed")
        for relative, digest in (
            ("manifest.json", evidence["manifest_sha256"]),
            ("data.yaml", evidence["data_yaml_sha256"]),
        ):
            if _sha(read_regular(root / relative, MAX_ANNOTATION_BYTES, "project input")) != digest:
                raise ValueError("project input manifest or configuration changed")
        for relative, digest in cache_hashes.items():
            if (
                _sha(read_regular(root / relative, MAX_ANNOTATION_BYTES, "native label cache"))
                != digest
            ):
                raise ValueError("project input native label cache changed")
        for sample in all_samples:
            for field in ("image", "label"):
                path = root / sample[field]
                if (
                    _sha(read_regular(path, MAX_FRAME_BYTES, "project input"))
                    != sample[f"{field}_sha256"]
                ):
                    raise ValueError("project input image or label changed")

    check_files()

    def target_arrays(sample: dict[str, Any]) -> tuple[Any, Any]:
        classes = np.asarray(
            [[target["class_index"]] for target in sample["targets"]], dtype=np.float32
        ).reshape(-1, 1)
        boxes = np.asarray(
            [target["normalized_xywh"] for target in sample["targets"]], dtype=np.float32
        ).reshape(-1, 4)
        return classes, boxes

    def check_targets(sample: dict[str, Any], classes: Any, boxes: Any) -> None:
        expected_classes, expected_boxes = target_arrays(sample)
        if (
            classes.shape != expected_classes.shape
            or boxes.shape != expected_boxes.shape
            or not np.array_equal(classes, expected_classes)
            or not np.allclose(boxes, expected_boxes, rtol=0, atol=_TARGET_ATOL)
        ):
            raise ValueError("project input native targets differ from canonical references")

    def selected_sample(filename: str, stage: str, epoch: int | None) -> dict[str, Any]:
        base = by_file[filename]
        if not position:
            return base
        if stage == "train":
            if type(epoch) is not int or epoch < 0:
                raise ValueError("position training requires a native nonnegative epoch")
            slot = position_slot(base["sample_id"], epoch)
        else:
            slot = "center"
        return variants_by_base_slot[base["sample_id"], slot]

    def check_settings(owner: Any) -> None:
        args = owner.args
        if (
            owner.device.type != "cpu"
            or args.imgsz != size
            or args.amp is not False
            or args.compile is not False
            or args.multi_scale != 0
            or args.rect is not False
            or args.augment is not False
            or args.single_cls is not False
            or args.classes is not None
            or args.tile is not False
            or args.cache is not False
            or args.fraction != 1.0
            or args.channels_last is not False
            or args.quantize is not None
            or args.task != "detect"
            or args.workers != 0
            or (position and args.warmup_epochs != 0)
        ):
            raise ValueError("project input native settings changed the fixed CPU RGB contract")

    class CanonicalFormat(augment_module.Format):  # type: ignore[misc, name-defined]
        def _format_img(self, img: Any) -> Any:
            if img.dtype != np.uint8 or img.shape != (size, size, 3):
                raise ValueError("project input native formatter received unexpected pixels")
            # No probabilistic RGB decision: even random.uniform() == 0 keeps RGB.
            return torch.from_numpy(np.ascontiguousarray(img[:, :, ::-1].transpose(2, 0, 1)))

    class CanonicalDataset(dataset_module.YOLODataset):  # type: ignore[misc, name-defined]
        format_class = CanonicalFormat

    class InputObservation:
        def __init__(self) -> None:
            self.stages: dict[str, dict[str, Any]] = {
                stage: {"batches": 0, "images": 0, "samples": {}} for stage in _STAGES
            }
            self.epoch_validations = 0
            self.final_validations = 0
            self.validation_active = False
            self.validation_seen: set[str] = set()
            self.training_epochs: dict[int, set[str]] = {}
            self.model_entries: dict[str, dict[str, Any]] = {
                stage: {"batches": 0, "images": 0, "samples": {}} for stage in _STAGES
            }
            self.validation_targets: dict[str, dict[str, Any]] = {
                stage: {"batches": 0, "images": 0, "samples": {}} for stage in _STAGES[1:]
            }
            self.entry_hook: Any = None
            self.entry_error: str | None = None
            self.training_schedule: list[dict[str, Any]] = []
            self.model_entry_training_schedule: list[dict[str, Any]] = []
            self.training_epoch: int | None = None
            self.training_optimizer_updates_before: int | None = None

        def replace_training_batch(
            self, batch: dict[str, Any], epoch: int, optimizer_updates_before: int
        ) -> dict[str, Any]:
            """Validate the unchanged base loader, then select one stored variant.

            Never shift the native network tensor. The complete reviewed ROI was
            placed before its only resize during materialization. Substituting
            whole verified images and all targets here keeps workers and native
            shuffle independent of the number or names of derivative files.
            """
            if not position:
                raise ValueError("position substitution requires its explicit input contract")
            if self.entry_hook is not None or self.entry_error is not None:
                raise ValueError("position previous model entry was missing or failed")
            if type(epoch) is not int or epoch < 0:
                raise ValueError("position training requires a native nonnegative epoch")
            if type(optimizer_updates_before) is not int or optimizer_updates_before != len(
                self.training_schedule
            ):
                raise ValueError("position input requires one observed optimizer update per batch")
            if self.training_epochs:
                previous = max(self.training_epochs)
                if epoch not in {previous, previous + 1} or (
                    epoch == previous + 1 and self.training_epochs[previous] != split_files["train"]
                ):
                    raise ValueError("position epoch order or previous base coverage differs")
            elif epoch != 0:
                raise ValueError("position training must start at epoch zero")
            image = batch["img"]
            names = [str(Path(name).resolve()) for name in batch["im_file"]]
            if (
                not isinstance(image, torch.Tensor)
                or image.device.type != "cpu"
                or image.dtype != torch.uint8
                or tuple(image.shape) != (len(names), 3, size, size)
                or len(names) != len(set(names))
                or not set(names) <= split_files["train"]
                or set(names) & self.training_epochs.get(epoch, set())
            ):
                raise ValueError("position base loader identity, split, shape or epoch differs")
            classes = batch["cls"].cpu().numpy()
            boxes = batch["bboxes"].cpu().numpy()
            indices = batch["batch_idx"].cpu().numpy()
            _position_target_hashes(classes, boxes, indices)
            if (
                np.any(indices != np.floor(indices))
                or np.any(indices < 0)
                or np.any(indices >= len(names))
            ):
                raise ValueError("position base loader target assignments differ")
            images, selected_classes, selected_boxes, selected_indices = [], [], [], []
            for index, name in enumerate(names):
                base = by_file[name]
                if (
                    _sha(np.ascontiguousarray(image[index].numpy().transpose(1, 2, 0)).tobytes())
                    != base["image_rgb_sha256"]
                ):
                    raise ValueError("position base loader pixels changed before substitution")
                check_targets(base, classes[indices == index], boxes[indices == index])
                variant = selected_sample(name, "train", epoch)
                raw = read_regular(root / variant["image"], MAX_FRAME_BYTES, "position input image")
                if _sha(raw) != variant["image_sha256"]:
                    raise ValueError("position variant PNG changed before substitution")
                with Image.open(io.BytesIO(raw)) as opened:
                    if opened.mode != "RGB" or opened.size != (size, size):
                        raise ValueError("position variant PNG dimensions or RGB mode differs")
                    rgb = np.array(opened, dtype=np.uint8, copy=True)
                if _sha(rgb.tobytes()) != variant["image_rgb_sha256"]:
                    raise ValueError("position variant RGB differs from its registered input")
                images.append(np.ascontiguousarray(rgb.transpose(2, 0, 1)))
                variant_classes, variant_boxes = target_arrays(variant)
                selected_classes.append(variant_classes)
                selected_boxes.append(variant_boxes)
                selected_indices.append(np.full(len(variant_classes), index, dtype=np.float32))
            batch["img"] = torch.from_numpy(np.stack(images))
            batch["cls"] = torch.from_numpy(np.concatenate(selected_classes))
            batch["bboxes"] = torch.from_numpy(np.concatenate(selected_boxes))
            batch["batch_idx"] = torch.from_numpy(np.concatenate(selected_indices))
            self.training_epoch = epoch
            self.training_optimizer_updates_before = optimizer_updates_before
            return batch

        def schedule_record(
            self, batch: dict[str, Any], epoch: int, prior: dict[str, Any] | None = None
        ) -> dict[str, Any]:
            names = [str(Path(name).resolve()) for name in batch["im_file"]]
            selected = [selected_sample(name, "train", epoch) for name in names]
            record = {
                "epoch_index": epoch,
                "batch_index": (
                    sum(row["epoch_index"] == epoch for row in self.training_schedule)
                    if prior is None
                    else prior["batch_index"]
                ),
                "global_batch_index": len(self.training_schedule)
                if prior is None
                else prior["global_batch_index"],
                "optimizer_updates_before": self.training_optimizer_updates_before
                if prior is None
                else prior["optimizer_updates_before"],
                "base_sample_ids": [sample["base_sample_id"] for sample in selected],
                "slot_ids": [sample["slot_id"] for sample in selected],
                "variant_sample_ids": [sample["sample_id"] for sample in selected],
                "image_sha256s": [sample["image_sha256"] for sample in selected],
                "float32_chw_sha256s": [
                    _sha(value.detach().cpu().contiguous().numpy().tobytes())
                    for value in batch["img"]
                ],
                **_position_target_hashes(
                    batch["cls"].cpu().numpy(),
                    batch["bboxes"].cpu().numpy(),
                    batch["batch_idx"].cpu().numpy(),
                ),
            }
            return record

        def arm_model_entry(self, model: Any, batch: dict[str, Any], stage: str) -> None:
            """Witness the actual network call, without altering model outputs.

            Arm after preprocessing, so warmup/model construction cannot count as
            a reviewed sample. Remove before the forward body, including on a
            failed check. Hooks never enter checkpoints or EMA deep copies.
            """
            if self.entry_hook is not None or self.entry_error is not None:
                raise ValueError("canvas input previous model entry was missing or failed")
            if not isinstance(model, torch.nn.Module):
                raise ValueError("canvas input requires a local native model entry")
            expected_names = tuple(str(Path(name).resolve()) for name in batch["im_file"])
            expected_indices = (
                np.array(batch["batch_idx"].cpu().numpy(), copy=True) if stage == "train" else None
            )
            expected_epoch = self.training_epoch if position and stage == "train" else None
            expected_schedule = (
                deepcopy(self.training_schedule[-1]) if position and stage == "train" else None
            )

            def observe(module: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
                handle, self.entry_hook = self.entry_hook, None
                if handle is not None:
                    handle.remove()
                try:
                    value = args[0] if args else kwargs.get("x", kwargs.get("im"))
                    tensor = value.get("img") if isinstance(value, dict) else value
                    if (
                        not isinstance(tensor, torch.Tensor)
                        or tensor.device.type != "cpu"
                        or tensor.dtype != torch.float32
                        or tuple(tensor.shape) != (len(expected_names), 3, size, size)
                    ):
                        raise ValueError(
                            "canvas native model-entry shape, identity or dtype differs"
                        )
                    if stage == "train":
                        if (
                            not isinstance(value, dict)
                            or tuple(str(Path(name).resolve()) for name in value["im_file"])
                            != expected_names
                        ):
                            raise ValueError("canvas training forward requires its reviewed batch")
                        actual_indices = value["batch_idx"].cpu().numpy()
                        if expected_indices is None or not np.array_equal(
                            actual_indices, expected_indices
                        ):
                            raise ValueError("canvas native model-entry target assignment differs")
                        classes = value["cls"].cpu().numpy()
                        boxes = value["bboxes"].cpu().numpy()
                    elif isinstance(value, dict):
                        raise ValueError("canvas validation forward must receive pixels only")
                    actual = tensor.detach().contiguous().cpu().numpy()
                    measured = self.model_entries[stage]
                    for index, name in enumerate(expected_names):
                        sample = selected_sample(name, stage, expected_epoch)
                        if stage == "train":
                            selected = actual_indices == index
                            check_targets(sample, classes[selected], boxes[selected])
                        digest = _sha(actual[index].tobytes())
                        observed = self.stages[stage]["samples"][sample["image"]]
                        if digest != observed["float32_chw_sha256"]:
                            raise ValueError(
                                "canvas native model-entry tensor differs from RGB contract"
                            )
                        item = measured["samples"].setdefault(
                            sample["image"], {**deepcopy(observed), "observations": 0}
                        )
                        if item["float32_chw_sha256"] != digest:
                            raise ValueError("canvas native model-entry pixels changed")
                        item["observations"] += 1
                    if position and stage == "train":
                        if (
                            expected_schedule is None
                            or type(expected_epoch) is not int
                            or not isinstance(value, dict)
                        ):
                            raise ValueError("position model entry lost its epoch schedule")
                        actual_schedule = self.schedule_record(
                            value, expected_epoch, expected_schedule
                        )
                        if actual_schedule != expected_schedule:
                            raise ValueError(
                                "position actual model-entry schedule or targets differ"
                            )
                        self.model_entry_training_schedule.append(actual_schedule)
                    measured["batches"] += 1
                    measured["images"] += len(expected_names)
                except Exception as exc:
                    self.entry_error = str(exc)[:2048]
                    raise

            self.entry_hook = model.register_forward_pre_hook(observe, with_kwargs=True)

        def metric_targets(self, batch: dict[str, Any], stage: str) -> None:
            """Check the batch passed to native validation metrics, not to forward."""
            if (
                stage not in self.validation_targets
                or not self.validation_active
                or self.entry_hook is not None
                or self.entry_error is not None
            ):
                raise ValueError("canvas validation targets have no completed image entry")
            names = [str(Path(name).resolve()) for name in batch["im_file"]]
            classes = batch["cls"].cpu().numpy()
            boxes = batch["bboxes"].cpu().numpy()
            indices = batch["batch_idx"].cpu().numpy()
            if (
                len(names) != len(set(names))
                or not set(names) <= split_files["val"]
                or indices.shape != (len(classes),)
                or len(boxes) != len(classes)
                or np.any(indices != np.floor(indices))
                or np.any(indices < 0)
                or np.any(indices >= len(names))
            ):
                raise ValueError("canvas native metric target identity or indices differ")
            measured = self.validation_targets[stage]
            for index, name in enumerate(names):
                sample = selected_sample(name, stage, None)
                selected = indices == index
                check_targets(sample, classes[selected], boxes[selected])
                observed = self.stages[stage]["samples"][sample["image"]]
                item = measured["samples"].setdefault(
                    sample["image"], {**deepcopy(observed), "observations": 0}
                )
                item["observations"] += 1
            measured["batches"] += 1
            measured["images"] += len(names)

        def normalize(
            self, batch: dict[str, Any], stage: str, epoch: int | None = None
        ) -> dict[str, Any]:
            if self.entry_hook is not None or self.entry_error is not None:
                raise ValueError("canvas input model entry was not observed before the next batch")
            tensor = batch["img"]
            names = batch["im_file"]
            if (
                not isinstance(tensor, torch.Tensor)
                or tensor.device.type != "cpu"
                or tensor.dtype != torch.uint8
                or tensor.ndim != 4
                or tuple(tensor.shape[1:]) != (3, size, size)
                or len(names) != tensor.shape[0]
            ):
                raise ValueError("project input native batch shape, dtype or device differs")
            pixels = tensor.numpy()
            normalized = np.ascontiguousarray(pixels.astype(np.float32) / np.float32(255))
            classes = batch["cls"].cpu().numpy()
            boxes = batch["bboxes"].cpu().numpy()
            batch_indices = batch["batch_idx"].cpu().numpy()
            if (
                batch_indices.shape != (len(classes),)
                or len(boxes) != len(classes)
                or np.any(batch_indices != np.floor(batch_indices))
                or np.any(batch_indices < 0)
                or np.any(batch_indices >= len(names))
            ):
                raise ValueError("project input target batch indices disagree")
            stage_receipt = self.stages[stage]
            seen_in_batch: set[str] = set()
            for index, name in enumerate(names):
                filename = str(Path(name).resolve())
                expected_split = "train" if stage == "train" else "val"
                if filename not in split_files[expected_split] or filename in seen_in_batch:
                    raise ValueError("project input batch changed source identity or split")
                seen_in_batch.add(filename)
                sample = selected_sample(filename, stage, epoch)
                _no_links(Path(name))
                if Path(name).with_suffix(".npy").exists():
                    raise ValueError("project input cannot use a native image NPY cache")
                rgb = np.ascontiguousarray(pixels[index].transpose(1, 2, 0))
                if _sha(rgb.tobytes()) != sample["image_rgb_sha256"]:
                    raise ValueError("project input native RGB pixels differ from canonical pixels")
                selected = batch_indices == index
                check_targets(sample, classes[selected], boxes[selected])
                float_digest = _sha(normalized[index].tobytes())
                if position and float_digest != sample["float32_tensor_sha256"]:
                    raise ValueError("position normalized tensor differs from its registered input")
                item = stage_receipt["samples"].setdefault(
                    sample["image"],
                    {
                        **(
                            {
                                key: sample[key]
                                for key in (
                                    "sample_id",
                                    "reference_id",
                                    "source_sha256",
                                    "session_id",
                                    "region",
                                    "group_id",
                                    "original_split",
                                )
                            }
                            if collection
                            else {}
                        ),
                        "source_sequence": sample["source_sequence"],
                        "split": sample["split"],
                        **(
                            {
                                key: sample[key]
                                for key in (
                                    "base_sample_id",
                                    "variant_id",
                                    "slot_id",
                                    "image_sha256",
                                )
                            }
                            if position
                            else {}
                        ),
                        "rgb_sha256": sample["image_rgb_sha256"],
                        "float32_chw_sha256": float_digest,
                        "observations": 0,
                    },
                )
                if item["float32_chw_sha256"] != float_digest:
                    raise ValueError("project input normalized pixels changed between batches")
                item["observations"] += 1
                if stage != "train":
                    if not self.validation_active or filename in self.validation_seen:
                        raise ValueError("project input validation reused or lost a sample")
                    self.validation_seen.add(filename)
                else:
                    if type(epoch) is not int or epoch < 0:
                        raise ValueError("project input training requires a native epoch index")
                    observed_epoch = self.training_epochs.setdefault(epoch, set())
                    if filename in observed_epoch:
                        raise ValueError("project input training reused a sample within an epoch")
                    observed_epoch.add(filename)
            batch["img"] = torch.from_numpy(normalized)
            if batch["img"].dtype != torch.float32 or batch["img"].device.type != "cpu":
                raise ValueError("project input normalization did not produce CPU float32")
            stage_receipt["batches"] += 1
            stage_receipt["images"] += len(names)
            if position and stage == "train":
                if type(epoch) is not int or self.training_epoch != epoch:
                    raise ValueError("position normalization lost its selected epoch")
                self.training_schedule.append(self.schedule_record(batch, epoch))
            return batch

        def receipt(self, trainer: Any, complete: bool) -> dict[str, Any]:
            if complete:
                check_settings(trainer)
                check_files()
                if (
                    _sha(
                        read_regular(
                            Path(__file__), 256 * 1024, "project input runtime implementation"
                        )
                    )
                    != implementation_sha256
                ):
                    raise ValueError("project input runtime implementation changed during training")
                expected_epochs = trainer.args.epochs
                expected_train = len(split_files["train"]) * expected_epochs
                if position:
                    expected_observations: dict[str, int] = {}
                    for filename in split_files["train"]:
                        for epoch in range(expected_epochs):
                            variant = selected_sample(filename, "train", epoch)
                            expected_observations[variant["image"]] = (
                                expected_observations.get(variant["image"], 0) + 1
                            )
                    observed_samples = self.stages["train"]["samples"]
                    training_complete = (
                        set(observed_samples) == set(expected_observations)
                        and all(
                            observed_samples[name]["observations"] == count
                            for name, count in expected_observations.items()
                        )
                        and base_loader_order == evidence["base_loader_order"]
                        and self.training_schedule == self.model_entry_training_schedule
                        and len(self.training_schedule) == self.stages["train"]["batches"]
                        and all(
                            row["optimizer_updates_before"] == index
                            for index, row in enumerate(self.training_schedule)
                        )
                    )
                else:
                    training_complete = all(
                        item["observations"] == expected_epochs
                        for item in self.stages["train"]["samples"].values()
                    ) and len(self.stages["train"]["samples"]) == len(split_files["train"])
                if (
                    self.validation_active
                    or self.stages["train"]["images"] != expected_train
                    or self.epoch_validations != expected_epochs
                    or self.final_validations != 1
                    or self.stages["epoch_validation"]["images"]
                    != len(split_files["val"]) * expected_epochs
                    or self.stages["final_validation"]["images"] != len(split_files["val"])
                    or not training_complete
                    or set(self.training_epochs) != set(range(expected_epochs))
                    or any(seen != split_files["train"] for seen in self.training_epochs.values())
                    or self.entry_hook is not None
                    or self.entry_error is not None
                    or self.model_entries != self.stages
                    or any(
                        self.validation_targets[stage] != self.stages[stage]
                        for stage in _STAGES[1:]
                    )
                ):
                    raise ValueError(
                        "canvas input preprocessing/model-entry coverage is incomplete"
                    )
            return {
                "schema_version": 2 if position else 1,
                "contract": evidence["contract"],
                "measurement": "native_preprocess_and_model_entry",
                "complete": complete,
                "derived_manifest_sha256": evidence["manifest_sha256"],
                **(
                    {
                        "input_kind": evidence["kind"],
                        "source_collection_manifest_sha256": evidence[
                            "source_collection_manifest_sha256"
                        ],
                        "assignment_sha256": evidence["assignment_sha256"],
                    }
                    if collection
                    else {}
                ),
                "audited_ultralytics": _AUDITED_ULTRALYTICS,
                "implementation_sha256": implementation_sha256,
                "dependencies": {
                    "ultralytics": ultralytics.__version__,
                    "torch": torch.__version__,
                    "numpy": np.__version__,
                },
                "image_shape_chw": [3, size, size],
                "image_dtype": "float32",
                "device": "cpu",
                "normalization": "numpy_float32_divide_float32_255",
                "target_float32_absolute_tolerance": _TARGET_ATOL,
                "epoch_validations": self.epoch_validations,
                "final_validations": self.final_validations,
                "training_epoch_images": {
                    str(epoch + 1): len(seen) for epoch, seen in self.training_epochs.items()
                },
                "stages": deepcopy(self.stages),
                "model_entry_stages": deepcopy(self.model_entries),
                "train_target_measurement": "native_forward_batch_dictionary",
                "validation_target_measurement": "native_metric_batch",
                "validation_target_stages": deepcopy(self.validation_targets),
                "model_entry_pending": self.entry_hook is not None,
                "model_entry_error": self.entry_error,
                "input_spec": deepcopy(input_spec),
                **(
                    {
                        "target_array_encoding": "little_endian_float32_c_order",
                        "base_loader_order": deepcopy(base_loader_order),
                        "base_loader_order_sha256": _sha(
                            canonical_json(base_loader_order).encode()
                        ),
                        "training_schedule": deepcopy(self.training_schedule),
                        "model_entry_training_schedule": deepcopy(
                            self.model_entry_training_schedule
                        ),
                        "training_base_batch_order_sha256": _sha(
                            canonical_json(
                                [
                                    {
                                        "epoch_index": row["epoch_index"],
                                        "base_sample_ids": row["base_sample_ids"],
                                    }
                                    for row in self.training_schedule
                                ]
                            ).encode()
                        ),
                    }
                    if position
                    else {}
                ),
                "scope": "reviewed preprocessing and network entries; not a global forward counter",
            }

    def make_dataset(owner: Any, img_path: Any, mode: str, batch: int | None) -> Any:
        if mode not in {"train", "val"}:
            raise ValueError("project input trainer supports only train and val")
        check_settings(owner)
        check_files()
        if (
            owner.data["names"] != dict(enumerate(RECORDING_DETECTION_CLASSES))
            or owner.data.get("channels", 3) != 3
        ):
            raise ValueError("project input native class ordering or RGB channels changed")
        dataset = CanonicalDataset(
            img_path=img_path,
            imgsz=size,
            cache=False,
            augment=False,
            hyp=copy(owner.args),
            prefix=f"project_canvas320_v1 {mode}: ",
            rect=False,
            batch_size=batch or owner.args.batch,
            stride=32,
            pad=0.0,
            single_cls=False,
            classes=None,
            fraction=1.0,
            tile=False,
            task="detect",
            data=owner.data,
        )
        observed = [str(Path(name).resolve()) for name in dataset.im_files]
        if len(observed) != len(set(observed)) or set(observed) != split_files[mode]:
            raise ValueError("project input native loader lost or changed samples")
        if position:
            actual_order = [by_file[name]["sample_id"] for name in observed]
            if actual_order != evidence["base_loader_order"][mode] or (
                mode in base_loader_order and base_loader_order[mode] != actual_order
            ):
                raise ValueError("position input native base loader order changed")
            base_loader_order[mode] = actual_order
        for filename, label in zip(observed, dataset.labels, strict=True):
            if tuple(label["shape"]) != (size, size):
                raise ValueError("project input native dataset image shape changed")
            check_targets(by_file[filename], label["cls"], label["bboxes"])
        cache_relative = f"labels/{mode}.cache"
        if (root / cache_relative).exists():
            cache_hashes[cache_relative] = _sha(
                read_regular(root / cache_relative, MAX_ANNOTATION_BYTES, "native label cache")
            )
        check_files()
        return dataset

    class CanonicalValidator(val_module.DetectionValidator):  # type: ignore[misc, name-defined]
        def __init__(self, observation: InputObservation, *args: Any, **kwargs: Any) -> None:
            self._project_observation = observation
            super().__init__(*args, **kwargs)

        def __call__(self, trainer: Any = None, model: Any = None, **kwargs: Any) -> Any:
            observation = self._project_observation
            if observation.validation_active:
                raise ValueError("project input validation cannot nest or restart")
            observation.validation_active = True
            observation.validation_seen = set()
            result = super().__call__(trainer=trainer, model=model, **kwargs)
            if observation.validation_seen != split_files["val"]:
                raise ValueError("project input validation did not consume its complete split")
            observation.validation_active = False
            if trainer is None:
                observation.final_validations += 1
            else:
                observation.epoch_validations += 1
            return result

        def preprocess(self, batch: dict[str, Any]) -> dict[str, Any]:
            check_settings(self)
            batch = self.preprocess_targets(batch)
            stage = "epoch_validation" if self.training else "final_validation"
            result = self._project_observation.normalize(batch, stage)
            self._project_observation.arm_model_entry(self._canvas_entry_model, result, stage)
            return result

        def init_metrics(self, model: Any) -> None:
            # Standalone final validation wraps the network in AutoBackend;
            # witness the underlying native network after that wrapper's work.
            backend_type = importlib.import_module("ultralytics.nn.autobackend").AutoBackend
            entry = model
            if isinstance(model, backend_type):
                if model.format != "pt":
                    raise ValueError("canvas final validation requires native PyTorch weights")
                entry = model.model
            if not isinstance(entry, torch.nn.Module):
                raise ValueError("canvas validator cannot identify its actual native network")
            self._canvas_entry_model = entry
            super().init_metrics(model)

        def update_metrics(self, preds: Any, batch: dict[str, Any]) -> None:
            stage = "epoch_validation" if self.training else "final_validation"
            self._project_observation.metric_targets(batch, stage)
            super().update_metrics(preds, batch)

        def build_dataset(self, img_path: Any) -> Any:
            return make_dataset(self, img_path, "val", self.args.batch)

    class CanonicalTrainer(train_module.DetectionTrainer):  # type: ignore[misc, name-defined]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._project_observation = InputObservation()
            super().__init__(*args, **kwargs)

        def build_dataset(
            self, img_path: Any, mode: str = "train", batch: int | None = None
        ) -> Any:
            return make_dataset(self, img_path, mode, batch)

        def preprocess_batch(self, batch: dict[str, Any]) -> dict[str, Any]:
            check_settings(self)
            for key, value in batch.items():
                if isinstance(value, torch.Tensor):
                    batch[key] = value.to(self.device)
            if position:
                if self.accumulate != 1 or self.args.nbs != self.batch_size:
                    raise ValueError("position training requires one optimizer update per batch")
                updates = self.ema.updates
                if type(updates) is not int or updates < 0:
                    raise ValueError("position training requires the observed EMA update count")
                batch = self._project_observation.replace_training_batch(batch, self.epoch, updates)
            result = self._project_observation.normalize(batch, "train", self.epoch)
            self._project_observation.arm_model_entry(self.model, result, "train")
            return result

        def get_validator(self) -> Any:
            return CanonicalValidator(
                self._project_observation,
                self.test_loader,
                save_dir=self.save_dir,
                args=copy(self.args),
                _callbacks=self.callbacks,
            )

        def input_contract_receipt(self) -> dict[str, Any]:
            return self._project_observation.receipt(self, True)

        def failure_input_contract_receipt(self) -> dict[str, Any]:
            result = self._project_observation.receipt(self, False)
            handle = self._project_observation.entry_hook
            if handle is not None:
                handle.remove()
                self._project_observation.entry_hook = None
            return result

    return CanonicalTrainer
