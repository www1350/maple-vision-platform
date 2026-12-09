"""Chinese version-manager UI, independent of every installed application environment.

The controller is deliberately usable without Tcl/Tk.  Its tests exercise concurrency
and consent without calling a simulated widget a native Windows result.
"""

from __future__ import annotations

import copy
import os
import queue
import re
import sys
import threading
import webbrowser
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit


class ManagerService(Protocol):
    def status(self) -> dict[str, Any]: ...
    def plan_import(
        self, zip_path: Path, *, new_installation_attempt: bool = False
    ) -> dict[str, Any]: ...
    def plan_switch(self, release_id: str) -> dict[str, Any]: ...
    def plan_start(self) -> dict[str, Any]: ...
    def plan_stop(self) -> dict[str, Any]: ...
    def plan_remove_program(self, release_id: str) -> dict[str, Any]: ...
    def plan_reinstall(self, release_id: str, zip_path: Path) -> dict[str, Any]: ...
    def plan_import_legacy(self, release_id: str, source_path: Path) -> dict[str, Any]: ...
    def install_and_switch(self, token: str, expected_revision: int) -> dict[str, Any]: ...
    def switch_release(self, token: str, expected_revision: int) -> dict[str, Any]: ...
    def start(self, token: str, expected_revision: int) -> dict[str, Any]: ...
    def stop(self, token: str, expected_revision: int) -> dict[str, Any]: ...
    def remove_program(self, token: str, expected_revision: int) -> dict[str, Any]: ...
    def reinstall(self, token: str, expected_revision: int) -> dict[str, Any]: ...
    def import_legacy(self, token: str, expected_revision: int) -> dict[str, Any]: ...
    def close(self) -> None: ...


_ACTIONS = {
    "install_and_switch",
    "switch_release",
    "start",
    "stop",
    "remove_program",
    "reinstall",
    "import_legacy_data",
}
_BUSY = {
    "refresh": "正在读取实际版本、数据与运行状态…",
    "open": "正在重新核对当前工作台的运行状态与归属…",
    "import": "正在核对所选 ZIP 并准备切换方案，尚未安装或启动…",
    "retry": "正在为相同代码准备全新安装目录，原失败目录会保留…",
    "switch": "正在核对所选版本与可恢复的数据快照…",
    "start": "正在准备本次启动方案…",
    "stop": "正在核对本次工作台与正常停止条件…",
    "remove_review": "正在核对所选版本的可信程序清单、运行状态和保留数据…",
    "reinstall_review": "正在核对完整原包与同一代码的正常快照，尚未安装…",
    "legacy_import_review": "正在只读核对旧工作台目录与记录，尚未导入或切换…",
    "install_and_switch": "正在安装独立环境并切换；下载依赖可能需要一些时间…",
    "switch_release": "正在从已验证快照创建新的工作副本，保留现有数据…",
    "commit_start": "正在启动并核对本管理器拥有的工作台…",
    "commit_stop": "正在正常停止工作台，等待进程与数据写入结束…",
    "remove_program": "正在按已确认范围移除程序；安装材料、数据与阶段记录继续保留…",
    "reinstall": "正在新目录安装并恢复同一代码的已验证快照；不会自动启动旧任务…",
    "import_legacy_data": "正在重新核对旧目录并复制到新工作副本；原目录保留，旧任务不续跑…",
    "close": "正在关闭管理器…",
}


def version_name(release: dict[str, Any] | None) -> str:
    return str(release.get("package", {}).get("version", "版本未知")) if release else "尚未安装"


def short_identity(value: object) -> str:
    return str(value)[:12] if value else "无"


def program_state_label(release: dict[str, Any]) -> str:
    ownership = release.get("program_ownership") or {}
    if ownership.get("state") == "partial" and ownership.get("removed_files") == 0:
        return "程序卸载未完成，尚无文件被移除"
    return {
        "installed": "程序清单已核验",
        "removed": "程序已卸载，数据已保留",
        "partial": "程序仅部分移除，数据已保留",
        "unknown": "程序移除状态待核实，未自动继续",
        "unsupported": "无可信程序清单，不能自动移除",
        "invalid": "程序文件核对失败，不能自动移除",
    }.get(str(ownership.get("state")), "尚无程序维护状态")


def maintenance_description(release: dict[str, Any] | None) -> str:
    if release is None:
        return "选择具体版本，可查看程序移除、数据找回与旧数据导入条件。"
    ownership = release.get("program_ownership") or {}
    lines = ["所选 " + version_name(release) + "：" + program_state_label(release)]
    for capability, reason, positive in (
        ("can_remove_program", "remove_program_reason", "可准备卸载方案"),
        ("can_reinstall", "reinstall_reason", "可选择完整原包，核对数据找回方案"),
        ("can_import_legacy_data", "import_legacy_reason", "可选择旧工作台目录，审查数据导入方案"),
    ):
        if release.get(capability) is True:
            lines.append(positive)
        elif release.get(reason):
            raw = str(release[reason])
            translated = {
                "trusted_fresh_inventory_unavailable": "没有可信的安装时程序清单，不能自动授权删除",
                "program_bytes_or_inventory_changed": "程序内容或清单已变化，不能按旧范围删除",
                "unrecorded_missing_or_interrupted_removal": (
                    "有文件缺失或阶段未记录，需先核实，未自动续删"
                ),
                "verified_remaining_programs": "剩余范围已核验，需要新的明确确认",
                "ownership_or_current_bytes_unverified": (
                    "程序归属、当前文件或路径无法核实，已停止自动移除"
                ),
            }.get(raw)
            lines.append(
                translated
                or (
                    raw
                    if re.search(r"[\u4e00-\u9fff]", raw)
                    else "当前条件未满足，请查看操作记录与详情"
                )
            )
    if ownership.get("state") == "partial":
        lines.append("未自动继续删除。需要重新核对剩余范围，并再次明确确认。")
    return "。".join(lines)


def workbench_url(status: dict[str, Any]) -> str | None:
    runtime = status.get("runtime", {})
    if runtime.get("state") != "running":
        return None
    value = runtime.get("url")
    if not isinstance(value, str):
        raise ValueError("运行中的工作台没有提供已核对的本机地址。")
    parsed = urlsplit(value)
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or parsed.port is None
        or not 1 <= parsed.port <= 65535
        or runtime.get("version") != version_name(status.get("active_release"))
    ):
        raise ValueError("工作台的本机地址或实际版本与当前选择不一致，未打开浏览器。")
    return value


def checked_status(value: object) -> dict[str, Any]:
    if (
        not isinstance(value, dict)
        or type(value.get("revision")) is not int
        or value["revision"] < 0
        or not isinstance(value.get("releases"), list)
        or not isinstance(value.get("retained_versions"), list)
        or not isinstance(value.get("operations"), list)
        or value.get("ready_for_user_acceptance") is not False
        or not isinstance(value.get("runtime"), dict)
        or value["runtime"].get("state") not in {"stopped", "running", "unowned_pending", "failed"}
        or any(not isinstance(item, dict) for item in value["releases"])
    ):
        raise ValueError("版本管理状态不完整；请重新读取，未执行任何新操作。")
    identities = [item.get("release_id") for item in value["releases"]]
    if (
        any(not isinstance(identity, str) or not identity for identity in identities)
        or len(identities) != len(set(identities))
        or any(
            not isinstance(item.get("package"), dict)
            or not isinstance(item["package"].get("version"), str)
            for item in value["releases"]
        )
    ):
        raise ValueError("实际版本目录不完整或重复，未开放确认。")
    active = value.get("active_release")
    if active is not None and (
        not isinstance(active, dict) or active.get("release_id") not in identities
    ):
        raise ValueError("当前版本不在已登记版本中，需重新核对。")
    if any(
        ("can_import_legacy_data" in item or "import_legacy_reason" in item)
        and (
            type(item.get("can_import_legacy_data")) is not bool
            or "import_legacy_reason" not in item
            or (
                item["import_legacy_reason"] is not None
                and not isinstance(item["import_legacy_reason"], str)
            )
        )
        for item in value["releases"]
    ):
        raise ValueError("旧工作台数据导入条件不完整，未开放确认。")
    if value["runtime"]["state"] == "running":
        workbench_url(value)
    return copy.deepcopy(value)


def _checked_legacy_import(value: object) -> None:
    fields = {
        "schema_version",
        "source_path",
        "source_format",
        "producer_version",
        "source_sha256",
        "file_count",
        "total_bytes",
        "acceptance_schema",
        "record_counts",
        "external_paths_followed",
        "normal_stop_snapshot",
        "source_modified",
        "tasks_automatically_started",
    }
    if (
        not isinstance(value, dict)
        or set(value) != fields
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or not isinstance(value.get("source_path"), str)
        or not value["source_path"].strip()
        or value.get("source_format") != "recognized_preview_workspace"
        or value.get("producer_version") is not None
        or not isinstance(value.get("source_sha256"), str)
        or re.fullmatch(r"[0-9a-f]{64}", value["source_sha256"]) is None
        or any(
            type(value.get(field)) is not int or value[field] < 0
            for field in ("file_count", "total_bytes")
        )
        or (
            value.get("acceptance_schema") is not None
            and (
                type(value["acceptance_schema"]) is not int
                or value["acceptance_schema"] not in {1, 2}
            )
        )
        or any(
            value.get(field) is not False
            for field in (
                "external_paths_followed",
                "normal_stop_snapshot",
                "source_modified",
                "tasks_automatically_started",
            )
        )
    ):
        raise ValueError("旧工作台来源、范围或保留说明不完整，未开放确认。")
    counts = value["record_counts"]
    if (
        not isinstance(counts, dict)
        or set(counts) != {"tasks", "completed_tasks", "ledgers"}
        or any(type(count) is not int or count < 0 for count in counts.values())
        or counts["completed_tasks"] > counts["tasks"]
    ):
        raise ValueError("旧工作台记录数量尚未核实，未开放确认。")


