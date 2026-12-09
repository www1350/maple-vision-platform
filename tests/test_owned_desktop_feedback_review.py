"""Independent integration counterexamples for saved native-loop feedback.

The existing controlled loop copies an authored, genuinely verifiable seal.
These tests never qualify a native window or a user's recording. Active
components are forbidden after the authored specimen has been constructed.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import shutil
import subprocess
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image
from test_owned_desktop_evidence import completed_fixture, write_lines
from test_owned_desktop_workbench import ControlledLoop, finish, owner_probe

from maple_vision import feedback_bundle
from maple_vision import owned_desktop_evidence as evidence
from maple_vision import owned_desktop_feedback_workbench as feedback_module
from maple_vision.owned_desktop_feedback_workbench import OwnedDesktopFeedbackWorkbench
from maple_vision.owned_desktop_workbench import OwnedDesktopWorkbench
from maple_vision.workbench import Workbench

_PRIVATE = "/private/child-machine/never-export-this-pipe"
_NONCE = "b" * 64


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _encoded(value):
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()


def _snapshot(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


@pytest.fixture
def feedback_host(tmp_path):
    source_parent = tmp_path / "authored-source"
    source_parent.mkdir()
    source, summary = completed_fixture.__wrapped__(source_parent)
    summary["capture_attempt_count"] = summary["capture_count"]
    summary["runtime_snapshot"] = {
        "private_path": _PRIVATE,
        "pipe_nonce": _NONCE,
        "oracle": {"not_a_visual_effect": "private-simulator-only-truth"},
    }
    evidence.seal_owned_desktop_loop(source, summary)
    manager = Workbench(tmp_path / "workspace")
    loops = []

    def factory(output):
        loop = ControlledLoop(output, source)
        loops.append(loop)
        return loop

    desktop = OwnedDesktopWorkbench(manager, loop_factory=factory)
    feedback = OwnedDesktopFeedbackWorkbench(manager, desktop)
    try:
        yield manager, desktop, feedback, loops
    finally:
        for loop in loops:
            loop.query_error = False
            loop.quiescent.set()
            loop.release.set()
            loop.close_release.set()
        feedback.close(wait=True)
        desktop.close()
        manager.close()


def _prepare(host):
    _, desktop, feedback, loops = host
    identity, loop = finish(desktop, loops)
    inventory = feedback.prepare(identity, expected_run_id=loop.run_id, confirmed=True)
    return identity, inventory


def _png(inventory, sequence=0):
    return next(
        row
        for row in inventory["sources"]
        if row["kind"] == "png" and row["frame_sequence"] == sequence
    )


def _selection(row):
    return {"source_id": row["source_id"], "expected_sha256": row["sha256"]}


def _preview(feedback, identity, inventory, selections=None):
    if selections is None:
        selections = [_selection(_png(inventory))]
    return feedback.preview(
        identity,
        selections,
        expected_projection_sha256=inventory["owned_desktop"]["projection_sha256"],
    )


def _export(feedback, identity, preview):
    return feedback.export(
        identity,
        preview_id=preview["preview_id"],
        expected_preview_sha256=preview["preview_sha256"],
        confirmed=True,
    )


def _projection_source(feedback, identity, row):
    # Locate the actual stored source by its original byte identity, without
    # assuming a producer frame path is also a feedback source path.
    matches = [
        path
        for path in (feedback.root / "sessions" / identity / "sources").iterdir()
        if path.is_file() and _sha(path.read_bytes()) == row["sha256"]
    ]
    assert len(matches) == 1
    return matches[0]


def _no_active_calls(monkeypatch):
    from maple_vision.desktop_window import NativeWindowsBackend
    from maple_vision.owned_desktop_loop import OwnedDesktopLoop
    from maple_vision.scene import SceneRenderer
    from maple_vision.simulation import Simulator
    from maple_vision.state_estimation import TemporalStateEstimator
    from maple_vision.task_runtime import TaskRuntime
    from maple_vision.vision import PixelPerception

    def forbidden(*_args, **_kwargs):
        raise AssertionError("saved feedback invoked an active producer")

    for owner, name in (
        (OwnedDesktopLoop, "__init__"),
        (NativeWindowsBackend, "__init__"),
        (Simulator, "__init__"),
        (Simulator, "step"),
        (Simulator, "restore"),
        (SceneRenderer, "render"),
        (PixelPerception, "observe"),
        (TemporalStateEstimator, "update"),
        (TaskRuntime, "decide"),
        (subprocess, "Popen"),
        (evidence, "seal_owned_desktop_loop"),
    ):
        monkeypatch.setattr(owner, name, forbidden)


def test_actual_seal_pixels_and_unknown_survive_passive_feedback_without_private_data(
    feedback_host, monkeypatch
):
    _, desktop, feedback, loops = feedback_host
    identity, loop = finish(desktop, loops)
    original = desktop.root / identity / "evidence"
    before = _snapshot(original)
    _no_active_calls(monkeypatch)
    inventory = feedback.prepare(identity, expected_run_id=loop.run_id, confirmed=True)
    metadata = inventory["owned_desktop"]
    assert inventory["id"] == metadata["id"] == identity
    assert metadata["run_id"] == loop.run_id
    assert metadata["manifest_sha256"] == _sha(before["manifest.json"])
    assert metadata["counts"] == {
        "move": 1,
        "cast": 1,
        "frames": 4,
        "unconfirmed": 0,
        "capture_attempts": 4,
    }
    assert metadata["cast_effect_statuses"] == ["UNKNOWN"]
    assert inventory["default_selections"] == []
    assert inventory["limits"]["selected_sources"] == 16
    assert feedback_bundle.MAX_SELECTED == 32
    assert len(inventory["sources"]) == 5
    assert sorted(
        row["frame_sequence"] for row in inventory["sources"] if row["kind"] == "png"
    ) == [0, 1, 2, 3]

    for row in inventory["sources"]:
        if row["kind"] != "png":
            continue
        sequence = row["frame_sequence"]
        source = before[f"frames/{sequence:06d}.png"]
        assert row["sha256"] == _sha(source) and row["bytes"] == len(source)
        for name in ("capture_started_ns", "captured_monotonic_ns"):
            assert type(row[name]) is str and row[name].isdecimal()
        raw, media = feedback.read_source(identity, row["source_id"], row["sha256"])
        assert media == "image/png"
        with Image.open(io.BytesIO(source)) as expected, Image.open(io.BytesIO(raw)) as actual:
            assert actual.size == expected.size == (320, 192)
            assert actual.convert("RGB").tobytes() == expected.convert("RGB").tobytes()

    review = next(row for row in inventory["sources"] if row["kind"] == "json")
    detail = feedback.source_detail(identity, review["source_id"], review["sha256"])
    unknown = next(
        row for row in detail["fields"] if row.get("value") == "UNKNOWN" and row["selectable"]
    )
    selection = {
        **_selection(review),
        "json_fields": [{"line": unknown["line"], "pointer": unknown["pointer"]}],
    }
    preview = _preview(feedback, identity, inventory, [_selection(_png(inventory, 3)), selection])
    context = preview["context"]
    assert context["context_scope"] == "owned_desktop_feedback_only"
    assert context["owned_desktop"]["cast_effect_statuses"] == ["UNKNOWN"]
    assert context["owned_desktop"]["omitted_frame_sequences"] == [0, 1, 2]
    assert context["owned_desktop"]["review_selected"] is True
    assert context["is_execution_attempt"] is False
    assert type(context["attempt_denominator_contribution"]) is int
    assert context["attempt_denominator_contribution"] == 0
    assert context["real_client_result"] is context["ready_for_user_acceptance"] is False
    assert {row["source_id"] for row in context["owned_desktop"]["selected_assets"]} == {
        row["source_id"] for row in preview["files"]
    }
    exported = _export(feedback, identity, preview)
    raw, media = feedback.read_export(identity, exported["export_id"])
    assert media == "application/zip" and _sha(raw) == exported["sha256"]
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        assert set(bundle.namelist()) == {
            "manifest.json",
            *(row["archive_path"] for row in preview["files"]),
        }
        documents = b"\n".join(
            bundle.read(name) for name in bundle.namelist() if name.endswith(".json")
        )
        assert b"UNKNOWN" in documents
        for forbidden in (
            _PRIVATE,
            _NONCE,
            "private-simulator-only-truth",
            str(original),
            '"oracle"',
            '"runtime_snapshot"',
        ):
            assert forbidden.encode() not in documents
    assert _snapshot(original) == before
    assert len(loops) == len(desktop.catalog()["sessions"]) == 1
    assert feedback.prepare(identity, expected_run_id=loop.run_id, confirmed=True) == inventory


@pytest.mark.parametrize("confirmed", [False, 1, "true", None])
def test_prepare_requires_typed_confirmation_and_actual_run_binding(feedback_host, confirmed):
    _, desktop, feedback, loops = feedback_host
    identity, loop = finish(desktop, loops)
    with pytest.raises(ValueError):
        feedback.prepare(identity, expected_run_id=loop.run_id, confirmed=confirmed)
    with pytest.raises(ValueError):
        feedback.prepare(identity, expected_run_id="f" * 32, confirmed=True)
    assert not (feedback.root / "sessions" / identity).exists()
    assert len(loops) == 1


def test_get_does_not_implicitly_prepare_an_unselected_saved_session(feedback_host):
    _, desktop, feedback, loops = feedback_host
    identity, _ = finish(desktop, loops)
    with pytest.raises((KeyError, ValueError)):
        feedback.get(identity)
    assert not (feedback.root / "sessions" / identity).exists()
    assert feedback.busy_jobs() == []
    assert len(loops) == 1


def test_files_saved_before_actual_worker_return_do_not_open_feedback(feedback_host, monkeypatch):
    _, desktop, feedback, loops = feedback_host
    written, release = threading.Event(), threading.Event()
    create = desktop._create

    def hold_after_saved_result(path, value):
        raw = create(path, value)
        if path.name == "result.json":
            written.set()
            assert release.wait(8), "test must release the finalizing worker"
        return raw

    monkeypatch.setattr(desktop, "_create", hold_after_saved_result)
    identity = desktop.start()["id"]
    loop = loops[-1]
    assert loop.entered.wait(3)
    loop.release.set()
    try:
        assert written.wait(5)
        assert (desktop.root / identity / "evidence/manifest.json").is_file()
        assert not desktop._jobs[identity].future.done()
        with pytest.raises(ValueError):
            feedback.prepare(identity, expected_run_id=loop.run_id, confirmed=True)
        assert not (feedback.root / "sessions" / identity).exists()
    finally:
        release.set()
    desktop._jobs[identity].future.result(timeout=5)
    assert feedback.prepare(identity, expected_run_id=loop.run_id, confirmed=True)["id"] == identity


@pytest.mark.parametrize("member", ["summary.json", "oracle.json", "frames/000000.png"])
def test_original_loss_blocks_new_preview_but_completed_zip_remains_independent(
    feedback_host, member
):
    _, desktop, feedback, loops = feedback_host
    identity, inventory = _prepare(feedback_host)
    preview = _preview(feedback, identity, inventory)
    exported = _export(feedback, identity, preview)
    complete_zip = feedback.read_export(identity, exported["export_id"])
    source = desktop.root / identity / "evidence" / member
    source.unlink()
    with pytest.raises(ValueError):
        feedback.prepare(identity, expected_run_id=loops[-1].run_id, confirmed=True)
    with pytest.raises(ValueError):
        _preview(feedback, identity, inventory)
    with pytest.raises(ValueError):
        feedback.get_preview(identity, preview["preview_id"])
    assert feedback.read_export(identity, exported["export_id"]) == complete_zip
    assert not source.exists()


def test_copied_source_cannot_be_reapproved_with_a_new_hash_or_rebuilt(feedback_host):
    _, _, feedback, loops = feedback_host
    identity, inventory = _prepare(feedback_host)
    row = _png(inventory)
    path = _projection_source(feedback, identity, row)
    replacement = b"not the manifest-bound PNG"
    path.write_bytes(replacement)
    with pytest.raises(ValueError):
        feedback.read_source(identity, row["source_id"], _sha(replacement))
    with pytest.raises(ValueError):
        feedback.prepare(identity, expected_run_id=loops[-1].run_id, confirmed=True)
    assert path.read_bytes() == replacement


@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_feedback_projection_cannot_redirect_or_share_a_saved_source(
    feedback_host, tmp_path, link_kind
):
    _, _, feedback, _ = feedback_host
    identity, inventory = _prepare(feedback_host)
    row = _png(inventory)
    path = _projection_source(feedback, identity, row)
    external = tmp_path / "external-feedback-source.png"
    original = path.read_bytes()
    try:
        if link_kind == "hardlink":
            os.link(path, external)
        else:
            external.write_bytes(original)
            path.unlink()
            path.symlink_to(external)
    except OSError:
        pytest.skip("the host does not permit this link kind")
    with pytest.raises(ValueError):
        feedback.read_source(identity, row["source_id"], row["sha256"])
    with pytest.raises(ValueError):
        _preview(feedback, identity, inventory)
    assert external.read_bytes() == original


def test_cross_session_sources_and_completed_exports_keep_their_original_binding(feedback_host):
    _, _, feedback, _ = feedback_host
    first_id, first = _prepare(feedback_host)
    second_id, second = _prepare(feedback_host)
    assert first_id != second_id
    assert not {row["source_id"] for row in first["sources"]} & {
        row["source_id"] for row in second["sources"]
    }
    with pytest.raises((KeyError, ValueError)):
        _preview(feedback, second_id, second, [_selection(_png(first))])
    with pytest.raises(ValueError):
        feedback.preview(
            second_id,
            [_selection(_png(second))],
            expected_projection_sha256=first["owned_desktop"]["projection_sha256"],
        )
    preview = _preview(feedback, first_id, first)
    exported = _export(feedback, first_id, preview)
    with pytest.raises((KeyError, ValueError)):
        feedback.get_preview(second_id, preview["preview_id"])
    with pytest.raises((KeyError, ValueError)):
        feedback.read_export(second_id, exported["export_id"])
    source = feedback.root / "sessions" / first_id / "feedback/exports"
    destination = feedback.root / "sessions" / second_id / "feedback/exports"
    shutil.copytree(source, destination)
    with pytest.raises((KeyError, ValueError)):
        feedback.read_export(second_id, exported["export_id"])


@pytest.mark.parametrize(
    "mutation", ["run", "seal", "effect", "boolean", "private", "missing_frame"]
)
def test_self_consistent_preview_rewrite_cannot_forge_source_context(feedback_host, mutation):
    _, _, feedback, _ = feedback_host
    identity, inventory = _prepare(feedback_host)
    preview = _preview(feedback, identity, inventory)
    root = feedback.root / "sessions" / identity / "feedback/previews" / preview["preview_id"]
    manifest = json.loads((root / "manifest.json").read_bytes())
    context = manifest["context"]
    if mutation == "run":
        context["owned_desktop"]["run_id"] = "e" * 32
    elif mutation == "seal":
        context["owned_desktop"]["manifest_sha256"] = "e" * 64
    elif mutation == "effect":
        context["owned_desktop"]["cast_effect_statuses"] = ["SUCCESS"]
    elif mutation == "boolean":
        context["is_execution_attempt"] = 0
    elif mutation == "private":
        context["owned_desktop"]["oracle"] = {"nonce": _NONCE, "path": _PRIVATE}
    else:
        context["owned_desktop"]["selected_assets"][0]["frame_sequence"] = 3
    rewritten = _encoded(manifest)
    (root / "manifest.json").write_bytes(rewritten)
    receipt = json.loads((root / "receipt.json").read_bytes())
    receipt["preview_sha256"] = _sha(rewritten)
    (root / "receipt.json").write_bytes(_encoded(receipt))
    with pytest.raises(ValueError):
        feedback.get_preview(identity, preview["preview_id"])
    with pytest.raises(ValueError):
        feedback.export(
            identity,
            preview_id=preview["preview_id"],
            expected_preview_sha256=_sha(rewritten),
            confirmed=True,
        )
    assert (root / "manifest.json").read_bytes() == rewritten


def test_capture_cannot_mix_post_verification_replacement_bytes_into_feedback(
    feedback_host, monkeypatch
):
    _, desktop, feedback, loops = feedback_host
    identity, loop = finish(desktop, loops)
    source = desktop.root / identity / "evidence"
    before = _snapshot(source)
    original_validate = evidence._validate
    replaced = False

    def replace_after_verified_snapshot(files):
        nonlocal replaced
        result = original_validate(files)
        if not replaced:
            replaced = True
            (source / "frames/000000.png").write_bytes(before["frames/000003.png"])
            summary = json.loads(before["summary.json"])
            summary["move_count"] = 999
            (source / "summary.json").write_bytes(_encoded(summary))
        return result

    monkeypatch.setattr(evidence, "_validate", replace_after_verified_snapshot)
    try:
        inventory = feedback.prepare(identity, expected_run_id=loop.run_id, confirmed=True)
    except ValueError:
        assert replaced
    else:
        assert replaced
        assert inventory["owned_desktop"]["counts"]["move"] == 1
        assert _png(inventory)["sha256"] == _sha(before["frames/000000.png"])
        assert (
            _projection_source(feedback, identity, _png(inventory)).read_bytes()
            == before["frames/000000.png"]
        )
    assert (source / "frames/000000.png").read_bytes() == before["frames/000003.png"]
    assert json.loads((source / "summary.json").read_bytes())["move_count"] == 999


def test_blocked_feedback_capture_does_not_hold_live_stop_and_close_tracks_real_work(
    feedback_host, monkeypatch
):
    _, desktop, feedback, loops = feedback_host
    historical_id, historical = finish(desktop, loops)
    current_id = desktop.start()["id"]
    current = loops[-1]
    assert current.entered.wait(3)
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
    capture = desktop.capture_feedback
    replies, errors = {}, []

    def blocked_capture(identity):
        if identity == historical_id:
            entered.set()
            assert release.wait(8), "test must release historical feedback capture"
        return capture(identity)

    def prepare():
        try:
            replies["prepare"] = feedback.prepare(
                historical_id, expected_run_id=historical.run_id, confirmed=True
            )
        except Exception as error:
            errors.append(error)

    def stop():
        try:
            replies["stop"] = desktop.stop(current_id)
        except Exception as error:
            errors.append(error)
        finally:
            stopped.set()

    monkeypatch.setattr(desktop, "capture_feedback", blocked_capture)
    reader = threading.Thread(target=prepare)
    stopper = threading.Thread(target=stop)
    reader.start()
    try:
        assert entered.wait(3)
        assert feedback.busy_jobs() == [{"id": "owned-desktop-feedback", "state": "running"}]
        assert feedback.close(wait=False) == {"closed": False, "job_running": True}
        with pytest.raises(ValueError):
            feedback.prepare(historical_id, expected_run_id=historical.run_id, confirmed=True)
        stopper.start()
        assert stopped.wait(2), "feedback capture blocked the live control lock"
        assert reader.is_alive() and not release.is_set()
        assert replies["stop"]["stop_requested"] is True
        assert replies["stop"]["terminal"] is False
        assert current.stop_reasons == ["manual_takeover"]
        assert feedback.busy_jobs() == [{"id": "owned-desktop-feedback", "state": "running"}]
    finally:
        release.set()
        current.release.set()
        reader.join(8)
        if stopper.ident is not None:
            stopper.join(8)
    assert not reader.is_alive() and not stopper.is_alive()
    assert not errors
    assert feedback.close(wait=True) == {"closed": True, "job_running": False}
    assert feedback.busy_jobs() == []
    assert replies["prepare"]["id"] == historical_id


def test_concurrent_prepare_publishes_one_source_bound_projection(feedback_host):
    _, desktop, feedback, loops = feedback_host
    identity, loop = finish(desktop, loops)
    barrier = threading.Barrier(3)

    def prepare():
        barrier.wait(timeout=5)
        return feedback.prepare(identity, expected_run_id=loop.run_id, confirmed=True)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.submit(prepare), executor.submit(prepare)
        barrier.wait(timeout=5)
        one, two = first.result(timeout=8), second.result(timeout=8)
    assert one == two == feedback.get(identity)
    assert one["default_selections"] == []
    assert len(list((feedback.root / "sessions").iterdir())) == 1
    assert len(list((feedback.root / "sessions" / identity / "sources").iterdir())) == 5
    assert feedback.busy_jobs() == []
    one["owned_desktop"]["cast_effect_statuses"][0] = "SUCCESS"
    one["owned_desktop"]["counts"]["move"] = True
    assert feedback.get(identity) == two


def test_sixteen_source_limit_is_specific_to_new_mode_and_uses_distinct_saved_frames(feedback_host):
    _, desktop, feedback, loops = feedback_host
    # Obtain the controlled factory's existing specimen without constructing
    # any real loop, then extend only the authored saved-frame denominator.
    identity, first_loop = finish(desktop, loops)
    assert identity
    source = first_loop.source
    summary = json.loads((source / "summary.json").read_bytes())
    template = copy.deepcopy(summary["frames"][-1])
    png = (source / template["path"]).read_bytes()
    for sequence in range(4, 17):
        row = {
            **template,
            "sequence": sequence,
            "path": f"frames/{sequence:06d}.png",
            "capture_started_ns": 1_010_000_000 + sequence * 50_000_000,
            "captured_monotonic_ns": 1_015_000_000 + sequence * 50_000_000,
        }
        summary["frames"].append(row)
        (source / row["path"]).write_bytes(png)
    summary["capture_count"] = summary["capture_attempt_count"] = 17
    (source / "summary.json").unlink()
    (source / "manifest.json").unlink()
    write_lines(source / "trace.jsonl", summary["steps"])
    evidence.seal_owned_desktop_loop(source, summary)
    selected_id, inventory = _prepare(feedback_host)
    pngs = sorted(
        (row for row in inventory["sources"] if row["kind"] == "png"),
        key=lambda row: row["frame_sequence"],
    )
    assert len(pngs) == 17 and len({row["source_id"] for row in pngs}) == 17
    with pytest.raises(ValueError):
        _preview(feedback, selected_id, inventory, [_selection(row) for row in pngs])
    preview = _preview(feedback, selected_id, inventory, [_selection(row) for row in pngs[:16]])
    assert len(preview["files"]) == 16
    assert preview["context"]["owned_desktop"]["omitted_frame_sequences"] == [16]
    assert feedback_bundle.MAX_SELECTED == 32


def test_unregistered_source_residue_counts_toward_actual_shared_inventory_capacity(feedback_host):
    _, desktop, feedback, loops = feedback_host
    first_id, first = _prepare(feedback_host)
    second_id, second_loop = finish(desktop, loops)
    orphan = feedback.root / "sessions" / ("c" * 32) / "sources"
    orphan.mkdir(parents=True)
    # Existing five + 119 actual interrupted-write files fit 128; admitting
    # the next five does not. No fabricated session receipt claims this usage.
    for number in range(119):
        (orphan / f"retained-{number:03d}.json").write_bytes(b"{}\n")
    retained = _snapshot(orphan)
    with pytest.raises(ValueError):
        feedback.prepare(second_id, expected_run_id=second_loop.run_id, confirmed=True)
    assert _snapshot(orphan) == retained
    assert feedback.get(first_id) == first
    assert feedback.prepare(first_id, expected_run_id=loops[0].run_id, confirmed=True) == first


def test_actual_non_source_residue_blocks_new_storage_without_invalidating_saved_projection(
    feedback_host, monkeypatch
):
    _, desktop, feedback, loops = feedback_host
    first_id, first = _prepare(feedback_host)
    second_id, second_loop = finish(desktop, loops)
    observed_bytes = sum(path.stat().st_size for path in feedback.root.rglob("*") if path.is_file())
    margin = 512 * 1024
    monkeypatch.setattr(feedback_module, "MAX_STORAGE_BYTES", observed_bytes + margin)
    interrupted = feedback.root / "interrupted-write" / "retained-partial.bin"
    interrupted.parent.mkdir()
    interrupted.write_bytes(b"x" * (margin + 1))
    before = interrupted.read_bytes()
    with pytest.raises(ValueError):
        feedback.prepare(second_id, expected_run_id=second_loop.run_id, confirmed=True)
    assert interrupted.read_bytes() == before
    assert feedback.get(first_id) == first
    assert feedback.prepare(first_id, expected_run_id=loops[0].run_id, confirmed=True) == first


def test_direct_workbench_close_keeps_lease_until_admitted_feedback_actually_returns(
    feedback_host, monkeypatch
):
    manager, desktop, feedback, loops = feedback_host
    identity, loop = finish(desktop, loops)
    entered, release = threading.Event(), threading.Event()
    close_started, close_returned = threading.Event(), threading.Event()
    capture = desktop.capture_feedback
    errors, replies = [], {}

    def blocked_capture(requested):
        entered.set()
        assert release.wait(8), "test must release its admitted feedback operation"
        return capture(requested)

    def prepare():
        try:
            replies["prepare"] = feedback.prepare(
                identity, expected_run_id=loop.run_id, confirmed=True
            )
        except Exception as error:
            errors.append(error)

    def close_workbench():
        close_started.set()
        try:
            manager.close()
        except Exception as error:
            errors.append(error)
        finally:
            close_returned.set()

    monkeypatch.setattr(desktop, "capture_feedback", blocked_capture)
    worker = threading.Thread(target=prepare)
    closer = threading.Thread(target=close_workbench)
    worker.start()
    try:
        assert entered.wait(3)
        assert feedback.busy_jobs() == [{"id": "owned-desktop-feedback", "state": "running"}]
        assert owner_probe(manager) == "blocked"
        closer.start()
        assert close_started.wait(3)
        returned_while_pending = close_returned.wait(0.5)
        lease_while_pending = owner_probe(manager)
        assert not release.is_set() and worker.is_alive()
        assert not returned_while_pending and lease_while_pending == "blocked", (
            "direct Workbench.close returned or released its actual SQLite lease "
            f"while admitted feedback remained blocked: returned={returned_while_pending}, "
            f"lease={lease_while_pending}"
        )
    finally:
        release.set()
        worker.join(8)
        if closer.ident is not None:
            closer.join(8)
    assert not worker.is_alive() and not closer.is_alive()
    assert not errors
    assert close_returned.is_set() and feedback.busy_jobs() == []
    assert replies["prepare"]["id"] == identity
    assert owner_probe(manager) == "acquired"
