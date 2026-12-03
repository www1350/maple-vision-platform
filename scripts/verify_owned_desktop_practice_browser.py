"""Real Chromium UI checks with authored mock API and PNGs; never native qualification."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import sys
import threading
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from PIL import Image, ImageDraw
from playwright.sync_api import Browser, Page, Route, expect, sync_playwright

BASE = "/api/owned-desktop-practice"
SCOPE = "project_owned_native_desktop_visual_loop"
FIRST, SECOND = "a" * 32, "b" * 32
COUNTS = {"move": 1, "cast": 1, "frames": 4, "unconfirmed": 0, "capture_attempts": 4}
ZERO = dict.fromkeys(COUNTS, 0)
SOURCE_FILES = (
    "src/maple_vision/resources/workbench/owned-desktop-practice.js",
    "src/maple_vision/resources/workbench/index.html",
    "src/maple_vision/resources/workbench/app.js",
    "src/maple_vision/resources/workbench/app.css",
    "scripts/verify_owned_desktop_practice_state.mjs",
    "scripts/verify_owned_desktop_practice_browser.py",
)


def detail(identity: str = FIRST, **changes: Any) -> dict[str, Any]:
    return {
        "id": identity,
        "scope": SCOPE,
        "state": "running",
        "terminal": False,
        "created_at": "2026-12-03T02:03:04Z",
        "stop_requested": False,
        "reason": None,
        "counts": None,
        "verified": False,
        "review_available": False,
        "result_status": None,
        "real_client_result": False,
        "ready_for_user_acceptance": False,
        **changes,
    }


def finished(identity: str = FIRST, **changes: Any) -> dict[str, Any]:
    return detail(
        identity,
        **{
            "state": "finished",
            "terminal": True,
            "reason": "cast_budget_reached",
            "counts": dict(COUNTS),
            "verified": True,
            "review_available": True,
            "result_status": "prefix_saved",
            **changes,
        },
    )


def authored_png(identity: str, sequence: int) -> tuple[bytes, str]:
    image = Image.new("RGB", (320, 192), (24, 43 if identity == FIRST else 68, 60))
    draw = ImageDraw.Draw(image)
    draw.text((12, 12), "AUTHORED UI FIXTURE - NOT NATIVE", fill=(237, 245, 223))
    draw.rectangle((20 + sequence * 35, 95, 42 + sequence * 35, 165), fill=(48, 196, 219))
    draw.line((0, 168, 319, 168), fill=(160, 175, 96), width=2)
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue(), hashlib.sha256(image.tobytes()).hexdigest()


class Fixture:
    """Owns only authored HTTP responses. It cannot create an OwnedDesktopLoop."""

    def __init__(self) -> None:
        self.sessions: dict[str, dict[str, Any]] = {}
        self.available = True
        self.closing = False
        self.requests: list[dict[str, Any]] = []
        self.start_mode = "normal"
        self.stop_mode = "normal"
        self.held_start: Route | None = None
        self.delayed_reviews: set[str] = set()
        self.held_reviews: dict[str, list[Route]] = {}
        self.review_overrides: dict[str, dict[str, Any]] = {}
        self.missing_frames: set[tuple[str, int]] = set()
        self.frames = {
            (identity, sequence): authored_png(identity, sequence)
            for identity in (FIRST, SECOND)
            for sequence in range(4)
        }

    def catalog(self) -> dict[str, Any]:
        return {
            "scope": SCOPE,
            "available": self.available,
            "closing": self.closing,
            "active_id": next(
                (row["id"] for row in self.sessions.values() if not row["terminal"]), None
            ),
            "limits": {"max_jobs": 8},
            "unknown_entries": 0,
            "sessions": list(self.sessions.values()),
            "real_client_result": False,
            "ready_for_user_acceptance": False,
        }

    def review(self, identity: str) -> dict[str, Any]:
        value = {
            "schema_version": 1,
            "id": identity,
            "run_id": "c" * 32,
            "scope": SCOPE,
            "result_status": "prefix_saved",
            "reason": "cast_budget_reached",
            "counts": dict(COUNTS),
            "execution_prefix_verified": True,
            "cast_effect_statuses": ["UNKNOWN"],
            "frames": [
                {
                    "sequence": sequence,
                    "png_sha256": hashlib.sha256(self.frames[identity, sequence][0]).hexdigest(),
                    "width": 320,
                    "height": 192,
                    "capture_started_ns": str(2**53 + 1 + sequence),
                    "captured_monotonic_ns": str(2**53 + 1 + sequence),
                    # The UI must ignore URLs, even if a future response accidentally adds one.
                    "url": "https://invalid.example/never-load-this-frame",
                }
                for sequence in range(4)
            ],
            "steps": [
                {
                    "sequence": 0,
                    "action_kind": "move",
                    "direction": 1,
                    "skill": None,
                    "disposition": "applied",
                    "reason": "observed_directional_movement",
                    "visual_effect_status": "SUCCESS",
                    "before_frame": 0,
                    "after_frame": 1,
                },
                {
                    "sequence": 1,
                    "action_kind": "cast",
                    "direction": 1,
                    "skill": "lucky_seven",
                    "disposition": "applied",
                    "reason": "effect_not_yet_observed",
                    "visual_effect_status": "UNKNOWN",
                    "before_frame": 2,
                    "after_frame": 3,
                },
            ],
            # Deliberate hostile extras must never be rendered as a conclusion.
            "oracle": {"secret": "UI-ONLY-ORACLE-SENTINEL", "cast_hit_segments": 999},
        }
        return self.review_overrides.get(identity, value)

    @staticmethod
    def respond(route: Route, value: Any, status: int = 200) -> None:
        route.fulfill(
            status=status,
            content_type="application/json",
            headers={"Cache-Control": "no-store"},
            body=json.dumps(value),
        )

    def handle(self, route: Route) -> None:
        request = route.request
        path = urlparse(request.url).path
        body = None if request.post_data is None else json.loads(request.post_data)
        self.requests.append({"method": request.method, "path": path, "body": body})
        if path == "/api/content":
            self.respond(
                route,
                {
                    "classes": {"assassin": {"version": "authored-ui-only", "skills": []}},
                    "maps": {"builtin": ["henesys", "east_hill"]},
                    "models": ["pixel"],
                    "mission_options": {"builtin": ["standard"]},
                    "world_graphs": {},
                    "workspace_maps": {"entries": []},
                },
            )
        elif path == "/api/jobs":
            self.respond(route, [])
        elif path == BASE and request.method == "GET":
            self.respond(route, self.catalog())
        elif path == BASE + "/start" and request.method == "POST":
            assert body == {}, "The UI sent unauthorized start parameters"
            assert FIRST not in self.sessions, "The UI unexpectedly repeated a start"
            self.sessions[FIRST] = detail(state="queued")
            if self.start_mode == "pending":
                self.held_start = route
            elif self.start_mode == "lost":
                route.abort("failed")
            else:
                self.respond(route, self.sessions[FIRST])
        elif path.startswith(BASE + "/sessions/"):
            tail = path[len(BASE + "/sessions/") :].split("/")
            identity = tail[0]
            assert identity in self.sessions
            if tail[1:] == ["stop"] and request.method == "POST":
                assert body == {}, "The UI sent unauthorized stop parameters"
                if self.stop_mode == "lost":
                    route.abort("failed")
                else:
                    self.sessions[identity] = detail(
                        identity, state="stop_requested", stop_requested=True
                    )
                    self.respond(route, self.sessions[identity])
            elif tail[1:] == ["review"] and request.method == "GET":
                if identity in self.delayed_reviews:
                    self.held_reviews.setdefault(identity, []).append(route)
                else:
                    self.respond(route, self.review(identity))
            elif len(tail) == 3 and tail[1] == "frames" and request.method == "GET":
                sequence = int(tail[2])
                if (identity, sequence) in self.missing_frames:
                    self.respond(route, {"detail": "Authored missing-frame fixture"}, 404)
                else:
                    route.fulfill(
                        content_type="image/png",
                        headers={"Cache-Control": "no-store"},
                        body=self.frames[identity, sequence][0],
                    )
            elif len(tail) == 1 and request.method == "GET":
                self.respond(route, self.sessions[identity])
            else:
                raise AssertionError("Unexpected practice operation " + path)
        else:
            raise AssertionError("Unexpected mocked API operation " + path)

    def posts(self) -> list[dict[str, Any]]:
        return [row for row in self.requests if row["method"] == "POST"]


@contextmanager
def static_server(repository: Path) -> Iterator[str]:
    resources = repository / "src/maple_vision/resources/workbench"
    static = {
        "/" + name: (resources / name).read_bytes()
        for name in (
            "index.html",
            "app.js",
            "app.css",
            "desktop-observation.js",
            "owned-desktop-practice.js",
            "metronome.js",
            "boss-timer.js",
        )
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = urlparse(self.path).path
            name = "/index.html" if path == "/" else path.removeprefix("/static")
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if name not in static or (path != "/" and not path.startswith("/static/")):
                self.send_error(404)
                return
            raw = static[name]
            self.send_response(200)
            suffix = Path(name).suffix
            self.send_header(
                "Content-Type",
                {
                    ".html": "text/html; charset=utf-8",
                    ".js": "application/javascript",
                    ".css": "text/css",
                }[suffix],
            )
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, _format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
        assert not thread.is_alive(), "Authored static server failed to exit"


@contextmanager
def browser_case(
    browser: Browser,
    origin: str,
    fixture: Fixture,
    report: dict[str, Any],
    name: str,
    screenshots: Path,
    *,
    mobile: bool = False,
) -> Iterator[Page]:
    context = browser.new_context(
        viewport={"width": 390, "height": 844} if mobile else {"width": 1440, "height": 1100},
        reduced_motion="reduce",
    )
    page = context.new_page()
    page.set_default_timeout(8000)
    errors: list[str] = []
    external: list[str] = []
    dialogs: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def dialog_seen(dialog: Any) -> None:
        dialogs.append(dialog.type)
        dialog.dismiss()

    def route_request(route: Route) -> None:
        if not route.request.url.startswith(origin + "/"):
            external.append(route.request.url)
            route.abort()
        elif urlparse(route.request.url).path.startswith("/api/"):
            fixture.handle(route)
        else:
            route.continue_()

    page.on("dialog", dialog_seen)
    context.route("**/*", route_request)
    case: dict[str, Any] = {"name": name, "status": "running"}
    report["cases"].append(case)
    try:
        page.goto(origin + "/#owned-desktop-practice", wait_until="domcontentloaded")
        expect(page.locator("#view-owned-desktop-practice")).to_be_visible()
        yield page
        assert not errors, errors
        assert not external, external
        assert not dialogs, "The UI introduced an approval dialog"
        page.screenshot(path=str(screenshots / (name + ".png")), full_page=True)
        case["status"] = "passed"
    except Exception:
        case["status"] = "failed"
        case["traceback"] = traceback.format_exc()
        try:
            page.screenshot(path=str(screenshots / (name + "-failed.png")), full_page=True)
        except Exception:
            pass
        raise
    finally:
        case.update(
            requests=fixture.requests,
            posts=fixture.posts(),
            uncaught_errors=errors,
            unexpected_external_requests=external,
            dialogs=dialogs,
        )
        context.close()


def refresh(page: Page) -> None:
    button = page.locator("#owned-desktop-practice-refresh")
    expect(button).to_be_enabled()
    button.click()


def check_pixels(page: Page, fixture: Fixture, identity: str, side: str, sequence: int) -> None:
    image = page.locator("#owned-desktop-practice-" + side + "-frame img")
    expect(image).to_be_visible()
    expect(image).to_have_attribute("src", BASE + f"/sessions/{identity}/frames/{sequence}")
    rgba = image.evaluate(
        """img => {
          const canvas = document.createElement("canvas"); canvas.width = 320; canvas.height = 192;
          const context = canvas.getContext("2d"); context.drawImage(img, 0, 0);
          return Array.from(context.getImageData(0, 0, 320, 192).data);
        }"""
    )
    rgb = bytes(channel for index, channel in enumerate(rgba) if index % 4 != 3)
    assert hashlib.sha256(rgb).hexdigest() == fixture.frames[identity, sequence][1]


def exercise(browser: Browser, origin: str, report: dict[str, Any], screenshots: Path) -> None:
    fixture = Fixture()
    fixture.start_mode = "pending"
    with browser_case(
        browser, origin, fixture, report, "pending-start-independent-stop", screenshots
    ) as page:
        expect(page.locator("#owned-desktop-practice-start")).to_be_enabled()
        assert fixture.posts() == []
        expect(
            page.get_by_text("点击开始后，将打开并聚焦软件自己的练习窗口。", exact=False)
        ).to_be_visible()
        page.locator("#owned-desktop-practice-start").click()
        expect(page.locator("#owned-desktop-practice-stop")).to_be_enabled()
        assert fixture.held_start is not None
        assert fixture.posts() == [{"method": "POST", "path": BASE + "/start", "body": {}}]
        page.locator("#owned-desktop-practice-stop").click()
        expect(page.locator("#owned-desktop-practice-state")).to_have_text("等待实际退出与保存")
        expect(page.locator("#owned-desktop-practice-move")).to_have_text("待确认")
        Fixture.respond(fixture.held_start, detail(state="queued"))
        fixture.held_start = None
        expect(page.locator("#owned-desktop-practice-state")).to_have_text("等待实际退出与保存")
        fixture.sessions[FIRST] = detail(state="finalizing", stop_requested=True)
        refresh(page)
        expect(page.locator("#owned-desktop-practice-detail-state")).to_have_text("等待退出与保存")
        expect(page.locator("#owned-desktop-practice-cast")).to_have_text("待确认")
        fixture.sessions[FIRST] = finished()
        refresh(page)
        expect(page.locator("#owned-desktop-practice-detail-state")).to_have_text("已结束")
        expect(page.locator("#owned-desktop-practice-move")).to_have_text("1")
        expect(page.locator("#owned-desktop-practice-cast")).to_have_text("1")
        check_pixels(page, fixture, FIRST, "before", 0)
        check_pixels(page, fixture, FIRST, "after", 1)
        page.locator("#owned-desktop-practice-step").select_option("1")
        check_pixels(page, fixture, FIRST, "before", 2)
        check_pixels(page, fixture, FIRST, "after", 3)
        expect(page.locator("#owned-desktop-practice-effect")).to_have_text("画面效果尚未确认")
        expect(page.locator("#owned-desktop-practice-execution")).to_have_text("执行已确认")
        assert "UI-ONLY-ORACLE-SENTINEL" not in page.locator("body").inner_text()
        assert len(fixture.posts()) == 2
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#owned-desktop-practice-detail-state")).to_have_text("已结束")
        assert len(fixture.posts()) == 2

    fixture = Fixture()
    fixture.sessions = {FIRST: finished(), SECOND: finished(SECOND)}
    fixture.delayed_reviews.add(FIRST)
    with browser_case(
        browser, origin, fixture, report, "history-selection-exact-missing-frames", screenshots
    ) as page:
        expect(page.locator("#owned-desktop-practice-review-status")).to_contain_text("正在读取")
        page.locator(f'[data-session-id="{SECOND}"]').click()
        check_pixels(page, fixture, SECOND, "before", 0)
        fixture.delayed_reviews.clear()
        for route in fixture.held_reviews.pop(FIRST, []):
            Fixture.respond(route, fixture.review(FIRST))
        expect(page.locator(f'[data-session-id="{SECOND}"]')).to_have_attribute(
            "aria-current", "true"
        )
        check_pixels(page, fixture, SECOND, "before", 0)
        fixture.missing_frames.add((SECOND, 3))
        page.locator("#owned-desktop-practice-step-next").click()
        check_pixels(page, fixture, SECOND, "before", 2)
        expect(page.locator("#owned-desktop-practice-after-frame")).to_contain_text("没有替代画面")
        assert page.locator("#owned-desktop-practice-after-frame img").count() == 0
        assert fixture.posts() == []

    fixture = Fixture()
    fixture.start_mode = "lost"
    with browser_case(
        browser, origin, fixture, report, "lost-start-catalog-reconciliation", screenshots
    ) as page:
        expect(page.locator("#owned-desktop-practice-start")).to_be_enabled()
        page.locator("#owned-desktop-practice-start").click()
        expect(page.locator("#owned-desktop-practice-stop")).to_be_enabled()
        expect(page.locator("#owned-desktop-practice-start")).to_be_disabled()
        refresh(page)
        assert len(fixture.posts()) == 1
        assert fixture.posts()[0]["body"] == {}
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#owned-desktop-practice-stop")).to_be_enabled()
        assert len(fixture.posts()) == 1

    fixture = Fixture()
    fixture.sessions = {FIRST: detail(), SECOND: finished(SECOND)}
    fixture.stop_mode = "lost"
    with browser_case(
        browser, origin, fixture, report, "history-independent-lost-stop", screenshots
    ) as page:
        page.locator(f'[data-session-id="{SECOND}"]').click()
        check_pixels(page, fixture, SECOND, "before", 0)
        page.locator("#owned-desktop-practice-stop").click()
        expect(page.locator("#owned-desktop-practice-error")).to_contain_text(
            "不能据此认定练习已结束"
        )
        expect(page.locator("#owned-desktop-practice-state")).to_have_text("正在练习")
        assert fixture.posts() == [
            {"method": "POST", "path": BASE + f"/sessions/{FIRST}/stop", "body": {}}
        ]
        refresh(page)
        expect(page.locator("#owned-desktop-practice-state")).to_have_text("正在练习")
        expect(page.locator(f'[data-session-id="{SECOND}"]')).to_have_attribute(
            "aria-current", "true"
        )
        assert len(fixture.posts()) == 1

    fixture = Fixture()
    fixture.available = False
    fixture.sessions = {
        FIRST: detail(
            state="interrupted", terminal=True, created_at=None, reason="process_interrupted"
        ),
        SECOND: detail(
            SECOND, state="finished", terminal=True, counts=ZERO, reason="cancelled_before_start"
        ),
    }
    with browser_case(
        browser, origin, fixture, report, "zero-cancel-interrupted-unavailable", screenshots
    ) as page:
        expect(page.locator("#owned-desktop-practice-start")).to_be_disabled()
        expect(page.locator("#owned-desktop-practice-created")).to_contain_text("创建时间未记录")
        expect(page.locator("#owned-desktop-practice-move")).to_have_text("待确认")
        page.locator(f'[data-session-id="{SECOND}"]').click()
        expect(page.locator("#owned-desktop-practice-move")).to_have_text("0")
        expect(page.locator("#owned-desktop-practice-frames")).to_have_text("0")
        expect(page.locator("#owned-desktop-practice-result")).to_contain_text("启动前取消")
        assert page.locator("#owned-desktop-practice-before-frame img").count() == 0
        assert fixture.posts() == []

    fixture = Fixture()
    fixture.sessions[FIRST] = finished()
    invalid = fixture.review(FIRST)
    invalid["steps"][0]["visual_effect_status"] = "FAILURE"
    fixture.review_overrides[FIRST] = invalid
    with browser_case(
        browser, origin, fixture, report, "invalid-review-no-fabricated-result", screenshots
    ) as page:
        expect(page.locator("#owned-desktop-practice-review-status")).to_contain_text(
            "未能读取完整且匹配"
        )
        expect(page.locator("#owned-desktop-practice-review")).to_be_hidden()
        assert page.locator("#owned-desktop-practice-before-frame img").count() == 0
        assert fixture.posts() == []

    fixture = Fixture()
    fixture.sessions[FIRST] = finished()
    with browser_case(
        browser, origin, fixture, report, "mobile-read-only-history", screenshots, mobile=True
    ) as page:
        check_pixels(page, fixture, FIRST, "before", 0)
        page.locator("#owned-desktop-practice-step-next").click()
        expect(page.locator("#owned-desktop-practice-effect")).to_have_text("画面效果尚未确认")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.locator('[data-view="runs"]').click()
        expect(page.locator("#view-owned-desktop-practice")).to_be_hidden()
        page.locator('[data-view="owned-desktop-practice"]').click()
        expect(page.locator("#view-owned-desktop-practice")).to_be_visible()
        expect(page.locator("#owned-desktop-practice-detail-state")).to_have_text("已结束")
        assert fixture.posts() == []


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--browser",
        default=shutil.which("google-chrome") or shutil.which("chromium"),
        help="Actual Chromium/Chrome/Edge executable; no stub fallback.",
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--screenshots", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Preserve the prior result; choose a new output filename.")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.screenshots.mkdir(parents=True, exist_ok=True)
    repository = Path(__file__).resolve().parents[1]
    report: dict[str, Any] = {
        "scope": "real_chromium_with_authored_mock_api_ui_only",
        "fixtures_are_authored": True,
        "actual_http_backend": False,
        "native_execution": False,
        "real_client_result": False,
        "ready_for_user_acceptance": False,
        "source_sha256": {
            name: hashlib.sha256((repository / name).read_bytes()).hexdigest()
            for name in SOURCE_FILES
        },
        "cases": [],
        "passed": False,
        "browser_executable": args.browser,
    }
    exit_code = 1
    try:
        with static_server(repository) as origin, sync_playwright() as driver:
            browser = driver.chromium.launch(
                headless=True,
                executable_path=args.browser,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            report["browser_version"] = browser.version
            try:
                exercise(browser, origin, report, args.screenshots)
            finally:
                browser.close()
                report["browser_disconnected_after_close"] = not browser.is_connected()
        report["passed"] = True
        exit_code = 0
    except Exception:
        report["failure_traceback"] = traceback.format_exc()
    finally:
        report["passed_cases"] = sum(row["status"] == "passed" for row in report["cases"])
        report["failed_cases"] = sum(row["status"] == "failed" for row in report["cases"])
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(
            json.dumps(
                {key: report[key] for key in ("scope", "passed", "passed_cases", "failed_cases")}
            )
        )
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
