import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from maple_vision.map_pack import MAX_MAP_PACK_BYTES, load_map_pack
from maple_vision.workbench_api import create_app

SAMPLE = Path(__file__).resolve().parents[1] / "examples/maps"


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "workspace"), base_url="http://localhost") as service:
        yield service


def post(client, data, **headers):
    return client.post(
        "/api/map-studio/validate",
        content=data,
        headers={"Content-Type": "application/json", **headers},
    )


@pytest.mark.parametrize("name", ["three-map-fixture.json", "branch-grove.json"])
def test_map_studio_round_trips_both_portal_schemas(client, tmp_path, name):
    source = SAMPLE / name
    assert post(client, source.read_bytes()).json() == load_map_pack(source).manifest()
    pack = json.loads(source.read_bytes())
    pack["maps"][0]["spawn_x"] += 1
    result = post(client, json.dumps(pack)).json()
    exported = tmp_path / "revised.json"
    exported.write_text(json.dumps(result["content"]), encoding="utf-8")
    assert load_map_pack(exported).manifest() == result
    assert result["content_sha256"] != load_map_pack(source).content_sha256
    assert client.get("/map-studio").status_code == 200
    assert client.get("/static/map-studio.js").status_code == 200
    assert (
        client.get("/api/map-studio/example").json()
        == load_map_pack(SAMPLE / "dead-forest-drill.json").manifest()
    )


def test_map_studio_refuses_unverified_and_oversize_bytes(client):
    raw = (SAMPLE / "three-map-fixture.json").read_bytes()
    repeated = raw.replace(b'"schema_version": 1', b'"schema_version": 1, "schema_version": 1')
    assert post(client, repeated).status_code == 422
    assert post(client, rb'{"\uD800":1,"\uD800":2}').status_code == 422
    assert post(client, b"\xff").status_code == 422
    assert post(client, raw, Origin="http://unrelated.local").status_code == 403
    assert post(client, b" " * MAX_MAP_PACK_BYTES + raw).status_code == 413
    assert (
        post(client, b" " * MAX_MAP_PACK_BYTES + raw, **{"Content-Length": "1"}).status_code == 413
    )
    pack = json.loads(raw)
    pack["maps"][0]["spawn_x"] = 307
    response = post(client, json.dumps(pack))
    assert response.status_code == 422 and "spawn_x" in response.json()["detail"]
    assert "content_sha256" not in response.json()
