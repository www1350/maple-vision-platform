"""Closed, byte-bound Windows dependency materials; no download or installation.

The manager-facing API uses only the standard library. One isolated, bounded
child interprets *text metadata* with packaging 24.2 from the exact official pip
25.0.1 wheel. It never imports any application/dependency wheel. Material
integrity is not a publisher signature or a native-runtime qualification.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import unicodedata
import zipfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from urllib.parse import unquote, urlsplit

from preview_common import verify_bundle

PIP_FILENAME = "pip-25.0.1-py3-none-any.whl"
PIP_BYTES = 1_841_526
PIP_SHA256 = "c46efd13b6aa8279f33f2864459c8ce587ea6a1a59ee20de055868d8f7688f7f"
MAX_WHEEL_BYTES = 64 * 1024 * 1024
MAX_SOURCE_BYTES = 256 * 1024 * 1024
MAX_EXPANDED_BYTES = 512 * 1024 * 1024
MAX_METADATA_BYTES = 2 * 1024 * 1024
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_WHEELS = 128
_REQUIREMENTS = (
    "requirements-player.txt",
    "requirements-runtime.txt",
    "requirements-workbench.txt",
)
_REQUIRED = {"numpy", "pillow", "fastapi", "uvicorn", "typing-extensions"}
_FORBIDDEN = {"pip", "setuptools", "wheel", "torch", "torchvision", "ultralytics", "onnxruntime"}
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9_.-]*)==([0-9][A-Za-z0-9.!+_-]*)\Z")
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
}


# This string is itself hashed into every manifest. The child starts with -I -S
# -B. Its private importer reads only packaging's Python source from the already
# hash-verified, in-memory official pip archive; neither host site-packages nor
# the prospective dependency wheels are added to sys.path.
_METADATA_WORKER = r"""
import hashlib, importlib.abc, importlib.util, io, json, pathlib, sys, zipfile

def fail(message):
    raise ValueError(message)

