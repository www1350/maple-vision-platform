"""Bounded from-scratch CPU training on verified, reviewed recording crops.

The existing synthetic fixture trainer and validators retain their old contracts.
Each requested output is one attempt: failures and their partial run are retained.
"""

from __future__ import annotations

import importlib
import shutil
import time
from pathlib import Path
from typing import Any

from .catalog import strict_json
from .local_files import read_regular
from .recording_dataset import (
    MAX_ANNOTATION_BYTES,
    RECORDING_DETECTION_CLASSES,
    _encoded,
    _inventory,
    _new_destination,
    _no_symlinks,
    _sha,
    _write,
    validate_recording_dataset,
)
from .training import (
    _image_size,
    _integer,
    _local_file,
    _metrics,
    _offline_runtime,
    _validate_model_config,
    _versions,
)

MAX_CHECKPOINT_BYTES = 512 * 1024 * 1024


def _input_snapshot(dataset: Path, output: Path) -> tuple[Path, dict[str, object]]:
    """Copy the exact verified dataset, then validate the actual private copies."""
    before = validate_recording_dataset(dataset)
    snapshot = output / "input_snapshot"
    snapshot.mkdir()
    for relative in sorted(_inventory(dataset)):
        source, target = dataset / relative, snapshot / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        # The source inventory rejects symlinks; recheck each path at copy time.
        _no_symlinks(source)
        shutil.copyfile(source, target)
    copied = validate_recording_dataset(snapshot)
    if copied != before or validate_recording_dataset(dataset) != before:
        raise ValueError("recording dataset changed while copying training inputs")
    return snapshot, copied


def _training_yaml(snapshot: Path, output: Path) -> Path:
    manifest = strict_json(
        read_regular(
            snapshot / "manifest.json", MAX_ANNOTATION_BYTES, "training dataset manifest"
        ).decode()
    )
    for split in ("train", "val"):
        paths = [
            str((snapshot / sample["image"]).resolve())
            for sample in manifest["samples"]
            if sample["split"] == split
        ]
        if not paths or any("\n" in path or "\r" in path for path in paths):
            raise ValueError("training image list must be nonempty and cannot contain line breaks")
        _write(output / f"{split}.txt", ("\n".join(paths) + "\n").encode())
    configuration = {
        "path": str(output.resolve()),
        "train": "train.txt",
        "val": "val.txt",
        "names": dict(enumerate(RECORDING_DETECTION_CLASSES)),
    }
    path = output / "dataset.yaml"
    _write(path, _encoded(configuration))
    return path


def _checkpoint_hash(path: Path) -> str:
    return _sha(read_regular(path, MAX_CHECKPOINT_BYTES, "training checkpoint"))


