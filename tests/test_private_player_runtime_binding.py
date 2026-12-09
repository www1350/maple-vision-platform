"""Authored byte-boundary fixtures, never an executed Windows installation."""

import copy
import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "private_player_binding_driver", ROOT / "scripts/verify_private_player_installation.py"
)
assert spec and spec.loader
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)
native = driver.runtime_native


@pytest.mark.parametrize("builtin", [False, True])
def test_native_driver_keeps_explicit_builtin_entry_on_reopen_without_changing_generic_api(
    tmp_path, monkeypatch, builtin
):
    """Authored constructor boundary; actual Tk and installation require Windows."""
    windows = []
    mode = object()

    class Root:
        def after(self, *_):
            return "authored-heartbeat"

        def bind(self, *_args, **_kwargs):
            return None

    class Service:
        def __init__(self, root, *, private_installation):
            assert root == tmp_path / "manager" and private_installation is mode
            self.runtime = SimpleNamespace(child=None)

    class Window:
        def __init__(self, root, service, **options):
            assert isinstance(root, Root) and isinstance(service, Service)
            expected = {"open_browser", "builtin_package"} if builtin else {"open_browser"}
            assert set(options) == expected
            if builtin:
                assert options["builtin_package"] == tmp_path / "original-application.zip"
            self.options = options
            self.controller = SimpleNamespace(
                closed=False,
                plan=None,
                status={"runtime": {"state": "stopped", "url": None}},
            )
            windows.append(self)

        def request_close(self):
            self.controller.closed = True

    monkeypatch.setitem(sys.modules, "tkinter", SimpleNamespace(Tk=Root))
    monkeypatch.setattr(driver.PrivateNativeManager, "wait", lambda _: None)
    modules = {
        "version_manager": SimpleNamespace(VersionManager=Service),
        "manager_ui": SimpleNamespace(VersionManagerWindow=Window),
    }
    options = {"builtin_package": tmp_path / "original-application.zip"} if builtin else {}
    manager = driver.PrivateNativeManager(
        modules,
        tmp_path / "manager",
        tmp_path / "output",
        tmp_path / "forbidden",
        private_installation=mode,
        **options,
    )
    manager.window.options["open_browser"]("authored-first-request")
    assert manager.open_requests == ["authored-first-request"]
    manager.reopen_without_start()
    assert len(windows) == 2 and windows[0].controller.closed is True
    assert windows[1] is manager.window and manager.open_requests == []
    manager.window.options["open_browser"]("authored-reopen-request")
    assert manager.open_requests == ["authored-reopen-request"]


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def materials(tmp_path):
    prepared = tmp_path / "准备 材料"
    root = prepared / "component-materials"
    root.mkdir(parents=True)
    runtime = prepared / "Maple 私有 Python"
    runtime.mkdir()
    (runtime / "python312.dll").write_bytes(b"authored inventory, not an executable DLL")
    baseline = native.inventory(runtime)
    files = {
        row["path"]: {"size": row["bytes"], "sha256": row["sha256"]} for row in baseline["files"]
    }
    value = {
        "source": copy.deepcopy(native.CPYTHON_SOURCE),
        "externals": [copy.deepcopy(native.ZLIB_SOURCE)],
    }
    # Deliberately authored formatting. These are not reconstructed producer bytes.
    raw = (json.dumps(value, indent=3) + "\n").encode()
    canonical = native.canonical(value) + b"\n"
    assert raw != canonical
    source = root / "runtime-source-lock.json"
    source.write_bytes(raw)
    canonical_path = root / "material-lock.json"
    canonical_path.write_bytes(canonical)
    manifest = {
        "schema_version": 1,
        "scope": "engineering_runtime_candidate_only",
        "candidate_id": "private-cpython-3.12.16-windows-amd64-v1",
        "ready_for_user_acceptance": False,
        "qualification_report_is_external": True,
        "materials_lock_sha256": sha(raw),
        "build_materials": {key: "a" * 64 for key in native.BUILD_MATERIAL_HASHES},
        "runtime": {"files": files, "files_sha256": sha(native.canonical(files))},
    }
    manifest_path = root / "runtime-manifest.json"
    manifest_raw = native.canonical(manifest) + b"\n"
    manifest_path.write_bytes(manifest_raw)
    identity = {
        "bytes": len(raw),
        "sha256": sha(raw),
        "git_blob": hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest(),
        "source_path": "engineering/private-python-runtime-v1.json",
        "source_head": "1" * 40,
        "source_tree": "2" * 40,
        "source_git_blob": "3" * 40,
    }
    lock = {
        "repository": "www1350/maple-vision-platform",
        "run_id": 1,
        "head": identity["source_head"],
        "tree": identity["source_tree"],
        "runtime_source_lock": identity,
        "members": [
            {"path": "material-lock.json", "bytes": len(canonical), "sha256": sha(canonical)},
            {
                "path": "runtime-manifest.json",
                "bytes": len(manifest_raw),
                "sha256": sha(manifest_raw),
            },
        ],
    }
    preparation = {
        "original_component": {key: lock[key] for key in ("repository", "run_id", "head", "tree")},
        "runtime": str(runtime),
        "manifest_path": str(manifest_path),
        "manifest_sha256": sha(manifest_raw),
        "runtime_source_lock_path": str(source),
        "runtime_source_lock": {
            **identity,
            "input_path": str(
                tmp_path / "authored-checkout/engineering/private-python-runtime-v1.json"
            ),
            "origin": "explicit_checkout_input_matching_original_producer_bytes",
            "producer_raw_artifact_recovered": False,
        },
    }
    return {
        "preparation": preparation,
        "lock": lock,
        "preparation_report": prepared / "preparation-report.json",
        "runtime": runtime,
        "baseline": baseline,
    }