def checked_plan(value: object, status: dict[str, Any]) -> dict[str, Any]:
    if (
        not isinstance(value, dict)
        or value.get("action") not in _ACTIONS
        or not isinstance(value.get("token"), str)
        or re.fullmatch(r"[0-9a-f]{32}", value["token"]) is None
        or type(value.get("expected_revision")) is not int
        or value["expected_revision"] != status["revision"]
        or value.get("ready_for_user_acceptance") is not False
        or value.get("scope") != "managed_project_owned_preview"
        or not isinstance(value.get("retained_workspace_ids"), list)
        or not isinstance(value.get("target_release"), dict)
        or not isinstance(value["target_release"].get("package"), dict)
        or not isinstance(value["target_release"]["package"].get("version"), str)
    ):
        raise ValueError("方案已经变化或不完整，刚才的确认已失效；请重新选择操作。")
    active = status.get("active_release")
    source = value.get("source_release")
    if (source or {}).get("release_id") != (active or {}).get("release_id"):
        raise ValueError("方案的原版本与当前版本不同，请重新选择操作。")
    if value.get("source_workspace_id") != (status.get("active_workspace") or {}).get(
        "workspace_id"
    ):
        raise ValueError("方案的数据代际已经变化，请重新选择操作。")
    recovery = value.get("recovery_mode", "none")
    if recovery not in {"none", "restore_saved_version_preserve_failed_generation"}:
        raise ValueError("故障恢复方式未知，未开放确认。")
    if recovery != "none" and (
        value["action"] not in {"switch_release", "reinstall"}
        or value.get("source_generation_verified_for_copy") is not False
        or value.get("return_to_failed_version_ready") is not False
        or value.get("preserved_failed_workspace_id") != value.get("source_workspace_id")
        or not value.get("restore_snapshot_id")
    ):
        raise ValueError("故障代际保留或快照恢复说明不完整，请重新核对。")
    if value["action"] == "import_legacy_data":
        _checked_legacy_import(value.get("legacy_import"))
        target = next(
            (
                item
                for item in status["releases"]
                if item["release_id"] == value["target_release"].get("release_id")
            ),
            None,
        )
        if (
            target is None
            or target.get("installed") is not True
            or target.get("integrity_state") != "valid"
            or target.get("can_import_legacy_data") is not True
            or value["target_release"].get("installed") is not True
            or value["target_release"].get("integrity_state") != "valid"
            or value.get("new_installation_attempt") is not False
            or value.get("restore_snapshot_id") is not None
            or recovery != "none"
        ):
            raise ValueError("旧数据导入目标或复制方式已变化，未开放确认。")
    if value["action"] in {"remove_program", "reinstall"}:
        retained_data, materials = value.get("retained_data"), value.get("retained_materials")
        if (
            type(value.get("snapshot_before_removal")) is not bool
            or type(value.get("data_restore_required")) is not bool
            or not isinstance(retained_data, list)
            or any(
                not isinstance(row, dict)
                or not isinstance(row.get("workspace_id"), str)
                or type(row.get("data_directory_available")) is not bool
                or (
                    row["data_directory_available"] is True
                    and (not isinstance(row.get("data_path"), str) or not row["data_path"])
                )
                or (row["data_directory_available"] is False and row.get("data_path") is not None)
                for row in retained_data
            )
            or not isinstance(materials, list)
            or any(not isinstance(path, str) or not path for path in materials)
        ):
            raise ValueError("程序维护的保留范围不完整，未开放确认。")
        if value["action"] == "remove_program":
            removal = value.get("program_removal")
            if (
                not isinstance(removal, dict)
                or not isinstance(removal.get("program_root"), str)
                or not removal["program_root"]
                or any(
                    type(removal.get(field)) is not int or removal[field] < 0
                    for field in ("remaining_files", "remaining_bytes", "removal_revision")
                )
                or value.get("program_removal_mode")
                not in {"normal_snapshot", "preserve_failed_generation", "inactive_preserved"}
                or value["snapshot_before_removal"]
                is not (value.get("program_removal_mode") == "normal_snapshot")
            ):
                raise ValueError("实际程序删除范围尚未核实，未开放确认。")
        elif (
            value.get("program_removal") is not None
            or not isinstance(value.get("reinstall_of_release_id"), str)
            or not value.get("restore_snapshot_id")
            or value.get("data_restore_required") is not True
            or value["target_release"].get("release_id") == value["reinstall_of_release_id"]
        ):
            raise ValueError("原安装、全新目录或同代码恢复快照不完整，未开放确认。")
    return copy.deepcopy(value)


def needs_new_installation(plan: dict[str, Any]) -> bool:
    target = plan["target_release"]
    return plan["action"] in {"install_and_switch", "switch_release", "start"} and (
        target.get("integrity_state") == "invalid"
        or target.get("installation_state") in {"failed", "invalid"}
    )


def uses_private_offline_dependencies(plan: dict[str, Any]) -> bool:
    binding = plan.get("private_installation")
    runtime = binding.get("runtime") if isinstance(binding, dict) else None
    return isinstance(runtime, dict) and runtime.get("mode") == "private_runtime_offline"


def idle_description(
    status: dict[str, Any],
    *,
    builtin_package: bool = False,
    status_current: bool = True,
    busy: bool = False,
) -> str:
    guidance = "选择 ZIP 可查看安装方案；选择已保存版本可查看回退或返回方案。\n"
    if builtin_package:
        active = status.get("active_release") or {}
        runtime = status.get("runtime") or {}
        can_stop = runtime.get("can_stop", runtime.get("state") == "running") is True
        stopped = runtime.get("state") in {"stopped", "failed"} and not can_stop
        if busy:
            guidance = "请等待当前操作完成，再核对状态并选择下一步。\n"
        elif not status_current:
            guidance = "当前状态尚未核实，请先点击“重新读取”，再按实际状态选择操作。\n"
        elif runtime.get("state") == "running":
            guidance = "点击“打开当前工作台”可返回已启动的工作台。\n"
        elif can_stop:
            guidance = "当前工作台尚未完全停止，请先查看状态并使用“正常停止”。\n"
        elif not stopped:
            guidance = "请先确认原工作台已正常退出，再点击“重新读取”核实当前状态。\n"
        elif (
            active.get("installed") is True
            and active.get("integrity_state") != "invalid"
            and (active.get("program_ownership") or {}).get("state")
            not in {"removed", "partial", "unknown"}
        ):
            guidance = "当前版本已安装。点击“启动工作台”并确认，可继续查看保留的记录。\n"
        elif active:
            guidance = (
                "当前版本尚未通过安装与程序归属核验，请先点击“重新读取”并查看版本与操作记录，"
                "再按实际状态选择操作。\n"
            )
        else:
            guidance = (
                "点击“审查内置离线安装”，核对方案后确认安装，无需另找 ZIP。\n"
                "安装完成后，再点击“启动工作台”并确认。\n"
            )
    return (
        "尚未确认任何操作。\n\n" + guidance + "开始前请结束工作台中的任务，再使用“正常停止”。\n"
        "安装失败时原失败目录保留，可明确选择重新安装到新目录。\n"
        "移除只针对已核验的所选版本程序；查看方案中的保留位置与数据找回条件。\n"
        "导入旧数据时先正常关闭旧工作台，再选中健康的已安装版本，选择旧数据目录审查。"
    )


