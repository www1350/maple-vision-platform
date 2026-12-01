"""Authored temporary HTTP observations, never this user's acceptance results."""

import copy
import hashlib
import io
import json
import uuid
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from maple_vision.workbench_api import create_app

ORIGIN = "http://127.0.0.1"
CHOICES = {
    "符合": "reported_match",
    "不符合": "reported_mismatch",
    "无法判断": "reported_unknown",
    "未执行": "not_run",
}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path), base_url=ORIGIN) as http:
        yield http


def ledger(http):
    response = http.post("/api/acceptance/ledgers", json={})
    assert response.status_code == 201, response.text
    detail = response.json()
    return f"/api/acceptance/ledgers/{detail['ledger']['ledger_id']}", detail


def observation(revision=0, **changes):
    return {
        "schema_version": 2,
        "case_id": "UA12",
        "choice": "无法判断",
        "user_confirmed": True,
        "expected_revision": revision,
        "note": "",
        "case_session_id": None,
        "expected_case_revision": None,
        **changes,
    }


def case(http, endpoint):
    response = http.post(
        endpoint + "/case-sessions",
        json={"case_id": "UA12", "expected_revision": 0, "request_id": uuid.uuid4().hex},
    )
    assert response.status_code == 201, response.text
    value = response.json()
    return endpoint + "/case-sessions/" + value["case_session_id"], value


def operation(http, base, current, path, payload):
    response = http.post(
        base + path,
        json={
            **payload,
            "request_id": uuid.uuid4().hex,
            "expected_case_revision": current["revision"],
        },
    )
    assert response.status_code == 201, response.text
    value = response.json()
    assert value["case_session"]["case_session_id"] == current["case_session_id"]
    assert value["case_session"]["revision"] > current["revision"]
    return value["case_session"], value["result"]


def test_default_local_observations_allow_empty_notes_without_fabricated_release(client):
    endpoint, detail = ledger(client)
    assert detail["submission"]["can_record_user"] is False
    assert detail["submission"]["can_record_observation"] is True
    assert detail["ledger"]["binding"]["release_configuration"]["release_id"] is None
    developers = copy.deepcopy(detail["ledger"]["developer"])
    denominator = client.get("/api/saved-run-evidence").json()["attempt_denominator"]
    for revision, (choice, status) in enumerate(CHOICES.items()):
        response = client.post(
            endpoint + "/user-observations", json=observation(revision, choice=choice)
        )
        assert response.status_code == 200, response.text
        current = response.json()["ledger"]
        row = next(row for row in current["user_cases"] if row["id"] == "UA12")
        assert row["choice"] == choice and row["status"] == status
        assert row["effective_status"] != "passed"
        assert current["history"][-1]["note"] == ""
        assert current["history"][-1]["kind"] == "user_observation"
        assert current["developer"] == developers
        assert current["ready_for_user_acceptance"] is False
    assert client.get("/api/saved-run-evidence").json()["attempt_denominator"] == denominator
    assert client.get(endpoint).json()["ledger"]["revision"] == 4
    old_request = {
        "case_id": "UA12",
        "choice": "符合",
        "user_confirmed": True,
        "expected_revision": 4,
        "note": "",
        "evidence_ids": [],
    }
    assert client.post(endpoint + "/user-results", json=old_request).status_code == 422
    assert client.get(endpoint).json()["ledger"]["revision"] == 4


@pytest.mark.parametrize(
    "changes",
    [
        {"schema_version": 1},
        {"schema_version": 2.0},
        {"user_confirmed": 1},
        {"user_confirmed": False},
        {"expected_revision": True},
        {"expected_case_revision": 0},
        {"case_session_id": "a" * 32},
        {"case_id": "G08"},
        {"choice": "passed"},
        {"note": "x" * 2049},
        {"evidence_ids": []},
        {"path": "../private.txt"},
        {"producer": "pretend"},
        {"binding": {}},
        {"case_session_id": "A" * 32, "expected_case_revision": 0},
        {"choice": "未执行", "case_session_id": "a" * 32, "expected_case_revision": 0},
    ],
)
def test_observation_http_contract_rejects_client_proofs_and_untyped_values(client, changes):
    endpoint, _ = ledger(client)
    response = client.post(endpoint + "/user-observations", json=observation(**changes))
    assert response.status_code in {413, 422}, response.text
    assert client.get(endpoint).json()["ledger"]["history"] == []


def test_observation_stale_revision_and_origin_do_not_append_history(client):
    endpoint, _ = ledger(client)
    body = observation(note="中文" * 1024)
    assert client.post(endpoint + "/user-observations", json=body).status_code == 200
    assert client.post(endpoint + "/user-observations", json=body).status_code == 409
    assert (
        client.post(
            endpoint + "/user-observations",
            json=observation(1),
            headers={"Origin": "https://unrelated.invalid"},
        ).status_code
        == 403
    )
    assert client.get(endpoint).json()["ledger"]["revision"] == 1


