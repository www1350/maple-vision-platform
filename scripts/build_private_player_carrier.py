"""Passively assemble explicitly approved local Windows carrier materials.

No download, installation, Windows runtime execution or application-wheel import
is performed. The existing fixed-pip worker parses wheel metadata on this host.
The output is a material candidate, never a native or clean-machine result.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import zipfile
from pathlib import Path

HERE = Path(__file__).absolute().parent


def _tool(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


carrier = _tool("carrier_builder_primitives", "private_player_carrier.py")
preparer = _tool("carrier_runtime_preparer", "prepare_private_player_runtime.py")

README = """Maple Vision · 固定位置离线工程预览

请先把整个载体解压到计划长期保留的本机普通目录，再双击“打开 Maple Vision.cmd”。
首次打开前可以选择位置；首次绑定后，不要移动、改名或只复制其中部分文件。
启动入口只使用同包私有 Python，不要求安装系统 Python，不联网补装依赖。
材料完整核对可能需要等待。进入界面后，点击“审查内置离线安装”，阅读方案并明确确认。
启动管理界面不会自动安装、打开工作台、执行业务任务或导入旧数据。
安装后的工作台仍需另行明确启动；旧任务不会自动续跑。

这是本机工程预览，只涉及项目自有合成练习和已有记录管理，统一用户验收尚未开放。
它不是完整 v8 交付，不证明真实客户端功能、干净 Windows 安装或最终卸载器已完成。
原始应用 ZIP 保持原字节，旧系统 Python 的环境不会被接管或改写。
数据单独放在当前用户 LOCALAPPDATA/MapleVision/private-carrier-v1 下。
载体根与数据根各保存一份位置绑定。任一绑定缺失、载体被移动或材料改变时会拒绝打开。
请保留错误和原目录；此候选不会自动删除数据、改写环境路径或借用其他解释器。
已有管理界面未关闭时，重复双击会明确拒绝，不接管或终止另一个进程。

