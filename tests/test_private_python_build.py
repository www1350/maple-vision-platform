"""Counterexamples for material attribution and the immutable runtime archive.

These execute local filesystem/Git operations; they do not qualify Windows,
compiled CPython, Tk, offline dependency installation or a user release.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "private_python_build", ROOT / "scripts/build_private_python_runtime.py"
)
assert SPEC and SPEC.loader
build = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build)


def committed_material(tmp_path, attributes: bytes | None = None):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for key, value in (
        ("user.name", "Runtime material test"),
        ("user.email", "runtime-test@example.invalid"),
        ("core.autocrlf", "false"),
    ):
        subprocess.run(["git", "-C", str(tmp_path), "config", key, value], check=True)
    if attributes is not None:
        (tmp_path / ".gitattributes").write_bytes(attributes)
    (tmp_path / "build.bat").write_bytes(b"@echo off\nexit /b 0\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "test material"], check=True)
    return tmp_path


def test_declared_crlf_keeps_actual_bytes_distinct_from_source_blob(tmp_path):
    root = committed_material(tmp_path, b"*.bat text eol=crlf\n")
    (root / "build.bat").write_bytes(b"@echo off\r\nexit /b 0\r\n")
    inventory = build.tracked_inventory("git", root, dict(os.environ))
    record = inventory["files"]["build.bat"]
    assert record["working_tree_conversion"] == "declared_git_text_eol"
    assert record["git_blob"] != record["source_git_blob"]
    assert record["size"] == len(b"@echo off\r\nexit /b 0\r\n")
    assert record["sha256"] == build.file_record(root / "build.bat")["sha256"]
    (root / "build.bat").write_bytes(b"@echo off\r\nexit /b 9\r\n")
    with pytest.raises(ValueError, match="differs even after"):
        build.tracked_inventory("git", root, dict(os.environ))


def test_undeclared_eol_change_is_not_silently_normalized(tmp_path):
    root = committed_material(tmp_path)
    (root / "build.bat").write_bytes(b"@echo off\r\nexit /b 0\r\n")
    with pytest.raises(ValueError, match="differ from their Git blob"):
        build.tracked_inventory("git", root, dict(os.environ))


@pytest.mark.parametrize("mutation", ["ready", "build", "foreign", "floating", "duplicate"])
def test_changed_material_scope_refuses_qualification(tmp_path, mutation):
    lock = json.loads((ROOT / "engineering/private-python-runtime-v1.json").read_bytes())
    if mutation == "ready":
        lock["ready_for_user_acceptance"] = True
    elif mutation == "build":
        lock["build"]["BuildForRelease"] = False
    elif mutation == "foreign":
        lock["externals"][0]["repository"] = "unrelated/runtime"
    elif mutation == "floating":
        lock["source"]["commit"] = "v3.12.16"
    else:
        lock["externals"][1] = copy.deepcopy(lock["externals"][0])
    path = tmp_path / "lock.json"
    path.write_text(json.dumps(lock), encoding="utf-8")
    with pytest.raises(ValueError):
        build.read_lock(path)


def test_runtime_inventory_refuses_external_link_and_hardlink(tmp_path):
    external = tmp_path / "outside.bin"
    external.write_bytes(b"unowned")
    root = tmp_path / "runtime"
    root.mkdir()
    hardlink = root / "external.bin"
    try:
        os.link(external, hardlink)
    except OSError:
        pytest.skip("Host cannot create a hardlink for this filesystem counterexample")
    with pytest.raises(ValueError, match="independent regular file"):
        build.tree_inventory(root)
    assert external.read_bytes() == b"unowned"


def test_package_refuses_changed_verified_bytes_with_preserved_size_and_time(tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    item = runtime / "python.exe"
    item.write_bytes(b"first-version")
    stamp = item.stat()
    inventory = build.tree_inventory(runtime)
    item.write_bytes(b"wrong-version")
    os.utime(item, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    destination = tmp_path / "runtime.zip"
    with pytest.raises(ValueError, match="changed between"):
        build.package_runtime(runtime, inventory, destination, {"scope": "test-only"})
    assert not destination.exists()


def test_archive_binds_original_runtime_and_external_qualification_contract(tmp_path):
    runtime = tmp_path / "runtime"
    (runtime / "Lib").mkdir(parents=True)
    (runtime / "python.exe").write_bytes(b"test-executable-bytes")
    (runtime / "Lib/os.py").write_bytes(b"# test standard library\n")
    inventory = build.tree_inventory(runtime)
    manifest = {
        "scope": "test-only",
        "runtime": inventory,
        "ready_for_user_acceptance": False,
        "qualification_report_is_external": True,
    }
    destination = tmp_path / "candidate.zip"
    receipt = build.package_runtime(runtime, inventory, destination, manifest)
    assert receipt == build.file_record(destination)
    with zipfile.ZipFile(destination) as archive:
        assert set(archive.namelist()) == {
            "python/python.exe",
            "python/Lib/os.py",
            "runtime-manifest.json",
        }
        assert archive.read("python/python.exe") == b"test-executable-bytes"
        assert json.loads(archive.read("runtime-manifest.json")) == manifest
    assert build.tree_inventory(runtime) == inventory


@pytest.mark.parametrize("hook", ["python312._pth", "Lib/sitecustomize.py", "Lib/extra.pth"])
def test_runtime_cannot_add_path_hooks_to_an_otherwise_complete_layout(tmp_path, hook):
    root = tmp_path / "runtime"
    root.mkdir()
    required = ["python.exe"]
    for name in [
        "python.exe",
        "vcruntime140.dll",
        "Lib/ensurepip/_bundled/pip-test.whl",
        "DLLs/tcl86t.dll",
        "DLLs/tk86t.dll",
        hook,
    ]:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"test-only")
    with pytest.raises(ValueError, match="path override"):
        build.validate_runtime(root, {"required_files": required})
