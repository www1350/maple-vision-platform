"""Real Chromium UI checks with authored mock API and PNGs; never native qualification."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import shutil
import sys
import threading
import traceback
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from PIL import Image, ImageDraw

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page, Route

BASE = "/api/owned-desktop-practice"
SCOPE = "project_owned_native_desktop_visual_loop"
FIRST, SECOND = "a" * 32, "b" * 32
COUNTS = {"move": 1, "cast": 1, "frames": 4, "unconfirmed": 0, "capture_attempts": 4}
ZERO = dict.fromkeys(COUNTS, 0)
DOWNLOAD_FILENAME = "authored-owned-feedback.zip"
SOURCE_FILES = (
    "src/maple_vision/resources/workbench/owned-desktop-practice.js",
    "src/maple_vision/resources/workbench/index.html",
    "src/maple_vision/resources/workbench/app.js",
    "src/maple_vision/resources/workbench/app.css",
    "scripts/verify_owned_desktop_practice_state.mjs",
    "scripts/verify_owned_desktop_practice_browser.py",
)


class AuthoredDownloads:
    """Serve only immutable attachments explicitly registered by the current case."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next_case = 0
        self._active: tuple[int, str] | None = None
        self._files: dict[str, bytes] = {}
        self._requests: list[dict[str, Any]] = []

    def begin_case(self, name: str) -> int:
        with self._lock:
            if self._active is not None:
                raise ValueError("The prior authored download case is still active")
            self._next_case += 1
            self._active = self._next_case, name
            return self._next_case

    def register(self, case_id: int, path: str, raw: bytes) -> None:
        if (
            re.fullmatch(BASE + r"/sessions/[0-9a-f]{32}/feedback/exports/[0-9a-f]{32}", path)
            is None
            or type(raw) is not bytes
            or not raw
        ):
            raise ValueError("Invalid authored attachment registration")
        with self._lock:
            if self._active is None or self._active[0] != case_id:
                raise ValueError("The authored attachment belongs to an inactive case")
            if path in self._files:
                raise ValueError("An authored attachment cannot be replaced")
            self._files[path] = raw

    def case_requests(self, case_id: int) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(row) for row in self._requests if row["case_id"] == case_id]

    def finish_case(self, case_id: int) -> list[dict[str, Any]]:
        with self._lock:
            if self._active is None or self._active[0] != case_id:
                raise ValueError("Cannot close another authored download case")
            rows = [dict(row) for row in self._requests if row["case_id"] == case_id]
            self._files.clear()
            self._active = None
            return rows

    def serve(self, handler: BaseHTTPRequestHandler) -> None:
        # Serializing the small authored response with case teardown ensures the
        # recorded bytes have actually been written before that case is closed.
        with self._lock:
            raw = self._files.get(handler.path) if self._active is not None else None
            body = raw if raw is not None else b"Unknown authored attachment\n"
            status = 200 if raw is not None else 404
            row: dict[str, Any] = {
                "case_id": self._active[0] if self._active else None,
                "case": self._active[1] if self._active else None,
                "method": handler.command,
                "path": handler.path,
                "status": status,
                "filename": DOWNLOAD_FILENAME if raw is not None else None,
                "bytes": None,
                "sha256": None,
                "write_completed": False,
                "failure": None,
            }
            try:
                handler.send_response(status)
                handler.send_header(
                    "Content-Type", "application/zip" if raw is not None else "text/plain"
                )
                handler.send_header("Content-Length", str(len(body)))
                handler.send_header("Cache-Control", "no-store")
                handler.send_header("X-Content-Type-Options", "nosniff")
                if raw is not None:
                    handler.send_header(
                        "Content-Disposition", f'attachment; filename="{DOWNLOAD_FILENAME}"'
                    )
                handler.end_headers()
                handler.wfile.write(body)
                row.update(bytes=len(body), sha256=hashlib.sha256(body).hexdigest())
                row["write_completed"] = True
            except OSError as error:
                row["failure"] = f"{type(error).__name__}: {error}"
                raise
            finally:
                self._requests.append(row)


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

    def __init__(self, downloads: AuthoredDownloads) -> None:
        self.downloads = downloads
        self.download_case: int | None = None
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
        self.feedback_prepared: set[str] = set()
        self.feedback_outputs: dict[str, bytes] = {}
        self.feedback_preview: dict[str, Any] | None = None
        self.feedback_zip: bytes | None = None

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

    def feedback_inventory(self, identity: str) -> dict[str, Any]:
        sources = []
        for sequence in range(4):
            raw = self.frames[identity, sequence][0]
            sources.append(
                {
                    "source_id": hashlib.sha256(
                        f"authored-{identity}-{sequence}".encode()
                    ).hexdigest(),
                    "kind": "png",
                    "local_label": f"已保存画面 {sequence}",
                    "bytes": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "width": 320,
                    "height": 192,
                    "frame_sequence": sequence,
                    "capture_started_ns": str(2**53 + 1 + sequence),
                    "captured_monotonic_ns": str(2**53 + 1 + sequence),
                }
            )
        sources.append(
            {
                "source_id": "4" * 64,
                "kind": "json",
                "local_label": "公开动作记录",
                "bytes": 42,
                "sha256": "2" * 64,
            }
        )
        return {
            "id": identity,
            "scope": SCOPE,
            "owned_desktop": {
                "id": identity,
                "run_id": "c" * 32,
                "scope": SCOPE,
                "manifest_sha256": "1" * 64,
                "review_sha256": "2" * 64,
                "projection_sha256": "3" * 64,
                "result_status": "prefix_saved",
                "counts": dict(COUNTS),
                "cast_effect_statuses": ["UNKNOWN"],
            },
            "sources": sources,
            "limits": {"selected_sources": 16},
            "default_selections": [],
            "is_execution_attempt": False,
            "attempt_denominator_contribution": 0,
            "real_client_result": False,
            "ready_for_user_acceptance": False,
        }

    def handle_feedback(self, route: Route, identity: str, tail: list[str], body: Any) -> None:
        """Authored backend responses qualify browser behavior only."""
        inventory = self.feedback_inventory(identity)
        if tail == ["prepare"]:
            assert body == {"expected_run_id": "c" * 32, "confirmed": True}
            self.feedback_prepared.add(identity)
            self.respond(route, inventory)
            return
        assert identity in self.feedback_prepared
        if not tail:
            assert body is None
            self.respond(route, inventory)
        elif tail[0] == "sources":
            source = next(row for row in inventory["sources"] if row["source_id"] == tail[1])
            assert source["kind"] == "png"
            if tail[2:] == ["content"]:
                route.fulfill(
                    content_type="image/png",
                    body=self.frames[identity, source["frame_sequence"]][0],
                )
            else:
                assert len(tail) == 2
                self.respond(route, source)
        elif tail == ["previews"]:
            assert body["expected_projection_sha256"] == "3" * 64
            assert len(body["selections"]) == 1
            chosen = body["selections"][0]
            source = next(
                row for row in inventory["sources"] if row["source_id"] == chosen["source_id"]
            )
            assert source["frame_sequence"] == 0 and chosen["expected_sha256"] == source["sha256"]
            assert chosen["rectangles"] == [{"x": 0, "y": 0, "width": 8, "height": 6}]
            with Image.open(io.BytesIO(self.frames[identity, 0][0])) as image:
                masked = image.convert("RGB")
            ImageDraw.Draw(masked).rectangle((0, 0, 7, 5), fill=(0, 0, 0))
            stream = io.BytesIO()
            masked.save(stream, format="PNG")
            raw = stream.getvalue()
            item = {
                "file_id": "file-0001",
                "archive_path": "evidence/file-0001.png",
                "source_id": source["source_id"],
                "source_sha256": source["sha256"],
                "source_bytes": source["bytes"],
                "kind": "png",
                "media_type": "image/png",
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
            context = {
                "context_scope": "owned_desktop_feedback_only",
                "owned_desktop": {
                    **inventory["owned_desktop"],
                    "selected_assets": [
                        {
                            "source_id": source["source_id"],
                            "kind": "png",
                            "frame_sequence": 0,
                            "capture_started_ns": source["capture_started_ns"],
                            "captured_monotonic_ns": source["captured_monotonic_ns"],
                        }
                    ],
                    "omitted_frame_sequences": [1, 2, 3],
                    "review_selected": False,
                },
                "is_execution_attempt": False,
                "attempt_denominator_contribution": 0,
                "real_client_result": False,
                "ready_for_user_acceptance": False,
            }
            manifest = {"scope": "authored_mock_ui_output", "files": [item], "context": context}
            manifest_raw = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode()
            self.feedback_outputs = {item["file_id"]: raw}
            self.feedback_preview = {
                "preview_id": "d" * 32,
                "preview_sha256": hashlib.sha256(manifest_raw).hexdigest(),
                "manifest": manifest,
                "files": [item],
                "ready_for_user_acceptance": False,
            }
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w") as archive:
                archive.writestr("manifest.json", manifest_raw)
                archive.writestr(item["archive_path"], raw)
            self.feedback_zip = stream.getvalue()
            self.respond(route, self.feedback_preview, 201)
        elif len(tail) == 4 and tail[0] == "previews" and tail[2] == "files":
            assert tail[1] == "d" * 32
            route.fulfill(content_type="image/png", body=self.feedback_outputs[tail[3]])
        elif tail == ["exports"]:
            assert self.feedback_preview is not None
            assert self.feedback_zip is not None
            assert body == {
                "preview_id": "d" * 32,
                "expected_preview_sha256": self.feedback_preview["preview_sha256"],
                "confirmed": True,
            }
            download_path = BASE + f"/sessions/{identity}/feedback/exports/" + "d" * 32
            assert self.download_case is not None
            self.downloads.register(self.download_case, download_path, self.feedback_zip)
            self.respond(
                route,
                {
                    "export_id": self.feedback_preview["preview_id"],
                    "preview_id": self.feedback_preview["preview_id"],
                    "manifest_sha256": self.feedback_preview["preview_sha256"],
                    "sha256": hashlib.sha256(self.feedback_zip).hexdigest(),
                    "bytes": len(self.feedback_zip),
                    "scope": "selected_saved_evidence_projection_not_complete_original",
                    "external_upload": False,
                    "ready_for_user_acceptance": False,
                    "download_url": download_path,
                    "filename": DOWNLOAD_FILENAME,
                },
                201,
            )
        elif tail == ["exports", "d" * 32]:
            assert self.feedback_zip is not None
            # Chromium attachment downloads may not pass through routing. Both
            # paths must receive the same registered bytes from the HTTP server.
            route.continue_()
        else:
            raise AssertionError("Unexpected authored feedback path " + "/".join(tail))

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
            if tail[1:2] == ["feedback"]:
                self.handle_feedback(route, identity, tail[2:], body)
            elif tail[1:] == ["stop"] and request.method == "POST":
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
def static_server(repository: Path, downloads: AuthoredDownloads) -> Iterator[str]:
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
            if path.startswith("/api/"):
                downloads.serve(self)
                return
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
    from playwright.sync_api import expect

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
    fixture.download_case = fixture.downloads.begin_case(name)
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
        try:
            context.close()
        finally:
            case["download_http_requests"] = fixture.downloads.finish_case(fixture.download_case)


def refresh(page: Page) -> None:
    from playwright.sync_api import expect

    button = page.locator("#owned-desktop-practice-refresh")
    expect(button).to_be_enabled()
    button.click()


def check_pixels(page: Page, fixture: Fixture, identity: str, side: str, sequence: int) -> None:
    from playwright.sync_api import expect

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


def exercise(
    browser: Browser,
    origin: str,
    report: dict[str, Any],
    screenshots: Path,
    downloads: AuthoredDownloads,
) -> None:
    from playwright.sync_api import expect

    fixture = Fixture(downloads)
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

    fixture = Fixture(downloads)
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

    fixture = Fixture(downloads)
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

    fixture = Fixture(downloads)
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

    fixture = Fixture(downloads)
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

    fixture = Fixture(downloads)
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

    fixture = Fixture(downloads)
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

    for mobile in (False, True):
        fixture = Fixture(downloads)
        fixture.sessions[FIRST] = finished()
        name = "owned-feedback-explicit-preview-download" + ("-mobile" if mobile else "")
        with browser_case(
            browser, origin, fixture, report, name, screenshots, mobile=mobile
        ) as page:
            expect(page.locator("#owned-desktop-practice-feedback")).to_be_enabled()
            assert fixture.posts() == []
            page.locator("#owned-desktop-practice-feedback").click()
            expect(page.locator("#feedback-owned-panel")).to_be_visible()
            expect(page.locator("#feedback-owned-scope")).to_contain_text("尚未确认")
            expect(page.locator("#feedback-practice-panel")).to_be_hidden()
            expect(page.locator("#feedback-generate")).to_be_disabled()
            assert len(fixture.posts()) == 1
            source = fixture.feedback_inventory(FIRST)["sources"][0]
            row = page.locator(f'#feedback-sources [data-source-id="{source["source_id"]}"]')
            row.locator("button").click()
            expect(page.locator("#feedback-image-editor")).to_be_visible()
            page.locator("#feedback-include").check()
            for field, value in (("x", "0"), ("y", "0"), ("width", "8"), ("height", "6")):
                page.locator("#feedback-mask-" + field).fill(value)
            page.locator("#feedback-mask-add").click()
            page.locator("#feedback-generate").click()
            expect(page.locator("#feedback-preview-owned-scope")).to_contain_text("UNKNOWN")
            expect(page.locator("#feedback-preview-owned-omitted")).to_contain_text("1、2、3")
            expect(page.locator("#feedback-review-progress")).to_have_text("1 / 1 已打开")
            pixels = page.locator("#feedback-preview-image").evaluate(
                "image => { const c=document.createElement('canvas');"
                "c.width=image.naturalWidth;c.height=image.naturalHeight;"
                "const g=c.getContext('2d');g.drawImage(image,0,0);"
                "return Array.from(g.getImageData(0,0,8,6).data); }"
            )
            assert pixels == [0, 0, 0, 255] * 48
            page.locator("#feedback-confirm").check()
            with page.expect_download() as download:
                page.locator("#feedback-export").click()
            download_record = {
                "url": download.value.url,
                "suggested_filename": download.value.suggested_filename,
                "failure": None,
            }
            report["cases"][-1]["download"] = download_record
            try:
                raw = Path(download.value.path()).read_bytes()
            finally:
                download_record["failure"] = download.value.failure()
            assert raw == fixture.feedback_zip
            download_path = BASE + f"/sessions/{FIRST}/feedback/exports/" + "d" * 32
            assert download_record == {
                "url": origin + download_path,
                "suggested_filename": DOWNLOAD_FILENAME,
                "failure": None,
            }
            assert fixture.download_case is not None
            served = downloads.case_requests(fixture.download_case)
            assert served and all(
                row["path"] == download_path
                and row["status"] == 200
                and row["bytes"] == len(raw)
                and row["sha256"] == hashlib.sha256(raw).hexdigest()
                and row["filename"] == DOWNLOAD_FILENAME
                and row["write_completed"] is True
                and row["failure"] is None
                for row in served
            )
            report["cases"][-1]["authored_download_sha256"] = hashlib.sha256(raw).hexdigest()
            assert len(fixture.posts()) == 3
            assert all(
                row["path"] not in (BASE + "/start", BASE + f"/sessions/{FIRST}/stop")
                for row in fixture.posts()
            )
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.screenshot(path=str(screenshots / (name + "-preview.png")), full_page=True)
            report["cases"][-1]["preview_screenshot"] = name + "-preview.png"
            page.reload(wait_until="domcontentloaded")
            expect(page.locator("#feedback-owned-panel")).to_be_visible()
            expect(page.locator("#feedback-generate")).to_be_disabled()
            assert len(fixture.posts()) == 3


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
        from playwright.sync_api import sync_playwright

        downloads = AuthoredDownloads()
        with static_server(repository, downloads) as origin, sync_playwright() as driver:
            browser = driver.chromium.launch(
                headless=True,
                executable_path=args.browser,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            report["browser_version"] = browser.version
            try:
                exercise(browser, origin, report, args.screenshots, downloads)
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
