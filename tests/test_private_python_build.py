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

OBSERVED_REGEN_OUTPUTS = (
    "Include/internal/pycore_intrinsics.h",
    "Include/internal/pycore_opcode.h",
    "Include/opcode.h",
    "Misc/externals.spdx.json",
    "Misc/sbom.spdx.json",
    "Programs/test_frozenmain.h",
    "Python/opcode_targets.h",
)
REGEN_INPUTS = (
    "PCbuild/regen.targets",
    "Parser/asdl.py",
    "Parser/asdl_c.py",
    "Parser/Python.asdl",
    "Tools/build/generate_opcode_h.py",
    "Lib/opcode.py",
    "Python/makeopcodetargets.py",
    "Tools/build/generate_sbom.py",
    "PCbuild/get_externals.bat",
    "Programs/freeze_test_frozenmain.py",
    "Programs/test_frozenmain.py",
)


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


def compiled_material(tmp_path, *, crlf_input=False):
    root = committed_material(tmp_path / "source")
    paths = [
        *sorted(build.GENERATED_SOURCE_EOL_PATHS | frozenset(OBSERVED_REGEN_OUTPUTS)),
        *REGEN_INPUTS,
        "Include/internal/pycore_token.h",
    ]
    for name in paths:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            b'{"fixture_value": 1}\n'
            if name.endswith(".json")
            else b"/* original material */\nint value = 1;\n"
        )
    if crlf_input:
        (root / ".gitattributes").write_text(
            "".join(
                f"/{name} text eol=crlf\n" for name in sorted(build.GENERATED_SOURCE_EOL_PATHS)
            ),
            encoding="utf-8",
        )
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-qm", "test generated inputs"], check=True)
    if crlf_input:
        for name in build.GENERATED_SOURCE_EOL_PATHS:
            path = root / name
            path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    original = build.tracked_inventory("git", root, dict(os.environ))
    output = tmp_path / "evidence"
    output.mkdir()
    return root, original, output


def assert_compiled_evidence(output, difference, original, after):
    directory = output / difference["evidence_directory"]
    assert json.loads((directory / "input-record.json").read_bytes()) == original
    if after is not None:
        saved = directory / "after-build.bin"
        assert saved.read_bytes() == after
        assert difference["after_bytes"]["sha256"] == build.byte_record(after)["sha256"]
        assert difference["after_bytes"]["size"] == len(after)
    source = directory / "original-git.bin"
    assert build.file_record(source)["git_blob"] == original["source_git_blob"]
    assert (directory / "difference.txt").stat().st_size <= build.MAX_COMPILED_DIFF_BYTES
    assert json.loads((directory / "difference.json").read_bytes()) == difference


@pytest.mark.parametrize("name", OBSERVED_REGEN_OUTPUTS)
@pytest.mark.parametrize("semantic_change", [False, True], ids=["crlf-only", "semantic"])
def test_observed_official_outputs_allow_only_crlf_with_preserved_evidence(
    tmp_path, name, semantic_change
):
    root, original, output = compiled_material(tmp_path)
    raw = (root / name).read_bytes()
    after = raw.replace(b"\n", b"\r\n")
    if semantic_change:
        after = (
            after.replace(b": 1", b": 2")
            if name.endswith(".json")
            else after.replace(b"value = 1", b"value = 2")
        )
        assert after.replace(b"\r\n", b"\n") != raw
    (root / name).write_bytes(after)
    if semantic_change:
        with pytest.raises(ValueError, match="compiled-source-report.json"):
            build.verify_compiled_source("git", root, dict(os.environ), original, output)
    else:
        build.verify_compiled_source("git", root, dict(os.environ), original, output)
    report = json.loads((output / "compiled-source-report.json").read_bytes())
    assert report["passed"] is (not semantic_change)
    assert report["inspected_count"] == original["count"]
    assert set(report["differences"]) == {name}
    difference = report["differences"][name]
    assert difference["accepted"] is (not semantic_change)
    assert difference["classification"] == (
        "rejected" if semantic_change else "generated_source_crlf_lf_only"
    )
    assert_compiled_evidence(output, difference, original["files"][name], after)
    assert (root / name).read_bytes() == after


