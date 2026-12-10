"""Actual Chromium/HTTP task preview, durable refusal and lost-response history.

The service and simulator are real. The mission replacement and dropped browser
response are explicitly authored faults; no native or real-client claim follows.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import socket
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.request import urlopen

import uvicorn
from playwright.sync_api import APIResponse, Page, Response, Route, expect, sync_playwright

from maple_vision.workbench_api import create_app

ROOT = Path(__file__).resolve().parents[1]
INPUTS = (
    "src/maple_vision/workbench.py",
    "src/maple_vision/workbench_api.py",
    "src/maple_vision/task_start.py",
    "src/maple_vision/task_start_api.py",
    "src/maple_vision/resources/workbench/app.js",
    "src/maple_vision/resources/workbench/task-start-preview.js",
    "src/maple_vision/resources/workbench/app.css",
    "src/maple_vision/resources/workbench/index.html",
    "scripts/verify_task_start_preview_browser.py",
)


def require(value: object, message: str) -> None:
    if not value:
        raise RuntimeError(message)


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def source_receipt() -> dict[str, str]:
    return {name: sha((ROOT / name).read_bytes()) for name in INPUTS}


def inventory(root: Path) -> dict[str, dict[str, int | str]]:
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): {
            "bytes": path.stat().st_size,
            "sha256": sha(path.read_bytes()),
            "mtime_ns": path.stat().st_mtime_ns,
            "inode": path.stat().st_ino,
        }
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@contextmanager
def application(workspace: Path, report: dict[str, Any], ports: set[int]):
    while True:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        if port not in ports:
            ports.add(port)
            break
    app = create_app(workspace, ROOT / "examples")
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    )
    worker = threading.Thread(target=server.run, name="task-start-browser-http", daemon=True)
    row = {"port": port, "shutdown_method": "held_uvicorn_should_exit", "forced_termination": False}
    report.setdefault("servers", []).append(row)
    worker.start()
    origin = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            require(worker.is_alive(), "HTTP worker exited before startup")
            try:
                with urlopen(origin + "/api/task-starts", timeout=1) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(0.05)
        else:
            raise TimeoutError("task start HTTP server did not start")
        yield origin, app.state.manager
    finally:
        server.should_exit = True
        worker.join(15)
        row["thread_exited"] = not worker.is_alive()
        require(not worker.is_alive(), "server did not finish its lifespan shutdown")


def recorded(
    response: APIResponse | Response,
    directory: Path,
    name: str,
    report: dict,
    *,
    request: str | None = None,
) -> Any:
    folder = directory / "http"
    folder.mkdir(exist_ok=True)
    raw = response.body()
    path = folder / (name + ".json")
    require(not path.exists(), "original HTTP receipt would be overwritten")
    path.write_bytes(raw)
    row = {
        "file": str(path.relative_to(directory)),
        "status": response.status,
        "bytes": len(raw),
        "sha256": sha(raw),
    }
    if request is not None:
        command = request.encode("utf-8")
        request_path = folder / (name + "-request.json")
        require(not request_path.exists(), "original command would be overwritten")
        request_path.write_bytes(command)
        row["request"] = {
            "file": str(request_path.relative_to(directory)),
            "bytes": len(command),
            "sha256": sha(command),
        }
    report.setdefault("http_originals", []).append(row)
    require(200 <= response.status < 300, f"HTTP {response.status}: {raw[:300]!r}")
    return json.loads(raw)


def click_post(
    page: Page, origin: str, path: str, selector: str, directory: Path, name: str, report: dict
) -> dict:
    with page.expect_response(
        lambda response: response.url == origin + path and response.request.method == "POST"
    ) as pending:
        page.click(selector)
    response = pending.value
    require(response.request.post_data is not None, "explicit POST has no original command")
    return recorded(response, directory, name, report, request=response.request.post_data)


def capture_screenshot(page: Page, directory: Path, name: str, report: dict) -> None:
    path = directory / name
    require(not path.exists(), "screenshot would be overwritten")
    page.screenshot(path=str(path), full_page=True)
    raw = path.read_bytes()
    geometry = page.evaluate(
        """() => ({innerWidth, rootWidth: document.documentElement.scrollWidth,
          bodyWidth: document.body.scrollWidth,
          outsideViewport: [...document.querySelectorAll('#view-runs *')]
            .map(element => { const box = element.getBoundingClientRect();
              const style = getComputedStyle(element);
              return {id: element.id, tag: element.tagName, className: element.className,
                left: box.left, right: box.right, width: box.width, height: box.height,
                position: style.position, overflow: style.overflow}; })
            .filter(box => box.width && box.height && (box.right > innerWidth || box.left < 0))
            .slice(0, 80)})"""
    )
    geometry_path = path.with_suffix(".layout.json")
    require(not geometry_path.exists(), "layout evidence would be overwritten")
    geometry_path.write_text(
        json.dumps(geometry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    report.setdefault("screenshots", []).append(
        {"file": name, "bytes": len(raw), "sha256": sha(raw), "layout": geometry}
    )


def screenshot(page: Page, directory: Path, name: str, report: dict) -> None:
    capture_screenshot(page, directory, name, report)
    require(
        page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"),
        "page has horizontal overflow",
    )


def settle_job(page: Page, origin: str, identity: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        value = page.request.get(origin + "/api/jobs/" + identity).json()
        if value["state"] not in {"queued", "running"}:
            require(value["state"] == "finished", "actual simulator task failed: " + repr(value))
            return value
        page.wait_for_timeout(50)
    raise TimeoutError("actual task did not finish within the bounded check")


def observe(page: Page, origin: str, report: dict) -> None:
    page.on("pageerror", lambda error: report["page_errors"].append(str(error)))

    def request_seen(request):
        if not request.url.startswith(origin + "/"):
            report["unexpected_external_requests"].append(request.url)
        if request.method == "POST":
            report["posts"].append({"url": request.url, "body": request.post_data})

    page.on("request", request_seen)


def initial_flow(page: Page, origin: str, manager, directory: Path, report: dict) -> dict:
    page.goto(origin + "/#runs")
    expect(page.locator("#connection-label")).to_have_text("本机已连接")
    expect(page.locator("#task-start-count")).to_have_text("0")
    page.select_option("#class-select", "assassin")
    page.select_option("#map-select", "builtin")
    page.select_option("#mission-select", "standard")
    page.fill("#max-steps", "24")
    first = click_post(
        page, origin, "/api/task-preview", "#submit-run", directory, "preview-1", report
    )
    require(first["ready"] is True, "first preview was not ready")
    expect(page.locator("#task-start-confirm")).to_be_enabled()
    expect(page.locator("#task-preview-content")).to_contain_text("战斗 → 拾取 → 对话")
    expect(page.locator("#task-preview-content")).to_contain_text("当前游戏资源未读取")
    second = click_post(
        page, origin, "/api/task-preview", "#submit-run", directory, "preview-repeat", report
    )
    require(first == second, "unchanged previews have different semantics or hashes")
    require(manager.entries() == [], "preview created a job")
    require(not (manager.root / "task-starts").exists(), "preview created a start archive")
    page.fill("#seed", "7")
    expect(page.locator("#task-start-confirm")).to_be_hidden()
    expect(page.locator("#task-preview-status")).to_contain_text("重新预览")

    # A real response for the old body arrives after the editor has changed.
    held: list[Route] = []
    page.route(origin + "/api/task-preview", lambda route: held.append(route))
    page.click("#submit-run")
    expect(page.locator("#submit-run")).to_have_text("正在预览…")
    page.fill("#seed", "8")
    require(len(held) == 1, "pending preview route was not held exactly once")
    reply = held[0].fetch()
    recorded(reply, directory, "late-preview", report, request=held[0].request.post_data)
    held[0].fulfill(response=reply)
    page.unroute(origin + "/api/task-preview")
    page.wait_for_timeout(50)
    expect(page.locator("#task-start-confirm")).to_be_hidden()
    require(manager.entries() == [], "late preview created a job")
    report["late_preview_did_not_restore_confirmation"] = True

    content = page.request.get(origin + "/api/content").json()
    conditional = next(
        (selection, mission)
        for selection, missions in content["mission_options"].items()
        for mission in missions
        if content["missions"][mission] and content["missions"][mission]["schema_version"] == 3
    )
    page.select_option("#map-select", conditional[0])
    page.select_option("#mission-select", conditional[1])
    branch = click_post(
        page, origin, "/api/task-preview", "#submit-run", directory, "conditional-preview", report
    )
    require(branch["preview"]["mission"]["conditional"], "chosen mission is not conditional")
    expect(page.locator("#task-preview-content")).to_contain_text("各分支不一定都会经过")
    transition_count = sum(len(s["transitions"]) for s in branch["preview"]["mission"]["stages"])
    require(transition_count > 0, "conditional mission has no original transitions")
    expect(page.locator(".task-preview-branch")).to_have_count(transition_count)
    screenshot(page, directory, "conditional-preview-desktop.png", report)
    page.set_viewport_size({"width": 390, "height": 844})
    screenshot(page, directory, "conditional-preview-mobile.png", report)
    page.set_viewport_size({"width": 1440, "height": 1080})

    page.click('[data-view="content"]')
    page.click('[data-view="runs"]')
    expect(page.locator("#task-start-confirm")).to_be_hidden()
    page.select_option("#map-select", "builtin")
    page.select_option("#mission-select", "standard")
    click_post(
        page, origin, "/api/task-preview", "#submit-run", directory, "accepted-preview", report
    )
    accepted = click_post(
        page, origin, "/api/task-starts", "#task-start-confirm", directory, "accepted-start", report
    )
    require(accepted["result"]["dispatch"] == "accepted", "explicit task was not dispatched")
    require(accepted["projection"]["job_binding"] == "matched", "actual job is not bound")
    identity = accepted["result"]["job_id"]
    require(accepted["projection"]["job"]["id"] == identity, "job identity differs")
    settle_job(page, origin, identity)
    require(len(manager.entries()) == 1, "one explicit start did not create exactly one job")
    expect(page.locator("#task-start-count")).to_have_text("1")

    # The service's actual mission changes between preview and explicit start.
    # This mutates only this authored test manager, not the shipped source.
    click_post(page, origin, "/api/task-preview", "#submit-run", directory, "stale-preview", report)
    original_mission = manager.missions["standard"]
    manager.missions["standard"] = manager.missions["talk-then-clear"]
    try:
        rejected = click_post(
            page,
            origin,
            "/api/task-starts",
            "#task-start-confirm",
            directory,
            "stale-start",
            report,
        )
    finally:
        manager.missions["standard"] = original_mission
    require(rejected["result"]["code"] == "stale_preview", "changed mission was not refused")
    require(rejected["result"]["precheck"] == "rejected", "refusal did not retain precheck")
    require(rejected["result"]["dispatch"] == "not_attempted", "refused intent was dispatched")
    require(rejected["result"]["job_id"] is None, "refused intent invented a job")
    require(len(manager.entries()) == 1, "stale preview created another job")
    expect(page.locator("#task-start-count")).to_have_text("2")

    click_post(page, origin, "/api/task-preview", "#submit-run", directory, "lost-preview", report)
    lost: dict[str, Any] = {}

    def drop_after_acceptance(route: Route) -> None:
        if route.request.method != "POST":
            route.continue_()
            return
        require(not lost, "the browser repeated its start POST")
        actual = route.fetch()
        lost.update(
            recorded(
                actual,
                directory,
                "lost-start-server-response",
                report,
                request=route.request.post_data,
            )
        )
        route.abort("failed")

    page.route(origin + "/api/task-starts", drop_after_acceptance)
    posts_before = sum(row["url"] == origin + "/api/task-starts" for row in report["posts"])
    page.click("#task-start-confirm")
    expect(page.locator("#task-start-reconcile")).to_be_visible()
    expect(page.locator("#task-start-reconcile")).to_be_enabled()
    expect(page.locator("#task-start-status")).to_contain_text("页面不会重发开始")
    require(lost["result"]["dispatch"] == "accepted", "lost response had no actual job")
    settle_job(page, origin, lost["result"]["job_id"])
    page.unroute(origin + "/api/task-starts")
    with page.expect_response(origin + "/api/task-starts/" + lost["request_id"]) as query:
        page.click("#task-start-reconcile")
    recovered = recorded(query.value, directory, "lost-start-query", report)
    require(recovered["request_id"] == lost["request_id"], "query adopted a different request")
    require(recovered["result"] == lost["result"], "query rewrote the immutable result")
    expect(page.locator("#task-preview-status")).to_contain_text("已读取原开始请求")
    expect(page.locator("#task-preview-status")).to_contain_text(lost["request_id"][:8])
    expect(page.locator("#task-preview-status")).to_contain_text("已提交调度")
    expect(page.locator("#task-preview-status")).not_to_contain_text("开始结果不确定")
    report["recovered_request_status"] = page.locator("#task-preview-status").inner_text()
    expect(page.locator("#task-start-count")).to_have_text("3")
    posts_after = sum(row["url"] == origin + "/api/task-starts" for row in report["posts"])
    require(posts_after - posts_before == 1, "lost-response recovery repeated start")
    require(len(manager.entries()) == 2, "lost-response recovery created duplicate jobs")
    report["lost_response_actual_start_posts"] = posts_after - posts_before

    row = page.locator("#task-start-list tr").filter(has_text=rejected["request_id"][:8])
    row.get_by_role("button", name="查看", exact=True).click()
    expect(page.locator("#task-start-detail-status")).to_contain_text("前置检查拒绝")
    expect(page.locator("#task-start-detail-content")).to_contain_text("未创建任务")
    screenshot(page, directory, "start-history-desktop.png", report)
    report["records"] = {"accepted": accepted, "rejected": rejected, "lost_response": recovered}
    return report["records"]


def reopened_flow(page: Page, origin: str, directory: Path, report: dict, saved: dict) -> None:
    before = inventory(directory / "workspace" / "task-starts")
    count = len(report["posts"])
    page.goto(origin + "/#runs")
    expect(page.locator("#task-start-count")).to_have_text("3")
    expect(page.locator("#task-start-confirm")).to_be_hidden()
    for name, original in saved.items():
        current = recorded(
            page.request.get(origin + "/api/task-starts/" + original["request_id"]),
            directory,
            "reopened-" + name,
            report,
        )
        require(current["result"] == original["result"], "reopen rewrote saved start result")
        require(current["config"] == original["config"], "reopen rewrote original config")
        require(current["command_sha256"] == original["command_sha256"], "command digest changed")
    page.locator("#task-start-list tr").filter(
        has_text=saved["lost_response"]["request_id"][:8]
    ).get_by_role("button", name="查看", exact=True).click()
    expect(page.locator("#task-start-detail-status")).to_contain_text("已提交调度")
    page.set_viewport_size({"width": 390, "height": 844})
    screenshot(page, directory, "start-history-reopened-mobile.png", report)
    require(len(report["posts"]) == count, "read-only history or reopen made a POST")
    require(inventory(directory / "workspace" / "task-starts") == before, "history mutated files")
    report["start_files"] = before
    report["reopened_history_posts"] = 0
    report["reopened_jobs"] = recorded(
        page.request.get(origin + "/api/jobs"), directory, "reopened-jobs", report
    )
    require(len(report["reopened_jobs"]) == 2, "reopen changed the actual job count")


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
        "scope": "actual_chromium_real_http_synthetic_tasks_with_authored_failure_boundaries",
        "passed": False,
        "source_before": before,
        "native_execution": False,
        "real_client_result": False,
        "ready_for_user_acceptance": False,
        "page_errors": [],
        "unexpected_external_requests": [],
        "posts": [],
    }
    ports: set[int] = set()
    page: Page | None = None
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=args.browser, headless=True, args=["--no-sandbox"]
            )
            report["browser_version"] = browser.version
            try:
                with application(args.screenshots / "workspace", report, ports) as (
                    origin,
                    manager,
                ):
                    context = browser.new_context(viewport={"width": 1440, "height": 1080})
                    page = context.new_page()
                    observe(page, origin, report)
                    saved = initial_flow(page, origin, manager, args.screenshots, report)
                    context.close()
                    page = None
                before_reopen = inventory(args.screenshots / "workspace" / "task-starts")
                with application(args.screenshots / "workspace", report, ports) as (origin, _):
                    context = browser.new_context(viewport={"width": 1440, "height": 1080})
                    page = context.new_page()
                    observe(page, origin, report)
                    reopened_flow(page, origin, args.screenshots, report, saved)
                    context.close()
                    page = None
                require(
                    inventory(args.screenshots / "workspace" / "task-starts") == before_reopen,
                    "server restart changed original start files",
                )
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
        require(not report["unexpected_external_requests"], "external browser requests")
        require(
            all(
                row["url"].endswith(("/api/task-preview", "/api/task-starts"))
                for row in report["posts"]
            ),
            "unexpected POST capability",
        )
        report["passed"] = True
    except Exception as error:
        report["error"] = type(error).__name__ + ": " + str(error)
        raise
    finally:
        report["source_after"] = source_receipt()
        report["source_unchanged"] = report["source_after"] == before
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        require(report["source_unchanged"], "browser verification changed source inputs")
    print(json.dumps({"passed": True, "output": str(args.output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
