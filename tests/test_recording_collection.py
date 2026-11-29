"""Independent pixel, provenance and split-leakage checks for source collections."""

import copy
import hashlib
import json
import shutil
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from maple_vision.catalog import canonical_json
from maple_vision.recording_collection import (
    create_recording_collection,
    validate_recording_collection,
)
from maple_vision.recording_dataset import create_recording_dataset
from maple_vision.recordings import import_recording


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def write(path, value):
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")


def collection_case(tmp_path, *, dataset_val=False, duplicate=None):
    """Self-authored two-source fixture; no real recording/model assets."""
    refs = {}
    references = []
    bindings = []
    groups = []
    selections = []
    rng = np.random.default_rng(804191)
    originals = []
    for name, split, region in (
        ("first", "train", [8, 4, 40, 36]),
        ("second", "val", [8, 4, 40, 36]),
    ):
        directory = tmp_path / name
        directory.mkdir()
        pngs = directory / "pngs"
        pngs.mkdir()
        arrays = [rng.integers(0, 256, (48, 64, 3), dtype=np.uint8) for _ in range(3)]
        if name == "first":
            originals = arrays
        elif duplicate == "source":
            arrays[0] = originals[0].copy()
        elif duplicate == "crop":
            arrays[0][4:36, 8:40] = originals[0][4:36, 8:40]
        for index, array in enumerate(arrays):
            Image.fromarray(array).save(pngs / f"{index:03}.png")
        recording = directory / "recording"
        import_recording(
            pngs,
            recording,
            source_uri=f"urn:test:collection-{name}",
            permission="explicit_permission",
            license="Self-authored synthetic test images",
            fps=30,
        )
        source_raw = (recording / "manifest.json").read_bytes()
        source = json.loads(source_raw)
        frames = []
        for index in range(3):
            frames.append(
                {
                    "source_sequence": index,
                    "frame_rgb_sha256": source["frames"][index]["rgb_sha256"],
                    "split": ("train", "val", "excluded")[index]
                    if dataset_val and name == "second"
                    else "excluded",
                    "complete_classes": ["player", "actor_caption"],
                    "objects": [
                        {"object_id": "body", "class_id": "player", "bbox": [10, 7, 18, 15]},
                        {
                            "object_id": "caption",
                            "class_id": "actor_caption",
                            "bbox": [9, 16, 22, 19],
                        },
                    ],
                    "associations": [{"player_id": "body", "caption_id": "caption"}],
                    "association_coverage": "complete",
                    "note": "Independent synthetic review",
                }
            )
        annotations = {
            "schema_version": 1,
            "kind": "recording_detection_annotations",
            "domain": "authorized_recordings",
            "reviewer": "test-author",
            "session_id": source["session_id"],
            "source_sha256": source["source_sha256"],
            "manifest_sha256": sha(canonical_json(source).encode()),
            "region": region,
            "frames": frames,
        }
        annotation_path = directory / "annotations.json"
        write(annotation_path, annotations)
        dataset = None
        if dataset_val and name == "second":
            dataset = directory / "dataset"
            create_recording_dataset(recording, annotation_path, dataset)
        references.append(
            {
                "reference_id": name,
                "kind": "recording_dataset_v1" if dataset else "recording_reference",
                "source_sha256": source["source_sha256"],
                "session_id": source["session_id"],
                "source_manifest_sha256": sha(canonical_json(source).encode()),
                "source_manifest_file_sha256": sha(source_raw),
                "annotations_sha256": sha(annotation_path.read_bytes()),
                "dataset_manifest_sha256": sha((dataset / "manifest.json").read_bytes())
                if dataset
                else None,
                "previous_use": ["historical_training", "historical_validation"]
                if dataset
                else ["reference_review"],
            }
        )
        bindings.append(
            {
                "reference_id": name,
                "path": str(dataset or recording),
                "annotations": None if dataset else str(annotation_path),
            }
        )
        groups.append(
            {
                "group_id": f"{name}_group",
                "source_sha256s": [source["source_sha256"]],
                "split": split,
                "reason": "Distinct self-authored source group",
                "reviewer": "test-author",
            }
        )
        selections.append(
            {
                "reference_id": name,
                "source_sequences": [0, 1] if split == "train" or dataset else [0],
                "omission_reason": "Not selected for this development attempt",
            }
        )
        refs[name] = {
            "recording": recording,
            "annotations": annotation_path,
            "document": annotations,
            "source": source,
            "arrays": arrays,
            "dataset": dataset,
        }
    document = {
        "schema_version": 1,
        "kind": "recording_collection_assignment",
        "scope": "development",
        "split_unit": "source_groups_development",
        "classes": ["player", "actor_caption"],
        "reviewer": "test-author",
        "references": references,
        "source_groups": groups,
        "selections": selections,
        "independent_session_evaluation": False,
    }
    binding_document = {
        "schema_version": 1,
        "kind": "recording_collection_bindings",
        "references": bindings,
    }
    assignment_path, bindings_path = tmp_path / "assignment.json", tmp_path / "bindings.json"
    write(assignment_path, document)
    write(bindings_path, binding_document)
    return {
        "assignment": assignment_path,
        "bindings": bindings_path,
        "document": document,
        "binding_document": binding_document,
        "references": refs,
    }


