import hashlib
import json
from pathlib import Path

import pytest

from maple_vision.catalog import canonical_json
from maple_vision.owned_live_route import verify_live_route_execution
from maple_vision.owned_route_evidence import PRODUCER, verify_owned_live_route_evidence
from maple_vision.owned_route_playback import finalize_route_playback, verify_route_playback
from maple_vision.owned_session import OwnedSession

EXAMPLES = Path(__file__).parents[1] / "examples"


def _write(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )


def _rewrite_manifest(path: Path, value: dict) -> None:
    payload = {key: item for key, item in value.items() if key != "integrity"}
    value["integrity"] = {
        "algorithm": "sha256",
        "manifest_sha256": hashlib.sha256(canonical_json(payload).encode()).hexdigest(),
    }
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")


def _taken_over(tmp_path: Path, steps: int = 0):
    session = OwnedSession(EXAMPLES)
    session.confirm("J")
    route = tmp_path / "route"
    execution = session.start_live_layered_route(route)
    displayed = []
    for _ in range(steps):
        item = execution.step()
        assert item is not None
        displayed.append((item.source_sequence, item.image))
    execution.cancel("manual_takeover")
    return route, execution, tuple(displayed)


def test_attempt_identity_precedes_decisions_and_seal_is_complete(tmp_path):
    session = OwnedSession(EXAMPLES)
    session.confirm("J")
    route = tmp_path / "route"
    execution = session.start_live_layered_route(route)

    attempt = json.loads((route / "attempt.json").read_text())
    assert attempt["attempt_id"] == execution.attempt_id
    assert attempt["producer"] == PRODUCER
    assert len(execution.attempt_id) == 32
    assert not (route / "evidence-manifest.json").exists()

    execution.cancel("manual_takeover")
    verified = verify_owned_live_route_evidence(route)
    manifest = json.loads((route / "evidence-manifest.json").read_text())
    names = {item["path"] for item in manifest["files"]}
    assert verified["attempt_id"] == execution.attempt_id
    assert verified["producer"] == PRODUCER
    assert verified["status"] == "taken_over"
    assert verified["attempt_denominator_contribution"] == 1
    assert names == {
        "attempt.json",
        "class-package.json",
        "final-state.json",
        "final.png",
        "initial-state.json",
        "input-binding-confirmation.json",
        "input-bindings.json",
        "map-pack.json",
        "player-review.json",
        "preview.gif",
        "runtime-config.json",
        "summary.json",
        "trace.jsonl",
    }
    assert manifest["operations_performed_by_sealing"] == {
        "game_inputs": 0,
        "model_calls": 0,
        "reinference_runs": 0,
        "replays": 0,
        "simulator_runs": 0,
    }


def test_sealed_execution_rejects_changed_missing_extra_and_linked_bytes(tmp_path):
    route, _, _ = _taken_over(tmp_path)
    summary = route / "summary.json"
    original = summary.read_bytes()
    summary.write_bytes(original + b" ")
    with pytest.raises(ValueError, match="sealed file changed"):
        verify_owned_live_route_evidence(route)
    summary.write_bytes(original)

    extra = route / "extra.txt"
    extra.write_text("not declared", encoding="utf-8")
    with pytest.raises(ValueError, match="missing or undeclared"):
        verify_owned_live_route_evidence(route)
    extra.unlink()

    target = route / "outside.txt"
    target.write_text("target", encoding="utf-8")
    link = route / "linked.txt"
    link.symlink_to(target)
    with pytest.raises(ValueError, match="symlink"):
        verify_owned_live_route_evidence(route)


def test_self_consistent_manifest_cannot_drop_required_execution_files(tmp_path):
    route, _, _ = _taken_over(tmp_path)
    manifest_path = route / "evidence-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    removed = next(item for item in manifest["files"] if item["path"] == "runtime-config.json")
    manifest["files"].remove(removed)
    manifest["file_count"] -= 1
    manifest["total_bytes"] -= removed["bytes"]
    (route / "runtime-config.json").unlink()
    _rewrite_manifest(manifest_path, manifest)
    with pytest.raises(ValueError, match="incomplete or malformed"):
        verify_owned_live_route_evidence(route)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("kind", "forged"),
        ("attempt_denominator_contribution", 99),
        ("schema_version", True),
        ("attempt_denominator_contribution", 1.0),
    ],
)
def test_attempt_semantics_are_verified_after_self_consistent_sealing(tmp_path, field, value):
    session = OwnedSession(EXAMPLES)
    session.confirm("J")
    route = tmp_path / "route"
    execution = session.start_live_layered_route(route)
    attempt = json.loads((route / "attempt.json").read_text())
    attempt[field] = value
    _write(route / "attempt.json", attempt)
    execution.cancel("manual_takeover")
    with pytest.raises(ValueError, match="identities disagree"):
        verify_owned_live_route_evidence(route)


