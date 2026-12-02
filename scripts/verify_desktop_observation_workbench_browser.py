"""Drive the real browser UI into actual owned Windows capture, then passive replay."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

import uvicorn
from owned_observation_window import OwnedObservationWindow
from playwright.sync_api import expect, sync_playwright

from maple_vision.desktop_observation_series import ObservationSeriesConfig
from maple_vision.desktop_observation_workbench import DesktopObservationWorkbench
from maple_vision.desktop_window import NativeWindowsBackend, WindowIdentity
from maple_vision.workbench_api import create_app

SOURCES = (
    "src/maple_vision/desktop_observation_workbench.py",
    "src/maple_vision/desktop_observation_api.py",
    "src/maple_vision/desktop_observation_series.py",
    "src/maple_vision/workbench_api.py",
    "src/maple_vision/resources/workbench/desktop-observation.js",
    "src/maple_vision/resources/workbench/index.html",
    "src/maple_vision/resources/workbench/app.js",
    "src/maple_vision/resources/workbench/app.css",
    "scripts/owned_observation_window.py",
    "scripts/verify_desktop_observation_workbench_browser.py",
)


def source_identity() -> dict[str, object]:
    def git(*arguments: str) -> str:
        return subprocess.check_output(["git", *arguments], text=True).strip()

    return {
        "commit": git("rev-parse", "HEAD"),
        "tree": git("rev-parse", "HEAD^{tree}"),
        "tracked_dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
        "files_sha256": {
            name: hashlib.sha256(Path(name).read_bytes()).hexdigest() for name in SOURCES
        },
    }


def browser_path() -> str:
    found = shutil.which("msedge")
    if found:
        return found
    for variable in ("PROGRAMFILES(X86)", "PROGRAMFILES"):
        directory = os.environ.get(variable)
        if directory:
            path = Path(directory) / "Microsoft/Edge/Application/msedge.exe"
            if path.is_file():
                return str(path)
    raise RuntimeError("actual installed Microsoft Edge is required")


def inventory(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


class CountedNativeBackend(NativeWindowsBackend):
    """Count calls while delegating every screen operation to actual Win32."""

    def __init__(self) -> None:
        super().__init__()
        self.captures = 0
        self.enumerations = 0
        self.last_windows: tuple[WindowIdentity, ...] = ()

    def list_windows(self) -> tuple[WindowIdentity, ...]:
        self.enumerations += 1
        self.last_windows = super().list_windows()
        return self.last_windows

    def capture(self, identity: WindowIdentity):
        self.captures += 1
        return super().capture(identity)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("this qualification requires actual Windows")

    output = args.output.absolute()
    output.mkdir(parents=True)
    report: dict[str, object] = {
        "scope": "actual_windows_owned_capture_from_real_workbench_browser",
        "passed": False,
        "browser_headless": True,
        "target_window": "project_owned_tk",
        "real_client_result": False,
        "ready_for_user_acceptance": False,
        "source_before": source_identity(),
    }
    (output / "native-browser-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    forbidden_calls = {"fixture_detector": 0, "onnx_model": 0, "input_authorization": 0}
    page_errors: list[str] = []
    outside_requests: list[str] = []
    title = f"Maple Vision Browser Observation {os.getpid()}"
    window = OwnedObservationWindow(title, output / "owned-window")
    service = None
    server = None
    server_thread = None
    listener = None
    try:
        assert report["source_before"]["tracked_dirty"] is False
        # Its independent process continuously pumps Tk messages while this
        # process waits on HTTP and Playwright. No application-owned GUI thread
        # is blocked waiting for its own cross-thread GetWindowText request.
        report["owned_window_start"] = window.start()
        window.focus()
        backend = CountedNativeBackend()
        service = DesktopObservationWorkbench(
            output / "workspace",
            backend_factory=lambda: backend,
            config=ObservationSeriesConfig(max_frames=6, max_duration_ms=5000, interval_ms=150),
        )
        app = create_app(output / "workspace", desktop_observation_service=service)
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
        )
        server_thread = threading.Thread(
            target=server.run,
            kwargs={"sockets": [listener]},
            name="maple-ui-verification",
            daemon=True,
        )
        server_thread.start()
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            assert server_thread.is_alive(), "workbench server exited during startup"
            time.sleep(0.02)
        assert server.started, "actual workbench HTTP listener did not start"
        origin = f"http://127.0.0.1:{port}"

        def fetch(path: str):
            with urlopen(origin + path, timeout=5) as response:
                return json.loads(response.read(2 * 1024 * 1024))

        def reject(kind: str):
            def forbidden(*_args, **_kwargs):
                forbidden_calls[kind] += 1
                raise AssertionError(f"raw-window UI invoked {kind}")

            return forbidden

        with ExitStack() as guards, sync_playwright() as playwright:
            guards.enter_context(
                patch("maple_vision.vision.PixelPerception.detect", reject("fixture_detector"))
            )
            guards.enter_context(
                patch("maple_vision.onnx_detector.OnnxDetector.__init__", reject("onnx_model"))
            )
            guards.enter_context(
                patch(
                    "maple_vision.desktop_window.DesktopWindowSession.authorize_dispatch",
                    reject("input_authorization"),
                )
            )
            browser = playwright.chromium.launch(executable_path=browser_path(), headless=True)
            report["browser_version"] = browser.version
            try:
                context = browser.new_context(viewport={"width": 1360, "height": 1000})
                context.on(
                    "page",
                    lambda opened: opened.on(
                        "pageerror", lambda error: page_errors.append(str(error))
                    ),
                )
                context.on(
                    "request",
                    lambda request: (
                        outside_requests.append(request.url)
                        if not request.url.startswith(origin + "/")
                        else None
                    ),
                )
                page = context.new_page()
                page.goto(origin + "/#desktop-observation", wait_until="domcontentloaded")
                expect(page.locator("#view-desktop-observation")).to_be_visible()
                expect(page.locator("#desktop-observation-windows-refresh")).to_be_enabled()
                assert backend.enumerations == backend.captures == 0
                expect(page.locator("#desktop-observation-start")).to_be_disabled()

                def choose_target() -> None:
                    page.locator("#desktop-observation-windows-refresh").click()
                    option = page.locator("#desktop-observation-window option").filter(
                        has_text=title
                    )
                    expect(option).to_have_count(1)
                    matches = [item for item in backend.last_windows if item.title == title]
                    assert len(matches) == 1
                    assert matches[0].process_id == report["owned_window_start"]["pid"]
                    report["observed_owned_window"] = asdict(matches[0])
                    token = option.get_attribute("value")
                    assert token
                    expect(page.locator("#desktop-observation-window")).to_have_value("")
                    page.locator("#desktop-observation-window").select_option(token)

                choose_target()
                assert backend.enumerations == 1 and backend.captures == 0
                page.locator("#desktop-observation-start").click()
                expect(page.locator("#desktop-observation-countdown")).to_be_visible()
                # This verifier, not the observation service, focuses its own
                # synthetic window to model the requested manual foreground step.
                window.focus()
                deadline = time.monotonic() + 20
                first = None
                while time.monotonic() < deadline:
                    catalog = fetch("/api/desktop-observation")
                    if catalog["sessions"]:
                        first = catalog["sessions"][0]
                        if first["terminal"]:
                            break
                    page.wait_for_timeout(30)
                assert first and first["terminal"] and first["verified"], first
                assert first["completed_frames"] == backend.captures == 6
                assert first["terminal_reason"] == "frame_limit"
                assert first["owner_identity"] == "unconfirmed" and first["input_enabled"] is False
                expect(page.locator("#desktop-observation-state")).to_have_text("已结束")
                expect(page.locator("#desktop-observation-frames")).to_have_text("6")
                expect(page.locator("#desktop-observation-history-count")).to_have_text("1")
                expect(page.locator("#desktop-observation-stop")).to_be_disabled()
                viewer_url = f"/api/desktop-observation/sessions/{first['id']}/files/index.html"
                link = page.locator(f'#desktop-observation-history a[href="{viewer_url}"]')
                expect(link).to_be_visible()
                page.screenshot(path=output / "completed-desktop.png", full_page=True)
                before = inventory(service.root)
                with page.expect_popup() as popup:
                    link.click()
                viewer = popup.value
                viewer.wait_for_load_state("load")
                expect(viewer.locator("#position")).to_contain_text("1 / 6")

                def loaded_frame(index: int) -> None:
                    for element, filename in (("source", "capture.png"), ("tracks", "tracks.png")):
                        viewer.wait_for_function(
                            "arg => { const image = document.getElementById(arg.id); "
                            "return image.complete && image.naturalWidth === 320 && "
                            "image.naturalHeight === 192 && "
                            "image.currentSrc.endsWith(arg.suffix); }",
                            arg={"id": element, "suffix": f"/frames/{index:06d}/{filename}"},
                        )

                loaded_frame(0)
                viewer.locator("#next").click()
                expect(viewer.locator("#position")).to_contain_text("2 / 6")
                loaded_frame(1)
                viewer.screenshot(path=output / "saved-viewer.png", full_page=True)
                viewer.close()
                page.reload(wait_until="domcontentloaded")
                expect(page.locator("#view-desktop-observation")).to_be_visible()
                expect(page.locator("#desktop-observation-history-count")).to_have_text("1")
                expect(page.locator("#desktop-observation-start")).to_be_disabled()
                assert backend.captures == 6 and backend.enumerations == 1
                assert inventory(service.root) == before
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                page.screenshot(path=output / "completed-mobile.png", full_page=True)
                page.set_viewport_size({"width": 1360, "height": 1000})
                choose_target()
                page.locator("#desktop-observation-start").click()
                expect(page.locator("#desktop-observation-stop")).to_be_enabled()
                page.locator("#desktop-observation-stop").click()
                deadline = time.monotonic() + 10
                second = None
                while time.monotonic() < deadline:
                    second = next(
                        item
                        for item in fetch("/api/desktop-observation")["sessions"]
                        if item["id"] != first["id"]
                    )
                    if second["terminal"]:
                        break
                    page.wait_for_timeout(30)
                assert second and second["terminal"] and second["terminal_reason"] == "manual_stop"
                assert second["completed_frames"] == 0 and backend.captures == 6
                expect(page.locator("#desktop-observation-state")).to_have_text("已结束")
                expect(page.locator("#desktop-observation-frames")).to_have_text("0")
                expect(page.locator("#desktop-observation-history-count")).to_have_text("2")
                expect(page.locator("#desktop-observation-stop")).to_be_disabled()
                page.screenshot(path=output / "stopped-before-capture.png", full_page=True)
                assert not page_errors and not outside_requests
                assert not any(forbidden_calls.values())
                report.update(
                    passed=True,
                    first_job=first,
                    stopped_job=second,
                    native_capture_calls=backend.captures,
                    native_window_enumerations=backend.enumerations,
                    passive_viewer_and_reload_bytes_unchanged=True,
                    page_errors=page_errors,
                    non_local_requests=outside_requests,
                    forbidden_calls=forbidden_calls,
                )
            finally:
                browser.close()
    except BaseException as exc:
        report["passed"] = False
        report["failure"] = {"type": type(exc).__name__, "message": str(exc)}
        raise
    finally:
        if server is not None:
            server.should_exit = True
        if server_thread is not None:
            server_thread.join(10)
            report["server_thread_exited"] = not server_thread.is_alive()
            if server_thread.is_alive():
                report["passed"] = False
        if service is not None:
            report["service_close"] = service.close()
            if report["service_close"]["worker_alive"]:
                report["passed"] = False
        if listener is not None:
            listener.close()
        report["owned_window_close"] = window.close()
        if (
            report["owned_window_close"].get("normal_exit") is not True
            or report["owned_window_close"].get("returncode") != 0
            or report["owned_window_close"].get("forced_termination") is not False
        ):
            report["passed"] = False
        report["source_after"] = source_identity()
        if report["source_before"] != report["source_after"]:
            report["passed"] = False
        report["forbidden_calls"] = forbidden_calls
        report["page_errors"] = page_errors
        report["non_local_requests"] = outside_requests
        (output / "native-browser-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    assert report["passed"] is True, report
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
