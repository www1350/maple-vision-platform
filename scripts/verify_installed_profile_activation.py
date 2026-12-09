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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import private_player_carrier as carrier
import verify_private_carrier_entry as gate
import verify_private_player_installation as private_gate
import verify_player_version_manager_native as native_gate

require = gate.require


def verify(args, report):
    require(os.name == "nt", "actual Windows is required")
    target = carrier.plain(args.target)
    forbidden = args.forbid_checkout.resolve()
    require(not target.is_relative_to(forbidden), "installed carrier overlaps checkout")
    require(Path(sys.executable).resolve() == (target / carrier.RUNTIME / "python.exe").resolve(),
            "driver is not running on the installed carrier interpreter")
    state, lock = carrier.state_paths(target, args.manifest, os.environ.get("LOCALAPPDATA"))
    previous_raw = gate.read(args.previous, 4 * 1024 * 1024)
    previous = gate.strict_json(previous_raw)
    require(previous["passed"] is True and previous["scope"] == "actual_installed_shortcut_first_open"
            and previous["normal_exit"] is True and previous["terminate_used"] is False,
            "original shortcut must have closed normally")
    report["shortcut_receipt_sha256"] = hashlib.sha256(previous_raw).hexdigest()
    environment = carrier.restricted_environment(dict(os.environ))
    os.environ.clear()
    os.environ.update(environment)

    with carrier.held_launch_lock(lock):
        require(previous["location"] == gate.verify_location(target, state, args.manifest)
                and previous["closed_profile"] == gate.inventory(state)
                and previous["closed_databases"] == gate.closed_initial_state(state),
                "the original closed profile differs before activation")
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
            try:
                report["phase"] = "explicit_install_review"
                native = private_gate.PrivateNativeManager(
                    modules, state / "manager", args.output, forbidden, private_installation=mode
                )
                require(native.controller.status["active_release"] is None, "unexpected active release")
                # Use the same explicit built-in ZIP action as carrier.open_manager.
                native.window.choose_button.configure(
                    text="审查内置离线安装",
                    command=lambda: native.controller.prepare_import(candidate),
                )
                native.window.choose_button.invoke()
                native.wait()
                plan = native.controller.plan
                require(plan is not None and plan["action"] == "install_and_switch"
                        and plan["target_release"]["package"]["version"] == version,
                        "built-in install review did not bind the expected version")
                native.screenshot("installed-profile-review")
                installed = native.confirm("install_and_switch")
                require(installed["runtime"]["state"] == "stopped",
                        "installation implicitly started a process")
                release = installed["active_release"]["release_id"]
                report["release_id"] = release
                report["phase"] = "actual_managed_start"
                origin, _ = native.start(version)
                facts = private_gate.seed_facts(origin, native)
                report["synthetic_facts"] = facts
                native.stop()
                report["first_exit"] = copy.deepcopy(native.service.runtime.last_exit)
                report["phase"] = "reopen_and_verify_retained_data"
                reopened = native.reopen_without_start()
                require(reopened["active_release"]["release_id"] == release,
                        "reopen selected a different release")
                origin, _ = native.start(version)
                native_gate.assert_previous_facts(origin, facts)
                native.stop()
                report["second_exit"] = copy.deepcopy(native.service.runtime.last_exit)
                report["owned_instances"] = copy.deepcopy(native.identities)
                native.screenshot("installed-profile-retained")
                report["cleanup"] = native_gate.cleanup_native_with_evidence(native, args.output)
                native = None
            finally:
                if native is not None:
                    report["cleanup"] = native_gate.cleanup_native_with_evidence(native, args.output)
        carrier.verify_carrier(target, args.manifest, state=state)
        require(gate.read(args.previous, 4 * 1024 * 1024) == previous_raw,
                "original shortcut receipt changed")
        report.update(phase="completed", passed=True, same_installed_profile=True,
                      original_carrier_unchanged=True, retained_data_reopened=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--forbid-checkout", type=Path, required=True)
    args = parser.parse_args()
    args.output = args.output.absolute()
    require(not args.output.is_relative_to(args.target.absolute())
            and not args.output.is_relative_to(args.forbid_checkout.absolute()),
            "evidence output overlaps original inputs")
    args.output.mkdir()
    report = {"scope": "hosted_same_installed_profile_independent_native_activation",
              "passed": False, "phase": "preflight", "clean_machine_verified": False,
              "same_shortcut_window_activation": False, "ready_for_user_acceptance": False}
    try:
        verify(args, report)
    except BaseException as error:
        report.update(passed=False, error=type(error).__name__ + ": " + str(error))
        (args.output / "traceback.txt").write_text(traceback.format_exc(), encoding="utf-8")
    (args.output / "activation-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
