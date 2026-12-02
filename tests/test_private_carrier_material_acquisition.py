"""Real inert ZIP/FS cases for acquisition, not Windows application execution."""

from __future__ import annotations

import copy
import importlib.util
import io
import json
import os
import struct
import tracemalloc
import zipfile
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request

import pytest
import yaml

ROOT = Path(__file__).absolute().parents[1]
SCRIPT = ROOT / "scripts/prepare_private_carrier_materials.py"
SPEC = importlib.util.spec_from_file_location("carrier_material_author_test", SCRIPT)
assert SPEC and SPEC.loader
acquire = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(acquire)


def zip_bytes(members: dict[str, bytes], *, comment: bytes = b"") -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, raw in members.items():
            archive.writestr(name, raw)
        archive.comment = comment
    return stream.getvalue()


def identity(raw: bytes) -> dict:
    return {key: acquire.record(raw)[key] for key in ("bytes", "sha256")}


def dumps(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()


@pytest.fixture
def materials(tmp_path: Path):
    source_raw = b'{"authored_inert_source":true}\r\n'
    runtime_members = {
        "private-python-3.12.16-windows-amd64-candidate.zip": b"authored inert runtime",
        "runtime-manifest.json": b'{"authored_inert_manifest":true}\n',
        "material-lock.json": b'{"authored_inert_source":true}\n',
        "build-report.json": b'{"authored_inert_build":true}\n',
        "probe/probe-report.json": b'{"authored_inert_probe":true}\n',
    }
    runtime_raw = zip_bytes(runtime_members)
    runtime_artifact = {"id": 22, "name": "authored-runtime", **identity(runtime_raw)}
    source_record = {
        **acquire.record(source_raw),
        "source_path": "engineering/private-python-runtime-v1.json",
        "source_head": "a" * 40,
        "source_tree": "b" * 40,
        "source_git_blob": "c" * 40,
    }
    runtime_records = [{"path": name, **identity(raw)} for name, raw in runtime_members.items()]
    reuse = {
        "schema_version": 1,
        "scope": "explicit_runtime_component_reuse",
        "repository": acquire.REPOSITORY,
        "head": "a" * 40,
        "tree": "b" * 40,
        "run_id": 23,
        "job_id": 24,
        "artifact": runtime_artifact,
        "members": runtime_records,
        "runtime_source_lock": source_record,
        "ready_for_user_acceptance": False,
    }
    reuse_raw = dumps(reuse).replace(b"\n", b"\r\n")
    app_manifest = b'{"authored_inert_application":true}\n'
    app = zip_bytes({"manifest.json": app_manifest, "inert.txt": b"no application code"})
    selected = {
        "application.zip": app,
        "runtime-source-lock.json": source_raw,
        "runtime-reuse-lock.json": reuse_raw,
        "wheelhouse-source/wheelhouse.json": b'{"authored_inert_wheelhouse":true}\n',
        "wheelhouse-source/materials-lock.json": b'{"authored_inert_materials":true}\n',
        "wheelhouse-source/requirements-lock.txt": b"authored-inert==1\n",
        "wheelhouse-source/parser/pip.whl": b"authored parser bytes; never executed",
        **{
            f"wheelhouse-source/wheels/fixture-{index}.whl": b"inert wheel " + str(index).encode()
            for index in range(16)
        },
    }
    private_members = {"approved/" + name: raw for name, raw in selected.items()}
    private_members["unselected/retained.txt"] = b"UNSELECTED-CRC-SENTINEL"
    private_raw = zip_bytes(private_members)
    lock = {
        "schema_version": 1,
        "scope": "explicit_private_carrier_material_reuse",
        "repository": acquire.REPOSITORY,
        "repository_id": 25,
        "artifacts": {
            "private_installation": {
                "run_id": 11,
                "run_attempt": 1,
                "job_id": 12,
                "head": "d" * 40,
                "tree": "e" * 40,
                "artifact": {"id": 13, "name": "authored-private", **identity(private_raw)},
                "inventory": {
                    "files": len(private_members),
                    "bytes": sum(map(len, private_members.values())),
                },
            },
            "runtime_component": {
                "run_id": 23,
                "run_attempt": 1,
                "job_id": 24,
                "head": "a" * 40,
                "tree": "b" * 40,
                "artifact": runtime_artifact,
                "inventory": {
                    "files": len(runtime_members),
                    "bytes": sum(map(len, runtime_members.values())),
                },
            },
        },
        "selected_private_members": [
            {"source": "approved/" + name, "target": name, **identity(raw)}
            for name, raw in selected.items()
        ],
        "runtime_members": runtime_records,
        "expected_components": {
            "application_manifest_sha256": acquire.runtime.sha(app_manifest),
            "wheelhouse_manifest_sha256": acquire.runtime.sha(
                selected["wheelhouse-source/wheelhouse.json"]
            ),
            "runtime_manifest_sha256": acquire.runtime.sha(
                runtime_members["runtime-manifest.json"]
            ),
        },
        "runtime_source_lock_origin": (
            "private_consumer_artifact_copy_matching_approved_original_producer_bytes"
        ),
        "producer_raw_artifact_recovered": False,
        "ready_for_user_acceptance": False,
    }
    paths = {
        "private": tmp_path / "private.zip",
        "runtime": tmp_path / "runtime.zip",
        "lock": tmp_path / "approved.json",
        "output": tmp_path / "prepared",
    }
    paths["private"].write_bytes(private_raw)
    paths["runtime"].write_bytes(runtime_raw)
    paths["lock"].write_bytes(dumps(lock))
    return {
        "paths": paths,
        "lock": lock,
        "private_members": private_members,
        "runtime_members": runtime_members,
        "selected": selected,
        "private_raw": private_raw,
        "runtime_raw": runtime_raw,
    }


def run_local(value: dict) -> dict:
    paths = value["paths"]
    return acquire.prepare(
        paths["lock"],
        paths["output"],
        private_artifact=paths["private"],
        runtime_artifact=paths["runtime"],
    )


def change_private(value: dict, members: dict[str, bytes]) -> None:
    raw = zip_bytes(members)
    value["private_raw"] = raw
    value["paths"]["private"].write_bytes(raw)
    item = value["lock"]["artifacts"]["private_installation"]
    item["artifact"].update(identity(raw))
    item["inventory"] = {"files": len(members), "bytes": sum(map(len, members.values()))}
    value["paths"]["lock"].write_bytes(dumps(value["lock"]))


def test_local_bytes_preserved_and_not_claimed_as_official_or_native(materials, monkeypatch):
    monkeypatch.setattr(
        acquire, "api_bytes", lambda _path: pytest.fail("local inputs must not contact API")
    )
    before = {
        name: materials["paths"][name].read_bytes() for name in ("lock", "private", "runtime")
    }
    report = run_local(materials)
    assert report["passed"] is True
    assert report["official_metadata_checked"] is False
    assert report["acquisition_mode"] == "local_approved_original_bytes"
    assert report["complete_members_checked"] == {
        "private_installation": 24,
        "runtime_component": 5,
    }
    for key in (
        "product_qualified",
        "outer_native_launcher_verified",
        "clean_machine_verified",
        "ready_for_user_acceptance",
        "artifact_code_executed",
        "producer_raw_artifact_recovered",
    ):
        assert report[key] is False
    for name, raw in materials["selected"].items():
        assert (materials["paths"]["output"] / "inputs" / name).read_bytes() == raw
    assert b"\r\n" in (materials["paths"]["output"] / "inputs/runtime-reuse-lock.json").read_bytes()
    assert not (materials["paths"]["output"] / "unselected").exists()
    inventory = json.loads(
        (materials["paths"]["output"] / "source-inventory/private-installation.json").read_bytes()
    )
    assert {item["path"] for item in inventory} == set(materials["private_members"])
    for name, raw in before.items():
        assert materials["paths"][name].read_bytes() == raw


def test_wrong_original_zip_is_rejected_and_partial_attempt_retained(materials):
    materials["paths"]["private"].write_bytes(b"different unapproved bytes")
    with pytest.raises(ValueError, match="differs from approval"):
        run_local(materials)
    out = materials["paths"]["output"]
    failure = (out / "preparation-failure.json").read_bytes()
    assert json.loads(failure)["passed"] is False
    assert (out / "approved-material-lock.json").is_file()
    with pytest.raises(FileExistsError):
        run_local(materials)
    assert (out / "preparation-failure.json").read_bytes() == failure


def test_unselected_member_crc_is_actually_read(materials):
    raw = materials["private_raw"].replace(
        b"UNSELECTED-CRC-SENTINEL", b"UNSELECTED-CRC-SENTINEm", 1
    )
    materials["paths"]["private"].write_bytes(raw)
    materials["lock"]["artifacts"]["private_installation"]["artifact"].update(identity(raw))
    materials["paths"]["lock"].write_bytes(dumps(materials["lock"]))
    with pytest.raises(zipfile.BadZipFile, match="CRC"):
        run_local(materials)
    assert not (materials["paths"]["output"] / "inputs").exists()


@pytest.mark.parametrize(
    "name",
    [
        ".",
        "COM¹.txt",
        "folder/LPT².log",
        "CON .txt",
        "CONIN$",
        "folder/CONOUT$.txt",
        "../outside.txt",
        "Folder/retained.txt",
    ],
)
def test_unselected_unsafe_names_are_not_ignored(materials, name):
    members = dict(materials["private_members"])
    members["folder/retained.txt"] = b"first ordinary name"
    members[name] = b"unsafe authored member"
    change_private(materials, members)
    with pytest.raises(ValueError, match="path|name"):
        run_local(materials)


def test_file_and_implicit_directory_collision_is_rejected(materials):
    members = dict(materials["private_members"])
    members["conflict"] = b"file"
    members["conflict/child"] = b"child"
    change_private(materials, members)
    with pytest.raises(ValueError, match="alias|collide"):
        run_local(materials)


def test_original_central_name_nul_is_rejected(materials):
    members = dict(materials["private_members"])
    members["originalXname.txt"] = b"unselected"
    raw = zip_bytes(members).replace(b"originalXname.txt", b"original\0name.txt")
    item = materials["lock"]["artifacts"]["private_installation"]
    item["artifact"].update(identity(raw))
    item["inventory"] = {"files": len(members), "bytes": sum(map(len, members.values()))}
    materials["paths"]["private"].write_bytes(raw)
    materials["paths"]["lock"].write_bytes(dumps(materials["lock"]))
    with pytest.raises(ValueError, match="unsafe"):
        run_local(materials)


def test_unselected_symlink_member_is_rejected(materials):
    raw = bytearray(materials["private_raw"])
    start = raw.rindex(b"unselected/retained.txt") - 46
    assert raw[start : start + 4] == b"PK\x01\x02"
    struct.pack_into("<I", raw, start + 38, 0o120777 << 16)
    materials["paths"]["private"].write_bytes(raw)
    materials["lock"]["artifacts"]["private_installation"]["artifact"].update(identity(raw))
    materials["paths"]["lock"].write_bytes(dumps(materials["lock"]))
    with pytest.raises(ValueError, match="member type"):
        run_local(materials)


def test_real_original_replacement_during_scan_is_rejected(materials, monkeypatch):
    scan = acquire.scan_archive
    changed = False

    def replace_after_read(raw, approved, selected):
        nonlocal changed
        result = scan(raw, approved, selected)
        if not changed:
            replacement = materials["paths"]["private"].with_suffix(".replacement")
            replacement.write_bytes(
                zip_bytes(materials["private_members"], comment=b"different physical original")
            )
            os.replace(replacement, materials["paths"]["private"])
            changed = True
        return result

    monkeypatch.setattr(acquire, "scan_archive", replace_after_read)
    with pytest.raises(ValueError, match="original input changed"):
        run_local(materials)
    assert changed
    assert (materials["paths"]["output"] / "inputs/application.zip").is_file()
    assert (
        json.loads((materials["paths"]["output"] / "preparation-failure.json").read_bytes())[
            "passed"
        ]
        is False
    )


def test_source_reads_observed_size_without_large_quota_allocation(tmp_path):
    path = tmp_path / "tiny.json"
    path.write_bytes(b"tiny verified receipt")
    tracemalloc.start()
    try:
        raw, saved = acquire.source(path, acquire.MAX_ARCHIVE)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert raw == b"tiny verified receipt" and saved["bytes"] == len(raw)
    assert peak < 4 * 1024 * 1024


@pytest.mark.parametrize("case", ["source_hardlink", "source_symlink", "output_parent_symlink"])
def test_real_filesystem_links_are_rejected_without_touching_target(materials, tmp_path, case):
    sentinel = tmp_path / "sentinel"
    sentinel.mkdir()
    marker = sentinel / "keep.txt"
    marker.write_bytes(b"retain me")
    paths = materials["paths"]
    if case == "source_hardlink":
        os.link(paths["private"], tmp_path / "another-hardlink.zip")
    elif case == "source_symlink":
        link = tmp_path / "private-link.zip"
        try:
            link.symlink_to(paths["private"])
        except OSError as error:
            pytest.skip(f"symlink unavailable: {error}")
        paths["private"] = link
    else:
        link = tmp_path / "output-link"
        try:
            link.symlink_to(sentinel, target_is_directory=True)
        except OSError as error:
            pytest.skip(f"symlink unavailable: {error}")
        paths["output"] = link / "nested"
    with pytest.raises(ValueError, match="link|regular"):
        run_local(materials)
    assert marker.read_bytes() == b"retain me"
    assert sorted(path.name for path in sentinel.iterdir()) == ["keep.txt"]


@pytest.mark.parametrize(
    "path,value",
    [
        (("schema_version",), True),
        (("repository_id",), True),
        (("artifacts", "private_installation", "run_attempt"), 1.0),
        (("artifacts", "runtime_component", "artifact", "bytes"), True),
        (("artifacts", "private_installation", "inventory", "files"), True),
        (("producer_raw_artifact_recovered",), 0),
    ],
)
def test_approval_types_do_not_accept_boolean_integer_or_float_aliases(materials, path, value):
    lock = copy.deepcopy(materials["lock"])
    owner = lock
    for key in path[:-1]:
        owner = owner[key]
    owner[path[-1]] = value
    with pytest.raises(ValueError):
        acquire.validate_lock(lock)


def documents(lock, approved):
    repo = {"id": lock["repository_id"], "full_name": acquire.REPOSITORY}
    return {
        "artifact": {
            "id": approved["artifact"]["id"],
            "name": approved["artifact"]["name"],
            "size_in_bytes": approved["artifact"]["bytes"],
            "digest": "sha256:" + approved["artifact"]["sha256"],
            "expired": False,
            "workflow_run": {
                "id": approved["run_id"],
                "head_sha": approved["head"],
                "repository_id": lock["repository_id"],
                "head_repository_id": lock["repository_id"],
            },
        },
        "run": {
            "id": approved["run_id"],
            "run_attempt": approved["run_attempt"],
            "head_sha": approved["head"],
            "status": "completed",
            "conclusion": "success",
            "repository": repo,
            "head_repository": repo,
        },
        "job": {
            "id": approved["job_id"],
            "run_id": approved["run_id"],
            "run_attempt": approved["run_attempt"],
            "head_sha": approved["head"],
            "status": "completed",
            "conclusion": "success",
        },
        "commit": {"sha": approved["head"], "tree": {"sha": approved["tree"]}},
    }


@pytest.mark.parametrize(
    "path,value",
    [
        (("artifact", "expired"), True),
        (("artifact", "size_in_bytes"), 1),
        (("artifact", "digest"), "sha256:" + "0" * 64),
        (("artifact", "workflow_run", "head_sha"), "0" * 40),
        (("run", "run_attempt"), True),
        (("run", "head_repository", "id"), 999),
        (("job", "conclusion"), "cancelled"),
        (("job", "run_id"), 99),
        (("commit", "tree", "sha"), "0" * 40),
    ],
)
def test_official_provenance_requires_all_exact_source_fields(materials, path, value):
    lock = materials["lock"]
    approved = lock["artifacts"]["private_installation"]
    data = copy.deepcopy(documents(lock, approved))
    acquire.validate_provenance(lock, approved, data)
    owner = data
    for key in path[:-1]:
        owner = owner[key]
    owner[path[-1]] = value
    with pytest.raises(ValueError, match="official|artifact"):
        acquire.validate_provenance(lock, approved, data)


def test_download_wrapper_binds_provenance_before_downloading_authored_bytes(
    materials, monkeypatch
):
    responses = {}
    for role, approved in materials["lock"]["artifacts"].items():
        docs = documents(materials["lock"], approved)
        for kind, path in {
            "artifact": f"actions/artifacts/{approved['artifact']['id']}",
            "run": f"actions/runs/{approved['run_id']}",
            "job": f"actions/jobs/{approved['job_id']}",
            "commit": f"git/commits/{approved['head']}",
        }.items():
            responses[path] = dumps(docs[kind])
    calls = []

    def api(path):
        calls.append(("metadata", path))
        return responses[path]

    def download(lock, destination):
        role = "private_installation" if lock["artifact"]["id"] == 13 else "runtime_component"
        assert sum(item[0] == "metadata" for item in calls) >= (
            4 if role == "private_installation" else 8
        )
        assert lock["repository"] == acquire.REPOSITORY
        raw = (
            materials["private_raw"] if role == "private_installation" else materials["runtime_raw"]
        )
        calls.append(("download", role))
        with destination.open("xb") as stream:
            stream.write(raw)

    monkeypatch.setattr(acquire, "api_bytes", api)
    monkeypatch.setattr(acquire.runtime, "download_artifact", download)
    report = acquire.prepare(materials["paths"]["lock"], materials["paths"]["output"])
    assert report["official_metadata_checked"] is True
    assert report["artifact_code_executed"] is False
    assert len(calls) == 10
    assert len(list((materials["paths"]["output"] / "official").iterdir())) == 8


def test_rejected_official_origin_never_starts_archive_download(materials, monkeypatch):
    approved = materials["lock"]["artifacts"]["private_installation"]
    data = documents(materials["lock"], approved)
    data["commit"]["tree"]["sha"] = "f" * 40
    responses = iter(dumps(data[kind]) for kind in ("artifact", "run", "job", "commit"))
    monkeypatch.setattr(acquire, "api_bytes", lambda _path: next(responses))
    monkeypatch.setattr(
        acquire.runtime,
        "download_artifact",
        lambda *_args: pytest.fail("unapproved origin downloaded"),
    )
    with pytest.raises(ValueError, match="tree differs"):
        acquire.prepare(materials["paths"]["lock"], materials["paths"]["output"])
    out = materials["paths"]["output"]
    assert len(list((out / "official").iterdir())) == 4
    assert not (out / "private-artifact.zip").exists()
    assert (out / "preparation-failure.json").is_file()


def test_saved_failure_redacts_token_and_signed_query(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "authored-secret")
    text = acquire.error_summary(
        ValueError("authored-secret https://storage.test/item?token=secret failed")
    )
    assert "authored-secret" not in text and "token=secret" not in text
    assert "<redacted_token>" in text and "<redacted_url>" in text


def test_both_local_artifacts_required_before_creating_output(materials):
    paths = materials["paths"]
    with pytest.raises(ValueError, match="both"):
        acquire.prepare(paths["lock"], paths["output"], private_artifact=paths["private"])
    assert not paths["output"].exists()


def test_extra_link_is_rejected_without_recursive_external_inventory(tmp_path, monkeypatch):
    owned = acquire.OwnedOutput(tmp_path / "output")
    owned.write("nested/receipt.json", b"inert receipt")
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "do-not-enumerate.txt"
    sentinel.write_bytes(b"retain external bytes")
    link = owned.root / "extra-link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"symlink unavailable: {error}")
    original = acquire.os.scandir
    scanned = []

    def bounded(path):
        scanned.append(Path(path))
        assert Path(path) not in {outside, link}
        return original(path)

    monkeypatch.setattr(acquire.os, "scandir", bounded)
    with pytest.raises(ValueError, match="extra path"):
        owned.verify()
    assert outside not in scanned and link not in scanned
    assert sentinel.read_bytes() == b"retain external bytes"


def test_selected_member_cannot_be_missing_from_approved_container(materials):
    members = dict(materials["private_members"])
    del members["approved/application.zip"]
    change_private(materials, members)
    with pytest.raises(ValueError, match="omitted a selected"):
        run_local(materials)


def test_original_reuse_lock_cross_binds_the_runtime_container(materials):
    members = dict(materials["private_members"])
    reuse = json.loads(members["approved/runtime-reuse-lock.json"])
    reuse["artifact"]["sha256"] = "0" * 64
    raw = dumps(reuse)
    members["approved/runtime-reuse-lock.json"] = raw
    next(
        item
        for item in materials["lock"]["selected_private_members"]
        if item["target"] == "runtime-reuse-lock.json"
    ).update(identity(raw))
    change_private(materials, members)
    with pytest.raises(ValueError, match="original reuse lock differs"):
        run_local(materials)


def test_approval_of_expanded_inventory_cannot_be_skipped(materials):
    materials["lock"]["artifacts"]["private_installation"]["inventory"]["bytes"] += 1
    materials["paths"]["lock"].write_bytes(dumps(materials["lock"]))
    with pytest.raises(ValueError, match="complete archive inventory"):
        run_local(materials)


def redirect(url: str, location: str) -> HTTPError:
    headers = Message()
    headers["Location"] = location
    return HTTPError(url, 302, "authored redirect", headers, None)


@pytest.mark.parametrize(
    "destination",
    [
        "http://storage.test/object",
        "https://user:pass@storage.test/object",
        "https://storage.test:444/object",
        "https://storage.test/object#fragment",
    ],
)
def test_storage_rejects_each_unsafe_redirect_before_request(monkeypatch, destination):
    calls = []

    class Opener:
        def open(self, request, timeout):
            calls.append(request.full_url)
            assert timeout == 45 and not request.has_header("Authorization")
            raise redirect(request.full_url, destination)

    monkeypatch.setattr(acquire, "build_opener", lambda *_args: Opener())
    with pytest.raises(ValueError, match="HTTPS"):
        acquire.storage_https(Request("https://first.test/object?signature=authored"), timeout=45)
    assert calls == ["https://first.test/object?signature=authored"]


def test_storage_redirects_are_bounded_and_do_not_forward_headers(monkeypatch):
    requests = []

    class Opener:
        def open(self, request, timeout):
            requests.append(request)
            assert timeout == 45 and not request.header_items()
            raise redirect(request.full_url, "/again?signature=authored")

    monkeypatch.setattr(acquire, "build_opener", lambda *_args: Opener())
    with pytest.raises(ValueError, match="redirect budget"):
        acquire.storage_https(Request("https://storage.test/start"), timeout=45)
    assert len(requests) == 5


def test_private_downloader_storage_hook_is_restored_after_real_exception(tmp_path, monkeypatch):
    original = acquire.runtime.urlopen

    def failure(_lock, _destination):
        assert acquire.runtime.urlopen is acquire.storage_https
        raise OSError("authored download failure")

    monkeypatch.setattr(acquire.runtime, "download_artifact", failure)
    with pytest.raises(OSError, match="authored download failure"):
        acquire.download({}, tmp_path / "unused.zip")
    assert acquire.runtime.urlopen is original


def test_workflow_is_isolated_and_preserves_bounded_native_failure_evidence():
    workflow = yaml.safe_load((ROOT / ".github/workflows/private-carrier-entry.yml").read_text())
    triggers = workflow.get("on", workflow.get(True))
    assert triggers == {"push": {"branches": ["feature/private-carrier-entry-20261202-1ff"]}}
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    job = workflow["jobs"]["entry"]
    native = next(step for step in job["steps"] if "actual CMD" in step.get("name", ""))
    assert "--timeout 1800 --exit-timeout 120 --trace-delay 15" in native["run"]
    assert "runtime/python.exe" in native["run"] and "-I -B -X utf8" in native["run"]
    assert native["timeout-minutes"] * 60 >= 1800 + 120 + 120
    upload = next(
        step for step in job["steps"] if step.get("uses", "").startswith("actions/upload-artifact@")
    )
    assert upload["if"] == "always()"
    paths = upload["with"]["path"].splitlines()
    assert any(path.endswith("MapleVision-Private-Preview.zip") for path in paths)
    assert all(
        not path.endswith(
            ("/private-artifact.zip", "/runtime-artifact.zip", "/runtime/", "/inputs/")
        )
        for path in paths
    )
    assert job["timeout-minutes"] > sum(step.get("timeout-minutes", 0) for step in job["steps"])