@pytest.mark.parametrize("crlf_input", [False, True])
def test_only_ten_generated_eol_changes_keep_real_before_and_after_evidence(tmp_path, crlf_input):
    assert build.GENERATED_SOURCE_EOL_PATHS == frozenset(
        {
            "Include/internal/pycore_ast.h",
            "Include/internal/pycore_ast_state.h",
            "Python/Python-ast.c",
            *OBSERVED_REGEN_OUTPUTS,
        }
    )
    root, original, output = compiled_material(tmp_path, crlf_input=crlf_input)
    changed = {}
    for name in build.GENERATED_SOURCE_EOL_PATHS:
        path = root / name
        raw = path.read_bytes()
        changed[name] = raw.replace(b"\r\n", b"\n") if crlf_input else raw.replace(b"\n", b"\r\n")
        path.write_bytes(changed[name])
    if not crlf_input:
        # This is the old gate's actual failure mode on an authored EOL-only
        # input, not a claim about the unavailable bytes of the failed CI run.
        with pytest.raises(ValueError, match="differ from their Git blob"):
            build.tracked_inventory("git", root, dict(os.environ))
    report = build.verify_compiled_source("git", root, dict(os.environ), original, output)
    assert report["passed"] is True
    assert report["inspected_count"] == original["count"]
    assert report["allowed_eol_count"] == 10
    assert report["unchanged_count"] == original["count"] - 10
    assert report["input_files_sha256"] != report["compiled_files_sha256"]
    assert report["input_inventory_files_sha256"] == original["files_sha256"]
    assert report["input_inventory"] == {
        "path": "compiled-source-input.json",
        **build.file_record(output / "compiled-source-input.json"),
    }
    assert json.loads((output / "compiled-source-input.json").read_bytes()) == original
    assert json.loads((output / "compiled-source-report.json").read_bytes()) == report
    for name, after in changed.items():
        difference = report["differences"][name]
        assert difference["classification"] == "generated_source_crlf_lf_only"
        assert_compiled_evidence(output, difference, original["files"][name], after)
        assert difference["input_reconstruction"]["sha256"] == original["files"][name]["sha256"]
        assert (root / name).read_bytes() == after
        assert b"\\r\\n" in (output / difference["diff"]["path"]).read_bytes()


@pytest.mark.parametrize("mutation", ["semantic", "whitespace", "lone_cr", "final_lf"])
def test_generated_path_cannot_hide_other_changes_and_later_differences_survive(tmp_path, mutation):
    root, original, output = compiled_material(tmp_path)
    name = "Include/internal/pycore_ast.h"
    raw = (root / name).read_bytes()
    bad = {
        "semantic": raw.replace(b"value = 1", b"value = 2"),
        "whitespace": raw.replace(b"int value", b"int  value"),
        "lone_cr": raw.replace(b"\n", b"\r"),
        "final_lf": raw[:-1],
    }[mutation]
    (root / name).write_bytes(bad)
    later = "Python/Python-ast.c"
    (root / later).write_bytes((root / later).read_bytes().replace(b"\n", b"\r\n"))
    with pytest.raises(ValueError, match="compiled-source-report.json"):
        build.verify_compiled_source("git", root, dict(os.environ), original, output)
    report = json.loads((output / "compiled-source-report.json").read_bytes())
    assert report["passed"] is False
    assert report["inspected_count"] == original["count"]
    assert report["compiled_files_sha256"] is not None
    assert report["differences"][name]["accepted"] is False
    assert report["differences"][later]["accepted"] is True
    assert_compiled_evidence(output, report["differences"][name], original["files"][name], bad)
    assert_compiled_evidence(
        output, report["differences"][later], original["files"][later], (root / later).read_bytes()
    )


