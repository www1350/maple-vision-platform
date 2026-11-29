"""Verify the ordinary player entry from a clean, installed Python environment.

Only the standard library is needed by this driver. Package imports, HTTP service
and native Tk checks all use the interpreter into which the exact wheel was
installed. It does not supply a checkout examples directory or train a model.
"""

import argparse
import hashlib
import json
import os
import platform
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen


def require(condition, message):
    if not condition:
        raise ValueError(message)


def request_json(origin, path, body=None):
    data = None if body is None else json.dumps(body, ensure_ascii=True).encode()
    request = Request(
        origin + path, data=data, headers={"Origin": origin, "Content-Type": "application/json"}
    )
    with urlopen(request, timeout=5) as reply:
        return json.loads(reply.read())


def wait_job(origin, identity, process):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        require(process.poll() is None, "installed workbench exited during a task")
        result = request_json(origin, f"/api/jobs/{identity}")
        if result["state"] == "finished":
            return result
        require(result["state"] in {"queued", "running"}, f"unexpected task state: {result}")
        time.sleep(0.05)
    raise RuntimeError("installed workbench task did not finish within 90 seconds")


def verify_workbench(executable, workspace, output, environment):
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    log_path = output / "workbench-server.log"
    command = [str(executable), "workbench", "--workspace", str(workspace), "--port", str(port)]
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            command, cwd=Path.cwd(), env=environment, stdout=log, stderr=subprocess.STDOUT
        )
        try:
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                require(
                    process.poll() is None, "installed workbench exited before opening its listener"
                )
                # A successful bind is logged by the pinned Uvicorn server. Wait
                # for it before sending writes, rather than trusting a different
                # service which might win the short free-port selection race.
                if f"Uvicorn running on {origin}" in log_path.read_text(
                    encoding="utf-8", errors="replace"
                ):
                    break
                time.sleep(0.05)
            else:
                raise RuntimeError("installed workbench did not open its listener")
            require(process.poll() is None, "installed workbench exited after binding")
            content = request_json(origin, "/api/content")
            require(
                content["scope"] == "synthetic_fixture", "player content lost its synthetic scope"
            )
            require(
                "throwing_star" in content["classes"], "packaged throwing-star class is missing"
            )
            require(
                content["maps"]["dead-forest-drill"] == ["drill_forest_1", "drill_forest_2"],
                "packaged two-map route is missing",
            )
            require(
                "dead-forest-layered-hunt" in content["mission_options"]["dead-forest-drill"],
                "packaged layered hunt cannot be selected",
            )
            assets = {}
            for path in ("/", "/static/app.js", "/static/app.css"):
                with urlopen(origin + path, timeout=5) as reply:
                    raw = reply.read()
                require(bool(raw), f"installed workbench served an empty asset: {path}")
                if path == "/":
                    require(b'id="saved-results-workspace"' in raw, "saved-result UI is missing")
                assets[path] = hashlib.sha256(raw).hexdigest()
            saved_results = request_json(origin, "/api/recording-results")
            require(
                saved_results["configured"] is False
                and saved_results["results"] == []
                and saved_results["inference_performed"] is False
                and Path(saved_results["location"]) == workspace / "recording-results",
                "normal installed entry did not expose its fixed result directory",
            )
            require(
                request_json(origin, "/api/recording-results/reload", {}) == saved_results,
                "empty result reload changed normal installed behavior",
            )
            profile = {
                "schema_version": 1,
                "profile_id": "Installed synthetic preview / throwing star",
                "bindings": [{"key": "J", "skill": "lucky_seven"}],
            }
            confirmation = request_json(
                origin,
                "/api/input-profile/confirmation",
                {
                    "schema_version": 1,
                    "profile": profile,
                    "comparison_source": "live_window_manual_comparison",
                    "source_image": None,
                    "user_confirmed": True,
                    "automatic_skill_recognition": False,
                },
            )
            identity = request_json(
                origin,
                "/api/jobs",
                {
                    "kind": "run",
                    "job": "throwing_star",
                    "map_id": "dead-forest-drill",
                    "mission": "dead-forest-layered-hunt",
                    "seed": 17,
                    "input_profile": profile,
                    "input_confirmation": confirmation,
                },
            )["id"]
            run = wait_job(origin, identity, process)
            require(run["outcome"] == "completed", f"installed packaged route failed: {run}")
            result = run["result"]
            require(
                result["status"] == "completed" and result["independent_goal_check"],
                "installed route lacks its independent goal check",
            )
            require(
                result["maps_visited"] == ["drill_forest_1", "drill_forest_2"],
                "installed route did not visit both practice maps",
            )
            trace_path = workspace / identity / "run" / "trace.jsonl"
            trace = [
                json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()
            ]
            dispatches = [row["execution"].get("input_dispatch") for row in trace]
            casts = [
                item
                for item in dispatches
                if item and item["accepted"] and item["configured_skill"] == "lucky_seven"
            ]
            require(
                len(casts) == 4 and all(item["key"] == "J" for item in casts),
                "installed route did not use the confirmed J key for its four casts",
            )
            require(
                result["input_confirmation"]["receipt_sha256"] == confirmation["receipt_sha256"]
                and all(item["profile_id"] == profile["profile_id"] for item in casts),
                "installed route dispatch lost the confirmed profile binding",
            )
            replay_id = request_json(origin, "/api/jobs", {"kind": "replay", "source": identity})[
                "id"
            ]
            replay = wait_job(origin, replay_id, process)
            require(
                replay["outcome"] == "verified"
                and replay["result"]["steps_replayed"] == result["steps"],
                "installed packaged route replay failed",
            )
            return {
                "passed": True,
                "scope": "project_owned_synthetic_practice",
                "examples_argument": None,
                "external_client_input": False,
                "class_id": "throwing_star",
                "map_pack": "dead-forest-drill",
                "mission": "dead-forest-layered-hunt",
                "maps_visited": result["maps_visited"],
                "steps": result["steps"],
                "confirmed_skill_key": "J",
                "casts": len(casts),
                "confirmation_receipt_sha256": confirmation["receipt_sha256"],
                "trace_sha256": hashlib.sha256(trace_path.read_bytes()).hexdigest(),
                "action_replay_verified": True,
                "served_assets_sha256": assets,
                "saved_recording_result_viewer_available": True,
                "transport": "real_loopback_http",
                "browser_clicks_tested": False,
            }
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--forbid-checkout", type=Path, required=True)
    parser.add_argument("--owned-driver", type=Path, required=True)
    args = parser.parse_args()
    import maple_vision

    module_path = Path(maple_vision.__file__).resolve()
    prefix = Path(sys.prefix).resolve()
    require(
        module_path.is_relative_to(prefix),
        "player verification imported outside the installed environment",
    )
    require(
        not module_path.is_relative_to(args.forbid_checkout.resolve()),
        "player verification imported the checkout",
    )
    require(
        not Path.cwd().resolve().is_relative_to(args.forbid_checkout.resolve()),
        "player verification CWD must be outside the checkout",
    )
    output = args.output_root.resolve()
    require(not output.exists(), "installed-player evidence output must be new")
    output.mkdir(parents=True)
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PYTHONUTF8"] = "1"
    executable = prefix / ("Scripts/maple-vision.exe" if os.name == "nt" else "bin/maple-vision")
    workbench = verify_workbench(executable, Path.cwd() / "player-workspace", output, environment)
    native = {
        "status": "not_run",
        "reason": "requires native Windows",
        "scope": "project_owned_native_tk_window",
    }
    if sys.platform == "win32":
        native_output = output / "owned-window-first-use"
        checked = subprocess.run(
            [sys.executable, str(args.owned_driver), "--output", str(native_output)],
            cwd=Path.cwd(),
            env=environment,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
            timeout=60,
        )
        (output / "native-first-use.log").write_text(
            checked.stdout + checked.stderr, encoding="utf-8"
        )
        require(
            checked.returncode == 0, f"installed Tk first-use verification failed: {checked.stderr}"
        )
        from maple_vision import owned_window
        from maple_vision.owned_evidence import verify_owned_window_evidence

        loaded_window = Path(owned_window.__file__).resolve()
        require(
            loaded_window.is_relative_to(prefix),
            "native window imported outside the installed environment",
        )
        verification = verify_owned_window_evidence(native_output)
        native = {
            "status": "passed",
            "scope": "project_owned_native_tk_window",
            "examples_argument": None,
            "loaded_module": str(loaded_window),
            "evidence_directory": native_output.relative_to(output.parent).as_posix(),
            "verification": verification,
            "driver_sha256": hashlib.sha256(args.owned_driver.read_bytes()).hexdigest(),
        }
    result = {
        "schema_version": 1,
        "passed": True,
        "platform": platform.system(),
        "loaded_module": str(module_path),
        "loaded_prefix": str(prefix),
        "working_directory": str(Path.cwd()),
        "installed_player_workbench": workbench,
        "installed_native_first_use": native,
    }
    (output / "summary.json").write_text(
        json.dumps(result, ensure_ascii=True, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))


if __name__ == "__main__":
    main()
