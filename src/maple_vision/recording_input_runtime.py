"""Local native training adapters for the explicit project RGB input contract.

No Ultralytics classes are replaced globally. Optional native dependencies are
imported only by the factory, inside the recording trainer's offline runtime.
The receipt measures actual preprocessing outputs; independent native tests
also inspect model entry to establish what the audited library consumes.
"""

import hashlib
import importlib
from copy import copy, deepcopy
from pathlib import Path
from typing import Any

import numpy as np

from .catalog import canonical_json, strict_json
from .local_files import read_regular
from .recording_dataset import (
    MAX_ANNOTATION_BYTES,
    RECORDING_DETECTION_CLASSES,
    _hash,
    _no_symlinks,
)
from .recordings import MAX_FRAME_BYTES

_AUDITED_ULTRALYTICS = "8.4.218"
_STAGES = ("train", "epoch_validation", "final_validation")
_TARGET_ATOL = 2e-7


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_project_input_trainer(derived_root: Path, input_receipt: dict[str, Any]) -> type[Any]:
    """Return a private CPU trainer using verified canonical PNGs for every split.

    ``input_receipt`` is the successful materializer/validator receipt, including
    its manifest hash and original-integer-box-derived targets. The raw recording
    snapshot is never used as this trainer's image source.
    """
    torch = importlib.import_module("torch")
    ultralytics = importlib.import_module("ultralytics")
    if ultralytics.__version__ != _AUDITED_ULTRALYTICS:
        raise ValueError(f"project_pil_v1 requires audited Ultralytics {_AUDITED_ULTRALYTICS}")
    dataset_module = importlib.import_module("ultralytics.data.dataset")
    augment_module = importlib.import_module("ultralytics.data.augment")
    train_module = importlib.import_module("ultralytics.models.yolo.detect.train")
    val_module = importlib.import_module("ultralytics.models.yolo.detect.val")

    _no_symlinks(Path(derived_root))
    root = Path(derived_root).resolve()
    implementation_sha256 = _sha(
        read_regular(Path(__file__), 256 * 1024, "project input runtime implementation")
    )
    evidence = deepcopy(input_receipt)
    if (
        evidence.get("schema_version") != 1
        or evidence.get("contract") != "project_pil_v1"
        or evidence.get("kind")
        not in {"recording_project_inputs", "recording_collection_project_inputs"}
        or evidence.get("validated") is not True
        or evidence.get("classes") != list(RECORDING_DETECTION_CLASSES)
    ):
        raise ValueError("project input trainer requires a validated project_pil_v1 receipt")
    collection = evidence["kind"] == "recording_collection_project_inputs"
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
        or any(evidence[key] != value for key, value in manifest.items())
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
    if type(size) is not int or not 64 <= size <= 1280 or size % 32:
        raise ValueError("project input trainer requires a fixed stride-aligned square size")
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
        _no_symlinks(root)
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
        for sample in samples:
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

        def normalize(
            self, batch: dict[str, Any], stage: str, epoch: int | None = None
        ) -> dict[str, Any]:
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
                sample = by_file[filename]
                _no_symlinks(Path(name))
                if Path(name).with_suffix(".npy").exists():
                    raise ValueError("project input cannot use a native image NPY cache")
                rgb = np.ascontiguousarray(pixels[index].transpose(1, 2, 0))
                if _sha(rgb.tobytes()) != sample["image_rgb_sha256"]:
                    raise ValueError("project input native RGB pixels differ from canonical pixels")
                selected = batch_indices == index
                check_targets(sample, classes[selected], boxes[selected])
                float_digest = _sha(normalized[index].tobytes())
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
                if (
                    self.validation_active
                    or self.stages["train"]["images"] != expected_train
                    or self.epoch_validations != expected_epochs
                    or self.final_validations != 1
                    or self.stages["epoch_validation"]["images"]
                    != len(split_files["val"]) * expected_epochs
                    or self.stages["final_validation"]["images"] != len(split_files["val"])
                    or any(
                        item["observations"] != expected_epochs
                        for item in self.stages["train"]["samples"].values()
                    )
                    or len(self.stages["train"]["samples"]) != len(split_files["train"])
                    or set(self.training_epochs) != set(range(expected_epochs))
                    or any(seen != split_files["train"] for seen in self.training_epochs.values())
                ):
                    raise ValueError("project input preprocessing coverage is incomplete")
            return {
                "schema_version": 1,
                "contract": "project_pil_v1",
                "measurement": "native_preprocess_output",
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
                "scope": "preprocessing_outputs; not a global model-forward counter",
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
            prefix=f"project_pil_v1 {mode}: ",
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
            return self._project_observation.normalize(batch, stage)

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
            return self._project_observation.normalize(batch, "train", self.epoch)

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
            return self._project_observation.receipt(self, False)

    return CanonicalTrainer