def plan_description(plan: dict[str, Any], status: dict[str, Any]) -> str:
    source, target = version_name(plan.get("source_release")), version_name(plan["target_release"])
    action = plan["action"]
    same_code = bool(plan["target_release"].get("same_code_as"))
    recovery = plan.get("recovery_mode", "none") != "none"
    heading = {
        "install_and_switch": "重新安装同一版本到新目录" if same_code else "安装并切换版本",
        "switch_release": "故障恢复到已保存版本" if recovery else "切换到已保存的版本",
        "start": "启动当前工作台",
        "stop": "正常停止当前工作台",
        "remove_program": "卸载所选版本已安装的程序，保留安装材料和数据",
        "reinstall": "重新安装并找回数据",
        "import_legacy_data": "导入旧工作台数据",
    }[action]
    lines = [
        heading
        + "："
        + (
            target
            if action in {"start", "stop", "remove_program", "reinstall", "import_legacy_data"}
            else source + " → " + target
        )
    ]
    if action in {"install_and_switch", "switch_release", "reinstall"} and (
        uses_private_offline_dependencies(plan)
    ):
        lines.append("本次使用已核验的本地运行时和离线依赖，安装无需联网。")
    if action in {"install_and_switch", "switch_release"}:
        workspace = status.get("active_workspace") or {}
        if workspace.get("workspace_id"):
            lines.append("当前数据代际：" + short_identity(workspace["workspace_id"]))
            if workspace.get("data_path"):
                lines.append("当前数据位置：" + str(workspace["data_path"]))
        if plan.get("restore_snapshot_id"):
            lines.append(
                "恢复来源：已保存快照 "
                + short_identity(plan["restore_snapshot_id"])
                + "；将创建新的可写工作副本。"
            )
        else:
            lines.append("将为目标版本准备独立的数据工作副本；不会直接让旧版读取新代际。")
        retained = plan["retained_workspace_ids"]
        if retained:
            lines.append(
                "明确保留的数据代际：" + "、".join(short_identity(item) for item in retained)
            )
        if recovery:
            lines.append(
                "故障代际 "
                + short_identity(plan["preserved_failed_workspace_id"])
                + " 仅在原位置保留，尚未核验；本次不复制、不迁移，也不为其生成正常快照。"
            )
            lines.append(
                "只恢复目标版本的已验证快照；返回故障版本尚未就绪，不能把保留当作可恢复证明。"
            )
        else:
            lines.append("新版本增加的记录继续留在其原代际；返回该版本后可继续查看。")
        lines.append("切换不会恢复旧任务的自动运行。完成后请另行启动工作台。")
        if same_code:
            lines.append("这是相同代码的重新安装，不是版本升级；原失败目录与日志保留。")
        if plan["target_release"].get("integrity_state") == "invalid":
            lines.append(
                "同包旧安装目录的文件核对失败，不能复用；请明确选择“重新安装同一版本到新目录”。"
            )
        elif needs_new_installation(plan):
            lines.append(
                "此安装目录保留了先前失败，不能原地重试；请明确选择“重新安装同一版本到新目录”。"
            )
    elif action == "import_legacy_data":
        legacy = plan["legacy_import"]
        counts = legacy["record_counts"]
        lines.extend(
            (
                "目标安装：" + short_identity(plan["target_release"].get("release_id")),
                "旧数据目录：" + legacy["source_path"],
                "已识别旧工作台数据格式；来源程序版本尚未证明。",
                f"已核对 {legacy['file_count']:,} 个文件，共 {legacy['total_bytes']:,} 字节。",
                f"历史任务 {counts['tasks']:,} 项，其中完成 {counts['completed_tasks']:,} 项；"
                f"验收记录组 {counts['ledgers']:,} 个。",
                "验收记录格式："
                + (
                    str(legacy["acceptance_schema"])
                    if legacy["acceptance_schema"] is not None
                    else "未发现验收数据库"
                )
                + "；数据格式不证明来源程序版本。",
                "将所选旧目录复制到新的数据代际，再切换到目标版本；不合并覆盖现有代际。",
                "旧目录与现有管理器数据保留，原目录不会被修改。",
                "请先正常关闭旧工作台。本次导入不是原版正常快照，不证明原版正常退出。",
                "不跟随外部素材路径复制录像或其他文件；路径仅作为原有记录保留。",
                "旧任务不会自动继续；完成后保持停止，请另行启动工作台。",
                "确认时重新核对来源；目录变化会使方案作废，需重新选择目录并审查。",
                "刷新或重开管理器不会自动导入。",
            )
        )
        if plan.get("source_workspace_id"):
            lines.append("现有数据代际继续保留：" + short_identity(plan["source_workspace_id"]))
    elif action in {"remove_program", "reinstall"}:
        lines.append("所选安装：" + short_identity(plan["target_release"].get("release_id")))
        if action == "remove_program":
            removal = plan["program_removal"]
            lines.extend(
                (
                    "实际删除范围：" + removal["program_root"],
                    f"本次核对的剩余程序：{removal['remaining_files']:,} 个文件，"
                    f"{removal['remaining_bytes']:,} 字节。",
                    "只移除此安装的独立运行环境（应用、独立解释器与依赖）。",
                    "管理器、共享 Python、其他版本和外部录像不在删除范围。",
                )
            )
            if type(removal.get("remaining_directories")) is int:
                lines.append(
                    f"同时移除已核验程序范围内的 {removal['remaining_directories']:,} 个目录。"
                )
            mode = plan["program_removal_mode"]
            if mode == "normal_snapshot":
                lines.append("先正常停止并核验退出，保存正常快照成功后，才移除程序。")
            elif mode == "preserve_failed_generation":
                lines.append("故障代际仅在原位置保留；本次不为其生成正常快照，不能保证可找回。")
            else:
                lines.append("所选安装当前未运行；其已有数据与快照保持原样。")
            if plan.get("restore_snapshot_id"):
                lines.append("已有正常恢复快照：" + short_identity(plan["restore_snapshot_id"]))
            elif plan["target_release"].get("can_reinstall") is True:
                lines.append("已有可用于找回数据的同代码正常快照；重新安装时会再核对具体来源。")
            elif not plan["snapshot_before_removal"]:
                lines.append("本方案未承诺自动找回；保留数据不代表已经具备自动找回条件。")
            lines.append("若锁定或异常导致部分完成，会保留实际阶段；重开不会自动继续删除。")
        else:
            if plan.get("source_release"):
                lines.append("当前版本 " + source + " → 找回数据后的 " + target + "。")
                lines.append("当前数据代际：" + short_identity(plan.get("source_workspace_id")))
                if not recovery:
                    lines.append(
                        "将先正常停止仍在运行的当前工作台并保留其正常快照，"
                        "再切换到找回数据后的版本；切换后保持停止。"
                    )
            lines.extend(
                (
                    "原安装：" + short_identity(plan["reinstall_of_release_id"]),
                    "恢复来源：同一代码的已验证正常快照 "
                    + short_identity(plan["restore_snapshot_id"]),
                    "使用完整匹配的原 ZIP，在全新目录安装并创建新的可写数据副本。",
                    "这是同一代码的数据找回，不是版本升级；原安装记录和保留数据不覆盖。",
                    "完成后需另行启动工作台，旧任务不会自动恢复。",
                )
            )
            if recovery:
                lines.append(
                    "当前故障代际 "
                    + short_identity(plan["preserved_failed_workspace_id"])
                    + " 仅原位保留；不复制、不迁移，也不为其生成正常快照。"
                )
        lines.append("数据位置与可用状态：")
        if plan["retained_data"]:
            lines.extend(
                "  代际 "
                + short_identity(row["workspace_id"])
                + " · "
                + (
                    row["data_path"]
                    if row["data_directory_available"]
                    else "原数据目录当前无法核验；保留登记不代表目录仍完整。"
                )
                for row in plan["retained_data"]
            )
        else:
            lines.append("  当前尚无已登记的数据工作副本。")
        lines.append("保留的安装材料：")
        lines.extend("  " + path for path in plan["retained_materials"])
        lines.append("所有快照、登记、安装及失败记录继续保留。")
    elif action == "start":
        lines.append("只启动当前版本和当前数据代际；握手核对成功后打开本机工作台。")
        lines.append("已有记录保持可读，旧任务不会自动恢复。")
    else:
        lines.append("只停止本管理器拥有且已核对的工作台，等待正常退出；不强制终止其他程序。")
    if plan.get("summary"):
        lines.append(str(plan["summary"]))
    if not needs_new_installation(plan):
        lines.append("请核对以上具体版本与数据；只有点击下方确认按钮才会执行。")
    return "\n".join(lines)


def confirmation_label(plan: dict[str, Any] | None, *, closing: bool = False) -> str:
    if plan is None:
        return "请先选择操作"
    if needs_new_installation(plan):
        return (
            "旧目录无效，请先选择新目录重装"
            if plan["target_release"].get("integrity_state") == "invalid"
            else "先前安装失败，请先选择新目录重装"
        )
    version = version_name(plan["target_release"])
    return {
        "install_and_switch": "确认重新安装同一版本到新目录"
        if plan["target_release"].get("same_code_as")
        else "确认安装并切换到 " + version,
        "switch_release": (
            "确认故障恢复到 " if plan.get("recovery_mode", "none") != "none" else "确认切换到 "
        )
        + version,
        "start": "确认启动 " + version,
        "stop": "确认正常停止并关闭" if closing else "确认正常停止",
        "remove_program": "确认卸载 " + version + " 程序，保留数据",
        "reinstall": "确认重新安装 " + version + " 并找回数据",
        "import_legacy_data": "确认导入旧数据并切换到 " + version,
    }[plan["action"]]


@dataclass
class Completion:
    identity: int
    kind: str
    value: Any = None
    error: BaseException | None = None
    recovered_status: dict[str, Any] | None = None


