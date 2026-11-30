"""Bounded from-scratch CPU training on verified, reviewed recording crops.

The existing synthetic fixture trainer and validators retain their old contracts.
Each requested output is one attempt: failures and their partial run are retained.
"""

from __future__ import annotations

import importlib
import math
import shutil
import time
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any, cast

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


def _observed_count(value: Any, label: str) -> int:
    """Read a live scalar counter without accepting missing or fractional evidence."""
    if hasattr(value, "item"):
        value = value.item()
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
        or int(value) != value
    ):
        raise ValueError(f"training progress {label} must be a nonnegative integer")
    return int(value)


class _TrainingProgress:
    """Observe optimizer calls and native counters before checkpoint stripping.

    An epoch count cannot establish how often accumulated gradients were applied.
    The post-hook counts actual optimizer.step calls, while EMA and AdamW state
    supply independent counters. Restarts or missing callbacks fail closed rather
    than turning a formula-derived update budget into measured evidence.
    """

    def __init__(self, batch: int, nominal_batch_size: int, epochs: int, train_images: int):
        self._requested_epochs = epochs
        self._expected_train_images = train_images
        self._trainer: Any = None
        self._optimizer: Any = None
        self._model: Any = None
        self._hook: Any = None
        self._callbacks: list[tuple[str, Any]] = []
        self._epoch_active = False
        self._batch_active = False
        self._epoch_start_steps = 0
        self._epoch_start_batches = 0
        self._epoch_start_ema = 0
        self._receipt: dict[str, Any] = {
            "schema_version": 1,
            "measurement": "torch_optimizer_step_post_hook",
            "complete": False,
            "nominal_batch_size": nominal_batch_size,
            "configured_batch_size": batch,
            "loader_batch_size": None,
            "train_images": None,
            "batches_per_epoch": None,
            "accumulate": None,
            "microbatches_started": 0,
            "microbatches_completed": 0,
            "optimizer_steps": 0,
            "ema_updates": None,
            "adamw_step_min": None,
            "adamw_step_max": None,
            "adamw_parameters_with_state": 0,
            "epochs_completed": 0,
            "epochs": [],
        }

    def attach(self, model: Any) -> None:
        self._model = model
        for event, callback in (
            ("on_train_start", self.on_train_start),
            ("on_train_epoch_start", self.on_train_epoch_start),
            ("on_train_batch_start", self.on_train_batch_start),
            ("on_train_batch_end", self.on_train_batch_end),
            ("on_train_epoch_end", self.on_train_epoch_end),
            ("on_train_end", self.on_train_end),
        ):
            model.add_callback(event, callback)
            self._callbacks.append((event, callback))

    def _check_trainer(self, trainer: Any) -> None:
        if self._trainer is not trainer or self._optimizer is not trainer.optimizer:
            raise ValueError("training progress trainer or optimizer changed")
        if (
            _observed_count(trainer.args.nbs, "nbs") != self._receipt["nominal_batch_size"]
            or _observed_count(trainer.batch_size, "batch size")
            != self._receipt["configured_batch_size"]
            or _observed_count(trainer.args.epochs, "epochs") != self._requested_epochs
            or _observed_count(trainer.accumulate, "accumulate") != self._receipt["accumulate"]
            or len(trainer.train_loader) != self._receipt["batches_per_epoch"]
            or trainer.train_loader.batch_size != self._receipt["loader_batch_size"]
            or len(trainer.train_loader.dataset) != self._receipt["train_images"]
        ):
            raise ValueError("training progress native settings or loader changed")

    def _read_counters(self, trainer: Any) -> None:
        self._check_trainer(trainer)
        ema_updates = _observed_count(trainer.ema.updates, "EMA updates")
        steps = []
        for state in trainer.optimizer.state.values():
            if state:
                if "step" not in state:
                    raise ValueError("training progress AdamW state is missing its step counter")
                steps.append(_observed_count(state["step"], "AdamW step"))
        self._receipt.update(
            ema_updates=ema_updates,
            adamw_step_min=min(steps) if steps else None,
            adamw_step_max=max(steps) if steps else None,
            adamw_parameters_with_state=len(steps),
        )
        observed = self._receipt["optimizer_steps"]
        if ema_updates != observed or any(step != observed for step in steps):
            raise ValueError("training progress optimizer, EMA and AdamW counters disagree")
        if observed and not steps:
            raise ValueError("training progress optimizer calls have no AdamW step evidence")

    def on_train_start(self, trainer: Any) -> None:
        if self._trainer is not None:
            raise ValueError("training progress cannot restart a fixed attempt")
        self._trainer, self._optimizer = trainer, trainer.optimizer
        self._receipt.update(
            loader_batch_size=_observed_count(trainer.train_loader.batch_size, "loader batch size"),
            train_images=len(trainer.train_loader.dataset),
            batches_per_epoch=len(trainer.train_loader),
            accumulate=_observed_count(trainer.accumulate, "accumulate"),
        )
        if (
            self._receipt["train_images"] != self._expected_train_images
            or not self._receipt["loader_batch_size"]
            or not self._receipt["batches_per_epoch"]
            or not self._receipt["accumulate"]
        ):
            raise ValueError("training progress native loader does not match the verified inputs")
        self._read_counters(trainer)
        register = getattr(trainer.optimizer, "register_step_post_hook", None)
        if not callable(register):
            raise ValueError("training progress requires a native optimizer step post-hook")
        self._hook = register(self._optimizer_step)
        if not callable(getattr(self._hook, "remove", None)):
            raise ValueError("training progress optimizer hook cannot be removed")

    def _optimizer_step(self, optimizer: Any, args: Any, kwargs: Any) -> None:
        self._receipt["optimizer_steps"] += 1
        if optimizer is not self._optimizer or not self._batch_active:
            raise ValueError("training progress optimizer step occurred outside its observed batch")

    def on_train_epoch_start(self, trainer: Any) -> None:
        self._read_counters(trainer)
        if (
            self._epoch_active
            or self._batch_active
            or trainer.epoch != self._receipt["epochs_completed"]
            or self._receipt["epochs_completed"] >= self._requested_epochs
        ):
            raise ValueError(
                "training progress epoch order or restart differs from the fixed attempt"
            )
        self._epoch_active = True
        self._epoch_start_steps = self._receipt["optimizer_steps"]
        self._epoch_start_batches = self._receipt["microbatches_completed"]
        self._epoch_start_ema = self._receipt["ema_updates"]

    def on_train_batch_start(self, trainer: Any) -> None:
        self._read_counters(trainer)
        if (
            not self._epoch_active
            or self._batch_active
            or self._receipt["microbatches_completed"] - self._epoch_start_batches
            >= self._receipt["batches_per_epoch"]
        ):
            raise ValueError("training progress batch callbacks are out of order")
        self._batch_active = True
        self._receipt["microbatches_started"] += 1

    def on_train_batch_end(self, trainer: Any) -> None:
        if not self._epoch_active or not self._batch_active:
            raise ValueError("training progress batch completion has no matching start")
        self._batch_active = False
        self._receipt["microbatches_completed"] += 1
        self._read_counters(trainer)

    def on_train_epoch_end(self, trainer: Any) -> None:
        self._read_counters(trainer)
        batches = self._receipt["microbatches_completed"] - self._epoch_start_batches
        if (
            not self._epoch_active
            or self._batch_active
            or batches != self._receipt["batches_per_epoch"]
            or trainer.epoch != self._receipt["epochs_completed"]
        ):
            raise ValueError("training progress epoch has incomplete microbatches")
        self._receipt["epochs"].append(
            {
                "epoch": trainer.epoch + 1,
                "microbatches": batches,
                "optimizer_steps": self._receipt["optimizer_steps"] - self._epoch_start_steps,
                "ema_updates": self._receipt["ema_updates"] - self._epoch_start_ema,
                "optimizer_steps_total": self._receipt["optimizer_steps"],
                "ema_updates_total": self._receipt["ema_updates"],
                "accumulate": self._receipt["accumulate"],
            }
        )
        self._receipt["epochs_completed"] += 1
        self._epoch_active = False

    def on_train_end(self, trainer: Any) -> None:
        self._read_counters(trainer)
        if (
            self._receipt["complete"]
            or self._epoch_active
            or self._batch_active
            or self._receipt["epochs_completed"] != self._requested_epochs
            or self._receipt["microbatches_started"] != self._receipt["microbatches_completed"]
            or self._receipt["microbatches_completed"]
            != self._receipt["batches_per_epoch"] * self._requested_epochs
            or self._receipt["optimizer_steps"] == 0
        ):
            raise ValueError("training progress is incomplete or has zero optimizer updates")
        self._receipt["complete"] = True

    def completed_receipt(self, trainer: Any) -> dict[str, Any]:
        self._read_counters(trainer)
        if not self._receipt["complete"]:
            raise ValueError("training progress did not observe a completed native run")
        return deepcopy(self._receipt)

    def failure_receipt(self) -> dict[str, Any]:
        if self._trainer is not None:
            try:
                self._read_counters(self._trainer)
            except Exception as exc:
                self._receipt["measurement_error"] = str(exc)[:2048]
        return {**deepcopy(self._receipt), "complete": False}

    def close(self) -> None:
        try:
            if self._hook is not None:
                self._hook.remove()
        finally:
            self._hook = None
            if self._model is not None:
                for event, callback in self._callbacks:
                    # Remove only our own callback objects; preserve library callbacks.
                    callbacks = self._model.callbacks.get(event, [])
                    callbacks[:] = [item for item in callbacks if item is not callback]
            self._callbacks.clear()


