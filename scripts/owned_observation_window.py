"""Owned Tk subprocess fixture shared by native HTTP and browser qualification.

Tk owns its main thread and continuously pumps messages while the parent waits
for HTTP or browser operations. Only the retained Popen child receives fixture
commands; no existing process or unrelated window is adopted.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, BinaryIO, TextIO

MAX_LINE = 8192
PALETTES = {"blue": "#1e394c", "amber": "#74401e"}


def _line(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, allow_nan=False) + "\n"


class OwnedObservationWindow:
    """An explicit, bounded command channel to a new project-owned Tk process."""

    def __init__(self, title: str, output: Path, *, palette: str = "blue"):
        if not isinstance(title, str) or not 1 <= len(title) <= 160 or not title.isprintable():
            raise ValueError("owned fixture title must contain 1..160 printable characters")
        if not isinstance(palette, str) or palette not in PALETTES:
            raise ValueError("owned fixture palette must be blue or amber")
        self.title = title
        self.palette = palette
        self.output = Path(output).absolute()
        self._process: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._messages: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=32)
        self._rpc_lock = threading.Lock()
        self._stdout: TextIO | None = None
        self._stderr: BinaryIO | None = None
        self._commands: TextIO | None = None
        self._started = False
        self._owns_output = False
        self._sequence = 0
        self._source_sha256: str | None = None
        self._closed: dict[str, Any] | None = None

    def _read_responses(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        assert self._stdout is not None
        try:
            while raw := self._process.stdout.readline(MAX_LINE + 1):
                self._stdout.write(raw)
                self._stdout.flush()
                if len(raw) > MAX_LINE or not raw.endswith("\n"):
                    raise ValueError("owned window response exceeds protocol bounds")
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise ValueError("owned window response must be an object")
                self._messages.put(value, timeout=1)
        except Exception as exc:
            try:
                self._messages.put({"protocol_error": type(exc).__name__}, timeout=1)
            except queue.Full:
                pass
        finally:
            try:
                self._messages.put(None, timeout=1)
            except queue.Full:
                pass

    def _receive(self, identity: int, timeout: float) -> dict[str, Any]:
        try:
            response = self._messages.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError("owned window did not acknowledge the bounded request") from exc
        if (
            response is None
            or type(response.get("id")) is not int
            or response["id"] != identity
            or response.get("ok") is not True
        ):
            raise RuntimeError(f"owned window returned no matching successful response: {response}")
        return response

    def start(self) -> dict[str, Any]:
        if self._started or self._closed is not None:
            raise RuntimeError("owned window fixture cannot start twice or resume")
        self.output.mkdir(parents=True)
        self._owns_output = True
        self._started = True
        self._stdout = (self.output / "responses.jsonl").open("x", encoding="utf-8", newline="\n")
        self._stderr = (self.output / "stderr.log").open("xb")
        self._commands = (self.output / "commands.jsonl").open("x", encoding="utf-8", newline="\n")
        script = Path(__file__).resolve()
        self._source_sha256 = hashlib.sha256(script.read_bytes()).hexdigest()
        self._process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-u",
                str(script),
                "--child",
                "--title",
                self.title,
                "--palette",
                self.palette,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._reader = threading.Thread(
            target=self._read_responses, name="owned-window-protocol", daemon=True
        )
        self._reader.start()
        response = self._receive(0, 15)
        if (
            response.get("event") != "ready"
            or response.get("pid") != self._process.pid
            or response.get("title") != self.title
            or response.get("palette") != self.palette
            or response.get("background") != PALETTES[self.palette]
            or response.get("helper_sha256") != self._source_sha256
            or response.get("width") != 320
            or response.get("height") != 192
        ):
            raise RuntimeError("owned window readiness does not match the actual launched fixture")
        result = {"started": True, **response}
        (self.output / "start.json").write_text(_line(result), encoding="utf-8")
        return result

    def _request(self, operation: str, timeout: float = 5) -> dict[str, Any]:
        with self._rpc_lock:
            if (
                self._process is None
                or self._process.poll() is not None
                or self._process.stdin is None
                or self._commands is None
                or self._closed is not None
            ):
                raise RuntimeError("owned window fixture is not running")
            if operation not in {"focus", "lose_focus", "close"} or self._sequence >= 64:
                raise ValueError("owned window command is outside its finite test contract")
            self._sequence += 1
            request = {"id": self._sequence, "operation": operation}
            self._commands.write(_line({**request, "sent_monotonic_ns": time.monotonic_ns()}))
            self._commands.flush()
            self._process.stdin.write(_line(request))
            self._process.stdin.flush()
            return self._receive(self._sequence, timeout)

    def focus(self) -> dict[str, Any]:
        return self._request("focus")

    def lose_focus(self) -> dict[str, Any]:
        return self._request("lose_focus")

    def close(self) -> dict[str, Any]:
        if self._closed is not None:
            return dict(self._closed)
        acknowledged = False
        forced = False
        errors: list[str] = []
        process = self._process
        if process is not None:
            if process.poll() is None:
                try:
                    self._request("close")
                    acknowledged = True
                except Exception as exc:
                    errors.append("close_request:" + type(exc).__name__)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                # This is cleanup of the exact retained owned child. It can
                # never qualify as a normal exit or borrow a PID's identity.
                forced = True
                try:
                    process.terminate()
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                        process.wait(timeout=5)
                    except Exception as exc:
                        errors.append("owned_kill_wait:" + type(exc).__name__)
                except Exception as exc:
                    errors.append("owned_terminate_wait:" + type(exc).__name__)
            except Exception as exc:
                errors.append("owned_wait:" + type(exc).__name__)
            if process.stdin is not None:
                try:
                    process.stdin.close()
                except OSError as exc:
                    errors.append("stdin_close:" + type(exc).__name__)
        if self._reader is not None:
            self._reader.join(timeout=2)
        reader_alive = self._reader is not None and self._reader.is_alive()
        # Never wait for a pipe's buffered lock while its reader is still
        # blocked. Preserve that incomplete shutdown in the receipt instead.
        streams = [self._stderr, self._commands]
        if not reader_alive:
            streams.extend([self._stdout, None if process is None else process.stdout])
        for stream in streams:
            if stream is not None:
                try:
                    stream.close()
                except OSError as exc:
                    errors.append("log_close:" + type(exc).__name__)
        code = None if process is None else process.poll()
        try:
            unchanged = (
                self._source_sha256 == hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
            )
        except OSError as exc:
            unchanged = False
            errors.append("helper_read:" + type(exc).__name__)
        self._closed = {
            "started": self._started,
            "pid": None if process is None else process.pid,
            "normal_exit": process is not None and code == 0 and not forced,
            "returncode": code,
            "close_acknowledged": acknowledged,
            "forced_termination": forced,
            "error_type": errors[0] if errors else None,
            "cleanup_errors": errors,
            "process_alive": process is not None and code is None,
            "protocol_reader_alive": reader_alive,
            "helper_sha256": self._source_sha256,
            "helper_unchanged": unchanged,
        }
        if self._owns_output:
            (self.output / "close.json").write_text(_line(self._closed), encoding="utf-8")
        return dict(self._closed)

    def __enter__(self) -> OwnedObservationWindow:
        try:
            self.start()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def _child(title: str, palette: str) -> int:
    import tkinter as tk

    root = tk.Tk()
    root.title(title)
    root.geometry("320x192+80+80")
    root.resizable(False, False)
    canvas = tk.Canvas(root, width=320, height=192, bg=PALETTES[palette], highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    marker = canvas.create_rectangle(40, 60, 65, 90, fill="#ef5a83", outline="")
    counter_text = canvas.create_text(160, 150, text="Owned raw-window fixture", fill="#ffffff")
    commands: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=64)
    distractor: Any = None
    exit_code = 0
    tick = 0

    def emit(value: object) -> None:
        sys.stdout.write(_line(value))
        sys.stdout.flush()

    def read_commands() -> None:
        try:
            while raw := sys.stdin.readline(MAX_LINE + 1):
                if len(raw) > MAX_LINE or not raw.endswith("\n"):
                    raise ValueError("owned window command exceeds its bound")
                request = json.loads(raw)
                if not isinstance(request, dict):
                    raise ValueError("owned window command must be an object")
                commands.put(request, timeout=1)
                if request.get("operation") == "close":
                    # The close command is terminal. Do not leave a daemon
                    # blocked in buffered stdin during interpreter shutdown.
                    return
        except Exception:
            traceback.print_exc(file=sys.stderr)
        finally:
            commands.put(None, timeout=1)

    def window_handle(window: Any) -> int:
        handle = int(window.winfo_id())
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            user32.GetAncestor.restype = wintypes.HWND
            handle = int(user32.GetAncestor(handle, 2) or handle)
        return handle

    def focused(window: Any) -> bool:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetForegroundWindow.restype = wintypes.HWND
            return int(user32.GetForegroundWindow() or 0) == window_handle(window)
        return root.focus_displayof() is not None

    def confirm_focus(request_id: int, window: Any, deadline: float) -> None:
        if focused(window):
            emit(
                {
                    "id": request_id,
                    "ok": True,
                    "focused": True,
                    "window_handle": window_handle(window),
                }
            )
        elif time.monotonic() >= deadline:
            emit({"id": request_id, "ok": False, "error": "owned_window_focus_not_observed"})
        else:
            root.after(20, confirm_focus, request_id, window, deadline)

    def pump() -> None:
        nonlocal distractor
        try:
            request = commands.get_nowait()
        except queue.Empty:
            root.after(20, pump)
            return
        if request is None:
            root.destroy()
            return
        identity = request.get("id")
        operation = request.get("operation")
        if type(identity) is not int or not 1 <= identity <= 64:
            emit({"id": identity, "ok": False, "error": "invalid_request_identity"})
        elif operation == "close":
            emit({"id": identity, "ok": True, "event": "closing"})
            root.destroy()
            return
        elif operation in {"focus", "lose_focus"}:
            if operation == "focus":
                if distractor is not None:
                    distractor.withdraw()
                target = root
            else:
                if distractor is None:
                    distractor = tk.Toplevel(root)
                    distractor.title(title + " — owned focus handoff")
                    distractor.geometry("200x100+500+80")
                target = distractor
            target.deiconify()
            target.lift()
            target.focus_force()
            root.after(20, confirm_focus, identity, target, time.monotonic() + 2)
        else:
            emit({"id": identity, "ok": False, "error": "unknown_fixture_command"})
        root.after(20, pump)

    def animate() -> None:
        nonlocal tick
        tick += 1
        x = 20 + (tick % 50) * 5
        canvas.coords(marker, x, 60, x + 25, 90)
        canvas.itemconfigure(counter_text, text=f"Owned raw-window fixture · {tick}")
        root.after(30, animate)

    def callback_failed(kind: Any, value: Any, trace: Any) -> None:
        nonlocal exit_code
        exit_code = 1
        traceback.print_exception(kind, value, trace, file=sys.stderr)
        root.destroy()

    root.report_callback_exception = callback_failed
    root.update_idletasks()
    root.deiconify()
    root.lift()
    root.focus_force()
    threading.Thread(target=read_commands, name="owned-window-commands", daemon=True).start()
    root.after(0, pump)
    root.after(0, animate)
    root.after(
        0,
        emit,
        {
            "id": 0,
            "ok": True,
            "event": "ready",
            "title": title,
            "palette": palette,
            "background": PALETTES[palette],
            "pid": os.getpid(),
            "window_handle": window_handle(root),
            "width": root.winfo_width(),
            "height": root.winfo_height(),
            "helper_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        },
    )
    root.mainloop()
    return exit_code


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", action="store_true", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--palette", choices=tuple(PALETTES), default="blue")
    arguments = parser.parse_args()
    raise SystemExit(_child(arguments.title, arguments.palette))
