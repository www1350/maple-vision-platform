"""Driver fault injection using authored TestClient data, not installed/Windows proof."""

import copy
import io
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from maple_vision.workbench_api import create_app
from scripts import verify_installed_player as driver

ORIGIN = "http://127.0.0.1"


@pytest.mark.parametrize("drop_selected_frames", [False, True])
def test_case_driver_requires_every_requested_source(tmp_path, monkeypatch, drop_selected_frames):
    """The pre-fix driver passed after all selected PNGs were silently dropped."""
    observed = {"requested_sources": 0, "forwarded_sources": 0, "png_preview_reads": 0}
    assets = {}
    with TestClient(create_app(tmp_path), base_url=ORIGIN) as http:

        def request_json(origin, path, body=None):
            assert origin == ORIGIN
            actual = copy.deepcopy(body)
            if path.endswith("/previews") and actual is not None:
                observed["requested_sources"] = len(actual["selections"])
                if drop_selected_frames:
                    actual["selections"] = [
                        row
                        for row in actual["selections"]
                        if assets[row["source_id"]]["asset_id"] == "events"
                    ]
                observed["forwarded_sources"] = len(actual["selections"])
            reply = http.get(path) if actual is None else http.post(path, json=actual)
            assert reply.status_code < 400, reply.text
            value = reply.json()
            if path.endswith("/feedback-practice") and body is not None:
                assets.update(
                    {row["source_id"]: row for row in value["result"]["example"]["assets"]}
                )
            return value

        def urlopen(url, timeout=5):
            parsed = urlsplit(url)
            assert parsed.scheme + "://" + parsed.netloc == ORIGIN
            reply = http.get(parsed.path)
            assert reply.status_code < 400, reply.text
            if (
                "/previews/" in url
                and "/files/" in url
                and reply.headers.get("content-type", "").startswith("image/png")
            ):
                observed["png_preview_reads"] += 1
            return io.BytesIO(reply.content)

        monkeypatch.setattr(driver, "request_json", request_json)
        monkeypatch.setattr(driver, "urlopen", urlopen)
        if drop_selected_frames:
            with pytest.raises(ValueError, match="preview omitted or substituted"):
                driver.verify_installed_case_observations(ORIGIN)
            assert observed == {
                "requested_sources": 4,
                "forwarded_sources": 1,
                "png_preview_reads": 0,
            }
        else:
            result = driver.verify_installed_case_observations(ORIGIN)
            assert result["passed"] is True
            assert result["scope"] == (
                "authored_installed_observations_and_case_http_not_actual_user_acceptance"
            )
            assert result["ready_for_user_acceptance"] is False
            assert observed == {
                "requested_sources": 4,
                "forwarded_sources": 4,
                "png_preview_reads": 2,
            }
