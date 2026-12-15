"""Bounded, streaming, read-only desktop observations and passive local playback.

The deadlines bound scheduling, not the duration of an in-flight native call.
No frame returned after its deadline is admitted to the completed prefix.
"""

from __future__ import annotations

import hashlib
import html
import io
import json
import math
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from .contracts import Detection
from .desktop_observation import (
    DesktopObservation,
    DesktopObservationSession,
    DetectorOnlyPerception,
    onnx_desktop_observation_session,
)
from .desktop_window import DesktopFrame, DesktopWindowSession
from .local_files import publish_new, read_regular
from .onnx_detector import OnnxDetector
from .scene import ImageFrame
from .state_estimation import TemporalStateEstimator
from .vision import PixelPerception

MAX_FRAMES = 300
MAX_DURATION_MS = 30_000
MAX_WIDTH = 1920
MAX_HEIGHT = 1080
MAX_EVIDENCE_BYTES = 256 * 1024 * 1024
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_METADATA_BYTES = 512 * 1024
MAX_WINDOW_IDENTITY_BYTES = 1024
RESERVED_FINAL_BYTES = 4 * 1024 * 1024
SCOPE = "read_only_desktop_observation_series"
RAW_WINDOW_MODE = "raw_window_read_only_series_v1"
FRAME_FILES = {"capture.png", "capture.json", "observation.json", "tracks.png"}
LIMITATIONS = (
    "候选轨迹不认证本人；地图、HP、MP 和动作授权保持未知。",
    "只读回看不会重新采集、推理、跟踪或发送输入。",
    "时间预算在同步截图和推理前后检查；不能抢断卡死的原生调用。",
    "超时、失焦或失败帧不计入已完成观察；已保存的未完成帧单独保留。",
    "文件核验只检查保存内容与绑定关系，不证明模型准确率或客户端准入。",
)


def _integer(value: object, label: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label} must be an integer in [{low}, {high}]")
    return value


@dataclass(frozen=True)
class ObservationSeriesConfig:
    max_frames: int = 60
    max_duration_ms: int = 10_000
    interval_ms: int = 100
    max_bytes: int = MAX_EVIDENCE_BYTES

    def __post_init__(self) -> None:
        _integer(self.max_frames, "series frame limit", 1, MAX_FRAMES)
        _integer(self.max_duration_ms, "series duration", 1, MAX_DURATION_MS)
        _integer(self.interval_ms, "series interval", 1, 1000)
        _integer(self.max_bytes, "series byte limit", RESERVED_FINAL_BYTES + 1, MAX_EVIDENCE_BYTES)


def _encoded(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
        + "\n"
    ).encode("utf-8")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _redirected(path: Path) -> bool:
    junction = getattr(path, "is_junction", None)
    return path.is_symlink() or (callable(junction) and bool(junction()))


def _members(root: Path) -> list[Path]:
    """Walk only this small tree, rejecting redirects before descending."""
    pending = [root]
    result: list[Path] = []
    while pending:
        directory = pending.pop()
        if _redirected(directory):
            raise ValueError("observation series contains a redirected directory")
        for path in directory.iterdir():
            if _redirected(path):
                raise ValueError("observation series contains a symlink or junction")
            result.append(path)
            if len(result) > MAX_FRAMES * 5 + 8 or len(path.relative_to(root).parts) > 3:
                raise ValueError("observation series tree exceeds its member bounds")
            if path.is_dir():
                pending.append(path)
            elif not path.is_file():
                raise ValueError("observation series contains a non-regular member")
    return sorted(result)


def _document(raw: bytes) -> dict[str, Any]:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate observation JSON key")
            result[key] = value
        return result

    def bad_constant(value: str) -> Any:
        raise ValueError(f"non-finite observation JSON: {value}")

    try:
        result = json.loads(raw, object_pairs_hook=pairs, parse_constant=bad_constant)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid observation series JSON") from exc
    if not isinstance(result, dict):
        raise ValueError("observation series JSON must be an object")
    return result


