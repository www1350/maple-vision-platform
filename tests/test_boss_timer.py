import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from test_player_manager_storage import storage_module as storage_module

from maple_vision import boss_timer
from maple_vision.workbench_api import create_app

ROUTE = "/api/player-tools/boss-timer"
RECORD = {"id": "1" * 32, "boss": "练习 BOSS", "channel": 4, "interval_seconds": 80}


def client(root, port=36541):
    return TestClient(create_app(root), base_url=f"http://127.0.0.1:{port}")


def test_manual_record_timestamp_identity_history_and_port_restart(
    tmp_path, monkeypatch, storage_module
):
    monkeypatch.setattr(boss_timer, "time", lambda: 1_799_999_999.95)
    with client(tmp_path) as api:
        assert api.get(ROUTE).json() == {"records": [], "next_before": None}
        assert api.post(ROUTE, json=RECORD).status_code == 200
        later = api.post(ROUTE, json={**RECORD, "id": "2" * 32, "interval_seconds": None}).json()
        assert later["interval_seconds"] is None
        assert api.post(ROUTE, json={**RECORD, "boss": "另一只"}).status_code == 409
    with client(tmp_path, 49827) as reopened:
        history = reopened.get(ROUTE).json()["records"]
        assert [r["id"] for r in history] == [later["id"], RECORD["id"]]
        original = history[1]
        assert original["recorded_at"] == 1_799_999_999
        assert original["recorded_at"] + original["interval_seconds"] == 1_800_000_079
        assert reopened.post(ROUTE, json=RECORD).json() == original
        assert reopened.get(ROUTE).json()["records"] == history

    with closing(sqlite3.connect(tmp_path / "sessions.sqlite")) as db:
        assert "boss_timer_records" in storage_module._schema(db, "sessions.sqlite")[1]


def test_concurrent_retries_and_keyset_pages_keep_each_independent_observation(tmp_path):
    with client(tmp_path) as api:
        with ThreadPoolExecutor(max_workers=6) as pool:
            receipts = list(pool.map(lambda _: api.post(ROUTE, json=RECORD).json(), range(12)))
        assert all(row == receipts[0] for row in receipts)
        for i in range(35):
            reply = api.post(ROUTE, json={**RECORD, "id": f"{i:032x}", "channel": i + 1})
            assert reply.status_code == 200
        first = api.get(ROUTE).json()
        assert len(first["records"]) == 30
        api.post(ROUTE, json={**RECORD, "id": "f" * 32})
        second = api.get(ROUTE, params={"before": first["next_before"]}).json()
        assert second["next_before"] is None
        assert len({r["id"] for r in first["records"] + second["records"]}) == 36


@pytest.mark.parametrize(
    "override",
    [
        {"boss": " \t "},
        {"boss": "BOSS\x00"},
        {"boss": "长" * 65},
        {"channel": 0},
        {"channel": True},
        {"interval_seconds": 0},
        {"interval_seconds": 31_536_001},
        {"interval_seconds": 1.5},
        {"id": "not-an-id"},
        {"observed_from_game": True},
        {"recorded_at": 99},
    ],
)
def test_invalid_input_never_creates_records(tmp_path, override):
    with client(tmp_path) as api:
        assert api.post(ROUTE, json={**RECORD, **override}).status_code == 422
        assert api.get(ROUTE).json()["records"] == []


def test_managed_workspace_copy_preserves_timer_records_and_independent_new_writes(
    tmp_path, storage_module
):
    original, copied = tmp_path / "current", tmp_path / "snapshot"
    with client(original) as api:
        receipt = api.post(ROUTE, json=RECORD).json()
    storage_module._copy_tree(original, copied)
    with client(copied, 49831) as api:
        assert api.get(ROUTE).json()["records"] == [receipt]
        assert api.post(ROUTE, json={**RECORD, "id": "a" * 32}).status_code == 200
    with client(original) as api:
        assert api.get(ROUTE).json()["records"] == [receipt]
