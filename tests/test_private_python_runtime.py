"""Authored contract checks; native Windows runtime evidence comes from its gate."""

import copy
import importlib.util
import json
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "verify_private_python_runtime.py"
SPEC = importlib.util.spec_from_file_location("private_runtime_probe_under_test", SOURCE)
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


@pytest.fixture
def authored(tmp_path):
    runtime, prefix = tmp_path / "private runtime", tmp_path / "venv"
    value = {
        "pid": 123,
        "python": str(prefix / "Scripts" / "python.exe"),
        "base_executable": str(runtime / "python.exe"),
        "prefix": str(prefix),
        "base_prefix": str(runtime),
        "version": "3.12.16",
        "pointer_bits": 64,
        "os_name": "nt",
        "isolated": 1,
        "no_bytecode": 1,
        "sys_path": [
            str(runtime / "python312.zip"),
            str(runtime / "Lib"),
            str(prefix / "Lib" / "site-packages"),
        ],
    }
    expected = {
        "pid": 123,
        "python": prefix / "Scripts" / "python.exe",
        "prefix": prefix,
        "runtime": runtime,
        "version": "3.12.16",
        "forbidden": [tmp_path / "old source"],
    }
    modules = {
        name: str((prefix if name == "pip" else runtime) / "Lib" / (name + ".py"))
        for name in probe.MODULES
    }
    dlls = [
        "python312.dll",
        "python3.dll",
        "vcruntime140.dll",
        "_tkinter.pyd",
        "tcl86t.dll",
        "tk86t.dll",
        "libcrypto-3.dll",
        "libssl-3.dll",
        "libffi-8.dll",
    ]
    sources = {
        "modules": modules,
        "loaded_modules": [{"name": name, "path": str(runtime / "DLLs" / name)} for name in dlls],
        "system_root": str(tmp_path / "Windows"),
        "tcl_library": str(runtime / "tcl" / "tcl8.6"),
        "tk_library": str(runtime / "tcl" / "tk8.6"),
        "tcl_patchlevel": "8.6.15",
        "tk_patchlevel": "8.6.15",
        "ensurepip_version": "25.0.1",
        "pip_version": "25.0.1",
    }
    (tmp_path / "Windows").mkdir()
    (runtime / "DLLs").mkdir(parents=True)
    for name in dlls:
        (runtime / "DLLs" / name).write_bytes(b"authored DLL bytes; never loaded")
    return value, expected, sources


def test_authored_private_identity_and_module_closure_are_accepted(authored):
    identity, expected, sources = authored
    probe.validate_identity(identity, **expected)
    probe.validate_provenance(
        sources,
        runtime=expected["runtime"],
        prefix=expected["prefix"],
        forbidden=expected["forbidden"],
        system_root=Path(sources["system_root"]),
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("pid", 456),
        ("pid", True),
        ("isolated", True),
        ("isolated", 0),
        ("no_bytecode", 0),
        ("pointer_bits", 32),
        ("version", "3.12.10"),
        ("os_name", "posix"),
        ("python", "/unrelated/python.exe"),
        ("prefix", "/unrelated/environment"),
        ("base_executable", "/other/python.exe"),
        ("base_prefix", "/other/runtime"),
        ("sys_path", [""]),
        ("sys_path", ["relative/path"]),
        ("sys_path", ["/unrelated/library"]),
    ],
)
def test_authored_wrong_pid_runtime_flags_or_search_path_are_rejected(authored, field, value):
    identity, expected, _ = authored
    identity[field] = value
    with pytest.raises(ValueError):
        probe.validate_identity(identity, **expected)


@pytest.mark.parametrize(
    "problem",
    [
        "module",
        "pip",
        "tcl",
        "tk",
        "dll",
        "missing_dll",
        "missing_module",
        "forbidden",
        "pip_version",
    ],
)
def test_authored_host_or_incomplete_provenance_is_rejected(authored, problem, tmp_path):
    _, expected, sources = authored
    if problem == "module":
        sources["modules"]["tkinter"] = str(tmp_path / "host-python" / "tkinter.py")
    elif problem == "pip":
        sources["modules"]["pip"] = str(expected["runtime"] / "Lib" / "pip.py")
    elif problem in {"tcl", "tk"}:
        sources[problem + "_library"] = str(tmp_path / "host-tcl")
    elif problem == "dll":
        sources["loaded_modules"][2]["path"] = str(tmp_path / "host" / "vcruntime140.dll")
    elif problem == "missing_dll":
        sources["loaded_modules"] = sources["loaded_modules"][1:]
    elif problem == "missing_module":
        del sources["modules"]["_tkinter"]
    elif problem == "forbidden":
        expected["forbidden"] = [expected["runtime"] / "Lib"]
    else:
        sources["pip_version"] = "unverified"
    with pytest.raises(ValueError):
        probe.validate_provenance(
            sources,
            runtime=expected["runtime"],
            prefix=expected["prefix"],
            forbidden=expected["forbidden"],
            system_root=Path(sources["system_root"]),
        )


