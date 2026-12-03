"""Independent saved-byte and lifetime regressions for the workbench host.

The producer is an authored stand-in. These are integration counterexamples,
not native execution or user acceptance results.
"""

from __future__ import annotations

import hashlib
import json
import threading

import pytest
from test_owned_desktop_workbench import finish
from test_owned_desktop_workbench import harness as harness

from maple_vision import owned_desktop_workbench as module
from maple_vision.owned_desktop_workbench import OwnedDesktopConflict, OwnedDesktopWorkbench


def _replace_json(path, value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def test_changed_original_summary_invalidates_saved_review(harness):
    _, service, loops = harness
    identity, _ = finish(service, loops)
    path = service.root / identity / "evidence/summary.json"
    original = path.read_bytes()
    path.write_bytes(original + b" ")
    with pytest.raises(OwnedDesktopConflict):
        service.review(identity)
    assert path.read_bytes() == original + b" "


@pytest.mark.parametrize("changed", ["cast_effect", "readiness", "bool_count", "private_field"])
def test_rehashed_public_projection_cannot_override_its_original_source(harness, changed):
    _, service, loops = harness
    identity, _ = finish(service, loops)
    directory = service.root / identity
    review = json.loads((directory / "review.json").read_bytes())
    result = json.loads((directory / "result.json").read_bytes())
    original_manifest = (directory / "evidence/manifest.json").read_bytes()
    if changed == "cast_effect":
        review["steps"][-1]["visual_effect_status"] = "SUCCESS"
        review["cast_effect_statuses"] = ["SUCCESS"]
    elif changed == "readiness":
        review["ready_for_user_acceptance"] = True
    elif changed == "bool_count":
        review["counts"]["move"] = True
    else:
        review["oracle"] = {"nonce": "b" * 64, "private_path": "/private/child/program"}
    result["review_sha256"] = _replace_json(directory / "review.json", review)
    _replace_json(directory / "result.json", result)
    with pytest.raises(OwnedDesktopConflict):
        service.review(identity)
    assert (directory / "evidence/manifest.json").read_bytes() == original_manifest


def test_rewritten_frame_metadata_cannot_replace_a_manifest_bound_png(harness):
    _, service, loops = harness
    identity, _ = finish(service, loops)
    directory = service.root / identity
    result = json.loads((directory / "result.json").read_bytes())
    target = directory / "evidence/frames/000000.png"
    original = target.read_bytes()
    replacement = (directory / "evidence/frames/000001.png").read_bytes()
    assert replacement != original
    target.write_bytes(replacement)
    result["frame_members"][0].update(
        bytes=len(replacement), sha256=hashlib.sha256(replacement).hexdigest()
    )
    _replace_json(directory / "result.json", result)
    with pytest.raises(OwnedDesktopConflict):
        service.frame(identity, 0)
    assert target.read_bytes() == replacement


def test_stop_stays_independent_of_the_save_path_when_the_task_finishes_during_stop(
    harness, monkeypatch
):
    _, service, loops = harness
    identity = service.start()["id"]
    loop = loops[-1]
    assert loop.entered.wait(3)
    original = service.root / identity
    moved = service.root / "preserved-inflight-attempt"
    original.rename(moved)
    stop = loop.stop

    def stop_and_observe_actual_return(reason="manual_takeover"):
        stop(reason)
        if reason == "manual_takeover":
            loop.release.set()
            service._jobs[identity].future.result(timeout=5)

    monkeypatch.setattr(loop, "stop", stop_and_observe_actual_return)
    try:
        answer = service.stop(identity)
        assert answer["stop_requested"] is True and answer["terminal"] is True
        assert answer["counts"] is None and answer["verified"] is False
        assert "manual_takeover" in loop.stop_reasons
    finally:
        moved.rename(original)


def test_blocked_old_review_cannot_hold_the_control_lock_needed_to_stop_current_work(
    harness, monkeypatch
):
    _, service, loops = harness
    historical_id, _ = finish(service, loops)
    current_id = service.start()["id"]
    current_loop = loops[-1]
    assert current_loop.entered.wait(3)

    reviewing, release_review, stopped = threading.Event(), threading.Event(), threading.Event()
    original = module.build_owned_desktop_review
    errors = []
    replies = {}

    def blocked_historical_projection(output):
        if output.parent.name == historical_id:
            reviewing.set()
            assert release_review.wait(8), "test must release historical verification"
        return original(output)

    def read_history():
        try:
            replies["review"] = service.review(historical_id)
        except Exception as exc:
            errors.append(exc)

    def stop_current():
        try:
            replies["stop"] = service.stop(current_id)
        except Exception as exc:
            errors.append(exc)
        finally:
            stopped.set()

    monkeypatch.setattr(module, "build_owned_desktop_review", blocked_historical_projection)
    reader = threading.Thread(target=read_history)
    stopper = threading.Thread(target=stop_current)
    reader.start()
    try:
        assert reviewing.wait(3)
        stopper.start()
        assert stopped.wait(2), "saved review held the control lock required by stop"
        assert not release_review.is_set() and reader.is_alive()
        assert not errors
        assert current_loop.stop_reasons == ["manual_takeover"]
        assert replies["stop"]["stop_requested"] is True
        assert replies["stop"]["terminal"] is False
        assert replies["stop"]["counts"] is None
    finally:
        release_review.set()
        current_loop.release.set()
        reader.join(8)
        if stopper.ident is not None:
            stopper.join(8)
    assert not errors and not reader.is_alive() and not stopper.is_alive()
    assert replies["review"]["id"] == historical_id
    assert replies["review"]["cast_effect_statuses"] == ["UNKNOWN"]
    assert len(loops) == 2


def test_stopping_reopened_history_cannot_hold_the_lock_needed_by_current_stop(
    harness, monkeypatch
):
    manager, previous, loops = harness
    historical_id, _ = finish(previous, loops)
    previous.close()
    service = OwnedDesktopWorkbench(manager, loop_factory=previous._factory)
    current_id = service.start()["id"]
    current_loop = loops[-1]
    assert current_loop.entered.wait(3)

    reading, release_read, stopped = threading.Event(), threading.Event(), threading.Event()
    original = service._record
    errors = []
    replies = {}

    def blocked_history(identity):
        if identity == historical_id:
            reading.set()
            assert release_read.wait(8), "test must release the saved history read"
        return original(identity)

    def stop_history():
        try:
            replies["history"] = service.stop(historical_id)
        except Exception as exc:
            errors.append(exc)

    def stop_current():
        try:
            replies["current"] = service.stop(current_id)
        except Exception as exc:
            errors.append(exc)
        finally:
            stopped.set()

    monkeypatch.setattr(service, "_record", blocked_history)
    reader = threading.Thread(target=stop_history)
    stopper = threading.Thread(target=stop_current)
    reader.start()
    try:
        assert reading.wait(3)
        stopper.start()
        assert stopped.wait(2), "stopping old saved history held the live control lock"
        assert not release_read.is_set() and reader.is_alive()
        assert not errors
        assert current_loop.stop_reasons == ["manual_takeover"]
        assert replies["current"]["stop_requested"] is True
        assert replies["current"]["terminal"] is False
    finally:
        release_read.set()
        current_loop.release.set()
        reader.join(8)
        if stopper.ident is not None:
            stopper.join(8)
        service.close()
    assert not errors and not reader.is_alive() and not stopper.is_alive()
    assert replies["history"]["terminal"] is True
    assert len(loops) == 2