此候选尚未提供自动复制到稳定产品目录、快捷方式、共享运行时卸载及旧基座迁移。
载体 SHA 与发布方明确给出的外部包身份用于完整性复核；包内自检不是发布者签名，
不能独立认证已被整体替换的解释器、入口和清单。实际用户验收仍为未执行。
""".encode()


def _source(path: Path) -> dict:
    path = carrier.plain(path)
    before = list(carrier._stamp(path.lstat()))
    raw = carrier.read(path)
    carrier.require(
        list(carrier._stamp(carrier.plain(path).lstat())) == before, "来源在建立字节基准时已替换。"
    )
    return {
        "path": str(path),
        **carrier.record(raw),
        "path_stamp": before,
    }


def _approved(path: Path, digest: str, label: str) -> bytes:
    carrier.require(
        isinstance(digest, str) and carrier._SHA.fullmatch(digest), label + " 必须有外部批准摘要。"
    )
    raw = carrier.read(path)
    carrier.require(hashlib.sha256(raw).hexdigest() == digest, label + " 与批准身份不同。")
    return raw


def _copy_tree(source: Path, target: Path, files: dict) -> None:
    target.mkdir()
    for name, expected in files.items():
        raw = carrier.read(source / name)
        carrier.require(carrier.record(raw) == expected, "来源在复制前改变：" + name)
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        carrier.write_new(path, raw)


def _runtime_materials(runtime: Path, materials: Path, modules: dict) -> dict:
    """Pure inventory validation. Deliberately never calls _check_host/bind here."""
    private = modules["manager_private_installation"]
    manifest = carrier.json_object(
        carrier.read(materials / "runtime-manifest.json", carrier.MAX_JSON)
    )
    actual, directories = private._runtime_inventory(runtime)
    declared = manifest.get("runtime")
    carrier.require(
        type(manifest.get("schema_version")) is int
        and manifest["schema_version"] == 1
        and manifest.get("candidate_id") == private._CANDIDATE
        and manifest.get("scope") == "engineering_runtime_candidate_only"
        and manifest.get("qualification_report_is_external") is True
        and manifest.get("ready_for_user_acceptance") is False
        and isinstance(declared, dict)
        and set(declared) == {"files", "count", "bytes", "files_sha256"}
        and carrier.canonical(declared["files"]) == carrier.canonical(actual)
        and type(declared["count"]) is int
        and declared["count"] == len(actual)
        and type(declared["bytes"]) is int
        and declared["bytes"] == sum(row["size"] for row in actual.values())
        and declared["files_sha256"] == hashlib.sha256(carrier.canonical(actual)).hexdigest()
        and private._REQUIRED <= actual.keys()
        and actual["Lib/ensurepip/_bundled/" + private.PIP_FILENAME]["sha256"] == private.PIP_SHA256
        and directories == carrier.parent_directories(actual),
        "原运行时完整清单、Git blob 或目录结构不匹配。",
    )
    return {"files": len(actual), "bytes": sum(row["size"] for row in actual.values())}


def _approved_runtime_copies(materials: Path, lock: dict, lock_raw: bytes) -> None:
    files, directories = carrier.inventory(materials)
    expected = {item["path"] for item in lock["members"]} | {
        "runtime-source-lock.json",
        "runtime-reuse-lock.json",
    }
    carrier.require(
        set(files) == expected and directories == carrier.parent_directories(expected),
        "运行时材料副本含未知或缺失路径。",
    )
    for item in lock["members"]:
        carrier.require(
            files[item["path"]]["bytes"] == item["bytes"]
            and files[item["path"]]["sha256"] == item["sha256"],
            "运行时材料副本偏离批准的原工件字节。",
        )
    carrier.require(
        carrier.read(materials / "runtime-reuse-lock.json") == lock_raw, "批准复用锁副本改变。"
    )
    source_raw = preparer.read_runtime_source_lock(materials / "runtime-source-lock.json", lock)
    manifest = carrier.json_object(carrier.read(materials / "runtime-manifest.json"))
    preparer.bind_runtime_source_lock(source_raw, lock, materials, manifest)


def verify_output_zip(path: Path, expected: dict) -> dict:
    """Read every real ZIP member to EOF; CRC, length, SHA and blob must agree."""
    before = _source(path)
    raw = carrier.read(path)
    carrier.require(
        carrier.record(raw) == {key: before[key] for key in ("bytes", "sha256", "git_blob")},
        "外层 ZIP 在基准与实际字节读取之间已改变。",
    )
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        carrier.require(len(members) == len(expected), "外层 ZIP 成员数不同。")
        names = set()
        for item in members:
            name = carrier.relative(item.filename)
            carrier.require(
                item.orig_filename == item.filename
                and name not in names
                and name in expected
                and not item.is_dir()
                and not item.flag_bits & 1
                and item.compress_type == zipfile.ZIP_DEFLATED
                and item.external_attr >> 16 == 0o100644,
                "外层 ZIP 原名、成员或类型不同。",
            )
            names.add(name)
            value = expected[name]
            carrier.require(item.file_size == value["bytes"], "外层 ZIP 声明长度不同。")
            sha = hashlib.sha256()
            blob = hashlib.sha1(b"blob " + str(item.file_size).encode() + b"\0")
            length = 0
            with archive.open(item) as stream:
                while chunk := stream.read(1024 * 1024):
                    length += len(chunk)
                    carrier.require(length <= value["bytes"], "外层 ZIP 实际长度超额。")
                    sha.update(chunk)
                    blob.update(chunk)
            carrier.require(
                length == value["bytes"]
                and sha.hexdigest() == value["sha256"]
                and blob.hexdigest() == value["git_blob"],
                "外层 ZIP 实际字节不匹配。",
            )
    carrier.require(_source(path) == before, "外层 ZIP 在复读时已改变。")
    return {
        "members": len(expected),
        "expanded_bytes": sum(item["bytes"] for item in expected.values()),
        **carrier.record(raw),
    }


def build(args: argparse.Namespace, report: dict) -> None:
    inputs = {
        "application_zip": carrier.plain(args.application_zip),
        "wheelhouse": carrier.plain(args.wheelhouse),
        "runtime_artifact": carrier.plain(args.runtime_artifact),
        "runtime_reuse_lock": carrier.plain(args.runtime_reuse_lock),
        "runtime_source_lock": carrier.plain(args.runtime_source_lock),
    }
    output = carrier.plain(args.output, missing=True)
    for source in inputs.values():
        carrier.require(
            not output.is_relative_to(source) and not source.is_relative_to(output),
            "输出必须与全部来源分离。",
        )
    carrier.require(not output.exists(), "输出必须是全新目录；失败目录不会覆盖或续写。")
    carrier.plain(output.parent)
    zip_raw = _approved(inputs["application_zip"], args.application_sha256, "原 B ZIP")
    application_manifest, payload = carrier.application_payload(
        zip_raw, args.application_manifest_sha256
    )
    lock_raw = _approved(
        inputs["runtime_reuse_lock"], args.runtime_reuse_lock_sha256, "运行时批准复用锁"
    )
    lock = carrier.json_object(lock_raw)
    preparer.validate_lock(lock)
    wheelhouse_raw = _approved(
        inputs["wheelhouse"] / "wheelhouse.json", args.wheelhouse_manifest_sha256, "离线依赖清单"
    )
    wheelhouse_files, wheelhouse_directories = carrier.inventory(inputs["wheelhouse"])
    carrier.require(
        wheelhouse_directories == carrier.parent_directories(wheelhouse_files),
        "离线来源含额外目录。",
    )
    source_paths = [path for key, path in inputs.items() if key != "wheelhouse"]
    source_paths += [inputs["wheelhouse"] / name for name in wheelhouse_files]
    tool_paths = [
        HERE / "build_private_player_carrier.py",
        HERE / "private_player_carrier.py",
        HERE / "prepare_private_player_runtime.py",
    ]
    tool_paths += [HERE / "player_preview" / (name + ".py") for name in carrier.HELPERS]
    before = [_source(path) for path in [*source_paths, *tool_paths]]
    approved_files = {
        str(inputs["application_zip"]): carrier.record(zip_raw),
        str(inputs["runtime_reuse_lock"]): carrier.record(lock_raw),
        **{str(inputs["wheelhouse"] / name): value for name, value in wheelhouse_files.items()},
    }
    carrier.require(
        all(
            {key: row[key] for key in ("bytes", "sha256", "git_blob")}
            == approved_files[row["path"]]
            for row in before[: len(source_paths)]
            if row["path"] in approved_files
        ),
        "批准材料在建立输入基准前已改变。",
    )
    source_directory = carrier.directory_identity(inputs["wheelhouse"])
    report.update(inputs=before[: len(source_paths)], tools=before[len(source_paths) :])
    output.mkdir()
    report["owned_output"] = {"path": str(output), "identity": carrier.directory_identity(output)}
    root, prepared = output / "MapleVision-Private-Preview", output / "prepared-component"
    root.mkdir()
    prepared.mkdir()
    (root / "materials").mkdir()
    report["phase"] = "exact_runtime_material_preparation"
    preparation = preparer.prepare(
        inputs["runtime_artifact"],
        lock,
        prepared,
        runtime_source_lock=inputs["runtime_source_lock"],
    )
    (prepared / "Maple 私有 Python").rename(root / carrier.RUNTIME)
    (prepared / "component-materials").rename(root / carrier.MATERIALS)
    carrier.write_new(root / carrier.MATERIALS / "runtime-reuse-lock.json", lock_raw)
    carrier.write_new(root / carrier.APP_ZIP, zip_raw)
    (root / carrier.APP).mkdir()
    for name, raw in payload.items():
        destination = root / carrier.APP / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        carrier.write_new(destination, raw)
    _copy_tree(inputs["wheelhouse"], root / carrier.WHEELHOUSE, wheelhouse_files)
    _approved_runtime_copies(root / carrier.MATERIALS, lock, lock_raw)
    report["phase"] = "passive_full_material_validation"
    # Trusted engineering validators come from this source tree. Never execute
    # an application helper just to decide whether an untrusted bundle is valid.
    trusted = {
        name + ".py": carrier.read(HERE / "player_preview" / (name + ".py"))
        for name in carrier.HELPERS
    }
    with carrier.manager_modules(HERE / "player_preview", trusted) as modules:
        checked = modules["preview_common"].verify_bundle(root / carrier.APP)
        carrier.require(
            carrier.canonical(checked) == carrier.canonical(application_manifest),
            "应用清单在组装时改变。",
        )
        runtime = _runtime_materials(root / carrier.RUNTIME, root / carrier.MATERIALS, modules)
        dependencies = modules["manager_dependencies"]
        source = dependencies.verify_dependency_source(
            root / carrier.WHEELHOUSE,
            bundle=root / carrier.APP,
            target=dependencies.WindowsCP312Target("3.12.16"),
            expected_manifest_sha256=args.wheelhouse_manifest_sha256,
        )
        report["offline_dependency_materials"] = source.summary
    carrier.require(
        carrier.read(root / carrier.WHEELHOUSE / "wheelhouse.json") == wheelhouse_raw,
        "复制后的离线清单改变。",
    )
    carrier.write_new(root / carrier.LAUNCHER, carrier.read(HERE / "private_player_carrier.py"))
    carrier.write_new(root / "说明.txt", README)
    files, directories = carrier.inventory(root)
    components = {
        key: {"path": name, **files[name]}
        for key, name in {
            "application_zip": carrier.APP_ZIP,
            "application_manifest": f"{carrier.APP}/manifest.json",
            "wheelhouse_manifest": f"{carrier.WHEELHOUSE}/wheelhouse.json",
            "runtime_manifest": f"{carrier.MATERIALS}/runtime-manifest.json",
            "runtime_reuse_lock": f"{carrier.MATERIALS}/runtime-reuse-lock.json",
            "runtime_source_lock": f"{carrier.MATERIALS}/runtime-source-lock.json",
        }.items()
    }
    approved_components = {
        "application_zip": args.application_sha256,
        "application_manifest": args.application_manifest_sha256,
        "wheelhouse_manifest": args.wheelhouse_manifest_sha256,
        "runtime_reuse_lock": args.runtime_reuse_lock_sha256,
        "runtime_manifest": next(
            item["sha256"] for item in lock["members"] if item["path"] == "runtime-manifest.json"
        ),
        "runtime_source_lock": lock["runtime_source_lock"]["sha256"],
    }
    carrier.require(
        all(components[key]["sha256"] == digest for key, digest in approved_components.items()),
        "最终载体材料偏离调用方最初批准的身份。",
    )
    declared_runtime = carrier.json_object(
        carrier.read(root / carrier.MATERIALS / "runtime-manifest.json")
    )["runtime"]["files"]
    carrier.require(
        {
            name[len(carrier.RUNTIME) + 1 :]: row
            for name, row in files.items()
            if name.startswith(carrier.RUNTIME + "/")
        }
        == {
            name: {"bytes": row["size"], "sha256": row["sha256"], "git_blob": row["git_blob"]}
            for name, row in declared_runtime.items()
        },
        "最终载体运行时文件偏离原批准的完整清单。",
    )
    manifest = {
        "schema_version": 1,
        "scope": carrier.SCOPE,
        "components": components,
        "files": files,
        "directories": directories,
        "file_count": len(files),
        "total_bytes": sum(item["bytes"] for item in files.values()),
        "product_qualified": False,
        "ready_for_user_acceptance": False,
        "clean_machine_verified": False,
    }
    raw_manifest = carrier.canonical(manifest) + b"\n"
    digest = hashlib.sha256(raw_manifest).hexdigest()
    carrier.write_new(root / carrier.MANIFEST, raw_manifest)
    carrier.write_new(root / carrier.ENTRY, carrier.command_bytes(digest))
    carrier.verify_carrier(root, digest)
    _approved_runtime_copies(root / carrier.MATERIALS, lock, lock_raw)
    report["phase"] = "outer_zip_write_and_full_readback"
    all_files, _ = carrier.inventory(root)
    expected = {root.name + "/" + name: value for name, value in all_files.items()}
    output_zip = output / "MapleVision-Private-Preview.zip"
    with (
        output_zip.open("xb") as held,
        zipfile.ZipFile(held, "w", compression=zipfile.ZIP_DEFLATED) as archive,
    ):
        for name, value in all_files.items():
            raw = carrier.read(root / name)
            carrier.require(carrier.record(raw) == value, "载体文件在写 ZIP 前改变。")
            info = zipfile.ZipInfo(root.name + "/" + name)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            info.create_system = 3
            archive.writestr(info, raw)
    zip_verification = verify_output_zip(output_zip, expected)
    carrier.verify_carrier(root, digest)
    carrier.require(
        [_source(path) for path in [*source_paths, *tool_paths]] == before
        and carrier.inventory(inputs["wheelhouse"]) == (wheelhouse_files, wheelhouse_directories)
        and carrier.directory_identity(inputs["wheelhouse"]) == source_directory,
        "原输入或工程工具在组装期间改变。",
    )
    report.update(
        passed=True,
        phase="passive_candidate_complete",
        carrier_root=str(root),
        carrier_manifest={"path": str(root / carrier.MANIFEST), **carrier.record(raw_manifest)},
        zip={"path": str(output_zip), **zip_verification},
        runtime=runtime,
        original_runtime_component=preparation["original_component"],
        runtime_source_lock=preparation["runtime_source_lock"],
        original_application_zip_preserved=True,
        original_inputs_unchanged=True,
        runtime_moved_only_before_any_environment_creation=True,
        application_wheel_or_windows_runtime_executed=False,
        manager_started=False,
        source_parser_executed_on_build_host=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "application-zip",
        "wheelhouse",
        "runtime-artifact",
        "runtime-reuse-lock",
        "runtime-source-lock",
        "output",
    ):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in (
        "application-sha256",
        "application-manifest-sha256",
        "wheelhouse-manifest-sha256",
        "runtime-reuse-lock-sha256",
    ):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args(argv)
    report = {
        "schema_version": 1,
        "scope": "passive_private_player_carrier_material_assembly",
        "passed": False,
        "phase": "input_preflight",
        "product_qualified": False,
        "clean_machine_verified": False,
        "outer_native_launcher_verified": False,
        "ready_for_user_acceptance": False,
    }
    try:
        build(args, report)
    except Exception as error:
        report.update(error=type(error).__name__ + ": " + str(error)[:4096])
    try:
        if "owned_output" in report:
            carrier.require(
                carrier.directory_identity(args.output) == report["owned_output"]["identity"],
                "本次输出根已替换；不能向另一目录写收据。",
            )
            carrier.write_new(args.output / "build-report.json", carrier.canonical(report) + b"\n")
    except Exception as error:
        report["passed"] = False
        report["report_write_error"] = type(error).__name__ + ": " + str(error)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