@pytest.mark.parametrize(
    "name,location", [("unknown-vendor.dll", "host"), ("zlib1.dll", "Windows")]
)
def test_host_unknown_dll_and_system_zlib_cannot_qualify(authored, tmp_path, name, location):
    _, expected, sources = authored
    path = tmp_path / location / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"authored host DLL; never loaded")
    sources["loaded_modules"].append({"name": name, "path": str(path)})
    with pytest.raises(ValueError, match="outside"):
        probe.validate_provenance(
            sources,
            runtime=expected["runtime"],
            prefix=expected["prefix"],
            forbidden=expected["forbidden"],
            system_root=tmp_path / "Windows",
        )


def test_os_dlls_must_be_actual_files_under_the_bound_windows_root(authored, tmp_path):
    _, expected, sources = authored
    system = tmp_path / "Windows" / "System32"
    system.mkdir()
    for name in ("kernel32.dll", "msvcp_win.dll", "msvcrt.dll", "ucrtbase.dll"):
        path = system / name
        path.write_bytes(b"authored OS DLL; never loaded")
        sources["loaded_modules"].append({"name": name, "path": str(path)})
    probe.validate_provenance(
        sources,
        runtime=expected["runtime"],
        prefix=expected["prefix"],
        forbidden=expected["forbidden"],
        system_root=system.parent,
    )
    (system / "kernel32.dll").unlink()
    with pytest.raises(FileNotFoundError):
        probe.validate_provenance(
            sources,
            runtime=expected["runtime"],
            prefix=expected["prefix"],
            forbidden=expected["forbidden"],
            system_root=system.parent,
        )


def test_inventory_detects_bytecode_writes_and_does_not_ignore_them(tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    source = runtime / "module.py"
    source.write_bytes(b"original module bytes")
    before = probe.inventory(runtime)
    cache = runtime / "__pycache__"
    cache.mkdir()
    (cache / "module.cpython-312.pyc").write_bytes(b"authored unexpected bytecode")
    source.write_bytes(b"changed module bytes")
    changes = probe.inventory_changes(before, probe.inventory(runtime))
    assert changes == {
        "added": ["__pycache__/module.cpython-312.pyc"],
        "removed": [],
        "changed": ["module.py"],
        "directories_changed": True,
    }


def test_inventory_refuses_links_without_following_external_bytes(tmp_path):
    runtime, external = tmp_path / "runtime", tmp_path / "external.txt"
    runtime.mkdir()
    external.write_bytes(b"external original bytes")
    try:
        (runtime / "linked.txt").symlink_to(external)
    except OSError:
        pytest.skip("Host does not allow this authored link fixture")
    with pytest.raises(ValueError, match="links|reparse"):
        probe.inventory(runtime)
    assert external.read_bytes() == b"external original bytes"


@pytest.mark.parametrize(
    "kind,failure", [("missing_tk_dll", "ImportError"), ("missing_tcl_library", "TclError")]
)
def test_negative_requires_real_missing_dependency_failure_kind(kind, failure):
    value = {"tk_started": False, "failure": {"type": failure, "detail": "authored missing input"}}
    probe.validate_negative(value, kind)
    for change in (
        {"tk_started": True},
        {"tk_started": 0},
        {"failure": None},
        {"failure": {"type": "ValueError", "detail": "unrelated authored failure"}},
        {"failure": {"type": failure, "detail": ""}},
    ):
        invalid = {**copy.deepcopy(value), **change}
        with pytest.raises(ValueError):
            probe.validate_negative(invalid, kind)


def test_evidence_cannot_be_created_inside_candidate(tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "keep.txt").write_bytes(b"candidate original bytes")
    before = probe.inventory(runtime)
    with pytest.raises(ValueError, match="overlap"):
        probe.main(
            [
                "--runtime",
                str(runtime),
                "--output",
                str(runtime / "evidence"),
                "--forbid-path",
                str(tmp_path / "old source"),
            ]
        )
    assert probe.inventory(runtime) == before


def test_failed_probe_preserves_false_receipt_and_candidate_bytes(tmp_path, monkeypatch):
    runtime, output = tmp_path / "runtime", tmp_path / "evidence"
    runtime.mkdir()
    (runtime / "keep.txt").write_bytes(b"candidate original bytes")
    before = probe.inventory(runtime)

    def fail(args, output, report):
        report["phase"] = "authored_preflight_failure"
        raise ValueError("authored failure; no native runtime was executed")

    monkeypatch.setattr(probe, "qualify", fail)
    code = probe.main(
        [
            "--runtime",
            str(runtime),
            "--output",
            str(output),
            "--forbid-path",
            str(tmp_path / "old source"),
        ]
    )
    assert code == 1
    report = json.loads((output / "probe-report.json").read_bytes())
    assert report["passed"] is report["actual_windows"] is False
    assert report["clean_machine_qualified"] is report["final_D01_installer"] is False
    assert report["ready_for_user_acceptance"] is False
    assert report["phase"] == "authored_preflight_failure"
    assert report["error"]["type"] == "ValueError"
    assert "no native runtime was executed" in (output / "failure.txt").read_text()
    assert probe.inventory(runtime) == before