class SerialTasks:
    """Workers only enqueue results; Tk is touched exclusively by the caller of poll()."""

    def __init__(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="maple-manager")
        self._completed: queue.SimpleQueue[Completion] = queue.SimpleQueue()
        self._next = 0
        self.pending: int | None = None
        self.closed = False

    def submit(self, kind: str, operation: Callable[[], Completion]) -> int:
        if self.closed or self.pending is not None:
            raise RuntimeError("已有版本管理操作正在进行。")
        self._next += 1
        identity = self._next
        self.pending = identity

        def run() -> None:
            try:
                result = operation()
                result.identity, result.kind = identity, kind
            except BaseException as error:
                result = Completion(identity, kind, error=error)
            self._completed.put(result)

        self._pool.submit(run)
        return identity

    def poll(self) -> Completion | None:
        try:
            result = self._completed.get_nowait()
        except queue.Empty:
            return None
        if result.identity != self.pending:
            return None
        self.pending = None
        return result

    def close(self) -> None:
        if self.pending is not None:
            raise RuntimeError("操作尚未结束，不能关闭后台工作队列。")
        self.closed = True
        # Publishing a completion does not prove that its worker has released
        # the operation/exception frames. Join before disposing the owner UI.
        self._pool.shutdown(wait=True)


class ManagerController:
    def __init__(
        self,
        service: ManagerService,
        *,
        on_change: Callable[[], None] | None = None,
        open_browser: Callable[[str], Any] = webbrowser.open,
    ) -> None:
        self.service = service
        self.tasks = SerialTasks()
        self.on_change = on_change or (lambda: None)
        self.open_browser = open_browser
        self.ui_thread = threading.get_ident()
        self.status: dict[str, Any] | None = None
        self.status_current = False
        self.plan: dict[str, Any] | None = None
        self.selected_release_id = ""
        self.selected_zip: Path | None = None
        self.selected_zip_release_id = ""
        self.notice = "正在读取版本管理状态。"
        self.error = ""
        self.error_detail = ""
        self.busy_kind = ""
        self.closing_after_stop = False
        self.closed = False

    @property
    def busy(self) -> bool:
        return self.tasks.pending is not None

    def _changed(self) -> None:
        if threading.get_ident() != self.ui_thread:
            raise RuntimeError("界面状态只能在主线程更新。")
        self.on_change()

    def _submit(
        self, kind: str, operation: Callable[[], Any], *, notice: str | None = None
    ) -> bool:
        if self.busy or self.closed:
            return False
        self.plan = None
        self.error = self.error_detail = ""
        self.busy_kind = kind
        self.notice = _BUSY[kind] if notice is None else notice
        service = self.service

        def execute() -> Completion:
            try:
                return Completion(0, kind, value=operation())
            except BaseException as error:
                recovered = None
                if kind != "refresh":
                    try:
                        recovered = service.status()
                    except Exception:
                        pass
                return Completion(0, kind, error=error, recovered_status=recovered)

        self.tasks.submit(kind, execute)
        self._changed()
        return True

    def refresh(self) -> bool:
        self.closing_after_stop = False
        return self._submit("refresh", self.service.status)

    def _prepare(self, kind: str, operation: Callable[[], dict[str, Any]]) -> bool:
        if not self.status_current:
            return False
        status = self.service.status

        def prepare() -> tuple[dict[str, Any], dict[str, Any]]:
            plan = operation()
            return plan, status()

        return self._submit(kind, prepare)

    def prepare_import(self, path: Path, *, new_installation_attempt: bool = False) -> bool:
        if self.busy or not self.status_current:
            return False
        self.selected_zip = Path(path)
        self.selected_zip_release_id = ""
        self.closing_after_stop = False
        plan_import = self.service.plan_import
        selected = Path(path)
        return self._prepare(
            "retry" if new_installation_attempt else "import",
            lambda: plan_import(selected, new_installation_attempt=new_installation_attempt),
        )

    def retry_installation(self) -> bool:
        if self.selected_zip is None or not self.can_retry_installation():
            return False
        return self.prepare_import(self.selected_zip, new_installation_attempt=True)

    def can_retry_installation(self) -> bool:
        return bool(
            self.status_current
            and not self.busy
            and self.selected_zip is not None
            and any(
                release["release_id"] == self.selected_zip_release_id
                and release.get("installation_state") in {"failed", "invalid"}
                for release in (self.status or {}).get("releases", [])
            )
        )

    def select_release(self, identity: str) -> None:
        if self.busy:
            return
        if identity not in {item["release_id"] for item in (self.status or {}).get("releases", [])}:
            identity = ""
        if identity != self.selected_release_id:
            self.plan = None
            self.closing_after_stop = False
        self.selected_release_id = identity
        self._changed()

    def prepare_switch(self) -> bool:
        if not self.selected_release_id:
            return False
        self.closing_after_stop = False
        identity = self.selected_release_id
        plan_switch = self.service.plan_switch
        return self._prepare("switch", lambda: plan_switch(identity))

    def prepare_start(self) -> bool:
        self.closing_after_stop = False
        return self._prepare("start", self.service.plan_start)

    def prepare_stop(self, *, closing: bool = False) -> bool:
        self.closing_after_stop = closing
        return self._prepare("stop", self.service.plan_stop)

    def selected_release(self) -> dict[str, Any] | None:
        return next(
            (
                row
                for row in (self.status or {}).get("releases", [])
                if row["release_id"] == self.selected_release_id
            ),
            None,
        )

    def can_maintain(self, capability: str) -> bool:
        return bool(
            self.status_current
            and not self.busy
            and (self.selected_release() or {}).get(capability) is True
        )

    def prepare_remove_program(self) -> bool:
        if not self.can_maintain("can_remove_program"):
            return False
        identity = self.selected_release_id
        self.closing_after_stop = False
        plan_remove = self.service.plan_remove_program
        return self._prepare("remove_review", lambda: plan_remove(identity))

    def prepare_reinstall(self, path: Path) -> bool:
        if not self.can_maintain("can_reinstall"):
            return False
        identity, frozen_path = self.selected_release_id, Path(path)
        self.closing_after_stop = False
        plan_reinstall = self.service.plan_reinstall
        return self._prepare("reinstall_review", lambda: plan_reinstall(identity, frozen_path))

    def prepare_import_legacy(self, path: Path) -> bool:
        if not self.can_maintain("can_import_legacy_data"):
            return False
        identity, frozen_path = self.selected_release_id, Path(path).absolute()
        self.closing_after_stop = False
        plan_import = self.service.plan_import_legacy

        def prepare() -> dict[str, Any]:
            plan = plan_import(identity, frozen_path)
            if (
                not isinstance(plan, dict)
                or plan.get("action") != "import_legacy_data"
                or not isinstance(plan.get("target_release"), dict)
                or plan["target_release"].get("release_id") != identity
                or not isinstance(plan.get("legacy_import"), dict)
                or plan["legacy_import"].get("source_path") != str(frozen_path)
            ):
                raise ValueError("导入方案与所选旧目录或目标版本不符，未开放确认。")
            return plan

        return self._prepare("legacy_import_review", prepare)

    def cancel_plan(self) -> None:
        if self.busy:
            return
        self.plan = None
        self.closing_after_stop = False
        self.notice = "已取消本次方案，没有执行该方案。已完成阶段与历史记录保持原样。"
        self._changed()

    def confirm(self) -> bool:
        if self.busy or self.plan is None or not self.status_current or self.status is None:
            return False
        try:
            plan = checked_plan(self.plan, self.status)
            if needs_new_installation(plan):
                raise ValueError("旧安装目录未完成核验，请明确选择重新安装到新目录。")
        except ValueError as error:
            self._fail(error)
            self._changed()
            return False
        action, token, revision = plan["action"], plan["token"], plan["expected_revision"]
        close_after = self.closing_after_stop and action == "stop"
        kind = "commit_" + action if action in {"start", "stop"} else action
        notice = None
        if uses_private_offline_dependencies(plan):
            notice = {
                "install_and_switch": "正在使用本地离线依赖安装独立环境并切换，无需联网…",
                "reinstall": "正在使用本地离线依赖重新安装并找回数据，无需联网…",
            }.get(action)
        method = getattr(
            self.service, "import_legacy" if action == "import_legacy_data" else action
        )
        close_service = self.service.close

        def commit() -> dict[str, Any]:
            value = method(token, revision)
            if close_after:
                close_service()
            return {
                "status": value,
                "close_after": close_after,
                "action": action,
                "target_release_id": plan["target_release"].get("release_id"),
                "source_workspace_id": plan.get("source_workspace_id"),
                "retained_workspace_ids": plan["retained_workspace_ids"],
            }

        return self._submit(kind, commit, notice=notice)

    def _set_status(self, value: object) -> None:
        status = checked_status(value)
        if self.status is not None and status["revision"] < self.status["revision"]:
            raise ValueError("收到过期版本状态，旧确认已失效；请重新读取。")
        self.status = status
        self.status_current = True
        identities = {item["release_id"] for item in status["releases"]}
        if self.selected_release_id not in identities:
            self.selected_release_id = ""

    def _fail(self, error: BaseException) -> None:
        self.plan = None
        self.closing_after_stop = False
        self.error_detail = type(error).__name__ + ": " + str(error)
        name = type(error).__name__
        if name == "ManagerBusy":
            self.error = "仍有任务、进程或管理操作未结束。请核对当前状态，再明确选择操作。"
        elif name == "ManagerConflict":
            self.error = "版本、数据或运行状态已变化，旧确认已作废。请重新读取并选择操作。"
        else:
            message = str(error)
            self.error = (
                "本次操作未完成：" + message
                if len(message) <= 180 and re.search(r"[\u4e00-\u9fff]", message)
                else "本次操作未完成。请打开“操作记录与详情”查看具体原因和已完成阶段。"
            )
        self.notice = "没有自动重试。请以当前实际状态为准；错误详情与原失败记录保留。"

    def poll(self) -> bool:
        result = self.tasks.poll()
        if result is None:
            return False
        self.busy_kind = ""
        if result.error is not None:
            self.status_current = False
            if result.recovered_status is not None:
                try:
                    self._set_status(result.recovered_status)
                except ValueError:
                    pass
            self._fail(result.error)
        else:
            try:
                if result.kind == "refresh":
                    self._set_status(result.value)
                    self.notice = "已读取实际状态。选择版本或安装包后，先查看具体操作方案。"
                elif result.kind == "open":
                    self._set_status(result.value)
                    address = workbench_url(self.status)
                    if address is None:
                        self.notice = "当前没有已核对且正在运行的工作台，未打开旧地址。"
                    else:
                        try:
                            if self.open_browser(address) is False:
                                self.notice = (
                                    "当前工作台已核对。浏览器未打开，可使用显示的本机地址。"
                                )
                            else:
                                self.notice = "当前工作台已重新核对，已请求浏览器打开本机地址。"
                        except Exception as error:
                            self.notice = "当前工作台已核对，但浏览器未打开；可使用显示的本机地址。"
                            self.error_detail = str(error)
                elif result.kind in {
                    "import",
                    "retry",
                    "switch",
                    "start",
                    "stop",
                    "remove_review",
                    "reinstall_review",
                    "legacy_import_review",
                }:
                    plan, status = result.value
                    self._set_status(status)
                    self.plan = checked_plan(plan, self.status)
                    if result.kind in {"import", "retry"}:
                        self.selected_zip_release_id = self.plan["target_release"]["release_id"]
                    self.notice = "方案已准备，请核对版本与数据；尚未执行确认操作。"
                elif result.kind == "close":
                    self.closed = True
                else:
                    self._set_status(result.value["status"])
                    self.closed = result.value["close_after"]
                    action = result.value["action"]
                    self.closing_after_stop = False
                    if action == "remove_program":
                        target = next(
                            (
                                row
                                for row in self.status["releases"]
                                if row["release_id"] == result.value["target_release_id"]
                            ),
                            None,
                        )
                        if ((target or {}).get("program_ownership") or {}).get(
                            "state"
                        ) != "removed":
                            raise ValueError("程序移除尚未完整结束，请查看实际状态；未自动继续。")
                    if action == "import_legacy_data":
                        active = self.status.get("active_release") or {}
                        workspace = self.status.get("active_workspace") or {}
                        identity = workspace.get("workspace_id")
                        if (
                            active.get("release_id") != result.value["target_release_id"]
                            or active.get("installed") is not True
                            or active.get("integrity_state") != "valid"
                            or not isinstance(identity, str)
                            or not identity
                            or identity == result.value["source_workspace_id"]
                            or identity in result.value["retained_workspace_ids"]
                            or self.status["runtime"]["state"] != "stopped"
                        ):
                            raise ValueError(
                                "旧数据导入尚未核实新的停止代际，请查看实际状态；未自动重试。"
                            )
                    self.notice = {
                        "install_and_switch": "安装与切换已完成。数据代际如下；请另行启动工作台。",
                        "switch_release": (
                            "已切换到选定版本的新工作副本。保留记录如下，旧任务未恢复。"
                        ),
                        "start": "工作台已启动并核对归属；已请求浏览器打开本机地址。",
                        "stop": "工作台已正常停止。可以更新、回退或关闭管理器。",
                        "remove_program": (
                            "所选版本的程序已卸载。安装材料、数据与记录已保留；不会自动启动或续删。"
                        ),
                        "reinstall": (
                            "已在新目录安装并找回同代码正常快照中的数据。请另行启动，旧任务未恢复。"
                        ),
                        "import_legacy_data": (
                            "旧工作台数据已导入新的工作副本。原目录与现有管理器数据保留；"
                            "请另行启动工作台，旧任务未恢复。"
                        ),
                    }[action]
                    if action == "start":
                        address = workbench_url(self.status)
                        if address is None:
                            raise ValueError("启动尚未得到可用工作台地址，未打开浏览器。")
                        try:
                            if self.open_browser(address) is False:
                                self.notice = (
                                    "工作台已启动。浏览器未自动打开，可点击“打开当前工作台”。"
                                )
                        except Exception as error:
                            self.notice = "工作台已启动，但浏览器未打开；可使用下方本机地址。"
                            self.error_detail = str(error)
            except (ValueError, TypeError, KeyError) as error:
                self._fail(error)
        if self.closed:
            self.tasks.close()
        self._changed()
        return True

    def open_current(self) -> bool:
        if not self.status_current or self.status is None or self.busy:
            return False
        if self.status["runtime"]["state"] != "running":
            return False
        return self._submit("open", self.service.status)

    def request_close(self) -> bool:
        if self.busy:
            self.notice = "操作正在进行，请等待结果。管理器会继续响应，不会强行中断安装或数据复制。"
            self._changed()
            return False
        state = (self.status or {}).get("runtime", {}).get("state")
        runtime = (self.status or {}).get("runtime", {})
        if state == "running" or runtime.get("can_stop") is True:
            return self.prepare_stop(closing=True)
        if state == "unowned_pending":
            self.notice = "尚有归属未核实的旧进程。请重新读取并等待其退出；不会强制关闭它。"
            self._changed()
            return False
        return self._submit("close", self.service.close)


