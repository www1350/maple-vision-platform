"""Practice provenance must stay separate from real records and selected content."""

import copy

import pytest

from maple_vision import feedback_bundle as feedback
from maple_vision.catalog import canonical_json


def authored_context():
    return {
        "context_scope": "feedback_practice_only",
        "practice_id": "a" * 32,
        "practice": {
            "example_id": "target-wait-v1",
            "source_manifest_sha256": "b" * 64,
            "capture_sha256": "c" * 64,
            "scope": "self_authored_feedback_practice",
            "selected_assets": [
                {
                    "source_id": "d" * 64,
                    "asset_id": "diagnostic",
                    "kind": "json",
                    "frame_sequence": None,
                    "event_ids": ["scene-start", "target-wait"],
                    "coverage": "selected_fields_only",
                },
                {
                    "source_id": "e" * 64,
                    "asset_id": "wait-frame",
                    "kind": "png",
                    "frame_sequence": 1,
                    "event_ids": ["target-wait"],
                    "coverage": "visible_pixels_only",
                },
            ],
            "omitted_asset_ids": ["events", "start-frame"],
            "events": [
                {
                    "event_id": "scene-start",
                    "sequence": 0,
                    "illustrated_time_ms": "0",
                    "frame_asset_id": "start-frame",
                    "code": "example_start",
                },
                {
                    "event_id": "target-wait",
                    "sequence": 1,
                    "illustrated_time_ms": "1000",
                    "frame_asset_id": "wait-frame",
                    "code": "example_target_wait",
                },
            ],
            "event_links_are_source_associations_only": True,
            "is_execution_attempt": False,
            "real_client_result": False,
            "claims_action_success": False,
            "attempt_denominator_contribution": 0,
        },
        "observed_environment": {
            "operating_system": "Linux",
            "architecture": "x86_64",
            "python_implementation": "CPython",
            "python_version": "3.12.10",
            "package_name": "maple-vision-platform",
            "package_version": "0.13.0",
        },
        "ready_for_user_acceptance": False,
    }


def test_practice_context_fits_existing_budget_detaches_and_has_no_ledger_identity():
    value = authored_context()
    result = feedback._context(value)
    assert result == value
    assert feedback.MAX_CONTEXT_BYTES == 8192
    assert len(canonical_json(result).encode()) < feedback.MAX_CONTEXT_BYTES
    assert not {"ledger_id", "binding_sha256", "plan_sha256", "attempt_id"} & set(result)
    value["practice"]["selected_assets"][0]["event_ids"].clear()
    assert result == authored_context()


@pytest.mark.parametrize(
    "change",
    [
        lambda item: item.update(ledger_id="a" * 32),
        lambda item: item.update(binding_sha256="f" * 64),
        lambda item: item.update(recording_projection={}),
        lambda item: item.update(saved_run_projection_ids=[]),
        lambda item: item.update(context_scope="acceptance_record_only"),
        lambda item: item.update(practice_id="b" * 64),
        lambda item: item.update(ready_for_user_acceptance=0),
        lambda item: item["practice"].update(example_id="real-client-failure"),
        lambda item: item["practice"].update(scope="user_supplied_recording"),
        lambda item: item["practice"].update(is_execution_attempt=0),
        lambda item: item["practice"].update(real_client_result=True),
        lambda item: item["practice"].update(claims_action_success=True),
        lambda item: item["practice"].update(attempt_denominator_contribution=False),
        lambda item: item["practice"].update(event_links_are_source_associations_only=1),
        lambda item: item["practice"].update(omitted_asset_ids=["events"]),
        lambda item: item["practice"].update(
            omitted_asset_ids=["diagnostic", "events", "start-frame"]
        ),
        lambda item: item["practice"].update(title="PRIVATE_NICKNAME"),
        lambda item: item["practice"].update(source_manifest_sha256="not-a-hash"),
        lambda item: item["practice"]["events"][0].update(sequence=False),
        lambda item: item["practice"]["events"][1].update(illustrated_time_ms=1000),
        lambda item: item["practice"]["events"][1].update(code="actual_failure"),
        lambda item: item["practice"]["events"][1].update(frame_asset_id="start-frame"),
        lambda item: item["practice"]["selected_assets"][0].update(coverage="complete_diagnostic"),
        lambda item: item["practice"]["selected_assets"][0].update(frame_sequence=0),
        lambda item: item["practice"]["selected_assets"][1].update(frame_sequence=True),
        lambda item: item["practice"]["selected_assets"][1].update(event_ids=["scene-start"]),
        lambda item: item["practice"]["selected_assets"][1].update(source_id="d" * 64),
        lambda item: item["practice"]["selected_assets"][1].update(kind="text"),
        lambda item: item["practice"]["selected_assets"].reverse(),
        lambda item: item["observed_environment"].update(hostname="PRIVATE_HOSTNAME"),
        lambda item: item["observed_environment"].update(package_version="0.13.0+private"),
        lambda item: item["observed_environment"].update(package_version=False),
        lambda item: item["observed_environment"].update(python_version="3.12.10 /home/private"),
        lambda item: item["observed_environment"].update(architecture="private-workstation"),
        lambda item: item["observed_environment"].update(operating_system=["Linux"]),
    ],
)
def test_practice_context_rejects_mixed_scopes_claims_private_text_and_type_aliases(change):
    value = authored_context()
    change(value)
    with pytest.raises(ValueError):
        feedback._context(value)


@pytest.mark.parametrize(
    "entries",
    [
        [{"source_id": "d" * 64, "kind": "json"}],
        [{"source_id": "d" * 64, "kind": "json"}, {"source_id": "e" * 64, "kind": "json"}],
        [
            {"source_id": "d" * 64, "kind": "json"},
            {"source_id": "e" * 64, "kind": "png"},
            {"source_id": "f" * 64, "kind": "png"},
        ],
    ],
)
def test_practice_context_must_map_every_and_only_actual_selected_source(entries):
    context = feedback._context(authored_context())
    with pytest.raises(feedback.FeedbackConflict):
        feedback._context_sources(context, entries)


def test_practice_context_actual_selected_sources_and_missing_package_version_are_valid():
    value = authored_context()
    value["observed_environment"]["package_version"] = None
    context = feedback._context(value)
    feedback._context_sources(
        context,
        [{"source_id": "d" * 64, "kind": "json"}, {"source_id": "e" * 64, "kind": "png"}],
    )


def test_practice_context_cannot_increase_existing_context_byte_limit():
    value = authored_context()
    value["observed_environment"]["package_version"] = "0" * 8192
    with pytest.raises(ValueError, match="byte limit"):
        feedback._context(value)


def test_ordinary_saved_evidence_and_old_acceptance_context_remain_compatible():
    assert feedback._context(None) is None
    old = {
        "context_scope": "acceptance_record_only",
        "ledger_id": "a" * 32,
        "ledger_revision": 0,
        "plan_sha256": "b" * 64,
        "binding_sha256": "c" * 64,
        "entry_revisions": [],
    }
    assert feedback._context(copy.deepcopy(old)) == old
