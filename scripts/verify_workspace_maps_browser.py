"""Verify saved synthetic maps through real Chromium, HTTP, execution and reopening."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.request import urlopen

from playwright.sync_api import APIResponse, Page, Route, expect, sync_playwright


def require(condition: object, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def decoded(response: APIResponse) -> Any:
    require(response.ok, f"HTTP {response.status}: {response.text()[:500]}")
    return response.json()


@contextmanager
def server(args: argparse.Namespace, directory: Path, attempt: int, report: dict):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    environment = os.environ.copy()
    if args.server_python != sys.executable:
        # An explicitly supplied installed interpreter must not import the checkout.
        environment.pop("PYTHONPATH", None)
    command = [
        args.server_python,
        "-m",
        "maple_vision",
        "workbench",
        "--workspace",
        str(directory / "workspace"),
        "--examples",
        str(args.examples),
        "--port",
        str(port),
    ]
    record = {"attempt": attempt, "command": command}
    report.setdefault("servers", []).append(record)
    with (directory / f"server-{attempt}.log").open("xb") as log:
        with subprocess.Popen(command, stdout=log, stderr=log, env=environment) as process:
            record["pid"] = process.pid
            try:
                deadline = time.monotonic() + 25
                while time.monotonic() < deadline:
                    require(process.poll() is None, "workbench exited before HTTP startup")
                    try:
                        with urlopen(url + "/api/content", timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(0.1)
                else:
                    raise TimeoutError("workbench did not accept HTTP requests")
                yield url
            finally:
                # This is a development HTTP-server restart, not a native exit qualification.
                record["exit_before_shutdown"] = process.poll()
                record["terminate_requested"] = record["exit_before_shutdown"] is None
                if record["terminate_requested"]:
                    process.terminate()
                try:
                    record["exit_code"] = process.wait(timeout=30)
                    record["kill_requested"] = False
                except subprocess.TimeoutExpired:
                    record["kill_requested"] = True
                    process.kill()
                    record["exit_code"] = process.wait(timeout=10)
                    raise


def capture_failure(page: Page, path: Path, report: dict[str, Any]) -> None:
    """Keep a renderer crash from replacing the operation's original exception."""
    try:
        page.screenshot(path=str(path), full_page=True)
    except Exception as error:
        report.setdefault("failure_capture_errors", []).append(
            {"path": str(path), "type": type(error).__name__, "message": str(error)}
        )


def wait_job(page: Page, url: str, identity: str) -> dict:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        result = decoded(page.request.get(f"{url}/api/jobs/{identity}"))
        if result["state"] not in {"queued", "running"}:
            require(result["state"] == "finished", "job did not finish: " + repr(result))
            return result
        page.wait_for_timeout(100)
    raise TimeoutError("authored map job did not finish within 60 seconds")


def submit(page: Page, url: str, kind: str, source: str | None = None) -> dict:
    page.select_option("#run-kind", kind)
    if source is not None:
        expect(page.locator(f'#source-select option[value="{source}"]')).to_have_count(1)
        page.select_option("#source-select", source)
    expect(page.locator("#submit-run")).to_be_enabled()
    if kind == "run":
        page.click("#submit-run")
        expect(page.locator("#task-start-confirm")).to_be_enabled()
        with page.expect_response(
            lambda response: (
                response.url == url + "/api/task-starts" and response.request.method == "POST"
            )
        ) as pending_start:
            page.click("#task-start-confirm")
        record = decoded(pending_start.value)
        require(record["result"]["dispatch"] == "accepted", "explicit start was not accepted")
        require(record["projection"]["job_binding"] == "matched", "start has no bound actual job")
        identity = record["result"]["job_id"]
        require(record["projection"]["job"]["id"] == identity, "start job identity mismatch")
        return wait_job(page, url, identity)
    with page.expect_response(
        lambda response: response.url == url + "/api/jobs" and response.request.method == "POST"
    ) as pending:
        page.click("#submit-run")
    identity = decoded(pending.value)["id"]
    return wait_job(page, url, identity)