def _fit_window_frame(
    frame: tuple[int, int, int, int],
    client: tuple[int, int, int, int],
    work: tuple[int, int, int, int],
    minimum: tuple[int, int],
) -> tuple[int, int, int, int]:
    """Fit one decorated window, using only one native screen coordinate space."""
    for rectangle in (frame, client, work):
        if (
            len(rectangle) != 4
            or any(type(value) is not int for value in rectangle)
            or rectangle[2] <= rectangle[0]
            or rectangle[3] <= rectangle[1]
        ):
            raise ValueError("无法核实窗口与显示器工作区的实际范围。")
    if (
        len(minimum) != 2
        or any(type(value) is not int or value <= 0 for value in minimum)
        or not (
            frame[0] <= client[0] < client[2] <= frame[2]
            and frame[1] <= client[1] < client[3] <= frame[3]
        )
    ):
        raise ValueError("无法核实窗口的可读尺寸与边框。")
    border_width = frame[2] - frame[0] - (client[2] - client[0])
    border_height = frame[3] - frame[1] - (client[3] - client[1])
    work_width, work_height = work[2] - work[0], work[3] - work[1]
    if work_width - border_width < minimum[0] or work_height - border_height < minimum[1]:
        raise ValueError(
            f"当前显示器工作区不足以完整显示至少 {minimum[0]}×{minimum[1]} 的界面。"
            "请调整屏幕分辨率、显示缩放或任务栏后重新打开。"
        )
    width = min(max(frame[2] - frame[0], minimum[0] + border_width), work_width)
    height = min(max(frame[3] - frame[1], minimum[1] + border_height), work_height)
    left = min(max(frame[0], work[0]), work[2] - width)
    top = min(max(frame[1], work[1]), work[3] - height)
    return left, top, left + width, top + height