def build(case, output):
    return create_recording_collection(case["assignment"], case["bindings"], output)


def update_assignment(case):
    write(case["assignment"], case["document"])


def update_reviews(case, name):
    reference = case["references"][name]
    write(reference["annotations"], reference["document"])
    specification = next(
        item for item in case["document"]["references"] if item["reference_id"] == name
    )
    specification["annotations_sha256"] = sha(reference["annotations"].read_bytes())
    update_assignment(case)


def test_collection_preserves_originals_and_rederives_source_bound_views(tmp_path):
    case = collection_case(tmp_path)
    original_files = {
        path: path.read_bytes()
        for path in (
            case["assignment"],
            *(reference["annotations"] for reference in case["references"].values()),
        )
    }
    output = tmp_path / "collection"
    receipt = build(case, output)
    manifest = json.loads((output / "manifest.json").read_bytes())
    assert receipt["validated"] is True
    assert receipt["split_frames"] == {"train": 2, "val": 1}
    assert receipt["class_counts"] == {
        "train": {"player": 2, "actor_caption": 2},
        "val": {"player": 1, "actor_caption": 1},
    }
    assert receipt["independent_session_evaluation"] is False
    assert receipt["statistics"]["physical_frames"] == 3
    assert receipt["statistics"]["roi_views"] == 3
    assert receipt["statistics"]["sources"] == 2
    assert receipt["statistics"]["split_source_groups"] == {"train": 1, "val": 1}
    assert len(receipt["omitted_frames"]) == 3
    assert all(sample["original_split"] == "excluded" for sample in manifest["samples"])
    assert len({sample["sample_id"] for sample in manifest["samples"]}) == 3
    assert [sample["source_sequence"] for sample in manifest["samples"]] == [0, 1, 0]
    assert not (output / "bindings.json").exists()
    for path, raw in original_files.items():
        assert path.read_bytes() == raw
    for sample in manifest["samples"]:
        reference = case["references"][sample["reference_id"]]
        array = reference["arrays"][sample["source_sequence"]]
        assert (
            Image.open(output / sample["source_image"]).convert("RGB").tobytes() == array.tobytes()
        )
        crop = Image.open(output / sample["image"]).convert("RGB")
        assert crop.tobytes() == array[4:36, 8:40].tobytes()
        assert (
            output / sample["label"]
        ).read_text() == "0 0.1875 0.21875 0.25 0.25\n1 0.234375 0.421875 0.40625 0.09375\n"
        expected_id = sha(
            canonical_json(
                {
                    "source_sha256": reference["source"]["source_sha256"],
                    "source_sequence": sample["source_sequence"],
                    "region": [8, 4, 40, 36],
                }
            ).encode()
        )
        assert sample["sample_id"] == expected_id
    for reference in case["references"].values():
        shutil.rmtree(reference["recording"])
        reference["annotations"].unlink()
    case["assignment"].unlink()
    case["bindings"].unlink()
    portable = validate_recording_collection(output)
    assert portable == {key: value for key, value in receipt.items() if key != "output"}


