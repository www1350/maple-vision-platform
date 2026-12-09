"""Drive the real browser UI into actual owned Windows capture, then passive replay."""

from __future__ import annotations

import argparse
import hashlib
import io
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
from PIL import Image, ImageColor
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
    "src/maple_vision/key_profile_history.py",
    "src/maple_vision/key_profile_history_api.py",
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


def record_request_scope(
    url: str, origin: str, outside_requests: list[str], local_blob_requests: list[str]
) -> None:
    """Keep same-origin object-image reads separate from external requests."""
    from uuid import UUID

    if url.startswith(origin + "/"):
        return
    prefix = "blob:" + origin + "/"
    if url.startswith(prefix):
        identifier = url[len(prefix) :]
        try:
            object_url = str(UUID(identifier)) == identifier
        except ValueError:
            object_url = False
        if object_url:
            local_blob_requests.append(url)
            return
    outside_requests.append(url)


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
        self.captured_frames: list[dict[str, object]] = []

    def list_windows(self) -> tuple[WindowIdentity, ...]:
        self.enumerations += 1
        self.last_windows = super().list_windows()
        return self.last_windows

    def capture(self, identity: WindowIdentity):
        self.captures += 1
        image = super().capture(identity)
        self.captured_frames.append(
            {
                "identity": asdict(identity),
                "rgb_sha256": hashlib.sha256(image.convert("RGB").tobytes()).hexdigest(),
                "width": image.width,
                "height": image.height,
            }
        )
        return image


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
    local_blob_requests: list[str] = []
    title = f"Maple Vision Browser Observation {os.getpid()}"
    window = OwnedObservationWindow(title, output / "owned-window")
    second_window = OwnedObservationWindow(title, output / "second-owned-window", palette="amber")
    service = None
    backend = None
    server = None
    server_thread = None
    listener = None
    desktop_posts: list[dict[str, object]] = []
    try:
        assert report["source_before"]["tracked_dirty"] is False
        # Its independent process continuously pumps Tk messages while this
        # process waits on HTTP and Playwright. No application-owned GUI thread
        # is blocked waiting for its own cross-thread GetWindowText request.
        report["owned_window_start"] = window.start()
        report["second_owned_window_start"] = second_window.start()
        assert report["owned_window_start"]["pid"] != report["second_owned_window_start"]["pid"]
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
                    lambda request: record_request_scope(
                        request.url, origin, outside_requests, local_blob_requests
                    ),
                )
                page = context.new_page()
                page.on(
                    "request",
                    lambda request: (
                        desktop_posts.append(
                            {
                                "path": request.url.removeprefix(origin),
                                "body": request.post_data_json,
                            }
                        )
                        if request.method == "POST"
                        and request.url.startswith(origin + "/api/desktop-observation/")
                        else None
                    ),
                )
                page.goto(origin + "/#desktop-observation", wait_until="domcontentloaded")
                expect(page.locator("#view-desktop-observation")).to_be_visible()
                expect(page.locator("#desktop-observation-windows-refresh")).to_be_enabled()
                assert backend.enumerations == backend.captures == 0
                expect(page.locator("#desktop-observation-start")).to_be_disabled()

                def choose_target(start_receipt: dict[str, object]) -> dict[str, object]:
                    with page.expect_response(
                        lambda response: (
                            response.url == origin + "/api/desktop-observation/windows"
                            and response.request.method == "POST"
                        )
                    ) as listed:
                        page.locator("#desktop-observation-windows-refresh").click()
                    assert listed.value.status == 200, listed.value.text()
                    options = page.locator("#desktop-observation-window option").filter(
                        has_text=title
                    )
                    expect(options).to_have_count(2)
                    matches = [
                        item
                        for item in backend.last_windows
                        if item.title == title and item.process_id == start_receipt["pid"]
                    ]
                    assert len(matches) == 1
                    native_identity = asdict(matches[0])
                    rows = [
                        row
                        for row in listed.value.json()["windows"]
                        if row["identity"]["process_id"] == start_receipt["pid"]
                    ]
                    assert len(rows) == 1
                    row = rows[0]
                    expected = {
                        **native_identity,
                        "process_started_100ns": str(native_identity["process_started_100ns"]),
                        "client_bounds": list(native_identity["client_bounds"]),
                    }
                    assert row["identity"] == expected
                    original_identity = (
                        json.dumps(
                            native_identity,
                            ensure_ascii=True,
                            sort_keys=True,
                            separators=(",", ":"),
                            allow_nan=False,
                        )
                        + "\n"
                    ).encode("utf-8")
                    assert row["window_sha256"] == hashlib.sha256(original_identity).hexdigest()
                    token = row["selection_token"]
                    expect(page.locator("#desktop-observation-window")).to_have_value("")
                    page.locator("#desktop-observation-window").select_option(token)
                    expect(page.locator("#desktop-observation-start")).to_be_disabled()
                    expect(page.locator("#desktop-observation-preview")).to_be_enabled()
                    return row

                def read_preview(
                    owned: OwnedObservationWindow,
                    start_receipt: dict[str, object],
                    row: dict[str, object],
                    name: str,
                ) -> tuple[dict[str, object], bytes]:
                    before_count = backend.captures
                    before_store = inventory(service.root)
                    before_jobs = fetch("/api/desktop-observation")["sessions"]
                    with page.expect_response(
                        lambda response: (
                            response.url == origin + "/api/desktop-observation/previews"
                            and response.request.method == "POST"
                        )
                    ) as accepted:
                        page.locator("#desktop-observation-preview").click()
                    assert accepted.value.status == 202, accepted.value.text()
                    assert accepted.value.request.post_data_json == {
                        "selection_token": row["selection_token"]
                    }
                    accepted_preview = accepted.value.json()
                    assert (
                        accepted_preview["window"] == row["identity"]
                        and accepted_preview["window_sha256"] == row["window_sha256"]
                    )
                    expect(page.locator("#desktop-observation-start")).to_be_disabled()
                    image_url = (
                        origin
                        + "/api/desktop-observation/previews/"
                        + accepted_preview["id"]
                        + "/image.png"
                    )
                    with page.expect_response(
                        lambda response: (
                            response.url == image_url and response.request.method == "GET"
                        )
                    ) as fetched_image:
                        # Only this engineering verifier focuses its own window,
                        # after the same explicit three-second instruction.
                        owned.focus()
                        expect(page.locator("#desktop-observation-preview-image")).to_be_visible(
                            timeout=20000
                        )
                    assert fetched_image.value.status == 200
                    raw = fetched_image.value.body()
                    raw_file = output / (name + ".png")
                    raw_file.write_bytes(raw)
                    exact = fetch("/api/desktop-observation/previews/" + accepted_preview["id"])
                    (output / (name + ".json")).write_text(
                        json.dumps(exact, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                    )
                    assert exact["state"] == "ready" and exact["terminal"] and not exact["busy"]
                    assert (
                        exact["window"] == row["identity"]
                        and exact["window_sha256"] == row["window_sha256"]
                    )
                    assert (
                        len(raw) == exact["image"]["bytes"]
                        and hashlib.sha256(raw).hexdigest() == exact["image"]["png_sha256"]
                    )
                    with Image.open(io.BytesIO(raw)) as captured:
                        assert captured.format == "PNG" and captured.size == (320, 192)
                        assert (
                            hashlib.sha256(captured.convert("RGB").tobytes()).hexdigest()
                            == exact["image"]["rgb_sha256"]
                        )
                        assert captured.convert("RGB").getpixel((10, 10)) == ImageColor.getrgb(
                            start_receipt["background"]
                        )
                    assert backend.captures == before_count + 1
                    assert backend.captured_frames[-1]["rgb_sha256"] == exact["image"]["rgb_sha256"]
                    assert (
                        backend.captured_frames[-1]["identity"]["process_id"]
                        == start_receipt["pid"]
                    )
                    assert fetch("/api/desktop-observation")["sessions"] == before_jobs
                    assert inventory(service.root) == before_store
                    expect(page.locator("#desktop-observation-preview-time")).to_have_text(
                        exact["captured_at_utc"]
                    )
                    expect(page.locator("#desktop-observation-preview-status")).to_contain_text(
                        "不是持续实时画面"
                    )
                    expect(page.locator("#desktop-observation-start")).to_be_enabled()
                    page.wait_for_function(
                        "path => {const image=document.getElementById("
                        "'desktop-observation-preview-image');"
                        "return image.complete && image.naturalWidth===320 && "
                        "image.naturalHeight===192 && image.currentSrc===path;}",
                        arg=image_url,
                    )
                    page.screenshot(path=output / (name + "-page.png"), full_page=True)
                    return exact, raw

                blue_row = choose_target(report["owned_window_start"])
                assert backend.enumerations == 1 and backend.captures == 0
                blue_preview, blue_png = read_preview(
                    window, report["owned_window_start"], blue_row, "blue-unused-preview"
                )
                amber_row = choose_target(report["second_owned_window_start"])
                expect(page.locator("#desktop-observation-preview-picture")).to_be_hidden()
                amber_preview, amber_png = read_preview(
                    second_window,
                    report["second_owned_window_start"],
                    amber_row,
                    "amber-reviewed-preview",
                )
                assert blue_row["identity"]["title"] == amber_row["identity"]["title"]
                assert (
                    blue_row["window_sha256"] != amber_row["window_sha256"]
                    and blue_png != amber_png
                )
                assert backend.enumerations == 2 and backend.captures == 2
                # The target is deliberately not foreground at the browser's
                # confirmation POST. Foreground is required after preparation.
                window.focus()
                with page.expect_response(
                    lambda response: (
                        response.url == origin + "/api/desktop-observation/start"
                        and response.request.method == "POST"
                    )
                ) as started:
                    page.locator("#desktop-observation-start").click()
                assert started.value.status == 202, started.value.text()
                assert started.value.request.post_data_json == {
                    "preview_id": amber_preview["id"],
                    "confirmation_token": amber_preview["confirmation_token"],
                    "confirmed": True,
                }
                expect(page.locator("#desktop-observation-countdown")).to_be_visible()
                # This verifier, not the observation service, focuses its own
                # synthetic window to model the requested manual foreground step.
                second_window.focus()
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
                assert first["completed_frames"] == 6 and backend.captures == 8
                assert first["terminal_reason"] == "frame_limit"
                assert first["owner_identity"] == "unconfirmed" and first["input_enabled"] is False
                saved_preview = fetch(f"/api/desktop-observation/sessions/{first['id']}/preview")
                with urlopen(
                    origin + f"/api/desktop-observation/sessions/{first['id']}/files/preview.png",
                    timeout=5,
                ) as response:
                    saved_png = response.read(8 * 1024 * 1024 + 1)
                assert saved_png == amber_png
                assert (
                    saved_preview["preview_id"] == amber_preview["id"]
                    and saved_preview["image"] == amber_preview["image"]
                )
                assert (
                    saved_preview["window"] == amber_preview["window"]
                    and saved_preview["window_sha256"] == amber_preview["window_sha256"]
                )
                assert saved_preview["captured_at_utc"] == amber_preview["captured_at_utc"]
                assert (
                    saved_preview["confirmed"] is True and saved_preview["approval_ttl_ms"] == 30000
                )
                (output / "confirmed-preview.json").write_text(
                    json.dumps(saved_preview, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
                (output / "confirmed-preview.png").write_bytes(saved_png)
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
                assert backend.captures == 8 and backend.enumerations == 2
                assert (
                    fetch(f"/api/desktop-observation/sessions/{first['id']}/preview")
                    == saved_preview
                )
                assert inventory(service.root) == before
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                page.screenshot(path=output / "completed-mobile.png", full_page=True)
                page.set_viewport_size({"width": 1360, "height": 1000})
                stop_row = choose_target(report["owned_window_start"])
                stopped_preview, stopped_png = read_preview(
                    window, report["owned_window_start"], stop_row, "stop-reviewed-preview"
                )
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
                assert second["completed_frames"] == 0 and backend.captures == 9
                expect(page.locator("#desktop-observation-state")).to_have_text("已结束")
                expect(page.locator("#desktop-observation-frames")).to_have_text("0")
                expect(page.locator("#desktop-observation-history-count")).to_have_text("2")
                expect(page.locator("#desktop-observation-stop")).to_be_disabled()
                page.screenshot(path=output / "stopped-before-capture.png", full_page=True)
                # Archive the actual last preview through the ordinary keys UI.
                # This is a historical reference, never another capture or a
                # renewal of the already consumed observation approval.
                key_output = output / "key-profile-history"
                key_output.mkdir()
                key_http: list[dict[str, object]] = []
                key_report: dict[str, object] = {
                    "scope": "project_owned_native_png_manual_key_history",
                    "passed": False,
                    "reference_only": True,
                    "execution_authorized": False,
                    "real_client_result": False,
                    "ready_for_user_acceptance": False,
                    "http": key_http,
                }
                report["key_profile_history"] = key_report
                key_capture_count = backend.captures
                key_enumeration_count = backend.enumerations
                observation_before = inventory(service.root)
                key_catalog = fetch("/api/desktop-observation")
                consumed = key_catalog["preview"]
                assert consumed["id"] == stopped_preview["id"]
                assert consumed["state"] == "consumed" and consumed["terminal"] is True
                assert consumed["busy"] is False and consumed["confirmation_token"] is None
                assert consumed["image"] == stopped_preview["image"]
                key_report["original_consumed_preview"] = consumed

                def retain_key_http(
                    method: str,
                    path: str,
                    status: int,
                    raw: bytes,
                    content_type: str,
                    request_body: object = None,
                    *,
                    caller: str,
                    request_raw: bytes | None = None,
                ) -> None:
                    suffix = ".png" if content_type.startswith("image/png") else ".json"
                    name = f"http-{len(key_http):03d}{suffix}"
                    (key_output / name).write_bytes(raw)
                    row: dict[str, object] = {
                        "caller": caller,
                        "method": method,
                        "path": path,
                        "request_body": request_body,
                        "status": status,
                        "response_content_type": content_type,
                        "response_file": "key-profile-history/" + name,
                        "response_bytes": len(raw),
                        "response_sha256": hashlib.sha256(raw).hexdigest(),
                    }
                    if content_type.startswith("application/json"):
                        row["response"] = json.loads(raw)
                    if request_raw is not None:
                        assert json.loads(request_raw) == request_body
                        request_name = f"http-{len(key_http):03d}-request.json"
                        (key_output / request_name).write_bytes(request_raw)
                        row.update(
                            request_file="key-profile-history/" + request_name,
                            request_bytes=len(request_raw),
                            request_sha256=hashlib.sha256(request_raw).hexdigest(),
                        )
                    key_http.append(row)

                def record_key_response(response) -> None:
                    path = response.url.removeprefix(origin)
                    if not response.url.startswith(origin + "/") or not (
                        path.startswith("/api/key-profiles")
                        or path == "/api/input-profile/confirmation"
                        or path == "/api/desktop-observation"
                        or path
                        == f"/api/desktop-observation/previews/{stopped_preview['id']}/image.png"
                    ):
                        return
                    request = response.request
                    retain_key_http(
                        request.method,
                        path,
                        response.status,
                        response.body(),
                        response.headers.get("content-type", ""),
                        request.post_data_json if request.method == "POST" else None,
                        caller="actual_edge_ui",
                        request_raw=request.post_data_buffer,
                    )

                def read_key_original(path: str) -> bytes:
                    with urlopen(origin + path, timeout=5) as response:
                        raw = response.read(8 * 1024 * 1024 + 1)
                        assert len(raw) <= 8 * 1024 * 1024
                        retain_key_http(
                            "GET",
                            path,
                            response.status,
                            raw,
                            response.headers.get("Content-Type", ""),
                            caller="independent_passive_http",
                        )
                        return raw

                page.on("response", record_key_response)
                page.locator('nav button[data-view="keys"]').click()
                expect(page.locator("#view-keys")).to_be_visible()
                role = "原生练习 / 人工档案"
                # Changing the role deliberately invalidates the current editor
                # image, so fill declarations before selecting the fixed source.
                page.locator("#keys-character").fill(role)
                page.locator("#keys-list").fill("lucky_seven = J")
                page.locator("#keys-client-version").fill("")
                page.locator("#keys-layout-version").fill("自有窗口原图的人工测试声明")
                page.locator("#keys-reference-read").click()
                expect(page.locator("#keys-reference-candidate")).to_be_visible()
                expect(page.locator("#keys-reference-save")).to_be_enabled()
                expect(page.locator("#keys-reference-caption")).to_contain_text(
                    stopped_preview["captured_at_utc"]
                )
                with page.expect_response(
                    lambda response: (
                        response.url == origin + "/api/key-profiles/sources"
                        and response.request.method == "POST"
                    )
                ) as source_response:
                    page.locator("#keys-reference-save").click()
                assert source_response.value.status == 201, source_response.value.text()
                source = source_response.value.json()
                source_request = source_response.value.request.post_data_json
                assert source_request == {
                    "request_id": source["id"],
                    "preview_id": stopped_preview["id"],
                    "expected_window_sha256": stopped_preview["window_sha256"],
                    "expected_png_sha256": stopped_preview["image"]["png_sha256"],
                    "confirmed": True,
                }
                assert source["window"] == stopped_preview["window"]
                assert source["window_sha256"] == stopped_preview["window_sha256"]
                assert source["preview_state_at_save"] == "consumed"
                assert source["captured_at_utc"] == stopped_preview["captured_at_utc"]
                assert source["capture_elapsed_ms"] == stopped_preview["capture_elapsed_ms"]
                assert source["image"] == stopped_preview["image"]
                assert source["reference_only"] is True and source["execution_authorized"] is False
                native_identity = dict(source["window"])
                stamp = native_identity["process_started_100ns"]
                assert isinstance(stamp, str) and str(int(stamp)) == stamp
                assert int(stamp) == backend.captured_frames[8]["identity"]["process_started_100ns"]
                assert int(stamp) > 2**53
                native_identity["process_started_100ns"] = int(stamp)
                exact_identity = (
                    json.dumps(
                        native_identity, ensure_ascii=True, sort_keys=True, separators=(",", ":")
                    )
                    + "\n"
                ).encode()
                assert hashlib.sha256(exact_identity).hexdigest() == source["window_sha256"]
                expect(page.locator("#keys-reference-status")).to_contain_text("已选用工作区参考图")
                page.wait_for_function(
                    "() => {const image=document.getElementById('keys-image');"
                    "return image.complete && image.naturalWidth===320 "
                    "&& image.naturalHeight===192;}"
                )
                page.screenshot(path=key_output / "reference-selected.png", full_page=True)
                expect(page.locator("#keys-library-save")).to_be_enabled()
                with page.expect_response(
                    lambda response: (
                        response.url == origin + "/api/key-profiles/versions"
                        and response.request.method == "POST"
                    )
                ) as version_response:
                    page.locator("#keys-library-save").click()
                assert version_response.value.status == 201, version_response.value.text()
                version = version_response.value.json()
                version_request = version_response.value.request.post_data_json
                assert version_request == {
                    "request_id": version["id"],
                    "profile_id": None,
                    "parent_revision": 0,
                    "source_id": source["id"],
                    "expected_source_sha256": source["source_sha256"],
                    "confirmation": version["confirmation"],
                    "context": {
                        "role_label": role,
                        "client_version": None,
                        "layout_version": "自有窗口原图的人工测试声明",
                    },
                    "confirmed": True,
                }
                assert version["schema_version"] == 1 and version["revision"] == 1
                assert version["source_bytes_saved"] is True
                assert (
                    version["reference_only"] is True and version["execution_authorized"] is False
                )
                assert version["context_provenance"] == "user_declared"
                receipt = version["confirmation"]
                assert receipt["schema_version"] == 1
                assert receipt["scope"] == "manual_visible_comparison_only"
                assert receipt["profile"]["profile_id"] == role
                assert receipt["profile"]["bindings"] == [{"key": "J", "skill": "lucky_seven"}]
                assert receipt["recognition"]["automatic_skill_recognition"] is False
                assert receipt["source_image"] == {
                    "sha256": source["image"]["png_sha256"],
                    "bytes": source["image"]["bytes"],
                    "media_type": "image/png",
                    "width": 320,
                    "height": 192,
                    "digest_origin": "client_reported_browser_web_crypto",
                    "image_bytes_uploaded": False,
                }
                expect(page.locator("#keys-library-draft-status")).to_contain_text(
                    "已保存工作区版本 1"
                )
                page.locator(
                    f'#keys-library-list button[data-version-id="{version["id"]}"]'
                ).click()
                expect(page.locator("#keys-library-detail")).to_be_visible()
                expect(page.locator("#keys-library-detail-image")).to_be_visible()
                expect(page.locator("#keys-library-detail-bindings")).to_have_text(
                    "lucky_seven = J"
                )
                page.wait_for_function(
                    "() => {const image=document.getElementById('keys-library-detail-image');"
                    "return image.complete && image.naturalWidth===320 "
                    "&& image.naturalHeight===192;}"
                )
                page.screenshot(path=key_output / "saved-version.png", full_page=True)
                archive_before = inventory(output / "workspace/key-profile-library")
                assert (
                    json.loads(read_key_original(f"/api/key-profiles/sources/{source['id']}"))
                    == source
                )
                archived_png = read_key_original(
                    f"/api/key-profiles/sources/{source['id']}/image.png"
                )
                assert (
                    archived_png
                    == stopped_png
                    == (output / "stop-reviewed-preview.png").read_bytes()
                )
                assert hashlib.sha256(archived_png).hexdigest() == source["image"]["png_sha256"]
                assert (
                    json.loads(read_key_original(f"/api/key-profiles/versions/{version['id']}"))
                    == version
                )
                confirmation_raw = read_key_original(
                    f"/api/key-profiles/versions/{version['id']}/confirmation.json"
                )
                assert json.loads(confirmation_raw) == receipt
                assert (
                    confirmation_raw
                    == json.dumps(
                        receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                    ).encode()
                )
                assert len(confirmation_raw) == version["confirmation_bytes"]
                assert (
                    hashlib.sha256(confirmation_raw).hexdigest() == version["confirmation_sha256"]
                )
                assert inventory(output / "workspace/key-profile-library") == archive_before
                assert inventory(service.root) == observation_before
                observation_after = json.loads(read_key_original("/api/desktop-observation"))
                assert observation_after["sessions"] == key_catalog["sessions"]
                consumed_after = observation_after["preview"]
                assert {key: value for key, value in consumed_after.items() if key != "age_ms"} == {
                    key: value for key, value in consumed.items() if key != "age_ms"
                }
                assert consumed_after["age_ms"] >= consumed["age_ms"]
                assert consumed_after["expires_in_ms"] == 0
                assert consumed_after["confirmation_token"] is None
                assert backend.captures == key_capture_count == 9
                assert backend.enumerations == key_enumeration_count == 3
                key_posts = [row for row in key_http if row["method"] == "POST"]
                assert [row["path"] for row in key_posts] == [
                    "/api/key-profiles/sources",
                    "/api/input-profile/confirmation",
                    "/api/key-profiles/versions",
                ]
                assert key_posts[0]["response"] == source
                assert key_posts[1]["request_body"] == {
                    "schema_version": 1,
                    "profile": {
                        "schema_version": 1,
                        "profile_id": role,
                        "bindings": [{"key": "J", "skill": "lucky_seven"}],
                    },
                    "comparison_source": "browser_selected_image_digest",
                    "source_image": {
                        "sha256": source["image"]["png_sha256"],
                        "bytes": source["image"]["bytes"],
                        "media_type": "image/png",
                        "width": 320,
                        "height": 192,
                    },
                    "user_confirmed": True,
                    "automatic_skill_recognition": False,
                }
                assert key_posts[1]["response"] == receipt
                assert key_posts[2]["response"] == version
                assert all(row["status"] in {200, 201} for row in key_http)
                key_report.update(
                    passed=True,
                    source=source,
                    version=version,
                    original_png_sha256=hashlib.sha256(stopped_png).hexdigest(),
                    actual_original_frame_reused=True,
                    declarations_are_authored_not_recognized=True,
                    native_capture_calls_before=key_capture_count,
                    native_capture_calls_after=backend.captures,
                    native_enumerations_before=key_enumeration_count,
                    native_enumerations_after=backend.enumerations,
                    old_observation_bytes_unchanged=True,
                    original_consumed_approval_unchanged=True,
                    consumed_preview_after=consumed_after,
                    historical_reads_bytes_unchanged=True,
                    archive_files_sha256=archive_before,
                )
                page.remove_listener("response", record_key_response)
                assert not page_errors and not outside_requests
                assert not any(forbidden_calls.values())
                assert (
                    len(
                        [
                            item
                            for item in desktop_posts
                            if item["path"] == "/api/desktop-observation/previews"
                        ]
                    )
                    == 3
                )
                assert (
                    len(
                        [
                            item
                            for item in desktop_posts
                            if item["path"] == "/api/desktop-observation/start"
                        ]
                    )
                    == 2
                )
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
                    actual_same_title_distinct_owned_previews={
                        "blue": blue_preview,
                        "amber": amber_preview,
                        "stopped": stopped_preview,
                    },
                    actual_confirmed_preview_preserved=saved_preview,
                    unused_previews_did_not_create_jobs_or_storage=True,
                    exact_preview_images_loaded_before_confirmation=True,
                    separate_manual_focus_after_preview_and_start=True,
                    saved_preview_read_after_reload_unchanged=True,
                    actual_capture_receipts=backend.captured_frames,
                    actual_browser_posts=desktop_posts,
                )
            except BaseException:
                if "page" in locals() and not page.is_closed():
                    try:
                        page.screenshot(
                            path=output / "native-browser-failure.png", full_page=True, timeout=5000
                        )
                        report["failure_screenshot"] = "native-browser-failure.png"
                    except Exception as screenshot_error:
                        report["failure_screenshot_error"] = type(screenshot_error).__name__
                raise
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
        report["second_owned_window_close"] = second_window.close()
        if (
            report["owned_window_close"].get("normal_exit") is not True
            or report["owned_window_close"].get("returncode") != 0
            or report["owned_window_close"].get("forced_termination") is not False
        ):
            report["passed"] = False
        if (
            report["second_owned_window_close"].get("normal_exit") is not True
            or report["second_owned_window_close"].get("returncode") != 0
            or report["second_owned_window_close"].get("forced_termination") is not False
        ):
            report["passed"] = False
        report["source_after"] = source_identity()
        if report["source_before"] != report["source_after"]:
            report["passed"] = False
        report["forbidden_calls"] = forbidden_calls
        report["actual_browser_posts"] = desktop_posts
        if backend is not None:
            report["native_capture_calls"] = backend.captures
            report["native_window_enumerations"] = backend.enumerations
            report["actual_capture_receipts"] = backend.captured_frames
        report["page_errors"] = page_errors
        report["non_local_requests"] = outside_requests
        report["local_blob_requests"] = local_blob_requests
        (output / "native-browser-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    assert report["passed"] is True, report
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
