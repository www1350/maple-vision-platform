"""Build the per-user Windows first-install candidate from the fixed offline ZIP."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

if __package__:
    from . import private_installer_material as material
    from . import private_player_carrier as carrier
else:
    import private_installer_material as material
    import private_player_carrier as carrier

PREFIX = "MapleVision-Private-Preview/"
EXE = "MapleVision-Offline-Setup.exe"
TEMPLATE = Path(__file__).parent / "private_outer_installer" / "first-install.nsi"


def unpack(raw: bytes, root: Path, approval: dict | None = None) -> None:
    if approval is None:
        approval = material.read_lock()[1]["carrier"]
    carrier.require(len(raw) == approval["zip_bytes"], "离线 ZIP 与批准版本长度不同。")
    carrier.require(
        hashlib.sha256(raw).hexdigest() == approval["zip_sha256"], "离线 ZIP 与批准版本不同。"
    )
    members = carrier.archive_members(
        raw, maximum_files=approval["members"], maximum_bytes=approval["expanded_bytes"]
    )
    carrier.require(
        len(members) == approval["members"]
        and sum(map(len, members.values())) == approval["expanded_bytes"]
        and all(name.startswith(PREFIX) for name in members),
        "原载体文件数、总长度或根目录不匹配。",
    )
    carrier.require(PREFIX + carrier.LOCATION not in members, "载体已绑定其他位置。")
    root.mkdir()
    for name, value in members.items():
        target = root / carrier.relative(name.removeprefix(PREFIX))
        target.parent.mkdir(parents=True, exist_ok=True)
        carrier.write_new(target, value)
    carrier.verify_carrier(root, approval["manifest_sha256"])


def build(
    archive: Path,
    output: Path,
    compiler: Path,
    go: Path | None = None,
    *,
    expected_lock_sha256: str | None = None,
) -> dict:
    lock_raw, lock = material.read_lock()
    lock_sha = hashlib.sha256(lock_raw).hexdigest()
    carrier.require(expected_lock_sha256 in {None, lock_sha}, "编译前安装器材料锁已改变。")
    approval = lock["carrier"]
    archive = carrier.plain(archive)
    output = carrier.plain(output, missing=True)
    if output == archive or output in archive.parents:
        raise ValueError("构建输出必须独立于原材料。")
    output.mkdir()
    work = output / "build"
    work.mkdir()
    root = work / "payload"
    raw = carrier.read(archive)
    unpack(raw, root, approval)
    carrier.write_new(work / "carrier.zip", raw)
    del raw
    source = carrier.read(TEMPLATE)
    script = work / TEMPLATE.name
    # The BOM declares UTF-8 to the Windows compiler regardless of active code page.
    carrier.write_new(script, b"\xef\xbb\xbf" + source)
    compiler = compiler.resolve(strict=True)
    flag = "/" if os.name == "nt" else "-"
    temporary = work / "compiler-temp"
    temporary.mkdir()
    environment = dict(os.environ, TMPDIR=str(temporary), TEMP=str(temporary), TMP=str(temporary))
    go = (go or Path(shutil.which("go") or "go")).resolve(strict=True)
    engine_source = carrier.read(TEMPLATE.parent / "engine" / "main_windows.go")
    carrier.write_new(work / "main_windows.go", engine_source)
    material_go = carrier.read(TEMPLATE.parent / "engine" / "material.go")
    carrier.write_new(work / "material.go", material_go)
    carrier.write_new(work / material.LOCK.name, lock_raw)
    go_env = dict(
        environment,
        GOOS="windows",
        GOARCH="amd64",
        CGO_ENABLED="0",
        GOENV="off",
        GOWORK="off",
        GOPROXY="off",
        GOSUMDB="off",
        GOTOOLCHAIN="local",
        GOFLAGS="",
        GOTMPDIR=str(temporary),
    )
    with (output / "compile.log").open("xb") as log:
        subprocess.run(
            [
                str(go),
                "build",
                "-buildvcs=false",
                "-trimpath",
                "-ldflags=-H windowsgui",
                "-o",
                "install-engine.exe",
                "main_windows.go",
                "material.go",
            ],
            cwd=work,
            env=go_env,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=360,
            check=True,
        )
        subprocess.run(
            [
                str(compiler),
                flag + "V2",
                script.name,
            ],
            cwd=work,
            env=environment,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=600,
            check=True,
        )
    carrier.verify_carrier(root, approval["manifest_sha256"])
    carrier.require(
        hashlib.sha256(carrier.read(work / "carrier.zip")).hexdigest() == approval["zip_sha256"],
        "编译输入 ZIP 已改变。",
    )
    carrier.require(
        carrier.read(work / material.LOCK.name) == lock_raw and material.read_lock()[0] == lock_raw,
        "编译期间安装器材料锁已改变。",
    )
    binary = carrier.read(work / EXE)
    carrier.require(binary.startswith(b"MZ"), "编译器没有生成 Windows 安装程序。")
    # Exclusive creation also protects a concurrent file in the allocated output.
    carrier.write_new(output / EXE, binary)
    return {
        "scope": "per_user_first_install_outer_executable_build",
        "material_lock_sha256": lock_sha,
        "approved_source_artifact": lock["artifact"],
        "carrier_zip_sha256": approval["zip_sha256"],
        "carrier_manifest_sha256": approval["manifest_sha256"],
        "carrier_zip_bytes": approval["zip_bytes"],
        "files": approval["members"],
        "expanded_bytes": approval["expanded_bytes"],
        "engine_material_source_sha256": hashlib.sha256(material_go).hexdigest(),
        "installer": {"filename": EXE, **carrier.record(binary)},
        "engine_source_sha256": hashlib.sha256(engine_source).hexdigest(),
        "engine_sha256": hashlib.sha256(carrier.read(work / "install-engine.exe")).hexdigest(),
        "go_compiler": str(go),
        "template_sha256": hashlib.sha256(source).hexdigest(),
        "compiler": str(compiler),
        "compiler_sha256": hashlib.sha256(compiler.read_bytes()).hexdigest(),
        "signed": False,
        "native_installation_verified_by_build": False,
        "clean_machine_verified": False,
        "ready_for_user_acceptance": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--carrier-zip", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--compiler", type=Path, default=shutil.which("makensis"))
    parser.add_argument("--go", type=Path, default=shutil.which("go"))
    parser.add_argument("--expected-lock-sha256")
    args = parser.parse_args()
    if not args.compiler:
        parser.error("NSIS makensis is required on the build host")
    if not args.go:
        parser.error("A Go build toolchain is required on the build host")
    report = build(
        args.carrier_zip,
        args.output,
        Path(args.compiler),
        Path(args.go),
        expected_lock_sha256=args.expected_lock_sha256,
    )
    carrier.write_new(args.output / "installer-build.json", json.dumps(report, indent=2).encode())
    return 0


if __name__ == "__main__":
    sys.exit(main())