def _place_windows_window(root: Any) -> None:
    """Place our mapped frame once; never mix DWM physical and Tk/DPI coordinates."""
    import ctypes
    from ctypes import wintypes

    class MonitorInfo(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("monitor", wintypes.RECT),
            ("work", wintypes.RECT),
            ("flags", wintypes.DWORD),
        ]

    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user.GetAncestor.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowThreadProcessId.restype = wintypes.DWORD
    user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.GetWindowRect.restype = wintypes.BOOL
    user.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.GetClientRect.restype = wintypes.BOOL
    user.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user.ClientToScreen.restype = wintypes.BOOL
    user.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user.MonitorFromWindow.restype = wintypes.HANDLE
    user.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
    user.GetMonitorInfoW.restype = wintypes.BOOL
    user.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user.SetWindowPos.restype = wintypes.BOOL
    root.update_idletasks()
    hwnd = user.GetAncestor(root.winfo_id(), 2)  # GA_ROOT is the decorated Tk wrapper.
    pid = wintypes.DWORD()
    if (
        not hwnd
        or user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) != threading.get_native_id()
        or pid.value != os.getpid()
    ):
        raise RuntimeError("窗口位置只能由创建此窗口的主线程设置。")

    def geometry():
        frame, client, origin = wintypes.RECT(), wintypes.RECT(), wintypes.POINT()
        info = MonitorInfo()
        info.size = ctypes.sizeof(info)
        monitor = user.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST.
        if not (
            user.GetWindowRect(hwnd, ctypes.byref(frame))
            and user.GetClientRect(hwnd, ctypes.byref(client))
            and user.ClientToScreen(hwnd, ctypes.byref(origin))
            and monitor
            and user.GetMonitorInfoW(monitor, ctypes.byref(info))
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return (
            (frame.left, frame.top, frame.right, frame.bottom),
            (origin.x, origin.y, origin.x + client.right, origin.y + client.bottom),
            (info.work.left, info.work.top, info.work.right, info.work.bottom),
        )

    minimum = root.minsize()
    frame, client, work = geometry()
    target = _fit_window_frame(frame, client, work, minimum)
    if target != frame:
        # Signed desktop coordinates also work on monitors left of/above the
        # primary one; Tk's negative geometry offsets instead anchor far edges.
        if not user.SetWindowPos(
            hwnd,
            None,
            target[0],
            target[1],
            target[2] - target[0],
            target[3] - target[1],
            0x0004 | 0x0010 | 0x0200,  # NOZORDER | NOACTIVATE | NOOWNERZORDER.
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        root.update_idletasks()
    actual, client, work = geometry()
    if _fit_window_frame(actual, client, work, minimum) != actual:
        raise RuntimeError("窗口未能完整放入当前显示器工作区，请调整显示设置后重新打开。")


class VersionManagerWindow:
    """Real ttk window.  The only injected native-test seams are service and browser opening."""

    def __init__(
        self,
        root: Any,
        service: ManagerService,
        *,
        open_browser: Callable[[str], Any] = webbrowser.open,
        builtin_package: Path | None = None,
    ) -> None:
        import tkinter as tk
        from tkinter import filedialog, ttk

        self.root, self.tk, self.ttk, self.filedialog = root, tk, ttk, filedialog
        self.builtin_package = Path(builtin_package) if builtin_package is not None else None
        if self.builtin_package is not None and not self.builtin_package.is_absolute():
            raise ValueError("内置安装包必须使用已核验的绝对路径。")
        self._disposed = False
        self._poll_after: str | None = None
        self._placement_map_binding: str | None = None
        self._placement_attempted = False
        self._placement_error: str | None = None
        self.controller = ManagerController(
            service, on_change=self.render, open_browser=open_browser
        )
        self._rendering = False
        self._table_rows: tuple[Any, ...] = ()
        try:
            self._build()
            self.root.protocol("WM_DELETE_WINDOW", self.request_close)
            self._poll_after = self.root.after(80, self._poll)
            self.controller.refresh()
        except BaseException:
            try:
                self._clear_placement_binding()
            except tk.TclError:
                pass  # An already-destroyed root has released its Tcl commands.
            raise

    def _build(self) -> None:
        ttk, tk, root = self.ttk, self.tk, self.root
        root.title("Maple Vision · 备份与版本")
        width, height = (
            min(1080, root.winfo_screenwidth() - 60),
            min(780, root.winfo_screenheight() - 90),
        )
        root.geometry(f"{max(840, width)}x{max(600, height)}")
        root.minsize(840, 600)
        style = ttk.Style(root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Title.TLabel", font=("Segoe UI", 19, "bold"))
        style.configure("Heading.TLabel", font=("Segoe UI", 11, "bold"))
        style.configure("Status.TLabel", foreground="#25495b")
        style.configure("Error.TLabel", foreground="#9b2525")
        style.configure("Treeview", rowheight=28)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        page = ttk.Frame(root, padding=(20, 16))
        page.grid(sticky="nsew")
        page.columnconfigure(0, weight=1)
        page.rowconfigure(3, weight=1)
        title = ttk.Frame(page)
        title.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        title.columnconfigure(0, weight=1)
        ttk.Label(title, text="备份与版本", style="Title.TLabel").grid(sticky="w")
        ttk.Label(
            title, text="每个版本独立安装；保留数据，切换不恢复旧任务。", style="Status.TLabel"
        ).grid(row=1, sticky="w", pady=(4, 0))
        ttk.Label(title, text="工程预览 · 统一用户验收尚未开放").grid(row=0, column=1, sticky="e")

        summary = ttk.LabelFrame(page, text="当前实际状态", padding=12)
        summary.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        summary.columnconfigure(0, weight=1)
        self.current_var, self.runtime_var, self.workspace_var = (
            tk.StringVar(master=root) for _ in range(3)
        )
        ttk.Label(summary, textvariable=self.current_var, style="Heading.TLabel").grid(sticky="w")
        ttk.Label(summary, textvariable=self.runtime_var).grid(row=1, sticky="w", pady=(4, 0))
        workspace_label = ttk.Label(summary, textvariable=self.workspace_var, wraplength=970)
        workspace_label.grid(row=2, sticky="w", pady=(4, 0))
        summary.bind(
            "<Configure>",
            lambda event: workspace_label.configure(wraplength=max(300, event.width - 30)),
        )

        controls = ttk.Frame(page)
        controls.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        self.choose_button = ttk.Button(
            controls,
            text="审查内置离线安装" if self.builtin_package is not None else "选择安装包（ZIP）",
            command=self.choose_zip,
        )
        self.start_button = ttk.Button(
            controls, text="启动工作台", command=self.controller.prepare_start
        )
        self.stop_button = ttk.Button(
            controls, text="正常停止", command=self.controller.prepare_stop
        )
        self.open_button = ttk.Button(
            controls, text="打开当前工作台", command=self.controller.open_current
        )
        self.refresh_button = ttk.Button(controls, text="重新读取", command=self.controller.refresh)
        for column, button in enumerate(
            (
                self.choose_button,
                self.start_button,
                self.stop_button,
                self.open_button,
                self.refresh_button,
            )
        ):
            button.grid(row=0, column=column, padx=(0, 8))

        body_viewport = ttk.Frame(page)
        body_viewport.grid(row=3, column=0, sticky="nsew", pady=(0, 10))
        body_viewport.columnconfigure(0, weight=1)
        body_viewport.rowconfigure(0, weight=1)
        self.body_canvas = tk.Canvas(
            body_viewport,
            highlightthickness=0,
            borderwidth=0,
            background=style.lookup("TFrame", "background") or root.cget("background"),
        )
        self.body_canvas.grid(row=0, column=0, sticky="nsew")
        body_scroll = ttk.Scrollbar(
            body_viewport, orient="vertical", command=self.body_canvas.yview
        )
        body_scroll.grid(row=0, column=1, sticky="ns")
        self.body_canvas.configure(yscrollcommand=body_scroll.set)
        self.body_content = ttk.Frame(self.body_canvas)
        self.body_content.columnconfigure(0, weight=1)
        self.body_content.rowconfigure(0, weight=1)
        self.body_content.rowconfigure(1, weight=2)
        body_window = self.body_canvas.create_window((0, 0), window=self.body_content, anchor="nw")

        self.body_canvas.bind(
            "<Configure>",
            lambda event: self.body_canvas.itemconfigure(body_window, width=event.width),
        )
        self.body_content.bind(
            "<Configure>",
            lambda _event: self.body_canvas.configure(
                scrollregion=self.body_canvas.bbox(body_window)
            ),
        )
        versions = ttk.LabelFrame(self.body_content, text="已保存版本与数据", padding=10)
        versions.grid(row=0, column=0, sticky="nsew", pady=(0, 10))
        versions.columnconfigure(0, weight=1)
        versions.rowconfigure(1, weight=1)
        ttk.Label(
            versions,
            text="选择具体版本，再查看切换方案。返回新版本后可查看此前保留的新增记录。",
            wraplength=960,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        self.version_table = ttk.Treeview(
            versions,
            columns=("version", "installation", "role", "data"),
            show="headings",
            height=3,
            selectmode="browse",
        )
        for name, title, width in (
            ("version", "实际版本", 130),
            ("installation", "安装状态", 145),
            ("role", "用途", 180),
            ("data", "保留数据代际 / 快照", 340),
        ):
            self.version_table.heading(name, text=title)
            self.version_table.column(name, width=width, minwidth=100, stretch=name == "data")
        self.version_table.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(versions, orient="vertical", command=self.version_table.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        self.version_table.configure(yscrollcommand=scroll.set)
        self.version_table.bind("<<TreeviewSelect>>", self._version_selected)
        actions = ttk.Frame(versions)
        actions.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self.switch_button = ttk.Button(
            actions, text="查看所选版本切换方案", command=self.controller.prepare_switch
        )
        self.switch_button.grid(row=0, column=0, sticky="w")
        self.retry_button = ttk.Button(
            actions, text="重新安装同一版本到新目录", command=self.controller.retry_installation
        )
        self.retry_button.grid(row=0, column=1, padx=(10, 0))
        self.import_legacy_button = ttk.Button(
            actions, text="导入旧工作台数据", command=self.choose_legacy_import
        )
        self.import_legacy_button.grid(row=0, column=2, sticky="w", padx=(10, 0))
        self.remove_button = ttk.Button(
            actions, text="卸载此版本程序，保留数据", command=self.controller.prepare_remove_program
        )
        self.remove_button.grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.reinstall_button = ttk.Button(
            actions, text="重新安装并找回数据", command=self.choose_reinstall
        )
        self.reinstall_button.grid(row=1, column=1, sticky="w", padx=(10, 0), pady=(6, 0))
        self.maintenance_var = tk.StringVar(master=root)
        self.maintenance_label = ttk.Label(
            versions, textvariable=self.maintenance_var, wraplength=920, style="Status.TLabel"
        )
        self.maintenance_label.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        versions.bind(
            "<Configure>",
            lambda event: self.maintenance_label.configure(wraplength=max(300, event.width - 28)),
        )

        review = ttk.LabelFrame(self.body_content, text="本次操作方案 · 请先核对", padding=10)
        review.grid(row=1, column=0, sticky="nsew")
        review.columnconfigure(0, weight=1)
        review.rowconfigure(0, weight=1)
        self.plan_text = tk.Text(
            review,
            height=6,
            wrap="word",
            state="disabled",
            borderwidth=0,
            highlightthickness=1,
            highlightbackground="#cbd6de",
            padx=10,
            pady=8,
            font=("Segoe UI", 10),
        )
        self.plan_text.grid(row=0, column=0, sticky="nsew")
        plan_scroll = ttk.Scrollbar(review, orient="vertical", command=self.plan_text.yview)
        plan_scroll.grid(row=0, column=1, sticky="ns")
        self.plan_text.configure(yscrollcommand=plan_scroll.set)
        consent = ttk.Frame(review)
        consent.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self.confirm_button = ttk.Button(
            consent, text="请先选择操作", command=self.controller.confirm
        )
        self.confirm_button.grid(row=0, column=0)
        self.cancel_button = ttk.Button(
            consent, text="取消本次方案", command=self.controller.cancel_plan
        )
        self.cancel_button.grid(row=0, column=1, padx=10)

        def scroll_body(event: Any) -> str | None:
            widget = event.widget
            if widget in {self.version_table, self.plan_text}:
                return None
            while widget is not None and widget is not self.body_content:
                widget = getattr(widget, "master", None)
            if widget is not self.body_content:
                return None
            amount = -1 if event.num == 4 else 1 if event.num == 5 else -int(event.delta / 120)
            if amount:
                self.body_canvas.yview_scroll(amount, "units")
            return "break"

        for event_name in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            root.bind(event_name, scroll_body, add="+")

        footer = ttk.Frame(page)
        footer.grid(row=4, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(footer, mode="indeterminate")
        self.progress.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        self.notice_var, self.error_var = tk.StringVar(master=root), tk.StringVar(master=root)
        notice_label = ttk.Label(
            footer, textvariable=self.notice_var, style="Status.TLabel", wraplength=760
        )
        notice_label.grid(row=1, column=0, sticky="w")
        error_label = ttk.Label(
            footer, textvariable=self.error_var, style="Error.TLabel", wraplength=760
        )
        error_label.grid(row=2, column=0, sticky="w", pady=(4, 0))

        def fit_footer(event: Any) -> None:
            width = max(300, event.width - 190)
            notice_label.configure(wraplength=width)
            error_label.configure(wraplength=width)

        footer.bind("<Configure>", fit_footer)
        self.details_button = ttk.Button(
            footer, text="查看操作记录与详情", command=self.show_details
        )
        self.details_button.grid(row=1, column=1, rowspan=2, padx=(10, 0), sticky="e")
        self._progress_running = False

        if sys.platform == "win32":
            # The carrier builds while withdrawn and adds its own footer before
            # mapping. Measure the real decorated frame only at that first map.
            if root.winfo_ismapped():
                self._position_first_map()
            else:
                self._placement_map_binding = root.bind("<Map>", self._position_first_map, add="+")

    def _clear_placement_binding(self) -> None:
        if self._placement_map_binding is not None:
            binding = self._placement_map_binding
            self._placement_map_binding = None
            self.root.unbind("<Map>", binding)

    def _position_first_map(self, event: Any = None) -> None:
        if (
            self._disposed
            or self._placement_attempted
            or (event is not None and event.widget is not self.root)
        ):
            return
        self._placement_attempted = True
        self._clear_placement_binding()
        try:
            _place_windows_window(self.root)
        except (OSError, RuntimeError, ValueError) as error:
            from tkinter import messagebox

            self._placement_error = "无法完整显示版本管理器：" + str(error)
            self.controller._fail(error)
            self.render()
            messagebox.showerror("无法完整显示版本管理器", self._placement_error, parent=self.root)

    def choose_zip(self) -> None:
        if self.controller.busy or getattr(self, "_placement_error", None):
            return
        self.controller.cancel_plan()
        if self.builtin_package is not None:
            self.controller.prepare_import(self.builtin_package)
            return
        path = self.filedialog.askopenfilename(
            parent=self.root,
            title="选择 Maple Vision 安装包",
            filetypes=[("Maple Vision 安装包", "*.zip")],
        )
        if path:
            self.controller.prepare_import(Path(path))

    def choose_reinstall(self) -> None:
        if getattr(self, "_placement_error", None) or not self.controller.can_maintain(
            "can_reinstall"
        ):
            return
        identity = self.controller.selected_release_id
        self.controller.cancel_plan()
        path = self.filedialog.askopenfilename(
            parent=self.root,
            title="选择 Maple Vision 安装包",
            filetypes=[("Maple Vision 完整原安装包", "*.zip")],
        )
        if path and identity == self.controller.selected_release_id:
            self.controller.prepare_reinstall(Path(path))

    def choose_legacy_import(self) -> None:
        if getattr(self, "_placement_error", None) or not self.controller.can_maintain(
            "can_import_legacy_data"
        ):
            return
        identity = self.controller.selected_release_id
        self.controller.cancel_plan()
        path = self.filedialog.askdirectory(
            parent=self.root,
            title="选择旧工作台数据目录",
            mustexist=True,
        )
        if path and identity == self.controller.selected_release_id:
            self.controller.prepare_import_legacy(Path(path))

    def _version_selected(self, _event: Any = None) -> None:
        if not self._disposed and not self._rendering:
            values = self.version_table.selection()
            self.controller.select_release(values[0] if values else "")

    def render(self) -> None:
        if self._disposed:
            return
        controller, state = self.controller, self.controller.status or {}
        if controller.closed:
            self.dispose()
            return
        placement_error = getattr(self, "_placement_error", None)
        runtime, active, workspace = (
            state.get("runtime", {}),
            state.get("active_release"),
            state.get("active_workspace") or {},
        )
        current = version_name(active)
        if not active and state.get("releases"):
            current = "当前未选择运行版本 · 保留的程序与数据见下表"
        if active:
            current = (
                ("当前登记版本 " if active.get("integrity_state") == "invalid" else "当前版本 ")
                + current
                + " · 代码 "
                + short_identity(active.get("source_checkout", {}).get("commit"))
            )
            if active.get("integrity_state") == "invalid":
                current += "（当前文件核对失败，不能启动）"
        self.current_var.set(
            current + ("（状态需重新读取）" if state and not controller.status_current else "")
        )
        names = {
            "stopped": "已停止",
            "running": "运行中（已核对归属）",
            "failed": "上次运行未完成",
            "unowned_pending": "旧进程归属待核实，等待退出",
        }
        busy_jobs = runtime.get("busy_jobs", [])
        self.runtime_var.set(
            "工作台："
            + names.get(runtime.get("state"), "尚未读取")
            + (" · 仍有 " + str(len(busy_jobs)) + " 项任务未结束" if busy_jobs else "")
            + (
                " · " + str(runtime["url"])
                if runtime.get("state") == "running" and runtime.get("url")
                else ""
            )
        )
        self.workspace_var.set(
            "数据代际 "
            + short_identity(workspace.get("workspace_id"))
            + (" · " + str(workspace["data_path"]) if workspace.get("data_path") else "")
            + (
                "。创建副本记录仅描述创建时状态，不代表当前所有数据内容。"
                if workspace
                else "。当前没有活动数据副本；保留位置与快照可在“操作记录与详情”查看。"
                if state.get("releases")
                else "。首次安装后创建独立数据目录。"
            )
        )
        retained = {item["release_id"]: item for item in state.get("retained_versions", [])}
        failures = {}
        for item in state.get("preserved_failed_generations", []):
            failures.setdefault(item["release_id"], []).append(item)
        rows = []
        for release in state.get("releases", []):
            identity = release["release_id"]
            old = retained.get(identity, {})
            failed_generations = failures.get(identity, [])
            is_active = identity == (active or {}).get("release_id")
            role = "当前使用" if is_active else "可返回并查看保留记录" if old else "已登记安装包"
            if old and old.get("return_ready") is False and not is_active:
                role = "保留登记 · 当前不能直接返回"
            if release.get("same_code_as"):
                role += " · 相同代码重装"
            if release.get("integrity_state") == "invalid":
                role = "已登记身份 · 当前文件无效"
            ownership_state = (release.get("program_ownership") or {}).get("state")
            if ownership_state in {"removed", "partial", "unknown"}:
                role = "仅保留安装材料与数据，不能启动"
            data = (
                "代际 "
                + short_identity(old.get("workspace_id"))
                + " / 快照 "
                + short_identity(old.get("snapshot_id"))
                if old
                else "当前代际 " + short_identity(workspace.get("workspace_id"))
                if is_active
                else "尚无已保存切换快照"
            )
            if failed_generations:
                data += (
                    "；故障代际 "
                    + "、".join(short_identity(item["workspace_id"]) for item in failed_generations)
                    + "（仅保留，尚不能恢复）"
                )
            installation = {
                "installed": "安装已核验",
                "failed": "安装失败（目录保留）",
                "not_installed": "尚未安装",
                "invalid": "文件核对失败（目录保留）",
            }.get(release.get("installation_state"), "尚未核对")
            if ownership_state in {"removed", "partial", "unknown"}:
                installation = program_state_label(release)
            rows.append((identity, version_name(release), installation, role, data))
        frozen_rows = tuple(rows)
        if frozen_rows != self._table_rows:
            self._rendering = True
            for child in self.version_table.get_children():
                self.version_table.delete(child)
            for row in rows:
                self.version_table.insert("", "end", iid=row[0], values=row[1:])
            if controller.selected_release_id in self.version_table.get_children():
                self.version_table.selection_set(controller.selected_release_id)
            self._table_rows = frozen_rows
            self._rendering = False
        # Geometry failure blocks business controls across refreshes, while the
        # existing close -> explicit stop confirmation remains usable.
        status_ready = controller.status_current and not controller.busy
        allowed = status_ready and placement_error is None
        can_stop = runtime.get("can_stop", runtime.get("state") == "running") is True
        stopped = runtime.get("state") in {"stopped", "failed"} and not can_stop
        running = runtime.get("state") == "running"
        selected = controller.selected_release()
        self.maintenance_var.set(maintenance_description(selected))
        for button, enabled in (
            (self.choose_button, allowed and stopped),
            (self.refresh_button, not controller.busy),
            (
                self.start_button,
                allowed
                and stopped
                and bool(active)
                and active.get("installed") is True
                and (active.get("program_ownership") or {}).get("state")
                not in {"removed", "partial", "unknown"},
            ),
            (self.stop_button, allowed and can_stop),
            (self.open_button, allowed and running),
            (
                self.switch_button,
                allowed
                and stopped
                and bool(selected)
                and selected.get("installed") is True
                and selected.get("integrity_state") != "invalid"
                and (selected.get("program_ownership") or {}).get("state")
                not in {"removed", "partial", "unknown"}
                and selected.get("release_id") != (active or {}).get("release_id"),
            ),
            (self.retry_button, allowed and controller.can_retry_installation() and stopped),
            (self.remove_button, allowed and controller.can_maintain("can_remove_program")),
            (self.reinstall_button, allowed and controller.can_maintain("can_reinstall")),
            (
                self.import_legacy_button,
                allowed and controller.can_maintain("can_import_legacy_data"),
            ),
            (
                self.confirm_button,
                status_ready
                and controller.plan is not None
                and (
                    placement_error is None
                    or (controller.closing_after_stop and controller.plan["action"] == "stop")
                )
                and not needs_new_installation(controller.plan),
            ),
            (self.cancel_button, not controller.busy and controller.plan is not None),
        ):
            button.configure(state="normal" if enabled else "disabled")
        self.switch_button.configure(
            text="切换到 " + version_name(selected) + "，查看保留记录"
            if selected
            else "查看所选版本切换方案"
        )
        self.confirm_button.configure(
            text=confirmation_label(controller.plan, closing=controller.closing_after_stop)
        )
        body = (
            plan_description(controller.plan, state)
            if controller.plan
            else idle_description(
                state,
                builtin_package=self.builtin_package is not None,
                status_current=controller.status_current,
                busy=controller.busy,
            )
        )
        if self.plan_text.get("1.0", "end-1c") != body:
            self.plan_text.configure(state="normal")
            self.plan_text.delete("1.0", "end")
            self.plan_text.insert("1.0", body)
            self.plan_text.configure(state="disabled")
            if controller.plan:
                self.body_canvas.yview_moveto(1.0)
        notice = controller.notice
        if (
            self.builtin_package is not None
            and allowed
            and stopped
            and not active
            and not state.get("releases")
            and controller.plan is None
            and not controller.error
        ):
            notice = "下一步：审查内置离线安装 → 核对并确认安装 → 启动工作台并确认。"
        self.notice_var.set(notice)
        self.error_var.set("\n".join(part for part in (placement_error, controller.error) if part))
        if controller.busy and not self._progress_running:
            self.progress.start(12)
            self._progress_running = True
        elif not controller.busy and self._progress_running:
            self.progress.stop()
            self._progress_running = False

    def show_details(self) -> None:
        state = self.controller.status or {}
        window = self.tk.Toplevel(self.root)
        window.title("版本与操作记录")
        window.geometry("820x540")
        text = self.tk.Text(window, wrap="word", padx=16, pady=12, font=("Segoe UI", 10))
        text.pack(fill="both", expand=True)
        lines = ["这些记录用于核对实际操作，不代表统一用户验收已完成。"]
        placement_error = getattr(self, "_placement_error", None)
        if placement_error:
            lines.extend(("", "首次窗口定位：", placement_error))
        if self.controller.error_detail:
            lines.extend(("", "最近错误：", self.controller.error_detail))
        for release in state.get("releases", []):
            lines.extend(
                (
                    "",
                    "版本 " + version_name(release),
                    "安装标识：" + release["release_id"],
                    "源码提交：" + str(release.get("source_checkout", {}).get("commit", "未提供")),
                    "代码标识：" + str(release.get("code_id", "未提供")),
                )
            )
            if release.get("same_code_as"):
                lines.append("相同代码的原安装：" + str(release["same_code_as"]))
            lines.append(maintenance_description(release))
            ownership = release.get("program_ownership") or {}
            for key in ("remove_program_reason", "reinstall_reason", "import_legacy_reason"):
                if release.get(key):
                    lines.append("维护条件详情：" + str(release[key]))
            if ownership.get("program_root"):
                lines.append("实际程序范围：" + str(ownership["program_root"]))
            for key, label in (
                ("remaining_files", "剩余程序文件"),
                ("remaining_bytes", "剩余程序字节"),
                ("removed_files", "已移除程序文件"),
                ("unknown_files", "未核实文件"),
                ("inventory_sha256", "安装时程序清单身份"),
            ):
                if key in ownership:
                    lines.append(label + "：" + str(ownership[key]))
        for operation in reversed(state.get("operations", [])):
            lines.append(
                "\n"
                + " · ".join(
                    str(operation.get(key, ""))
                    for key in ("operation_id", "action", "state", "phase", "error_code")
                )
            )
        for retained in state.get("retained_versions", []):
            lines.extend(
                (
                    "",
                    "曾保存的正常数据 · 版本 " + str(retained.get("version", "未知")),
                    "数据代际：" + str(retained["workspace_id"]),
                    "已保存快照：" + str(retained["snapshot_id"]),
                )
            )
            if retained.get("data_path"):
                lines.append("原数据位置：" + str(retained["data_path"]))
            if retained.get("snapshot_path"):
                lines.append("快照位置：" + str(retained["snapshot_path"]))
            if retained.get("data_directory_available") is False:
                lines.append("原数据目录当前无法访问；保留登记不代表目录仍完整。")
            if retained.get("snapshot_verified") is False:
                lines.append("快照当前无法核验，不能作为本次恢复来源。")
            if retained.get("return_ready") is not True:
                lines.append("该安装目前不能直接启动；能否找回以所选版本的重新安装方案为准。")
        for retained in state.get("preserved_failed_generations", []):
            lines.extend(
                (
                    "",
                    "故障代际保留 · 尚未开放恢复",
                    "登记版本：" + str(retained.get("version", "未知")),
                    "数据代际：" + retained["workspace_id"],
                    "原数据位置：" + str(retained["data_path"]),
                    "原目录保留，不是正常快照；没有复制、迁移或清理其中的新记录。",
                )
            )
        text.insert("1.0", "\n".join(lines))
        text.configure(state="disabled")

    def _poll(self) -> None:
        self._poll_after = None
        if self._disposed:
            return
        self.controller.poll()
        if not self.controller.closed and not self._disposed:
            self._poll_after = self.root.after(80, self._poll)

    def dispose(self) -> None:
        """Release Tk-owned references synchronously on their creating thread.

        This is the final UI stage of a proved successful business close. It is
        deliberately unavailable while work is pending or a service close has
        failed. No worker is allowed to inherit this view via controller hooks.
        """
        if threading.get_ident() != self.controller.ui_thread:
            raise RuntimeError("界面资源只能在创建它的主线程释放。")
        if self._disposed:
            return
        if not self.controller.closed or self.controller.busy:
            raise RuntimeError("版本管理操作尚未正常结束，不能释放界面。")
        self.controller.tasks.close()
        root = self.root
        self.progress.stop()
        self._progress_running = False
        if self._poll_after is not None:
            root.after_cancel(self._poll_after)
            self._poll_after = None
        self._clear_placement_binding()
        # A bound render method would retain this window, its Tk Variables
        # and the Tcl interpreter until arbitrary-thread cyclic collection.
        self.controller.on_change = lambda: None
        self.controller.open_browser = webbrowser.open
        self._disposed = True
        try:
            root.destroy()
        finally:
            # Widgets have master/children links and Variables own tkapp refs.
            # Release every directly owned Tk object here, even if the driver
            # keeps the now-closed pure controller for its evidence report.
            for name, value in tuple(vars(self).items()):
                if isinstance(value, (self.tk.Misc, self.tk.Variable)):
                    setattr(self, name, None)

    def request_close(self) -> None:
        if not self._disposed:
            self.controller.request_close()
