"""Authored contract checks; native Windows runtime evidence comes from its gate."""

import copy
import importlib.util
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace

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
        for name in probe.FILE_MODULES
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
        "loaded_modules": [
            {
                "name": name,
                "path": str(runtime / name if name == "python312.dll" else runtime / "DLLs" / name),
            }
            for name in dlls
        ],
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
    for row in sources["loaded_modules"]:
        Path(row["path"]).write_bytes(b"authored DLL bytes; never loaded")
    core = runtime / "python312.dll"
    material_binding = {
        "python_core": {
            "name": "python312.dll",
            "path": str(core),
            "bytes": core.stat().st_size,
            "sha256": probe.digest(core),
        }
    }
    sources["actual_builtin_names"] = ["_imp", "sys", "zlib"]
    sources["builtins"] = {
        "zlib": {
            "name": "zlib",
            "imp_is_builtin": 1,
            "loader_is_builtin_importer": True,
            "spec_name": "zlib",
            "origin": "built-in",
            "spec_loader_is_builtin_importer": True,
            "has_location": False,
            "has_file": False,
            "file": None,
            "compile_version": "1.3.1",
            "runtime_version": "1.3.1",
            "container": copy.deepcopy(material_binding["python_core"]),
        }
    }
    return value, expected, sources, material_binding


def test_authored_private_identity_and_module_closure_are_accepted(authored):
    identity, expected, sources, binding = authored
    probe.validate_identity(identity, **expected)
    probe.validate_provenance(
        sources,
        runtime=expected["runtime"],
        prefix=expected["prefix"],
        forbidden=expected["forbidden"],
        system_root=Path(sources["system_root"]),
        material_binding=binding,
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
    identity, expected, _, _ = authored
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
    _, expected, sources, binding = authored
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
            material_binding=binding,
        )


@pytest.mark.parametrize(
    "name,location", [("unknown-vendor.dll", "host"), ("zlib1.dll", "Windows")]
)
def test_host_unknown_dll_and_system_zlib_cannot_qualify(authored, tmp_path, name, location):
    _, expected, sources, binding = authored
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
            material_binding=binding,
        )


def test_os_dlls_must_be_actual_files_under_the_bound_windows_root(authored, tmp_path):
    _, expected, sources, binding = authored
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
        material_binding=binding,
    )
    (system / "kernel32.dll").unlink()
    with pytest.raises(FileNotFoundError):
        probe.validate_provenance(
            sources,
            runtime=expected["runtime"],
            prefix=expected["prefix"],
            forbidden=expected["forbidden"],
            system_root=system.parent,
            material_binding=binding,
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


@pytest.mark.parametrize("missing_file", ["zlib", "ssl"])
def test_authored_builtin_zlib_without_file_has_separate_actual_metadata(
    tmp_path, monkeypatch, missing_file
):
    """Model the observed Windows module shape; this does not execute a native DLL."""
    runtime = tmp_path / "private runtime"
    runtime.mkdir()
    core = runtime / "python312.dll"
    core.write_bytes(b"authored core DLL; never loaded")
    modules = {}
    for name in probe.MODULES:
        module = ModuleType(name)
        module.__file__ = str(runtime / "Lib" / (name + ".py"))
        modules[name] = module
    zlib = modules["zlib"]
    del zlib.__file__
    if missing_file != "zlib":
        del modules[missing_file].__file__
    zlib.__loader__ = probe.importlib.machinery.BuiltinImporter
    zlib.__spec__ = probe.importlib.machinery.ModuleSpec("zlib", zlib.__loader__, origin="built-in")
    zlib.ZLIB_VERSION = zlib.ZLIB_RUNTIME_VERSION = "1.3.1"
    modules["ensurepip"].version = lambda: "25.0.1"
    modules["pip"].__version__ = "25.0.1"
    modules["ssl"].OPENSSL_VERSION = "authored"
    modules["sqlite3"].sqlite_version = "authored"
    monkeypatch.setattr(probe.importlib, "import_module", modules.__getitem__)
    monkeypatch.setattr(probe, "sys", SimpleNamespace(builtin_module_names=("_imp", "zlib")))
    monkeypatch.setattr(
        probe, "_imp", SimpleNamespace(is_builtin=lambda name: int(name == "zlib")), raising=False
    )
    monkeypatch.setattr(
        probe.ctypes, "WinDLL", lambda _path: SimpleNamespace(_handle=1), raising=False
    )
    monkeypatch.setattr(probe, "loaded_modules", lambda: [{"name": core.name, "path": str(core)}])
    monkeypatch.setenv("SystemRoot", str(tmp_path / "Windows"))
    root = SimpleNamespace(
        tk=SimpleNamespace(
            eval=lambda query: str(
                runtime / "tcl" / ("tcl8.6" if query == "info library" else "tk8.6")
            ),
            call=lambda *_args: "8.6.15",
        )
    )
    if missing_file != "zlib":
        with pytest.raises(AttributeError, match="module 'ssl' has no attribute '__file__'"):
            probe.provenance(root, runtime)
        return
    facts = probe.provenance(root, runtime)
    assert set(facts["modules"]) == set(probe.MODULES) - {"zlib"}
    assert facts["actual_builtin_names"] == ["_imp", "zlib"]
    actual = facts["builtins"]["zlib"]
    assert actual["name"] == actual["spec_name"] == "zlib"
    assert actual["origin"] == "built-in"
    assert actual["imp_is_builtin"] == 1
    assert actual["loader_is_builtin_importer"] is actual["spec_loader_is_builtin_importer"] is True
    assert actual["has_file"] is actual["has_location"] is False
    assert actual["file"] is None
    assert actual["compile_version"] == actual["runtime_version"] == "1.3.1"
    assert actual["container"] == {
        "name": "python312.dll",
        "path": str(core),
        "bytes": core.stat().st_size,
        "sha256": probe.digest(core),
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", "fake_zlib"),
        ("spec_name", "fake_zlib"),
        ("imp_is_builtin", 0),
        ("imp_is_builtin", True),
        ("loader_is_builtin_importer", False),
        ("spec_loader_is_builtin_importer", False),
        ("origin", "frozen"),
        ("has_location", True),
        ("has_file", True),
        ("file", "/host/zlib.py"),
        ("compile_version", "1.3"),
        ("runtime_version", "1.2.13"),
    ],
)
def test_authored_claimed_builtin_requires_actual_identity_and_versions(authored, field, value):
    _, expected, sources, binding = authored
    sources["builtins"]["zlib"][field] = value
    with pytest.raises(ValueError, match="BuiltinImporter|versions"):
        probe.validate_provenance(
            sources,
            runtime=expected["runtime"],
            prefix=expected["prefix"],
            forbidden=expected["forbidden"],
            system_root=Path(sources["system_root"]),
            material_binding=binding,
        )


