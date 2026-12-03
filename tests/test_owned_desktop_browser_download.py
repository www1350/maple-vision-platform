"""Real HTTP attachment checks for the authored browser harness, without Chromium."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sys
import urllib.error
import urllib.request
import zipfile
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
DOWNLOAD = "/api/owned-desktop-practice/sessions/" + "a" * 32 + "/feedback/exports/" + "d" * 32


@pytest.fixture(scope="module")
def browser_fixture() -> Iterator[ModuleType]:
    name = "owned_browser_download_fixture_under_review"
    spec = importlib.util.spec_from_file_location(
        name, REPOSITORY / "scripts/verify_owned_desktop_practice_browser.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(name, None)


def authored_zip(label: str = "first") -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("manifest.json", json.dumps({"authored": label}))
        archive.writestr("evidence/binary.bin", bytes(range(256)))
    return target.getvalue()


def get(origin: str, path: str) -> tuple[int, dict[str, str], bytes]:
    try:
        with urllib.request.urlopen(origin + path, timeout=5) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read()


def test_unregistered_attachment_is_actual_http_404(browser_fixture: ModuleType) -> None:
    downloads = browser_fixture.AuthoredDownloads()
    with browser_fixture.static_server(REPOSITORY, downloads) as origin:
        status, headers, body = get(origin, DOWNLOAD)
    assert status == 404
    assert headers["Content-Type"] == "text/plain"
    assert "Content-Disposition" not in headers
    assert not zipfile.is_zipfile(io.BytesIO(body))


def test_registered_attachment_serves_exact_zip_and_records_written_bytes(
    browser_fixture: ModuleType,
) -> None:
    downloads = browser_fixture.AuthoredDownloads()
    case = downloads.begin_case("actual-http-exact-attachment")
    raw = authored_zip()
    downloads.register(case, DOWNLOAD, raw)
    with browser_fixture.static_server(REPOSITORY, downloads) as origin:
        status, headers, actual = get(origin, DOWNLOAD)
    assert status == 200 and actual == raw
    assert headers["Content-Type"] == "application/zip"
    assert headers["Content-Length"] == str(len(raw))
    assert headers["Content-Disposition"] == 'attachment; filename="authored-owned-feedback.zip"'
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    with zipfile.ZipFile(io.BytesIO(actual)) as archive:
        assert archive.testzip() is None
        assert archive.read("evidence/binary.bin") == bytes(range(256))
    rows = downloads.finish_case(case)
    assert len(rows) == 1
    assert rows[0] == {
        "case_id": case,
        "case": "actual-http-exact-attachment",
        "method": "GET",
        "path": DOWNLOAD,
        "status": 200,
        "filename": "authored-owned-feedback.zip",
        "bytes": len(actual),
        "sha256": hashlib.sha256(actual).hexdigest(),
        "write_completed": True,
        "failure": None,
    }


@pytest.mark.parametrize(
    "wrong_path",
    [
        DOWNLOAD.replace("a" * 32, "b" * 32),
        DOWNLOAD.replace("d" * 32, "e" * 32),
        DOWNLOAD + "?other=case",
        DOWNLOAD + "/extra",
    ],
)
def test_attachment_registration_never_serves_an_adjacent_url(
    browser_fixture: ModuleType, wrong_path: str
) -> None:
    downloads = browser_fixture.AuthoredDownloads()
    case = downloads.begin_case("exact-url")
    raw = authored_zip()
    downloads.register(case, DOWNLOAD, raw)
    with browser_fixture.static_server(REPOSITORY, downloads) as origin:
        assert get(origin, wrong_path)[0] == 404
        assert get(origin, DOWNLOAD)[2] == raw
    rows = downloads.finish_case(case)
    assert [row["status"] for row in rows] == [404, 200]
    assert rows[0]["path"] == wrong_path
    assert rows[1]["sha256"] == hashlib.sha256(raw).hexdigest()


def test_finished_case_clears_attachment_and_rejects_stale_registration(
    browser_fixture: ModuleType,
) -> None:
    downloads = browser_fixture.AuthoredDownloads()
    first = downloads.begin_case("first-case")
    original = authored_zip("first")
    downloads.register(first, DOWNLOAD, original)
    with browser_fixture.static_server(REPOSITORY, downloads) as origin:
        assert get(origin, DOWNLOAD)[2] == original
        first_rows = downloads.finish_case(first)
        assert get(origin, DOWNLOAD)[0] == 404
        second = downloads.begin_case("second-case")
        assert get(origin, DOWNLOAD)[0] == 404
        with pytest.raises(ValueError, match="inactive case"):
            downloads.register(first, DOWNLOAD, original)
        replacement = authored_zip("independent second case")
        downloads.register(second, DOWNLOAD, replacement)
        assert get(origin, DOWNLOAD)[2] == replacement
        second_rows = downloads.finish_case(second)
    assert [row["status"] for row in first_rows] == [200]
    assert [row["status"] for row in second_rows] == [404, 200]
    assert first_rows[0]["sha256"] == hashlib.sha256(original).hexdigest()
    assert second_rows[-1]["sha256"] == hashlib.sha256(replacement).hexdigest()
    assert first_rows[0]["sha256"] != second_rows[-1]["sha256"]


def test_registered_zip_is_immutable_and_registration_path_is_exact(
    browser_fixture: ModuleType,
) -> None:
    downloads = browser_fixture.AuthoredDownloads()
    case = downloads.begin_case("immutable-registration")
    raw = authored_zip()
    with pytest.raises(ValueError, match="Invalid authored attachment"):
        downloads.register(case, DOWNLOAD, bytearray(raw))
    with pytest.raises(ValueError, match="Invalid authored attachment"):
        downloads.register(case, DOWNLOAD + "?unexpected", raw)
    downloads.register(case, DOWNLOAD, raw)
    with pytest.raises(ValueError, match="cannot be replaced"):
        downloads.register(case, DOWNLOAD, authored_zip("changed"))
    with browser_fixture.static_server(REPOSITORY, downloads) as origin:
        assert get(origin, DOWNLOAD)[2] == raw
    assert downloads.finish_case(case)[0]["sha256"] == hashlib.sha256(raw).hexdigest()


def test_authored_export_registers_zip_and_intercepted_get_continues_to_same_http(
    browser_fixture: ModuleType,
) -> None:
    class Route:
        def __init__(self) -> None:
            self.responses: list[dict[str, Any]] = []
            self.continued = 0

        def fulfill(self, **response: Any) -> None:
            self.responses.append(response)

        def continue_(self) -> None:
            self.continued += 1

    downloads = browser_fixture.AuthoredDownloads()
    fixture = browser_fixture.Fixture(downloads)
    case = downloads.begin_case("actual-export-registration")
    fixture.download_case = case
    raw = authored_zip()
    fixture.feedback_zip = raw
    fixture.feedback_preview = {"preview_id": "d" * 32, "preview_sha256": "3" * 64}
    fixture.handle_feedback(
        Route(), "a" * 32, ["prepare"], {"expected_run_id": "c" * 32, "confirmed": True}
    )
    post = Route()
    fixture.handle_feedback(
        post,
        "a" * 32,
        ["exports"],
        {"preview_id": "d" * 32, "expected_preview_sha256": "3" * 64, "confirmed": True},
    )
    assert len(post.responses) == 1 and post.continued == 0
    export = json.loads(post.responses[0]["body"])
    assert export["download_url"] == DOWNLOAD
    assert export["sha256"] == hashlib.sha256(raw).hexdigest()
    routed_get = Route()
    fixture.handle_feedback(routed_get, "a" * 32, ["exports", "d" * 32], None)
    assert routed_get.continued == 1 and routed_get.responses == []
    with browser_fixture.static_server(REPOSITORY, downloads) as origin:
        assert get(origin, export["download_url"])[2] == raw
    assert downloads.finish_case(case)[0]["bytes"] == len(raw)