@pytest.mark.parametrize("schema", [True, 1.0])
def test_manifest_schema_rejects_json_bool_and_float(tmp_path, schema):
    route, _, _ = _taken_over(tmp_path)
    manifest_path = route / "evidence-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["schema_version"] = schema
    _rewrite_manifest(manifest_path, manifest)
    with pytest.raises(ValueError, match="manifest|inventory totals"):
        verify_owned_live_route_evidence(route)


@pytest.mark.parametrize(
    ("section", "field", "value"),
    [
        ("operations_performed_by_sealing", "simulator_runs", False),
        ("derived_namespace", "part_of_sealed_execution", 0),
        ("producer", "real_client_result", 0),
    ],
)
def test_manifest_nested_bool_and_integer_types_are_not_interchangeable(
    tmp_path, section, field, value
):
    route, _, _ = _taken_over(tmp_path)
    manifest_path = route / "evidence-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest[section][field] = value
    _rewrite_manifest(manifest_path, manifest)
    with pytest.raises(ValueError, match="manifest|inventory totals"):
        verify_owned_live_route_evidence(route)


def test_playback_is_derived_without_rewriting_sealed_execution(tmp_path):
    route, execution, displayed = _taken_over(tmp_path, steps=2)
    assert execution.review is not None
    sealed_review = (route / "player-review.json").read_bytes()
    updated = finalize_route_playback(
        route,
        execution.review,
        displayed,
        status="taken_over",
        reason="manual_takeover",
    )
    assert updated["playback"]["replay"] == "derived/route-takeover.gif"
    assert (route / "player-review.json").read_bytes() == sealed_review
    assert (route / "derived/player-playback.json").is_file()
    assert verify_owned_live_route_evidence(route)["status"] == "taken_over"
    assert verify_route_playback(route)["status"] == "taken_over"
    assert verify_live_route_execution(route, updated)["executed_steps"] == 2


def test_invalid_playback_review_does_not_occupy_derived_namespace(tmp_path):
    route, execution, displayed = _taken_over(tmp_path, steps=1)
    assert execution.review is not None
    forged = dict(execution.review)
    forged["confirmed_key"] = "X"
    with pytest.raises(ValueError, match="changed sealed execution fields"):
        finalize_route_playback(
            route,
            forged,
            displayed,
            status="taken_over",
            reason="manual_takeover",
        )
    assert not (route / "derived").exists()
    finalize_route_playback(
        route,
        execution.review,
        displayed,
        status="taken_over",
        reason="manual_takeover",
    )
    assert (route / "derived/player-playback.json").is_file()


def test_relative_route_output_is_normalized_before_sealing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    session = OwnedSession(EXAMPLES)
    session.confirm("J")
    execution = session.start_live_layered_route(Path("relative-route"))
    execution.cancel("manual_takeover")
    assert execution.output == tmp_path / "relative-route"
    assert verify_owned_live_route_evidence(execution.output)["status"] == "taken_over"


def test_noncanonical_route_alias_is_normalized_and_remains_readable(tmp_path):
    session = OwnedSession(EXAMPLES)
    session.confirm("J")
    (tmp_path / "unused").mkdir()
    alias = tmp_path / "unused" / ".." / "aliased-route"
    execution = session.start_live_layered_route(alias)
    execution.cancel("manual_takeover")

    assert execution.output == (tmp_path / "aliased-route").resolve()
    assert verify_owned_live_route_evidence(alias)["status"] == "taken_over"


def test_terminal_failure_is_sealed_without_becoming_a_playable_success(tmp_path):
    session = OwnedSession(EXAMPLES)
    session.confirm("J")
    route = tmp_path / "failed-route"
    execution = session.start_live_layered_route(route)
    execution.supervisor.stopped = True
    execution.supervisor.reason = "forced_development_failure"
    assert execution.step() is None
    assert execution.status == "failed"
    assert verify_owned_live_route_evidence(route)["status"] == "failed"
    with pytest.raises(ValueError, match="invalid live closed-loop route evidence"):
        verify_live_route_execution(route)


def test_legacy_live_review_remains_verifiable(tmp_path):
    route, execution, _ = _taken_over(tmp_path)
    assert execution.review is not None and execution.summary is not None
    (route / "evidence-manifest.json").unlink()
    (route / "attempt.json").unlink()
    summary = dict(execution.summary)
    summary.pop("attempt_id")
    summary.pop("producer")
    summary["schema_version"] = 1
    _write(route / "summary.json", summary)
    review = dict(execution.review)
    for key in ("attempt_id", "producer", "evidence_manifest"):
        review.pop(key)
    review["schema_version"] = 2
    review["execution"] = summary
    review["source_files"] = {
        name: hashlib.sha256((route / name).read_bytes()).hexdigest()
        for name in ("summary.json", "trace.jsonl", "preview.gif")
    }
    _write(route / "player-review.json", review)
    assert verify_live_route_execution(route)["executed_steps"] == 0