def readonly_series_session(
    desktop: DesktopWindowSession, detector: OnnxDetector | None = None
) -> DesktopObservationSession:
    """Explicit new multi-person mode; the old single-frame factories are unchanged."""
    if detector is None:
        perception = DetectorOnlyPerception(PixelPerception())
        identity: dict[str, object] = {
            "implementation": "maple_vision.vision.PixelPerception.detect",
            "model_manifest": None,
            "domain": "project_owned_synthetic_fixture",
        }
        mode = "fixture_detector_only_series_v1"
    else:
        base = onnx_desktop_observation_session(desktop, detector)
        perception = DetectorOnlyPerception(detector)
        identity = dict(base.perception_identity)
        mode = "onnx_detector_only_series_v1"
    return DesktopObservationSession(
        desktop,
        perception,
        estimator=TemporalStateEstimator(
            retain_detection_hypotheses=True, retain_multiple_player_hypotheses=True
        ),
        perception_mode=mode,
        perception_identity=identity,
        limitations=LIMITATIONS,
    )


class _RawWindowDetector:
    """An explicit empty adapter: no model or fixture recognition is performed."""

    def detect(self, frame: ImageFrame) -> tuple[Detection, ...]:
        return ()


def raw_window_series_session(desktop: DesktopWindowSession) -> DesktopObservationSession:
    """Save guarded pixels using the same unknown, non-actionable state contract."""
    return DesktopObservationSession(
        desktop,
        DetectorOnlyPerception(_RawWindowDetector()),
        estimator=TemporalStateEstimator(
            retain_detection_hypotheses=True, retain_multiple_player_hypotheses=True
        ),
        perception_mode=RAW_WINDOW_MODE,
        perception_identity={
            "implementation": "raw_window_empty_detections_v1",
            "model_manifest": None,
            "model_calls": 0,
            "recognition_enabled": False,
        },
        limitations=("只保存窗口画面，不运行模型、人物或文字识别。", *LIMITATIONS),
    )


class _StopSeries(Exception):
    pass


def _size(width: object, height: object) -> tuple[int, int]:
    return (
        _integer(width, "series frame width", 1, MAX_WIDTH),
        _integer(height, "series frame height", 1, MAX_HEIGHT),
    )


def _png(image: Image.Image) -> bytes:
    _size(*image.size)
    with io.BytesIO() as stream:
        image.save(stream, format="PNG")
        data = stream.getvalue()
    if len(data) > MAX_IMAGE_BYTES:
        raise _StopSeries("frame_byte_limit")
    return data


def _tracks_image(result: DesktopObservation) -> Image.Image:
    image = result.frame.image.copy()
    draw = ImageDraw.Draw(image)
    for track in result.belief.tracks:
        color = "#3ae3ff" if track.observed_this_frame else "#a5acb5"
        draw.rectangle(track.bbox, outline=color, width=2)
        label = f"{track.track_id} {'seen' if track.observed_this_frame else 'retained'}"
        draw.text((track.bbox[0] + 2, max(0, track.bbox[1] - 12)), label, fill=color)
    draw.rectangle((0, 0, image.width, 18), fill="#102030")
    label = (
        "RAW WINDOW | no model, recognition or input"
        if result.perception_mode == RAW_WINDOW_MODE
        else "READ ONLY | tracks are hypotheses, not owner identity"
    )
    draw.text((4, 3), label, fill="#ffffff")
    return image


