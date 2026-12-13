"""Real executor, workspace lease and saved-byte service; authored loop stand-in.

These tests do not qualify a native window. Native HTTP qualification has its
own isolated Windows producer and original evidence.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading

import pytest

from maple_vision import owned_desktop_workbench as module
from maple_vision.owned_desktop_evidence import seal_owned_desktop_loop
from maple_vision.owned_desktop_loop import OwnedDesktopLoop
from maple_vision.owned_desktop_workbench import OwnedDesktopConflict, OwnedDesktopWorkbench
from maple_vision.workbench import Workbench
from tests.test_owned_desktop_evidence import completed_fixture as specimen_fixture


class ControlledLoop:
    def __init__(self, output, source):
        self.output, self.source = output, source
        self.run_id = "a" * 32
        self.started = self.stepped = self.closed = 0
        self.active = False
        self.stop_reasons = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.close_entered = threading.Event()
        self.close_release = threading.Event()
        self.close_release.set()
        self.quiescent = threading.Event()
        self.quiescent.set()
        self.close_error = False
        self.query_error = False

    @property
    def owned_work_active(self):
        if self.query_error:
            raise OSError("authored unknown process state")
        return not self.quiescent.is_set()

    def start(self):
        self.started += 1
        shutil.copytree(self.source, self.output)
        self.active = not self.stop_reasons
        return {}

    def step(self):
        self.stepped += 1
        self.entered.set()
        assert self.release.wait(8), "test must release its authored synchronous operation"
        self.active = False
        return None

    def stop(self, reason="manual_takeover"):
        self.stop_reasons.append(reason)
        self.active = False

    def close(self):
        self.closed += 1
        self.close_entered.set()
        assert self.close_release.wait(8)
        if self.close_error:
            raise OSError("authored close could not confirm exit")
        return json.loads((self.output / "summary.json").read_bytes())


def saved_specimen(tmp_path):
    source_root = tmp_path / "specimen"
    source_root.mkdir()
    output, summary = specimen_fixture.__wrapped__(source_root)
    summary["capture_attempt_count"] = summary["capture_count"]
    seal_owned_desktop_loop(output, summary)
    return output


@pytest.fixture
def harness(tmp_path):
    source = saved_specimen(tmp_path)
    manager = Workbench(tmp_path / "workspace")
    loops = []

    def factory(path):
        loop = ControlledLoop(path, source)
        loops.append(loop)
        return loop

    service = OwnedDesktopWorkbench(manager, loop_factory=factory)
    try:
        yield manager, service, loops
    finally:
        for loop in loops:
            loop.query_error = False
            loop.quiescent.set()
            loop.close_release.set()
            loop.release.set()
        service.close()
        manager.close()


def finish(service, loops):
    detail = service.start()
    loop = loops[-1]
    assert loop.entered.wait(3)
    loop.release.set()
    service._jobs[detail["id"]].future.result(timeout=8)
    return detail["id"], loop


def owner_probe(manager):
    script = """
import sqlite3, sys
connection = sqlite3.connect(sys.argv[1], timeout=0)
try:
    connection.execute('BEGIN EXCLUSIVE')
except sqlite3.OperationalError:
    print('blocked')
else:
    print('acquired')
finally:
    connection.close()
