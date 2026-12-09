"""Pure URL checks for the actual Edge driver; no browser or native qualification."""

from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

DRIVER = (
    Path(__file__).resolve().parents[1] / "scripts/verify_desktop_observation_workbench_browser.py"
)
ORIGIN = "http://127.0.0.1:56898"
# Original URLs misclassified by run 48415756326 at source 11fa1fb38cc9.
# That failed run and its original report remain preserved separately.
ORIGINAL_BLOBS = (
    "blob:http://127.0.0.1:56898/fa702a2f-bd38-4c1e-aa0b-787b3e6f3e01",
    "blob:http://127.0.0.1:56898/b8b60aa8-35e9-40bc-bf12-b9e9b1146fff",
    "blob:http://127.0.0.1:56898/ba268f76-538c-4f17-b54e-3ea2dd2a92af",
)
OBJECT_ID = "fa702a2f-bd38-4c1e-aa0b-787b3e6f3e01"
Recorder = Callable[[str, str, list[str], list[str]], None]


@pytest.fixture(scope="module")
def record_scope() -> Recorder:
    # Execute the real self-contained function without importing the driver's
    # optional Playwright/Windows dependencies or starting its main routine.
    source = ast.parse(DRIVER.read_text(encoding="utf-8"), filename=str(DRIVER))
    functions = [
        node
        for node in source.body
        if isinstance(node, ast.FunctionDef) and node.name == "record_request_scope"
    ]
    assert len(functions) == 1
    namespace: dict[str, object] = {}
    module = ast.Module(body=functions, type_ignores=[])
    exec(compile(module, str(DRIVER), "exec"), namespace)
    return cast(Recorder, namespace["record_request_scope"])


def test_original_three_same_origin_blobs_keep_failure_cause_and_new_classification(
    record_scope: Recorder,
) -> None:
    # Reproduce the exact old guard before exercising its replacement.
    old_outside = [url for url in ORIGINAL_BLOBS if not url.startswith(ORIGIN + "/")]
    assert old_outside == list(ORIGINAL_BLOBS)
    outside: list[str] = []
    accepted: list[str] = []
    for url in ORIGINAL_BLOBS:
        record_scope(url, ORIGIN, outside, accepted)
    assert outside == []
    assert accepted == list(ORIGINAL_BLOBS)


@pytest.mark.parametrize(
    "path", ["/", "/api/key-profiles", "/api/key-profiles/sources/abc/image.png", "/#keys"]
)
def test_existing_local_http_scope_is_preserved(record_scope: Recorder, path: str) -> None:
    outside: list[str] = []
    accepted: list[str] = []
    record_scope(ORIGIN + path, ORIGIN, outside, accepted)
    assert outside == accepted == []


@pytest.mark.parametrize(
    "url",
    [
        "https://example.invalid/image.png",
        "http://127.0.0.1:56899/image.png",
        "http://localhost:56898/image.png",
        "https://127.0.0.1:56898/image.png",
        ORIGIN + ".example.invalid/image.png",
        ORIGIN + "@example.invalid/image.png",
        "blob:https://example.invalid/" + OBJECT_ID,
        "blob:http://127.0.0.1:56899/" + OBJECT_ID,
        "blob:http://localhost:56898/" + OBJECT_ID,
        "blob:https://127.0.0.1:56898/" + OBJECT_ID,
        "blob:" + ORIGIN + ".example.invalid/" + OBJECT_ID,
        "blob:" + ORIGIN + "@example.invalid/" + OBJECT_ID,
        "blob:null/" + OBJECT_ID,
        "blob:" + ORIGINAL_BLOBS[0],
        "data:image/png;base64,iVBORw0KGgo=",
        "blob:" + ORIGIN + "/image.png",
        ORIGINAL_BLOBS[0] + "/another.png",
        ORIGINAL_BLOBS[0] + "?query=1",
        ORIGINAL_BLOBS[0] + "#fragment",
    ],
)
def test_external_or_non_object_urls_still_fail_the_existing_scope_guard(
    record_scope: Recorder, url: str
) -> None:
    outside: list[str] = []
    accepted: list[str] = []
    record_scope(url, ORIGIN, outside, accepted)
    assert outside == [url]
    assert accepted == []


def test_origin_is_current_not_the_port_from_the_original_failure(record_scope: Recorder) -> None:
    origin = "http://127.0.0.1:61001"
    current = ORIGINAL_BLOBS[0].replace(ORIGIN, origin)
    outside: list[str] = []
    accepted: list[str] = []
    record_scope(current, origin, outside, accepted)
    record_scope(ORIGINAL_BLOBS[0], origin, outside, accepted)
    assert accepted == [current]
    assert outside == [ORIGINAL_BLOBS[0]]


def test_mixed_request_log_keeps_all_external_and_local_blob_occurrences(
    record_scope: Recorder,
) -> None:
    external = "blob:https://example.invalid/" + OBJECT_ID
    outside: list[str] = []
    accepted: list[str] = []
    for url in (ORIGIN + "/api/key-profiles", ORIGINAL_BLOBS[0], external, ORIGINAL_BLOBS[0]):
        record_scope(url, ORIGIN, outside, accepted)
    assert accepted == [ORIGINAL_BLOBS[0], ORIGINAL_BLOBS[0]]
    assert outside == [external]


def test_actual_context_request_listener_uses_the_same_scope_recorder(
    record_scope: Recorder,
) -> None:
    source = ast.parse(DRIVER.read_text(encoding="utf-8"), filename=str(DRIVER))
    callbacks = [
        node.args[1]
        for node in ast.walk(source)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "context"
        and node.func.attr == "on"
        and len(node.args) == 2
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "request"
    ]
    assert len(callbacks) == 1
    outside: list[str] = []
    accepted: list[str] = []
    callback = eval(
        compile(ast.Expression(body=callbacks[0]), str(DRIVER), "eval"),
        {
            "record_request_scope": record_scope,
            "origin": ORIGIN,
            "outside_requests": outside,
            "local_blob_requests": accepted,
        },
    )
    callback(SimpleNamespace(url=ORIGIN + "/api/key-profiles"))
    for url in ORIGINAL_BLOBS:
        callback(SimpleNamespace(url=url))
    external = "blob:https://example.invalid/" + OBJECT_ID
    callback(SimpleNamespace(url=external))
    assert accepted == list(ORIGINAL_BLOBS)
    assert outside == [external]
