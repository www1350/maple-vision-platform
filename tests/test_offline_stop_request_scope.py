"""Exercise the real stop-page listener without requiring Playwright in pytest."""

import ast
import re
from pathlib import Path
from types import SimpleNamespace

DRIVER = Path(__file__).resolve().parents[1] / "scripts/verify_offline_run_stop_browser.py"


def test_only_current_origin_object_image_gets_are_local():
    # As in test_desktop_observation_browser_url_scope, isolate the listener
    # from optional browser imports. Exercise its request callback unchanged.
    source = ast.parse(DRIVER.read_text(encoding="utf-8"))
    (listener,) = [
        node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == "observe"
    ]
    scope = {"re": re, "Page": object, "Any": object}
    exec(compile(ast.Module([listener], []), str(DRIVER), "exec"), scope)
    callbacks = {}
    report = {
        "page_errors": [],
        "browser_requests": [],
        "unexpected_external_requests": [],
        "posts": [],
    }
    origin = "http://127.0.0.1:59147"
    scope["observe"](SimpleNamespace(on=callbacks.__setitem__), origin, report)

    def send(url, method="GET", resource="image"):
        callbacks["request"](
            SimpleNamespace(url=url, method=method, resource_type=resource, post_data=None)
        )

    # Original object URL from CI 48480323521. The old HTTP-only prefix
    # guard rejected this read along with the two other saved images.
    blob = f"blob:{origin}/81420027-7c20-45af-b078-80d18519b596"
    send(origin + "/api/jobs", resource="fetch")
    send(blob)
    assert not report["unexpected_external_requests"]
    rejected = [
        blob.replace("59147", "59148"),
        blob.replace(origin, "https://example.invalid"),
        blob.replace(origin, "null"),
        blob.replace(origin, origin + "@example.invalid"),
        blob + "/other",
        blob + "?query=1",
        f"blob:{origin}/not-an-object",
        "https://example.invalid/image.png",
    ]
    for url in rejected:
        send(url)
    send(blob, resource="fetch")
    send(blob, method="POST")
    assert report["unexpected_external_requests"] == [*rejected, blob, blob]
    assert len(report["browser_requests"]) == 4 + len(rejected)
    assert [row["url"] for row in report["posts"]] == [blob]