def test_generators_inputs_and_unlisted_outputs_keep_exact_byte_gate(tmp_path):
    root, original, output = compiled_material(tmp_path)
    names = [*REGEN_INPUTS, "Include/internal/pycore_token.h"]
    for name in names:
        path = root / name
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    with pytest.raises(ValueError, match="compiled-source-report.json"):
        build.verify_compiled_source("git", root, dict(os.environ), original, output)
    report = json.loads((output / "compiled-source-report.json").read_bytes())
    assert set(report["differences"]) == set(names)
    assert report["allowed_eol_count"] == 0
    assert report["inspected_count"] == original["count"]
    for name in names:
        assert report["differences"][name]["accepted"] is False
        assert_compiled_evidence(
            output, report["differences"][name], original["files"][name], (root / name).read_bytes()
        )


def test_missing_and_linked_outputs_are_all_reported_without_following_the_link(tmp_path):
    root, original, output = compiled_material(tmp_path)
    missing, linked = "Include/internal/pycore_ast.h", "Python/Python-ast.c"
    (root / missing).unlink()
    (root / linked).unlink()
    external = tmp_path / "unowned.txt"
    external.write_bytes(b"external contents must never be captured")
    try:
        (root / linked).symlink_to(external)
    except OSError:
        pytest.skip("Host cannot create the source-link counterexample")
    with pytest.raises(ValueError, match="compiled-source-report.json"):
        build.verify_compiled_source("git", root, dict(os.environ), original, output)
    report = json.loads((output / "compiled-source-report.json").read_bytes())
    assert report["passed"] is False
    assert report["compiled_files_sha256"] is None
    assert report["inspected_count"] == original["count"]
    assert set(report["differences"]) == {missing, linked}
    assert "FileNotFoundError" in report["differences"][missing]["errors"][0]
    assert "Links/reparse points" in report["differences"][linked]["errors"][0]
    for name in (missing, linked):
        difference = report["differences"][name]
        assert "after_bytes" not in difference
        assert_compiled_evidence(output, difference, original["files"][name], None)
    assert external.read_bytes() == b"external contents must never be captured"


def test_oversized_output_keeps_a_labelled_prefix_and_never_qualifies(tmp_path, monkeypatch):
    root, original, output = compiled_material(tmp_path)
    monkeypatch.setattr(build, "MAX_COMPILED_FILE_BYTES", 64)
    name = "Include/internal/pycore_ast.h"
    (root / name).write_bytes(b"x" * 128)
    with pytest.raises(ValueError, match="compiled-source-report.json"):
        build.verify_compiled_source("git", root, dict(os.environ), original, output)
    report = json.loads((output / "compiled-source-report.json").read_bytes())
    assert report["passed"] is False
    assert report["compiled_files_sha256"] is None
    assert report["inspected_count"] == original["count"]
    difference = report["differences"][name]
    assert difference["after"]["observed_size"] == 128
    assert difference["after"]["complete"] is False
    assert difference["after"]["captured_bytes"] == build.byte_record(b"x" * 64)
    assert_compiled_evidence(output, difference, original["files"][name], b"x" * 64)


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
    compiled = {"input_files_sha256": "1" * 64, "compiled_files_sha256": "2" * 64}
    materials = {
        "upstream-materials.json": b'{ "materials": "test upstream" }\r\n',
        "toolchain-materials.json": b'{ "tools": "test compiler" }\n',
        "compiled-source-report.json": build.canonical(compiled) + b"\n",
    }
    for name, raw in materials.items():
        (tmp_path / name).write_bytes(raw)
    bindings = build.build_material_bindings(tmp_path, compiled)
    manifest = {
        "scope": "test-only",
        "runtime": inventory,
        "build_materials": bindings,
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
        assert bindings == {
            "upstream_materials_sha256": build.byte_record(materials["upstream-materials.json"])[
                "sha256"
            ],
            "toolchain_materials_sha256": build.byte_record(materials["toolchain-materials.json"])[
                "sha256"
            ],
            "compiled_source_report_sha256": build.byte_record(
                materials["compiled-source-report.json"]
            )["sha256"],
            **compiled,
        }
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
