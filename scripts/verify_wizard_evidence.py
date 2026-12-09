"""Passively verify the two original hosted installer/wizard artifacts."""

import argparse
import hashlib
import io
import json
import zipfile
from pathlib import Path, PurePosixPath

from PIL import Image


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def archive(path, expected, limit):
    require(path.stat().st_size <= limit, "archive exceeds size budget")
    raw = path.read_bytes()
    require(sha(raw) == expected, "archive digest mismatch")
    z = zipfile.ZipFile(io.BytesIO(raw))
    names = z.namelist()
    require(len(names) <= 128, "too many archive members")
    require(sum(i.file_size for i in z.infolist()) <= 200 * 1024**2, "expanded budget exceeded")
    require(len({n.casefold() for n in names}) == len(names), "duplicate members")
    for name in names:
        p = PurePosixPath(name)
        require(not p.is_absolute() and ".." not in p.parts and "\\" not in name, "unsafe name")
    require(z.testzip() is None, "invalid CRC")
    return z


def record(z, name):
    return json.loads(z.read(name).decode("utf-8-sig"))


def screenshots(z, value, prefix, seen):
    if isinstance(value, dict):
        name = value.get("path")
        if isinstance(name, str) and name.endswith(".png") and "sha256" in value:
            name = prefix + name
            raw = z.read(name)
            require(
                sha(raw) == value["sha256"] and len(raw) == value["bytes"], "PNG digest mismatch"
            )
            with Image.open(io.BytesIO(raw)) as image:
                require(
                    image.format == "PNG" and image.size == (value["width"], value["height"]),
                    "PNG geometry mismatch",
                )
                image.verify()
            seen.add(name)
        for child in value.values():
            screenshots(z, child, prefix, seen)
    elif isinstance(value, list):
        for child in value:
            screenshots(z, child, prefix, seen)


def verify(wizard, outer, wizard_sha, outer_sha):
    with (
        archive(wizard, wizard_sha, 8 * 1024**2) as w,
        archive(outer, outer_sha, 128 * 1024**2) as o,
    ):
        report = record(w, "wizard.json")
        shell = record(w, "installed-first-open/shell-launch.json")
        source = record(w, "wizard-source.json")
        metadata = record(w, "github-artifact.json")
        build = record(o, "installer-build.json")
        identity = source["installer"]
        exe = o.read(identity["filename"])
        require(
            outer_sha == source["artifact"]["sha256"]
            and metadata["digest"] == "sha256:" + outer_sha,
            "outer identity mismatch",
        )
        require(
            len(exe) == identity["bytes"]
            and sha(exe) == identity["sha256"] == report["installer"]["sha256"],
            "EXE mismatch",
        )
        require(
            all(build["installer"][k] == v for k, v in identity.items()), "build identity mismatch"
        )
        blob = hashlib.sha1(f"blob {len(exe)}\0".encode() + exe).hexdigest()
        require(blob == build["installer"]["git_blob"], "EXE blob mismatch")
        require(
            build["carrier_manifest_sha256"]
            == source["carrier"]["manifest_sha256"]
            == shell["location"]["value"]["carrier_manifest_sha256"],
            "carrier identity mismatch",
        )
        require(
            report["passed"] is True
            and report["exit_code"] == 0
            and shell["passed"] is True
            and shell["normal_exit"] is True
            and shell["terminate_used"] is False
            and shell["cmd_exit_code"] == shell["private_python_exit_code"] == 0,
            "normal exit not established",
        )
        require(
            [page["stage"] for page in report["pages"]] == ["welcome", "finish"],
            "wizard stages differ",
        )
        seen = set()
        screenshots(w, report, "", seen)
        screenshots(w, shell, "installed-first-open/", seen)
        require(seen == {n for n in w.namelist() if n.endswith(".png")}, "PNG coverage mismatch")
        require(
            all(
                x[k] is False
                for x in (report, shell)
                for k in ("ready_for_user_acceptance", "clean_machine_verified")
            ),
            "unexpected scope promotion",
        )
        require(
            shell["closed_databases"]["active"]["release_id"] is None,
            "expected unactivated manager",
        )
        return {
            "scope": "hosted_wizard_and_manager_first_open_only",
            "passed": True,
            "wizard_sha256": wizard_sha,
            "outer_sha256": outer_sha,
            "exe_sha256": identity["sha256"],
            "screenshots_verified": len(seen),
            "wizard_report_sha256": sha(w.read("wizard.json")),
            "shell_report_sha256": sha(w.read("installed-first-open/shell-launch.json")),
            "application_activated_in_this_run": False,
            "ready_for_user_acceptance": False,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wizard", type=Path)
    parser.add_argument("outer", type=Path)
    parser.add_argument("--wizard-sha", required=True)
    parser.add_argument("--outer-sha", required=True)
    args = parser.parse_args()
    print(
        json.dumps(verify(args.wizard, args.outer, args.wizard_sha, args.outer_sha), sort_keys=True)
    )


if __name__ == "__main__":
    main()
