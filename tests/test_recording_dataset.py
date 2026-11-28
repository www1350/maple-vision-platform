"""Source-pixel, split and label oracles independent of the recording data builder."""

import copy
import hashlib
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import yaml
from PIL import Image

from maple_vision.catalog import canonical_json
from maple_vision.recording_dataset import (
    create_recording_dataset,
    validate_recording_annotations,
    validate_recording_dataset,
)
from maple_vision.recording_training import train_recording_yolo
from maple_vision.recordings import import_recording

REGION = (8, 4, 40, 36)
CLASSES = ["player", "actor_caption"]
CONFIG = Path(__file__).parents[1] / "configs" / "tiny-yolo.yaml"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, document):
    path.write_text(canonical_json(document) + "\n", encoding="utf-8")


def case(tmp_path, *, duplicate_source=False, duplicate_crop=False, draw_shapes=False):
    source = tmp_path / "source"
    source.mkdir()
    generator = np.random.default_rng(7301)
    arrays = [generator.integers(0, 256, size=(48, 64, 3), dtype=np.uint8) for _ in range(4)]
    if draw_shapes:
        for index, array in enumerate(arrays):
            array[:] = (10 + index * 12, 20, 30)
            array[7:15, 10:18] = (210, 40, 50)
            array[16:19, 9:22] = (30, 100, 220)
    if duplicate_source:
        arrays[1] = arrays[0].copy()
    if duplicate_crop:
        arrays[1][4:36, 8:40] = arrays[0][4:36, 8:40]
    for index, array in enumerate(arrays):
        Image.fromarray(array).save(source / f"{index:04}.png")
    recording = tmp_path / "recording"
    import_recording(
        source,
        recording,
        source_uri="urn:test:independent-recording-labels",
        permission="explicit_permission",
        license="Self-authored test pixels",
        fps=20,
    )
    manifest = json.loads((recording / "manifest.json").read_text())
    frames = []
    for index, split in enumerate(("train", "val", "evaluation", "excluded")):
        frames.append(
            {
                "source_sequence": index,
                "frame_rgb_sha256": manifest["frames"][index]["rgb_sha256"],
                "split": split,
                "complete_classes": CLASSES.copy() if split != "excluded" else [],
                "objects": [
                    {"object_id": "p", "class_id": "player", "bbox": [10, 7, 18, 15]},
                    {"object_id": "c", "class_id": "actor_caption", "bbox": [9, 16, 22, 19]},
                ]
                if split != "excluded"
                else [],
                "associations": [{"player_id": "p", "caption_id": "c"}]
                if split != "excluded"
                else [],
                "association_coverage": "complete" if split != "excluded" else "partial",
                "note": "Independent synthetic reference; no character ownership assertion",
            }
        )
    annotations = {
        "schema_version": 1,
        "kind": "recording_detection_annotations",
        "domain": "authorized_recordings",
        "reviewer": "independent-test-author",
        "session_id": manifest["session_id"],
        "source_sha256": manifest["source_sha256"],
        "manifest_sha256": hashlib.sha256(canonical_json(manifest).encode()).hexdigest(),
        "region": list(REGION),
        "frames": frames,
    }
    path = tmp_path / "annotations.json"
    write(path, annotations)
    return recording, path, annotations


@pytest.fixture
def inputs(tmp_path):
    return case(tmp_path)


@pytest.fixture
def dataset(inputs, tmp_path):
    recording, annotations, _ = inputs
    output = tmp_path / "dataset"
    create_recording_dataset(recording, annotations, output)
    return output