def test_existing_dataset_use_is_overlaid_without_rewriting_its_original_splits(tmp_path):
    case = collection_case(tmp_path, dataset_val=True)
    original = case["references"]["second"]["dataset"]
    before = {
        path.relative_to(original): path.read_bytes()
        for path in original.rglob("*")
        if path.is_file()
    }
    output = tmp_path / "collection"
    receipt = build(case, output)
    assert receipt["split_frames"] == {"train": 2, "val": 2}
    rows = [
        sample
        for sample in json.loads((output / "manifest.json").read_bytes())["samples"]
        if sample["reference_id"] == "second"
    ]
    assert [row["original_split"] for row in rows] == ["train", "val"]
    assert [row["split"] for row in rows] == ["val", "val"]
    assert {
        path.relative_to(original): path.read_bytes()
        for path in original.rglob("*")
        if path.is_file()
    } == before
    shutil.rmtree(original)
    assert validate_recording_collection(output)["frames"] == 4


def test_dataset_reference_cannot_select_pixels_only_mentioned_by_omitted_annotations(tmp_path):
    case = collection_case(tmp_path, dataset_val=True)
    case["document"]["selections"][1]["source_sequences"] = [0, 1, 2]
    update_assignment(case)
    with pytest.raises(ValueError, match="stored source pixels"):
        build(case, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize("which", ["first", "second"])
def test_incomplete_class_review_is_not_silently_training_background(tmp_path, which):
    case = collection_case(tmp_path)
    case["references"][which]["document"]["frames"][0]["complete_classes"] = ["player"]
    update_reviews(case, which)
    with pytest.raises(ValueError, match="both classes"):
        build(case, tmp_path / "bad")


@pytest.mark.parametrize("kind", ["source", "crop"])
def test_distinct_source_hashes_do_not_hide_cross_split_pixel_duplicates(tmp_path, kind):
    case = collection_case(tmp_path, duplicate=kind)
    assert (
        case["document"]["references"][0]["source_sha256"]
        != case["document"]["references"][1]["source_sha256"]
    )
    with pytest.raises(ValueError, match="RGB leaked"):
        build(case, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize(
    "mutation",
    [
        "second_group",
        "missing_group",
        "unbound_group",
        "test_split",
        "independent_claim",
        "sequence_bool",
        "sequence_duplicate",
        "sequence_unordered",
        "empty_val",
        "missing_selection",
        "unknown_reference",
        "blank_history",
        "path_id",
        "windows_id",
        "case_alias",
    ],
)
def test_assignment_rejects_split_escape_and_ambiguous_selections(tmp_path, mutation):
    case = collection_case(tmp_path)
    document = case["document"]
    if mutation == "second_group":
        document["source_groups"][1]["source_sha256s"].append(
            document["references"][0]["source_sha256"]
        )
    elif mutation == "missing_group":
        document["source_groups"].pop()
    elif mutation == "unbound_group":
        document["source_groups"][1]["source_sha256s"] = ["f" * 64]
    elif mutation == "test_split":
        document["source_groups"][1]["split"] = "test"
    elif mutation == "independent_claim":
        document["independent_session_evaluation"] = True
    elif mutation.startswith("sequence_"):
        document["selections"][0]["source_sequences"] = {
            "sequence_bool": [True],
            "sequence_duplicate": [0, 0],
            "sequence_unordered": [1, 0],
        }[mutation]
    elif mutation == "empty_val":
        document["selections"][1]["source_sequences"] = []
    elif mutation == "missing_selection":
        document["selections"].pop()
    elif mutation == "unknown_reference":
        document["selections"][1]["reference_id"] = "other"
    elif mutation == "blank_history":
        document["references"][0]["previous_use"] = []
    elif mutation == "path_id":
        document["references"][0]["reference_id"] = "../first"
    elif mutation == "windows_id":
        document["references"][0]["reference_id"] = "CON"
    elif mutation == "case_alias":
        document["references"][1]["reference_id"] = "FIRST"
    update_assignment(case)
    with pytest.raises(ValueError):
        build(case, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize(
    "field",
    [
        "source_sha256",
        "session_id",
        "source_manifest_sha256",
        "source_manifest_file_sha256",
        "annotations_sha256",
    ],
)
def test_reference_hashes_are_bound_to_original_metadata(tmp_path, field):
    case = collection_case(tmp_path)
    case["document"]["references"][0][field] = "0" * 64
    if field == "source_sha256":
        case["document"]["source_groups"][0]["source_sha256s"] = ["0" * 64]
    update_assignment(case)
    with pytest.raises(ValueError):
        build(case, tmp_path / "bad")


def add_reference_alias(case, name, *, region=None, selected=(0,), original_note="Alias review"):
    original = case["references"]["first"]
    document = copy.deepcopy(original["document"])
    if region is not None:
        document["region"] = region
    document["frames"][0]["note"] = original_note
    annotations = original["annotations"].with_name(f"{name}.json")
    write(annotations, document)
    specification = copy.deepcopy(case["document"]["references"][0])
    specification.update(reference_id=name, annotations_sha256=sha(annotations.read_bytes()))
    case["document"]["references"].append(specification)
    case["document"]["selections"].append(
        {
            "reference_id": name,
            "source_sequences": list(selected),
            "omission_reason": "Separate explicit view",
        }
    )
    case["binding_document"]["references"].append(
        {"reference_id": name, "path": str(original["recording"]), "annotations": str(annotations)}
    )
    write(case["bindings"], case["binding_document"])
    update_assignment(case)


@pytest.mark.parametrize("selected", [(0,), ()])
def test_changed_annotation_version_or_alias_cannot_duplicate_physical_roi(tmp_path, selected):
    case = collection_case(tmp_path)
    add_reference_alias(case, "alias", selected=selected)
    with pytest.raises(ValueError, match="same source ROI"):
        build(case, tmp_path / "bad")


def test_multiple_rois_share_source_storage_and_keep_physical_frame_counts(tmp_path):
    case = collection_case(tmp_path)
    add_reference_alias(case, "wide", region=[0, 0, 48, 40], selected=(0,))
    output = tmp_path / "collection"
    receipt = build(case, output)
    assert receipt["frames"] == 4
    assert receipt["statistics"]["physical_frames"] == 3
    assert receipt["statistics"]["unique_source_png_files"] == 3
    assert receipt["statistics"]["roi_views"] == 4
    assert [
        (row["reference_id"], row["source_sequence"])
        for row in receipt["omitted_views_sharing_selected_source_frames"]
    ] == [("wide", 1)]
    manifest = json.loads((output / "manifest.json").read_bytes())
    first = manifest["samples"][0]
    wide = manifest["samples"][-1]
    assert first["source_image"] == wide["source_image"]
    assert first["sample_id"] != wide["sample_id"]
    assert first["split"] == wide["split"] == "train"


def test_distinct_related_sources_can_share_one_reviewed_group(tmp_path):
    case = collection_case(tmp_path)
    # A third independent source supplies validation, while the first two related
    # sources are deliberately one train group. Source count is not group count.
    # Build a distinct third source through the fixture with a deterministic
    # source-image offset, preserving independent import/review validation.
    pngs = tmp_path / "third_pngs"
    pngs.mkdir()
    for index in range(2):
        Image.fromarray(np.full((48, 64, 3), 170 + index, dtype=np.uint8)).save(
            pngs / f"{index}.png"
        )
    recording = tmp_path / "third_recording"
    import_recording(
        pngs,
        recording,
        source_uri="urn:test:collection-third",
        permission="explicit_permission",
        license="Self-authored",
        fps=30,
    )
    source_raw = (recording / "manifest.json").read_bytes()
    source = json.loads(source_raw)
    reviews = copy.deepcopy(case["references"]["second"]["document"])
    reviews.update(
        session_id=source["session_id"],
        source_sha256=source["source_sha256"],
        manifest_sha256=sha(canonical_json(source).encode()),
    )
    reviews["frames"] = reviews["frames"][:2]
    for row, frame in zip(reviews["frames"], source["frames"], strict=True):
        row["frame_rgb_sha256"] = frame["rgb_sha256"]
    annotations = tmp_path / "third_annotations.json"
    write(annotations, reviews)
    reference = copy.deepcopy(case["document"]["references"][1])
    reference.update(
        reference_id="third",
        source_sha256=source["source_sha256"],
        session_id=source["session_id"],
        source_manifest_sha256=reviews["manifest_sha256"],
        source_manifest_file_sha256=sha(source_raw),
        annotations_sha256=sha(annotations.read_bytes()),
    )
    case["document"]["references"].append(reference)
    case["document"]["selections"].append(
        {"reference_id": "third", "source_sequences": [0], "omission_reason": "Unselected"}
    )
    case["document"]["source_groups"][0]["source_sha256s"].append(
        case["document"]["references"][1]["source_sha256"]
    )
    case["document"]["source_groups"][1]["source_sha256s"] = [source["source_sha256"]]
    case["binding_document"]["references"].append(
        {"reference_id": "third", "path": str(recording), "annotations": str(annotations)}
    )
    update_assignment(case)
    write(case["bindings"], case["binding_document"])
    receipt = build(case, tmp_path / "collection")
    assert receipt["split_frames"] == {"train": 3, "val": 1}
    assert receipt["statistics"]["split_sources"] == {"train": 2, "val": 1}
    assert receipt["statistics"]["split_source_groups"] == {"train": 1, "val": 1}


@pytest.mark.parametrize(
    "mutation",
    [
        "label",
        "crop",
        "source",
        "sample_split",
        "sample_id",
        "original_split",
        "assignment",
        "extra_file",
        "empty_directory",
        "missing_file",
        "manifest_extra",
    ],
)
def test_portable_validator_rederives_instead_of_trusting_rehashed_manifests(tmp_path, mutation):
    case = collection_case(tmp_path)
    output = tmp_path / "collection"
    build(case, output)
    manifest_path = output / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    sample = manifest["samples"][0]
    if mutation == "label":
        path = output / sample["label"]
        path.write_text("0 0.5 0.5 0.2 0.2\n", encoding="utf-8")
        sample["label_sha256"] = sha(path.read_bytes())
    elif mutation in ("crop", "source"):
        path = output / sample["image" if mutation == "crop" else "source_image"]
        image = Image.open(path).convert("RGB")
        pixel = image.getpixel((0, 0))
        image.putpixel((0, 0), (pixel[0] ^ 1, pixel[1], pixel[2]))
        image.save(path)
        sample["image_sha256" if mutation == "crop" else "source_image_sha256"] = sha(
            path.read_bytes()
        )
        sample["image_rgb_sha256" if mutation == "crop" else "source_rgb_sha256"] = sha(
            image.tobytes()
        )
    elif mutation == "sample_split":
        sample["split"] = "val"
    elif mutation == "sample_id":
        sample["sample_id"] = "e" * 64
    elif mutation == "original_split":
        sample["original_split"] = "train"
    elif mutation == "assignment":
        assignment = json.loads((output / "assignment.json").read_bytes())
        assignment["selections"][0]["source_sequences"] = [0]
        write(output / "assignment.json", assignment)
        manifest["assignment_sha256"] = sha((output / "assignment.json").read_bytes())
    elif mutation == "extra_file":
        (output / "extra.bin").write_bytes(b"extra")
    elif mutation == "empty_directory":
        (output / "untracked").mkdir()
    elif mutation == "missing_file":
        (output / sample["image"]).unlink()
    elif mutation == "manifest_extra":
        manifest["new_claim"] = True
    write(manifest_path, manifest)
    with pytest.raises(ValueError):
        validate_recording_collection(output)


def test_rehashed_assignment_cannot_send_same_source_to_two_splits(tmp_path):
    case = collection_case(tmp_path)
    output = tmp_path / "collection"
    build(case, output)
    assignment = json.loads((output / "assignment.json").read_bytes())
    assignment["source_groups"][1]["source_sha256s"].append(
        assignment["references"][0]["source_sha256"]
    )
    write(output / "assignment.json", assignment)
    manifest = json.loads((output / "manifest.json").read_bytes())
    manifest["assignment_sha256"] = sha((output / "assignment.json").read_bytes())
    write(output / "manifest.json", manifest)
    with pytest.raises(ValueError, match="multiple groups"):
        validate_recording_collection(output)


@pytest.mark.parametrize(
    "budget",
    [
        "MAX_COLLECTION_SAMPLES",
        "MAX_COLLECTION_REFERENCES",
        "MAX_COLLECTION_SOURCES",
        "MAX_COLLECTION_PIXELS",
        "MAX_COLLECTION_METADATA_BYTES",
        "MAX_COLLECTION_BYTES",
    ],
)
def test_budgets_leave_no_partial_published_collection(tmp_path, monkeypatch, budget):
    import maple_vision.recording_collection as module

    case = collection_case(tmp_path)
    monkeypatch.setattr(module, budget, 1)
    with pytest.raises(ValueError, match="budget|bounded|inventory"):
        build(case, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()
    assert not list(tmp_path.glob(".bad-*"))


def test_create_only_and_source_overlap_never_replace_existing_content(tmp_path):
    case = collection_case(tmp_path)
    output = tmp_path / "collection"
    build(case, output)
    raw = (output / "manifest.json").read_bytes()
    with pytest.raises(FileExistsError):
        build(case, output)
    assert (output / "manifest.json").read_bytes() == raw
    with pytest.raises(ValueError, match="outside its inputs"):
        build(case, case["references"]["first"]["recording"] / "output")


def test_source_changes_mid_copy_are_detected_and_cleaned(tmp_path, monkeypatch):
    import maple_vision.recording_collection as module

    case = collection_case(tmp_path)
    original_sample = module._sample
    called = False

    def mutate_after_copy(*args):
        nonlocal called
        result = original_sample(*args)
        if not called:
            called = True
            path = case["references"]["first"]["recording"] / "frames" / "000000.png"
            path.write_bytes(b"mutated after original was read")
        return result

    monkeypatch.setattr(module, "_sample", mutate_after_copy)
    with pytest.raises(ValueError, match="source PNG changed"):
        build(case, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()
    assert not list(tmp_path.glob(".bad-*"))


def test_rehashed_original_dataset_crop_claim_must_agree_with_selected_source_pixels(tmp_path):
    case = collection_case(tmp_path, dataset_val=True)
    output = tmp_path / "collection"
    build(case, output)
    original_path = output / "references" / "second" / "dataset-manifest.json"
    original = json.loads(original_path.read_bytes())
    original["samples"][0]["image_rgb_sha256"] = "0" * 64
    write(original_path, original)
    assignment_path = output / "assignment.json"
    assignment = json.loads(assignment_path.read_bytes())
    assignment["references"][1]["dataset_manifest_sha256"] = sha(original_path.read_bytes())
    write(assignment_path, assignment)
    manifest_path = output / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["references"][1]["dataset_manifest_sha256"] = sha(original_path.read_bytes())
    manifest["assignment_sha256"] = sha(assignment_path.read_bytes())
    write(manifest_path, manifest)
    with pytest.raises(ValueError, match="original dataset crop RGB"):
        validate_recording_collection(output)


def test_equivalent_crop_png_encoding_preserves_portable_pixel_contract(tmp_path):
    case = collection_case(tmp_path)
    output = tmp_path / "collection"
    build(case, output)
    manifest_path = output / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    sample = manifest["samples"][0]
    crop_path = output / sample["image"]
    before = crop_path.read_bytes()
    image = Image.open(crop_path).convert("RGB")
    image.save(crop_path, compress_level=0)
    assert crop_path.read_bytes() != before
    sample["image_sha256"] = sha(crop_path.read_bytes())
    write(manifest_path, manifest)
    assert validate_recording_collection(output)["frames"] == 3


def test_failed_publication_removes_only_its_own_reserved_output(tmp_path, monkeypatch):
    case = collection_case(tmp_path)
    output = tmp_path / "failed_output"
    original_rename = Path.rename
    moves = 0

    def fail_during_publish(self, target):
        nonlocal moves
        if Path(target).parent == output:
            moves += 1
            if moves == 2:
                raise OSError("injected partial publication failure")
        return original_rename(self, target)

    monkeypatch.setattr(Path, "rename", fail_during_publish)
    with pytest.raises(OSError, match="partial publication"):
        build(case, output)
    assert moves == 2
    assert not output.exists()
    assert not list(tmp_path.glob(".failed_output-*"))
    assert case["references"]["first"]["recording"].is_dir()


def test_rehashed_source_metadata_still_must_match_original_pixel_bytes(tmp_path):
    case = collection_case(tmp_path)
    output = tmp_path / "collection"
    build(case, output)
    source_path = output / "references" / "first" / "source-manifest.json"
    source = json.loads(source_path.read_bytes())
    source["frames"][0]["rgb_sha256"] = "0" * 64
    source["session_id"] = sha(
        canonical_json(
            {key: value for key, value in source.items() if key != "session_id"}
        ).encode()
    )
    write(source_path, source)
    reviews_path = output / "references" / "first" / "annotations.json"
    reviews = json.loads(reviews_path.read_bytes())
    reviews["session_id"] = source["session_id"]
    reviews["manifest_sha256"] = sha(canonical_json(source).encode())
    reviews["frames"][0]["frame_rgb_sha256"] = "0" * 64
    write(reviews_path, reviews)
    assignment_path = output / "assignment.json"
    assignment = json.loads(assignment_path.read_bytes())
    changes = {
        "session_id": source["session_id"],
        "source_manifest_sha256": reviews["manifest_sha256"],
        "source_manifest_file_sha256": sha(source_path.read_bytes()),
        "annotations_sha256": sha(reviews_path.read_bytes()),
    }
    assignment["references"][0].update(changes)
    write(assignment_path, assignment)
    manifest_path = output / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["references"][0].update(changes)
    manifest["assignment_sha256"] = sha(assignment_path.read_bytes())
    write(manifest_path, manifest)
    with pytest.raises(ValueError, match="source PNG differs"):
        validate_recording_collection(output)


def same_source_views_case(tmp_path, *, contradiction=None):
    """Self-authored pixels with two internally valid overlapping MP4 declarations.

    The metadata deliberately models two imports of one video. No MP4 decoder or
    real video is involved; source authenticity is outside this integrity test.
    Each annotation reviews a different frame, while both manifests cover all.
    """
    case = collection_case(tmp_path)
    original = case["references"]["first"]
    copied_recording = tmp_path / "same_video_other_import"
    shutil.copytree(original["recording"], copied_recording)
    shared_source = sha(b"self-authored shared MP4 identity")
    for name, directory, sequence in (
        ("first", original["recording"], 0),
        ("other_import", copied_recording, 1),
    ):
        source = json.loads((directory / "manifest.json").read_bytes())
        source.update(
            schema_version=2,
            source_kind="mp4",
            source_hash_basis="mp4_file",
            source_sha256=shared_source,
            source_name="self-authored.mp4",
            fps=None,
            timebase="video_presentation_ticks",
            video_clock={"stream_index": 1, "numerator": 1, "denominator": 600},
            total_source_frames=None,
            completion_reason="decoder_stopped",
        )
        if name == "other_import" and contradiction == "rgb":
            image_path = directory / "frames" / "000001.png"
            image = Image.open(image_path).convert("RGB")
            pixel = image.getpixel((0, 0))
            image.putpixel((0, 0), (pixel[0] ^ 1, pixel[1], pixel[2]))
            image.save(image_path)
            source["frames"][1].update(
                sha256=sha(image_path.read_bytes()), rgb_sha256=sha(image.tobytes())
            )
        if name == "other_import" and contradiction == "clock":
            source["video_clock"]["denominator"] = 300
        first_pts = 1200 + (1 if name == "other_import" and contradiction == "pts" else 0)
        for index, frame in enumerate(source["frames"]):
            frame.update(
                source_sha256=None,
                source_name=f"video-frame-{index:06d}",
                pts=first_pts + index * 20,
                timestamp_ms=round(index * 20 * 1000 / source["video_clock"]["denominator"]),
            )
        source["session_id"] = sha(
            canonical_json(
                {key: value for key, value in source.items() if key != "session_id"}
            ).encode()
        )
        write(directory / "manifest.json", source)
        reviews = copy.deepcopy(original["document"])
        reviews.update(
            session_id=source["session_id"],
            source_sha256=shared_source,
            manifest_sha256=sha(canonical_json(source).encode()),
        )
        reviews["frames"] = [reviews["frames"][sequence]]
        reviews["frames"][0]["frame_rgb_sha256"] = source["frames"][sequence]["rgb_sha256"]
        annotations = tmp_path / f"{name}-video-reviews.json"
        write(annotations, reviews)
        reference = copy.deepcopy(case["document"]["references"][0])
        reference.update(
            reference_id=name,
            source_sha256=shared_source,
            session_id=source["session_id"],
            source_manifest_sha256=reviews["manifest_sha256"],
            source_manifest_file_sha256=sha((directory / "manifest.json").read_bytes()),
            annotations_sha256=sha(annotations.read_bytes()),
        )
        binding = {"reference_id": name, "path": str(directory), "annotations": str(annotations)}
        selection = {
            "reference_id": name,
            "source_sequences": [sequence],
            "omission_reason": "No other reviewed frames in this reference",
        }
        if name == "first":
            case["document"]["references"][0] = reference
            case["binding_document"]["references"][0] = binding
            case["document"]["selections"][0] = selection
        else:
            case["document"]["references"].append(reference)
            case["binding_document"]["references"].append(binding)
            case["document"]["selections"].append(selection)
    case["document"]["source_groups"][0]["source_sha256s"] = [shared_source]
    update_assignment(case)
    write(case["bindings"], case["binding_document"])
    return case


def test_consistent_overlapping_source_manifests_can_select_disjoint_reviews(tmp_path):
    case = same_source_views_case(tmp_path)
    receipt = build(case, tmp_path / "collection")
    assert receipt["frames"] == 3
    assert receipt["statistics"]["sources"] == 2
    assert receipt["statistics"]["references"] == 3


@pytest.mark.parametrize("contradiction", ["rgb", "pts", "clock"])
def test_overlapping_source_metadata_agrees_even_for_unreviewed_counterparts(
    tmp_path, contradiction
):
    case = same_source_views_case(tmp_path, contradiction=contradiction)
    with pytest.raises(ValueError, match="references disagree on the same"):
        build(case, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


def test_portable_validator_checks_unreviewed_overlap_after_all_metadata_is_rehashed(tmp_path):
    case = same_source_views_case(tmp_path)
    output = tmp_path / "collection"
    build(case, output)
    source_path = output / "references" / "first" / "source-manifest.json"
    source = json.loads(source_path.read_bytes())
    # first only reviews seq0. Its seq1 metadata still contradicts the selected
    # seq1 in other_import; the corresponding pixels are supplied by that ref.
    source["frames"][1]["rgb_sha256"] = "0" * 64
    source["session_id"] = sha(
        canonical_json(
            {key: value for key, value in source.items() if key != "session_id"}
        ).encode()
    )
    write(source_path, source)
    reviews_path = output / "references" / "first" / "annotations.json"
    reviews = json.loads(reviews_path.read_bytes())
    reviews.update(
        session_id=source["session_id"], manifest_sha256=sha(canonical_json(source).encode())
    )
    write(reviews_path, reviews)
    changes = {
        "session_id": source["session_id"],
        "source_manifest_sha256": reviews["manifest_sha256"],
        "source_manifest_file_sha256": sha(source_path.read_bytes()),
        "annotations_sha256": sha(reviews_path.read_bytes()),
    }
    assignment_path = output / "assignment.json"
    assignment = json.loads(assignment_path.read_bytes())
    assignment["references"][0].update(changes)
    write(assignment_path, assignment)
    manifest_path = output / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["references"][0].update(changes)
    manifest["assignment_sha256"] = sha(assignment_path.read_bytes())
    write(manifest_path, manifest)
    with pytest.raises(ValueError, match="same physical source frame"):
        validate_recording_collection(output)


def test_relative_bindings_and_metadata_only_reference_remain_portable(tmp_path):
    case = collection_case(tmp_path)
    add_reference_alias(case, "diagnostic", region=[0, 0, 48, 40], selected=())
    for binding in case["binding_document"]["references"]:
        binding["path"] = str(Path(binding["path"]).relative_to(tmp_path))
        binding["annotations"] = str(Path(binding["annotations"]).relative_to(tmp_path))
    write(case["bindings"], case["binding_document"])
    receipt = build(case, tmp_path / "collection")
    assert receipt["frames"] == 3
    assert receipt["statistics"]["references"] == 3
    assert receipt["statistics"]["sources"] == 2
    assert len(receipt["omitted_views_sharing_selected_source_frames"]) == 2


def test_symlinked_input_and_archived_entries_are_rejected(tmp_path):
    case = collection_case(tmp_path)
    output = tmp_path / "collection"
    build(case, output)
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(case["references"]["first"]["recording"], target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("This environment does not allow symlinks")
    case["binding_document"]["references"][0]["path"] = str(alias)
    write(case["bindings"], case["binding_document"])
    with pytest.raises(ValueError, match="symlink"):
        build(case, tmp_path / "bad")
    (output / "extra_link").symlink_to(case["assignment"])
    with pytest.raises(ValueError, match="symlink"):
        validate_recording_collection(output)