def test_original_strict_binder_rejects_canonical_artifact_bytes(materials):
    manifest = Path(materials["preparation"]["manifest_path"])
    with pytest.raises(ValueError, match="does not bind the actual material-lock bytes"):
        native.bind_runtime_materials(
            materials["runtime"],
            materials["baseline"],
            manifest_path=manifest,
            lock_path=manifest.with_name("material-lock.json"),
        )


def test_driver_binds_explicit_raw_copy_and_preserves_canonical_member(materials):
    canonical = Path(materials["preparation"]["manifest_path"]).with_name("material-lock.json")
    original = canonical.read_bytes()
    result = driver.bind_prepared_runtime_materials(**materials)
    assert result["materials_lock_sha256"] == materials["lock"]["runtime_source_lock"]["sha256"]
    assert result["runtime_manifest_sha256"] == materials["preparation"]["manifest_sha256"]
    assert canonical.read_bytes() == original


@pytest.mark.parametrize("replacement", ["canonical", "whitespace"])
def test_driver_rejects_semantically_identical_different_source_bytes(materials, replacement):
    source = Path(materials["preparation"]["runtime_source_lock_path"])
    if replacement == "canonical":
        source.write_bytes(source.with_name("material-lock.json").read_bytes())
    else:
        source.write_bytes(source.read_bytes() + b" ")
    with pytest.raises(ValueError):
        driver.bind_prepared_runtime_materials(**materials)


@pytest.mark.parametrize(
    "field",
    ["bytes", "sha256", "git_blob", "source_head", "source_tree", "source_git_blob", "source_path"],
)
def test_driver_rejects_source_identity_receipt_disagreement(materials, field):
    receipt = materials["preparation"]["runtime_source_lock"]
    receipt[field] = True if field == "bytes" else "unapproved"
    with pytest.raises(ValueError):
        driver.bind_prepared_runtime_materials(**materials)


@pytest.mark.parametrize("field", ["repository", "run_id", "head", "tree"])
def test_driver_rejects_fabricated_component_provenance(materials, field):
    receipt = materials["preparation"]["original_component"]
    receipt[field] = True if field == "run_id" else "unapproved"
    with pytest.raises(ValueError, match="component provenance"):
        driver.bind_prepared_runtime_materials(**materials)


