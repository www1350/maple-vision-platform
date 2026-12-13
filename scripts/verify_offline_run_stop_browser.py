"""Actual Chromium, HTTP and offline-simulator cooperative-stop evidence.

The only execution hold wraps the real second _Frames.apply call, after the
first simulator action and before its following observation is returned. The
other authored fault drops one real POST response after the service accepted it.
Neither fault replaces the policy, simulator, stop controller or saved evidence.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, Route, expect, sync_playwright
from verify_task_start_preview_browser import (
    INPUTS as SHARED_INPUTS,
)
from verify_task_start_preview_browser import (
    ROOT,
    application,
    capture_screenshot,
    click_post,
    inventory,
    recorded,
    require,
    screenshot,
    sha,
)
from verify_workbench_browser import verify_saved_run_events

from maple_vision import lab

INPUTS = tuple(
    dict.fromkeys(
        (
            *SHARED_INPUTS,
            "src/maple_vision/offline_stop.py",
            "src/maple_vision/lab.py",
            "src/maple_vision/runtime_evidence.py",
            "src/maple_vision/saved_run_evidence.py",
            "src/maple_vision/failure_bundle.py",
            "src/maple_vision/task_runtime.py",
            "src/maple_vision/runtime_pipeline.py",
            "src/maple_vision/simulation.py",
            "src/maple_vision/resources/workbench/offline-run-stop.js",
            "src/maple_vision/resources/workbench/saved-run-events.js",
            "src/maple_vision/saved_run_events.py",
            "scripts/verify_workbench_browser.py",
            "scripts/verify_offline_run_stop_browser.py",
        )
    )
)


def source_receipt() -> dict[str, str]:
    return {name: sha((ROOT / name).read_bytes()) for name in INPUTS}


@contextmanager
def following_frame_hold(report: dict[str, Any], name: str):
    """Hold only the real following frame; always release before server shutdown."""
    original = lab._Frames.apply
    entered, release, returned = threading.Event(), threading.Event(), threading.Event()
    row: dict[str, Any] = {
        "name": name,
        "scope": "authored_hold_after_real_first_action_before_following_frame_return",
        "calls": [],
        "released": False,
    }
    report.setdefault("execution_holds", []).append(row)

    def apply(self, frame):
        actual = original(self, frame)
        row["calls"].append(
            {
                "sequence": frame.sequence,
                "timestamp_ms": frame.timestamp_ms,
                "width": frame.width,
                "height": frame.height,
                "pixels_sha256": sha(frame.pixels),
                "returned_pixels_sha256": sha(actual.pixels),
            }
        )
        if len(row["calls"]) == 2:
            require(frame.sequence == 1 and frame.timestamp_ms == 50, "hold missed real action 1")
            report["actual_simulator_execution"] = True
            row["entered_monotonic"] = time.monotonic()
            entered.set()
            try:
                require(release.wait(90), "authored following-frame hold exceeded its bound")
                row["released"] = True
                row["released_monotonic"] = time.monotonic()
            finally:
                returned.set()
        return actual

    lab._Frames.apply = apply
    try:
        yield entered, release, row
    finally:
        release.set()
        if entered.is_set():
            row["returned_before_restore"] = returned.wait(15)
        lab._Frames.apply = original
        row["original_restored"] = lab._Frames.apply is original
        require(
            not entered.is_set() or row["returned_before_restore"],
            "held frame did not return before normal service shutdown",
        )


def observe(page: Page, origin: str, report: dict[str, Any]) -> None:
    page.on("pageerror", lambda error: report["page_errors"].append(str(error)))

    # Saved PNGs are displayed via URL.createObjectURL. Only a Chromium
    # object image from this server instance is an in-memory read.
    image_url = re.compile(
        re.escape(f"blob:{origin}/")
        + r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    )

    def request_seen(request):
        row = {
            "url": request.url,
            "method": request.method,
            "body": request.post_data,
            "resource_type": request.resource_type,
        }
        report["browser_requests"].append(row)
        local_image = (
            request.method == "GET"
            and request.resource_type == "image"
            and image_url.fullmatch(request.url) is not None
        )
        if not request.url.startswith(origin + "/") and not local_image:
            report["unexpected_external_requests"].append(request.url)
        if request.method == "POST":
            report["posts"].append(row)

    page.on("request", request_seen)


def exact_projection(value: dict, identity: str, state: str) -> None:
    require(value["schema_version"] == 1, "stop projection schema changed")
    require(value["job_id"] == identity and value["job"]["id"] == identity, "stop ID changed")
    require(value["job"]["kind"] == "run", "stop query adopted a derived job")
    require(value["stop_state"] == state, "unexpected stop projection: " + repr(value))
    if state == "not_requested":
        require(value["can_request_stop"] is True, "real running job has no stop capability")
        require(
            value["request_state"] == "absent" and value["request"] is None, "unexpected request"
        )
        require(value["request_sha256"] is None, "absent request has a digest")
    else:
        require(value["can_request_stop"] is False, "accepted request still grants a new stop")
        require(value["request_state"] == "recorded", "accepted stop has no trusted original")
        request = value["request"]
        require(request["job_id"] == request["attempt_id"] == identity, "request binding changed")
        require(request["kind"] == "offline-run-stop-request", "wrong original command")
        require(request["reason"] == "operator_stop", "wrong original stop reason")
        require(
            request["boundary_sequence"] == 1 and request["timestamp_ms"] == 50,
            "stop boundary moved",
        )
        require(re.fullmatch(r"[0-9a-f]{64}", value["request_sha256"]), "missing request digest")
    if state in {"not_requested", "requested"}:
        require(value["job"]["state"] == "running", "held action ended before release")
        require(value["job"]["outcome"] is None, "held job invented an outcome")
    else:
        require(value["job"]["state"] == "finished", "stopped projection is not terminal")
        require(value["job"]["outcome"] == "stopped", "stopped projection has another outcome")


def click_read(page: Page, origin: str, identity: str, directory: Path, name: str, report: dict):
    path = origin + "/api/jobs/" + identity + "/stop"
    with page.expect_response(
        lambda response: response.url == path and response.request.method == "GET"
    ) as pending:
        page.click("#offline-run-stop-read")
    return recorded(pending.value, directory, name, report)


def finished_job(page: Page, origin: str, identity: str, directory: Path, name: str, report: dict):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        response = page.request.get(origin + "/api/jobs/" + identity)
        require(response.ok, "exact job read failed")
        value = response.json()
        require(value["id"] == identity, "job polling adopted another ID")
        if value["state"] not in {"queued", "running"}:
            final = recorded(response, directory, name, report)
            require(final["state"] == "finished", "real offline operation failed: " + repr(final))
            return final
        page.wait_for_timeout(25)
    raise TimeoutError("real offline operation did not finish within 30 seconds")


def saved_bytes(workspace: Path, identities: list[str]) -> dict[str, dict]:
    return {identity: inventory(workspace / identity) for identity in identities}


def assert_sealed_originals(workspace: Path, identity: str, stop: dict) -> dict:
    root = workspace / identity
    run = root / "run"
    original = (root / "stop-request.json").read_bytes()
    copy = (run / "stop-request.json").read_bytes()
    require(original == copy, "sealed request differs from the exclusive original command")
    require(sha(original) == stop["request_sha256"], "HTTP request digest differs from original")
    require(json.loads(original) == stop["request"], "HTTP request differs from original document")
    control = json.loads((run / "stop-control.json").read_bytes())
    summary = json.loads((run / "summary.json").read_bytes())
    manifest = json.loads((run / "manifest.json").read_bytes())
    final = json.loads((run / "final-state.json").read_bytes())
    trace = [json.loads(line) for line in (run / "trace.jsonl").read_bytes().splitlines()]
    require(control == summary["stop_control"] == manifest["stop_control"], "control copies differ")
    require(control["job_id"] == control["attempt_id"] == identity, "sealed control changed ID")
    require(control["request_sha256"] == sha(original), "control is not bound to raw command")
    require(
        control["boundary_sequence"] == summary["steps"] == final["sequence"] == 1, "extra action"
    )
    require(control["timestamp_ms"] == 50 and summary["simulated_seconds"] == 0.05, "wrong clock")
    require(len(trace) == 1 and trace[0]["sequence"] == 0, "incomplete or extra action rows")
    require(trace[0]["after_state_sha256"] == summary["final_state_sha256"], "row was not sealed")
    require(
        summary["status"] == "stopped" and summary["reason"] == "operator_stop", "false outcome"
    )
    require(summary["perception_evidence"]["terminal"]["cause"] == "operator_stop", "wrong cause")
    require(
        summary["runtime_evidence"]["terminal"]["policy_evaluated"] is False, "invented policy call"
    )
    require(
        summary["runtime_evidence"]["terminal"]["interruption"]["reason"] == "operator_stop",
        "missing worker interruption",
    )
    for name, expected in manifest["files"].items():
        require(sha((run / name).read_bytes()) == expected, "run member digest mismatch: " + name)
    return {
        "job_id": identity,
        "request_bytes": len(original),
        "request_sha256": sha(original),
        "control": control,
        "manifest_sha256": sha((run / "manifest.json").read_bytes()),
        "trace_rows": len(trace),
        "files": inventory(root),
    }


def start_held_job(page: Page, origin: str, directory: Path, name: str, report: dict) -> str:
    page.select_option("#run-kind", "run")
    page.select_option("#class-select", "assassin")
    page.select_option("#map-select", "builtin")
    page.select_option("#mission-select", "standard")
    page.select_option("#model-select", "pixel")
    page.fill("#seed", "17")
    page.fill("#max-steps", "8")
    preview = click_post(
        page, origin, "/api/task-preview", "#submit-run", directory, name + "-preview", report
    )
    require(preview["ready"] is True, "real source preview was refused")
    accepted = click_post(
        page, origin, "/api/task-starts", "#task-start-confirm", directory, name + "-start", report
    )
    require(accepted["result"]["dispatch"] == "accepted", "explicit source task was not accepted")
    identity = accepted["result"]["job_id"]
    require(re.fullmatch(r"[0-9a-f]{32}", identity), "source task has no exact job ID")
    require(accepted["projection"]["job"]["id"] == identity, "start adopted another job")
    expect(page.locator("#detail-heading")).to_contain_text(identity[:8])
    expect(page.locator("#offline-run-stop-request")).to_be_visible()
    expect(page.locator("#offline-run-stop-request")).to_be_enabled()
    return identity


def stopped_flow(
    page: Page, origin: str, manager, directory: Path, report: dict, *, lost: bool
) -> dict:
    name = "lost-response" if lost else "accepted-stop"
    count_before = len(manager.entries())
    with following_frame_hold(report, name) as (entered, release, hold):
        identity = start_held_job(page, origin, directory, name, report)
        require(entered.wait(10), "real following frame never reached its hold")
        path = origin + "/api/jobs/" + identity + "/stop"
        initial = recorded(page.request.get(path), directory, name + "-initial-stop", report)
        exact_projection(initial, identity, "not_requested")
        require(
            not (manager.root / identity / "run/manifest.json").exists(),
            "held run is already sealed",
        )
        require(len(manager.entries()) == count_before + 1, "one explicit start created extra jobs")
        accepted: dict[str, Any] = {}

        def drop_once(route: Route) -> None:
            if route.request.method != "POST":
                route.continue_()
                return
            require(not accepted, "browser automatically repeated its stop POST")
            actual = route.fetch()
            accepted.update(
                recorded(
                    actual,
                    directory,
                    name + "-server-stop-response",
                    report,
                    request=route.request.post_data,
                )
            )
            require(actual.status == 202, "lost response was not the first accepted stop")
            route.abort("failed")

        before_posts = len(report["posts"])
        try:
            if lost:
                page.route(path, drop_once)
                page.click("#offline-run-stop-request")
                expect(page.locator("#offline-run-stop-read")).to_be_visible()
                expect(page.locator("#offline-run-stop-read")).to_be_enabled()
                deadline = time.monotonic() + 10
                while not accepted and time.monotonic() < deadline:
                    page.wait_for_timeout(10)
                require(bool(accepted), "authored loss occurred before a real service acceptance")
                # A fixed-ID read can reconcile the actual accepted command.
                pending = click_read(
                    page, origin, identity, directory, name + "-pending-query", report
                )
            else:
                accepted.update(
                    click_post(
                        page,
                        origin,
                        "/api/jobs/" + identity + "/stop",
                        "#offline-run-stop-request",
                        directory,
                        name + "-stop-response",
                        report,
                    )
                )
                pending = click_read(
                    page, origin, identity, directory, name + "-pending-query", report
                )
            exact_projection(accepted, identity, "requested")
            exact_projection(pending, identity, "requested")
            expect(page.locator("#offline-run-stop-status")).to_contain_text("停止请求已保存")
            expect(page.locator("#offline-run-stop-status")).to_contain_text("尚未确认任务已经停止")
            expect(page.locator("#offline-run-stop-request")).to_be_hidden()
            require(not release.is_set(), "the authored hold was released before pending evidence")
            running = recorded(
                page.request.get(origin + "/api/jobs/" + identity),
                directory,
                name + "-still-running",
                report,
            )
            require(
                running["state"] == "running" and running["result"] is None,
                "request fabricated a terminal result",
            )
            original = (manager.root / identity / "stop-request.json").read_bytes()
            require(sha(original) == accepted["request_sha256"], "accepted command bytes differ")
            require(
                not (manager.root / identity / "run/trace.jsonl").exists(),
                "partial row was presented as a sealed trace",
            )
            hold["accepted_while_running"] = True
            hold["accepted_request_sha256"] = sha(original)
            screenshot(page, directory, name + "-pending-desktop.png", report)
            page.set_viewport_size({"width": 390, "height": 844})
            screenshot(page, directory, name + "-pending-mobile.png", report)
            page.set_viewport_size({"width": 1440, "height": 1080})
            posts = report["posts"][before_posts:]
            require(
                len(posts) == 1 and posts[0]["url"] == path and posts[0]["body"] == "{}",
                "stop or recovery made an extra POST",
            )
            require(len(manager.entries()) == count_before + 1, "stop query created a second job")
            release.set()
            finished = finished_job(
                page, origin, identity, directory, name + "-finished-job", report
            )
            require(finished["outcome"] == "stopped", "released worker did not stop")
            sealed = click_read(page, origin, identity, directory, name + "-sealed-query", report)
            exact_projection(sealed, identity, "stopped")
            page.locator("#run-list").get_by_role(
                "button", name="查看 " + identity[:6], exact=True
            ).click()
            expect(page.locator("#detail-status")).to_have_text("已停止")
            expect(page.locator("#offline-run-stop-status")).to_have_text(
                "离线任务已停止，已发生的动作和停止位置保存在本次记录中。"
            )
            expect(page.locator("#offline-run-stop-request")).to_be_hidden()
            screenshot(page, directory, name + "-finished-desktop.png", report)
            page.set_viewport_size({"width": 390, "height": 844})
            screenshot(page, directory, name + "-finished-mobile.png", report)
            page.set_viewport_size({"width": 1440, "height": 1080})
            result = assert_sealed_originals(manager.root, identity, sealed)
            result["lost_post_response"] = lost
            result["actual_stop_posts"] = len(report["posts"]) - before_posts
            require(result["actual_stop_posts"] == 1, "post-release query repeated stop")
            result["projection"] = sealed
            if not lost:
                result["saved_run_events"] = verify_saved_run_events(
                    page, origin, directory, "operator-stop", manager.root, stopped=True
                )
            return result
        finally:
            release.set()
            if lost:
                page.unroute(path, drop_once)


def derived_flow(
    page: Page, origin: str, manager, directory: Path, report: dict, source: dict
) -> dict:
    identity = source["job_id"]
    before = inventory(manager.root / identity)
    created: dict[str, dict] = {}
    for kind in ("replay", "reinfer", "export_bundle", "verify_bundle"):
        source_id = created["export_bundle"]["id"] if kind == "verify_bundle" else identity
        command = json.dumps({"kind": kind, "source": source_id}, separators=(",", ":"))
        report["explicit_derived_posts"].append({"url": origin + "/api/jobs", "body": command})
        response = page.request.post(
            origin + "/api/jobs",
            data=command,
            headers={"Content-Type": "application/json", "Origin": origin},
        )
        posted = recorded(
            response, directory, "derived-" + kind + "-submitted", report, request=command
        )
        require(response.status == 202, "derived operation was not accepted")
        detail = finished_job(
            page, origin, posted["id"], directory, "derived-" + kind + "-finished", report
        )
        require(
            detail["kind"] == kind and detail["config"]["source"] == source_id,
            "derived source binding changed",
        )
        require(
            detail["outcome"] == "verified" and detail["result"]["verified"] is True,
            "derived verification failed",
        )
        result = detail["result"]
        if kind != "replay":
            require(
                result["recorded_status"] == "stopped",
                "derived verification lost the source result",
            )
        else:
            require(
                result["scope"] == "deterministic_simulator"
                and result["perception_reproduced"] is False,
                "action replay scope changed",
            )
        if kind == "reinfer":
            require(
                result["trace_steps_compared"] == 1 and result["frames_reinferred"] == 2,
                "reinference truncated its control boundary",
            )
            require(result["belief_frames_recomputed"] == 2, "terminal belief was not recomputed")
            require(
                result["terminal_runtime_compared"] is True and result["files_unchanged"] is True,
                "reinference skipped terminal evidence",
            )
            require(
                result["perception_reproduced"] is True and result["policy_reproduced"] is True,
                "reinference was only an action replay",
            )
        else:
            require(
                result["steps_replayed"] == 1, "derived operation did not replay the exact action"
            )
        if kind in {"export_bundle", "verify_bundle"}:
            require(
                result["recorded_reason"] == "operator_stop", "portable bundle changed stop cause"
            )
            require(
                result["source_manifest_sha256"] == source["manifest_sha256"],
                "portable source changed",
            )
            require(
                result["layer_projection_verified"] is True,
                "portable layered projection did not verify",
            )
        registration = recorded(
            page.request.get(origin + "/api/saved-run-evidence/" + detail["id"]),
            directory,
            "derived-" + kind + "-registration",
            report,
        )
        require(
            registration["attempt_denominator_contribution"] == 0,
            "derived operation added an attempt",
        )
        created[kind] = {"id": detail["id"], "source": source_id, "result": result}
        require(
            inventory(manager.root / identity) == before,
            "derived operation changed original run bytes",
        )
    catalog = recorded(
        page.request.get(origin + "/api/saved-run-evidence"),
        directory,
        "saved-run-catalog-after-derived",
        report,
    )
    require(
        catalog["attempt_denominator"] == 2 and catalog["registered_attempts"] == 2,
        "stops or derived operations changed the attempt denominator",
    )
    require(
        catalog["derived_jobs_increase_denominator"] is False,
        "derived denominator contract changed",
    )
    return created


def reopened_flow(
    page: Page,
    origin: str,
    manager,
    directory: Path,
    report: dict,
    sources: list[dict],
    jobs: list[dict],
) -> None:
    before = saved_bytes(manager.root, [row["job_id"] for row in sources])
    post_count = len(report["posts"])
    page.goto(origin + "/#runs")
    expect(page.locator("#connection-label")).to_have_text("本机已连接")
    expect(page.locator("#run-count")).to_have_text(str(len(jobs)))
    for index, source in enumerate(sources):
        identity = source["job_id"]
        with page.expect_response(
            lambda response: (
                response.url == origin + "/api/jobs/" + identity + "/stop"
                and response.request.method == "GET"
            )
        ) as pending:
            page.locator("#run-list").get_by_role(
                "button", name="查看 " + identity[:6], exact=True
            ).click()
        value = recorded(pending.value, directory, "reopened-" + str(index) + "-stop", report)
        exact_projection(value, identity, "stopped")
        require(
            value["request_sha256"] == source["request_sha256"], "restart changed original request"
        )
        require(
            value["request"] == source["projection"]["request"], "restart rewrote original command"
        )
        expect(page.locator("#offline-run-stop-status")).to_have_text(
            "离线任务已停止，已发生的动作和停止位置保存在本次记录中。"
        )
        expect(page.locator("#offline-run-stop-request")).to_be_hidden()
        require(
            assert_sealed_originals(manager.root, identity, value)
            == {
                key: source[key]
                for key in (
                    "job_id",
                    "request_bytes",
                    "request_sha256",
                    "control",
                    "manifest_sha256",
                    "trace_rows",
                    "files",
                )
            },
            "reopen changed sealed evidence",
        )
        page.set_viewport_size({"width": 390, "height": 844})
        screenshot(page, directory, "reopened-" + str(index) + "-mobile.png", report)
        page.set_viewport_size({"width": 1440, "height": 1080})
    current = recorded(page.request.get(origin + "/api/jobs"), directory, "reopened-jobs", report)
    require(current == jobs, "new origin or passive reads changed job rows")
    require(
        saved_bytes(manager.root, list(before)) == before, "new origin changed saved original bytes"
    )
    require(len(report["posts"]) == post_count, "new origin or historical inspection made a POST")
    report["reopened_origin_posts"] = 0
    report["reopened_job_count"] = len(current)
    report["reopened_originals_unchanged"] = True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--screenshots", type=Path, required=True)
    parser.add_argument(
        "--browser", default=shutil.which("google-chrome") or shutil.which("chromium")
    )
    args = parser.parse_args()
    require(not args.output.exists() and not args.screenshots.exists(), "preserve prior evidence")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.screenshots.mkdir(parents=True)
    before = source_receipt()
    report: dict[str, Any] = {
        "scope": "actual_chromium_real_http_project_owned_offline_simulator_cooperative_stop",
        "passed": False,
        "source_before": before,
        "actual_browser_execution": False,
        "actual_http_execution": False,
        "actual_simulator_execution": False,
        "authored_execution_hold": "second_real_lab_Frames_apply_only",
        "authored_response_fault": "one_real_stop_POST_fetch_then_abort",
        "native_execution": False,
        "real_client_result": False,
        "ready_for_user_acceptance": False,
        "page_errors": [],
        "unexpected_external_requests": [],
        "browser_requests": [],
        "posts": [],
        "explicit_derived_posts": [],
    }
    ports: set[int] = set()
    page: Page | None = None
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=args.browser, headless=True, args=["--no-sandbox"]
            )
            report["actual_browser_execution"] = True
            report["browser_version"] = browser.version
            try:
                workspace = args.screenshots / "workspace"
                with application(workspace, report, ports) as (origin, manager):
                    report["actual_http_execution"] = True
                    context = browser.new_context(viewport={"width": 1440, "height": 1080})
                    page = context.new_page()
                    observe(page, origin, report)
                    page.goto(origin + "/#runs")
                    expect(page.locator("#connection-label")).to_have_text("本机已连接")
                    require(manager.entries() == [], "fresh workspace already has tasks")
                    sources = [
                        stopped_flow(page, origin, manager, args.screenshots, report, lost=False),
                        stopped_flow(page, origin, manager, args.screenshots, report, lost=True),
                    ]
                    report["stopped_sources"] = sources
                    report["derived"] = derived_flow(
                        page, origin, manager, args.screenshots, report, sources[0]
                    )
                    jobs = recorded(
                        page.request.get(origin + "/api/jobs"),
                        args.screenshots,
                        "jobs-before-reopen",
                        report,
                    )
                    require(
                        len(jobs) == 6,
                        "two source attempts plus four derived operations changed job count",
                    )
                    original_files = saved_bytes(workspace, [row["job_id"] for row in sources])
                    context.close()
                    page = None
                require(
                    saved_bytes(workspace, list(original_files)) == original_files,
                    "normal shutdown changed originals",
                )
                with application(workspace, report, ports) as (new_origin, manager):
                    require(new_origin != origin, "reopen did not use a fresh origin")
                    context = browser.new_context(viewport={"width": 1440, "height": 1080})
                    page = context.new_page()
                    observe(page, new_origin, report)
                    reopened_flow(
                        page, new_origin, manager, args.screenshots, report, sources, jobs
                    )
                    context.close()
                    page = None
                require(
                    saved_bytes(workspace, list(original_files)) == original_files,
                    "reopened server shutdown changed originals",
                )
                report["original_files"] = original_files
            finally:
                if page is not None:
                    try:
                        capture_screenshot(page, args.screenshots, "failure.png", report)
                    except Exception as error:
                        report["failure_screenshot_error"] = (
                            type(error).__name__ + ": " + str(error)
                        )
                browser.close()
                report["browser_disconnected_after_close"] = not browser.is_connected()
        require(not report["page_errors"], "uncaught browser errors")
        require(not report["unexpected_external_requests"], "unexpected external requests")
        require(
            len(report["posts"]) == 6, "expected two previews, two starts and two explicit stops"
        )
        allowed = {"/api/task-preview", "/api/task-starts"}
        allowed.update("/api/jobs/" + row["job_id"] + "/stop" for row in report["stopped_sources"])
        require(
            all(any(row["url"].endswith(path) for path in allowed) for row in report["posts"]),
            "unexpected browser POST capability",
        )
        require(len(report["explicit_derived_posts"]) == 4, "derived operation count changed")
        report["passed"] = True
    except Exception as error:
        report["error"] = type(error).__name__ + ": " + str(error)
        raise
    finally:
        report["source_after"] = source_receipt()
        report["source_unchanged"] = report["source_after"] == before
        report["passed"] = report["passed"] and report["source_unchanged"]
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        require(report["source_unchanged"], "browser verification changed source inputs")
    print(json.dumps({"passed": True, "output": str(args.output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