def main():
    path = pathlib.Path(sys.argv[1])
    with path.open("rb") as stream:
        raw = stream.read(1841527)
    if len(raw) != 1841526 or hashlib.sha256(raw).hexdigest() != (
        "c46efd13b6aa8279f33f2864459c8ce587ea6a1a59ee20de055868d8f7688f7f"
    ):
        fail("official parser wheel bytes differ")
    archive = zipfile.ZipFile(io.BytesIO(raw))
    class FixedPackaging(importlib.abc.MetaPathFinder, importlib.abc.Loader):
        def find_spec(self, fullname, path=None, target=None):
            if fullname != "_maple_packaging" and not fullname.startswith("_maple_packaging."):
                return None
            relative = fullname.removeprefix("_maple_packaging").replace(".", "/")
            stem = "pip/_vendor/packaging" + relative
            package = stem + "/__init__.py"
            filename = package if package in archive.namelist() else stem + ".py"
            if filename not in archive.namelist():
                return None
            spec = importlib.util.spec_from_loader(fullname, self,
                                                   is_package=filename == package)
            spec.loader_state = filename
            return spec
        def create_module(self, spec):
            return None
        def exec_module(self, module):
            filename = module.__spec__.loader_state
            module.__file__ = "<verified-pip-25.0.1>/" + filename
            exec(compile(archive.read(filename), module.__file__, "exec"), module.__dict__)
    sys.meta_path.insert(0, FixedPackaging())
    from _maple_packaging import __version__
    from _maple_packaging._parser import Variable
    from _maple_packaging.requirements import Requirement
    from _maple_packaging.specifiers import SpecifierSet
    from _maple_packaging.tags import compatible_tags, cpython_tags, parse_tag
    from _maple_packaging.utils import canonicalize_name, parse_wheel_filename
    from _maple_packaging.version import Version
    if __version__ != "24.2":
        fail("vendored packaging version differs")
    request_raw = sys.stdin.buffer.read(8 * 1024 * 1024 + 1)
    if len(request_raw) > 8 * 1024 * 1024:
        fail("metadata batch exceeds its byte budget")
    request = json.loads(request_raw)
    environment = request["target"]["marker_environment"]
    full_version = Version(environment["python_full_version"])
    supported = set(cpython_tags((3, 12), abis=["cp312"], platforms=["win_amd64"]))
    supported.update(compatible_tags((3, 12), interpreter="cp312", platforms=["win_amd64"]))
    allowed_variables = set(environment) | {"extra"}

    def marker_variables(tree):
        if isinstance(tree, Variable):
            return {tree.value}
        if isinstance(tree, (tuple, list)):
            found = set()
            for item in tree:
                found.update(marker_variables(item))
            return found
        return set()

    nodes = {}
    descriptions = []
    parsed_requirements = {}
    for item in [request["application"], *request["wheels"]]:
        name = canonicalize_name(item["name"], validate=True)
        version = Version(item["version"])
        if str(version) != item["version"]:
            fail("noncanonical metadata version: " + item["filename"])
        wheel_name, wheel_version, build, tags = parse_wheel_filename(item["filename"])
        if name != wheel_name or str(wheel_version) != str(version):
            fail("wheel filename and METADATA identity differ: " + item["filename"])
        info_name, info_version = item["dist_info"].removesuffix(".dist-info").rsplit("-", 1)
        if (canonicalize_name(info_name, validate=True) != name
                or str(Version(info_version)) != str(version)):
            fail("dist-info and METADATA identity differ: " + item["filename"])
        declared_tags = set()
        for tag in item["tags"]:
            declared_tags.update(parse_tag(tag))
        if declared_tags != tags:
            fail("WHEEL and filename tags differ: " + item["filename"])
        if not tags & supported:
            fail("wheel is incompatible with Windows CPython 3.12 amd64: " + item["filename"])
        if item["purelib"] and any(tag.abi != "none" or tag.platform != "any" for tag in tags):
            fail("purelib wheel declares native tags: " + item["filename"])
        if item["requires_python"]:
            specifiers = SpecifierSet(item["requires_python"])
            if any(spec.operator == "===" for spec in specifiers):
                fail("arbitrary-equality Requires-Python is unsupported")
            if not specifiers.contains(full_version, prereleases=True):
                fail("Requires-Python excludes the declared target: " + item["filename"])
        extras = set()
        for extra in item["provides_extra"]:
            normalized = canonicalize_name(extra, validate=True)
            if normalized != extra or normalized in extras:
                fail("noncanonical or duplicate Provides-Extra: " + item["filename"])
            extras.add(normalized)
        if name in nodes:
            fail("duplicate normalized package identity: " + name)
        requirements = []
        for text in item["requires_dist"]:
            requirement = Requirement(text)
            if requirement.url is not None:
                fail("URL dependencies are forbidden: " + name)
            if any(spec.operator == "===" for spec in requirement.specifier):
                fail("arbitrary-equality dependency is unsupported: " + name)
            if requirement.marker:
                unknown = marker_variables(requirement.marker._markers) - allowed_variables
                if unknown:
                    fail("unsupported target marker variables: " + ",".join(sorted(unknown)))
            requirements.append(requirement)
        nodes[name] = (version, extras, item)
        parsed_requirements[name] = requirements
        descriptions.append({"filename": item["filename"], "name": name, "version": str(version),
                             "compatible_tags": sorted(str(tag) for tag in tags & supported)})
    application_name = canonicalize_name(request["application"]["name"], validate=True)
    if "workbench" not in nodes[application_name][1]:
        fail("application wheel does not declare its workbench extra")
    selected = {application_name: {"workbench"}}
    for name, version in request["pins"].items():
        if name == application_name or name not in nodes:
            fail("pinned dependency wheel is missing: " + name)
        if str(Version(version)) != version or nodes[name][2]["version"] != version:
            fail("exact pinned and wheel versions differ: " + name)
        selected[name] = set()
    pending = list(selected)
    while pending:
        parent = pending.pop()
        contexts = {""} | selected[parent]
        for requirement in parsed_requirements[parent]:
            if requirement.marker and not any(
                requirement.marker.evaluate({**environment, "extra": extra}) for extra in contexts
            ):
                continue
            name = canonicalize_name(requirement.name, validate=True)
            if name == application_name:
                fail("dependency cannot depend on the application wheel")
            if name not in nodes:
                fail("active transitive dependency wheel is missing: " + parent + " -> " + name)
            if not requirement.specifier.contains(nodes[name][0], prereleases=True):
                fail("dependency version conflict: " + parent + " -> " + str(requirement))
            extras = {canonicalize_name(extra, validate=True) for extra in requirement.extras}
            if not extras <= nodes[name][1]:
                fail("requested dependency extra is not declared: " + parent + " -> " + name)
            if name not in selected:
                selected[name] = extras
                pending.append(name)
            elif not extras <= selected[name]:
                selected[name].update(extras)
                pending.append(name)
    if set(nodes) != set(selected):
        unreachable = ",".join(sorted(set(nodes) - set(selected)))
        fail("wheelhouse has unreachable extra packages: " + unreachable)
    edges = []
    for parent in sorted(nodes):
        for requirement in parsed_requirements[parent]:
            contexts = [extra for extra in sorted({""} | selected[parent]) if (
                not requirement.marker
                or requirement.marker.evaluate({**environment, "extra": extra})
            )]
            edges.append({"from": parent, "requirement": str(requirement), "active": bool(contexts),
                          "active_extra_contexts": contexts})
    packages = [{"name": name, "version": nodes[name][2]["version"],
                 "requested_extras": sorted(selected[name])}
                for name in sorted(nodes) if name != application_name]
    return {"schema_version": 1, "passed": True, "packaging_version": __version__,
            "descriptions": sorted(descriptions, key=lambda value: value["filename"]),
            "closure": {"application_extra": "workbench", "roots": request["pins"],
                        "packages": packages, "edges": edges}}

try:
    value = main()
except Exception as error:
    print(json.dumps({"schema_version": 1, "passed": False,
                      "error": type(error).__name__ + ": " + str(error)[:4096]}, sort_keys=True))
    raise SystemExit(2)
