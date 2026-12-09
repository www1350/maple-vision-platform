"""Hosted Windows gate: explicitly activate the same closed wizard-installed profile.

The shortcut gate still runs first. This independent Tk driver uses the exact
installed carrier's verified modules and private interpreter, not the original
shortcut window. It exercises only a project-owned synthetic task.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any

_original_import_path = list(sys.path)
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import observe_native_driver as exit_observer
    import private_player_carrier as carrier
    import verify_player_version_manager_native as native_gate
    import verify_private_carrier_entry as gate
    import verify_private_player_installation as private_gate
    from private_outer_installer import activated_profile
finally:
    sys.path[:] = _original_import_path
del _original_import_path

require = gate.require
SCOPE = "hosted_same_installed_profile_independent_native_activation"


def error_record(error: BaseException) -> dict[str, str]:
    return {
        "type": type(error).__name__,
        "detail": str(error),
        "traceback": "".join(traceback.format_exception(error)),
    }


def finalize_native(
    native: Any,
    manager_root: Path,
    output: Path,
    report: dict[str, Any],
    operation_error: BaseException | None,
) -> BaseException | None:
    """Clean up exactly once and retain evidence without replacing the first failure."""
    first_error = operation_error
    if operation_error is not None:
        report["operation_error"] = error_record(operation_error)
        try:
            report["failure_state"] = native_gate.capture_failure(native, operation_error)
        except BaseException as error:
            report["failure_capture_error"] = error_record(error)
    if native is not None:
        try:
            report["cleanup"] = native_gate.cleanup_native_with_evidence(native, output)
            require(report["cleanup"].get("completed") is True, "native cleanup was incomplete")
        except BaseException as error:
            report["cleanup_error"] = error_record(error)
            if first_error is None:
                first_error = error
    try:
        captured = native_gate.preserve_manager_evidence(
            manager_root,
            output,
            capture_state="completed" if first_error is None else "after_failure_cleanup_attempt",
        )
        report["manager_evidence"] = captured
        require(
            captured.get("complete") is True and not captured.get("artifact_errors"),
            "complete manager evidence capture failed",
        )
    except BaseException as error:
        report["evidence_error"] = error_record(error)
        if first_error is None:
            first_error = error
    if first_error is not None:
        report["passed"] = False
    return first_error


def verify(args: argparse.Namespace, report: dict[str, Any]) -> None:
    require(os.name == "nt", "actual Windows is required")
    target = carrier.plain(args.target)
    forbidden = args.forbid_checkout.resolve()
    require(not target.is_relative_to(forbidden), "installed carrier overlaps checkout")
    require(
        Path(sys.executable).resolve() == (target / carrier.RUNTIME / "python.exe").resolve(),
        "driver is not running on the installed carrier interpreter",
    )
    state, lock = carrier.state_paths(target, args.manifest, os.environ.get("LOCALAPPDATA"))
    previous_raw = gate.read(args.previous, 4 * 1024 * 1024)
    previous = gate.strict_json(previous_raw)
    require(
        previous["passed"] is True
        and previous["scope"] == "actual_installed_shortcut_first_open"
        and previous["normal_exit"] is True
        and previous["terminate_used"] is False
        and type(previous["cmd_exit_code"]) is int
        and previous["cmd_exit_code"] == 0
        and type(previous["private_python_exit_code"]) is int
        and previous["private_python_exit_code"] == 0,
        "original shortcut must have closed normally",
    )
    report["shortcut_receipt_sha256"] = hashlib.sha256(previous_raw).hexdigest()
    report["source_link_sha256"] = previous["source_link_sha256"]
    report["carrier_manifest_sha256"] = args.manifest
    environment = carrier.restricted_environment(dict(os.environ))
    os.environ.clear()
    os.environ.update(environment)

    with carrier.held_launch_lock(lock):
        require(
            previous["location"] == gate.verify_location(target, state, args.manifest)
            and previous["closed_profile"] == gate.inventory(state)
            and previous["closed_databases"] == gate.closed_initial_state(state),
            "the original closed profile differs before activation",
        )
        manifest, payload = carrier.verify_carrier(target, args.manifest, state=state)
        report["phase"] = "verified_same_profile"
        with carrier.manager_modules(target / carrier.APP, payload) as modules:
            private = modules["manager_private_installation"]
            dependencies = modules["manager_dependencies"]
            runtime = private.bind_private_runtime(
                target / carrier.RUNTIME,
                manifest_path=target / carrier.MATERIALS / "runtime-manifest.json",
                expected_manifest_sha256=manifest["components"]["runtime_manifest"]["sha256"],
            )
            source = dependencies.verify_dependency_source(
                target / carrier.WHEELHOUSE,
                bundle=target / carrier.APP,
                target=dependencies.WindowsCP312Target("3.12.16"),
                expected_manifest_sha256=manifest["components"]["wheelhouse_manifest"]["sha256"],
            )
            mode = private.PrivateInstallation(runtime=runtime, dependency_sources=(source,))
            candidate = target / carrier.APP_ZIP
            bundle = modules["preview_common"].verify_bundle(target / carrier.APP)
            version = bundle["package"]["version"]
            native = None
            operation_error = None
            try:
                report["phase"] = "explicit_install_review"
                native = private_gate.PrivateNativeManager(
                    modules,
                    state / "manager",
                    args.output,
                    forbidden,
                    private_installation=mode,
                    builtin_package=candidate,
                )
                require(
                    native.controller.status["active_release"] is None, "unexpected active release"
                )
                # Exercise the packaged window's own built-in action and guidance.
                # Replacing the button callback would bypass that product path.
                require(
                    native.window.builtin_package == candidate
                    and native.window.choose_button.cget("text") == "审查内置离线安装"
                    and "无需另找 ZIP" in native.window.plan_text.get("1.0", "end-1c")
                    and native.window.notice_var.get()
                    == "下一步：审查内置离线安装 → 核对并确认安装 → 启动工作台并确认。",
                    "packaged manager did not expose its actual built-in first-use entry",
                )
                report["builtin_first_use_guidance_verified"] = True
                native.window.choose_button.invoke()
                native.wait()
                plan = native.controller.plan
                require(
                    plan is not None
                    and plan["action"] == "install_and_switch"
                    and plan["target_release"]["package"]["version"] == version
                    and plan["private_installation"]["runtime"]["mode"]
                    == "private_runtime_offline",
                    "built-in install review did not bind the expected version",
                )
                native.screenshot("installed-profile-review")
                installed = native.confirm("install_and_switch")
                require(
                    installed["runtime"]["state"] == "stopped",
                    "installation implicitly started a process",
                )
                release = installed["active_release"]["release_id"]
                report["release_id"] = release
                report["phase"] = "actual_managed_start"
                origin, started = native.start(version)
                workspace_id = started["active_workspace"]["workspace_id"]
                report["workspace_id"] = workspace_id
                facts = private_gate.seed_facts(origin, native)
                report["synthetic_facts"] = facts
                native.stop()
                report["first_exit"] = copy.deepcopy(native.service.runtime.last_exit)
                report["phase"] = "reopen_and_verify_retained_data"
                reopened = native.reopen_without_start()
                require(
                    reopened["active_release"]["release_id"] == release
                    and reopened["active_workspace"]["workspace_id"] == workspace_id,
                    "reopen selected a different release or workspace",
                )
                require(
                    native.window.builtin_package == candidate
                    and native.window.choose_button.cget("text") == "审查内置离线安装"
                    and "当前版本已安装。点击“启动工作台”并确认"
                    in native.window.plan_text.get("1.0", "end-1c"),
                    "reopen did not retain the packaged built-in entry and installed guidance",
                )
                report["builtin_entry_retained_on_reopen"] = True
                origin, _ = native.start(version)
                native_gate.assert_previous_facts(origin, facts)
                native.stop()
                report["second_exit"] = copy.deepcopy(native.service.runtime.last_exit)
                report["owned_instances"] = copy.deepcopy(native.identities)
                native.screenshot("installed-profile-retained")
            except BaseException as error:
                operation_error = error
            finally:
                failure = finalize_native(
                    native, state / "manager", args.output, report, operation_error
                )
            if failure is not None:
                raise failure
        carrier.verify_carrier(target, args.manifest, state=state)
        require(
            gate.read(args.previous, 4 * 1024 * 1024) == previous_raw,
            "original shortcut receipt changed",
        )
        report["location"] = gate.verify_location(target, state, args.manifest)
        report["closed_databases"] = activated_profile.closed_databases(
            gate, state, release_id=release, workspace_id=workspace_id
        )
        report["closed_profile"] = gate.inventory(state)
        report.update(
            phase="completed",
            passed=True,
            same_installed_profile=True,
            original_carrier_unchanged=True,
            retained_data_reopened=True,
        )


def main() -> int:
    lifecycle = exit_observer.Lifecycle.from_environment(Path(__file__))
    native_gate.set_timeout_diagnostics(lifecycle)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--forbid-checkout", type=Path, required=True)
    args = parser.parse_args()
    args.output = carrier.plain(args.output, missing=True)
    require(not args.output.exists(), "gate output must be a fresh path")
    require(
        not args.output.is_relative_to(args.target.absolute())
        and not args.output.is_relative_to(args.forbid_checkout.absolute()),
        "evidence output overlaps original inputs",
    )
    args.output.mkdir()
    report = {
        "schema_version": 1,
        "scope": SCOPE,
        "passed": False,
        "phase": "preflight",
        "clean_machine_verified": False,
        "same_shortcut_window_activation": False,
        "ready_for_user_acceptance": False,
        "driver_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    try:
        verify(args, report)
    except BaseException as error:
        report.update(passed=False, error=type(error).__name__ + ": " + str(error))
        (args.output / "traceback.txt").write_text(traceback.format_exc(), encoding="utf-8")
    exit_observer.mark(
        lifecycle,
        "post_verify",
        facts={
            "verify_returned": report["passed"],
            "cleanup": report.get("cleanup"),
            "cleanup_error": report.get("cleanup_error"),
        },
    )
    (args.output / "activation-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    code = 0 if report["passed"] else 1
    exit_observer.mark(
        lifecycle,
        "main_returning",
        exit_code=code,
        report=args.output / "activation-report.json",
        facts={"cleanup": report.get("cleanup"), "cleanup_error": report.get("cleanup_error")},
    )
    print(json.dumps({"passed": report["passed"], "phase": report["phase"]}), flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