@pytest.mark.parametrize("target", ["canonical", "external", "parent_traversal"])
def test_driver_rejects_report_redirection_even_with_equivalent_content(materials, target):
    source = Path(materials["preparation"]["runtime_source_lock_path"])
    if target == "canonical":
        replacement = source.with_name("material-lock.json")
    elif target == "external":
        replacement = source.parent.parent / "outside-source-lock.json"
        replacement.write_bytes(source.read_bytes())
    else:
        replacement = source.parent / ".." / "component-materials" / source.name
    materials["preparation"]["runtime_source_lock_path"] = str(replacement)
    with pytest.raises(ValueError):
        driver.bind_prepared_runtime_materials(**materials)


@pytest.mark.parametrize(
    "field,value", [("origin", "reconstructed"), ("producer_raw_artifact_recovered", True)]
)
def test_driver_rejects_wrong_source_origin_claim(materials, field, value):
    materials["preparation"]["runtime_source_lock"][field] = value
    with pytest.raises(ValueError):
        driver.bind_prepared_runtime_materials(**materials)


@pytest.mark.parametrize("link_type", ["symlink", "hardlink"])
def test_driver_rejects_source_copy_links(materials, link_type):
    source = Path(materials["preparation"]["runtime_source_lock_path"])
    external = source.parent.parent / "original-fixture.json"
    source.rename(external)
    try:
        if link_type == "symlink":
            source.symlink_to(external)
        else:
            os.link(external, source)
    except OSError as error:
        pytest.skip(f"this host cannot create the authored {link_type}: {error}")
    with pytest.raises(ValueError):
        driver.bind_prepared_runtime_materials(**materials)


def test_driver_rejects_changed_canonical_artifact_even_with_valid_source_copy(materials):
    source = Path(materials["preparation"]["runtime_source_lock_path"])
    source.with_name("material-lock.json").write_bytes(source.read_bytes())
    with pytest.raises(ValueError):
        driver.bind_prepared_runtime_materials(**materials)


def test_final_revalidation_rejects_source_change_after_initial_success(materials):
    driver.bind_prepared_runtime_materials(**materials)
    source = Path(materials["preparation"]["runtime_source_lock_path"])
    source.write_bytes(source.read_bytes() + b"\n")
    with pytest.raises(ValueError):
        driver.bind_prepared_runtime_materials(**materials)


def test_driver_rejects_source_mutation_before_unchanged_binder_read(materials, monkeypatch):
    original = native.material_json
    source = Path(materials["preparation"]["runtime_source_lock_path"])
    reads = 0

    def mutate_after_first_read(path, *, limit):
        nonlocal reads
        result = original(path, limit=limit)
        if path == source:
            reads += 1
            if reads == 1:
                source.write_bytes(source.read_bytes() + b" ")
        return result

    monkeypatch.setattr(native, "material_json", mutate_after_first_read)
    with pytest.raises(ValueError):
        driver.bind_prepared_runtime_materials(**materials)


def test_driver_rejects_self_consistent_replacement_pair_during_binding(materials, monkeypatch):
    original = native.bind_runtime_materials

    def replace_pair(runtime, baseline, *, manifest_path, lock_path):
        replacement = lock_path.read_bytes() + b"\n"
        lock_path.write_bytes(replacement)
        manifest = json.loads(manifest_path.read_bytes())
        manifest["materials_lock_sha256"] = sha(replacement)
        manifest_path.write_bytes(native.canonical(manifest) + b"\n")
        # The old binder correctly accepts this other internally consistent pair.
        # Its returned identities must still match the consumer's approved input.
        return original(runtime, baseline, manifest_path=manifest_path, lock_path=lock_path)

    monkeypatch.setattr(native, "bind_runtime_materials", replace_pair)
    with pytest.raises(ValueError, match="outside the approved original identities"):
        driver.bind_prepared_runtime_materials(**materials)
