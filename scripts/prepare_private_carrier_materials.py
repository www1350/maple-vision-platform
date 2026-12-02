"""Acquire two explicitly approved artifacts for a passive private-player carrier.

The checked-in input lock is the approval authority. GitHub metadata is a separate
provenance check; neither that metadata nor a saved ``passed`` flag approves new
bytes. Nothing from either artifact is imported or executed here.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import re
import stat
import sys
import types
import unicodedata
import zipfile
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, build_opener

REPOSITORY = "www1350/maple-vision-platform"
MAX_ARCHIVE = 64 * 1024 * 1024
MAX_EXPANDED = 160 * 1024 * 1024
MAX_COMBINED_EXPANDED = 256 * 1024 * 1024
MAX_FILES = 5000
MAX_METADATA = 4 * 1024 * 1024
MAX_OUTPUT = 144 * 1024 * 1024
ROLES = ("private_installation", "runtime_component")
RUNTIME_MEMBERS = {
    "private-python-3.12.16-windows-amd64-candidate.zip",
    "runtime-manifest.json",
    "material-lock.json",
    "probe/probe-report.json",
    "build-report.json",
}
RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    prefix + suffix for prefix in ("COM", "LPT") for suffix in "123456789¹²³"
}

# This is trusted engineering source from the checkout, never artifact code.
# Compile the captured bytes so the source receipt describes the code we use.
_HELPER_PATH = Path(__file__).absolute().with_name("prepare_private_player_runtime.py")
_HELPER_RAW = _HELPER_PATH.read_bytes()
runtime = types.ModuleType("_carrier_material_runtime_preparer")
runtime.__file__ = str(_HELPER_PATH)
exec(compile(_HELPER_RAW, str(_HELPER_PATH), "exec"), runtime.__dict__)
require = runtime.require


def record(raw: bytes) -> dict:
    return {"bytes": len(raw), "sha256": runtime.sha(raw), "git_blob": runtime.git_blob(raw)}


def stamp(info: os.stat_result) -> tuple:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
        getattr(info, "st_birthtime_ns", None),
    )


def source(path: Path, limit: int) -> tuple[bytes, dict]:
    path = runtime.plain_path(path)
    before = path.stat()
    require(stat.S_ISREG(before.st_mode) and before.st_size <= limit, "input budget exceeded")
    # Use the observed length, not a large quota, for the actual allocation.
    raw = runtime.read(path, before.st_size)
    require(stamp(path.stat()) == stamp(before), "input changed across material read")
    return raw, {"path": str(path), **record(raw), "path_stamp": list(stamp(before))}


def same_source(path: Path, saved: dict, limit: int) -> None:
    require(source(path, limit)[1] == saved, "original input changed during material preparation")


def relative(name: object) -> str:
    require(isinstance(name, str) and bool(name), "material path must be a nonempty string")
    path = PurePosixPath(name)
    require(
        bool(path.parts)
        and not path.is_absolute()
        and str(path) == name
        and name == unicodedata.normalize("NFC", name)
        and not any(character in name for character in '\\:<>"|?*')
        and not any(ord(character) < 32 for character in name)
        and all(
            part not in {".", ".."}
            and not part.endswith((".", " "))
            and part.split(".", 1)[0].rstrip(" ").upper() not in RESERVED
            for part in path.parts
        ),
        "material path is not a portable regular-file name",
    )
    return name


def namespace(names: list[str]) -> None:
    entries: dict[str, tuple[str, str]] = {}
    for name in names:
        path = PurePosixPath(relative(name))
        for prefix in reversed(path.parents):
            if str(prefix) == ".":
                continue
            value = (str(prefix), "directory")
            key = str(prefix).casefold()
            require(key not in entries or entries[key] == value, "material directory paths alias")
            entries[key] = value
        require(name.casefold() not in entries, "material paths alias or collide")
        entries[name.casefold()] = (name, "file")


def exact_keys(value: object, keys: set[str], label: str) -> dict:
    require(isinstance(value, dict) and set(value) == keys, f"invalid {label} fields")
    return value


def positive(value: object, maximum: int, label: str) -> None:
    require(type(value) is int and 0 < value <= maximum, f"invalid {label}")


def digest(value: object, length: int, label: str) -> None:
    require(isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{length}}}", value), label)


def material_identity(value: dict) -> None:
    positive(value["bytes"], MAX_ARCHIVE, "material byte length")
    digest(value["sha256"], 64, "invalid material SHA256")


def validate_lock(lock: dict) -> None:
    exact_keys(
        lock,
        {
            "schema_version",
            "scope",
            "repository",
            "repository_id",
            "artifacts",
            "selected_private_members",
            "runtime_members",
            "expected_components",
            "runtime_source_lock_origin",
            "producer_raw_artifact_recovered",
            "ready_for_user_acceptance",
        },
        "carrier material lock",
    )
    require(
        type(lock["schema_version"]) is int
        and lock["schema_version"] == 1
        and lock["scope"] == "explicit_private_carrier_material_reuse"
        and lock["repository"] == REPOSITORY
        and lock["runtime_source_lock_origin"]
        == "private_consumer_artifact_copy_matching_approved_original_producer_bytes"
        and lock["producer_raw_artifact_recovered"] is False
        and lock["ready_for_user_acceptance"] is False,
        "unsupported carrier material approval scope",
    )
    positive(lock["repository_id"], 2**63 - 1, "repository id")
    artifacts = exact_keys(lock["artifacts"], set(ROLES), "artifact roles")
    for item in artifacts.values():
        exact_keys(
            item,
            {"run_id", "run_attempt", "job_id", "head", "tree", "artifact", "inventory"},
            "artifact source",
        )
        for key in ("run_id", "run_attempt", "job_id"):
            positive(item[key], 2**63 - 1, key)
        for key in ("head", "tree"):
            digest(item[key], 40, f"invalid source {key}")
        artifact = exact_keys(
            item["artifact"], {"id", "name", "bytes", "sha256"}, "artifact identity"
        )
        positive(artifact["id"], 2**63 - 1, "artifact id")
        require(
            isinstance(artifact["name"], str)
            and re.fullmatch(r"[A-Za-z0-9_-]{1,120}", artifact["name"]),
            "invalid artifact name",
        )
        material_identity(artifact)
        inventory = exact_keys(item["inventory"], {"files", "bytes"}, "complete inventory")
        positive(inventory["files"], MAX_FILES, "archive member count")
        positive(inventory["bytes"], MAX_EXPANDED, "archive expanded byte count")
    require(
        sum(item["inventory"]["bytes"] for item in artifacts.values()) <= MAX_COMBINED_EXPANDED,
        "combined expanded inventory exceeds budget",
    )
    require(
        artifacts[ROLES[0]]["artifact"]["id"] != artifacts[ROLES[1]]["artifact"]["id"],
        "artifact roles must be distinct",
    )
    selected = lock["selected_private_members"]
    require(
        isinstance(selected, list) and len(selected) == 23,
        "expected exactly 23 private material members",
    )
    for member in selected:
        exact_keys(member, {"source", "target", "bytes", "sha256"}, "selected member")
        relative(member["source"])
        relative(member["target"])
        material_identity(member)
    namespace([member["source"] for member in selected])
    namespace([member["target"] for member in selected])
    targets = {member["target"] for member in selected}
    require(
        {"application.zip", "runtime-source-lock.json", "runtime-reuse-lock.json"} <= targets
        and len([name for name in targets if name.startswith("wheelhouse-source/")]) == 20
        and {
            "wheelhouse-source/wheelhouse.json",
            "wheelhouse-source/materials-lock.json",
            "wheelhouse-source/requirements-lock.txt",
        }
        <= targets,
        "selected materials must contain the complete original application, locks and wheelhouse",
    )
    members = lock["runtime_members"]
    require(
        isinstance(members, list) and len(members) == 5, "expected five runtime material members"
    )
    for member in members:
        exact_keys(member, {"path", "bytes", "sha256"}, "runtime member")
        relative(member["path"])
        material_identity(member)
    namespace([member["path"] for member in members])
    require(
        {member["path"] for member in members} == RUNTIME_MEMBERS, "runtime material members differ"
    )
    components = exact_keys(
        lock["expected_components"],
        {"application_manifest_sha256", "wheelhouse_manifest_sha256", "runtime_manifest_sha256"},
        "approved component hashes",
    )
    for value in components.values():
        digest(value, 64, "invalid approved component SHA256")
    require(
        next(
            member["sha256"]
            for member in selected
            if member["target"] == "wheelhouse-source/wheelhouse.json"
        )
        == components["wheelhouse_manifest_sha256"],
        "wheelhouse approval differs from selected original bytes",
    )
    require(
        next(member["sha256"] for member in members if member["path"] == "runtime-manifest.json")
        == components["runtime_manifest_sha256"],
        "runtime manifest approval differs from selected original bytes",
    )


class OwnedOutput:
    """Fresh ordinary directories; no overwrites, following links, or cleanup replay."""

    def __init__(self, root: Path):
        self.root = runtime.plain_path(root, missing=True)
        runtime.plain_path(self.root.parent)
        self.root.mkdir()
        self.directories = {self.root: self.directory_identity(self.root)}
        self.files: dict[str, dict] = {}
        self.bytes = 0

    @staticmethod
    def directory_identity(path: Path) -> tuple:
        info = runtime.plain_path(path).stat()
        require(stat.S_ISDIR(info.st_mode), "owned output directory changed type")
        return info.st_dev, info.st_ino, info.st_mode

    def check_directories(self) -> None:
        for path, identity in self.directories.items():
            require(
                self.directory_identity(path) == identity, "owned output directory was replaced"
            )

    def destination(self, name: str) -> Path:
        name = relative(name)
        self.check_directories()
        path = self.root / name
        parent = self.root
        for part in PurePosixPath(name).parts[:-1]:
            parent /= part
            if parent not in self.directories:
                parent.mkdir()
                self.directories[parent] = self.directory_identity(parent)
        require(name not in self.files and not path.exists(), "owned material path already exists")
        return path

    def register(self, name: str, raw: bytes) -> None:
        self.bytes += len(raw)
        require(self.bytes <= MAX_OUTPUT and len(self.files) < 64, "prepared output exceeds budget")
        actual, receipt = source(self.root / name, max(MAX_METADATA, len(raw)))
        require(actual == raw, "prepared output changed on read-back")
        self.files[name] = receipt
        self.check_directories()

    def write(self, name: str, raw: bytes) -> None:
        require(self.bytes + len(raw) <= MAX_OUTPUT, "prepared output exceeds budget")
        runtime.write(self.destination(name), raw)
        self.register(name, raw)

    def json(self, name: str, value: object) -> None:
        raw = runtime.json_bytes(value)
        require(len(raw) <= MAX_METADATA, "generated metadata exceeds budget")
        self.write(name, raw)

    def verify(self) -> None:
        self.check_directories()
        expected = {self.root / name for name in self.files} | set(self.directories)
        # Enumerate only the directories this attempt created and still owns.
        # A newly inserted Windows junction must never become a recursion root.
        actual = {self.root}
        for directory, identity in self.directories.items():
            require(
                self.directory_identity(directory) == identity, "owned output directory changed"
            )
            with os.scandir(directory) as entries:
                for entry in entries:
                    path = directory / entry.name
                    require(path in expected, "prepared output has an extra path")
                    actual.add(path)
        require(actual == expected, "prepared output has extra or missing paths")
        for name, saved in self.files.items():
            same_source(self.root / name, saved, max(MAX_METADATA, saved["bytes"]))
        self.check_directories()


def scan_archive(
    raw: bytes, approved: dict, selected: dict[str, dict]
) -> tuple[list[dict], dict[str, bytes]]:
    require(
        len(raw) == approved["artifact"]["bytes"]
        and runtime.sha(raw) == approved["artifact"]["sha256"],
        "artifact bytes differ from the explicit approval",
    )
    captured: dict[str, bytes] = {}
    inventory = []
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = runtime.checked_archive(archive, maximum_files=approved["inventory"]["files"])
        namespace(list(members))
        require(
            len(members) == approved["inventory"]["files"]
            and sum(item.file_size for item in members.values()) == approved["inventory"]["bytes"],
            "complete archive inventory differs from approval",
        )
        require(set(selected) <= set(members), "approved archive omitted a selected member")
        for name, item in members.items():
            size = 0
            sha = hashlib.sha256()
            blob = hashlib.sha1(b"blob " + str(item.file_size).encode() + b"\0")
            pieces = []
            with archive.open(item) as stream:
                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    require(size <= item.file_size, "archive member exceeded its exact size")
                    sha.update(chunk)
                    blob.update(chunk)
                    if name in selected:
                        pieces.append(chunk)
            value = {"bytes": size, "sha256": sha.hexdigest(), "git_blob": blob.hexdigest()}
            require(size == item.file_size, "archive member ended early")
            inventory.append({"path": name, **value, "crc32": item.CRC})
            if name in selected:
                require(
                    size == selected[name]["bytes"] and value["sha256"] == selected[name]["sha256"],
                    "selected original member differs from explicit approval",
                )
                captured[name] = b"".join(pieces)
    return inventory, captured


def api_bytes(path: str) -> bytes:
    token = os.environ.get("GITHUB_TOKEN")
    require(bool(token), "official metadata acquisition requires the workflow token")
    url = f"https://api.github.com/repos/{REPOSITORY}/{path}"
    request = Request(
        url,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with build_opener(runtime.NoRedirect()).open(request, timeout=45) as response:
        require(
            response.status == 200 and response.geturl() == url,
            "official metadata request failed or redirected",
        )
        raw = response.read(MAX_METADATA + 1)
    require(len(raw) <= MAX_METADATA, "official metadata exceeds budget")
    return raw


def storage_https(request: Request, *, timeout: int):
    """Bound storage redirects without forwarding GitHub credentials."""
    current = request.full_url
    require(not request.has_header("Authorization"), "storage request included credentials")
    for attempt in range(5):
        parsed = urlsplit(current)
        require(
            parsed.scheme == "https"
            and parsed.hostname
            and parsed.username is None
            and parsed.password is None
            and parsed.port in {None, 443}
            and not parsed.fragment,
            "artifact storage redirect is not an ordinary HTTPS URL",
        )
        try:
            return build_opener(runtime.NoRedirect()).open(Request(current), timeout=timeout)
        except HTTPError as error:
            try:
                require(
                    error.code in {301, 302, 303, 307, 308} and attempt < 4,
                    "artifact storage failed or exceeded its redirect budget",
                )
                location = error.headers.get("Location", "")
                require(bool(location), "artifact storage redirect omitted its location")
                current = urljoin(current, location)
            finally:
                error.close()
    raise AssertionError("bounded storage redirect loop did not return")


def download(approved: dict, destination: Path) -> None:
    # The existing downloader still owns its exact length/SHA streaming check.
    # This private module is used only by this single-threaded engineering tool;
    # additionally constrain its otherwise standard-library storage redirects.
    original = runtime.urlopen
    runtime.urlopen = storage_https
    try:
        runtime.download_artifact({"repository": REPOSITORY, "artifact": approved}, destination)
    finally:
        runtime.urlopen = original


def typed_equal(actual: object, expected: object, message: str) -> None:
    require(runtime.json_bytes(actual) == runtime.json_bytes(expected), message)


def validate_provenance(lock: dict, approved: dict, documents: dict) -> None:
    artifact, run, job, commit = (documents[key] for key in ("artifact", "run", "job", "commit"))
    for key, value in {
        "id": approved["artifact"]["id"],
        "name": approved["artifact"]["name"],
        "size_in_bytes": approved["artifact"]["bytes"],
        "digest": "sha256:" + approved["artifact"]["sha256"],
        "expired": False,
    }.items():
        typed_equal(artifact.get(key), value, f"official artifact {key} differs")
    expected_workflow = {
        "id": approved["run_id"],
        "head_sha": approved["head"],
        "repository_id": lock["repository_id"],
        "head_repository_id": lock["repository_id"],
    }
    require(isinstance(artifact.get("workflow_run"), dict), "artifact omitted workflow origin")
    for key, value in expected_workflow.items():
        typed_equal(artifact["workflow_run"].get(key), value, f"artifact workflow {key} differs")
    for key, value in {
        "id": approved["run_id"],
        "run_attempt": approved["run_attempt"],
        "head_sha": approved["head"],
        "status": "completed",
        "conclusion": "success",
    }.items():
        typed_equal(run.get(key), value, f"official run {key} differs")
    for key in ("repository", "head_repository"):
        require(isinstance(run.get(key), dict), "official run omitted repository identity")
        typed_equal(run[key].get("id"), lock["repository_id"], "official run repository id differs")
        typed_equal(run[key].get("full_name"), REPOSITORY, "official run repository name differs")
    for key, value in {
        "id": approved["job_id"],
        "run_id": approved["run_id"],
        "run_attempt": approved["run_attempt"],
        "head_sha": approved["head"],
        "status": "completed",
        "conclusion": "success",
    }.items():
        typed_equal(job.get(key), value, f"official job {key} differs")
    typed_equal(commit.get("sha"), approved["head"], "official commit differs")
    require(isinstance(commit.get("tree"), dict), "official commit omitted its tree")
    typed_equal(commit["tree"].get("sha"), approved["tree"], "official commit tree differs")


def collect_provenance(lock: dict, role: str, owned: OwnedOutput) -> dict:
    approved = lock["artifacts"][role]
    paths = {
        "artifact": f"actions/artifacts/{approved['artifact']['id']}",
        "run": f"actions/runs/{approved['run_id']}",
        "job": f"actions/jobs/{approved['job_id']}",
        "commit": f"git/commits/{approved['head']}",
    }
    documents = {}
    for kind, path in paths.items():
        raw = api_bytes(path)
        owned.write(f"official/{role}-{kind}.json", raw)
        documents[kind] = runtime.strict_json(raw)
    validate_provenance(lock, approved, documents)
    return {
        "official_metadata_checked": True,
        "api_endpoints": [
            f"https://api.github.com/repos/{REPOSITORY}/{path}" for path in paths.values()
        ],
    }


def cross_bind(lock: dict, private: dict[str, bytes]) -> None:
    reuse = runtime.strict_json(private["runtime-reuse-lock.json"])
    runtime.validate_lock(reuse)
    approved = lock["artifacts"]["runtime_component"]
    for key in ("head", "tree", "run_id", "job_id", "artifact"):
        typed_equal(
            reuse[key], approved[key], "original reuse lock differs from approved runtime source"
        )
    typed_equal(reuse["repository"], lock["repository"], "runtime reuse repository differs")
    typed_equal(reuse["members"], lock["runtime_members"], "runtime reuse material members differ")
    source_raw = private["runtime-source-lock.json"]
    expected = runtime.runtime_source_record(reuse)
    require(
        record(source_raw) == {key: expected[key] for key in ("bytes", "sha256", "git_blob")},
        "consumer source-lock copy differs from approved producer identity",
    )
    runtime.strict_json(source_raw)


def error_summary(error: Exception) -> str:
    message = re.sub(r"https?://\S+", "<redacted_url>", str(error))
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        message = message.replace(token, "<redacted_token>")
    return f"{type(error).__name__}: {message[:1200]}"


def prepare(
    lock_path: Path,
    output: Path,
    *,
    private_artifact: Path | None = None,
    runtime_artifact: Path | None = None,
) -> dict:
    require(
        (private_artifact is None) == (runtime_artifact is None),
        "provide both original artifact paths or neither",
    )
    lock_raw, lock_source = source(lock_path, MAX_METADATA)
    lock = runtime.strict_json(lock_raw)
    validate_lock(lock)
    helper_raw, helper_source = source(_HELPER_PATH, MAX_METADATA)
    require(helper_raw == _HELPER_RAW, "loaded engineering helper source changed")
    _, own_source = source(Path(__file__), MAX_METADATA)
    output = runtime.plain_path(output, missing=True)
    checkout = Path(__file__).absolute().parent.parent
    require(
        not output.is_relative_to(checkout) and not checkout.is_relative_to(output),
        "material output must be separate from engineering checkout",
    )
    original_paths = [Path(lock_source["path"]), _HELPER_PATH, Path(__file__).absolute()]
    local = private_artifact is not None
    if local:
        original_paths += [
            runtime.plain_path(private_artifact),
            runtime.plain_path(runtime_artifact),
        ]
    require(
        all(not path.is_relative_to(output) and path != output for path in original_paths),
        "material output overlaps an original input",
    )
    owned = OwnedOutput(output)
    report = {
        "schema_version": 1,
        "scope": "approved_private_carrier_material_preparation",
        "passed": False,
        "phase": "input_provenance",
        "acquisition_mode": "local_approved_original_bytes" if local else "official_artifacts",
        "official_metadata_checked": False,
        "product_qualified": False,
        "outer_native_launcher_verified": False,
        "clean_machine_verified": False,
        "ready_for_user_acceptance": False,
        "artifact_code_executed": False,
        "original_inputs": [lock_source, helper_source, own_source],
    }
    try:
        owned.write("approved-material-lock.json", lock_raw)
        originals = []
        raw_artifacts = {}
        provenance = {}
        for role, supplied in zip(ROLES, (private_artifact, runtime_artifact), strict=True):
            approved = lock["artifacts"][role]
            name = "private-artifact.zip" if role == ROLES[0] else "runtime-artifact.zip"
            if local:
                raw, saved = source(supplied, MAX_ARCHIVE)
                originals.append((Path(saved["path"]), saved))
                provenance[role] = {
                    "official_metadata_checked": False,
                    "basis": "explicit_frozen_approval_and_exact_local_original_bytes",
                }
                require(
                    len(raw) == approved["artifact"]["bytes"]
                    and runtime.sha(raw) == approved["artifact"]["sha256"],
                    "local original artifact differs from approval",
                )
                owned.write(name, raw)
            else:
                provenance[role] = collect_provenance(lock, role, owned)
                destination = owned.destination(name)
                download(approved["artifact"], destination)
                raw, _ = source(destination, MAX_ARCHIVE)
                owned.register(name, raw)
            raw_artifacts[role] = raw
        report["phase"] = "complete_original_archives"
        selected = {item["source"]: item for item in lock["selected_private_members"]}
        inventory, captured = scan_archive(
            raw_artifacts[ROLES[0]], lock["artifacts"][ROLES[0]], selected
        )
        private = {selected[name]["target"]: raw for name, raw in captured.items()}
        cross_bind(lock, private)
        runtime_selected = {item["path"]: item for item in lock["runtime_members"]}
        runtime_inventory, _ = scan_archive(
            raw_artifacts[ROLES[1]], lock["artifacts"][ROLES[1]], runtime_selected
        )
        report["phase"] = "selected_original_materials"
        owned.json("source-inventory/private-installation.json", inventory)
        owned.json("source-inventory/runtime-component.json", runtime_inventory)
        for name, raw in private.items():
            owned.write("inputs/" + name, raw)
        for path, saved in originals:
            same_source(path, saved, MAX_ARCHIVE)
        for path, saved in (
            (lock_path, lock_source),
            (_HELPER_PATH, helper_source),
            (Path(__file__), own_source),
        ):
            same_source(path, saved, MAX_METADATA)
        owned.verify()
        report.update(
            {
                "phase": "passive_materials_complete",
                "passed": True,
                "official_metadata_checked": not local,
                "provenance": provenance,
                "approved_artifacts": lock["artifacts"],
                "original_inputs": [*report["original_inputs"], *(saved for _, saved in originals)],
                "original_inputs_unchanged": True,
                "complete_members_checked": {
                    ROLES[0]: len(inventory),
                    ROLES[1]: len(runtime_inventory),
                },
                "every_original_member_crc_size_sha256_git_blob_checked": True,
                "prepared_materials": {
                    name: {key: value[key] for key in ("bytes", "sha256", "git_blob")}
                    for name, value in sorted(owned.files.items())
                },
                "runtime_source_lock_origin": lock["runtime_source_lock_origin"],
                "producer_raw_artifact_recovered": False,
                "expected_components": lock["expected_components"],
                "prepared_root": str(output),
                "raw_reuse_lock_preserved": True,
            }
        )
        owned.json("preparation-report.json", report)
        owned.verify()
        return report
    except Exception as error:
        report.update({"passed": False, "error": error_summary(error)})
        try:
            owned.json("preparation-failure.json", report)
        except Exception as save_error:
            error.add_note("failure receipt could not be written: " + error_summary(save_error))
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Prepare explicitly approved private carrier materials without executing them"
    )
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--private-artifact", type=Path)
    parser.add_argument("--runtime-artifact", type=Path)
    args = parser.parse_args(argv)
    try:
        report = prepare(
            args.lock,
            args.output,
            private_artifact=args.private_artifact,
            runtime_artifact=args.runtime_artifact,
        )
    except Exception as error:
        print(error_summary(error), file=sys.stderr)
        return 1
    print(runtime.json_bytes(report).decode(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
