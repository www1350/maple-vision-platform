"""Real Chromium/HTTP key-history flow with an explicitly authored desktop backend.

The browser and application are real; window discovery and pixels are authored
fixtures. This does not qualify Windows capture, a real client or user acceptance.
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
from PIL import Image, ImageDraw
from playwright.sync_api import APIResponse, Page, Response, expect, sync_playwright

from maple_vision.desktop_observation_workbench import DesktopObservationWorkbench
from maple_vision.desktop_window import WindowIdentity
from maple_vision.input_bindings import verify_input_profile_confirmation
from maple_vision.workbench_api import create_app

ROOT = Path(__file__).resolve().parents[1]
INPUTS = (
    "src/maple_vision/resources/workbench/app.js",
    "src/maple_vision/resources/workbench/app.css",
    "src/maple_vision/resources/workbench/index.html",
    "src/maple_vision/resources/workbench/desktop-observation.js",
    "src/maple_vision/desktop_observation_workbench.py",
    "src/maple_vision/key_profile_history.py",
    "src/maple_vision/key_profile_history_api.py",
    "src/maple_vision/input_bindings.py",
    "src/maple_vision/workbench_api.py",
    "scripts/verify_key_profile_history_browser.py",
)
ROLE = "开发样例区 / 一号"


def require(condition: object, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def files_receipt() -> dict[str, str]:
    return {name: sha((ROOT / name).read_bytes()) for name in INPUTS}


class AuthoredDesktop:
    """One visibly labelled fixture, with no native window/input implementation."""

    def __init__(self) -> None:
        self.identity = WindowIdentity(
            handle=71,
            process_id=72,
            thread_id=73,
            process_started_100ns=134413202275462011,
            class_name="AuthoredFixture",
            title="Authored key settings",
            client_bounds=(0, 0, 600, 320),
            dpi=96,
        )
        self.enumerations = self.descriptions = self.foreground_queries = self.captures = 0
        self.last_rgb: bytes | None = None

    def counts(self) -> dict[str, int]:
        return {
            "enumerations": self.enumerations,
            "descriptions": self.descriptions,
            "foreground_queries": self.foreground_queries,
            "captures": self.captures,
        }

    def list_windows(self) -> tuple[WindowIdentity, ...]:
        self.enumerations += 1
        return (self.identity,)

    def describe(self, handle: int) -> WindowIdentity | None:
        self.descriptions += 1
        return self.identity if handle == self.identity.handle else None

    def foreground_handle(self) -> int:
        self.foreground_queries += 1
        return self.identity.handle

    def capture(self, identity: WindowIdentity) -> Image.Image:
        require(identity == self.identity, "fixture identity changed")
        self.captures += 1
        image = Image.new("RGB", (600, 320), (225, 236, 247))
        draw = ImageDraw.Draw(image)
        draw.text((24, 24), "AUTHORED KEY SETTINGS / REFERENCE ONLY", fill=(27, 52, 82))
        draw.text((24, 54), "This is a developer fixture, not a game client.", fill=(27, 52, 82))
        for index, key in enumerate("ASDFGHJKL"):
            x = 50 + index * 60
            draw.rounded_rectangle(
                (x - 27, 153, x + 27, 207), radius=4, fill="white", outline=(110, 130, 150)
            )
            draw.text((x - 4, 157), key, fill=(20, 20, 20))
            if key == "F":
                draw.rectangle((x - 18, 180, x + 18, 202), fill=(35, 65, 95))
        draw.text(
            (24, 258), "Manual review must correct F to G in this exercise.", fill=(27, 52, 82)
        )
        self.last_rgb = image.tobytes()
        return image


@contextmanager
def application(workspace: Path, report: dict[str, Any], ports: set[int]):
    while True:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        if port not in ports:
            ports.add(port)
            break
    backend = AuthoredDesktop()
    observation = DesktopObservationWorkbench(workspace, backend_factory=lambda: backend)
    app = create_app(workspace, ROOT / "examples", desktop_observation_service=observation)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    )
    worker = threading.Thread(target=server.run, name="key-history-authored-http", daemon=True)
    row: dict[str, Any] = {"port": port, "shutdown_method": "owned_uvicorn_should_exit"}
    report.setdefault("servers", []).append(row)
    worker.start()
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            require(worker.is_alive(), "HTTP worker exited before startup")
            try:
                with urlopen(url + "/api/key-profiles", timeout=1) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(0.05)
        else:
            raise TimeoutError("authored HTTP server did not start")
        yield url, backend, observation
    finally:
        server.should_exit = True
        worker.join(15)
        row["thread_exited"] = not worker.is_alive()
        row["backend_calls"] = backend.counts()
        row["forced_termination"] = False
        require(not worker.is_alive(), "HTTP server did not complete its lifespan shutdown")


def recorded(response: APIResponse | Response, directory: Path, name: str, report: dict) -> Any:
    raw = response.body()
    path = directory / "http" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(raw)
    report.setdefault("http_originals", []).append(
        {
            "file": str(path.relative_to(directory)),
            "status": response.status,
            "bytes": len(raw),
            "sha256": sha(raw),
        }
    )
    require(200 <= response.status < 300, f"HTTP {response.status}: {raw[:300]!r}")
    return json.loads(raw)


def post_by_click(
    page: Page, url: str, path: str, selector: str, directory: Path, name: str, report: dict
) -> dict:
    with page.expect_response(
        lambda response: response.url == url + path and response.request.method == "POST"
    ) as pending:
        page.click(selector)
    response = pending.value
    request = response.request.post_data
    require(request is not None, "explicit action has no original request")
    request_path = directory / "http" / (name.removesuffix(".json") + "-request.json")
    request_path.parent.mkdir(exist_ok=True)
    request_path.write_text(request, encoding="utf-8")
    report.setdefault("requests", []).append(
        {
            "file": str(request_path.relative_to(directory)),
            "path": path,
            "bytes": len(request.encode()),
            "sha256": sha(request.encode()),
        }
    )
    return recorded(response, directory, name, report)


def screenshot(page: Page, directory: Path, name: str, report: dict) -> None:
    path = directory / name
    page.screenshot(path=str(path), full_page=True)
    raw = path.read_bytes()
    report.setdefault("screenshots", []).append(
        {"file": name, "bytes": len(raw), "sha256": sha(raw)}
    )


def check_no_overflow(page: Page) -> None:
    require(
        page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"),
        "page has horizontal overflow",
    )


def choose_version(page: Page, identity: str) -> None:
    page.locator(f'#keys-library-list button[data-version-id="{identity}"]').click()
    expect(page.locator("#keys-library-load")).to_be_enabled()
    page.click("#keys-library-load")
    expect(page.locator("#keys-library-draft-status")).to_contain_text("载入草稿")


def initial_flow(
    page: Page,
    url: str,
    backend: AuthoredDesktop,
    observation: DesktopObservationWorkbench,
    directory: Path,
    report: dict,
) -> dict:
    page.goto(url + "/#desktop-observation")
    expect(page.locator("#desktop-observation-windows-refresh")).to_be_enabled()
    page.click("#desktop-observation-windows-refresh")
    expect(page.locator("#desktop-observation-window option")).to_have_count(2)
    page.locator("#desktop-observation-window").select_option(index=1)
    page.click("#desktop-observation-preview")
    expect(page.locator("#desktop-observation-start")).to_be_enabled(timeout=15000)
    ready = observation.catalog()["preview"]
    require(
        ready["state"] == "ready" and backend.captures == 1, "one actual authored preview required"
    )
    report["ready_preview"] = ready
    page.locator('[data-view="keys"]').click()
    expect(page.locator("#keys-library-status")).to_contain_text("还没有")
    page.fill("#keys-character", ROLE)
    page.fill("#keys-list", "示例技能 = G\n跳跃 = Space")

    # This actual clock expiry is for archival semantics. It neither shortens nor
    # renews UA03's original 30-second continuous-capture approval.
    deadline = time.monotonic() + 40
    while observation.preview_detail(ready["id"])["state"] != "expired":
        require(time.monotonic() < deadline, "original preview did not expire")
        page.wait_for_timeout(100)
    expired = observation.preview_detail(ready["id"])
    require(expired["confirmation_token"] is None, "expiry retained observation authority")
    before_archive = backend.counts()
    page.click("#keys-reference-read")
    expect(page.locator("#keys-reference-save")).to_be_enabled()
    source = post_by_click(
        page,
        url,
        "/api/key-profiles/sources",
        "#keys-reference-save",
        directory,
        "source.json",
        report,
    )
    expect(page.locator("#keys-reference-status")).to_contain_text("已选用工作区参考图")
    require(source["preview_state_at_save"] == "expired", "archive lost historical preview state")
    require(
        source["window"]["process_started_100ns"] == "134413202275462011",
        "HTTP FILETIME lost precision",
    )
    require(backend.counts() == before_archive, "archive performed a new desktop query or capture")
    after_archive = observation.preview_detail(ready["id"])
    require(
        after_archive["state"] == "expired" and after_archive["confirmation_token"] is None,
        "archiving revived continuous observation authority",
    )
    raw = page.request.get(url + f"/api/key-profiles/sources/{source['id']}/image.png").body()
    (directory / "source-original.png").write_bytes(raw)
    require(sha(raw) == source["image"]["png_sha256"], "archived source PNG changed")
    require(
        backend.last_rgb is not None and sha(backend.last_rgb) == source["image"]["rgb_sha256"],
        "archive differs from the authored capture RGB",
    )
    report["source"] = source
    report["archive_does_not_capture_or_extend_expired_preview"] = True

    page.click("#keys-row-start")
    image_box = page.locator("#keys-image").bounding_box()
    require(image_box is not None, "editor source image is absent")
    scale_x, scale_y = image_box["width"] / 600, image_box["height"] / 320
    page.locator("#keys-image").click(position={"x": 50 * scale_x, "y": 180 * scale_y})
    page.locator("#keys-image").click(position={"x": 530 * scale_x, "y": 180 * scale_y})
    expect(page.locator("#keys-row-status")).to_contain_text("深色内容候选 F。")
    page.locator("#keys-row-crops button").nth(3).click()
    page.locator("#keys-row-crops button").nth(4).click()
    page.click("#keys-row-confirm")
    expect(page.locator("#keys-row-status")).to_contain_text("九格复核已确认")
    page.fill("#keys-layout-version", "人工纠正 F → G")
    first = post_by_click(
        page,
        url,
        "/api/key-profiles/versions",
        "#keys-library-save",
        directory,
        "version-1.json",
        report,
    )
    expect(page.locator("#keys-library-draft-status")).to_contain_text("已保存工作区版本 1")
    require(first["confirmation"]["schema_version"] == 2, "manual grid review was not retained")
    review = first["confirmation"]["key_grid_review"]
    require(
        review["heuristic"]["candidate_keys"] == ["F"]
        and review["player_review"]["content_keys"] == ["G"],
        "manual correction changed",
    )
    require(
        review["player_review"]["added_keys"] == ["G"]
        and review["player_review"]["removed_keys"] == ["F"],
        "correction provenance absent",
    )
    verify_input_profile_confirmation(first["confirmation"])

    page.fill("#keys-list", "示例技能 = G\n跳跃 = Ctrl")
    page.fill("#keys-layout-version", "调整跳跃键")
    second = post_by_click(
        page,
        url,
        "/api/key-profiles/versions",
        "#keys-library-save",
        directory,
        "version-2.json",
        report,
    )
    expect(page.locator("#keys-library-draft-status")).to_contain_text("已保存工作区版本 2")
    require(
        second["profile_id"] == first["profile_id"] and second["parent_version_id"] == first["id"],
        "profile history did not link the actual first version",
    )
    require(second["parent_version_sha256"] == first["version_sha256"], "parent identity changed")
    for label, value in (("first", first), ("second", second)):
        original = recorded(
            page.request.get(url + f"/api/key-profiles/versions/{value['id']}"),
            directory,
            f"{label}-passive.json",
            report,
        )
        require(original == value, "historical version changed after saving its successor")
        receipt = page.request.get(
            url + f"/api/key-profiles/versions/{value['id']}/confirmation.json"
        )
        confirmation_raw = receipt.body()
        (directory / f"{label}-confirmation.json").write_bytes(confirmation_raw)
        require(
            len(confirmation_raw) == value["confirmation_bytes"]
            and sha(confirmation_raw) == value["confirmation_sha256"],
            "confirmation export did not preserve saved bytes",
        )
        require(
            json.loads(confirmation_raw) == value["confirmation"], "exported confirmation differs"
        )
    require(backend.counts() == before_archive, "key history queried or sampled the desktop")
    screenshot(page, directory, "key-history-desktop.png", report)
    check_no_overflow(page)
    report["initial_browser_local_confirmation"] = page.evaluate(
        "localStorage.getItem('maple.keyconfirmation.v1.' + " + json.dumps(ROLE) + ")"
    )
    report["versions_before_restart"] = [first, second]
    return {"first": first, "second": second, "source": source, "png": raw}


def reopened_flow(
    page: Page, url: str, backend: AuthoredDesktop, saved: dict, directory: Path, report: dict
) -> None:
    page.goto(url + "/#keys")
    expect(page.locator("#keys-library-status")).to_contain_text("保存记录已读取")
    require(
        page.evaluate("localStorage.length") == 0, "new browser origin reused prior local storage"
    )
    require(page.locator("#keys-character").input_value() == "", "history auto-selected a role")
    choose_version(page, saved["first"]["id"])
    require(
        page.evaluate("localStorage.length") == 0, "loading history silently confirmed bindings"
    )
    expect(page.locator("#keys-list")).to_have_value("示例技能 = G\n跳跃 = Space")
    page.fill("#keys-list", "示例技能 = H\n跳跃 = Space")
    with page.expect_response(
        lambda response: (
            response.url == url + "/api/key-profiles/versions" and response.request.method == "POST"
        )
    ) as conflict:
        page.click("#keys-library-save")
    require(
        conflict.value.status == 409 and conflict.value.json()["code"] == "revision_conflict",
        "stale historical parent was silently advanced",
    )
    (directory / "stale-parent-409.json").write_bytes(conflict.value.body())
    expect(page.locator("#keys-library-draft-status")).to_contain_text("已有新版本")
    expect(page.locator("#keys-list")).to_have_value("示例技能 = H\n跳跃 = Space")
    require(page.evaluate("localStorage.length") == 0, "rejected save changed current confirmation")

    choose_version(page, saved["second"]["id"])
    require(page.evaluate("localStorage.length") == 0, "second history load confirmed a profile")
    third = post_by_click(
        page,
        url,
        "/api/key-profiles/versions",
        "#keys-library-save",
        directory,
        "version-3-new-origin.json",
        report,
    )
    expect(page.locator("#keys-library-draft-status")).to_contain_text("已保存工作区版本 3")
    require(
        third["parent_version_id"] == saved["second"]["id"],
        "new origin saved against the wrong parent",
    )
    require(
        "key_grid_review" not in third["confirmation"],
        "historical grid review was automatically re-confirmed",
    )
    require(
        page.evaluate("localStorage.length") == 2,
        "explicit confirmation did not update the current browser",
    )
    for value in (saved["first"], saved["second"]):
        current = recorded(
            page.request.get(url + f"/api/key-profiles/versions/{value['id']}"),
            directory,
            f"reopened-{value['revision']}.json",
            report,
        )
        require(current == value, "original history changed after service restart")
    source_raw = page.request.get(
        url + f"/api/key-profiles/sources/{saved['source']['id']}/image.png"
    ).body()
    require(source_raw == saved["png"], "archived PNG changed across origin/server restart")
    require(
        all(value == 0 for value in backend.counts().values()),
        "historical browser restart invoked a desktop backend",
    )
    report["new_origin_read_and_draft_load_did_not_confirm"] = True
    report["new_origin_stale_parent_409_preserved_draft"] = True
    report["explicit_new_origin_version"] = third
    report["reopened_backend_calls"] = backend.counts()
    page.set_viewport_size({"width": 390, "height": 844})
    check_no_overflow(page)
    screenshot(page, directory, "key-history-mobile.png", report)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--screenshots", type=Path, required=True)
    parser.add_argument(
        "--browser", default=shutil.which("google-chrome") or shutil.which("chromium")
    )
    args = parser.parse_args()
    require(
        not args.output.exists() and not args.screenshots.exists(),
        "preserve prior browser evidence in a separate output directory",
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.screenshots.mkdir(parents=True)
    workspace = args.screenshots / "workspace"
    before = files_receipt()
    report: dict[str, Any] = {
        "scope": "actual_chromium_and_real_local_http_with_authored_desktop_backend",
        "source_before": before,
        "passed": False,
        "native_execution": False,
        "real_client_result": False,
        "ready_for_user_acceptance": False,
        "page_errors": [],
        "all_post_paths": [],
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
                with application(workspace, report, ports) as (url, backend, observation):
                    context = browser.new_context(viewport={"width": 1440, "height": 1080})
                    page = context.new_page()
                    page.on("pageerror", lambda error: report["page_errors"].append(str(error)))
                    page.on(
                        "request",
                        lambda request: (
                            report["all_post_paths"].append(request.url.split("/api/", 1)[-1])
                            if request.method == "POST"
                            else None
                        ),
                    )
                    saved = initial_flow(page, url, backend, observation, args.screenshots, report)
                    context.close()
                    page = None
                with application(workspace, report, ports) as (url, backend, _):
                    context = browser.new_context(viewport={"width": 1440, "height": 1080})
                    page = context.new_page()
                    page.on("pageerror", lambda error: report["page_errors"].append(str(error)))
                    page.on(
                        "request",
                        lambda request: (
                            report["all_post_paths"].append(request.url.split("/api/", 1)[-1])
                            if request.method == "POST"
                            else None
                        ),
                    )
                    reopened_flow(page, url, backend, saved, args.screenshots, report)
                    context.close()
                    page = None
            finally:
                if page is not None:
                    try:
                        screenshot(page, args.screenshots, "failure.png", report)
                    except Exception as error:
                        report["failure_screenshot_error"] = (
                            type(error).__name__ + ": " + str(error)
                        )
                browser.close()
                report["browser_disconnected_after_close"] = not browser.is_connected()
        require(not report["page_errors"], "browser page errors were observed")
        require(
            set(report["all_post_paths"])
            <= {
                "desktop-observation/windows",
                "desktop-observation/previews",
                "key-profiles/sources",
                "key-profiles/versions",
                "input-profile/confirmation",
            },
            "unexpected POST capability",
        )
        require(len(ports) == 2, "restart did not use a distinct browser origin")
        report["source_after"] = files_receipt()
        require(report["source_after"] == before, "source changed during browser qualification")
        report["passed"] = True
    except Exception as error:
        report["failure"] = {"type": type(error).__name__, "message": str(error)}
        raise
    finally:
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(
        json.dumps(
            {
                "passed": True,
                "report": str(args.output),
                "versions": 3,
                "captures": 1,
                "native_execution": False,
            }
        )
    )


if __name__ == "__main__":
    main()