@pytest.mark.parametrize(
    "problem", ["absent_actual_builtin", "extra_builtin", "external_core", "core_digest"]
)
def test_authored_builtin_cannot_borrow_container_or_expand_missing_file_exception(
    authored, problem, tmp_path
):
    _, expected, sources, binding = authored
    if problem == "absent_actual_builtin":
        sources["actual_builtin_names"].remove("zlib")
    elif problem == "extra_builtin":
        sources["builtins"]["ssl"] = copy.deepcopy(sources["builtins"]["zlib"])
    elif problem == "external_core":
        sources["builtins"]["zlib"]["container"]["path"] = str(tmp_path / "host" / "python312.dll")
    else:
        sources["builtins"]["zlib"]["container"]["sha256"] = "f" * 64
    with pytest.raises(ValueError, match="built-in|container"):
        probe.validate_provenance(
            sources,
            runtime=expected["runtime"],
            prefix=expected["prefix"],
            forbidden=expected["forbidden"],
            system_root=Path(sources["system_root"]),
            material_binding=binding,
        )


@pytest.fixture
def authored_materials(authored, tmp_path):
    _, expected, _, _ = authored
    runtime = expected["runtime"]
    baseline = probe.inventory(runtime)
    lock = json.loads(
        (SOURCE.parents[1] / "engineering/private-python-runtime-v1.json").read_bytes()
    )
    lock_path, manifest_path = tmp_path / "lock.json", tmp_path / "manifest.json"
    probe.write_json(lock_path, lock)
    files = {
        row["path"]: {"size": row["bytes"], "sha256": row["sha256"], "git_blob": "a" * 40}
        for row in baseline["files"]
    }
    manifest = {
        "schema_version": 1,
        "scope": "engineering_runtime_candidate_only",
        "candidate_id": "private-cpython-3.12.16-windows-amd64-v1",
        "ready_for_user_acceptance": False,
        "qualification_report_is_external": True,
        "materials_lock_sha256": probe.digest(lock_path),
        "build_materials": {name: "b" * 64 for name in probe.BUILD_MATERIAL_HASHES},
        "runtime": {
            "files": files,
            "files_sha256": probe.hashlib.sha256(probe.canonical(files)).hexdigest(),
        },
    }
    probe.write_json(manifest_path, manifest)
    return runtime, baseline, lock, manifest, lock_path, manifest_path


def test_actual_runtime_inventory_and_raw_lock_bind_separate_builtin_container(
    authored_materials, authored
):
    runtime, baseline, lock, _manifest, lock_path, manifest_path = authored_materials
    binding = probe.bind_runtime_materials(
        runtime, baseline, manifest_path=manifest_path, lock_path=lock_path
    )
    assert binding["python_core"] == authored[3]["python_core"]
    assert binding["runtime_manifest_sha256"] == probe.digest(manifest_path)
    assert binding["materials_lock_sha256"] == probe.digest(lock_path)
    assert binding["runtime_inventory_sha256"] == baseline["inventory_sha256"]
    assert binding["cpython_source"] == lock["source"]
    assert binding["zlib_source"] in lock["externals"]