def test_exact_crop_and_normalized_label_coordinates_without_held_out_pixels(inputs, tmp_path):
    recording, annotations_path, annotations = inputs
    assert validate_recording_annotations(recording, annotations_path) == annotations
    output = tmp_path / "dataset"
    create_recording_dataset(recording, annotations_path, output)
    summary = validate_recording_dataset(output)
    assert summary["scope"] == "authorized_recordings"
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["split_unit"] == "temporal_windows_development"
    assert manifest["classes"] == CLASSES
    assert {sample["source_sequence"] for sample in manifest["samples"]} == {0, 1}
    data = yaml.safe_load((output / "data.yaml").read_text())
    assert data["names"] == CLASSES
    assert "test" not in data
    expected = {"manifest.json", "annotations.json", "source-manifest.json", "data.yaml"}
    for index, split in ((0, "train"), (1, "val")):
        expected.update(
            {
                f"sources/{index:08}.png",
                f"images/{split}/{index:08}.png",
                f"labels/{split}/{index:08}.txt",
            }
        )
        original = Image.open(recording / "frames" / f"{index:06}.png").convert("RGB")
        crop = Image.open(output / "images" / split / f"{index:08}.png").convert("RGB")
        assert crop.size == (32, 32)
        assert crop.tobytes() == original.crop(REGION).tobytes()
        rows = [
            line.split()
            for line in (output / "labels" / split / f"{index:08}.txt").read_text().splitlines()
        ]
        assert [row[0] for row in rows] == ["0", "1"]
        assert [float(value) for value in rows[0][1:]] == pytest.approx(
            [0.1875, 0.21875, 0.25, 0.25]
        )
        assert [float(value) for value in rows[1][1:]] == pytest.approx(
            [0.234375, 0.421875, 0.40625, 0.09375]
        )
    assert {
        path.relative_to(output).as_posix() for path in output.rglob("*") if path.is_file()
    } == expected


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(session_id="0" * 64),
        lambda d: d.update(source_sha256="0" * 64),
        lambda d: d.update(manifest_sha256="0" * 64),
        lambda d: d.update(domain="synthetic_fixture"),
        lambda d: d.update(region=[-1, 4, 40, 36]),
        lambda d: d["frames"][0].update(frame_rgb_sha256="0" * 64),
        lambda d: d["frames"][0].update(source_sequence=True),
        lambda d: d["frames"].append(copy.deepcopy(d["frames"][0])),
        lambda d: d["frames"][0]["objects"][0].update(bbox=[1, 7, 18, 15]),
        lambda d: d["frames"][0]["objects"][0].update(bbox=[10, 7, 18.5, 15]),
        lambda d: d["frames"][0]["objects"][0].update(class_id="pet"),
        lambda d: d["frames"][0]["objects"][1].update(object_id="p"),
        lambda d: d["frames"][0]["associations"][0].update(caption_id="missing"),
        lambda d: d["frames"][0]["associations"][0].update(player_id="c", caption_id="p"),
        lambda d: d["frames"][0].update(complete_classes=["player", "player"]),
    ],
)
def test_annotation_identity_geometry_classes_and_links_are_checked(inputs, mutate):
    recording, path, document = inputs
    mutate(document)
    write(path, document)
    with pytest.raises(ValueError):
        validate_recording_annotations(recording, path)


@pytest.mark.parametrize("split", ["train", "val"])
def test_partial_class_review_cannot_silently_become_training_background(inputs, tmp_path, split):
    recording, path, document = inputs
    row = next(row for row in document["frames"] if row["split"] == split)
    row["complete_classes"] = ["player"]
    write(path, document)
    output = tmp_path / "dataset"
    with pytest.raises(ValueError):
        create_recording_dataset(recording, path, output)
    assert not output.exists()


@pytest.mark.parametrize("missing_split", ["train", "val"])
def test_train_and_validation_must_both_exist(inputs, tmp_path, missing_split):
    recording, path, document = inputs
    for row in document["frames"]:
        if row["split"] == missing_split:
            row["split"] = "excluded"
    write(path, document)
    with pytest.raises(ValueError):
        create_recording_dataset(recording, path, tmp_path / "dataset")


@pytest.mark.parametrize("kind", ["source", "crop"])
def test_cross_split_pixel_duplicates_are_rejected_even_with_distinct_files(tmp_path, kind):
    recording, path, _ = case(
        tmp_path, duplicate_source=kind == "source", duplicate_crop=kind == "crop"
    )
    with pytest.raises(ValueError):
        create_recording_dataset(recording, path, tmp_path / "dataset")


def test_rehashed_label_cannot_disagree_with_independent_annotation_geometry(dataset):
    manifest_path = dataset / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    sample = manifest["samples"][0]
    label = dataset / sample["label"]
    lines = label.read_text().splitlines()
    fields = lines[0].split()
    fields[1] = "0.625"  # Different center, still numerically legal YOLO.
    lines[0] = " ".join(fields)
    label.write_text("\n".join(lines) + "\n")
    sample["label_sha256"] = sha(label)
    write(manifest_path, manifest)
    with pytest.raises(ValueError):
        validate_recording_dataset(dataset)


def test_rehashed_crop_cannot_replace_the_actual_source_region(dataset):
    manifest_path = dataset / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    sample = manifest["samples"][0]
    image_path = dataset / sample["image"]
    image = Image.open(image_path).convert("RGB")
    old = image.getpixel((0, 0))
    image.putpixel((0, 0), (old[0] ^ 1, old[1], old[2]))
    image.save(image_path)
    sample["image_sha256"] = sha(image_path)
    sample["image_rgb_sha256"] = hashlib.sha256(image.tobytes()).hexdigest()
    write(manifest_path, manifest)
    with pytest.raises(ValueError):
        validate_recording_dataset(dataset)


