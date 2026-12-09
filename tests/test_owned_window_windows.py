"""Exercise the actual toolkit on the Windows job and retain its first-use replay."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from maple_vision.owned_evidence import verify_owned_window_evidence


def _native_workbench_preview(http, selected, window, output, receipt):
    """Exercise the production preview endpoint; only the test owns/focuses Tk."""
    import hashlib
    import io

    from PIL import Image

    response = http.post(
        "/api/desktop-observation/previews",
        json={"selection_token": selected["selection_token"]},
    )
    receipt["accepted"] = response.json()
    assert response.status_code == 202, response.text
    identity = response.json()["id"]
    base = "/api/desktop-observation/previews/" + identity
    receipt["owned_window_focus"] = window.focus()
    observed = receipt["observed"] = []
    previous = None
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        response = http.get(base)
        assert response.status_code == 200, response.text
        detail = response.json()
        state = (detail["state"], detail["terminal"], detail["busy"], detail["error_code"])
        if state != previous:
            observed.append(detail)
            previous = state
        if detail["terminal"] and not detail["busy"]:
            assert detail["state"] == "ready", detail
            break
        time.sleep(0.02)
    else:
        pytest.fail("actual selected-window preview did not finish")
    assert detail["window_sha256"] == selected["window_sha256"]
    assert detail["window"] == selected["identity"]
    assert detail["confirmation_token"] is not None and detail["expires_in_ms"] > 0
    assert detail["input_enabled"] is False
    assert detail["owner_identity"] == "unconfirmed"
    assert detail["recognition_enabled"] is False and detail["model_calls"] == 0
    response = http.get(base + "/image.png")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("image/png")
    raw = response.content
    assert len(raw) == detail["image"]["bytes"]
    assert hashlib.sha256(raw).hexdigest() == detail["image"]["png_sha256"]
    with Image.open(io.BytesIO(raw)) as opened:
        rgb = opened.convert("RGB")
    assert list(rgb.size) == [detail["image"]["width"], detail["image"]["height"]]
    assert hashlib.sha256(rgb.tobytes()).hexdigest() == detail["image"]["rgb_sha256"]
    output.mkdir(parents=True)
    (output / "selection-preview.png").write_bytes(raw)
    receipt["ready"] = detail
    receipt["png_sha256"] = hashlib.sha256(raw).hexdigest()
    return detail, raw


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows desktop acceptance")
@pytest.mark.parametrize("stop_reason", ["frame_limit", "manual_stop", "focus_lost"])
def test_native_workbench_readonly_observation_lifecycle(tmp_path, stop_reason):
    import hashlib
    import importlib.util

    from fastapi.testclient import TestClient

    from maple_vision.desktop_observation_series import ObservationSeriesConfig
    from maple_vision.desktop_observation_workbench import DesktopObservationWorkbench
    from maple_vision.workbench_api import create_app

    output = (
        Path("artifacts/windows-observation-workbench") / stop_reason
        if os.environ.get("GITHUB_ACTIONS")
        else tmp_path / stop_reason
    )
    output.mkdir(parents=True)
    title = f"Maple Vision Read-only Workbench {stop_reason} {os.getpid()}"
    helper = Path(__file__).resolve().parents[1] / "scripts" / "owned_observation_window.py"
    spec = importlib.util.spec_from_file_location("owned_observation_window", helper)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    window = module.OwnedObservationWindow(title, output / "owned-window")
    observed = []
    receipt = {
        "scope": "actual_windows_owned_window_workbench_readonly_capture",
        "passed": False,
        "stop_reason": stop_reason,
        "real_client_result": False,
        "ready_for_user_acceptance": False,
        "observed": observed,
    }
    try:
        receipt["owned_window_start"] = window.start()
        config = ObservationSeriesConfig(
            max_frames=6 if stop_reason == "frame_limit" else 12,
            max_duration_ms=8000,
            interval_ms=120,
        )
        service = DesktopObservationWorkbench(output / "observations", config=config)
        api = create_app(output / "workspace", desktop_observation_service=service)
        with TestClient(api, base_url="http://localhost") as http:
            empty = http.get("/api/desktop-observation").json()
            assert empty["available"] is True and empty["sessions"] == []
            candidates = http.post("/api/desktop-observation/windows", json={})
            assert candidates.status_code == 200, candidates.text
            selected = next(
                item for item in candidates.json()["windows"] if item["identity"]["title"] == title
            )
            assert selected["identity"]["process_id"] == receipt["owned_window_start"]["pid"]
            receipt["preview"] = {}
            preview, preview_png = _native_workbench_preview(
                http, selected, window, output / "preview", receipt["preview"]
            )
            start_command = {
                "preview_id": preview["id"],
                "confirmation_token": preview["confirmation_token"],
                "confirmed": True,
            }
            started = http.post(
                "/api/desktop-observation/start",
                json=start_command,
            )
            assert started.status_code == 202, started.text
            identity = started.json()["id"]
            base = "/api/desktop-observation/sessions/" + identity
            assert (
                http.post(
                    "/api/desktop-observation/start",
                    json=start_command,
                ).status_code
                == 409
            )
            # Only this test driver focuses its own fixture. Production observation
            # does not change foreground windows or send keyboard/mouse input.
            receipt["owned_window_focus"] = window.focus()
            action_requested = False
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                current = http.get(base).json()
                if not observed or observed[-1] != current:
                    observed.append(current)
                if current["terminal"]:
                    break
                if current["completed_frames"] >= 2 and not action_requested:
                    if stop_reason == "manual_stop":
                        stopped = http.post(base + "/stop", json={})
                        assert stopped.status_code == 202, stopped.text
                        receipt["stop_response"] = stopped.json()
                        action_requested = True
                    elif stop_reason == "focus_lost":
                        receipt["owned_window_handoff"] = window.lose_focus()
                        action_requested = True
                time.sleep(0.02)
            else:
                pytest.fail("actual read-only workbench job did not reach a terminal state")
            assert current["terminal_reason"] == stop_reason, current
            assert current["verified"] is True and current["viewer_member"] == "index.html"
            assert current["mode"] == "raw-window" and current["model_calls"] == 0
            assert current["input_enabled"] is False and current["owner_identity"] == "unconfirmed"
            count = current["completed_frames"]
            assert count == 6 if stop_reason == "frame_limit" else 2 <= count < 12
            viewer = http.get(base + "/files/index.html")
            assert viewer.status_code == 200, viewer.text
            assert "script-src 'unsafe-inline'" in viewer.headers["content-security-policy"]
            assert viewer.headers["x-content-type-options"] == "nosniff"
            report = http.get(base + "/files/series.json")
            assert report.status_code == 200, report.text
            series = report.json()
            assert series["terminal"]["completed_frames"] == count
            assert series["terminal"]["reason"] == stop_reason
            assert series["real_client_result"] is False
            assert not any(
                event["kind"] in {"dispatch_authorized", "key_down_recorded", "resumed"}
                for event in series["events"]
            )
            frame_hashes = []
            for index in range(count):
                member = f"frames/{index:06d}/capture.png"
                image = http.get(base + "/files/" + member)
                assert image.status_code == 200
                digest = hashlib.sha256(image.content).hexdigest()
                assert digest == series["files"][member]["sha256"]
                frame_hashes.append(digest)
            assert len(set(frame_hashes)) > 1
            assert http.get(base + "/files/owner.sqlite").status_code == 404
            saved_preview = http.get(base + "/preview")
            assert saved_preview.status_code == 200, saved_preview.text
            assert saved_preview.json()["preview_id"] == preview["id"]
            assert saved_preview.json()["window_sha256"] == selected["window_sha256"]
            assert http.get(base + "/files/preview.png").content == preview_png
            before = report.content
            assert http.get(base).json() == current
            assert http.get(base + "/files/series.json").content == before
            receipt.update(
                passed=True,
                id=identity,
                final=current,
                capture_sha256=frame_hashes,
                saved_series_sha256=hashlib.sha256(before).hexdigest(),
                http_viewer_sha256=hashlib.sha256(viewer.content).hexdigest(),
                repeated_reads_unchanged=True,
                saved_preview_confirmation=saved_preview.json(),
            )
    finally:
        receipt["owned_window_close"] = window.close()
        if not (
            receipt["owned_window_close"]["normal_exit"] is True
            and receipt["owned_window_close"]["returncode"] == 0
            and receipt["owned_window_close"]["forced_termination"] is False
            and receipt["owned_window_close"]["helper_unchanged"] is True
        ):
            receipt["passed"] = False
        (output / "native-workbench-report.json").write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    assert receipt["passed"] is True, receipt


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows desktop acceptance")
def test_native_preview_distinguishes_same_title_windows_and_preserves_confirmation(
    tmp_path, monkeypatch
):
    import hashlib
    import importlib.util
    import io

    from fastapi.testclient import TestClient
    from PIL import Image

    from maple_vision.desktop_observation_series import ObservationSeriesConfig
    from maple_vision.desktop_observation_workbench import DesktopObservationWorkbench
    from maple_vision.desktop_window import DesktopWindowSession, NativeWindowsBackend
    from maple_vision.workbench_api import create_app

    output = (
        Path("artifacts/windows-observation-workbench") / "same-title-preview"
        if os.environ.get("GITHUB_ACTIONS")
        else tmp_path / "same-title-preview"
    )
    output.mkdir(parents=True)
    helper = Path(__file__).resolve().parents[1] / "scripts" / "owned_observation_window.py"
    spec = importlib.util.spec_from_file_location("owned_preview_window", helper)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    title = f"Maple Vision same-title selection {os.getpid()}"
    windows = {
        palette: module.OwnedObservationWindow(title, output / palette, palette=palette)
        for palette in ("blue", "amber")
    }
    report = {
        "scope": "actual_windows_same_title_preview_and_explicit_confirmation",
        "passed": False,
        "real_client_result": False,
        "ready_for_user_acceptance": False,
        "fixtures": {},
        "previews": {},
        "closed": {},
    }

    class CountedBackend(NativeWindowsBackend):
        def __init__(self):
            super().__init__()
            self.captures = 0

        def capture(self, identity):
            self.captures += 1
            return super().capture(identity)

    def reject_dispatch(*_args, **_kwargs):
        raise AssertionError("read-only preview or observation authorized input")

    monkeypatch.setattr(DesktopWindowSession, "authorize_dispatch", reject_dispatch)
    service = None
    try:
        for palette, window in windows.items():
            report["fixtures"][palette] = window.start()
        backend = CountedBackend()
        workspace = output / "workspace"
        service = DesktopObservationWorkbench(
            workspace,
            backend_factory=lambda: backend,
            config=ObservationSeriesConfig(max_frames=3, max_duration_ms=3000, interval_ms=120),
        )
        with TestClient(
            create_app(workspace, desktop_observation_service=service),
            base_url="http://localhost",
        ) as http:
            previews = {}
            images = {}
            for palette, window in windows.items():
                rows = http.post("/api/desktop-observation/windows", json={}).json()["windows"]
                twins = [item for item in rows if item["identity"]["title"] == title]
                assert len(twins) == 2
                assert len({item["identity"]["process_id"] for item in twins}) == 2
                assert len({item["window_sha256"] for item in twins}) == 2
                selected = next(
                    item
                    for item in twins
                    if item["identity"]["process_id"] == report["fixtures"][palette]["pid"]
                )
                filetime = selected["identity"]["process_started_100ns"]
                assert isinstance(filetime, str) and filetime == str(int(filetime))
                assert int(filetime) > 2**53
                direct = http.post(
                    "/api/desktop-observation/start",
                    json={"selection_token": selected["selection_token"]},
                )
                assert direct.status_code == 422
                assert backend.captures == len(previews)
                receipt = report["previews"][palette] = {"selected": selected}
                preview, raw = _native_workbench_preview(
                    http, selected, window, output / (palette + "-preview"), receipt
                )
                previews[palette], images[palette] = preview, raw
                with Image.open(io.BytesIO(raw)) as opened:
                    expected = (30, 57, 76) if palette == "blue" else (116, 64, 30)
                    assert opened.convert("RGB").getpixel((5, 5)) == expected
                assert http.get("/api/desktop-observation").json()["sessions"] == []
                for _ in range(2):
                    assert (
                        http.get(
                            "/api/desktop-observation/previews/" + preview["id"] + "/image.png"
                        ).content
                        == raw
                    )
                assert backend.captures == len(previews)
                if palette == "blue":
                    cancelled = http.post(
                        "/api/desktop-observation/previews/" + preview["id"] + "/cancel",
                        json={},
                    )
                    assert cancelled.status_code == 202, cancelled.text
                    receipt["cancelled"] = cancelled.json()

            assert images["blue"] != images["amber"]
            wrong = http.post(
                "/api/desktop-observation/start",
                json={
                    "preview_id": previews["amber"]["id"],
                    "confirmation_token": previews["blue"]["confirmation_token"],
                    "confirmed": True,
                },
            )
            assert wrong.status_code == 409
            report["cross_window_confirmation_status"] = wrong.status_code
            # The production POST must allow a browser to be foreground while
            # the human confirms the image. Only the later delay requires focus.
            report["different_owned_window_at_confirmation"] = windows["blue"].focus()
            started = http.post(
                "/api/desktop-observation/start",
                json={
                    "preview_id": previews["amber"]["id"],
                    "confirmation_token": previews["amber"]["confirmation_token"],
                    "confirmed": True,
                },
            )
            assert started.status_code == 202, started.text
            report["start"] = started.json()
            identity = started.json()["id"]
            base = "/api/desktop-observation/sessions/" + identity
            report["owned_window_focus_after_confirmation"] = windows["amber"].focus()
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                current = http.get(base).json()
                if current["terminal"]:
                    break
                time.sleep(0.02)
            else:
                pytest.fail("confirmed actual window observation did not finish")
            assert current["verified"] is True and current["terminal_reason"] == "frame_limit"
            assert current["completed_frames"] == 3 and backend.captures == 5
            saved = http.get(base + "/preview")
            assert saved.status_code == 200, saved.text
            metadata = saved.json()
            assert metadata["preview_id"] == previews["amber"]["id"]
            assert metadata["window_sha256"] == previews["amber"]["window_sha256"]
            assert metadata["window"] == previews["amber"]["window"]
            assert metadata["confirmed"] is True
            saved_image = http.get(base + "/files/preview.png")
            assert saved_image.status_code == 200, saved_image.text
            assert saved_image.content == images["amber"]
            report["final"] = current
            report["saved_confirmation"] = metadata
            report["saved_png_sha256"] = hashlib.sha256(saved_image.content).hexdigest()
            before = saved.content

        assert service.close()["closed"] is True
        report["captures_before_passive_reopen"] = backend.captures

        def no_native_backend():
            raise AssertionError("historical confirmed preview created a native backend")

        service = DesktopObservationWorkbench(workspace, backend_factory=no_native_backend)
        with TestClient(
            create_app(workspace, desktop_observation_service=service),
            base_url="http://localhost",
        ) as http:
            assert http.get(base + "/preview").content == before
            assert http.get(base + "/files/preview.png").content == images["amber"]
            assert http.get(base).json() == current
            assert http.get("/api/desktop-observation").json()["active_id"] is None
        report["passive_reopen_kept_exact_confirmed_preview"] = True
        report["passed"] = True
    finally:
        if service is not None:
            report["service_close"] = service.close()
            if report["service_close"]["closed"] is not True:
                report["passed"] = False
        for palette, window in windows.items():
            closed = report["closed"][palette] = window.close()
            if not (
                closed["normal_exit"] is True
                and closed["returncode"] == 0
                and closed["forced_termination"] is False
                and closed["helper_unchanged"] is True
            ):
                report["passed"] = False
        (output / "native-preview-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    assert report["passed"] is True, report


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows desktop acceptance")
def test_native_external_window_capture_focus_and_resume(tmp_path):
    import tkinter as tk

    from maple_vision.desktop_window import DesktopWindowSession, NativeWindowsBackend

    title = f"Maple Vision Capture Target {os.getpid()}"
    root = tk.Tk()
    handoff = None
    released: list[str] = []
    try:
        root.title(title)
        root.geometry("360x240+80+80")
        canvas = tk.Canvas(root, width=320, height=192, bg="#123456", highlightthickness=0)
        canvas.pack()
        canvas.create_rectangle(40, 50, 280, 140, fill="#e7b44b", outline="#ffffff")
        canvas.create_text(160, 96, text="PROJECT OWNED TARGET", fill="#102030")
        root.update_idletasks()
        root.deiconify()
        root.lift()
        root.focus_force()
        root.update()
        time.sleep(0.1)

        backend = NativeWindowsBackend()
        identity = next(item for item in backend.list_windows() if item.title == title)
        session = DesktopWindowSession(backend, release_key=released.append)
        session.select(identity.handle)
        receipt = session.confirm()
        frame = session.observe()
        assert frame.image.size == (
            identity.client_bounds[2] - identity.client_bounds[0],
            identity.client_bounds[3] - identity.client_bounds[1],
        )
        session.record_key_down("UP", frame)

        handoff = tk.Toplevel(root)
        handoff.title("Maple Vision Human Handoff")
        handoff.geometry("240x100+500+80")
        handoff.update_idletasks()
        handoff.lift()
        handoff.focus_force()
        handoff.update()
        time.sleep(0.1)
        with pytest.raises(ValueError, match="lost focus"):
            session.observe()
        assert session.state == "paused"
        assert released == ["UP"]

        root.lift()
        root.focus_force()
        root.update()
        time.sleep(0.1)
        resumed = session.resume()
        resumed_frame = session.observe()
        assert resumed_frame.sequence == 1

        output = (
            Path("artifacts/windows-capture-session")
            if os.environ.get("GITHUB_ACTIONS")
            else tmp_path / "windows-capture-session"
        )
        output.mkdir(parents=True, exist_ok=True)
        frame.image.save(output / "before-focus-loss.png")
        resumed_frame.image.save(output / "after-explicit-resume.png")
        (output / "evidence.json").write_text(
            json.dumps(
                {
                    "scope": "project_owned_external_window_capture",
                    "receipt": receipt,
                    "paused_reason": "focus_lost",
                    "released_keys": released,
                    "resume": resumed,
                    "frames": [frame.manifest(), resumed_frame.manifest()],
                    "limitations": [
                        "screen pixels from a visible project-owned Tk target",
                        "no official client and no external input dispatch",
                    ],
                },
                ensure_ascii=False,
                sort_keys=True,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        # This native integration report has two frames and a focus timeline; the
        # one-frame command bundle has its stricter media verifier in separate tests.
        assert frame.rgb_sha256 != ""
    finally:
        if handoff is not None:
            handoff.destroy()
        root.destroy()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows desktop acceptance")
def test_native_external_window_pixels_feed_player_visible_observation(tmp_path):
    import tkinter as tk

    from PIL import Image, ImageDraw, ImageTk

    from maple_vision.desktop_observation import (
        fixture_desktop_observation_session,
        onnx_desktop_observation_session,
        verify_desktop_observation_evidence,
        write_desktop_observation_evidence,
    )
    from maple_vision.desktop_window import DesktopWindowSession, NativeWindowsBackend
    from maple_vision.onnx_detector import OnnxDetector
    from maple_vision.scene import (
        BAR_BG,
        BAR_WIDTH,
        BAR_X,
        HP_COLOR,
        HP_Y,
        HUD_BG,
        MAP_MARKERS,
        MP_COLOR,
        MP_Y,
        PALETTE,
    )

    image = Image.new("RGB", (320, 192), "#1e394c")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 319, 24), fill=HUD_BG)
    draw.rectangle((BAR_X, HP_Y + 2, BAR_X + BAR_WIDTH - 1, HP_Y + 2), fill=BAR_BG)
    draw.rectangle((BAR_X, MP_Y + 2, BAR_X + BAR_WIDTH - 1, MP_Y + 2), fill=BAR_BG)
    draw.rectangle((BAR_X, HP_Y + 2, BAR_X + 79, HP_Y + 2), fill=HP_COLOR)
    draw.rectangle((BAR_X, MP_Y + 2, BAR_X + 69, MP_Y + 2), fill=MP_COLOR)
    draw.rectangle((300, 6, 311, 17), fill=MAP_MARKERS["meadow"])
    draw.rectangle((100, 90, 111, 113), fill=PALETTE["player"])
    draw.rectangle((170, 98, 185, 117), fill=PALETTE["monster"])

    title = f"Maple Vision Observation Target {os.getpid()}"
    root = tk.Tk()
    try:
        root.title(title)
        root.geometry("320x192+80+80")
        canvas = tk.Canvas(root, width=320, height=192, borderwidth=0, highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        photo = ImageTk.PhotoImage(image)
        canvas.create_image(0, 0, anchor="nw", image=photo)
        root.update_idletasks()
        root.deiconify()
        root.lift()
        root.focus_force()
        root.update()
        time.sleep(0.15)

        backend = NativeWindowsBackend()
        identity = next(item for item in backend.list_windows() if item.title == title)
        assert (
            identity.client_bounds[2] - identity.client_bounds[0],
            identity.client_bounds[3] - identity.client_bounds[1],
        ) == (320, 192)
        desktop = DesktopWindowSession(backend, release_key=lambda _: None)
        desktop.select(identity.handle)
        receipt = desktop.confirm()
        result = fixture_desktop_observation_session(desktop).observe()
        assert result.observation.map_id == "meadow"
        assert result.belief.actionable
        fixture_events = list(desktop.events)
        model_root = Path(__file__).resolve().parents[1] / "examples" / "lifecycle-model"
        detector = OnnxDetector(model_root / "model.onnx", model_root / "manifest.json")
        model_result = onnx_desktop_observation_session(desktop, detector).observe()
        assert {item.class_id for item in model_result.observation.detections} >= {
            "player",
            "monster",
        }
        assert not model_result.belief.actionable
        assert model_result.belief.reason == "fresh_detection_hypotheses"
        assert model_result.belief.field("player_bbox").status.value == "known"
        assert {track.class_id for track in model_result.belief.tracks} >= {
            "player",
            "monster",
        }
        assert model_result.belief.last_accepted_sequence is None
        desktop.close()

        output = (
            Path("artifacts/windows-observation-session")
            if os.environ.get("GITHUB_ACTIONS")
            else tmp_path / "windows-observation-session"
        )
        write_desktop_observation_evidence(output, result, receipt=receipt, events=fixture_events)
        verified = verify_desktop_observation_evidence(output)
        assert verified["status"] == "known"
        assert verified["actionable"] is True
        model_output = (
            Path("artifacts/windows-onnx-observation-session")
            if os.environ.get("GITHUB_ACTIONS")
            else tmp_path / "windows-onnx-observation-session"
        )
        write_desktop_observation_evidence(
            model_output, model_result, receipt=receipt, events=desktop.events
        )
        model_verified = verify_desktop_observation_evidence(model_output)
        assert model_verified["status"] == "unknown"
        assert model_verified["actionable"] is False
    finally:
        root.destroy()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows desktop acceptance")
@pytest.mark.parametrize("perception_mode", ["fixture", "onnx"])
@pytest.mark.parametrize("terminal_reason", ["frame_limit", "focus_lost"])
def test_native_continuous_readonly_observation_capture_and_focus_stop(
    tmp_path, perception_mode, terminal_reason
):
    """Actual owned-window pixels feed tracking; real foreground loss stops capture."""
    import tkinter as tk

    from PIL import Image, ImageDraw, ImageTk

    from maple_vision.desktop_observation_series import (
        ObservationSeriesConfig,
        capture_observation_series,
        readonly_series_session,
        verify_observation_series,
    )
    from maple_vision.desktop_window import DesktopWindowSession, NativeWindowsBackend
    from maple_vision.onnx_detector import OnnxDetector
    from maple_vision.scene import PALETTE

    detector = None
    if perception_mode == "onnx":
        model = Path(__file__).resolve().parents[1] / "examples" / "lifecycle-model"
        detector = OnnxDetector(model / "model.onnx", model / "manifest.json")
    title = f"Maple Vision Read Only Series {os.getpid()} {perception_mode} {terminal_reason}"
    root = tk.Tk()
    handoff = None
    desktop = None
    photo = None
    released: list[str] = []
    waits = 0
    try:
        root.title(title)
        root.geometry("320x192+80+80")
        canvas = tk.Canvas(root, width=320, height=192, borderwidth=0, highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        canvas_image = canvas.create_image(0, 0, anchor="nw")

        def paint(step):
            nonlocal photo
            pixels = Image.new("RGB", (320, 192), "#1e394c")
            draw = ImageDraw.Draw(pixels)
            draw.rectangle((50 + step * 2, 70, 61 + step * 2, 93), fill=PALETTE["player"])
            draw.rectangle((180 - step * 2, 70, 191 - step * 2, 93), fill=PALETTE["player"])
            draw.rectangle((240, 110, 255, 129), fill=PALETTE["monster"])
            photo = ImageTk.PhotoImage(pixels)
            canvas.itemconfigure(canvas_image, image=photo)
            root.update_idletasks()
            root.update()

        def wait(seconds):
            nonlocal waits, handoff
            waits += 1
            paint(waits)
            if terminal_reason == "focus_lost" and waits == 3:
                handoff = tk.Toplevel(root)
                handoff.title("Maple Vision Read Only Human Handoff")
                handoff.geometry("240x100+500+80")
                handoff.update_idletasks()
                handoff.lift()
                handoff.focus_force()
                handoff.update()
            time.sleep(seconds)
            root.update()

        paint(0)
        root.deiconify()
        root.lift()
        root.focus_force()
        root.update()
        time.sleep(0.15)
        backend = NativeWindowsBackend()
        identity = next(item for item in backend.list_windows() if item.title == title)
        assert (
            identity.client_bounds[2] - identity.client_bounds[0],
            identity.client_bounds[3] - identity.client_bounds[1],
        ) == (320, 192)
        desktop = DesktopWindowSession(backend, release_key=released.append)
        desktop.select(identity.handle)
        receipt = desktop.confirm()
        output = (
            Path("artifacts/windows-continuous-observation")
            if os.environ.get("GITHUB_ACTIONS")
            else tmp_path / "windows-continuous-observation"
        ) / f"{perception_mode}-{terminal_reason}"
        report = capture_observation_series(
            readonly_series_session(desktop, detector),
            output,
            receipt=receipt,
            config=ObservationSeriesConfig(max_frames=6, max_duration_ms=10_000, interval_ms=100),
            wait=wait,
        )
        expected_frames = 3 if terminal_reason == "focus_lost" else 6
        assert report["terminal"]["reason"] == terminal_reason
        assert report["terminal"]["completed_frames"] == expected_frames
        assert report["terminal"]["incomplete_frame"] is None
        assert desktop.state == "closed"
        assert released == []
        assert not any(
            "dispatch" in event["kind"] or "key_down" in event["kind"] for event in report["events"]
        )
        rows = [
            json.loads((output / "frames" / f"{index:06d}" / "observation.json").read_bytes())
            for index in range(expected_frames)
        ]
        assert [row["frame"]["sequence"] for row in rows] == list(range(expected_frames))
        assert len({row["frame"]["rgb_sha256"] for row in rows}) == expected_frames
        timestamps = [row["frame"]["captured_monotonic_ns"] for row in rows]
        assert all(later > earlier for earlier, later in zip(timestamps, timestamps[1:]))
        for row in rows:
            belief = row["belief"]
            assert belief["actionable"] is False
            assert belief["last_accepted_sequence"] is None
            assert belief["observation"]["map_id"] is None
            assert belief["observation"]["hp_ratio"] is None
            assert belief["observation"]["mp_ratio"] is None
            assert row["owner_identity"] == "unconfirmed"
            assert row["input_enabled"] is False
            assert any(track["class_id"] == "player" for track in belief["tracks"])
        if perception_mode == "fixture":
            players = [
                [track for track in row["belief"]["tracks"] if track["class_id"] == "player"]
                for row in rows
            ]
            assert all(len(frame_players) == 2 for frame_players in players)
            assert all(track["observed_this_frame"] for tracks in players for track in tracks)
            assert {track["track_id"] for track in players[0]} == {
                track["track_id"] for track in players[-1]
            }
            assert {tuple(track["bbox"]) for track in players[0]} != {
                tuple(track["bbox"]) for track in players[-1]
            }
        checked = verify_observation_series(output)
        assert checked["verified"] is True
        assert checked["completed_frames"] == expected_frames
        assert checked["terminal_reason"] == terminal_reason
        assert checked["model_calls"] == 0
        assert checked["input_enabled"] is False
        assert (output / "index.html").is_file()
    finally:
        if desktop is not None:
            desktop.close()
        if handoff is not None:
            handoff.destroy()
        root.destroy()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows desktop acceptance")
def test_windows_first_use_replay(tmp_path):
    root = Path(__file__).resolve().parents[1]
    parent = root / "artifacts" if os.environ.get("GITHUB_ACTIONS") == "true" else tmp_path
    output = parent / "owned-window-first-use"
    subprocess.run(
        [sys.executable, "scripts/verify_owned_window.py", "--output", str(output)],
        cwd=root,
        check=True,
        timeout=60,
    )
    assert (output / "evidence.json").is_file()
    assert (output / "replay.gif").stat().st_size > 0
    assert verify_owned_window_evidence(output) == {
        "verified": True,
        "scope": "project_owned_native_tk_window",
        "manifest_sha256": json.loads((output / "evidence.json").read_text(encoding="utf-8"))[
            "integrity"
        ]["manifest_sha256"],
        "media_files": 7,
        "replay_frames": 5,
    }


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows desktop acceptance")
def test_player_can_export_their_own_trial(tmp_path, monkeypatch):
    import tkinter as tk

    from PIL import Image

    from maple_vision.owned_route_playback import verify_route_playback
    from maple_vision.owned_window import OwnedWindow
    from scripts.verify_owned_window import wait_for

    output = Path("artifacts/player-replays") if os.environ.get("GITHUB_ACTIONS") else tmp_path
    output.mkdir(parents=True, exist_ok=True)
    path = output / "completed.gif"
    monkeypatch.setattr("tkinter.filedialog.asksaveasfilename", lambda **kwargs: str(path))
    monkeypatch.setattr("tkinter.filedialog.askdirectory", lambda **kwargs: str(output))
    root = tk.Tk()
    try:
        app = OwnedWindow(root)
        root.update()
        root.focus_force()
        app.key_var.set("J")
        app.confirm_button.invoke()
        app.arm_button.invoke()
        assert app.save_button.instate(["disabled"])
        wait_for(root, lambda: app.session.state == "completed", "user replay cast")
        app.save_button.invoke()
        with Image.open(path) as replay:
            assert replay.n_frames == 3
        path = output / "takeover.gif"
        app.confirm_button.invoke()
        app.arm_button.invoke()
        app.takeover_button.invoke()
        app.save_button.invoke()
        with Image.open(path) as replay:
            assert replay.n_frames == 2
        app.confirm_button.invoke()
        app.route_playback_interval_ms = 20
        app.route_button.invoke()
        routes = list(output.glob("maple-layered-route-*"))
        assert len(routes) == 1
        wait_for(root, lambda: (app._route_sequence or 0) >= 72, "route cast playback")
        assert app._route_active
        app.takeover_button.invoke()
        review = json.loads((routes[0] / "derived/player-playback.json").read_text())
        assert review["confirmed_key"] == "J"
        assert len(review["navigation"]) == 1
        assert len(review["casts"]) == 1
        assert [item["kind"] for item in review["timeline"]] == [
            "layer_reached",
            "skill_dispatched",
            "takeover",
        ]
        assert review["playback"]["status"] == "taken_over"
        assert review["execution"]["status"] == "taken_over"
        assert review["execution"]["executed_steps"] == 73
        assert review["execution"]["decision_cycles"] == 73
        assert review["execution"]["remaining_steps"] == "not_precomputed"
        assert (routes[0] / "trace.jsonl").is_file()
        assert (routes[0] / "summary.json").is_file()
        assert (routes[0] / "derived/route-takeover.gif").is_file()
        assert app.session.state == "paused"
        assert app.route_button.instate(["disabled"])
        assert "请重新确认" in app.feedback_label.cget("text")
        verified = verify_route_playback(routes[0])
        assert verified["status"] == "taken_over"
        assert verified["execution"]["remaining_steps"] == "not_precomputed"
    finally:
        root.destroy()