def _input_snapshot(
    dataset: Path,
    output: Path,
    validator: Callable[[Path], dict[str, Any]] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Copy the exact verified dataset, then validate the actual private copies."""
    validate = validator or validate_recording_dataset
    before = validate(dataset)
    snapshot = output / "input_snapshot"
    snapshot.mkdir()
    for relative in sorted(_inventory(dataset)):
        source, target = dataset / relative, snapshot / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        # The source inventory rejects symlinks; recheck each path at copy time.
        _no_symlinks(source)
        shutil.copyfile(source, target)
    copied = validate(snapshot)
    if copied != before or validate(dataset) != before:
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
    nominal_batch_size: int = 64,
    input_contract: str = "native",
) -> dict[str, object]:
    """Train one fixed CPU attempt; never download weights or erase a failed run."""
    return _train_recording(
        dataset,
        output,
        config,
        epochs,
        image_size,
        batch,
        seed,
        threads,
        nominal_batch_size,
        input_contract,
        collection=False,
    )


def train_recording_collection_yolo(
    collection: Path,
    output: Path,
    config: Path,
    epochs: int = 3,
    image_size: int = 320,
    batch: int = 8,
    seed: int = 0,
    threads: int = 2,
    nominal_batch_size: int = 64,
    input_contract: str = "project_pil_v1",
) -> dict[str, object]:
    """Train a reviewed source-group collection using the project pixel contract.

    The collection carries its own immutable source assignments. The original
    reference annotations and their historical split fields remain unchanged.
    """
    return _train_recording(
        collection,
        output,
        config,
        epochs,
        image_size,
        batch,
        seed,
        threads,
        nominal_batch_size,
        input_contract,
        collection=True,
    )


def _train_recording(
    dataset: Path,
    output: Path,
    config: Path,
    epochs: int,
    image_size: int,
    batch: int,
    seed: int,
    threads: int,
    nominal_batch_size: int,
    input_contract: str,
    *,
    collection: bool,
) -> dict[str, object]:
    if not isinstance(input_contract, str) or input_contract not in {
        "native",
        "project_pil_v1",
        "project_canvas320_v1",
        "project_canvas320_position_v1",
    }:
        raise ValueError(
            "input_contract must be native, project_pil_v1, project_canvas320_v1 "
            "or project_canvas320_position_v1"
        )
    canvas = input_contract in {"project_canvas320_v1", "project_canvas320_position_v1"}
    position = input_contract == "project_canvas320_position_v1"
    if canvas and not collection:
        raise ValueError(
            "project_canvas320_v1 requires an explicitly assigned recording collection"
        )
    if collection and input_contract == "native":
        raise ValueError("recording collections require an explicit project input contract")
    epochs = _integer(epochs, "epochs", 1, 200)
    image_size = _image_size(image_size)
    if canvas and image_size != 512:
        raise ValueError("project_canvas320_v1 requires image_size=512")
    batch = _integer(batch, "batch", 1, 64)
    nominal_batch_size = _integer(nominal_batch_size, "nominal_batch_size", 1, 1024)
    if nominal_batch_size < batch:
        raise ValueError("nominal_batch_size must be at least batch")
    if position and nominal_batch_size != batch:
        raise ValueError("position canvas requires nominal_batch_size equal to batch")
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
    validate_source: Callable[[Path], dict[str, Any]]
    if collection:
        from .recording_collection import validate_recording_collection

        validate_source = validate_recording_collection
    else:
        validate_source = validate_recording_dataset
    original_summary = validate_source(dataset)
    if canvas:
        from .recording_canvas_inputs import _position_source, _source

        # Validate every chosen ROI and the total derived-pixel budget before
        # creating an attempt directory or importing/loading a native model.
        canvas_summary, _, _ = (_position_source if position else _source)(dataset)
        if canvas_summary != original_summary:
            raise ValueError("canvas collection changed during geometry preflight")
    settings: dict[str, object] = {
        "epochs": epochs,
        "image_size": image_size,
        "batch": batch,
        "nominal_batch_size": nominal_batch_size,
        "input_contract": input_contract,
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
    progress = _TrainingProgress(
        batch,
        nominal_batch_size,
        epochs,
        cast(dict[str, int], original_summary["split_frames"])["train"],
    )
    model: Any = None
    derived_receipt: dict[str, Any] | None = None
    input_receipt: dict[str, Any] | None = None
    try:
        snapshot, dataset_summary = _input_snapshot(dataset, destination, validate_source)
        if dataset_summary != original_summary:
            raise ValueError("recording dataset changed before private training snapshot")
        training_inputs = snapshot
        if canvas:
            from .recording_canvas_inputs import materialize_collection_canvas_inputs

            training_inputs = destination / "project_inputs"
            derived_receipt = (
                materialize_collection_canvas_inputs(
                    snapshot, training_inputs, image_size, input_contract=input_contract
                )
                if position
                else materialize_collection_canvas_inputs(snapshot, training_inputs, image_size)
            )
        elif input_contract == "project_pil_v1":
            from .recording_input_contract import (
                materialize_collection_project_inputs,
                materialize_project_inputs,
            )

            training_inputs = destination / "project_inputs"
            materialize = (
                materialize_collection_project_inputs if collection else materialize_project_inputs
            )
            derived_receipt = materialize(snapshot, training_inputs, image_size)
        data = _training_yaml(training_inputs, destination)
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
            trainer_options: dict[str, Any] = {}
            if derived_receipt is not None:
                if canvas:
                    from .recording_canvas_runtime import build_canvas_input_trainer

                    trainer_options["trainer"] = build_canvas_input_trainer(
                        training_inputs, derived_receipt
                    )
                else:
                    from .recording_input_runtime import build_project_input_trainer

                    trainer_options["trainer"] = build_project_input_trainer(
                        training_inputs, derived_receipt
                    )
                trainer_options.update(
                    channels_last=False,
                    multi_scale=0.0,
                    rect=False,
                    augment=False,
                    quantize=None,
                    tile=False,
                    single_cls=False,
                    classes=None,
                    fraction=1.0,
                )
            model = ultralytics.YOLO(str(copied_config), task="detect", verbose=False)
            try:
                progress.attach(model)
                result = model.train(
                    data=str(data),
                    epochs=epochs,
                    imgsz=image_size,
                    batch=batch,
                    nbs=nominal_batch_size,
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
                    **trainer_options,
                )
                training_progress = progress.completed_receipt(model.trainer)
                if derived_receipt is not None:
                    input_receipt = model.trainer.input_contract_receipt()
                    if (
                        not isinstance(input_receipt, dict)
                        or input_receipt.get("complete") is not True
                    ):
                        raise ValueError(
                            "recording input pipeline has no complete observed receipt"
                        )
                metrics = _metrics(getattr(result, "results_dict", {}))
            finally:
                progress.close()
        if derived_receipt is not None:
            from .recording_input_contract import (
                cleanup_project_input_caches,
                validate_collection_project_inputs,
                validate_project_inputs,
            )

            if position:
                from .recording_canvas_inputs import cleanup_position_input_caches

                cleanup_position_input_caches(training_inputs)
            else:
                cleanup_project_input_caches(training_inputs)
            validate_inputs: Callable[[Path, Path], dict[str, Any]]
            if canvas:
                from .recording_canvas_inputs import validate_collection_canvas_inputs

                validate_inputs = validate_collection_canvas_inputs
            else:
                validate_inputs = (
                    validate_collection_project_inputs if collection else validate_project_inputs
                )
            if validate_inputs(snapshot, training_inputs) != derived_receipt:
                raise ValueError("project recording inputs changed during training")
        else:
            # Native mode preserves its historical snapshot/cache behavior.
            for cached in (snapshot / "labels").rglob("*.cache"):
                if cached.is_symlink() or not cached.is_file():
                    raise ValueError("training produced an unexpected label cache entry")
                cached.unlink()
        if validate_source(snapshot) != dataset_summary:
            raise ValueError("private recording inputs changed during training")
        if validate_source(dataset) != original_summary:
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
            "dataset_kind": (
                "recording_detection_collection" if collection else "recording_detection_dataset"
            ),
            "split_unit": (
                "source_groups_development" if collection else "temporal_windows_development"
            ),
            "class_names": list(RECORDING_DETECTION_CLASSES),
            "settings": settings,
            "training_progress": training_progress,
            "model_config_sha256": config_hash,
            "dataset_manifest_sha256": dataset_summary["manifest_sha256"],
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
                (
                    "reviewed source-group development split with declared prior uses; "
                    "this does not establish independent-session generalization"
                    if collection
                    else "one reviewed recording with temporal development splits, "
                    "not independent sessions"
                ),
                "caption boxes are visible text groups, not OCR or verified character identities",
                "body-caption associations are reference evidence, not training targets",
                "validation selects a checkpoint in this run; this is not held-out evaluation",
                "training completion does not establish real-video detection or task accuracy",
            ],
        }
        if collection:
            report["assignment_sha256"] = dataset_summary["assignment_sha256"]
            report["independent_session_evaluation"] = False
        else:
            report["annotations_sha256"] = dataset_summary["annotations_sha256"]
        if derived_receipt is not None:
            report["derived_inputs"] = derived_receipt
            report["input_pipeline"] = input_receipt
        _write(destination / "training.json", _encoded(report))
        return {
            **report,
            "output": str(destination),
            "weights": str(best),
            "last_weights": str(last),
        }
    except BaseException as exc:
        if derived_receipt is not None:
            failure_observer = getattr(
                getattr(model, "trainer", None), "failure_input_contract_receipt", None
            )
            if callable(failure_observer):
                try:
                    input_receipt = {**failure_observer(), "complete": False}
                except Exception as observer_error:
                    input_receipt = {
                        "complete": False,
                        "measurement_error": str(observer_error)[:2048],
                    }
        failure: dict[str, Any] = {
            "schema_version": 1,
            "status": "failed",
            "scope": "authorized_recordings",
            "settings": settings,
            "training_progress": progress.failure_receipt(),
            "model_config_sha256": _sha(raw_config),
            "dataset_manifest_sha256": original_summary["manifest_sha256"],
            "error_type": type(exc).__name__,
            "error": str(exc)[:8192],
            "wall_seconds": round(time.perf_counter() - started, 6),
            "partial_run_preserved": True,
        }
        if collection:
            failure["dataset_kind"] = "recording_detection_collection"
            failure["split_unit"] = "source_groups_development"
            failure["assignment_sha256"] = original_summary["assignment_sha256"]
            failure["independent_session_evaluation"] = False
        if derived_receipt is not None:
            failure["derived_inputs"] = derived_receipt
            failure["input_pipeline"] = input_receipt
        failure_path = destination / "training-failure.json"
        if not failure_path.exists() and not failure_path.is_symlink():
            _write(failure_path, _encoded(failure))
        raise