@pytest.mark.parametrize("mutation", ["extra", "traversal", "missing"])
def test_dataset_file_inventory_is_exact_and_contained(dataset, tmp_path, mutation):
    if mutation == "extra":
        (dataset / "unlisted.png").write_bytes(b"not a reviewed source")
    elif mutation == "missing":
        next((dataset / "sources").glob("*.png")).unlink()
    else:
        manifest = json.loads((dataset / "manifest.json").read_text())
        outside = tmp_path / "outside.txt"
        inside = dataset / manifest["samples"][0]["label"]
        outside.write_bytes(inside.read_bytes())
        manifest["samples"][0]["label"] = "../outside.txt"
        write(dataset / "manifest.json", manifest)
    with pytest.raises((ValueError, FileNotFoundError)):
        validate_recording_dataset(dataset)


def symlink_or_skip(link, target, *, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        pytest.skip(f"symlink privilege unavailable: {exc}")


def test_symlink_to_identical_source_bytes_is_not_accepted(dataset, tmp_path):
    original = next((dataset / "sources").glob("*.png"))
    outside = tmp_path / "same.png"
    outside.write_bytes(original.read_bytes())
    original.unlink()
    symlink_or_skip(original, outside)
    with pytest.raises(ValueError):
        validate_recording_dataset(dataset)


def test_symlinked_dataset_root_is_rejected(dataset, tmp_path):
    link = tmp_path / "dataset-link"
    symlink_or_skip(link, dataset, directory=True)
    with pytest.raises(ValueError):
        validate_recording_dataset(link)


def test_outputs_never_overwrite_or_nest_into_source(inputs, tmp_path):
    recording, annotations, _ = inputs
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    sentinel = occupied / "keep"
    sentinel.write_text("keep")
    with pytest.raises(FileExistsError):
        create_recording_dataset(recording, annotations, occupied)
    assert sentinel.read_text() == "keep"
    with pytest.raises(ValueError):
        create_recording_dataset(recording, annotations, recording / "nested-output")
    assert not (recording / "nested-output").exists()


def actor_config(tmp_path):
    value = yaml.safe_load(CONFIG.read_text())
    value["nc"] = 2
    path = tmp_path / "actor-model.yaml"
    path.write_text(yaml.safe_dump(value))
    return path


@pytest.mark.parametrize(
    "kwargs",
    [
        {"epochs": 0},
        {"epochs": 201},
        {"epochs": True},
        {"image_size": 65},
        {"batch": 0},
        {"batch": 64, "image_size": 1280},
        {"seed": -1},
        {"threads": 0},
        {"threads": 9},
        {"threads": True},
    ],
)
def test_training_budget_is_checked_before_output_or_optional_runtime(tmp_path, kwargs):
    output = tmp_path / "training"
    with pytest.raises(ValueError):
        train_recording_yolo(tmp_path / "absent-data", output, actor_config(tmp_path), **kwargs)
    assert not output.exists()


def install_fake_training(monkeypatch, *, failure=False):
    import maple_vision.recording_training as training

    observed = {}
    torch = SimpleNamespace(
        manual_seed=lambda seed: observed.update(seed=seed),
        set_num_threads=lambda value: observed.update(threads=value),
        get_num_threads=lambda: observed["threads"],
    )

    class Model:
        def __init__(self, config, **kwargs):
            observed["config"] = Path(config)
            observed["constructor"] = kwargs

        def train(self, **kwargs):
            observed["arguments"] = kwargs
            project = Path(kwargs["project"])
            data = yaml.safe_load(Path(kwargs["data"]).read_text())
            observed["data"] = data
            for split in ("train", "val"):
                listing = Path(data[split])
                if not listing.is_absolute():
                    listing = Path(data["path"]) / listing
                observed[split] = listing.read_text().splitlines()
            weights = project / "run" / "weights"
            weights.mkdir(parents=True)
            (weights / "last.pt").write_bytes(b"independent partial test checkpoint")
            if failure:
                raise RuntimeError("deliberate native training failure")
            (weights / "best.pt").write_bytes(b"independent best test checkpoint")
            return SimpleNamespace(results_dict={"test_metric": 0.25})

    @contextmanager
    def offline(path):
        observed["offline_directory"] = Path(path)
        yield torch, SimpleNamespace(YOLO=Model)

    monkeypatch.setattr(training, "_offline_runtime", offline)
    monkeypatch.setattr(training, "_versions", lambda: {"test-runtime": "fake"})
    return observed


def test_training_consumes_private_verified_snapshot_and_from_scratch_cpu_settings(
    dataset, tmp_path, monkeypatch
):
    observed = install_fake_training(monkeypatch)
    before = {p.relative_to(dataset): p.read_bytes() for p in dataset.rglob("*") if p.is_file()}
    output = tmp_path / "training"
    report = train_recording_yolo(
        dataset,
        output,
        actor_config(tmp_path),
        epochs=2,
        image_size=64,
        batch=2,
        seed=31,
        threads=2,
    )
    assert report["scope"] == "authorized_recordings"
    assert report["settings"]["pretrained"] is False
    assert observed["seed"] == 31
    assert observed["threads"] == 2
    assert observed["arguments"]["device"] == "cpu"
    assert observed["arguments"]["workers"] == 0
    assert observed["arguments"]["pretrained"] is False
    assert observed["arguments"]["epochs"] == 2
    assert observed["arguments"]["imgsz"] == 64
    assert observed["config"].is_relative_to(output)
    for split in ("train", "val"):
        assert len(observed[split]) == 1
        for filename in observed[split]:
            assert Path(filename).is_relative_to(output / "input_snapshot")
            assert not Path(filename).is_relative_to(dataset)
    assert {
        p.relative_to(dataset): p.read_bytes() for p in dataset.rglob("*") if p.is_file()
    } == before
    assert (output / "training.json").is_file()
    assert (output / "run/weights/best.pt").is_file()
    validate_recording_dataset(output / "input_snapshot")


def test_failed_training_preserves_snapshot_partial_checkpoint_and_failure_record(
    dataset, tmp_path, monkeypatch
):
    install_fake_training(monkeypatch, failure=True)
    output = tmp_path / "failed-training"
    with pytest.raises(RuntimeError, match="deliberate native training failure"):
        train_recording_yolo(dataset, output, actor_config(tmp_path), image_size=64, batch=2)
    assert (output / "input_snapshot/manifest.json").is_file()
    assert (output / "run/weights/last.pt").read_bytes() == b"independent partial test checkpoint"
    assert (output / "training-failure.json").is_file()
    assert not (output / "training.json").exists()
    with pytest.raises(FileExistsError):
        train_recording_yolo(dataset, output, actor_config(tmp_path), image_size=64, batch=2)


@pytest.mark.skipif(
    os.environ.get("MAPLE_TRAINING_SMOKE") != "1",
    reason="opt-in native recording CPU training, ONNX export and inference smoke",
)
def test_native_recording_training_reads_actual_data_and_exports_two_class_model(tmp_path, capsys):
    from maple_vision.onnx_detector import ModelManifest, OnnxDetector
    from maple_vision.scene import ImageFrame
    from maple_vision.training import export_yolo

    recording, annotations, document = case(tmp_path, draw_shapes=True)
    document["frames"][1]["split"] = "train"
    document["frames"][2]["split"] = "val"
    write(annotations, document)
    dataset = tmp_path / "native-dataset"
    create_recording_dataset(recording, annotations, dataset)
    original_image_open = Image.open
    result = train_recording_yolo(
        dataset,
        tmp_path / "native-training",
        actor_config(tmp_path),
        epochs=1,
        image_size=64,
        batch=2,
        seed=17,
        threads=2,
    )
    assert Image.open is original_image_open
    assert result["scope"] == "authorized_recordings"
    assert result["settings"]["pretrained"] is False
    assert result["effective_cpu_threads"] == 2
    assert Path(result["weights"]).is_file()
    assert validate_recording_dataset(dataset)["split_frames"] == {"train": 2, "val": 1}
    assert validate_recording_dataset(tmp_path / "native-training/input_snapshot")["validated"]
    exported = export_yolo(
        Path(result["weights"]),
        tmp_path / "native-export",
        image_size=64,
        scope="authorized_recordings",
    )
    assert Image.open is original_image_open
    manifest = ModelManifest.load(Path(exported["manifest"]))
    assert manifest.scope == "authorized_recordings"
    assert manifest.class_names == ("player", "actor_caption")
    assert manifest.input_width == manifest.input_height == 64
    assert manifest.output_format == "raw_xywh"
    detector = OnnxDetector(
        Path(exported["model"]), Path(exported["manifest"]), confidence_threshold=0.0
    )
    image = ImageFrame.from_file(dataset / "images/train/00000000.png")
    detections = detector.detect(image)
    # A zero threshold exercises decoding without any localization, recall,
    # confidence or accuracy acceptance claim for a one-epoch toy model.
    assert detections
    assert all(item.class_id in manifest.class_names for item in detections)
    assert detector.loaded_model_sha256 == manifest.model_sha256
    assert exported["smoke_inference"] == "passed"
    assert capsys.readouterr().out == ""


def test_import_does_not_require_heavy_training_or_inference_libraries(tmp_path):
    code = """
import builtins
real_import = builtins.__import__
def limited(name, *args, **kwargs):
    if name.partition('.')[0] in {'torch', 'ultralytics', 'onnxruntime'}:
        raise ImportError('optional library intentionally unavailable')
    return real_import(name, *args, **kwargs)
builtins.__import__ = limited
import maple_vision.recording_dataset
import maple_vision.recording_training
import maple_vision.recording_candidates
print('imports remain optional')
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).parents[1] / "src")
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "imports remain optional"
