"""Independent split-overlay and scoring oracles for source-group assignments."""

import copy
import hashlib
import json
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from maple_vision.catalog import canonical_json
from maple_vision.contracts import Detection
from maple_vision.onnx_detector import ModelManifest
from maple_vision.recording_candidate_evaluation import benchmark_recording_candidates
from maple_vision.recording_candidates import RecordingRegionDetector
from maple_vision.recording_collection import create_recording_collection
from maple_vision.recording_dataset import create_recording_dataset
from maple_vision.recording_reference_projection import (
    benchmark_recording_assigned_candidates,
    create_recording_reference_projection,
    validate_recording_reference_projection,
)
from maple_vision.recording_tracking import track_recording
from maple_vision.recordings import import_recording

REGION = (8, 4, 40, 36)
CLASSES = ["player", "actor_caption"]


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def write(path, document):
    path.write_text(canonical_json(document) + "\n", encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _reference(root, name, color, splits, *, partial=False):
    directory = root / name
    directory.mkdir()
    images = directory / "authored-pixels"
    images.mkdir()
    for index in range(4):
        picture = Image.new("RGB", (64, 48), (color, 20 + index * 15, 60))
        drawing = ImageDraw.Draw(picture)
        drawing.rectangle((10, 7, 17, 14), fill=(220, 40, 70))
        drawing.rectangle((9, 16, 21, 18), fill=(210, 210, 230))
        picture.save(images / f"{index:04}.png")
    recording = directory / "recording"
    import_recording(
        images,
        recording,
        source_uri=f"urn:test:independent-projection-{name}",
        permission="self_authored",
        license="CC0",
        fps=20,
    )
    source_raw = (recording / "manifest.json").read_bytes()
    source = json.loads(source_raw)
    frames = [
        {
            "source_sequence": index,
            "frame_rgb_sha256": source["frames"][index]["rgb_sha256"],
            "split": split,
            "complete_classes": [] if partial or index == 3 else CLASSES.copy(),
            "objects": [
                {"object_id": "body", "class_id": "player", "bbox": [10, 7, 18, 15]},
                {"object_id": "caption", "class_id": "actor_caption", "bbox": [9, 16, 22, 19]},
            ],
            "associations": [{"player_id": "body", "caption_id": "caption"}],
            "association_coverage": "partial" if partial or index == 3 else "complete",
            "note": f"Independent authored reference {name}/{index}; historical use preserved.",
        }
        for index, split in enumerate(splits)
    ]
    document = {
        "schema_version": 1,
        "kind": "recording_detection_annotations",
        "domain": "authorized_recordings",
        "reviewer": "authored-projection-oracle",
        "source_sha256": source["source_sha256"],
        "session_id": source["session_id"],
        "manifest_sha256": sha(canonical_json(source).encode()),
        "region": list(REGION),
        "frames": frames,
    }
    annotations = directory / "original-annotations.json"
    write(annotations, document)
    return SimpleNamespace(
        directory=directory,
        recording=recording,
        annotations=annotations,
        source=source,
        source_raw=source_raw,
        annotation_raw=annotations.read_bytes(),
        document=document,
    )


@pytest.fixture
def collection_case(tmp_path):
    train = _reference(tmp_path, "train_ref", 31, ("excluded",) * 4)
    val = _reference(tmp_path, "val_ref", 89, ("train", "val", "excluded", "excluded"))
    partial = _reference(tmp_path, "partial_ref", 151, ("excluded",) * 4, partial=True)
    dataset = val.directory / "old-dataset"
    create_recording_dataset(val.recording, val.annotations, dataset)
    references = []
    groups = []
    selections = []
    bindings = []
    for name, case, split in (
        ("train_ref", train, "train"),
        ("val_ref", val, "val"),
        ("partial_ref", partial, "train"),
    ):
        old_dataset = name == "val_ref"
        references.append(
            {
                "reference_id": name,
                "kind": "recording_dataset_v1" if old_dataset else "recording_reference",
                "source_sha256": case.source["source_sha256"],
                "session_id": case.source["session_id"],
                "source_manifest_sha256": case.document["manifest_sha256"],
                "source_manifest_file_sha256": sha(case.source_raw),
                "annotations_sha256": sha(case.annotation_raw),
                "dataset_manifest_sha256": sha((dataset / "manifest.json").read_bytes())
                if old_dataset
                else None,
                "previous_use": ["historical_development" if old_dataset else "reviewed_excluded"],
            }
        )
        groups.append(
            {
                "group_id": name + "_group",
                "source_sha256s": [case.source["source_sha256"]],
                "split": split,
                "reason": "Self-authored source family; no independent real-session claim.",
                "reviewer": "authored-projection-oracle",
            }
        )
        selections.append(
            {
                "reference_id": name,
                "source_sequences": [] if name == "partial_ref" else [0, 1],
                "omission_reason": "Leave the remaining reference frames unassigned.",
            }
        )
        bindings.append(
            {
                "reference_id": name,
                **(
                    {"path": str(dataset), "annotations": None}
                    if old_dataset
                    else {"path": str(case.recording), "annotations": str(case.annotations)}
                ),
            }
        )
    assignment = tmp_path / "assignment.json"
    write(
        assignment,
        {
            "schema_version": 1,
            "kind": "recording_collection_assignment",
            "scope": "development",
            "split_unit": "source_groups_development",
            "classes": CLASSES,
            "reviewer": "authored-projection-oracle",
            "references": references,
            "source_groups": groups,
            "selections": selections,
            "independent_session_evaluation": False,
        },
    )
    bindings_file = tmp_path / "bindings.json"
    write(
        bindings_file,
        {
            "schema_version": 1,
            "kind": "recording_collection_bindings",
            "references": bindings,
        },
    )
    collection = tmp_path / "collection"
    create_recording_collection(assignment, bindings_file, collection)
    return SimpleNamespace(
        root=tmp_path,
        collection=collection,
        train=train,
        val=val,
        partial=partial,
        assignment=assignment,
    )


def project(case, *, reference="val_ref", name="projection", **kwargs):
    path = case.root / name
    receipt = create_recording_reference_projection(case.collection, reference, path, **kwargs)
    return path, receipt


def test_only_split_changes_and_both_original_identities_survive(collection_case):
    case = collection_case
    projection, receipt = project(case, source_sequences=(0, 1))
    actual = read(projection / "projected-annotations.json")
    expected = copy.deepcopy(case.val.document)
    for index, frame in enumerate(expected["frames"]):
        frame["split"] = "evaluation" if index < 2 else "excluded"
    assert actual == expected
    assert case.val.annotations.read_bytes() == case.val.annotation_raw
    archived = case.collection / "references/val_ref/annotations.json"
    assert archived.read_bytes() == case.val.annotation_raw
    assert receipt["frame_uses"] == [
        {"source_sequence": 0, "original_split": "train", "experiment_split": "val"},
        {"source_sequence": 1, "original_split": "val", "experiment_split": "val"},
    ]
    assert receipt["original_annotations_sha256"] == sha(case.val.annotation_raw)
    assert receipt["projected_annotations_sha256"] == sha(
        (projection / "projected-annotations.json").read_bytes()
    )
    assert receipt["original_annotations_sha256"] != receipt["projected_annotations_sha256"]
    assert receipt["assignment_sha256"] == sha(case.assignment.read_bytes())
    assert receipt["collection_manifest_sha256"] == sha(
        (case.collection / "manifest.json").read_bytes()
    )
    assert receipt["reference_kind"] == "recording_dataset_v1"
    assert receipt["independent_session_evaluation"] is False
    assert set(path.name for path in projection.iterdir()) == {
        "projection.json",
        "projected-annotations.json",
    }
    assert validate_recording_reference_projection(case.collection, projection) == {
        key: value for key, value in receipt.items() if key != "output"
    }


def test_excluded_training_reference_requires_explicit_training_diagnostic_purpose(collection_case):
    case = collection_case
    with pytest.raises(ValueError, match="purpose"):
        project(case, reference="train_ref")
    assert not (case.root / "projection").exists()
    projection, receipt = project(
        case, reference="train_ref", purpose="development_diagnostic", source_sequences=(0, 1)
    )
    assert receipt["experiment_split"] == "train"
    assert all(item["original_split"] == "excluded" for item in receipt["frame_uses"])
    assert [
        frame["split"] for frame in read(projection / "projected-annotations.json")["frames"]
    ] == [
        "evaluation",
        "evaluation",
        "excluded",
        "excluded",
    ]
    assert case.train.annotations.read_bytes() == case.train.annotation_raw


@pytest.mark.parametrize("sequences", [(0,), (0, 1, 2), (1, 0), (), (False, 1), [0, 1]])
def test_cannot_silently_remove_or_promote_reference_frames(collection_case, sequences):
    with pytest.raises(ValueError, match="all and only"):
        project(collection_case, source_sequences=sequences)
    assert not (collection_case.root / "projection").exists()


@pytest.mark.parametrize("reference", ["partial_ref", "absent", "../val_ref"])
def test_unassigned_or_unknown_references_cannot_be_projected(collection_case, reference):
    with pytest.raises(ValueError, match="assigned|present"):
        project(collection_case, reference=reference, purpose="development_diagnostic")


@pytest.mark.parametrize("purpose", ["evaluation", "test", "development_diagnostic", None])
def test_validation_assignment_cannot_be_relabelled_as_other_purpose(collection_case, purpose):
    with pytest.raises(ValueError, match="purpose"):
        project(collection_case, purpose=purpose)


@pytest.mark.parametrize("change", ["box", "note", "region", "split", "coverage", "object_id"])
def test_rehashed_projection_edits_are_rejected_against_original(collection_case, change):
    case = collection_case
    projection, _ = project(case)
    labels = projection / "projected-annotations.json"
    document = read(labels)
    if change == "box":
        document["frames"][0]["objects"][0]["bbox"][0] += 1
    elif change == "note":
        document["frames"][0]["note"] = "rewritten review"
    elif change == "region":
        document["region"][0] += 1
    elif change == "split":
        document["frames"][2]["split"] = "evaluation"
    elif change == "coverage":
        document["frames"][1]["complete_classes"] = []
    else:
        document["frames"][0]["objects"][0]["object_id"] = "renamed"
    write(labels, document)
    manifest = read(projection / "projection.json")
    manifest["projected_annotations_sha256"] = sha(labels.read_bytes())
    write(projection / "projection.json", manifest)
    with pytest.raises(ValueError, match="projection manifest|split-only"):
        validate_recording_reference_projection(case.collection, projection)


@pytest.mark.parametrize(
    "field", ["purpose", "original_annotations_sha256", "frame_uses", "unknown"]
)
def test_sidecar_identity_and_provenance_are_rederived(collection_case, field):
    case = collection_case
    projection, _ = project(case)
    path = projection / "projection.json"
    manifest = read(path)
    manifest[field] = (
        "development_diagnostic"
        if field == "purpose"
        else []
        if field == "frame_uses"
        else "0" * 64
    )
    write(path, manifest)
    with pytest.raises(ValueError):
        validate_recording_reference_projection(case.collection, projection)


@pytest.mark.parametrize("extra", ["file", "empty_directory", "symlink"])
def test_projection_inventory_is_exact(collection_case, extra):
    case = collection_case
    projection, _ = project(case)
    extra_path = projection / "extra"
    if extra == "file":
        extra_path.write_text("unexpected", encoding="utf-8")
    elif extra == "empty_directory":
        extra_path.mkdir()
    else:
        try:
            extra_path.symlink_to(case.val.annotations)
        except OSError:
            pytest.skip("symlink creation unavailable")
    with pytest.raises(ValueError):
        validate_recording_reference_projection(case.collection, projection)


def test_projection_create_only_and_outside_immutable_inputs(collection_case):
    case = collection_case
    projection, _ = project(case)
    before = (projection / "projection.json").read_bytes()
    with pytest.raises(FileExistsError):
        project(case)
    assert (projection / "projection.json").read_bytes() == before
    with pytest.raises(ValueError, match="outside"):
        create_recording_reference_projection(
            case.collection, "val_ref", case.collection / "nested-projection"
        )


def _tracking(case, monkeypatch, reference="val"):
    source = getattr(case, reference)
    seen = []

    class AuthoredOnnx:
        def __init__(self, model, manifest, *, confidence_threshold, iou_threshold):
            self.manifest = ModelManifest(
                "a" * 64, tuple(CLASSES), 64, 64, "raw_xywh", "authorized_recordings"
            )
            self.loaded_model_sha256 = "a" * 64
            self.confidence_threshold = confidence_threshold
            self.iou_threshold = iou_threshold
            self.runtime_settings = {"providers": ["self-authored-projection-oracle"]}

        def detect(self, frame):
            assert (frame.width, frame.height) == (32, 32)
            assert not hasattr(frame, "annotations")
            seen.append(frame.sequence)
            # Hand-authored crop coordinates, independently translated by the
            # production region detector before matching original-image truth.
            return (
                Detection("player", (2, 3, 10, 11), 0.95),
                Detection("actor_caption", (1, 12, 14, 15), 0.95),
            )

    monkeypatch.setattr("maple_vision.recording_candidates.OnnxDetector", AuthoredOnnx)
    detector = RecordingRegionDetector(
        source.recording,
        case.root / "unused-model.onnx",
        case.root / "unused-manifest.json",
        region=REGION,
    )
    replay = case.root / "replay"
    track_recording(source.recording, replay, detector, preview_max_frames=2)
    seen.clear()
    return replay, detector, seen


def test_assigned_benchmark_scores_all_selected_frames_without_rewriting_source(
    collection_case, monkeypatch
):
    case = collection_case
    projection, receipt = project(case)
    replay, detector, seen = _tracking(case, monkeypatch)
    with pytest.raises(ValueError, match="evaluation/excluded"):
        benchmark_recording_candidates(
            case.val.recording, replay, case.val.annotations, case.root / "legacy.json", detector
        )
    output = case.root / "assigned-score.json"
    result = benchmark_recording_assigned_candidates(
        case.val.recording,
        replay,
        case.val.annotations,
        case.collection,
        projection,
        output,
        detector,
    )
    assert seen == [0, 1, 2, 3]
    assert result == read(output)
    assert result["kind"] == "recording_assigned_candidate_benchmark"
    assert result["reviewed_frames"] == 2
    assert result["frames_processed"] == 4
    assert result["original_annotations_sha256"] == sha(case.val.annotation_raw)
    assert result["projected_annotations_sha256"] == receipt["projected_annotations_sha256"]
    assert result["independent_session_evaluation"] is False
    assert result["reference_projection"]["purpose"] == "development_validation"
    for name in CLASSES:
        metrics = result["class_metrics_on_complete_frames"][name]
        assert metrics["images"] == 2
        assert {key: metrics["micro"][key] for key in ("tp", "fp", "fn")} == {
            "tp": 2,
            "fp": 0,
            "fn": 0,
        }
        assert metrics["micro"]["precision"] == 1.0
        assert metrics["micro"]["recall"] == 1.0
        assert result["known_reference_coverage"][name]["reference_objects"] == 2
    assert [row["review_status"] for row in result["diagnostics"]] == [
        "evaluation",
        "evaluation",
        "excluded",
        "excluded",
    ]
    assert case.val.annotations.read_bytes() == case.val.annotation_raw
    assert not list(case.root.glob(".maple-assigned-benchmark-*"))


@pytest.mark.parametrize("change", ["source_manifest", "original_annotation", "source_pixel"])
def test_scoring_rejects_changed_original_before_any_inference(
    collection_case, monkeypatch, change
):
    case = collection_case
    projection, _ = project(case)
    replay, detector, seen = _tracking(case, monkeypatch)
    if change == "source_manifest":
        path = case.val.recording / "manifest.json"
        manifest = read(path)
        manifest["frames"][0]["timestamp_ms"] += 1
        write(path, manifest)
    elif change == "original_annotation":
        document = read(case.val.annotations)
        document["frames"][0]["note"] = "changed before scoring"
        write(case.val.annotations, document)
    else:
        frame = case.val.source["frames"][0]
        path = case.val.recording / frame["file"]
        picture = Image.open(path).convert("RGB")
        picture.putpixel((0, 0), (255, 0, 255))
        picture.save(path)
    output = case.root / "rejected.json"
    with pytest.raises(ValueError):
        benchmark_recording_assigned_candidates(
            case.val.recording,
            replay,
            case.val.annotations,
            case.collection,
            projection,
            output,
            detector,
        )
    assert seen == []
    assert not output.exists()


def test_collection_change_during_scoring_cannot_publish_result(collection_case, monkeypatch):
    case = collection_case
    projection, _ = project(case)
    replay, detector, _ = _tracking(case, monkeypatch)
    original = benchmark_recording_candidates

    def mutate_after_scoring(*args, **kwargs):
        result = original(*args, **kwargs)
        path = case.collection / "references/val_ref/annotations.json"
        document = read(path)
        document["frames"][0]["note"] = "changed during scoring"
        write(path, document)
        return result

    monkeypatch.setattr(
        "maple_vision.recording_reference_projection.benchmark_recording_candidates",
        mutate_after_scoring,
    )
    output = case.root / "rejected.json"
    with pytest.raises(ValueError):
        benchmark_recording_assigned_candidates(
            case.val.recording,
            replay,
            case.val.annotations,
            case.collection,
            projection,
            output,
            detector,
        )
    assert not output.exists()
    assert not list(case.root.glob(".maple-assigned-benchmark-*"))


def test_failed_projection_publication_removes_only_its_own_incomplete_output(
    collection_case, monkeypatch
):
    case = collection_case
    original = type(case.root).rename

    def fail_manifest_move(path, target):
        if path.name == "projection.json":
            raise OSError("authored move failure")
        return original(path, target)

    monkeypatch.setattr(type(case.root), "rename", fail_manifest_move)
    with pytest.raises(OSError, match="authored move failure"):
        project(case)
    assert not (case.root / "projection").exists()
    assert not list(case.root.glob(".projection-*"))
    assert case.val.annotations.read_bytes() == case.val.annotation_raw
