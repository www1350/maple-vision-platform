"""The ordinary player CLI exposes packaged content without changing lower APIs."""

import time
from pathlib import Path

from fastapi.testclient import TestClient

from maple_vision.cli import main
from maple_vision.workbench import Workbench


def test_normal_workbench_uses_packaged_death_forest_from_an_empty_working_directory(
    tmp_path, monkeypatch
):
    import uvicorn

    monkeypatch.chdir(tmp_path)
    observed = {}

    def serve(app, **options):
        assert options == {"host": "127.0.0.1", "port": 8765, "proxy_headers": False}
        with TestClient(app, base_url="http://127.0.0.1") as http:
            content = http.get("/api/content").json()
            assert content["scope"] == "synthetic_fixture"
            assert "lucky_seven" in content["classes"]["throwing_star"]["skills"]
            assert content["maps"]["dead-forest-drill"] == ["drill_forest_1", "drill_forest_2"]
            assert "dead-forest-layered-hunt" in content["mission_options"]["dead-forest-drill"]
            profile = {
                "schema_version": 1,
                "profile_id": "Self-authored installed-entry test",
                "bindings": [{"key": "J", "skill": "lucky_seven"}],
            }
            confirmation = http.post(
                "/api/input-profile/confirmation",
                json={
                    "schema_version": 1,
                    "profile": profile,
                    "comparison_source": "live_window_manual_comparison",
                    "source_image": None,
                    "user_confirmed": True,
                    "automatic_skill_recognition": False,
                },
            ).json()
            submitted = http.post(
                "/api/jobs",
                json={
                    "kind": "run",
                    "job": "throwing_star",
                    "map_id": "dead-forest-drill",
                    "mission": "dead-forest-layered-hunt",
                    "seed": 17,
                    "input_profile": profile,
                    "input_confirmation": confirmation,
                },
            )
            assert submitted.status_code == 202, submitted.text
            identity = submitted.json()["id"]
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                result = http.get(f"/api/jobs/{identity}").json()
                if result["state"] == "finished":
                    break
                time.sleep(0.02)
            else:
                raise AssertionError("packaged practice route did not finish")
            assert result["outcome"] == "completed", result
            assert result["result"]["independent_goal_check"] is True
            assert result["result"]["maps_visited"] == ["drill_forest_1", "drill_forest_2"]
            assert (
                result["result"]["input_confirmation"]["receipt_sha256"]
                == confirmation["receipt_sha256"]
            )
            observed["completed"] = True

    monkeypatch.setattr(uvicorn, "run", serve)
    assert main(["workbench", "--workspace", str(tmp_path / "workspace")]) == 0
    assert observed == {"completed": True}
    assert not (tmp_path / "examples").exists()


def test_explicit_workbench_content_override_remains_authoritative(tmp_path, monkeypatch):
    import uvicorn

    custom = tmp_path / "empty-custom-content"
    custom.mkdir()

    def serve(app, **options):
        with TestClient(app, base_url="http://127.0.0.1") as http:
            content = http.get("/api/content").json()
            assert set(content["classes"]) == {"assassin", "dragon_knight", "cleric"}
            assert content["maps"] == {"builtin": ["meadow", "cavern"]}
            assert content["missions"] == {"standard": None}

    monkeypatch.setattr(uvicorn, "run", serve)
    assert (
        main(
            [
                "workbench",
                "--workspace",
                str(tmp_path / "workspace"),
                "--examples",
                str(custom),
            ]
        )
        == 0
    )


def test_lower_workbench_api_keeps_its_explicit_builtin_only_default(tmp_path):
    manager = Workbench(tmp_path)
    try:
        assert set(manager.classes) == {"assassin", "dragon_knight", "cleric"}
        assert manager.maps == {"builtin": None}
        assert manager.missions == {"standard": None}
    finally:
        manager.close()


def test_missing_explicit_content_never_falls_back_to_bundled_practice(
    tmp_path, monkeypatch, capsys
):
    import uvicorn

    def serve(app, **options):
        with TestClient(app, base_url="http://127.0.0.1"):
            raise AssertionError("invalid override must fail during startup")

    monkeypatch.setattr(uvicorn, "run", serve)
    assert (
        main(
            [
                "workbench",
                "--workspace",
                str(tmp_path / "workspace"),
                "--examples",
                str(Path(tmp_path / "missing")),
            ]
        )
        == 2
    )
    assert "examples directory does not exist" in capsys.readouterr().err