@pytest.mark.parametrize(
    "problem",
    [
        "lock_bytes",
        "cpython_commit",
        "zlib_commit",
        "core_bytes",
        "other_file_bytes",
        "missing_core",
        "missing_material",
    ],
)
def test_material_binding_rejects_changed_inputs_and_incomplete_core(authored_materials, problem):
    runtime, baseline, lock, manifest, lock_path, manifest_path = authored_materials
    if problem == "lock_bytes":
        lock_path.write_bytes(lock_path.read_bytes() + b" ")
    elif problem in {"cpython_commit", "zlib_commit"}:
        if problem == "cpython_commit":
            lock["source"]["commit"] = "c" * 40
        else:
            next(item for item in lock["externals"] if item["directory"] == "zlib-1.3.1")[
                "commit"
            ] = "c" * 40
        lock_path.write_bytes(probe.canonical(lock))
        manifest["materials_lock_sha256"] = probe.digest(lock_path)
    elif problem in {"core_bytes", "other_file_bytes"}:
        name = "python312.dll" if problem == "core_bytes" else "DLLs/python3.dll"
        manifest["runtime"]["files"][name]["sha256"] = "c" * 64
    elif problem == "missing_core":
        (runtime / "python312.dll").unlink()
        baseline = probe.inventory(runtime)
        del manifest["runtime"]["files"]["python312.dll"]
    else:
        del manifest["build_materials"]["compiled_source_report_sha256"]
    manifest["runtime"]["files_sha256"] = probe.hashlib.sha256(
        probe.canonical(manifest["runtime"]["files"])
    ).hexdigest()
    manifest_path.write_bytes(probe.canonical(manifest))
    with pytest.raises(ValueError):
        probe.bind_runtime_materials(
            runtime, baseline, manifest_path=manifest_path, lock_path=lock_path
        )


@pytest.mark.parametrize("host_dependency", [False, True])
def test_authored_parent_checks_dlls_loaded_only_after_native_dialog(
    authored, tmp_path, monkeypatch, host_dependency
):
    identity, expected, sources, binding = authored
    after = copy.deepcopy(sources)
    directory = tmp_path / "host" if host_dependency else Path(sources["system_root"]) / "System32"
    directory.mkdir()
    path = directory / "late-loaded.dll"
    path.write_bytes(b"authored post-dialog DLL; never loaded")
    after["loaded_modules"].append({"name": path.name, "path": str(path)})
    instances = []

    class Owner:
        def __init__(self, _python, _script, configuration, _output, *, timeout):
            self.configuration = configuration
            self.process = SimpleNamespace(pid=123, poll=lambda: None, wait=lambda **_kw: 0)
            self.events, self.commands = [], []
            self.aborted = self.finished = False
            instances.append(self)

        def wait_event(self, name):
            events = {
                "ready": {"identity": identity, "provenance": sources, "window_visible": True},
                "dialog_opening": {"title": self.configuration["dialog_title"]},
                "dialog_cancelled": {"selected": "", "window_alive": True, "provenance": after},
                "exit": {"pid": 123, "normal_stop_requested": True, "parent_disconnected": False},
            }
            event = {"event": name, **events[name]}
            self.events.append(event)
            return event

        def command(self, value):
            self.commands.append(value)
            return {"stopped": True}

        def finish(self):
            self.finished = True

        def abort_failed_start(self):
            self.aborted = True

    monkeypatch.setenv("SystemRoot", sources["system_root"])
    monkeypatch.setattr(
        probe, "cancel_owned_dialog", lambda pid, title: {"pid": pid, "title": title}
    )
    output = tmp_path / "owned-evidence"
    args = {
        "python": expected["python"],
        "prefix": expected["prefix"],
        "runtime": expected["runtime"],
        "output": output,
        "version": expected["version"],
        "forbidden": expected["forbidden"],
        "dialog": True,
        "material_binding": binding,
    }
    if host_dependency:
        with pytest.raises(ValueError, match="outside"):
            probe.run_owned(SimpleNamespace(OwnedProcess=Owner), **args)
        assert instances[0].aborted and not instances[0].finished and not instances[0].commands
        assert (output / "failure-events.json").is_file()
    else:
        report = probe.run_owned(SimpleNamespace(OwnedProcess=Owner), **args)
        assert report["native_dialog"]["cancelled"]["provenance"] == after
        assert instances[0].finished and not instances[0].aborted
    saved = json.loads((output / "native-dialog.json").read_bytes())
    assert saved["cancelled"]["provenance"]["loaded_modules"][-1]["path"] == str(path)