def test_case_real_http_outputs_are_bound_but_never_become_technical_pass(client):
    endpoint, original = ledger(client)
    denominator = client.get("/api/saved-run-evidence").json()["attempt_denominator"]
    base, current = case(client, endpoint)
    current, practice = operation(
        client,
        base,
        current,
        "/feedback-practice",
        {"example_id": "target-wait-v1", "confirmed": True},
    )
    assert current["practice_id"] == practice["practice_id"]
    assert current["is_execution_attempt"] is False
    assert current["attempt_denominator_contribution"] == 0
    selections = copy.deepcopy(practice["default_selections"])
    assets = {row["source_id"]: row for row in practice["example"]["assets"]}
    private_literal = "D07_REDACT_ME_DO_NOT_EXPORT"
    for item in selections:
        if assets[item["source_id"]]["kind"] == "png":
            item["rectangles"] = [
                {"x": 80, "y": 132, "width": 137, "height": 20},
                {"x": 14, "y": 234, "width": 453, "height": 33},
            ]
        elif assets[item["source_id"]]["asset_id"] == "diagnostic":
            item["redact_literals"] = [private_literal]
    current, preview = operation(client, base, current, "/previews", {"selections": selections})
    assert preview["context"]["context_scope"] == "feedback_practice_only"
    assert "ledger_id" not in preview["context"]
    contents = {}
    for file in preview["files"]:
        response = client.get(base + f"/previews/{preview['preview_id']}/files/{file['file_id']}")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert hashlib.sha256(response.content).hexdigest() == file["sha256"]
        contents[file["archive_path"]] = response.content
        if file["media_type"] == "image/png":
            with Image.open(io.BytesIO(response.content)) as image:
                assert image.getpixel((80, 132)) == (0, 0, 0)
                assert image.getpixel((14, 234)) == (0, 0, 0)
                assert image.getpixel((0, 0)) == (24, 62, 59)
                assert not image.info
    current, exported = operation(
        client,
        base,
        current,
        "/exports",
        {
            "preview_id": preview["preview_id"],
            "expected_preview_sha256": preview["preview_sha256"],
            "confirmed": True,
        },
    )
    assert exported["download_url"] == base + "/exports/" + exported["export_id"]
    download = client.get(exported["download_url"])
    assert download.status_code == 200
    assert hashlib.sha256(download.content).hexdigest() == exported["sha256"]
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        assert set(archive.namelist()) == {"manifest.json", *contents}
        assert json.loads(archive.read("manifest.json")) == preview["manifest"]
        for name, content in contents.items():
            assert archive.read(name) == content
    current = client.get(base).json()
    assert private_literal not in json.dumps(current, ensure_ascii=False)
    assert current["ready_for_user_acceptance"] is False
    assert client.get(endpoint).json()["ledger"]["history"] == []
    response = client.post(
        endpoint + "/user-observations",
        json=observation(
            choice="符合",
            case_session_id=current["case_session_id"],
            expected_case_revision=current["revision"],
        ),
    )
    assert response.status_code == 200, response.text
    snapshot = response.json()["ledger"]
    row = next(row for row in snapshot["user_cases"] if row["id"] == "UA12")
    assert row["status"] == "reported_match" and row["effective_status"] != "passed"
    assert snapshot["developer"] == original["ledger"]["developer"]
    assert snapshot["ready_for_user_acceptance"] is False
    assert private_literal not in json.dumps(snapshot, ensure_ascii=False)
    assert client.get("/api/saved-run-evidence").json()["attempt_denominator"] == denominator


def test_case_cannot_adopt_an_unjournaled_preview_even_from_its_own_practice(client):
    endpoint, _ = ledger(client)
    base, current = case(client, endpoint)
    current, practice = operation(
        client,
        base,
        current,
        "/feedback-practice",
        {"example_id": "target-wait-v1", "confirmed": True},
    )
    outside = client.post(
        f"/api/feedback-practice/sessions/{practice['practice_id']}/previews",
        json={"selections": practice["default_selections"]},
    )
    assert outside.status_code == 201
    preview = outside.json()
    response = client.post(
        base + "/exports",
        json={
            "request_id": uuid.uuid4().hex,
            "expected_case_revision": current["revision"],
            "preview_id": preview["preview_id"],
            "expected_preview_sha256": preview["preview_sha256"],
            "confirmed": True,
        },
    )
    assert response.status_code in {404, 409, 422}, response.text
    assert client.get(base + "/previews/" + preview["preview_id"]).status_code in {404, 409, 422}
    other, _ = ledger(client)
    other_base = other + "/case-sessions/" + current["case_session_id"]
    assert client.get(other_base).status_code in {404, 422}
    assert client.get(other_base + "/feedback-practice").status_code in {404, 422}
    assert client.get(other).json()["ledger"]["history"] == []


def test_standalone_practice_never_silently_attaches_to_a_selected_case(client):
    endpoint, _ = ledger(client)
    base, current = case(client, endpoint)
    created = client.post(
        "/api/feedback-practice/sessions", json={"example_id": "target-wait-v1", "confirmed": True}
    )
    assert created.status_code == 201
    assert client.get(base).json() == current
    assert client.get(endpoint).json()["ledger"]["history"] == []
    listed = client.get(endpoint + "/case-sessions?case_id=UA12").json()
    assert [row["case_session_id"] for row in listed["case_sessions"]] == [
        current["case_session_id"]
    ]
    unsupported = client.post(
        endpoint + "/case-sessions",
        json={"case_id": "UA01", "expected_revision": 0, "request_id": uuid.uuid4().hex},
    )
    assert unsupported.status_code == 422
