"""Prepare the exact reviewed runtime component at a new stable experiment path.

This engineering bootstrap downloads only one explicitly locked GitHub artifact,
validates its original bytes and every runtime member, and extracts without
executing the candidate. Its report is a material receipt, not application or
clean-machine qualification. A prior output is never reused or overwritten.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import zipfile
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

MAX_ARCHIVE = 64 * 1024 * 1024
MAX_EXPANDED = 160 * 1024 * 1024
MAX_SOURCE_LOCK = 128 * 1024
SOURCE_LOCK_FIELDS = {
    "bytes",
    "sha256",
    "git_blob",
    "source_path",
    "source_head",
    "source_tree",
    "source_git_blob",
}


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def git_blob(raw: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


def plain_path(path: Path, *, missing: bool = False) -> Path:
    path = path.absolute()
    require(".." not in path.parts, "input/output path contains parent traversal")
    for item in reversed((path, *path.parents)):
        try:
            info = item.lstat()
        except FileNotFoundError:
            require(missing, "required input path is missing")
            continue
        require(
            not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
            "input/output paths must not cross links or reparse points",
        )
        require(
            stat.S_ISDIR(info.st_mode)
            if item != path
            else stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
            "input/output path is not a regular file or directory",
        )
    return path


def read(path: Path, limit: int) -> bytes:
    path = plain_path(path)
    before = path.stat()

    def identity(info, *, from_path=False):
        mode = info.st_mode
        if (
            from_path
            and os.name == "nt"
            and path.name.lower().endswith((".exe", ".bat", ".cmd", ".com"))
        ):
            # CPython's Windows path-stat adds these synthetic execution bits;
            # descriptor-stat reports only the underlying file attributes.
            require(mode & 0o111 == 0o111, "input executable path mode is inconsistent")
            mode &= ~0o111
        return (
            info.st_dev,
            info.st_ino,
            mode,
            info.st_nlink,
            info.st_size,
            info.st_mtime_ns,
            getattr(info, "st_birthtime_ns", None),
        )

    def stamp(info):
        return (*identity(info), info.st_ctime_ns)

    require(
        stat.S_ISREG(before.st_mode) and before.st_size <= limit, "input exceeds its file budget"
    )
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        # Windows path stat may expose creation time as ctime while fstat
        # exposes metadata change time. Keep each clock in its own domain;
        # neither the path nor held-descriptor change check is discarded.
        require(
            identity(opened) == identity(before, from_path=True),
            "input identity changed before reading",
        )
        require(stamp(plain_path(path).stat()) == stamp(before), "input changed before reading")
        raw = stream.read(limit + 1)
        require(stamp(os.fstat(stream.fileno())) == stamp(opened), "input changed while reading")
    require(
        stamp(plain_path(path).stat()) == stamp(before) and len(raw) == before.st_size,
        "input changed while reading",
    )
    return raw


def write(path: Path, raw: bytes) -> None:
    plain_path(path.parent)
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    require(read(path, len(raw)) == raw, "written material changed on read-back")


def json_bytes(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n").encode()


def strict_json(raw: bytes) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "duplicate JSON field")
            result[key] = value
        return result

    value = json.loads(
        raw,
        object_pairs_hook=unique,
        parse_constant=lambda _value: (_ for _ in ()).throw(ValueError("nonfinite JSON")),
    )
    require(isinstance(value, dict), "expected a JSON object")
    return value


def checked_archive(archive: zipfile.ZipFile, *, maximum_files: int) -> dict:
    members, aliases, expanded = {}, set(), 0
    for item in archive.infolist():
        path = PurePosixPath(item.filename)
        require(
            not item.is_dir()
            # ZipInfo preserves the decoded central-directory name separately
            # from Windows slash normalization and NUL truncation. Neither is
            # an acceptable repair of an explicitly approved material path.
            and item.orig_filename == item.filename
            and not path.is_absolute()
            and str(path) == item.filename
            and "\\" not in item.filename
            and ":" not in item.filename
            and not any(
                part in {".", ".."} or part.endswith((".", " ")) or any(ord(c) < 32 for c in part)
                for part in path.parts
            ),
            "archive contains an unsafe or non-file path",
        )
        mode = item.external_attr >> 16
        require(
            stat.S_IFMT(mode) in {0, stat.S_IFREG}
            and not item.flag_bits & 1
            and item.compress_type in {zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED},
            "archive contains an unsupported member type",
        )
        require(item.filename.casefold() not in aliases, "archive member paths alias")
        aliases.add(item.filename.casefold())
        members[item.filename] = item
        expanded += item.file_size
        require(
            item.file_size <= MAX_ARCHIVE
            and expanded <= MAX_EXPANDED
            and len(members) <= maximum_files,
            "archive exceeds its bounded inventory",
        )
    return members


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        return None


def download_artifact(lock: dict, output: Path) -> None:
    token = os.environ.get("GITHUB_TOKEN")
    require(bool(token), "the explicitly requested GitHub artifact needs the workflow token")
    artifact = lock["artifact"]
    url = (
        f"https://api.github.com/repos/{lock['repository']}/actions/artifacts/{artifact['id']}/zip"
    )
    request = Request(
        url,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    # Never forward the GitHub Authorization header to a storage redirect.
    try:
        response = build_opener(NoRedirect()).open(request, timeout=45)
    except HTTPError as error:
        require(error.code == 302, f"GitHub artifact request failed with HTTP {error.code}")
        location = error.headers.get("Location", "")
        parsed = urlsplit(location)
        require(
            parsed.scheme == "https"
            and parsed.hostname
            and parsed.username is None
            and parsed.password is None,
            "GitHub artifact redirect is not an HTTPS storage URL",
        )
        error.close()
        response = urlopen(Request(location), timeout=45)
    digest, size = hashlib.sha256(), 0
    with response, output.open("xb") as stream:
        require(response.status == 200, "artifact storage returned an unsuccessful status")
        while raw := response.read(1024 * 1024):
            size += len(raw)
            require(size <= artifact["bytes"], "artifact exceeds its exact approved byte length")
            digest.update(raw)
            stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    require(
        size == artifact["bytes"] and digest.hexdigest() == artifact["sha256"],
        "downloaded artifact differs from its approved identity",
    )


def validate_lock(lock: dict) -> None:
    require(
        lock.get("schema_version") == 1
        and lock.get("scope") == "explicit_runtime_component_reuse"
        and lock.get("repository") == "www1350/maple-vision-platform"
        and lock.get("ready_for_user_acceptance") is False,
        "unsupported runtime component input lock",
    )
    for key in ("head", "tree"):
        require(
            isinstance(lock.get(key), str) and re.fullmatch(r"[0-9a-f]{40}", lock[key]),
            "component lock omitted its original source identity",
        )
    require(
        type(lock.get("run_id")) is int and type(lock["artifact"].get("id")) is int,
        "component lock omitted its official run/artifact identity",
    )
    for record in [lock["artifact"], *lock["members"]]:
        require(
            type(record.get("bytes")) is int
            and 0 < record["bytes"] <= MAX_ARCHIVE
            and isinstance(record.get("sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", record["sha256"]),
            "invalid component material identity",
        )
    require(
        {item["path"] for item in lock["members"]}
        == {
            "private-python-3.12.16-windows-amd64-candidate.zip",
            "runtime-manifest.json",
            "material-lock.json",
            "probe/probe-report.json",
            "build-report.json",
        },
        "component lock omitted exact required material records",
    )
    require(len(lock["members"]) == 5, "component lock has duplicate material records")
    runtime_source_record(lock)


def runtime_source_record(lock: dict) -> dict:
    record = lock.get("runtime_source_lock")
    require(
        isinstance(record, dict) and set(record) == SOURCE_LOCK_FIELDS,
        "component lock omitted the exact runtime source-lock identity",
    )
    require(
        type(record["bytes"]) is int
        and 0 < record["bytes"] <= MAX_SOURCE_LOCK
        and isinstance(record["sha256"], str)
        and re.fullmatch(r"[0-9a-f]{64}", record["sha256"])
        and all(
            isinstance(record[key], str) and re.fullmatch(r"[0-9a-f]{40}", record[key])
            for key in ("git_blob", "source_head", "source_tree", "source_git_blob")
        ),
        "invalid runtime source-lock identity",
    )
    require(
        record["source_path"] == "engineering/private-python-runtime-v1.json"
        and record["source_head"] == lock["head"]
        and record["source_tree"] == lock["tree"],
        "runtime source-lock provenance differs from the approved component",
    )
    return record


def read_runtime_source_lock(path: Path, lock: dict) -> bytes:
    record = runtime_source_record(lock)
    raw = read(path, MAX_SOURCE_LOCK)
    require(
        len(raw) == record["bytes"]
        and sha(raw) == record["sha256"]
        and git_blob(raw) == record["git_blob"],
        "runtime source-lock bytes differ from the original producer identity",
    )
    strict_json(raw)
    return raw


def bind_runtime_source_lock(raw: bytes, lock: dict, material_root: Path, manifest: dict) -> None:
    record = runtime_source_record(lock)
    build = strict_json(read(material_root / "build-report.json", 1024 * 1024))
    require(
        build.get("lock") == {"size": len(raw), "sha256": sha(raw), "git_blob": git_blob(raw)}
        and manifest.get("materials_lock_sha256") == record["sha256"],
        "original build report and manifest do not bind the runtime source-lock bytes",
    )
    source = {"commit": record["source_head"], "tree": record["source_tree"]}
    ci = build.get("ci")
    require(
        build.get("passed") is True
        and build.get("source") == source
        and manifest.get("source") == source
        and isinstance(ci, dict)
        and ci.get("GITHUB_SHA") == record["source_head"]
        and ci.get("GITHUB_REPOSITORY") == lock["repository"]
        and ci.get("GITHUB_RUN_ID") == str(lock["run_id"])
        and json_bytes(manifest.get("ci")) == json_bytes(ci),
        "runtime source-lock provenance differs from original producer evidence",
    )
    canonical = strict_json(read(material_root / "material-lock.json", MAX_SOURCE_LOCK))
    require(
        json_bytes(strict_json(raw)) == json_bytes(canonical),
        "original canonical material-lock content differs from the verified raw source-lock",
    )


def prepare(artifact: Path, lock: dict, output: Path, *, runtime_source_lock: Path) -> dict:
    source_path = plain_path(runtime_source_lock)
    source_raw = read_runtime_source_lock(source_path, lock)
    raw = read(artifact, MAX_ARCHIVE)
    require(
        len(raw) == lock["artifact"]["bytes"] and sha(raw) == lock["artifact"]["sha256"],
        "artifact input differs from the approved source component",
    )
    material_root = output / "component-materials"
    material_root.mkdir()
    with zipfile.ZipFile(artifact) as archive:
        members = checked_archive(archive, maximum_files=1000)
        require(
            set(item["path"] for item in lock["members"]) <= members.keys(),
            "official artifact omitted locked runtime materials",
        )
        for record in lock["members"]:
            content = archive.read(members[record["path"]])
            require(
                len(content) == record["bytes"] and sha(content) == record["sha256"],
                "runtime component member differs from the lock",
            )
            destination = material_root / record["path"]
            destination.parent.mkdir(parents=True, exist_ok=True)
            write(destination, content)
    manifest_raw = read(material_root / "runtime-manifest.json", 16 * 1024 * 1024)
    manifest = strict_json(manifest_raw)
    require(
        manifest.get("scope") == "engineering_runtime_candidate_only"
        and manifest.get("candidate_id") == "private-cpython-3.12.16-windows-amd64-v1"
        and manifest.get("ready_for_user_acceptance") is False,
        "runtime component manifest is not the reviewed candidate contract",
    )
    bind_runtime_source_lock(source_raw, lock, material_root, manifest)
    source_copy = material_root / "runtime-source-lock.json"
    require(
        read_runtime_source_lock(source_path, lock) == source_raw,
        "runtime source-lock changed before runtime preparation",
    )
    write(source_copy, source_raw)
    require(
        read_runtime_source_lock(source_path, lock) == source_raw,
        "runtime source-lock changed before runtime preparation",
    )
    files = manifest["runtime"]["files"]
    runtime = output / "Maple 私有 Python"
    runtime.mkdir()
    inner = material_root / "private-python-3.12.16-windows-amd64-candidate.zip"
    with zipfile.ZipFile(inner) as archive:
        members = checked_archive(archive, maximum_files=10000)
        require(
            set(members) == {"runtime-manifest.json", *("python/" + name for name in files)},
            "runtime archive and approved complete manifest disagree",
        )
        require(
            archive.read("runtime-manifest.json") == manifest_raw,
            "internal and external runtime manifest bytes differ",
        )
        for name, record in sorted(files.items()):
            content = archive.read(members["python/" + name])
            require(
                len(content) == record["size"] and sha(content) == record["sha256"],
                "runtime payload differs from its complete manifest",
            )
            destination = runtime.joinpath(*PurePosixPath(name).parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            write(destination, content)
    require(read(artifact, MAX_ARCHIVE) == raw, "artifact changed during preparation")
    require(
        read_runtime_source_lock(source_path, lock) == source_raw
        and read(source_copy, MAX_SOURCE_LOCK) == source_raw,
        "runtime source-lock input or copy changed during preparation",
    )
    return {
        "runtime": str(runtime),
        "manifest_path": str(material_root / "runtime-manifest.json"),
        "manifest_sha256": sha(manifest_raw),
        "runtime_files": len(files),
        "runtime_bytes": sum(item["size"] for item in files.values()),
        "original_component": {key: lock[key] for key in ("repository", "run_id", "head", "tree")},
        "runtime_relocated_after_environment_creation": False,
        "runtime_source_lock_path": str(source_copy.absolute()),
        "runtime_source_lock": {
            **runtime_source_record(lock),
            "input_path": str(source_path),
            "origin": "explicit_checkout_input_matching_original_producer_bytes",
            "producer_raw_artifact_recovered": False,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--runtime-source-lock", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--artifact", type=Path)
    args = parser.parse_args(argv)
    lock_raw = read(args.lock, 64 * 1024)
    lock = strict_json(lock_raw)
    validate_lock(lock)
    output = plain_path(args.output, missing=True)
    require(not output.exists(), "preparation output already exists")
    for source in [
        args.lock,
        args.runtime_source_lock,
        *([args.artifact] if args.artifact else []),
    ]:
        source = plain_path(source, missing=source == args.runtime_source_lock)
        require(
            not output.is_relative_to(source) and not source.is_relative_to(output),
            "preparation output overlaps original inputs",
        )
    output.mkdir(parents=True)
    report = {
        "schema_version": 1,
        "scope": "runtime_component_material_preparation",
        "passed": False,
        "runtime_executed": False,
        "application_installed": False,
        "clean_machine_verified": False,
        "ready_for_user_acceptance": False,
        "source_lock_sha256": sha(lock_raw),
    }
    try:
        # Verify the actual explicit input before downloading any component bytes.
        # Never reconstruct checkout line endings or substitute canonical JSON.
        source_raw = read_runtime_source_lock(args.runtime_source_lock, lock)
        artifact = args.artifact or output / "official-runtime-artifact.zip"
        if args.artifact is None:
            download_artifact(lock, artifact)
        result = prepare(artifact, lock, output, runtime_source_lock=args.runtime_source_lock)
        require(
            read_runtime_source_lock(args.runtime_source_lock, lock) == source_raw
            and read(args.lock, 64 * 1024) == lock_raw,
            "preparation input lock changed during preparation",
        )
        report.update(result, passed=True)
    except Exception as error:
        # Avoid copying signed download URLs or authorization data into evidence.
        report["error_type"] = type(error).__name__
        if isinstance(error, ValueError):
            report["error_detail"] = str(error)[:2048]
    write(output / "preparation-report.json", json_bytes(report))
    print(
        json.dumps(
            {"passed": report["passed"], "report": str(output / "preparation-report.json")},
            ensure_ascii=True,
        )
    )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