print(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")))
"""


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json(raw: bytes) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def invalid(value):
        raise ValueError("nonfinite JSON value: " + value)

    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("JSON exceeds its byte budget")
    value = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def _path_name(name: str) -> str:
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        raise ValueError("material paths must be portable relative paths")
    path = PurePosixPath(name)
    if (
        path.is_absolute()
        or str(path) != name
        or unicodedata.normalize("NFC", name) != name
        or any(
            part in {".", ".."}
            or part.endswith((".", " "))
            or part.split(".", 1)[0].upper() in _RESERVED
            or any(ord(char) < 32 or char in '<>"|?*' for char in part)
            for part in path.parts
        )
    ):
        raise ValueError("material paths must be portable relative paths")
    return name


def absolute_path(path: Path) -> Path:
    """Retain lexical spelling and reject parent traversal before any I/O."""
    path = Path(path).absolute()
    if ".." in path.parts:
        raise ValueError("material paths must not contain parent traversal")
    return path


def _no_links(path: Path) -> None:
    path = absolute_path(path)
    for item in reversed((path, *path.parents)):
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("materials must not traverse links or reparse points")
        if item != path and not stat.S_ISDIR(info.st_mode):
            raise ValueError("material parent is not a directory")


def _file_identity(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
    )


def _same_file_across_apis(path: Path, left: os.stat_result, right: os.stat_result) -> bool:
    # Windows path-stat can expose birthtime as ctime while descriptor-stat
    # exposes metadata ChangeTime. Compare only common identity fields here.
    path_identity = _file_identity(left)
    if (
        os.name == "nt"
        and path.name.lower().endswith((".exe", ".bat", ".cmd", ".com"))
        and stat.S_ISREG(left.st_mode)
        and stat.S_ISREG(right.st_mode)
        and left.st_mode & 0o111 == 0o111
        and right.st_mode & 0o111 == 0
    ):
        # CPython update_st_mode_from_path adds exactly these executable
        # bits; fstat's attributes_to_mode does not. Only normalize this
        # proved path-only addition. _stamp retains the full original mode.
        path_identity = (*path_identity[:2], left.st_mode & ~0o111, *path_identity[3:])
    return path_identity == _file_identity(right) and all(
        not hasattr(left, field)
        or not hasattr(right, field)
        or getattr(left, field) == getattr(right, field)
        for field in ("st_birthtime_ns", "st_birthtime")
    )


def _stamp(info: os.stat_result) -> tuple[int | float | None, ...]:
    """Strict before/after fingerprint from the same stat API."""
    return (
        *_file_identity(info),
        info.st_ctime_ns,
        getattr(info, "st_birthtime_ns", None),
        getattr(info, "st_birthtime", None),
    )


def _read(path: Path, limit: int) -> bytes:
    path = absolute_path(path)
    _no_links(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > limit:
        raise ValueError("expected a bounded, singly owned regular material file")
    with path.open("rb") as stream:
        held_before = os.fstat(stream.fileno())
        if not _same_file_across_apis(path, before, held_before):
            raise ValueError("material file identity changed before reading")
        # The policy ceiling is not a buffer size for every small runtime file.
        # One extra byte still detects growth beyond the checked file size.
        raw = stream.read(before.st_size + 1)
        if _stamp(os.fstat(stream.fileno())) != _stamp(held_before):
            raise ValueError("material file changed while reading")
    _no_links(path)
    if len(raw) != before.st_size or _stamp(path.lstat()) != _stamp(before):
        raise ValueError("material path or bytes changed while reading")
    return raw


def _record(path: str, raw: bytes) -> dict:
    return {"path": path, "bytes": len(raw), "sha256": _sha(raw)}


def _tree_files(root: Path, *, directories: set[str]) -> set[str]:
    root = absolute_path(root)
    _no_links(root)
    if not root.is_dir():
        raise ValueError("material root must be a directory")
    result = set()
    aliases = set()
    pending = [root]
    count = 0
    while pending:
        parent = pending.pop()
        _no_links(parent)
        for child in parent.iterdir():
            count += 1
            if count > MAX_WHEELS + 12:
                raise ValueError("material inventory exceeds its entry budget")
            _no_links(child)
            name = _path_name(child.relative_to(root).as_posix())
            if name.casefold() in aliases:
                raise ValueError("case-alias material paths are forbidden")
            aliases.add(name.casefold())
            info = child.lstat()
            if stat.S_ISDIR(info.st_mode):
                if name not in directories:
                    raise ValueError("unregistered material directory")
                pending.append(child)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                result.add(name)
            else:
                raise ValueError("material tree contains a nonregular file")
    return result


@dataclass(frozen=True)
class WindowsCP312Target:
    """A requested analysis target; it is not evidence of a running runtime."""

    python_full_version: str

    def __post_init__(self) -> None:
        if not isinstance(self.python_full_version, str) or not re.fullmatch(
            r"3\.12\.(?:0|[1-9][0-9]*)", self.python_full_version
        ):
            raise ValueError("target must name an exact final CPython 3.12 patch version")

    def as_dict(self) -> dict:
        return {
            "implementation": "cpython",
            "python_full_version": self.python_full_version,
            "python_tag": "cp312",
            "abi": "cp312",
            "platform": "win_amd64",
            "marker_environment": {
                "implementation_name": "cpython",
                "implementation_version": self.python_full_version,
                "python_full_version": self.python_full_version,
                "python_version": "3.12",
                "os_name": "nt",
                "sys_platform": "win32",
                "platform_system": "Windows",
                "platform_machine": "AMD64",
                "platform_python_implementation": "CPython",
            },
        }


def _headers(raw: bytes, label: str):
    if len(raw) > MAX_METADATA_BYTES:
        raise ValueError(label + " metadata exceeds its byte budget")
    raw.decode("utf-8", errors="strict")
    value = BytesParser(policy=policy.default).parsebytes(raw)
    if value.defects:
        raise ValueError(label + " contains invalid metadata headers")
    return value


def _single(headers, name: str, *, required: bool = True) -> str | None:
    values = headers.get_all(name, [])
    if len(values) != 1:
        if not required and not values:
            return None
        raise ValueError("missing or duplicate wheel header: " + name)
    value = str(values[0])
    if not value or "\n" in value or "\r" in value or len(value) > 8192:
        raise ValueError("invalid wheel header: " + name)
    return value


def _import_claims(headers, field: str) -> list[dict] | None:
    values = [str(value) for value in headers.get_all(field, [])]
    if not values:
        return None  # Missing metadata conveys no knowledge of provided import names.
    if len(values) > 512:
        raise ValueError("too many declared import names: " + field)
    if field == "Import-Name" and values == [""]:
        return []  # An explicitly empty field declares no import names.
    result, seen = [], set()
    for value in values:
        if len(value) > 8192 or "\n" in value or "\r" in value:
            raise ValueError("invalid declared import name: " + field)
        parts = value.split(";")
        name = parts[0].strip()
        if (
            not name
            or not all(part.isidentifier() for part in name.split("."))
            or len(parts) > 2
            or (len(parts) == 2 and parts[1].strip() != "private")
        ):
            raise ValueError("invalid declared import name: " + field)
        if name in seen:
            raise ValueError("repeated declared import name: " + field + ": " + name)
        seen.add(name)
        result.append({"name": name, "private": len(parts) == 2})
    return result


def _import_metadata(headers, metadata_version: str) -> dict:
    if metadata_version != "2.5":
        if any(headers.get_all(field, []) for field in ("Import-Name", "Import-Namespace")):
            raise ValueError("import name fields require core metadata version 2.5")
        return {}  # Preserve the established 2.1--2.4 receipt shape.
    names = _import_claims(headers, "Import-Name")
    namespaces = _import_claims(headers, "Import-Namespace")
    if names == [] and namespaces:
        raise ValueError("empty Import-Name conflicts with declared import namespaces")
    if {item["name"] for item in names or []} & {item["name"] for item in namespaces or []}:
        raise ValueError("ambiguous name declared in both Import-Name and Import-Namespace")
    return {
        "core_metadata_version": metadata_version,
        "import_names": names,
        "import_namespaces": namespaces,
    }


def _check_import_claim_conflicts(projects: list[dict]) -> None:
    """Reject exact declared exclusive-name collisions in this one install set.

    Shared namespaces are permitted. Missing names and dotted parents are not
    inferred, and metadata assertions are not runtime importability evidence.
    """
    exclusive, shared = {}, {}
    for project in projects:
        owner = project["filename"]
        for item in project.get("import_names") or []:
            name = item["name"]
            others = exclusive.get(name, set()) | shared.get(name, set())
            if others - {owner}:
                raise ValueError("conflicting declared import name between wheels: " + name)
            exclusive.setdefault(name, set()).add(owner)
        for item in project.get("import_namespaces") or []:
            name = item["name"]
            if exclusive.get(name, set()) - {owner}:
                raise ValueError("conflicting declared import name between wheels: " + name)
            shared.setdefault(name, set()).add(owner)


def _wheel_metadata(
    raw: bytes, filename: str, *, maximum_expanded: int = MAX_EXPANDED_BYTES
) -> dict:
    _path_name(filename)
    if "/" in filename or not filename.endswith(".whl") or len(raw) > MAX_WHEEL_BYTES:
        raise ValueError("only bounded wheel archives are supported")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        if not 1 <= len(entries) <= 20_000:
            raise ValueError("wheel member count exceeds its budget")
        files = {}
        paths = {}
        component_spellings = {}
        expanded = 0
        for entry in entries:
            name = entry.filename[:-1] if entry.is_dir() else entry.filename
            _path_name(name)
            if name.casefold() in paths:
                raise ValueError("duplicate or case-alias wheel member")
            paths[name.casefold()] = entry.is_dir()
            for component in (PurePosixPath(name), *PurePosixPath(name).parents):
                spelling = str(component)
                alias = spelling.casefold()
                if alias in component_spellings and component_spellings[alias] != spelling:
                    raise ValueError("case-alias wheel directory components")
                component_spellings[alias] = spelling
            mode = entry.external_attr >> 16
            if (
                stat.S_ISLNK(mode)
                or stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}
                or (stat.S_ISDIR(mode) and not entry.is_dir())
                or (stat.S_ISREG(mode) and entry.is_dir())
                or entry.flag_bits & 1
                or entry.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
            ):
                raise ValueError("unsupported wheel member type or compression")
            if entry.is_dir():
                continue
            if name.lower().endswith((".pth", ".dist-info/record.jws", ".dist-info/record.p7s")):
                raise ValueError("executable path hooks or detached signatures are unsupported")
            expanded += entry.file_size
            if entry.file_size > MAX_WHEEL_BYTES or expanded > maximum_expanded:
                raise ValueError("expanded wheel exceeds its byte budget")
            files[name] = entry
        for name in paths:
            for parent in PurePosixPath(name).parents:
                if str(parent) in paths and paths[str(parent)] is False:
                    raise ValueError("wheel file conflicts with a directory")
        dist_infos = {
            part for name in files for part in name.split("/") if part.endswith(".dist-info")
        }
        if len(dist_infos) != 1:
            raise ValueError("wheel must contain one exact dist-info directory")
        dist_info = dist_infos.pop()
        metadata_name = dist_info + "/METADATA"
        wheel_name = dist_info + "/WHEEL"
        record_name = dist_info + "/RECORD"
        if not {metadata_name, wheel_name, record_name} <= files.keys():
            raise ValueError("wheel omits METADATA, WHEEL or RECORD")
        if files[record_name].file_size > MAX_JSON_BYTES:
            raise ValueError("wheel RECORD exceeds its byte budget")
        record_raw = archive.read(files[record_name])
        records = {}
        for row in csv.reader(io.StringIO(record_raw.decode("utf-8", errors="strict"))):
            if len(row) != 3 or row[0] in records:
                raise ValueError("invalid or duplicate wheel RECORD row")
            _path_name(row[0])
            records[row[0]] = row[1:]
        if set(records) != set(files) or records[record_name] != ["", ""]:
            raise ValueError("wheel RECORD does not cover the complete archive")
        saved = {}
        for name, entry in files.items():
            if name == record_name:
                continue
            digest_field, size_field = records[name]
            if "=" not in digest_field or size_field != str(entry.file_size):
                raise ValueError("wheel RECORD size or hash is missing")
            algorithm, expected = digest_field.split("=", 1)
            if algorithm not in {"sha256", "sha384", "sha512"}:
                raise ValueError("wheel RECORD requires a supported strong digest")
            digest = hashlib.new(algorithm)
            length = 0
            chunks = []
            with archive.open(entry) as stream:
                while chunk := stream.read(1024 * 1024):
                    length += len(chunk)
                    if length > entry.file_size:
                        raise ValueError("wheel member exceeds its declared length")
                    digest.update(chunk)
                    if name in {metadata_name, wheel_name}:
                        if length > MAX_METADATA_BYTES:
                            raise ValueError("wheel metadata exceeds its byte budget")
                        chunks.append(chunk)
            if (
                length != entry.file_size
                or base64.urlsafe_b64encode(digest.digest()).rstrip(b"=").decode() != expected
            ):
                raise ValueError("wheel RECORD digest differs from actual member bytes")
            if name in {metadata_name, wheel_name}:
                saved[name] = b"".join(chunks)
        metadata = _headers(saved[metadata_name], "METADATA")
        wheel = _headers(saved[wheel_name], "WHEEL")
        name, version = _single(metadata, "Name"), _single(metadata, "Version")
        metadata_version = _single(metadata, "Metadata-Version")
        if metadata_version not in {"2.1", "2.2", "2.3", "2.4", "2.5"}:
            raise ValueError(
                f"unsupported core metadata version {metadata_version} for {name}=={version}"
            )
        import_metadata = _import_metadata(metadata, metadata_version)
        if _single(wheel, "Wheel-Version") != "1.0":
            raise ValueError("unsupported wheel format version")
        purelib = _single(wheel, "Root-Is-Purelib")
        if purelib not in {"true", "false"}:
            raise ValueError("invalid Root-Is-Purelib")
        requires_dist = [str(value) for value in metadata.get_all("Requires-Dist", [])]
        provides_extra = [str(value) for value in metadata.get_all("Provides-Extra", [])]
        tags = [str(value) for value in wheel.get_all("Tag", [])]
        for values in (requires_dist, provides_extra, tags):
            if (
                len(values) > 512
                or len(set(values)) != len(values)
                or any(
                    not value or len(value) > 8192 or "\n" in value or "\r" in value
                    for value in values
                )
            ):
                raise ValueError("invalid or repeated wheel metadata values")
        if not tags:
            raise ValueError("wheel has no compatibility tags")
        return {
            "filename": filename,
            "name": name,
            "version": version,
            "dist_info": dist_info,
            "requires_python": _single(metadata, "Requires-Python", required=False),
            "requires_dist": requires_dist,
            "provides_extra": provides_extra,
            "tags": tags,
            "purelib": purelib == "true",
            "metadata_sha256": _sha(saved[metadata_name]),
            "wheel_metadata_sha256": _sha(saved[wheel_name]),
            "record_sha256": _sha(record_raw),
            "member_count": len(files),
            "expanded_bytes": expanded,
            **import_metadata,
        }


def _pins(files: dict[str, bytes]) -> dict[str, str]:
    pins = {}
    visited = set()
    visiting = set()

    def visit(name):
        if name in visiting:
            raise ValueError("requirements include cycle")
        if name in visited:
            return
        visiting.add(name)
        for line in files[name].decode("utf-8", errors="strict").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("-r "):
                child = line[3:].strip()
                if child not in files:
                    raise ValueError("unapproved requirements include")
                visit(child)
                continue
            match = _PIN.fullmatch(line)
            if match is None:
                raise ValueError("bundle requirements must be exact package==version pins")
            package = re.sub(r"[-_.]+", "-", match[1]).lower()
            if package in pins and pins[package] != match[2]:
                raise ValueError("bundle dependency pins conflict")
            pins[package] = match[2]
        visiting.remove(name)
        visited.add(name)

    visit("requirements-player.txt")
    if visited != set(files) or not _REQUIRED <= pins.keys():
        raise ValueError("bundle omits required player dependency files or packages")
    if _FORBIDDEN & pins.keys():
        raise ValueError("installer, model and training packages are not player dependencies")
    return dict(sorted(pins.items()))


def _bundle_review(bundle: Path) -> tuple[dict, dict, dict]:
    bundle = absolute_path(bundle)
    raw_manifest = _read(bundle / "manifest.json", MAX_JSON_BYTES)
    manifest = verify_bundle(bundle)
    files = {name: _read(bundle / name, MAX_METADATA_BYTES) for name in _REQUIREMENTS}
    wheel_name = manifest["package"]["wheel"]
    raw_wheel = _read(bundle / _path_name(wheel_name), MAX_WHEEL_BYTES)
    if _sha(raw_wheel) != manifest["package"]["wheel_sha256"]:
        raise ValueError("application wheel changed during dependency review")
    binding = {
        "manifest": _record("manifest.json", raw_manifest),
        "package": manifest["package"],
        "source_checkout": manifest["source_checkout"],
        "requirements": [_record(name, files[name]) for name in _REQUIREMENTS],
        "application_wheel": _record(wheel_name, raw_wheel),
    }
    application = _wheel_metadata(raw_wheel, Path(wheel_name).name)
    if (
        re.sub(r"[-_.]+", "-", application["name"]).lower() != "maple-vision-platform"
        or application["version"] != manifest["package"]["version"]
        or _read(bundle / "manifest.json", MAX_JSON_BYTES) != raw_manifest
    ):
        raise ValueError("application metadata differs from the bound bundle")
    return binding, _pins(files), application


def _material_records(raw: bytes) -> list[dict]:
    lock = _json(raw)
    if (
        set(lock) != {"schema_version", "kind", "wheels"}
        or type(lock["schema_version"]) is not int
        or lock["schema_version"] != 1
        or lock["kind"] != "maple_player_wheel_inputs"
        or not isinstance(lock["wheels"], list)
        or not 1 <= len(lock["wheels"]) <= MAX_WHEELS
    ):
        raise ValueError("unsupported dependency input lock")
    names = set()
    total = 0
    for item in lock["wheels"]:
        if not isinstance(item, dict) or set(item) != {"filename", "bytes", "sha256", "source_url"}:
            raise ValueError("invalid dependency input record")
        name = _path_name(item["filename"])
        if "/" in name or not name.endswith(".whl") or name.casefold() in names:
            raise ValueError("input wheel names must be unique plain wheel filenames")
        names.add(name.casefold())
        if (
            type(item["bytes"]) is not int
            or not 0 < item["bytes"] <= MAX_WHEEL_BYTES
            or not isinstance(item["sha256"], str)
            or _SHA.fullmatch(item["sha256"]) is None
            or not isinstance(item["source_url"], str)
        ):
            raise ValueError("invalid input wheel size, digest or source")
        source = urlsplit(item["source_url"])
        if (
            source.scheme != "https"
            or source.netloc != "files.pythonhosted.org"
            or source.query
            or source.fragment
            or not source.path.startswith("/packages/")
            or unquote(source.path.rsplit("/", 1)[-1]) != name
            or ".." in unquote(source.path).split("/")
        ):
            raise ValueError("dependency source must name its exact official PyPI file URL")
        total += item["bytes"]
    if total > MAX_SOURCE_BYTES:
        raise ValueError("input wheel bytes exceed their budget")
    return sorted(lock["wheels"], key=lambda value: value["filename"])


def _parser_batch(pip_wheel: Path, request: dict) -> dict:
    raw = _read(pip_wheel, PIP_BYTES)
    if len(raw) != PIP_BYTES or _sha(raw) != PIP_SHA256:
        raise ValueError("official pip parser wheel bytes differ; same version is insufficient")
    encoded = _canonical(request)
    if len(encoded) > MAX_JSON_BYTES:
        raise ValueError("metadata batch exceeds its byte budget")
    environment = offline_environment()
    command = [
        sys.executable,
        "-I",
        "-S",
        "-B",
        "-X",
        "utf8",
        "-c",
        _METADATA_WORKER,
        str(pip_wheel),
    ]
    result = subprocess.run(
        command,
        input=encoded,
        capture_output=True,
        env=environment,
        timeout=30,
        check=False,
    )
    if len(result.stdout) > MAX_JSON_BYTES or len(result.stderr) > 64 * 1024:
        raise ValueError("metadata parser output exceeds its budget")
    if result.stderr:
        raise ValueError("isolated metadata parser wrote unexpected stderr")
    report = _json(result.stdout)
    if result.returncode != 0 or report.get("passed") is not True:
        raise ValueError("metadata closure rejected: " + str(report.get("error", "unknown error")))
    if (
        set(report) != {"schema_version", "passed", "packaging_version", "descriptions", "closure"}
        or type(report["schema_version"]) is not int
        or report["schema_version"] != 1
        or report["packaging_version"] != "24.2"
        or _read(pip_wheel, PIP_BYTES) != raw
    ):
        raise ValueError("isolated parser identity or input changed")
    return report


def offline_environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Ignore inherited pip options and every pip configuration file.

    pip 25.0.1 --isolated still reads global/site config. Its explicit devnull
    configuration path disables those files too. Keep OS variables for Windows
    loader operation, but remove Python/Tcl injection and the venv redirector.
    """
    source = os.environ if environ is None else environ
    dropped = {"TCL_LIBRARY", "TK_LIBRARY", "__PYVENV_LAUNCHER__", "VIRTUAL_ENV"}
    result = {
        key: value
        for key, value in source.items()
        if not key.upper().startswith(("PIP_", "PYTHON")) and key.upper() not in dropped
    }
    result["PIP_CONFIG_FILE"] = os.devnull
    result["PYTHONNOUSERSITE"] = "1"
    result["PYTHONDONTWRITEBYTECODE"] = "1"
    result["PYTHONUTF8"] = "1"
    result["ORT_DISABLE_TELEMETRY"] = "1"
    return result


def _analyse(root: Path, *, bundle: Path, target: WindowsCP312Target) -> tuple[dict, bytes]:
    raw_lock = _read(root / "materials-lock.json", MAX_JSON_BYTES)
    materials = _material_records(raw_lock)
    expected = {
        "wheelhouse.json",
        "materials-lock.json",
        "requirements-lock.txt",
        "parser/" + PIP_FILENAME,
        *("wheels/" + item["filename"] for item in materials),
    }
    # During creation the two derived outputs do not exist yet; verification
    # checks their presence separately, so no existing output can be ignored.
    actual = _tree_files(root, directories={"parser", "wheels"})
    if actual - expected or not (expected - {"wheelhouse.json", "requirements-lock.txt"}) <= actual:
        raise ValueError("wheelhouse has extra or missing material files")
    binding, pins, application = _bundle_review(bundle)
    wheels = []
    records = []
    total = 0
    expanded = application["expanded_bytes"]
    for item in materials:
        name = "wheels/" + item["filename"]
        raw = _read(root / name, MAX_WHEEL_BYTES)
        if len(raw) != item["bytes"] or _sha(raw) != item["sha256"]:
            raise ValueError("wheel bytes differ from the locked input: " + item["filename"])
        total += len(raw)
        if total > MAX_SOURCE_BYTES:
            raise ValueError("wheelhouse exceeds its material byte budget")
        metadata = _wheel_metadata(
            raw, item["filename"], maximum_expanded=MAX_EXPANDED_BYTES - expanded
        )
        expanded += metadata["expanded_bytes"]
        if re.sub(r"[-_.]+", "-", metadata["name"]).lower() in _FORBIDDEN:
            raise ValueError("installer, model and training packages are forbidden")
        records.append(
            {**_record(name, raw), "source_url": item["source_url"], "metadata": metadata}
        )
        wheels.append(metadata)
    _check_import_claim_conflicts([application, *wheels])
    report = _parser_batch(
        root / "parser" / PIP_FILENAME,
        {"target": target.as_dict(), "pins": pins, "application": application, "wheels": wheels},
    )
    # The isolated parser is a real scheduling boundary. Recheck every captured
    # byte identity and the directory inventory before returning a verified
    # object; a file added or replaced while it ran must not slip through.
    if _tree_files(root, directories={"parser", "wheels"}) != actual:
        raise ValueError("dependency material inventory changed during metadata parsing")
    for record in records:
        checked = _read(root / record["path"], MAX_WHEEL_BYTES)
        if len(checked) != record["bytes"] or _sha(checked) != record["sha256"]:
            raise ValueError("dependency wheel changed during metadata parsing")
    checked_binding, checked_pins, checked_application = _bundle_review(bundle)
    if _canonical([checked_binding, checked_pins, checked_application]) != _canonical(
        [binding, pins, application]
    ):
        raise ValueError("application bundle changed during metadata parsing")
    descriptions = {item["filename"]: item for item in report["descriptions"]}
    normalized = {}
    for record in records:
        description = descriptions[Path(record["path"]).name]
        record["identity"] = description
        normalized[description["name"]] = record
    requirements = "".join(
        f"{package['name']}=={package['version']} "
        f"--hash=sha256:{normalized[package['name']]['sha256']}\n"
        for package in report["closure"]["packages"]
    ).encode("ascii")
    manifest = {
        "schema_version": 1,
        "kind": "maple_player_offline_wheelhouse",
        "scope": "locked_dependency_materials_only",
        "target": target.as_dict(),
        "bundle": binding,
        "application_metadata": application,
        "parser": {
            "path": "parser/" + PIP_FILENAME,
            "bytes": PIP_BYTES,
            "sha256": PIP_SHA256,
            "pip_version": "25.0.1",
            "packaging_version": "24.2",
            "adapter_sha256": _sha(_METADATA_WORKER.encode("utf-8")),
            "executes_dependency_code": False,
        },
        "input_lock": _record("materials-lock.json", raw_lock),
        "requirements_lock": _record("requirements-lock.txt", requirements),
        "wheels": records,
        "closure": report["closure"],
        "native_runtime_verified": False,
        "clean_machine_verified": False,
        "ready_for_user_acceptance": False,
    }
    if _read(root / "materials-lock.json", MAX_JSON_BYTES) != raw_lock:
        raise ValueError("dependency input lock changed during review")
    return manifest, requirements


def _fresh_directory(path: Path) -> Path:
    path = absolute_path(path)
    _no_links(path.parent)
    path.mkdir()
    _no_links(path)
    return path


def _write_new(path: Path, raw: bytes) -> None:
    _no_links(path.parent)
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    if _read(path, max(len(raw), 1)) != raw:
        raise ValueError("new material did not read back exactly")


def build_dependency_source(
    *,
    bundle: Path,
    wheels: Path,
    input_lock: Path,
    pip_wheel: Path,
    output: Path,
    target: WindowsCP312Target,
) -> VerifiedDependencySource:
    """Consume already locked local files; preserve a partial output on failure.

    No indexes are queried, no candidate is selected automatically, and no code
    from an application/dependency wheel is executed. The input lock's URLs are
    provenance claims to be backed by the separate material-acquisition step.
    """
    raw_lock = _read(input_lock, MAX_JSON_BYTES)
    materials = _material_records(raw_lock)
    if _tree_files(wheels, directories=set()) != {item["filename"] for item in materials}:
        raise ValueError("input directory differs from the complete locked wheel list")
    parser_raw = _read(pip_wheel, PIP_BYTES)
    if len(parser_raw) != PIP_BYTES or _sha(parser_raw) != PIP_SHA256:
        raise ValueError("official pip parser wheel bytes differ")
    _bundle_review(bundle)
    absolute_output = absolute_path(output)
    for source in (bundle, wheels, input_lock, pip_wheel):
        absolute_source = absolute_path(source)
        if absolute_output.is_relative_to(absolute_source) or absolute_source.is_relative_to(
            absolute_output
        ):
            raise ValueError("wheelhouse output must be separate from every original source")
    output = _fresh_directory(output)
    (output / "wheels").mkdir()
    (output / "parser").mkdir()
    _write_new(output / "materials-lock.json", raw_lock)
    _write_new(output / "parser" / PIP_FILENAME, parser_raw)
    for item in materials:
        raw = _read(wheels / item["filename"], MAX_WHEEL_BYTES)
        if len(raw) != item["bytes"] or _sha(raw) != item["sha256"]:
            raise ValueError("locked source wheel changed: " + item["filename"])
        _write_new(output / "wheels" / item["filename"], raw)
    manifest, requirements = _analyse(output, bundle=bundle, target=target)
    _write_new(output / "requirements-lock.txt", requirements)
    raw_manifest = _canonical(manifest) + b"\n"
    _write_new(output / "wheelhouse.json", raw_manifest)
    return verify_dependency_source(
        output, bundle=bundle, target=target, expected_manifest_sha256=_sha(raw_manifest)
    )


@dataclass(frozen=True)
class VerifiedDependencySource:
    """Detached byte identities; callers must use installation() to recheck."""

    root: Path
    target: WindowsCP312Target
    manifest_sha256: str
    _manifest_bytes: bytes

    @property
    def summary(self) -> dict:
        manifest = _json(self._manifest_bytes)
        return {
            "schema_version": 1,
            "manifest_sha256": self.manifest_sha256,
            "target": manifest["target"],
            "bundle": manifest["bundle"],
            "wheel_count": len(manifest["wheels"]),
            "wheel_bytes": sum(item["bytes"] for item in manifest["wheels"]),
            "parser": manifest["parser"],
            "requires_network": False,
            "native_runtime_verified": False,
            "ready_for_user_acceptance": False,
        }

    def revalidate(self, *, bundle: Path) -> VerifiedDependencySource:
        return verify_dependency_source(
            self.root,
            bundle=bundle,
            target=self.target,
            expected_manifest_sha256=self.manifest_sha256,
        )

    @contextmanager
    def installation(
        self,
        *,
        bundle: Path,
        python: Path,
        staging: Path,
        environ: Mapping[str, str] | None = None,
    ) -> Iterator[OfflinePipInvocation]:
        """Prepare immutable-input facts, not an installation-success receipt.

        Run dependency installation, the exact application-wheel installation
        and dependency checks inside this context. Defer probing, snapshots and
        activation until it exits successfully. Any failed stage remains for
        inspection. Python ownership/runtime qualification remains the caller's
        existing strict responsibility.
        """
        verified = self.revalidate(bundle=bundle)
        python = absolute_path(python)
        _no_links(python)
        info = python.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("pip interpreter must be a regular owned environment copy")
        staging = absolute_path(staging)
        for source in (absolute_path(self.root), absolute_path(bundle), python):
            if (
                staging == source
                or staging.is_relative_to(source)
                or source.is_relative_to(staging)
            ):
                raise ValueError("dependency staging must be separate from source and application")
        staging = _fresh_directory(staging)
        phase = "copying_verified_materials"
        try:
            (staging / "wheels").mkdir()
            manifest = _json(verified._manifest_bytes)
            staged = []
            for item in [manifest["requirements_lock"], *manifest["wheels"]]:
                raw = _read(self.root / item["path"], MAX_WHEEL_BYTES)
                if len(raw) != item["bytes"] or _sha(raw) != item["sha256"]:
                    raise ValueError("dependency source changed during staging")
                _write_new(staging / item["path"], raw)
                staged.append(_record(item["path"], raw))
            invocation = OfflinePipInvocation(
                args=(
                    str(python),
                    "-I",
                    "-B",
                    "-X",
                    "utf8",
                    "-m",
                    "pip",
                    "--isolated",
                    "install",
                    "--no-input",
                    "--disable-pip-version-check",
                    "--no-cache-dir",
                    "--no-index",
                    "--find-links",
                    str(staging / "wheels"),
                    "--only-binary=:all:",
                    "--require-hashes",
                    "-r",
                    str(staging / "requirements-lock.txt"),
                ),
                environment=MappingProxyType(offline_environment(environ)),
                manifest_sha256=self.manifest_sha256,
                target=self.target,
            )
            preparation = {
                "schema_version": 1,
                "scope": "offline_dependency_input_preparation",
                "source_manifest_sha256": self.manifest_sha256,
                "target": self.target.as_dict(),
                "files": staged,
                "args": list(invocation.args),
                "pip_config_file": os.devnull,
                "installation_executed_by_this_layer": False,
                "runtime_identity_verified_by_this_layer": False,
            }
            preparation_raw = _canonical(preparation) + b"\n"
            _write_new(staging / "preparation.json", preparation_raw)
            checked_records = [*staged, _record("preparation.json", preparation_raw)]
            self.revalidate(bundle=bundle)
            _check_staged(staging, checked_records)
            phase = "caller_dependency_installation"
            yield invocation
            phase = "post_install_input_verification"
            _check_staged(staging, checked_records)
            self.revalidate(bundle=bundle)
            _write_new(
                staging / "input-verification.json",
                _canonical(
                    {
                        "schema_version": 1,
                        "inputs_unchanged": True,
                        "installation_success_claimed": False,
                        "source_manifest_sha256": self.manifest_sha256,
                    }
                )
                + b"\n",
            )
        except BaseException as error:
            # Preserve the original error; writing diagnostics must not hide it.
            try:
                _write_new(
                    staging / "failure.json",
                    _canonical(
                        {
                            "schema_version": 1,
                            "phase": phase,
                            "error": type(error).__name__ + ": " + str(error)[:4096],
                            "installation_success_claimed": False,
                        }
                    )
                    + b"\n",
                )
            except (OSError, ValueError):
                pass
            raise


@dataclass(frozen=True)
class OfflinePipInvocation:
    args: tuple[str, ...]
    environment: Mapping[str, str]
    manifest_sha256: str
    target: WindowsCP312Target


def _check_staged(root: Path, records: list[dict]) -> None:
    expected = {item["path"] for item in records}
    if _tree_files(root, directories={"wheels"}) != expected:
        raise ValueError("dependency installation staging has extra or missing files")
    for item in records:
        raw = _read(root / item["path"], MAX_WHEEL_BYTES)
        if len(raw) != item["bytes"] or _sha(raw) != item["sha256"]:
            raise ValueError("staged dependency inputs changed during installation")


def verify_dependency_source(
    root: Path,
    *,
    bundle: Path,
    target: WindowsCP312Target,
    expected_manifest_sha256: str,
) -> VerifiedDependencySource:
    if not isinstance(target, WindowsCP312Target):
        raise ValueError("dependency target must be explicit Windows CPython 3.12 metadata")
    if not isinstance(expected_manifest_sha256, str) or not _SHA.fullmatch(
        expected_manifest_sha256
    ):
        raise ValueError("expected wheelhouse manifest SHA-256 is required")
    root = absolute_path(root)
    raw_manifest = _read(root / "wheelhouse.json", MAX_JSON_BYTES)
    if _sha(raw_manifest) != expected_manifest_sha256:
        raise ValueError("wheelhouse manifest changed from the approved identity")
    manifest = _json(raw_manifest)
    calculated, requirements = _analyse(root, bundle=bundle, target=target)
    if _canonical(manifest) != _canonical(calculated):
        raise ValueError(
            "wheelhouse manifest differs from actual bundle, target or dependency closure"
        )
    if _read(root / "requirements-lock.txt", MAX_JSON_BYTES) != requirements:
        raise ValueError("offline requirement hashes differ from the actual complete closure")
    if _read(root / "wheelhouse.json", MAX_JSON_BYTES) != raw_manifest:
        raise ValueError("wheelhouse manifest changed during verification")
    return VerifiedDependencySource(root, target, expected_manifest_sha256, raw_manifest)