def edit_and_validate(page: Page, spawn: int) -> None:
    page.get_by_label("横坐标 X", exact=True).fill(str(spawn))
    expect(page.locator("#save")).to_be_disabled()
    page.click("#validate")
    expect(page.locator("#save")).to_be_enabled()


def save(page: Page, url: str) -> dict:
    with page.expect_response(url + "/api/map-studio/maps") as pending:
        page.click("#save")
    value = decoded(pending.value)
    expect(page.locator("#open-saved")).to_be_visible()
    expect(page.locator("#open-saved")).to_have_attribute(
        "href", "/?map=" + value["selection_id"] + "#runs"
    )
    return value


def exercise_first(page: Page, url: str, args: argparse.Namespace, report: dict) -> dict:
    page.goto(url + "/map-studio")
    page.locator("#import").set_input_files(args.examples / "maps/three-map-fixture.json")
    expect(page.locator("#save")).to_be_enabled()
    first_map = page.locator("#map").input_value()
    original_spawn = int(page.get_by_label("横坐标 X", exact=True).input_value())
    edit_and_validate(page, original_spawn + 1)
    first = save(page, url)
    require(first["created"] is True, "first content was not newly saved")

    edit_and_validate(page, original_spawn + 2)
    held: list[tuple[Route, APIResponse]] = []

    def delay_response(route: Route) -> None:
        # Complete the actual save first; only delivery of its response is delayed.
        held.append((route, route.fetch()))

    pattern = "**/api/map-studio/maps"
    page.route(pattern, delay_response)
    with page.expect_request(pattern):
        page.click("#save")
    deadline = time.monotonic() + 10
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    require(len(held) == 1, "expected one completed save with a delayed response")
    middle = decoded(held[0][1])
    page.get_by_label("横坐标 X", exact=True).fill(str(original_spawn + 3))
    held[0][0].fulfill(response=held[0][1])
    page.unroute(pattern)
    page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    expect(page.locator("#status")).to_contain_text("等待校验")
    expect(page.locator("#save")).to_be_disabled()
    expect(page.locator("#export")).to_be_disabled()
    expect(page.locator("#open-saved")).to_be_hidden()
    expect(page.get_by_label("横坐标 X", exact=True)).to_have_value(str(original_spawn + 3))
    page.click("#validate")
    expect(page.locator("#save")).to_be_enabled()
    latest = save(page, url)
    versions = [first, middle, latest]
    require(len({value["selection_id"] for value in versions}) == 3, "versions were overwritten")
    for offset, value in enumerate(versions, 1):
        manifest = decoded(page.request.get(url + "/api/map-studio/maps/" + value["selection_id"]))
        require(manifest == value["manifest"], "saved content changed after another save")
        selected = next(row for row in manifest["content"]["maps"] if row["id"] == first_map)
        require(selected["spawn_x"] == original_spawn + offset, "saved coordinate differs")
    report["saved_versions"] = [
        {key: value[key] for key in ("selection_id", "pack_id", "version", "content_sha256")}
        for value in versions
    ]
    report["completed_save_response_cannot_relabel_new_draft"] = True

    page.select_option("#saved-maps", first["selection_id"])
    page.click("#load-saved")
    expect(page.locator("#hash")).to_contain_text(first["content_sha256"])
    expect(page.get_by_label("横坐标 X", exact=True)).to_have_value(str(original_spawn + 1))
    page.screenshot(path=str(args.screenshots / "saved-original-version.png"), full_page=True)
    page.click("#open-saved")
    expect(page.locator("#map-select")).to_have_value(first["selection_id"])
    label = page.locator("#map-select option:checked").inner_text()
    require(first["content_sha256"] not in label, "map selector displays a full implementation ID")
    require(label != first["selection_id"], "map selector lacks a human-readable label")
    require(decoded(page.request.get(url + "/api/jobs")) == [], "opening a map started a job")
    page.select_option("#class-select", "assassin")
    page.select_option("#model-select", "pixel")
    page.select_option("#mission-select", "standard")
    page.select_option("#fault-select", "none")
    page.locator("#max-steps").fill("1500")
    run = submit(page, url, "run")
    require(run["result"]["map_pack"] == first["manifest"], "run used another saved version")
    require(run["outcome"] == "completed", "authored three-map task did not complete")
    replay = submit(page, url, "replay", run["id"])
    require(replay["result"]["verified"] is True, "actual replay did not verify")
    page.screenshot(path=str(args.screenshots / "saved-map-replay.png"), full_page=True)
    report["first_run"] = {"id": run["id"], "outcome": run["outcome"], "map": first["selection_id"]}
    report["first_replay"] = {"id": replay["id"], "result": replay["result"]}
    return {"first": first, "latest": latest, "run": run, "original_spawn": original_spawn}