def train_recording_yolo(
    dataset: Path,
    output: Path,
    config: Path,
    epochs: int = 3,
    image_size: int = 320,
    batch: int = 8,
    seed: int = 0,
    threads: int = 2,
) -> dict[str, object]:
    """Train one fixed CPU attempt; never download weights or erase a failed run."""
    epochs = _integer(epochs, "epochs", 1, 200)
    image_size = _image_size(image_size)
    batch = _integer(batch, "batch", 1, 64)
    seed = _integer(seed, "seed", 0, 2**32 - 1)
    threads = _integer(threads, "threads", 1, 8)
    if batch * image_size * image_size > 16 * 1024 * 1024:
        raise ValueError("batch times image area exceeds the CPU recording training memory budget")
    dataset, config = Path(dataset), Path(config)
    _no_symlinks(dataset)
    _no_symlinks(config)
    destination = _new_destination(Path(output), dataset, config)
    config = _local_file(config, {".yaml", ".yml"}, "model config")
    _validate_model_config(config)
    raw_config = read_regular(config, 64 * 1024, "recording model config")
    yaml = importlib.import_module("yaml")
    parsed = yaml.safe_load(raw_config)
    if not isinstance(parsed, dict) or parsed.get("nc") != len(RECORDING_DETECTION_CLASSES):
        raise ValueError("recording model config must declare the two recording detection classes")
    original_summary = validate_recording_dataset(dataset)
    settings: dict[str, object] = {
        "epochs": epochs,
        "image_size": image_size,
        "batch": batch,
        "seed": seed,
        "device": "cpu",
        "cpu_threads": threads,
        "pretrained": False,
        "optimizer": "AdamW",
        "learning_rate": 0.001,
        "geometric_augmentation": False,
        "color_augmentation": False,
        "checkpoint_selection": "best_validation_fitness_within_fixed_epoch_budget",
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir()
    started = time.perf_counter()
    try:
        snapshot, dataset_summary = _input_snapshot(dataset, destination)
        if dataset_summary != original_summary:
            raise ValueError("recording dataset changed before private training snapshot")
        data = _training_yaml(snapshot, destination)
        copied_config = destination / "model.yaml"
        _write(copied_config, raw_config)
        _validate_model_config(copied_config)
        config_hash = _sha(raw_config)
        with _offline_runtime(destination) as (torch, ultralytics):
            # The shared guard restores the process's original value on every exit.
            torch.set_num_threads(threads)
            torch.manual_seed(seed)
            effective_threads = torch.get_num_threads()
            if effective_threads != threads:
                raise ValueError("PyTorch did not apply the requested bounded CPU thread count")
            model = ultralytics.YOLO(str(copied_config), task="detect", verbose=False)
            result = model.train(
                data=str(data),
                epochs=epochs,
                imgsz=image_size,
                batch=batch,
                device="cpu",
                workers=0,
                pretrained=False,
                amp=False,
                seed=seed,
                deterministic=True,
                project=str(destination),
                name="run",
                exist_ok=False,
                save=True,
                plots=False,
                val=True,
                verbose=False,
                cache=False,
                optimizer="AdamW",
                lr0=0.001,
                warmup_epochs=0,
                patience=epochs + 1,
                compile=False,
                degrees=0,
                translate=0,
                scale=0,
                shear=0,
                perspective=0,
                flipud=0,
                fliplr=0,
                mosaic=0,
                mixup=0,
                copy_paste=0,
                hsv_h=0,
                hsv_s=0,
                hsv_v=0,
                erasing=0,
            )
            metrics = _metrics(getattr(result, "results_dict", {}))
        # Ultralytics writes label caches even with cache=False; only its private
        # snapshot cache files are removed before strict dataset revalidation.
        for cached in (snapshot / "labels").rglob("*.cache"):
            if cached.is_symlink() or not cached.is_file():
                raise ValueError("training produced an unexpected label cache entry")
            cached.unlink()
        if validate_recording_dataset(snapshot) != dataset_summary:
            raise ValueError("private recording inputs changed during training")
        if validate_recording_dataset(dataset) != original_summary:
            raise ValueError("original recording dataset changed during training")
        if (
            read_regular(copied_config, 64 * 1024, "copied model config") != raw_config
            or read_regular(config, 64 * 1024, "original model config") != raw_config
        ):
            raise ValueError("recording model configuration changed during training")
        best = destination / "run/weights/best.pt"
        last = destination / "run/weights/last.pt"
        best_hash, last_hash = _checkpoint_hash(best), _checkpoint_hash(last)
        report: dict[str, object] = {
            "schema_version": 1,
            "status": "trained",
            "scope": "authorized_recordings",
            "dataset_kind": "recording_detection_dataset",
            "split_unit": "temporal_windows_development",
            "class_names": list(RECORDING_DETECTION_CLASSES),
            "settings": settings,
            "model_config_sha256": config_hash,
            "dataset_manifest_sha256": dataset_summary["manifest_sha256"],
            "annotations_sha256": dataset_summary["annotations_sha256"],
            "weights_sha256": best_hash,
            "best_weights_sha256": best_hash,
            "last_weights_sha256": last_hash,
            "weights": "run/weights/best.pt",
            "last_weights": "run/weights/last.pt",
            "dataset": dataset_summary,
            "metrics_validation_split": metrics,
            "dependencies": _versions(),
            "effective_cpu_threads": effective_threads,
            "wall_seconds": round(time.perf_counter() - started, 6),
            "limitations": [
                "one reviewed recording with temporal development splits, not independent sessions",
                "caption boxes are visible text groups, not OCR or verified character identities",
                "body-caption associations are reference evidence, not training targets",
                "validation selects a checkpoint in this run; this is not held-out evaluation",
                "training completion does not establish real-video detection or task accuracy",
            ],
        }
        _write(destination / "training.json", _encoded(report))
        return {
            **report,
            "output": str(destination),
            "weights": str(best),
            "last_weights": str(last),
        }
    except BaseException as exc:
        failure: dict[str, Any] = {
            "schema_version": 1,
            "status": "failed",
            "scope": "authorized_recordings",
            "settings": settings,
            "model_config_sha256": _sha(raw_config),
            "dataset_manifest_sha256": original_summary["manifest_sha256"],
            "error_type": type(exc).__name__,
            "error": str(exc)[:8192],
            "wall_seconds": round(time.perf_counter() - started, 6),
            "partial_run_preserved": True,
        }
        failure_path = destination / "training-failure.json"
        if not failure_path.exists() and not failure_path.is_symlink():
            _write(failure_path, _encoded(failure))
        raise