"""
    return subprocess.check_output(
        [sys.executable, "-c", script, str(manager.root / "owner.sqlite")], text=True
    ).strip()


def test_catalog_and_construction_do_not_create_a_loop_or_attempt(harness):
    _, service, loops = harness
    assert service.catalog()["sessions"] == []
    assert service.busy_jobs() == []
    assert not loops and list(service.root.iterdir()) == []


def test_actual_executor_stop_does_not_claim_return_or_release_workspace(harness):
    manager, service, loops = harness
    identity = service.start()["id"]
    loop = loops[-1]
    assert loop.entered.wait(3)
    stopped = service.stop(identity)
    assert not stopped["terminal"] and stopped["stop_requested"]
    assert stopped["counts"] is None and stopped["state"] == "stop_requested"
    assert loop.stop_reasons == ["manual_takeover"]
    assert service.busy_jobs() == [{"id": identity, "state": "stop_requested"}]
    assert service.close() == {"closed": False, "job_running": True}
    assert owner_probe(manager) == "blocked"
    closing = threading.Thread(target=manager.close)
    closing.start()
    try:
        assert closing.is_alive() and owner_probe(manager) == "blocked"
        with pytest.raises(OwnedDesktopConflict):
            service.review(identity)
        loop.release.set()
        closing.join(8)
        assert not closing.is_alive() and owner_probe(manager) == "acquired"
        assert service.close() == {"closed": True, "job_running": False}
    finally:
        loop.release.set()
        closing.join(8)


def test_stop_before_executor_admission_never_starts_or_constructs_evidence(harness):
    manager, service, loops = harness
    blocker = threading.Event()
    holding = manager.executor.submit(blocker.wait, 8)
    try:
        identity = service.start()["id"]
        service.stop(identity)
        assert loops[-1].started == 0
    finally:
        blocker.set()
        holding.result(timeout=3)
    service._jobs[identity].future.result(timeout=5)
    final = service.detail(identity)
    assert final["state"] == "finished" and final["reason"] == "cancelled_before_start"
    assert final["counts"] == dict.fromkeys(module._COUNTS, 0)
    assert not final["verified"] and not final["review_available"]
    assert loops[-1].started == loops[-1].closed == 0
    assert not (service.root / identity / "evidence").exists()


def test_second_start_is_rejected_while_actual_work_is_pending(harness):
    _, service, loops = harness
    identity = service.start()["id"]
    assert loops[-1].entered.wait(3)
    with pytest.raises(OwnedDesktopConflict):
        service.start()
    assert len(loops) == len(service.catalog()["sessions"]) == 1
    assert service.catalog()["active_id"] == identity


def test_result_saved_before_function_returns_is_still_not_terminal(harness, monkeypatch):
    _, service, loops = harness
    written, release = threading.Event(), threading.Event()
    original = service._create

    def pause(path, value):
        raw = original(path, value)
        if path.name == "result.json":
            written.set()
            assert release.wait(8)
        return raw

    monkeypatch.setattr(service, "_create", pause)
    identity = service.start()["id"]
    assert loops[-1].entered.wait(3)
    loops[-1].release.set()
    try:
        assert written.wait(5)
        assert (service.root / identity / "result.json").is_file()
        assert service.detail(identity)["state"] == "finalizing"
        assert service.detail(identity)["terminal"] is False
        assert service.busy_jobs()
        with pytest.raises(OwnedDesktopConflict):
            service.review(identity)
    finally:
        release.set()
    service._jobs[identity].future.result(timeout=5)
    assert service.detail(identity)["terminal"]


def test_initial_failure_is_not_hidden_by_missing_start_receipt(harness, monkeypatch):
    _, service, loops = harness

    def reject_start(loop):
        loop.close_error = True
        raise ValueError("owned readiness PID differs from the held child PID")

    monkeypatch.setattr(ControlledLoop, "start", reject_start)
    identity = service.start()["id"]
    service._jobs[identity].future.result(timeout=5)
    assert loops[-1].closed == 1
    assert loops[-1].stepped == 0
    for detail in (service.detail(identity), service.catalog()["sessions"][0]):
        assert detail["state"] == "failed" and detail["reason"] == "start_failed"
        assert detail["counts"] is None and not detail["review_available"]
    directory = service.root / identity
    for stage in ("execution", "seal"):
        assert json.loads((directory / f"failure-{stage}.json").read_bytes())["stage"] == stage
    assert not (directory / "evidence/start.json").exists()


@pytest.mark.parametrize("unknown_query", [False, True])
def test_failed_close_keeps_root_lease_until_held_work_is_observably_gone(harness, unknown_query):
    manager, service, loops = harness
    identity = service.start()["id"]
    loop = loops[-1]
    assert loop.entered.wait(3)
    loop.close_error = True
    loop.quiescent.clear()
    loop.query_error = unknown_query
    loop.release.set()
    assert loop.close_entered.wait(3)
    try:
        assert service.close()["job_running"]
        assert service.detail(identity)["state"] == "finalizing"
        assert owner_probe(manager) == "blocked"
        assert not (service.root / identity / "result.json").exists()
        assert loop.closed == 1
    finally:
        loop.query_error = False
        loop.quiescent.set()
    service._jobs[identity].future.result(timeout=5)
    final = service.detail(identity)
    assert final["state"] == "failed" and final["reason"] == "seal_failed"
    assert final["counts"] is None and not final["verified"]
    assert loop.closed == 1
    assert (service.root / identity / "failure-seal.json").is_file()


def test_stop_can_reach_held_loop_even_when_save_directory_was_moved(harness):
    _, service, loops = harness
    identity = service.start()["id"]
    loop = loops[-1]
    assert loop.entered.wait(3)
    original = service.root / identity
    moved = service.root / "retained-moved-attempt"
    original.rename(moved)
    try:
        answer = service.stop(identity)
        assert answer["stop_requested"] and not answer["terminal"]
        assert loop.stop_reasons == ["manual_takeover"]
    finally:
        moved.rename(original)


def test_completed_readback_uses_only_bound_original_bytes_and_keeps_unknown(harness, monkeypatch):
    manager, service, loops = harness
    identity, loop = finish(service, loops)
    base = service.root / identity
    before = {
        p.relative_to(base).as_posix(): p.read_bytes() for p in base.rglob("*") if p.is_file()
    }

    def forbidden(*args, **kwargs):
        raise AssertionError("history must not construct, capture, decide or replay")

    monkeypatch.setattr(service, "_factory", forbidden)
    for name in ("start", "step", "close"):
        monkeypatch.setattr(loop, name, forbidden)
    final = service.detail(identity)
    assert final["terminal"] and final["verified"] and final["review_available"]
    assert final["counts"] == {
        "move": 1,
        "cast": 1,
        "frames": 4,
        "unconfirmed": 0,
        "capture_attempts": 4,
    }
    review = service.review(identity)
    assert review["id"] == identity and review["cast_effect_statuses"] == ["UNKNOWN"]
    assert (
        review["frames"][0]["png_sha256"] == hashlib.sha256(service.frame(identity, 0)).hexdigest()
    )
    assert service.frame(identity, 0) == before["evidence/frames/000000.png"]
    text = json.dumps(review)
    assert '"oracle"' not in text and '"nonce"' not in text and '"path"' not in text
    service.close()
    reopened = OwnedDesktopWorkbench(manager, loop_factory=forbidden)
    assert reopened.catalog()["active_id"] is None
    assert reopened.review(identity) == review
    assert before == {
        p.relative_to(base).as_posix(): p.read_bytes() for p in base.rglob("*") if p.is_file()
    }


@pytest.mark.parametrize(
    "member", ["result.json", "review.json", "evidence/manifest.json", "evidence/frames/000000.png"]
)
def test_changed_saved_member_is_rejected_without_rewriting_history(harness, member):
    _, service, loops = harness
    identity, _ = finish(service, loops)
    path = service.root / identity / member
    if member == "result.json":
        changed = json.loads(path.read_bytes())
        changed["request_sha256"] = "0" * 64
        path.write_text(json.dumps(changed))
    else:
        with path.open("ab") as stream:
            stream.write(b" ")
    changed_raw = path.read_bytes()
    with pytest.raises(OwnedDesktopConflict):
        service.frame(identity, 0)
    assert path.read_bytes() == changed_raw


@pytest.mark.parametrize("kind", ["hardlink", "symlink", "directory"])
def test_saved_frame_alias_or_wrong_type_is_never_served(harness, kind, tmp_path):
    _, service, loops = harness
    identity, _ = finish(service, loops)
    path = service.root / identity / "evidence/frames/000000.png"
    saved = path.read_bytes()
    path.unlink()
    target = tmp_path / "retained.png"
    target.write_bytes(saved)
    if kind == "hardlink":
        os.link(target, path)
    elif kind == "symlink":
        try:
            path.symlink_to(target)
        except OSError:
            pytest.skip("this Windows host cannot create a symlink")
    else:
        path.mkdir()
    with pytest.raises(OwnedDesktopConflict):
        service.frame(identity, 0)
    assert target.read_bytes() == saved


def test_bad_history_does_not_hide_a_healthy_attempt_or_enable_replay(harness):
    manager, service, loops = harness
    healthy, _ = finish(service, loops)
    bad = "b" * 32
    (service.root / bad).mkdir()
    (service.root / bad / "request.json").write_text('{"created_at":[]}')
    service.close()
    reopened = OwnedDesktopWorkbench(manager, loop_factory=lambda path: pytest.fail("no replay"))
    rows = {row["id"]: row for row in reopened.catalog()["sessions"]}
    assert rows[healthy]["verified"]
    assert rows[bad]["state"] == "interrupted" and rows[bad]["counts"] is None
    assert not reopened.busy_jobs()


def test_failed_result_publication_preserves_private_failure_and_becomes_interrupted_on_reopen(
    harness, monkeypatch
):
    manager, service, loops = harness
    create = service._create

    def fail(path, value):
        if path.name == "result.json":
            raise OSError("authored publication failure")
        return create(path, value)

    monkeypatch.setattr(service, "_create", fail)
    identity, _ = finish(service, loops)
    assert service.detail(identity)["state"] == "failed"
    assert service.detail(identity)["reason"] == "result_save_failed"
    assert (service.root / identity / "failure-result.json").is_file()
    assert (service.root / identity / "evidence/manifest.json").is_file()
    service.close()
    reopened = OwnedDesktopWorkbench(manager, loop_factory=lambda path: pytest.fail("no replay"))
    assert reopened.detail(identity)["state"] == "interrupted"
    assert not (service.root / identity / "result.json").exists()


def test_partial_and_unknown_entries_consume_capacity_without_automatic_deletion(harness):
    _, service, loops = harness
    for i in range(module.MAX_JOBS):
        (service.root / f"retained-{i}").mkdir()
    before = sorted(p.name for p in service.root.iterdir())
    with pytest.raises(OwnedDesktopConflict, match="容量"):
        service.start()
    assert not loops and sorted(p.name for p in service.root.iterdir()) == before
    assert service.catalog()["unknown_entries"] == module.MAX_JOBS


def test_second_controller_cannot_hide_actual_work_from_shutdown_inventory(harness):
    manager, service, loops = harness
    identity = service.start()["id"]
    assert loops[-1].entered.wait(3)
    with pytest.raises(OwnedDesktopConflict, match="控制器"):
        OwnedDesktopWorkbench(manager, loop_factory=lambda path: pytest.fail("no second loop"))
    service.close()
    with pytest.raises(OwnedDesktopConflict, match="控制器"):
        OwnedDesktopWorkbench(manager, loop_factory=lambda path: pytest.fail("no second loop"))
    assert service.busy_jobs()[0]["id"] == identity
    loops[-1].release.set()
    service._jobs[identity].future.result(timeout=8)
    reopened = OwnedDesktopWorkbench(manager, loop_factory=lambda path: pytest.fail("no replay"))
    assert not reopened.busy_jobs() and reopened.detail(identity)["terminal"]


def test_public_loop_ownership_query_tracks_actual_held_step_reader_and_process(tmp_path):
    loop = OwnedDesktopLoop(tmp_path / "never-started")
    assert not loop.owned_work_active
    loop._step_lock.acquire()
    try:
        assert loop.owned_work_active
    finally:
        loop._step_lock.release()
    release = threading.Event()
    reader = threading.Thread(target=release.wait, args=(5,))
    loop._reader = reader
    reader.start()
    try:
        assert loop.owned_work_active
    finally:
        release.set()
        reader.join(3)
    assert not loop.owned_work_active
    assert not (tmp_path / "never-started").exists()