def _viewer(
    rows: list[dict[str, object]], reason: str, incomplete: bool, *, raw_window: bool = False
) -> bytes:
    # Only bounded display projections are embedded. The complete saved record
    # remains linked next to the source frame. No fetch, model, input or RPC API.
    data = json.dumps(rows, ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c")
    reason_labels = {
        "frame_limit": "已达到帧数上限",
        "duration_limit": "时间预算已用尽",
        "manual_stop": "已手动停止",
        "manual_takeover": "已由人工接管",
        "focus_lost": "目标窗口已失去焦点",
        "window_identity_changed": "目标窗口身份或显示设置已变化",
        "capture_size_changed": "采集画面尺寸已变化",
        "evidence_byte_limit": "证据空间预算已用尽",
        "frame_byte_limit": "单帧文件超出大小上限",
        "frame_stale": "画面已过期",
        "stale_observation": "识别结果已过期",
        "frame_order_invalid": "帧顺序异常",
        "clock_rollback": "时钟发生回退",
        "observation_failed": "观察未能完成",
    }
    message = html.escape(reason_labels.get(reason, f"观察已停止（{reason}）"))
    capture_times = [
        value
        for row in rows
        if isinstance((value := row.get("elapsed_ns")), int)
        and not isinstance(value, bool)
    ]
    intervals = [
        right - left
        for left, right in zip(capture_times, capture_times[1:])
        if right > left
    ]
    if intervals:
        ordered = sorted(intervals)
        p50_ns = ordered[(len(ordered) - 1) // 2]
        p95_ns = ordered[max(0, math.ceil(len(ordered) * 0.95) - 1)]
        span_ns = capture_times[-1] - capture_times[0]
        rate = (len(capture_times) - 1) * 1_000_000_000 / span_ns if span_ns > 0 else 0
        cadence = (
            f"采样帧率 {rate:.1f} 帧/秒 · p50 帧间隔 {p50_ns / 1_000_000:.1f} ms"
            f" · p95 帧间隔 {p95_ns / 1_000_000:.1f} ms · {len(intervals)} 个间隔样本"
        )
    else:
        cadence = "采样帧率：样本不足（至少需要两帧）"
    missing = "另有未完成帧，保留在 frames/incomplete-*，不计入下方观察。" if incomplete else ""
    scope = (
        "本次只保存窗口画面，没有运行模型、人物或文字识别；本人身份未确认，输入关闭。"
        if raw_window
        else "候选轨迹不代表本人。地图、资源和动作授权保持未知。"
    )
    overlay_label = "只读标记画面（未运行识别）" if raw_window else "当前测量与保留的候选轨迹"
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy"
content="default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>连续只读观察回看</title><style>
body{{font:16px system-ui;margin:24px;background:#101821;color:#e8eff6}}
main{{max-width:1200px;margin:auto}}
button,input{{font:inherit;margin:6px;padding:8px}}img{{max-width:100%;border:1px solid #617182}}
figure{{margin:12px 0}}.images{{display:grid;grid-template-columns:1fr 1fr;gap:16px}}
pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#182632;padding:16px}}a{{color:#6bdcf1}}
@media(max-width:700px){{.images{{grid-template-columns:1fr}}}}
</style><main><h1>连续只读观察回看</h1>
<p>停止原因：{message}。{missing}</p><p>{scope}</p>
<p>这是已保存的观察，打开本页不会采集画面、运行模型或操作游戏。</p>
<p><strong>采样节奏：</strong>{html.escape(cadence)}。
这是相邻已保存帧的时间差统计，不是模型推理 FPS 或端到端延迟。</p>
<button id="prev">上一帧</button>
<input id="frame" type="range" min="0" value="0" aria-label="帧序号">
<button id="next">下一帧</button><span id="position"></span>
<div class="images"><figure><figcaption>原始画面</figcaption>
<img id="source" alt="已保存原始画面"></figure>
<figure><figcaption>{overlay_label}</figcaption>
<img id="tracks" alt="已保存候选轨迹"></figure></div>
<pre id="detail"></pre><a id="record">查看这一帧的完整记录</a>
<script>"use strict";const rows={data};const slider=document.getElementById('frame');
slider.max=Math.max(0,rows.length-1);function show(n){{if(!rows.length){{
document.getElementById('position').textContent='没有已完成观察';slider.disabled=true;
document.getElementById('prev').disabled=true;document.getElementById('next').disabled=true;
document.getElementById('source').hidden=true;document.getElementById('tracks').hidden=true;
document.getElementById('record').hidden=true;return;}}
n=Math.max(0,Math.min(rows.length-1,n));slider.value=n;const r=rows[n];
document.getElementById('position').textContent=(n+1)+' / '+rows.length+' · '+r.elapsed_ms+' ms';
document.getElementById('source').src=r.directory+'/capture.png';
document.getElementById('tracks').src=r.directory+'/tracks.png';
document.getElementById('record').href=r.directory+'/observation.json';
document.getElementById('detail').textContent=JSON.stringify(r,null,2);}}
slider.oninput=()=>show(Number(slider.value));document.getElementById('prev').onclick=()=>show(Number(slider.value)-1);
document.getElementById('next').onclick=()=>show(Number(slider.value)+1);show(0);</script></main></html>""".encode()


def capture_observation_series(
    session: DesktopObservationSession,
    output: Path,
    *,
    receipt: dict[str, object],
    config: ObservationSeriesConfig | None = None,
    should_stop: Callable[[], bool] = lambda: False,
    wait: Callable[[float], None] = time.sleep,
    on_progress: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """Save a bounded complete prefix, preserving the final incomplete attempt.

    This owns and closes the fresh read-only session. Native calls are synchronous;
    scheduling stops at the deadline and late results are never accepted. Waiting
    occurs after each completed frame, so slow work never causes catch-up bursts.
    """
    limits = config or ObservationSeriesConfig()
    desktop = session.desktop
    if (
        desktop.state != "ready"
        or desktop.identity is None
        or desktop.sequence != 0
        or desktop.keys.held
        or len(desktop.events) != 2
        or desktop.events[0].get("kind") != "selected"
        or desktop.events[1].get("kind") != "confirmed"
        or type(session.perception) is not DetectorOnlyPerception
        or not session.estimator.retain_multiple_player_hypotheses
        or not session.estimator.retain_detection_hypotheses
    ):
        raise ValueError("continuous observations require a fresh confirmed read-only session")
    expected_receipt = next(
        (event for event in reversed(desktop.events) if event.get("kind") == "confirmed"), None
    )
    if _encoded(expected_receipt) != _encoded({"kind": "confirmed", **receipt}):
        raise ValueError("series receipt differs from the current window confirmation")
    bounds = desktop.identity.client_bounds
    expected_size = _size(bounds[2] - bounds[0], bounds[3] - bounds[1])
    if len(_encoded(desktop.identity.manifest())) > MAX_WINDOW_IDENTITY_BYTES:
        raise ValueError("window identity exceeds the bounded series metadata budget")
    if output.exists() or _redirected(output):
        raise FileExistsError(f"observation series output already exists: {output}")
    started = desktop.clock()
    deadline = started + limits.max_duration_ms * 1_000_000
    header = {
        "schema_version": 1,
        "scope": SCOPE,
        "started_monotonic_ns": started,
        "receipt": receipt,
        "limits": asdict(limits),
        "max_frame_age_ns": desktop.max_frame_age_ns,
        "state_config": session.estimator.config.to_dict(),
        "perception_mode": session.perception_mode,
        "perception_identity": dict(session.perception_identity),
        "owner_identity": "unconfirmed",
        "input_enabled": False,
        "limitations": list(LIMITATIONS),
    }
    header_bytes = _encoded(header)
    if len(header_bytes) > min(MAX_METADATA_BYTES, limits.max_bytes - RESERVED_FINAL_BYTES):
        raise ValueError("series byte budget cannot fit the confirmed session header")
    output.mkdir(parents=True)
    frames = output / "frames"
    frames.mkdir()
    written = 0

    def save(path: Path, data: bytes, maximum: int) -> None:
        nonlocal written
        if written + len(data) > limits.max_bytes - RESERVED_FINAL_BYTES:
            raise _StopSeries("evidence_byte_limit")
        publish_new(path, data, maximum, "observation series member")
        written += len(data)

    save(output / "session.json", header_bytes, MAX_METADATA_BYTES)
    reason = "frame_limit"
    failure_stage: str | None = None
    error_type: str | None = None
    active: Path | None = None
    previous_capture = -1
    previous_clock = started

    def check_budget() -> int:
        nonlocal previous_clock
        now = desktop.clock()
        if now < previous_clock:
            raise _StopSeries("clock_rollback")
        previous_clock = now
        if should_stop():
            raise _StopSeries("manual_stop")
        if now >= deadline:
            raise _StopSeries("duration_limit")
        return now

    try:
        for index in range(limits.max_frames):
            failure_stage = "before_capture"
            check_budget()
            active = frames / f"incomplete-{index:06d}"

            def captured(frame: DesktopFrame) -> None:
                nonlocal previous_capture, failure_stage
                failure_stage = "save_capture"
                if _size(*frame.image.size) != expected_size:
                    raise _StopSeries("capture_size_changed")
                if frame.sequence != index or frame.captured_monotonic_ns <= previous_capture:
                    raise _StopSeries("frame_order_invalid")
                previous_capture = frame.captured_monotonic_ns
                assert active is not None
                active.mkdir()
                save(active / "capture.png", _png(frame.image), MAX_IMAGE_BYTES)
                save(active / "capture.json", _encoded(frame.manifest()), MAX_METADATA_BYTES)
                check_budget()
                failure_stage = "perception"

            failure_stage = "capture"
            result = session.observe(on_captured=captured)
            failure_stage = "validate_observation"
            validation = desktop.validate_observation(result.frame)
            check_budget()
            if result.belief.reason in {
                "stale_observation",
                "future_observation",
                "clock_rollback",
                "duplicate_or_reordered_observation",
                "observation_timestamp_rollback",
            }:
                raise _StopSeries(result.belief.reason)
            if result.belief.actionable or result.observation.map_id is not None:
                raise _StopSeries("unexpected_actionable_state")
            failure_stage = "save_observation"
            row = {
                "schema_version": 1,
                "frame": result.frame.manifest(),
                "belief": result.belief.to_dict(),
                "validation": validation,
                "owner_identity": "unconfirmed",
                "input_enabled": False,
            }
            save(active / "tracks.png", _png(_tracks_image(result)), MAX_IMAGE_BYTES)
            save(active / "observation.json", _encoded(row), MAX_METADATA_BYTES)
            check_budget()
            active.rename(frames / f"{index:06d}")
            active = None
            failure_stage = None
            if on_progress is not None:
                on_progress(index + 1)
            if index + 1 < limits.max_frames:
                check_budget()
                remaining = max(0, deadline - desktop.clock()) / 1_000_000_000
                wait(min(limits.interval_ms / 1000, remaining))
    except _StopSeries as exc:
        reason = str(exc)
    except KeyboardInterrupt:
        reason = "manual_stop"
    except Exception as exc:
        reason = (
            (desktop.reason or "observation_failed")
            if desktop.state == "paused"
            else "observation_failed"
        )
        error_type = type(exc).__name__
    finally:
        desktop.close()

    # Reconstruct the committed prefix from atomically renamed directories. A
    # signal between rename and bookkeeping cannot hide an already sealed frame.
    completed = sorted(path for path in frames.iterdir() if path.name.isdecimal())
    display: list[dict[str, object]] = []
    for index, path in enumerate(completed):
        if path.name != f"{index:06d}":
            raise ValueError("completed observation prefix is not contiguous")
        stored = _document(
            read_regular(path / "observation.json", MAX_METADATA_BYTES, "frame record")
        )
        tracks = stored["belief"]["tracks"]
        display.append(
            {
                "directory": f"frames/{path.name}",
                "elapsed_ms": (stored["frame"]["captured_monotonic_ns"] - started) // 1_000_000,
                "elapsed_ns": stored["frame"]["captured_monotonic_ns"] - started,
                "state": stored["belief"]["reason"],
                "owner_identity": "unconfirmed",
                "track_count": len(tracks),
                "track_preview": [
                    {
                        "track_id": track["track_id"],
                        "class_id": track["class_id"],
                        "bbox": track["bbox"],
                        "observed_this_frame": track["observed_this_frame"],
                        "association": track["association"],
                        "candidate_count": len(track["candidate_ids"]),
                        "candidate_preview": track["candidate_ids"][:4],
                    }
                    for track in tracks[:8]
                ],
                "preview_limit": 8,
                "candidate_preview_limit": 4,
            }
        )
    incomplete = active.name if active is not None and active.exists() else None
    viewer = _viewer(
        display,
        reason,
        incomplete is not None,
        raw_window=session.perception_mode == RAW_WINDOW_MODE,
    )
    publish_new(output / "index.html", viewer, RESERVED_FINAL_BYTES // 2, "series viewer")
    files: dict[str, dict[str, object]] = {}
    for path in _members(output):
        if path.is_file():
            relative = path.relative_to(output).as_posix()
            raw = read_regular(path, max(MAX_IMAGE_BYTES, RESERVED_FINAL_BYTES), "series member")
            files[relative] = {"sha256": _digest(raw), "size": len(raw)}
    terminal = {
        "reason": reason,
        "stage": failure_stage,
        "error_type": error_type,
        "completed_frames": len(completed),
        "incomplete_frame": incomplete,
        "ended_monotonic_ns": desktop.clock(),
    }
    report = {
        "schema_version": 1,
        "scope": SCOPE,
        "terminal": terminal,
        "files": files,
        "events": desktop.events,
        "model_accuracy_validated": False,
        "real_client_result": False,
        "limitations": list(LIMITATIONS),
    }
    raw_report = _encoded(report)
    if (
        sum(
            _integer(member["size"], "member size", 0, MAX_IMAGE_BYTES) for member in files.values()
        )
        + len(raw_report)
        > limits.max_bytes
    ):
        raise ValueError("final observation evidence exceeds its reserved byte budget")
    publish_new(output / "series.json", raw_report, RESERVED_FINAL_BYTES // 2, "series report")
    return report


def verify_observation_series(output: Path) -> dict[str, object]:
    """Check saved bytes and source relations only; never load a model or capture."""
    try:
        return _verify_observation_series(output)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("malformed observation series structure") from exc


def _verify_observation_series(output: Path) -> dict[str, object]:
    if not output.is_dir() or _redirected(output):
        raise ValueError("series root must be a real directory")
    report_raw = read_regular(output / "series.json", RESERVED_FINAL_BYTES // 2, "series report")
    report = _document(report_raw)
    if (
        type(report.get("schema_version")) is not int
        or report["schema_version"] != 1
        or report.get("scope") != SCOPE
    ):
        raise ValueError("unsupported observation series")
    files = report.get("files")
    if not isinstance(files, dict) or len(files) > MAX_FRAMES * 4 + 2:
        raise ValueError("invalid observation series inventory")
    actual = set()
    members = _members(output)
    for path in members:
        if path.is_file():
            actual.add(path.relative_to(output).as_posix())
    if actual != {*files, "series.json"}:
        raise ValueError("series has missing or undeclared members")
    total = len(report_raw)
    for name, value in files.items():
        if not isinstance(value, dict) or set(value) != {"sha256", "size"}:
            raise ValueError("invalid series file receipt")
        total += _integer(value["size"], "series file size", 0, MAX_IMAGE_BYTES)
    if total > MAX_EVIDENCE_BYTES:
        raise ValueError("series exceeds maximum evidence bytes")

    def bound(name: str, maximum: int) -> bytes:
        if name not in files:
            raise ValueError("series is missing a required member")
        raw = read_regular(output / name, maximum, "bound series member")
        if files[name] != {"sha256": _digest(raw), "size": len(raw)}:
            raise ValueError(f"series member changed: {name}")
        return raw

    header = _document(bound("session.json", MAX_METADATA_BYTES))
    if (
        header.get("scope") != SCOPE
        or type(header.get("schema_version")) is not int
        or header.get("schema_version") != 1
    ):
        raise ValueError("invalid series session")
    limits = ObservationSeriesConfig(**header["limits"])
    started_ns = _integer(header.get("started_monotonic_ns"), "series start clock", 0, 2**63 - 1)
    max_age_ns = _integer(header.get("max_frame_age_ns"), "series frame age", 1, 60_000_000_000)
    identity = header["receipt"]["identity"]
    bounds = identity.get("client_bounds")
    if (
        not isinstance(bounds, list)
        or len(bounds) != 4
        or any(type(value) is not int for value in bounds)
        or len(_encoded(identity)) > MAX_WINDOW_IDENTITY_BYTES
        or header["receipt"].get("input_mode") != "read_only_capture_gate"
    ):
        raise ValueError("invalid bounded series window identity")
    identity_size = _size(bounds[2] - bounds[0], bounds[3] - bounds[1])
    if (
        total > limits.max_bytes
        or header.get("input_enabled") is not False
        or header.get("owner_identity") != "unconfirmed"
    ):
        raise ValueError("series exceeds bounds or claims input/owner identity")
    if header["perception_mode"] == RAW_WINDOW_MODE and _encoded(
        header.get("perception_identity")
    ) != _encoded(
        {
            "implementation": "raw_window_empty_detections_v1",
            "model_manifest": None,
            "model_calls": 0,
            "recognition_enabled": False,
        }
    ):
        raise ValueError("raw-window evidence cannot claim recognition or model calls")
    terminal = report["terminal"]
    count = _integer(
        terminal.get("completed_frames"), "completed series frames", 0, limits.max_frames
    )
    expected = {"session.json", "index.html"}
    for index in range(count):
        expected.update(f"frames/{index:06d}/{name}" for name in FRAME_FILES)
    incomplete = terminal.get("incomplete_frame")
    if incomplete is not None:
        if incomplete != f"incomplete-{count:06d}" or count >= limits.max_frames:
            raise ValueError("invalid incomplete observation prefix")
        for name in FRAME_FILES:
            candidate = f"frames/{incomplete}/{name}"
            if candidate in files:
                expected.add(candidate)
    if set(files) != expected:
        raise ValueError("series member paths do not match its complete prefix")
    expected_dirs = {"frames", *(f"frames/{index:06d}" for index in range(count))}
    if incomplete is not None:
        expected_dirs.add(f"frames/{incomplete}")
    if {path.relative_to(output).as_posix() for path in members if path.is_dir()} != expected_dirs:
        raise ValueError("series contains missing or undeclared directories")
    if (
        report.get("model_accuracy_validated") is not False
        or report.get("real_client_result") is not False
    ):
        raise ValueError("observation evidence cannot claim model or client acceptance")
    if any(
        event.get("kind")
        in {"dispatch_authorized", "key_down_recorded", "key_up_recorded", "resumed"}
        for event in report["events"]
    ):
        raise ValueError("read-only series contains an input or resume event")
    previous = -1
    for index in range(count):
        prefix = f"frames/{index:06d}"
        capture = _document(bound(f"{prefix}/capture.json", MAX_METADATA_BYTES))
        row = _document(bound(f"{prefix}/observation.json", MAX_METADATA_BYTES))
        frame = row["frame"]
        belief = row["belief"]
        observation = belief["observation"]
        validation = row["validation"]
        size = _size(frame.get("width"), frame.get("height"))
        clock = _integer(frame.get("captured_monotonic_ns"), "capture clock", 0, 2**63 - 1)
        checked = _integer(validation.get("checked_monotonic_ns"), "validation clock", 0, 2**63 - 1)
        if (
            _encoded(capture) != _encoded(frame)
            or size != identity_size
            or type(frame.get("sequence")) is not int
            or frame["sequence"] != index
            or clock <= previous
            or clock < started_ns
            or checked < clock
            or checked - started_ns >= limits.max_duration_ms * 1_000_000
            or checked - clock > max_age_ns
            or _encoded(frame["identity"]) != _encoded(header["receipt"]["identity"])
            or _encoded(validation["identity"]) != _encoded(frame["identity"])
            or validation.get("observation_valid") is not True
            or type(validation.get("frame_sequence")) is not int
            or validation.get("frame_sequence") != index
            or validation.get("frame_rgb_sha256") != frame.get("rgb_sha256")
            or type(observation.get("sequence")) is not int
            or observation.get("sequence") != index
            or type(observation.get("timestamp_ms")) is not int
            or observation.get("timestamp_ms") != clock // 1_000_000
            or observation.get("source_id") != f"external-window:{header['perception_mode']}"
            or observation.get("status") != "unknown"
            or any(observation.get(key) is not None for key in ("map_id", "hp_ratio", "mp_ratio"))
            or belief.get("actionable") is not False
            or belief.get("last_accepted_sequence") is not None
            or row.get("owner_identity") != "unconfirmed"
            or row.get("input_enabled") is not False
        ):
            raise ValueError("series frame has invalid source, freshness or read-only state")
        if header["perception_mode"] == RAW_WINDOW_MODE and (
            observation.get("detections") != [] or belief.get("tracks") != []
        ):
            raise ValueError("raw-window evidence cannot claim recognition or model calls")
        for filename in ("capture.png", "tracks.png"):
            raw = bound(f"{prefix}/{filename}", MAX_IMAGE_BYTES)
            with Image.open(io.BytesIO(raw)) as image:
                if image.format != "PNG" or image.size != size:
                    raise ValueError("series PNG dimensions or format changed")
                image.load()
                if (
                    filename == "capture.png"
                    and _digest(image.convert("RGB").tobytes()) != frame["rgb_sha256"]
                ):
                    raise ValueError("series captured RGB changed")
        previous = clock
    # Verify the viewer and unfinished bytes without decoding an incomplete PNG.
    bound("index.html", RESERVED_FINAL_BYTES // 2)
    if incomplete is not None:
        for name in expected:
            if name.startswith(f"frames/{incomplete}/"):
                bound(name, MAX_IMAGE_BYTES)
    return {
        "verified": True,
        "scope": SCOPE,
        "completed_frames": count,
        "incomplete_frame": incomplete,
        "terminal_reason": terminal["reason"],
        "total_bytes": total,
        "owner_identity": "unconfirmed",
        "input_enabled": False,
        "model_calls": 0,
        "verification_scope": "saved_bytes_and_source_binding_only",
    }
