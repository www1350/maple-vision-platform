"""Build a pinned private Windows CPython candidate and retain its actual evidence.

This engineering prerequisite is deliberately separate from application bundles
and final clean-machine installation qualification. Network use is confined to
fetching the eight locked official Git objects before compilation.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import traceback
import zipfile
from pathlib import Path, PurePosixPath

MAX_FILES = 60_000
MAX_BYTES = 6 * 1024**3
MAX_COMPILED_FILE_BYTES = 16 * 1024**2
MAX_COMPILED_EVIDENCE_BYTES = 512 * 1024**2
MAX_COMPILED_DIFF_BYTES = 64 * 1024
# Exact outputs from the locked PCbuild/regen.targets commands. Other generated
# paths are not implicitly eligible, and all generator inputs remain byte-exact.
GENERATED_SOURCE_EOL_PATHS = frozenset(
    {
        "Include/internal/pycore_ast.h",
        "Include/internal/pycore_ast_state.h",
        "Include/internal/pycore_intrinsics.h",
        "Include/internal/pycore_opcode.h",
        "Include/opcode.h",
        "Misc/externals.spdx.json",
        "Misc/sbom.spdx.json",
        "Programs/test_frozenmain.h",
        "Python/Python-ast.c",
        "Python/opcode_targets.h",
    }
)
SHA1 = re.compile(r"[0-9a-f]{40}\Z")
VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){2,3}\Z")
EXPECTED_DEPENDENCIES = {
    "bzip2-1.0.8": "python/cpython-source-deps",
    "sqlite-3.49.1.0": "python/cpython-source-deps",
    "xz-5.2.5": "python/cpython-source-deps",
    "zlib-1.3.1": "python/cpython-source-deps",
    "libffi-3.4.4": "python/cpython-bin-deps",
    "openssl-bin-3.0.16.2": "python/cpython-bin-deps",
    "tcltk-8.6.15.2": "python/cpython-bin-deps",
}
LAYOUT = [
    "--include-stable",
    "--include-pip",
    "--include-tcltk",
    "--include-venv",
    "--precompile",
]


def canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def write_new(path: Path, value: object) -> None:
    with path.open("xb") as stream:
        stream.write(canonical(value) + b"\n")


def normal_path(path: Path, *, directory: bool, allow_hardlinks: bool = False) -> None:
    for parent in (path, *path.parents):
        info = parent.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"Links/reparse points are not accepted: {parent}")
        if parent != path and not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Non-directory ancestor: {parent}")
    info = path.stat()
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Expected a directory: {path}")
    elif not stat.S_ISREG(info.st_mode) or (info.st_nlink != 1 and not allow_hardlinks):
        raise ValueError(f"Expected an independent regular file: {path}")


def file_record(path: Path, *, allow_hardlinks: bool = False) -> dict:
    normal_path(path, directory=False, allow_hardlinks=allow_hardlinks)
    before = path.stat()
    digest = hashlib.sha256()
    blob = hashlib.sha1(f"blob {before.st_size}\0".encode(), usedforsecurity=False)
    size = 0
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
        ):
            raise ValueError(f"File identity changed while opening: {path}")
        for raw in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(raw)
            blob.update(raw)
            size += len(raw)
        after_open = os.fstat(stream.fileno())
    after = path.stat()
    stamps = {
        (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns)
        for item in (before, opened, after_open, after)
    }
    if len(stamps) != 1 or size != before.st_size:
        raise ValueError(f"File changed while hashing: {path}")
    return {"size": size, "sha256": digest.hexdigest(), "git_blob": blob.hexdigest()}


def tree_inventory(root: Path, *, allow_hardlinks: bool = False) -> dict:
    normal_path(root, directory=True)
    files: dict[str, dict] = {}
    aliases: set[str] = set()
    total = 0
    for directory, children, names in os.walk(root, followlinks=False):
        children.sort()
        for name in children:
            normal_path(Path(directory) / name, directory=True)
        for name in sorted(names):
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            if relative.casefold() in aliases:
                raise ValueError("Case aliases in material inventory")
            aliases.add(relative.casefold())
            record = file_record(path, allow_hardlinks=allow_hardlinks)
            files[relative] = record
            total += record["size"]
            if len(files) > MAX_FILES or total > MAX_BYTES:
                raise ValueError("Material inventory exceeds its fixed budget")
    return {
        "files": files,
        "count": len(files),
        "bytes": total,
        "files_sha256": hashlib.sha256(canonical(files)).hexdigest(),
    }


def read_lock(path: Path) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate material-lock field")
            result[key] = value
        return result

    if path.stat().st_size > 128 * 1024:
        raise ValueError("Material lock exceeds its budget")
    lock = json.loads(path.read_bytes(), object_pairs_hook=unique)
    if (
        type(lock.get("schema_version")) is not int
        or lock["schema_version"] != 1
        or lock.get("scope") != "engineering_runtime_candidate_only"
        or lock.get("ready_for_user_acceptance") is not False
        or lock.get("layout") != LAYOUT
        or lock.get("source", {}).get("repository") != "python/cpython"
        or lock["source"].get("version") != "3.12.16"
    ):
        raise ValueError("Unexpected private-runtime candidate contract")
    dependencies = lock.get("externals")
    if not isinstance(dependencies, list) or len(dependencies) != len(EXPECTED_DEPENDENCIES):
        raise ValueError("The seven locked official dependencies are required")
    actual = {}
    for item in dependencies:
        name = item.get("directory")
        if name in actual:
            raise ValueError("Duplicate dependency directory")
        actual[name] = item.get("repository")
    if actual != EXPECTED_DEPENDENCIES:
        raise ValueError("Unexpected dependency origin or directory")
    for item in [lock["source"], *dependencies]:
        if not all(
            isinstance(item.get(key), str) and SHA1.fullmatch(item[key])
            for key in ("commit", "tree")
        ):
            raise ValueError("Every material needs an exact commit and tree")
    build = lock.get("build", {})
    if (
        build.get("platform") != "x64"
        or build.get("configuration") != "Release"
        or build.get("BuildForRelease") is not True
        or build.get("PlatformToolset") != "v143"
    ):
        raise ValueError("The private runtime must be a release-layout x64 build")
    return lock


def capture(arguments: list[str], *, cwd: Path | None = None, env=None) -> str:
    result = subprocess.run(
        arguments, cwd=cwd, env=env, capture_output=True, check=True, timeout=180
    )
    if len(result.stdout) > 16 * 1024 * 1024:
        raise ValueError("Command result exceeds its budget")
    return result.stdout.decode("utf-8-sig").strip()


class Commands:
    def __init__(self, output: Path, environment: dict[str, str]) -> None:
        self.output = output
        self.environment = environment
        self.events: list[dict] = []

    def run(self, label: str, arguments: list[str], *, cwd: Path, timeout: int = 180) -> None:
        log = self.output / f"{len(self.events):02d}-{label}.log"
        event = {"label": label, "arguments": arguments, "cwd": str(cwd), "log": log.name}
        self.events.append(event)
        write_new(self.output / f"{len(self.events):02d}-{label}-started.json", event)
        started = time.monotonic()
        with log.open("xb") as stream:
            try:
                completed = subprocess.run(
                    arguments,
                    cwd=cwd,
                    env=self.environment,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    timeout=timeout,
                    check=False,
                )
            except BaseException as exc:
                event.update(
                    error=f"{type(exc).__name__}: {exc}", seconds=time.monotonic() - started
                )
                raise
        event.update(returncode=completed.returncode, seconds=time.monotonic() - started)
        event["log_identity"] = file_record(log)
        write_new(self.output / f"{len(self.events):02d}-{label}-finished.json", event)
        if completed.returncode:
            tail = log.read_bytes()[-4000:].decode("utf-8", errors="replace")
            raise RuntimeError(f"{label} failed ({completed.returncode}); {log.name}\n{tail}")


def checkout(commands: Commands, git: str, item: dict, path: Path) -> dict:
    path.mkdir()
    commands.run("git-init", [git, "init", "-q", str(path)], cwd=path.parent)
    commands.run("git-lf", [git, "config", "core.autocrlf", "false"], cwd=path)
    commands.run("git-eol", [git, "config", "core.eol", "lf"], cwd=path)
    commands.run("git-longpaths", [git, "config", "core.longpaths", "true"], cwd=path)
    commands.run(
        "git-origin",
        [git, "remote", "add", "origin", f"https://github.com/{item['repository']}.git"],
        cwd=path,
    )
    commands.run(
        "git-fetch",
        [git, "fetch", "--depth=1", "--no-tags", "origin", item["commit"]],
        cwd=path,
        timeout=300,
    )
    commands.run("git-checkout", [git, "checkout", "--quiet", "--detach", "FETCH_HEAD"], cwd=path)
    identity = capture(
        [git, "rev-parse", "HEAD", "HEAD^{tree}"], cwd=path, env=commands.environment
    ).splitlines()
    if identity != [item["commit"], item["tree"]]:
        raise ValueError("Fetched source identity differs from the frozen material lock")
    return tracked_inventory(git, path, commands.environment)


def tracked_inventory(git: str, root: Path, environment: dict) -> dict:
    result = subprocess.run(
        [git, "ls-tree", "-r", "-z", "HEAD"],
        cwd=root,
        env=environment,
        check=True,
        capture_output=True,
        timeout=60,
    )
    files = {}
    total = 0
    for line in result.stdout.split(b"\0"):
        if not line:
            continue
        header, name_bytes = line.split(b"\t", 1)
        mode, kind, blob = header.decode().split()
        name = name_bytes.decode("utf-8")
        relative = PurePosixPath(name)
        if (
            mode not in {"100644", "100755"}
            or kind != "blob"
            or relative.is_absolute()
            or str(relative) != name
            or any(part in {".", ".."} for part in relative.parts)
        ):
            raise ValueError("The official material contains an unsupported Git entry")
        # Upstream's build copies several verified external DLLs with hardlinks.
        # These are read-only build materials; runtime payloads remain strictly
        # independent files. Re-reading the exact input bytes detects mutation.
        record = file_record(root.joinpath(*relative.parts), allow_hardlinks=True)
        if record["git_blob"] != blob:
            # Upstream explicitly declares .bat/.props and other project files
            # as text eol=crlf. Keep real Windows bytes and the committed blob
            # distinct; accept only this declared Git conversion.
            attributes = capture(
                [git, "check-attr", "text", "eol", "--", name], cwd=root, env=environment
            )
            if f"{name}: text: set" not in attributes.splitlines() or not any(
                f"{name}: eol: {value}" in attributes.splitlines() for value in ("crlf", "lf")
            ):
                raise ValueError(f"Material working bytes differ from their Git blob: {name}")
            converted = capture(
                [git, "hash-object", f"--path={name}", str(root.joinpath(*relative.parts))],
                cwd=root,
                env=environment,
            )
            if converted != blob:
                raise ValueError(f"Material differs even after its declared Git conversion: {name}")
            record["working_tree_conversion"] = "declared_git_text_eol"
        else:
            record["working_tree_conversion"] = "none"
        record["source_git_blob"] = blob
        files[name] = record
        total += record["size"]
        if len(files) > MAX_FILES or total > MAX_BYTES:
            raise ValueError("Git material exceeds its inventory budget")
    return {
        "files": files,
        "count": len(files),
        "bytes": total,
        "files_sha256": hashlib.sha256(canonical(files)).hexdigest(),
    }


def byte_record(raw: bytes) -> dict:
    return {
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "git_blob": hashlib.sha1(
            f"blob {len(raw)}\0".encode() + raw, usedforsecurity=False
        ).hexdigest(),
    }


def _compiled_bytes(path: Path, limit: int) -> tuple[bytes, int, str | None]:
    normal_path(path, directory=False, allow_hardlinks=True)
    before = path.stat()
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError("Compiled input identity changed while opening")
        raw = stream.read(limit)
        finished = os.fstat(stream.fileno())
    try:
        normal_path(path, directory=False, allow_hardlinks=True)
        after = path.stat()
        if (
            len(
                {
                    (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns)
                    for item in (before, opened, finished, after)
                }
            )
            != 1
        ):
            raise ValueError("Compiled input changed while capturing its bytes")
    except (OSError, ValueError) as exc:
        # Even an unstable read is useful failure evidence, never input that can
        # qualify. Keep its actual captured bytes rather than losing them here.
        return raw, before.st_size, f"{type(exc).__name__}: {exc}"
    return raw, before.st_size, None


def _input_from_git(raw: bytes, record: dict) -> bytes:
    # A reconstruction is admitted only if its actual byte receipt matches the
    # already checked pre-build working bytes. Git text attributes are NOT read
    # again after compilation and cannot widen this fixed CRLF/LF comparison.
    candidates = [raw]
    if record["working_tree_conversion"] == "declared_git_text_eol":
        lf = raw.replace(b"\r\n", b"\n")
        candidates.extend([lf, lf.replace(b"\n", b"\r\n")])
    expected = {key: record[key] for key in ("size", "sha256", "git_blob")}
    for candidate in candidates:
        if byte_record(candidate) == expected:
            return candidate
    raise ValueError("Original Git blob cannot reproduce the verified input byte receipt")


def _compiled_diff(before: bytes, after: bytes) -> tuple[bytes, bool]:
    # repr makes CR/LF differences visible. These bounded diagnostic lines are
    # never used to decide equality; only the complete raw bytes can qualify.
    chunks = list(
        difflib.unified_diff(
            [repr(line) + "\n" for line in before[:MAX_COMPILED_DIFF_BYTES].splitlines(True)],
            [repr(line) + "\n" for line in after[:MAX_COMPILED_DIFF_BYTES].splitlines(True)],
            fromfile="verified-prebuild-input-reconstruction",
            tofile="actual-after-build",
        )
    )
    raw = "".join(chunks).encode("utf-8")
    truncated = any(size > MAX_COMPILED_DIFF_BYTES for size in (len(before), len(after), len(raw)))
    return raw[:MAX_COMPILED_DIFF_BYTES], truncated


def verify_compiled_source(
    git: str, root: Path, environment: dict, original: dict, output: Path
) -> dict:
    """Retain every tracked-input difference before accepting or rejecting it.

    Only ten declared generated outputs may change CRLF/LF encoding. This does not
    assert that an earlier run's unavailable generated bytes had that change.
    """
    normal_path(output, directory=True)
    if root == output or root in output.parents:
        raise ValueError("Compiled-source evidence must be outside the source tree")
    evidence = output / "compiled-source-differences"
    evidence.mkdir()
    write_new(output / "compiled-source-input.json", original)
    inputs = {
        name: {key: record[key] for key in ("size", "sha256", "git_blob")}
        for name, record in original["files"].items()
    }
    report = {
        "schema_version": 1,
        "scope": "post_compile_cpython_tracked_sources",
        "passed": False,
        "allowed_generated_eol_paths": sorted(GENERATED_SOURCE_EOL_PATHS),
        "input_inventory": {
            "path": "compiled-source-input.json",
            **file_record(output / "compiled-source-input.json"),
        },
        "input_inventory_files_sha256": original["files_sha256"],
        "input_files_sha256": hashlib.sha256(canonical(inputs)).hexdigest(),
        "compiled_files_sha256": None,
        "compiled_files": {},
        "inspected_count": 0,
        "unchanged_count": 0,
        "allowed_eol_count": 0,
        "differences": {},
        "errors": [],
        "limits": {
            "file_bytes": MAX_COMPILED_FILE_BYTES,
            "total_read_bytes": MAX_BYTES,
            "evidence_bytes": MAX_COMPILED_EVIDENCE_BYTES,
            "diff_bytes": MAX_COMPILED_DIFF_BYTES,
        },
    }
    stored = 0
    read = 0

    def save(directory: Path, name: str, raw: bytes) -> dict:
        nonlocal stored
        if stored + len(raw) > MAX_COMPILED_EVIDENCE_BYTES:
            raise ValueError("Compiled-source evidence exceeds its fixed budget")
        path = directory / name
        with path.open("xb") as stream:
            stream.write(raw)
        stored += len(raw)
        receipt = file_record(path)
        if receipt != byte_record(raw):
            raise ValueError("Saved compiled-source evidence differs from captured bytes")
        return {"path": path.relative_to(output).as_posix(), **receipt}

    try:
        # Keep the previous gate's tracked-set/blob check as well as checking
        # every original path, even if the post-build Git metadata has moved.
        try:
            tree = capture([git, "ls-tree", "-r", "-z", "HEAD"], cwd=root, env=environment)
            current = {}
            for entry in tree.split("\0"):
                if entry:
                    header, name = entry.split("\t", 1)
                    mode, kind, blob = header.split()
                    if mode not in {"100644", "100755"} or kind != "blob":
                        raise ValueError("Unsupported post-build tracked entry")
                    current[name] = blob
            expected = {
                name: record["source_git_blob"] for name, record in original["files"].items()
            }
            if current != expected:
                raise ValueError("Compilation changed the frozen tracked Git entries")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            report["errors"].append(f"{type(exc).__name__}: {exc}")

        for index, (name, original_record) in enumerate(sorted(original["files"].items())):
            report["inspected_count"] += 1
            raw = None
            complete = False
            difference = {"input": original_record, "accepted": False, "errors": []}
            try:
                raw, observed_size, capture_error = _compiled_bytes(
                    root.joinpath(*PurePosixPath(name).parts),
                    min(MAX_COMPILED_FILE_BYTES, max(0, MAX_BYTES - read)),
                )
                read += len(raw)
                complete = len(raw) == observed_size and capture_error is None
                actual = byte_record(raw)
                difference["after"] = {
                    "observed_size": observed_size,
                    "complete": complete,
                    "captured_bytes": actual,
                }
                if complete:
                    report["compiled_files"][name] = actual
                    if actual == inputs[name]:
                        report["unchanged_count"] += 1
                        continue
                elif capture_error is None:
                    difference["errors"].append("Compiled input exceeds its read budget")
                if capture_error is not None:
                    difference["errors"].append(capture_error)
            except (OSError, ValueError) as exc:
                difference["errors"].append(f"{type(exc).__name__}: {exc}")
            directory = evidence / f"{index:05d}"
            directory.mkdir()
            write_new(directory / "input-record.json", original_record)
            difference["evidence_directory"] = directory.relative_to(output).as_posix()
            report["differences"][name] = difference
            try:
                if raw is not None:
                    difference["after_bytes"] = save(directory, "after-build.bin", raw)
                blob = original_record["source_git_blob"]
                size = int(capture([git, "cat-file", "-s", blob], cwd=root, env=environment))
                if size > MAX_COMPILED_FILE_BYTES:
                    raise ValueError("Original Git blob exceeds its capture budget")
                result = subprocess.run(
                    [git, "cat-file", "blob", blob],
                    cwd=root,
                    env=environment,
                    capture_output=True,
                    check=True,
                    timeout=60,
                )
                source = result.stdout
                difference["original_git_bytes"] = save(directory, "original-git.bin", source)
                if len(source) != size or byte_record(source)["git_blob"] != blob:
                    raise ValueError("Captured original Git blob has a different identity")
                before = _input_from_git(source, original_record)
                difference["input_reconstruction"] = {
                    "method": "git_bytes_or_strict_crlf_lf_matched_to_prebuild_receipt",
                    **byte_record(before),
                }
                if raw is not None:
                    delta, truncated = _compiled_diff(before, raw)
                    difference["diff"] = {
                        **save(directory, "difference.txt", delta),
                        "truncated": truncated,
                    }
                    if complete and name in GENERATED_SOURCE_EOL_PATHS:
                        normalized = raw.replace(b"\r\n", b"\n")
                        if normalized == before.replace(
                            b"\r\n", b"\n"
                        ) and normalized == source.replace(b"\r\n", b"\n"):
                            difference["accepted"] = True
                            difference["classification"] = "generated_source_crlf_lf_only"
                            report["allowed_eol_count"] += 1
                else:
                    difference["diff"] = {
                        **save(directory, "difference.txt", b"After-build bytes unavailable.\n"),
                        "truncated": False,
                    }
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                difference["errors"].append(f"{type(exc).__name__}: {exc}")
            if "diff" not in difference:
                unavailable = "Comparison unavailable: " + "; ".join(difference["errors"]) + "\n"
                try:
                    difference["diff"] = {
                        **save(
                            directory,
                            "difference.txt",
                            unavailable.encode("utf-8")[:MAX_COMPILED_DIFF_BYTES],
                        ),
                        "truncated": len(unavailable.encode("utf-8")) > MAX_COMPILED_DIFF_BYTES,
                    }
                except (OSError, ValueError) as exc:
                    difference["errors"].append(f"{type(exc).__name__}: {exc}")
            if not difference["accepted"]:
                difference["classification"] = "rejected"
            write_new(directory / "difference.json", difference)
        if len(report["compiled_files"]) == len(inputs):
            report["compiled_files_sha256"] = hashlib.sha256(
                canonical(report["compiled_files"])
            ).hexdigest()
        report["passed"] = not report["errors"] and all(
            item["accepted"] and not item["errors"] for item in report["differences"].values()
        )
    finally:
        report["read_bytes"] = read
        report["saved_bytes"] = stored
        write_new(output / "compiled-source-report.json", report)
    if not report["passed"]:
        raise ValueError(
            "Compiled CPython source failed verification; see compiled-source-report.json"
        )
    return report


def build_environment(work: Path, git: str) -> dict[str, str]:
    keep = {
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "SYSTEMDRIVE",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMW6432",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "OS",
        "PATHEXT",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in keep}
    for key, name in [
        ("TEMP", "temp"),
        ("TMP", "temp"),
        ("USERPROFILE", "profile"),
        ("APPDATA", "appdata"),
        ("LOCALAPPDATA", "localappdata"),
    ]:
        path = work / name
        path.mkdir(exist_ok=True)
        env[key] = str(path)
    system = Path(os.environ["SystemRoot"])
    env.update(
        {
            "PATH": os.pathsep.join(
                [
                    str(Path(git).parent),
                    str(Path(sys.executable).parent),
                    str(system / "System32"),
                    str(system),
                ]
            ),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "PIP_CONFIG_FILE": os.devnull,
            "PIP_NO_INDEX": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PYTHON": f'"{sys.executable}"',
            "GIT": git,
            "IncludeExternals": "true",
            "IncludeCTypes": "true",
            "IncludeSSL": "true",
            "IncludeTkinter": "true",
            "IncludeLibffi": "true",
        }
    )
    return env


def select_toolchain(environment: dict) -> dict:
    program = Path(os.environ["ProgramFiles(x86)"])
    vswhere = program / "Microsoft Visual Studio/Installer/vswhere.exe"
    result = json.loads(
        capture(
            [
                str(vswhere),
                "-latest",
                "-products",
                "*",
                "-version",
                "[17.0,18.0)",
                "-requires",
                "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                "-format",
                "json",
            ],
            env=environment,
        )
    )
    if len(result) != 1:
        raise ValueError("An unambiguous Visual Studio 2022 C++ installation is required")
    vs = Path(result[0]["installationPath"])
    tools_selector = vs / "VC/Auxiliary/Build/Microsoft.VCToolsVersion.default.txt"
    tools_version = tools_selector.read_text().strip()
    if not VERSION.fullmatch(tools_version):
        raise ValueError("Invalid installed MSVC toolchain version")
    msvc = vs / "VC/Tools/MSVC" / tools_version
    sdk = program / "Windows Kits/10"
    versions = [
        p.name
        for p in (sdk / "Include").iterdir()
        if p.is_dir()
        and VERSION.fullmatch(p.name)
        and (sdk / "Lib" / p.name / "um/x64/kernel32.lib").is_file()
        and (sdk / "bin" / p.name / "x64/rc.exe").is_file()
    ]
    if not versions:
        raise ValueError("A complete installed x64 Windows SDK is required")
    sdk_version = max(versions, key=lambda value: tuple(map(int, value.split("."))))
    msbuild = vs / "MSBuild/Current/Bin/MSBuild.exe"
    redist_selector = vs / "VC/Auxiliary/Build/Microsoft.VCRedistVersion.default.txt"
    redist_version = redist_selector.read_text().strip()
    if not VERSION.fullmatch(redist_version):
        raise ValueError("Invalid installed MSVC redistributable version")
    redist = vs / "VC/Redist/MSVC" / redist_version / "x64"
    if not list(redist.glob("Microsoft.VC*.CRT/vcruntime140.dll")):
        raise ValueError("The selected installed x64 MSVC redistributable is incomplete")
    roots = {
        "compiler_tools": msvc / "bin/Hostx64/x64",
        "compiler_include": msvc / "include",
        "compiler_x64_libraries": msvc / "lib/x64",
        "sdk_include": sdk / "Include" / sdk_version,
        "sdk_um_x64_libraries": sdk / "Lib" / sdk_version / "um/x64",
        "sdk_ucrt_x64_libraries": sdk / "Lib" / sdk_version / "ucrt/x64",
        "sdk_x64_tools": sdk / "bin" / sdk_version / "x64",
        "vc_x64_redistributable": redist,
    }
    inventories = {
        key: {"path": str(path), **tree_inventory(path, allow_hardlinks=True)}
        for key, path in roots.items()
    }
    return {
        "visual_studio": result[0],
        "vswhere": {"path": str(vswhere), **file_record(vswhere, allow_hardlinks=True)},
        "msbuild": {"path": str(msbuild), **file_record(msbuild, allow_hardlinks=True)},
        "msvc_version": tools_version,
        "windows_sdk_version": sdk_version,
        "vctools_redist_version": redist_version,
        "version_selectors": [
            {"path": str(path), **file_record(path, allow_hardlinks=True)}
            for path in (tools_selector, redist_selector)
        ],
        "inventories": inventories,
        "provenance_limit": "selected installed inputs; no reproducible-build attestation",
    }


def license_inputs(source: Path) -> dict:
    external = source / "externals"
    paths = [
        source / "LICENSE",
        source / "PC/crtlicense.txt",
        external / "bzip2-1.0.8/LICENSE",
        external / "libffi-3.4.4/LICENSE",
    ]
    ssl = external / "openssl-bin-3.0.16.2/amd64"
    paths.append(ssl / ("LICENSE.txt" if (ssl / "LICENSE.txt").is_file() else "LICENSE"))
    tcl = external / "tcltk-8.6.15.2/amd64"
    paths += [tcl / name for name in ("tcllicense.terms", "tklicense.terms", "tixlicense.terms")]
    records = {}
    for path in paths:
        record = file_record(path)
        if not record["size"]:
            raise ValueError("An upstream aggregated license input is empty")
        records[path.relative_to(source).as_posix()] = record
    return records


def validate_runtime(runtime: Path, lock: dict) -> dict:
    inventory = tree_inventory(runtime)
    files = inventory["files"]
    missing = sorted(set(lock["required_files"]) - files.keys())
    if missing:
        raise ValueError(f"Private layout omitted required files: {missing}")
    for pattern in (
        "vcruntime*.dll",
        "Lib/ensurepip/_bundled/pip-*.whl",
        "DLLs/tcl*.dll",
        "DLLs/tk*.dll",
    ):
        if not list(runtime.glob(pattern)):
            raise ValueError(f"Private layout omitted {pattern}")
    for name in files:
        basename = PurePosixPath(name).name.casefold()
        if basename.endswith((".pth", "._pth")) or basename in {
            "sitecustomize.py",
            "usercustomize.py",
            "pyvenv.cfg",
            "pybuilddir.txt",
        }:
            raise ValueError(f"Unexpected runtime path override: {name}")
    return inventory


def build_material_bindings(output: Path, compiled: dict) -> dict:
    return {
        "upstream_materials_sha256": file_record(output / "upstream-materials.json")["sha256"],
        "toolchain_materials_sha256": file_record(output / "toolchain-materials.json")["sha256"],
        "compiled_source_report_sha256": file_record(output / "compiled-source-report.json")[
            "sha256"
        ],
        "input_files_sha256": compiled["input_files_sha256"],
        "compiled_files_sha256": compiled["compiled_files_sha256"],
    }


def package_runtime(runtime: Path, inventory: dict, destination: Path, manifest: dict) -> dict:
    if tree_inventory(runtime) != inventory:
        raise ValueError("Runtime changed between verification and packaging")
    with zipfile.ZipFile(
        destination, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as archive:
        for name in sorted(inventory["files"]):
            archive.write(runtime / name, "python/" + name)
        archive.writestr("runtime-manifest.json", canonical(manifest) + b"\n")
    with zipfile.ZipFile(destination) as archive:
        expected = {"python/" + name for name in inventory["files"]} | {"runtime-manifest.json"}
        if len(archive.infolist()) != len(expected) or set(archive.namelist()) != expected:
            raise ValueError("Packaged runtime member set differs")
        for name, record in inventory["files"].items():
            raw = archive.read("python/" + name)
            if len(raw) != record["size"] or hashlib.sha256(raw).hexdigest() != record["sha256"]:
                raise ValueError("Packaged runtime bytes differ from verified runtime")
        if archive.read("runtime-manifest.json") != canonical(manifest) + b"\n":
            raise ValueError("Packaged runtime manifest differs")
    if tree_inventory(runtime) != inventory:
        raise ValueError("Runtime changed during packaging")
    return file_record(destination)


def execute(args) -> None:
    if os.name != "nt":
        raise RuntimeError("Actual private-runtime build requires Windows")
    checkout_root = Path(__file__).resolve().parent.parent
    lock_path = checkout_root / "engineering/private-python-runtime-v1.json"
    lock = read_lock(lock_path)
    work, output = args.work.absolute(), args.output.absolute()
    if (
        work.exists()
        or output.exists()
        or work == output
        or work in output.parents
        or output in work.parents
    ):
        raise ValueError("Separate new work and evidence directories are required")
    if not str(work).isascii() or any(character in str(work) for character in '"&|<>%^!\r\n '):
        raise ValueError("The build work root must be an ASCII command-safe path without spaces")
    normal_path(work.parent, directory=True)
    normal_path(output.parent, directory=True)
    work.mkdir()
    output.mkdir()
    report = {
        "schema_version": 1,
        "scope": lock["scope"],
        "passed": False,
        "ready_for_user_acceptance": False,
        "candidate_id": lock["candidate_id"],
        "qualification_limits": lock["qualification_limits"],
        "events": [],
    }
    commands = None
    try:
        git = shutil.which("git")
        if not git:
            raise ValueError("Git is required to fetch exact upstream objects")
        environment = build_environment(work, git)
        commands = Commands(output, environment)
        source_identity = capture(
            [git, "rev-parse", "HEAD", "HEAD^{tree}"], cwd=checkout_root
        ).splitlines()
        if capture([git, "status", "--porcelain"], cwd=checkout_root):
            raise ValueError("The Maple qualification source must be committed and clean")
        report["source"] = {"commit": source_identity[0], "tree": source_identity[1]}
        report["ci"] = {
            key: os.environ.get(key)
            for key in (
                "GITHUB_REPOSITORY",
                "GITHUB_SHA",
                "GITHUB_REF",
                "GITHUB_RUN_ID",
                "GITHUB_RUN_ATTEMPT",
                "GITHUB_EVENT_NAME",
                "GITHUB_WORKFLOW",
                "ImageOS",
                "ImageVersion",
            )
        }
        report["lock"] = file_record(lock_path)
        write_new(output / "material-lock.json", lock)
        bootstrap = {
            "path": sys.executable,
            "version": sys.version,
            "prefix": sys.prefix,
            "file": file_record(Path(sys.executable)),
        }
        report["bootstrap_before"] = bootstrap
        source = work / "cpython-source"
        materials = {
            "cpython": {
                "identity": lock["source"],
                "inventory": checkout(commands, git, lock["source"], source),
            }
        }
        external = source / "externals"
        external.mkdir()
        for item in lock["externals"]:
            materials[item["directory"]] = {
                "identity": item,
                "inventory": checkout(commands, git, item, external / item["directory"]),
            }
        materials["aggregated_license_inputs"] = license_inputs(source)
        write_new(output / "upstream-materials.json", materials)
        toolchain = select_toolchain(environment)
        write_new(output / "toolchain-materials.json", toolchain)
        environment.update(
            {
                "MSBUILD": f'"{toolchain["msbuild"]["path"]}"',
                "MSBUILDDISABLENODEREUSE": "1",
                "EXTERNALS_DIR": str(external),
            }
        )
        wrapper = work / "build-runtime.cmd"
        wrapper.write_text(
            '@echo off\ncall "'
            + str(source / "PCbuild/build.bat")
            + '" -p x64 -c Release -e "/p:BuildForRelease=true" "/p:PlatformToolset=v143"'
            + f' "/p:VCToolsVersion={toolchain["msvc_version"]}"'
            + f' "/p:WindowsTargetPlatformVersion={toolchain["windows_sdk_version"]}"'
            + f' "/p:VCToolsRedistVersion={toolchain["vctools_redist_version"]}"'
            + ' "/p:PreferredToolArchitecture=x64"'
            + " /nodeReuse:false\n"
            + "exit /b %ERRORLEVEL%\n",
            encoding="utf-8",
            newline="\r\n",
        )
        commands.run(
            "compile-cpython",
            [os.environ["COMSPEC"], "/d", "/c", str(wrapper)],
            cwd=source,
            timeout=1800,
        )
        report["compiled_source"] = {"path": "compiled-source-report.json"}
        compiled = verify_compiled_source(
            git, source, environment, materials["cpython"]["inventory"], output
        )
        report["compiled_source"].update(
            {
                "input_files_sha256": compiled["input_files_sha256"],
                "compiled_files_sha256": compiled["compiled_files_sha256"],
                **file_record(output / "compiled-source-report.json"),
            }
        )
        for item in lock["externals"]:
            if (
                tracked_inventory(git, external / item["directory"], environment)
                != materials[item["directory"]]["inventory"]
            ):
                raise ValueError("Compilation changed a frozen external input")
        stage, layout_temp = work / "layout-stage", work / "layout-temp"
        built = source / "PCbuild/amd64/python.exe"
        commands.run(
            "layout",
            [
                str(built),
                "-I",
                "-B",
                str(source / "PC/layout"),
                "--source",
                str(source),
                "--build",
                str(built.parent),
                "--arch",
                "amd64",
                "--temp",
                str(layout_temp),
                "--copy",
                str(stage),
                *LAYOUT,
                "--log",
                str(output / "layout.log"),
            ],
            cwd=source,
            timeout=600,
        )
        runtime_parent = work / "中文路径 runtime"
        runtime_parent.mkdir()
        runtime = runtime_parent / "python"
        stage.rename(runtime)
        source.rename(work / "source-withheld")
        layout_temp.rename(work / "layout-withheld")
        if any(path.exists() for path in (source, stage, layout_temp)):
            raise ValueError("Original build paths remain available after relocation")
        inventory = validate_runtime(runtime, lock)
        redist_files = toolchain["inventories"]["vc_x64_redistributable"]["files"]
        redist_bindings = {}
        for relative, record in inventory["files"].items():
            name = PurePosixPath(relative).name
            if not name.lower().startswith("vcruntime") or not name.lower().endswith(".dll"):
                continue
            matches = [
                source_name
                for source_name, source_record in redist_files.items()
                if PurePosixPath(source_name).name.lower() == name.lower()
                and source_record["sha256"] == record["sha256"]
                and source_record["size"] == record["size"]
            ]
            if not matches:
                raise ValueError("A packaged VC runtime does not match selected build materials")
            redist_bindings[relative] = matches
        if not redist_bindings:
            raise ValueError("No actual packaged VC runtime was bound to its input")
        report["vc_runtime_input_bindings"] = redist_bindings
        write_new(output / "runtime-files-before.json", inventory)
        report["runtime_path"] = str(runtime)
        report["removed_original_paths"] = [str(source), str(stage), str(layout_temp)]
        manifest = {
            "schema_version": 1,
            "candidate_id": lock["candidate_id"],
            "scope": lock["scope"],
            "source": report["source"],
            "ci": report["ci"],
            "materials_lock_sha256": report["lock"]["sha256"],
            "build_materials": build_material_bindings(output, compiled),
            "runtime": inventory,
            "ready_for_user_acceptance": False,
            "qualification_report_is_external": True,
        }
        write_new(output / "runtime-manifest.json", manifest)
        archive = output / "private-python-3.12.16-windows-amd64-candidate.zip"
        report["archive"] = {
            "name": archive.name,
            **package_runtime(runtime, inventory, archive, manifest),
        }
        commands.run(
            "actual-runtime-probe",
            [
                str(runtime / "python.exe"),
                "-I",
                "-B",
                str(checkout_root / "scripts/verify_private_python_runtime.py"),
                "--runtime",
                str(runtime),
                "--output",
                str(output / "probe"),
                "--runtime-manifest",
                str(output / "runtime-manifest.json"),
                "--materials-lock",
                str(lock_path),
                "--forbid-path",
                str(source),
                "--forbid-path",
                str(stage),
                "--forbid-path",
                str(layout_temp),
                "--manager-helpers",
                str(checkout_root / "scripts/player_preview"),
                "--expected-version",
                "3.12.16",
            ],
            cwd=work,
            timeout=900,
        )
        probe = json.loads((output / "probe/probe-report.json").read_bytes())
        if probe.get("passed") is not True:
            raise ValueError("Actual runtime probe did not pass")
        after = validate_runtime(runtime, lock)
        write_new(output / "runtime-files-after.json", after)
        if after != inventory:
            raise ValueError("Runtime bytes or paths changed during actual qualification")
        report["probe"] = {
            "path": "probe/probe-report.json",
            **file_record(output / "probe/probe-report.json"),
        }
        if file_record(Path(sys.executable)) != bootstrap["file"]:
            raise ValueError("The build host Python executable changed")
        report["bootstrap_executable_unchanged"] = True
        if capture([git, "status", "--porcelain"], cwd=checkout_root):
            raise ValueError("The qualification source changed during execution")
        if (
            capture([git, "rev-parse", "HEAD", "HEAD^{tree}"], cwd=checkout_root).splitlines()
            != source_identity
        ):
            raise ValueError("The qualification source identity moved during execution")
        report["passed"] = True
    except BaseException as exc:
        report["error"] = {
            "type": type(exc).__name__,
            "message": str(exc),
            "traceback": traceback.format_exc(),
        }
        raise
    finally:
        if commands:
            report["events"] = commands.events
        write_new(output / "build-report.json", report)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    execute(parser.parse_args())


if __name__ == "__main__":
    main()