def exercise_reopened(page: Page, url: str, state: dict, report: dict) -> None:
    first, latest, run = state["first"], state["latest"], state["run"]
    page.goto(url + "/map-studio")
    expect(page.locator(f'#saved-maps option[value="{first["selection_id"]}"]')).to_have_count(1)
    expect(page.locator(f'#saved-maps option[value="{latest["selection_id"]}"]')).to_have_count(1)
    page.select_option("#saved-maps", first["selection_id"])
    page.click("#load-saved")
    expect(page.locator("#hash")).to_contain_text(first["content_sha256"])
    expect(page.get_by_label("横坐标 X", exact=True)).to_have_value(
        str(state["original_spawn"] + 1)
    )
    require(
        decoded(page.request.get(f"{url}/api/jobs/{run['id']}"))["result"] == run["result"],
        "server restart changed the completed run result",
    )
    page.click("#open-saved")
    expect(page.locator("#map-select")).to_have_value(first["selection_id"])
    replay = submit(page, url, "replay", run["id"])
    require(replay["result"]["verified"] is True, "reopened server did not replay original bytes")
    report["reopened_replay"] = {"id": replay["id"], "result": replay["result"]}
    report["saved_versions_survive_server_restart"] = True
    report["original_run_survives_new_versions_and_restart"] = True


def main() -> None:
    repository = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--browser", default=shutil.which("google-chrome") or shutil.which("chromium")
    )
    parser.add_argument("--server-python", default=sys.executable)
    parser.add_argument("--examples", type=Path, default=repository / "examples")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    require(args.browser, "a Chromium executable is required")
    args.output = args.output.absolute()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.screenshots = args.screenshots or args.output.parent / "workspace-map-screenshots"
    args.screenshots.mkdir(parents=True, exist_ok=True)
    directory = args.output.parent / (args.output.stem + "-data")
    directory.mkdir()  # Never overwrite an earlier browser attempt or its failure evidence.
    errors: list[str] = []
    report: dict[str, Any] = {
        "scope": "authored_synthetic_workspace_maps_browser",
        "passed": False,
        "ready_for_user_acceptance": False,
        "page_errors": errors,
    }
    try:
        with sync_playwright() as playwright:
            with playwright.chromium.launch(
                executable_path=args.browser, headless=True, args=["--no-sandbox"]
            ) as browser:
                report["chromium"] = browser.version
                with server(args, directory, 1, report) as url:
                    page = browser.new_page(viewport={"width": 1280, "height": 900})
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    try:
                        state = exercise_first(page, url, args, report)
                    except Exception:
                        capture_failure(page, args.screenshots / "first-failure.png", report)
                        raise
                    finally:
                        page.close()
                with server(args, directory, 2, report) as url:
                    page = browser.new_page(viewport={"width": 1280, "height": 900})
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    try:
                        exercise_reopened(page, url, state, report)
                    except Exception:
                        capture_failure(page, args.screenshots / "reopen-failure.png", report)
                        raise
                    finally:
                        page.close()
                require(not errors, "browser page errors: " + repr(errors))
                report["passed"] = True
    except Exception as error:
        report["error"] = {"type": type(error).__name__, "message": str(error)}
        raise
    finally:
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(json.dumps({"passed": report["passed"], "report": str(args.output)}))


if __name__ == "__main__":
    main()
