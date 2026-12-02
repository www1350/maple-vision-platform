"""Acquire an explicit engineering wheel set, then verify it for offline use.

The networked acquisition step is separate from installation. The exact private
Windows interpreter resolves wheels with pip's dry-run report. Only the report's
official file URLs and SHA-256 identities may then be downloaded. The material
builder independently checks actual wheel metadata and the complete closure.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import re
import struct
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, pathname2url

HELPERS = Path(__file__).resolve().parent / "player_preview"
sys.path.insert(0, str(HELPERS))

from manager_dependencies import (  # noqa: E402
    MAX_JSON_BYTES,
    MAX_SOURCE_BYTES,
    MAX_WHEEL_BYTES,
    MAX_WHEELS,
    PIP_FILENAME,
    PIP_SHA256,
    WindowsCP312Target,
    _bundle_review,
    _canonical,
    _fresh_directory,
    _json,
    _material_records,
    _no_links,
    _read,
    _write_new,
    build_dependency_source,
    offline_environment,
)


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def report_records(report: dict, *, bundle: Path, binding: dict) -> list[dict]:
    """Read a fixed pip 25.0.1 report; this is not a material success receipt."""
    require(
        report.get("version") == "1" and report.get("pip_version") == "25.0.1",
        "unexpected acquisition report or pip version",
    )
    target = WindowsCP312Target("3.12.16")
    environment = report.get("environment")
    require(isinstance(environment, dict), "acquisition report omits its actual environment")
    require(
        all(
            environment.get(key) == value
            for key, value in target.as_dict()["marker_environment"].items()
        ),
        "resolver did not run on the declared private Windows target",
    )
    installs = report.get("install")
    require(
        isinstance(installs, list) and 2 <= len(installs) <= MAX_WHEELS + 1,
        "acquisition report has an invalid package count",
    )
    application = binding["application_wheel"]
    # Fixed pip uses urllib's platform path conversion, which uppercases a
    # Windows drive letter. Path.as_uri() preserves its spelling instead.
    app_path = os.path.normpath(os.path.abspath(bundle / application["path"]))
    app_url = urljoin("file:", pathname2url(app_path))
    app_seen = False
    names = set()
    records = []
    for item in installs:
        require(isinstance(item, dict), "invalid acquisition report package")
        info, metadata = item.get("download_info"), item.get("metadata")
        require(
            isinstance(info, dict) and isinstance(metadata, dict),
            "acquisition report package omits metadata or download identity",
        )
        require(
            item.get("is_yanked") is False and "vcs_info" not in info and "dir_info" not in info,
            "yanked or source packages are not accepted",
        )
        name = metadata.get("name")
        require(
            isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name),
            "invalid report package identity",
        )
        normalized = re.sub(r"[-_.]+", "-", name).lower()
        require(normalized not in names, "duplicate acquisition package")
        names.add(normalized)
        digest = info.get("archive_info", {}).get("hashes", {}).get("sha256")
        require(
            isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest),
            "acquisition report omits a SHA-256 identity",
        )
        url = info.get("url")
        require(isinstance(url, str), "acquisition report omits its file URL")
        if normalized == "maple-vision-platform":
            require(
                not app_seen
                and url == app_url
                and digest == application["sha256"]
                and metadata.get("version") == binding["package"]["version"]
                and item.get("is_direct") is True
                and item.get("requested") is True
                and item.get("requested_extras") == ["workbench"],
                "resolved application differs from the exact requested bundle",
            )
            app_seen = True
            continue
        require(item.get("is_direct") is False, "dependencies must come from the fixed index")
        filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
        # Reuse the material contract's URL/name/digest checks before any request.
        record = {"filename": filename, "bytes": 1, "sha256": digest, "source_url": url}
        _material_records(
            _canonical(
                {"schema_version": 1, "kind": "maple_player_wheel_inputs", "wheels": [record]}
            )
        )
        records.append(record)
    require(app_seen, "acquisition report omitted the exact application")
    require(
        len({item["filename"].casefold() for item in records}) == len(records),
        "report wheel filenames alias",
    )
    return sorted(records, key=lambda item: item["filename"])


class OfficialFileRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        target = urlsplit(url)
        require(
            target.scheme == "https"
            and target.netloc == "files.pythonhosted.org"
            and not target.query
            and not target.fragment,
            "official wheel download redirected outside its approved origin",
        )
        return super().redirect_request(request, response, code, message, headers, url)


def download(record: dict, destination: Path) -> dict:
    request = Request(record["source_url"], headers={"User-Agent": "Maple-Engineering-Materials/1"})
    digest, length = hashlib.sha256(), 0
    with build_opener(OfficialFileRedirects()).open(request, timeout=45) as response:
        require(response.status == 200, "wheel download returned an unsuccessful response")
        require(
            response.geturl() == record["source_url"],
            "wheel download did not retain its exact reported URL",
        )
        declared = response.headers.get("Content-Length")
        require(
            declared is None or (declared.isdecimal() and 0 < int(declared) <= MAX_WHEEL_BYTES),
            "wheel download has an invalid declared size",
        )
        with destination.open("xb") as stream:
            while raw := response.read(1024 * 1024):
                length += len(raw)
                require(length <= MAX_WHEEL_BYTES, "download exceeds the fixed wheel budget")
                digest.update(raw)
                stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    require(
        length > 0 and (declared is None or int(declared) == length),
        "download does not match its declared size",
    )
    require(digest.hexdigest() == record["sha256"], "download differs from pip's frozen SHA-256")
    raw = _read(destination, MAX_WHEEL_BYTES)
    require(len(raw) == length and sha(raw) == record["sha256"], "download read-back changed")
    return {**record, "bytes": length}


def collect(bundle: Path, runtime: Path, output: Path, report: dict) -> None:
    bundle, runtime = bundle.absolute(), runtime.absolute()
    _no_links(bundle)
    _no_links(runtime)
    require(
        os.name == "nt" and sys.version_info[:3] == (3, 12, 16) and struct.calcsize("P") == 8,
        "real Windows CPython 3.12.16 x64 is required",
    )
    require(
        sys.flags.isolated == 1 and sys.flags.dont_write_bytecode == 1 and sys.flags.utf8_mode == 1,
        "run acquisition with -I -B -X utf8",
    )
    require(
        Path(sys.executable).samefile(runtime / "python.exe")
        and Path(sys._base_executable).samefile(runtime / "python.exe")
        and Path(sys.prefix).samefile(runtime)
        and Path(sys.base_prefix).samefile(runtime),
        "resolver must use the actual selected private base",
    )
    pip = importlib.import_module("pip")
    require(
        pip.__version__ == "25.0.1"
        and Path(pip.__file__).absolute().is_relative_to(runtime / "Lib/site-packages"),
        "resolver pip is not the private runtime's fixed installation",
    )
    parser = runtime / "Lib/ensurepip/_bundled" / PIP_FILENAME
    require(
        sha(_read(parser, MAX_WHEEL_BYTES)) == PIP_SHA256,
        "runtime parser wheel differs from the reviewed official bytes",
    )
    binding, pins, application = _bundle_review(bundle)
    report["runtime_identity"] = {
        "python": str(Path(sys.executable).absolute()),
        "prefix": sys.prefix,
        "base_prefix": sys.base_prefix,
        "pid": os.getpid(),
        "python_full_version": "3.12.16",
        "pip_version": pip.__version__,
        "pip_module": pip.__file__,
        "parser_wheel_sha256": PIP_SHA256,
    }
    report["bundle"] = binding
    wheels = _fresh_directory(output / "downloads")
    resolver_path = output / "pip-resolution.json"
    command = [
        str(Path(sys.executable).absolute()),
        "-I",
        "-B",
        "-X",
        "utf8",
        "-m",
        "pip",
        "--isolated",
        "install",
        "--dry-run",
        "--ignore-installed",
        "--no-input",
        "--disable-pip-version-check",
        "--no-cache-dir",
        "--only-binary=:all:",
        "--no-build-isolation",
        "--index-url",
        "https://pypi.org/simple",
        "--report",
        str(resolver_path),
        str(bundle / binding["application_wheel"]["path"]) + "[workbench]",
        *(f"{name}=={version}" for name, version in sorted(pins.items())),
    ]
    report["phase"] = "resolve_exact_pins_without_installation"
    report["resolver_command"] = command
    with (output / "pip-resolution.log").open("xb") as log:
        subprocess.run(
            command,
            cwd=output,
            env=offline_environment(),
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=600,
            check=True,
        )
    raw_report = _read(resolver_path, MAX_JSON_BYTES)
    records = report_records(_json(raw_report), bundle=bundle, binding=binding)
    report["pip_resolution_sha256"] = sha(raw_report)
    report["phase"] = "download_exact_reported_wheels"
    completed, total = [], 0
    for record in records:
        material = download(record, wheels / record["filename"])
        total += material["bytes"]
        require(total <= MAX_SOURCE_BYTES, "acquisition exceeds its total material budget")
        completed.append(material)
        # A failure leaves exact progress and the unfinished file, not a success lock.
        _write_new(output / f"download-{len(completed):03d}.json", _canonical(material) + b"\n")
    require(_read(resolver_path, MAX_JSON_BYTES) == raw_report, "resolution report changed")
    require(
        _canonical(_bundle_review(bundle)) == _canonical((binding, pins, application)),
        "original application changed during acquisition",
    )
    input_lock = output / "materials-lock.json"
    _write_new(
        input_lock,
        _canonical({"schema_version": 1, "kind": "maple_player_wheel_inputs", "wheels": completed})
        + b"\n",
    )
    report["phase"] = "independent_material_and_closure_verification"
    verified = build_dependency_source(
        bundle=bundle,
        wheels=wheels,
        input_lock=input_lock,
        pip_wheel=parser,
        output=output / "verified-source",
        target=WindowsCP312Target("3.12.16"),
    )
    report.update(
        phase="completed",
        passed=True,
        wheel_count=len(completed),
        wheel_bytes=total,
        dependency_source=verified.summary,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    output = args.output.absolute()
    require(".." not in output.parts, "acquisition output must not traverse parents")
    for source in (args.bundle.absolute(), args.runtime.absolute()):
        require(
            ".." not in source.parts
            and not output.is_relative_to(source)
            and not source.is_relative_to(output),
            "acquisition output overlaps an input",
        )
    output = _fresh_directory(output)
    report = {
        "schema_version": 1,
        "scope": "networked_engineering_material_acquisition_only",
        "passed": False,
        "phase": "preflight",
        "application_installed": False,
        "clean_machine_verified": False,
        "ready_for_user_acceptance": False,
        "collector_sha256": sha(Path(__file__).read_bytes()),
    }
    try:
        collect(args.bundle, args.runtime, output, report)
    except Exception as error:
        report["error"] = {"type": type(error).__name__, "detail": str(error)[:4096]}
    _write_new(output / "collection-report.json", _canonical(report) + b"\n")
    print(
        json.dumps(
            {
                "passed": report["passed"],
                "phase": report["phase"],
                "report": str(output / "collection-report.json"),
            },
            ensure_ascii=True,
        )
    )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
