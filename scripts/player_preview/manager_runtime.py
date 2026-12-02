"""Trusted installers and owned child handles for the independent version manager."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import sqlite3
import stat
import struct
import subprocess
import sys
import threading
import time
import zipfile
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from manager_programs import (
    begin_installation_ownership,
    complete_installation_ownership,
    program_status,
)
from preview_common import clean_environment, file_hash, read_json, regular_file, verify_bundle

if TYPE_CHECKING:
    from manager_private_installation import PrivateInstallation

MAX_MESSAGE = 128 * 1024
MAX_INSTALL_SECONDS = 600
PRIVATE_RUNTIME_MARKER = "private-runtime-binding.json"


class ManagerConflict(ValueError):
    """A specific reviewed version, generation, or instance no longer matches."""


class ManagerBusy(ManagerConflict):
    """An owned instance still has admitted requests or queued/running jobs."""


class ManagerFailure(RuntimeError):
    """An attempted phase failed; its earlier successful facts remain recorded."""


class OwnedLaunchFailure(ManagerFailure):
    """Construction created a real child before its private handshake failed."""

    def __init__(self, owner: OwnedProcess) -> None:
        super().__init__("owned child configuration failed after process creation")
        self.owner = owner
        self.process_started = True
        self.process_exited = owner.process.poll() is not None


def canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def safe_directory(path: Path, *, create: bool = False) -> Path:
    """Check every ancestor before creating or using a managed local directory."""
    path = Path(path).absolute()
    if ".." in path.parts:
        raise ManagerConflict("runtime directory must not contain parent traversal")

    def inspect(allow_missing: bool) -> None:
        for candidate in reversed((path, *path.parents)):
            try:
                info = candidate.lstat()
            except FileNotFoundError:
                if allow_missing:
                    continue
                raise ManagerConflict("managed runtime directory is missing") from None
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise ManagerConflict("runtime paths cannot cross links or reparse points")
            if not stat.S_ISDIR(info.st_mode):
                raise ManagerConflict("managed runtime ancestor is not a directory")

    inspect(create)
    if create:
        path.mkdir(parents=True, exist_ok=True)
        inspect(False)
    return path


def safe_runtime_file(path: Path, *, missing: bool = False) -> Path:
    safe_directory(path.parent)
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing:
            return path
        raise ManagerConflict("managed runtime file is missing") from None
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or getattr(info, "st_file_attributes", 0) & 0x400
    ):
        raise ManagerConflict("runtime files cannot be links or reparse points")
    return path


def write_new(path: Path, value: object) -> None:
    safe_runtime_file(path, missing=True)
    raw = canonical(value) + b"\n"
    with Path(path).open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _windows_python_launch(python: Path, environment: dict[str, str]) -> Path:
    """Bypass only a verified venv redirector, retaining the exact owned PID.

    CPython 3.12's Windows multiprocessing launcher uses the same base-runtime
    plus __PYVENV_LAUNCHER__ mechanism. The venv's configuration must identify
    this manager's actual base runtime; arbitrary configured executables are
    never selected. Normal package/environment handshake checks still apply.
    """
    python = safe_runtime_file(Path(python).absolute())
    base_value = getattr(sys, "_base_executable", None)
    if not isinstance(base_value, str) or not Path(base_value).is_absolute():
        raise ManagerConflict("the current Python base executable is not verifiable")
    base = safe_runtime_file(Path(base_value))
    environment.pop("__PYVENV_LAUNCHER__", None)
    if python.samefile(base):
        return base
    if python.name != "python.exe" or python.parent.name != "Scripts":
        raise ManagerConflict("the managed Windows interpreter is not a supported venv path")
    configuration = safe_runtime_file(python.parent.parent / "pyvenv.cfg")

    def file_stamp(info: os.stat_result) -> tuple[int, int, int, int]:
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

    before = configuration.stat()
    with configuration.open("rb") as stream:
        if file_stamp(os.fstat(stream.fileno())) != file_stamp(before):
            raise ManagerConflict("the opened managed venv configuration differs from its path")
        raw = stream.read(32 * 1024 + 1)
        if file_stamp(os.fstat(stream.fileno())) != file_stamp(before):
            raise ManagerConflict("the opened managed venv configuration changed during reading")
    after = safe_runtime_file(configuration).stat()
    if (
        len(raw) > 32 * 1024
        or len(raw) != before.st_size
        or file_stamp(before) != file_stamp(after)
    ):
        raise ManagerConflict("the managed venv configuration changed or exceeds its budget")
    values: dict[str, str] = {}
    for line in raw.decode("utf-8").splitlines():
        if not line.strip():
            continue
        key, separator, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not separator or not key or key in values:
            raise ManagerConflict("the managed venv configuration is ambiguous")
        values[key] = value
    if not {"home", "executable", "version", "include-system-site-packages"} <= values.keys():
        raise ManagerConflict("the managed venv configuration omits its base-runtime identity")
    version = values["version"].split(".")
    if (
        len(version) != 3
        or any(not part.isdecimal() for part in version)
        or tuple(map(int, version[:2])) != sys.version_info[:2]
        or values["include-system-site-packages"] != "false"
    ):
        raise ManagerConflict("the managed venv has an incompatible runtime or isolation policy")
    home, executable = Path(values["home"]), Path(values["executable"])
    if not home.is_absolute() or not executable.is_absolute():
        raise ManagerConflict("the managed venv base paths must be absolute")
    if not safe_directory(home).samefile(base.parent) or not safe_runtime_file(executable).samefile(
        base
    ):
        raise ManagerConflict("the managed venv belongs to another base interpreter")
    environment["__PYVENV_LAUNCHER__"] = str(python)
    return base


def owned_python_launch(python: Path, runner: Path) -> tuple[list[str], dict[str, str]]:
    """Return a direct owned-process launch with the intended isolated venv."""
    environment = clean_environment()
    environment.pop("__PYVENV_LAUNCHER__", None)
    executable = _windows_python_launch(python, environment) if os.name == "nt" else Path(python)
    # -I ignores PYTHONDONTWRITEBYTECODE, so enforce -B on the command line.
    return [str(executable), "-I", "-B", str(runner)], environment


def environment_python(bundle: Path) -> Path:
    return Path(bundle) / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def checked_environment(bundle: Path, *, required: bool) -> Path:
    python = environment_python(Path(bundle).absolute())
    for candidate in reversed((python, *python.parents)):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            if required:
                raise ValueError("release environment is missing") from None
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("release environment cannot traverse links or reparse points")
        if candidate != python and not stat.S_ISDIR(info.st_mode):
            raise ValueError("release environment parent is not a directory")
        if candidate == python and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise ValueError("release interpreter must be its own regular copy")
    return python


def pinned_dependencies(bundle: Path) -> list[str]:
    """Translate only the three fixed pin files, never arbitrary pip options."""
    files = {
        name: regular_file(bundle, name).read_text(encoding="utf-8")
        for name in (
            "requirements-player.txt",
            "requirements-runtime.txt",
            "requirements-workbench.txt",
        )
    }
    visited: set[str] = set()
    visiting: set[str] = set()
    pins: dict[str, str] = {}

    def visit(name: str) -> None:
        if name in visiting:
            raise ValueError("dependency pin files contain a cycle")
        if name in visited:
            return
        visiting.add(name)
        for line in files[name].splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("-r "):
                child = line[3:].strip()
                if child not in files:
                    raise ValueError("dependency includes an unapproved file")
                visit(child)
                continue
            match = re.fullmatch(
                r"([A-Za-z0-9][A-Za-z0-9_.-]*)==([0-9]+(?:\.[0-9]+)*(?:[A-Za-z0-9.]*)?)", line
            )
            if not match:
                raise ValueError("dependencies must be exact package==version pins")
            package_name = re.sub(r"[-_.]+", "-", match[1]).lower()
            if package_name in pins and pins[package_name] != match[2]:
                raise ValueError("dependency pin versions disagree")
            pins[package_name] = match[2]
        visiting.remove(name)
        visited.add(name)

    visit("requirements-player.txt")
    if (
        visited != set(files)
        or not {"numpy", "pillow", "fastapi", "uvicorn", "typing-extensions"} <= pins.keys()
    ):
        raise ValueError("dependency pins omit required runtime components")
    if {"torch", "torchvision", "ultralytics", "onnxruntime"} & pins.keys():
        raise ValueError("the managed preview does not install model or training runtimes")
    return [f"{name}=={version}" for name, version in sorted(pins.items())]


def expected_identity(bundle: Path, release: dict[str, Any]) -> dict[str, Any]:
    checked_environment(bundle, required=False)
    manifest = verify_bundle(bundle)
    for name in ("package", "source_checkout"):
        if canonical(manifest[name]) != canonical(release[name]):
            raise ManagerConflict("registered release differs from its actual bundle")
    records: list[dict[str, Any]] = []
    total = 0
    with zipfile.ZipFile(regular_file(bundle, manifest["package"]["wheel"])) as archive:
        names = set()
        for entry in sorted(archive.infolist(), key=lambda item: item.filename):
            if not entry.filename.startswith("maple_vision/") or entry.is_dir():
                continue
            if entry.filename in names or ".." in Path(entry.filename).parts:
                raise ValueError("wheel package paths are not unique and relative")
            names.add(entry.filename)
            if entry.file_size > 4 * 1024 * 1024 or len(records) >= 2048:
                raise ValueError("wheel package inventory exceeds its budget")
            raw = archive.read(entry)
            total += len(raw)
            if total > 64 * 1024 * 1024:
                raise ValueError("wheel package bytes exceed their budget")
            records.append(
                {
                    "path": entry.filename,
                    "bytes": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
            )
    if "maple_vision/__init__.py" not in names:
        raise ValueError("wheel is missing its package entrypoint")
    return {
        "version": release["package"]["version"],
        "package_tree_sha256": hashlib.sha256(canonical(records)).hexdigest(),
        "package_files": len(records),
        "prefix": str((Path(bundle) / ".venv").resolve()),
        "python": str(environment_python(bundle).absolute()),
        "runner_sha256": file_hash(Path(__file__).with_name("managed_server.py")),
    }


def check_identity(actual: object, expected: dict[str, Any]) -> None:
    if not isinstance(actual, dict):
        raise ManagerConflict("managed child omitted its actual installed identity")
    for key, value in expected.items():
        if canonical(actual.get(key)) != canonical(value):
            raise ManagerConflict("managed child identity differs: " + key)
    module = actual.get("module")
    if not isinstance(module, str) or not Path(module).is_relative_to(Path(expected["prefix"])):
        raise ManagerConflict("managed child imported a package outside its own environment")


def installation_state(bundle: Path, release: dict[str, Any]) -> str:
    receipt = Path(bundle) / "installation.json"
    if receipt.exists():
        value = read_json(receipt)
        if (
            value.get("installed") is not True
            or canonical(value.get("package")) != canonical(release["package"])
            or canonical(value.get("source_checkout")) != canonical(release["source_checkout"])
        ):
            raise ManagerConflict("installation receipt belongs to another release")
        checked_environment(bundle, required=True)
        if (Path(bundle) / "manager-install-failure.json").exists():
            return "failed"
        return "installed"
    if (Path(bundle) / ".venv").exists() or (
        Path(bundle) / "manager-install-failure.json"
    ).exists():
        return "failed"
    return "not_installed"


def checked_program_ownership(bundle: Path, release: dict[str, Any]) -> None:
    value = program_status(bundle, release)
    if value["state"] == "installed":
        return
    if value["state"] == "unsupported" and not any(
        (bundle / name).exists() or (bundle / name).is_symlink()
        for name in (
            "program-installation-claim.json",
            "program-ownership.json",
            "program-maintenance.sqlite",
            "program-maintenance.lock",
            "program-removals",
        )
    ):
        # This retains the old, explicitly unsupported-for-removal install
        # contract; it does not seal or broaden that environment's ownership.
        return
    raise ManagerConflict("程序所有权不完整、已经移除或实际文件改变，不能执行该环境。")


class OwnedProcess:
    def __init__(
        self,
        python: Path,
        runner: Path,
        configuration: dict[str, Any],
        directory: Path,
        *,
        timeout: float = 45,
    ) -> None:
        self.directory = safe_directory(Path(directory))
        self.timeout = timeout
        self.token = secrets.token_hex(32)
        self.configuration = {**configuration, "token": self.token}
        self.messages: queue.Queue[dict[str, Any] | BaseException | None] = queue.Queue()
        self.pending: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.events: list[dict[str, Any]] = []
        self.log = (self.directory / "child.log").open("xb")
        try:
            command, environment = owned_python_launch(python, runner)
            self.process = subprocess.Popen(
                command,
                cwd=self.directory,
                env=environment,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self.log,
                text=True,
                encoding="utf-8",
                errors="strict",
                bufsize=1,
            )
        except BaseException:
            self.log.close()
            raise
        self.reader = threading.Thread(
            target=self._read, name="maple-manager-child-reader", daemon=True
        )
        try:
            self.reader.start()
            self._send(self.configuration)
        except BaseException as exc:
            # The constructor still owns the actual handle. Its caller has not
            # received self yet and must not equate that with no child creation.
            try:
                self.abort_failed_start()
            finally:
                raise OwnedLaunchFailure(self) from exc

    def _read(self) -> None:
        try:
            assert self.process.stdout is not None
            while True:
                raw = self.process.stdout.readline(MAX_MESSAGE + 1)
                if not raw:
                    self.messages.put(None)
                    return
                if len(raw) > MAX_MESSAGE or not raw.endswith("\n"):
                    raise ManagerConflict("child exceeded the private response budget")
                value = json.loads(raw)
                if (
                    not isinstance(value, dict)
                    or not isinstance(value.get("token"), str)
                    or not hmac.compare_digest(value["token"], self.token)
                ):
                    raise ManagerConflict("child private handshake authentication failed")
                value.pop("token")
                self.messages.put(value)
        except BaseException as exc:
            self.messages.put(exc)

    def _send(self, value: dict[str, Any]) -> None:
        raw = canonical(value).decode() + "\n"
        if len(raw.encode()) > MAX_MESSAGE:
            raise ValueError("private command exceeds its byte limit")
        if self.process.poll() is not None or self.process.stdin is None:
            raise ManagerFailure("owned child is no longer running")
        self.process.stdin.write(raw)
        self.process.stdin.flush()

    def wait_event(
        self, event: str, request_id: str | None = None, timeout: float | None = None
    ) -> dict[str, Any]:
        for index, item in enumerate(self.pending):
            if item.get("event") == event and (
                request_id is None or item.get("request_id") == request_id
            ):
                return self.pending.pop(index)
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ManagerFailure(
                    "owned child did not complete " + event + " before its deadline"
                )
            try:
                value = self.messages.get(timeout=remaining)
            except queue.Empty:
                raise ManagerFailure("owned child response timed out") from None
            if value is None:
                raise ManagerFailure("owned child closed its private pipe before " + event)
            if isinstance(value, BaseException):
                raise ManagerConflict("owned child private response is invalid") from value
            self.events.append(value)
            if value.get("event") == "failed":
                raise ManagerFailure("owned child failed: " + str(value.get("error_code")))
            if value.get("event") == event and (
                request_id is None or value.get("request_id") == request_id
            ):
                return value
            if value.get("event") == "response":
                raise ManagerConflict("owned child response belongs to another request")
            if len(self.pending) >= 16:
                raise ManagerConflict("owned child returned too many unmatched events")
            self.pending.append(value)

    def command(self, action: str) -> dict[str, Any]:
        with self.lock:
            identity = uuid4().hex
            self._send({"token": self.token, "request_id": identity, "action": action})
            return self.wait_event("response", identity)

    def finish(self) -> None:
        for stream in (self.process.stdin, self.process.stdout):
            if stream is not None:
                stream.close()
        self.log.close()

    def abort_failed_start(self) -> None:
        # This is explicitly a failed-start cleanup of our Popen handle. It is
        # never emitted as successful normal shutdown or a snapshot prerequisite.
        if self.process.poll() is None:
            if self.process.stdin is not None:
                self.process.stdin.close()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=5)
        self.finish()


class RuntimeController:
    def __init__(
        self,
        root: Path,
        *,
        timeout: float = 45,
        private_installation: PrivateInstallation | None = None,
    ) -> None:
        if private_installation is not None:
            # Old schema-1 bundles have no private-runtime helper and keep the
            # legacy mode. Import the extra contract only for explicit opt-in.
            from manager_private_installation import PrivateInstallation

            if not isinstance(private_installation, PrivateInstallation):
                raise ManagerConflict("private installation mode requires a verified binding")
            private_installation.preflight_controller_root(Path(root))
        self.root = safe_directory(Path(root), create=True)
        marker = self.root / PRIVATE_RUNTIME_MARKER
        if private_installation is None:
            if marker.exists() or marker.is_symlink():
                raise ManagerConflict("this controller requires its explicit private runtime mode")
        else:
            private_installation.bind_controller_root(self.root)
        self.private_installation = private_installation
        info = self.root.stat()
        self._root_identity = (info.st_dev, info.st_ino)
        self.timeout = timeout
        self.child: OwnedProcess | None = None
        self.ready: dict[str, Any] | None = None
        self.last_exit: dict[str, Any] | None = None
        self.runner = Path(__file__).with_name("managed_server.py").absolute()

    def _private_receipt(self, bundle: Path) -> None:
        receipt = Path(bundle) / "installation.json"
        recorded = read_json(receipt).get("private_installation") if receipt.exists() else None
        if self.private_installation is None:
            if recorded is not None:
                raise ManagerConflict(
                    "private installed environments require explicit private mode"
                )
        else:
            expected = self.private_installation.plan_binding(bundle, verify=False)
            if canonical(recorded) != canonical(expected):
                raise ManagerConflict("installed environment belongs to another installation mode")

    def _run_install_command(
        self,
        command: list[str],
        directory: Path,
        log: Any,
        *,
        environment: dict[str, str] | None = None,
    ) -> None:
        if self.private_installation is None:
            selected_environment = clean_environment()
        else:
            from manager_dependencies import offline_environment

            selected_environment = (
                offline_environment() if environment is None else dict(environment)
            )
            # Use the already proved actual base directly. A Windows venv
            # redirector must not hide the process performing pip installation.
            command = list(command)
            command[0] = str(_windows_python_launch(Path(command[0]), selected_environment))
        log.write(("Running trusted manager command: " + repr(command) + "\n").encode("utf-8"))
        log.flush()
        subprocess.run(
            command,
            cwd=directory,
            env=selected_environment,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=MAX_INSTALL_SECONDS,
            check=True,
        )

    def directory(self, path: Path, *, create: bool = False) -> Path:
        safe_directory(self.root)
        info = self.root.stat()
        if (info.st_dev, info.st_ino) != self._root_identity:
            raise ManagerConflict("managed runtime root identity changed")
        path = Path(path).absolute()
        if not path.is_relative_to(self.root):
            raise ManagerConflict("runtime directory is outside this manager")
        return safe_directory(path, create=create)

    def _once(
        self,
        mode: str,
        bundle: Path,
        release: dict[str, Any],
        directory: Path,
        **configuration: Any,
    ) -> dict[str, Any]:
        self.directory(directory)
        if self.private_installation is not None:
            self.private_installation.runtime.revalidate()
        expected = expected_identity(bundle, release)
        child = OwnedProcess(
            checked_environment(bundle, required=True),
            self.runner,
            {"mode": mode, **configuration},
            directory,
            timeout=self.timeout,
        )
        try:
            response = child.wait_event("probe" if mode == "probe" else "migration")
            check_identity(response.get("identity"), expected)
            if child.process.wait(timeout=self.timeout) != 0:
                raise ManagerFailure("installed release operation failed")
            child.finish()
            if self.private_installation is not None:
                self.private_installation.runtime.revalidate()
            return response
        except BaseException:
            child.abort_failed_start()
            raise

    def install(
        self, bundle: Path, release: dict[str, Any], operation_directory: Path
    ) -> dict[str, Any]:
        bundle, operation_directory = Path(bundle), Path(operation_directory)
        self.directory(operation_directory)
        expected_identity(bundle, release)
        state = installation_state(bundle, release)
        if state == "failed":
            raise ManagerConflict(
                "a previous environment is retained; choose an explicit new installation attempt"
            )
        if sys.version_info[:2] != (3, 12) or struct.calcsize("P") != 8:
            raise ValueError("the managed preview requires 64-bit Python 3.12")
        private_binding = None
        private_source = None
        if self.private_installation is not None:
            # All material failures occur before claiming or creating a venv.
            private_binding = self.private_installation.plan_binding(bundle)
            private_source = self.private_installation.source_for(bundle, verify=False)
        if state == "installed":
            self._private_receipt(bundle)
            checked_program_ownership(bundle, release)
            return self._once("probe", bundle, release, operation_directory)
        pins = pinned_dependencies(bundle)
        operation_id = operation_directory.parent.name
        if re.fullmatch(r"[a-f0-9]{32}", operation_id) is None:
            raise ManagerConflict("installation must belong to its recorded manager operation")
        claim = begin_installation_ownership(bundle, release, operation_id=operation_id)
        log_path = operation_directory / "install.log"
        private_phase = "installation_log_creation"
        try:
            with log_path.open("xb") as log:
                if private_source is not None:
                    assert self.private_installation is not None
                    mode = self.private_installation
                    prefix = ["-I", "-B", "-X", "utf8"]
                    private_phase = "environment_creation"
                    self._run_install_command(
                        [
                            str(mode.runtime.python),
                            *prefix,
                            "-m",
                            "venv",
                            "--copies",
                            str(bundle / ".venv"),
                        ],
                        operation_directory,
                        log,
                    )
                    private_phase = "post_environment_runtime_verification"
                    mode.runtime.revalidate()
                    private_phase = "offline_material_preparation"
                    with private_source.installation(
                        bundle=bundle,
                        python=checked_environment(bundle, required=True),
                        staging=operation_directory / "offline-inputs",
                    ) as invocation:
                        private_phase = "dependency_installation"
                        self._run_install_command(
                            list(invocation.args),
                            operation_directory,
                            log,
                            environment=dict(invocation.environment),
                        )
                        private_phase = "application_installation"
                        self._run_install_command(
                            [
                                str(environment_python(bundle)),
                                *prefix,
                                "-m",
                                "pip",
                                "--isolated",
                                "install",
                                "--no-input",
                                "--disable-pip-version-check",
                                "--no-cache-dir",
                                "--no-index",
                                "--no-deps",
                                "--only-binary=:all:",
                                str(regular_file(bundle, release["package"]["wheel"])),
                            ],
                            operation_directory,
                            log,
                        )
                        private_phase = "dependency_consistency_check"
                        self._run_install_command(
                            [
                                str(environment_python(bundle)),
                                *prefix,
                                "-m",
                                "pip",
                                "--isolated",
                                "--disable-pip-version-check",
                                "check",
                            ],
                            operation_directory,
                            log,
                        )
                        private_phase = "post_install_input_verification"
                    # No installed probe, successful receipt or activation may
                    # precede both the material-context exit and base recheck.
                    private_phase = "post_install_runtime_verification"
                    mode.runtime.revalidate()
                else:
                    commands = [
                        [
                            sys.executable,
                            "-I",
                            "-X",
                            "utf8",
                            "-m",
                            "venv",
                            "--copies",
                            str(bundle / ".venv"),
                        ],
                        [
                            str(environment_python(bundle)),
                            "-I",
                            "-X",
                            "utf8",
                            "-m",
                            "pip",
                            "install",
                            "--no-input",
                            "--disable-pip-version-check",
                            "--only-binary=:all:",
                            *pins,
                        ],
                        [
                            str(environment_python(bundle)),
                            "-I",
                            "-X",
                            "utf8",
                            "-m",
                            "pip",
                            "install",
                            "--no-input",
                            "--disable-pip-version-check",
                            "--no-index",
                            "--no-deps",
                            str(regular_file(bundle, release["package"]["wheel"])),
                        ],
                        [str(environment_python(bundle)), "-I", "-X", "utf8", "-m", "pip", "check"],
                    ]
                    for command in commands:
                        self._run_install_command(command, operation_directory, log)
            private_phase = "installed_probe"
            probe = self._once("probe", bundle, release, operation_directory)
            private_phase = "post_probe_bundle_verification"
            if canonical(verify_bundle(bundle)["package"]) != canonical(release["package"]):
                raise ManagerConflict("release bytes changed during installation")
            receipt = {
                "schema_version": 1,
                "installed": True,
                "scope": release["scope"],
                "package": release["package"],
                "source_checkout": release["source_checkout"],
                "manager_installed": True,
                "installed_identity": probe["identity"],
                "user_data_modified": False,
                "ready_for_user_acceptance": False,
            }
            if private_binding is not None:
                receipt["private_installation"] = private_binding
            private_phase = "installation_receipt"
            write_new(bundle / "installation.json", receipt)
            private_phase = "ownership_publication"
            complete_installation_ownership(bundle, release, claim, probe["identity"])
            return receipt
        except BaseException as exc:
            failure = bundle / "manager-install-failure.json"
            if not failure.exists():
                details: dict[str, Any] = {
                    "schema_version": 1,
                    "error_code": type(exc).__name__,
                    "failed_environment_retained": True,
                    "ready_for_user_acceptance": False,
                }
                if private_binding is not None:
                    environment = bundle / ".venv"
                    try:
                        info = environment.lstat()
                    except FileNotFoundError:
                        present: bool | None = False
                    except OSError:
                        present = None
                    else:
                        present = stat.S_ISDIR(info.st_mode) and not (
                            getattr(info, "st_file_attributes", 0)
                            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
                        )
                    details.update(
                        {
                            "private_installation_phase": private_phase,
                            "failed_environment_retained": present,
                        }
                    )
                write_new(
                    failure,
                    details,
                )
            raise

    def migrate(
        self, bundle: Path, release: dict[str, Any], workspace: Path, operation_directory: Path
    ) -> dict[str, Any]:
        self._private_receipt(bundle)
        checked_program_ownership(bundle, release)
        return self._once("migrate", bundle, release, operation_directory, workspace=str(workspace))

    def start(
        self, bundle: Path, release: dict[str, Any], workspace: Path, instance_directory: Path
    ) -> dict[str, Any]:
        if self.child is not None:
            raise ManagerConflict("this manager still owns a child handle")
        bundle, workspace, instance_directory = map(Path, (bundle, workspace, instance_directory))
        self.directory(instance_directory)
        self._private_receipt(bundle)
        checked_program_ownership(bundle, release)
        expected = expected_identity(bundle, release)
        instance_id = instance_directory.name
        configuration = {
            "mode": "serve",
            "bundle": str(bundle.absolute()),
            "workspace": str(workspace.absolute()),
            "instance_id": instance_id,
            "instance_directory": str(instance_directory.absolute()),
            "launch_nonce": uuid4().hex,
        }
        write_new(
            instance_directory / "launch.json",
            {"schema_version": 1, **configuration, "expected_identity": expected},
        )
        child = None
        try:
            child = OwnedProcess(
                checked_environment(bundle, required=True),
                self.runner,
                configuration,
                instance_directory,
                timeout=self.timeout,
            )
            ready = child.wait_event("ready")
            expected_fields = {
                "pid": child.process.pid,
                "instance_id": instance_id,
                "workspace": str(workspace.absolute()),
                "bundle": str(bundle.absolute()),
                "admission_open": False,
            }
            checks = {
                key: type(ready.get(key)) is type(value) and ready.get(key) == value
                for key, value in expected_fields.items()
            }
            checks["url"] = (
                isinstance(ready.get("url"), str)
                and re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}/", ready["url"]) is not None
            )
            identity_error = None
            try:
                check_identity(ready.get("identity"), expected)
            except (ValueError, TypeError, KeyError, OSError) as error:
                identity_error = error
            checks["identity"] = identity_error is None
            actual_identity = ready.get("identity")
            observed_identity = (
                {key: actual_identity.get(key) for key in (*expected, "module")}
                if isinstance(actual_identity, dict)
                else None
            )
            # Persist only explicit comparison fields, never the authenticated
            # pipe token, launch nonce, commands or arbitrary child properties.
            write_new(
                instance_directory / "startup-check.json",
                {
                    "schema_version": 1,
                    "strict_owned_pid_required": True,
                    "expected": {**expected_fields, "identity": expected},
                    "observed": {
                        **{key: ready.get(key) for key in (*expected_fields, "url")},
                        "identity": observed_identity,
                    },
                    "checks": checks,
                },
            )
            if identity_error is not None:
                raise identity_error
            if not all(checks.values()):
                raise ManagerConflict("managed startup belongs to another instance or workspace")
            if child.process.poll() is not None:
                raise ManagerFailure("managed instance exited after its startup handshake")
            self.child, self.ready = child, ready
            self.last_exit = None
            return ready
        except BaseException as exc:
            cleanup_error = None
            if child is not None:
                try:
                    child.abort_failed_start()
                except BaseException as failed_cleanup:
                    cleanup_error = failed_cleanup
            owned = child or (exc.owner if isinstance(exc, OwnedLaunchFailure) else None)
            created = owned is not None
            exited = owned is None or owned.process.poll() is not None
            if owned is not None and not exited:
                # Preserve ownership both when the constructor failed and when
                # a later handshake/identity failure could not be cleaned up.
                self.child = owned
                self.ready = {
                    "instance_id": instance_id,
                    "identity": expected,
                    "url": None,
                    "startup_unverified": True,
                }
            write_new(
                instance_directory / "failed-start.json",
                {
                    "schema_version": 1,
                    "instance_id": instance_id,
                    "launch_nonce": configuration["launch_nonce"],
                    "owned_process_exited": exited,
                    "graceful": False,
                    "was_started": created,
                },
            )
            if cleanup_error is not None:
                raise ManagerFailure("owned startup cleanup is incomplete") from cleanup_error
            raise

    def activate(self) -> dict[str, Any]:
        if self.child is None:
            raise ManagerConflict("no owned instance is ready for admission")
        answer = self.child.command("activate")
        if answer.get("state") != "running" or answer.get("admission_open") is not True:
            raise ManagerFailure("owned instance did not acknowledge admission")
        return self.status()

    def status(self) -> dict[str, Any]:
        empty: dict[str, Any] = {
            "state": "stopped",
            "url": None,
            "instance_id": None,
            "version": None,
            "busy_jobs": [],
            "inflight_requests": 0,
        }
        if self.child is None:
            return {**empty, "last_exit": self.last_exit}
        assert self.ready is not None
        if self.ready.get("startup_unverified"):
            return {
                **empty,
                "state": "failed",
                "instance_id": self.ready["instance_id"],
                "version": self.ready["identity"]["version"],
                "error_code": "owned_startup_cleanup_incomplete",
            }
        if self.child.process.poll() is not None:
            return {
                **empty,
                "state": "failed",
                "instance_id": self.ready["instance_id"],
                "version": self.ready["identity"]["version"],
                "error_code": "owned_process_exited",
            }
        answer = self.child.command("status")
        return {
            "state": "running",
            "url": self.ready["url"] if answer["admission_open"] else None,
            "instance_id": self.ready["instance_id"],
            "version": self.ready["identity"]["version"],
            "busy_jobs": answer["busy_jobs"],
            "inflight_requests": answer["inflight_requests"],
            "admission_open": answer["admission_open"],
        }

    def stop(self) -> dict[str, Any]:
        if self.child is None:
            return {"already_stopped": True, "graceful": False}
        assert self.ready is not None
        answer = self.child.command("shutdown")
        if answer.get("state") == "busy":
            raise ManagerBusy("工作台仍有正在执行/排队的任务或请求；请等待结束后重新确认。")
        if answer.get("shutdown_requested") is not True:
            raise ManagerFailure("owned instance refused normal shutdown")
        ended = self.child.wait_event("stopped")
        code = self.child.process.wait(timeout=self.timeout)
        if (
            ended.get("graceful") is not True
            or ended.get("parent_disconnected") is not False
            or code != 0
        ):
            raise ManagerFailure("owned instance did not prove a normal idle shutdown")
        receipt = {
            **ended,
            "instance_id": self.ready["instance_id"],
            "pid": self.child.process.pid,
            "exit_code": code,
            "queued_or_running_jobs": 0,
        }
        self.child.finish()
        self.child, self.ready, self.last_exit = None, None, receipt
        return receipt

    def close(self) -> None:
        if self.child is not None:
            raise ManagerBusy("请先正常停止此管理器启动的工作台；关闭管理器不会强制结束它。")

    def release_exited_handle(self) -> None:
        """Release an observed dead own handle, never call it a normal stop."""
        if self.child is not None:
            if self.child.process.poll() is None:
                raise ManagerBusy("the owned process is still alive")
            self.child.finish()
            self.child, self.ready = None, None

    @staticmethod
    def recovered_exit(instance_directory: Path) -> dict[str, Any] | None:
        """Only consume a bound saved exit; absent locks alone prove nothing."""
        directory = Path(instance_directory)
        safe_directory(directory)
        if not (directory / "launch.json").exists():
            return {"state": "not_launched", "graceful": False}
        launch = read_json(safe_runtime_file(directory / "launch.json"), maximum=MAX_MESSAGE)
        if launch.get("instance_id") != directory.name:
            raise ManagerConflict("saved runtime launch identity changed")
        for name, state in (("exit.json", "exited"), ("failed-start.json", "failed")):
            if not (directory / name).exists():
                continue
            ended = read_json(safe_runtime_file(directory / name), maximum=MAX_MESSAGE)
            if ended.get("instance_id") != launch["instance_id"] or ended.get(
                "launch_nonce"
            ) != launch.get("launch_nonce"):
                raise ManagerConflict("saved runtime exit belongs to another launch")
            if state == "exited":
                check_identity(ended.get("identity"), launch["expected_identity"])
                if any(ended.get(key) != launch[key] for key in ("workspace", "bundle")):
                    raise ManagerConflict("saved runtime exit belongs to another generation")
            elif ended.get("owned_process_exited") is not True:
                continue
            if RuntimeController.orphan_pending(directory):
                return None
            return {"state": state, **ended}
        return None

    @staticmethod
    def orphan_pending(instance_directory: Path) -> bool:
        directory = safe_directory(Path(instance_directory))
        lock = directory / "owner.sqlite"
        for path in (
            lock,
            Path(str(lock) + "-journal"),
            Path(str(lock) + "-wal"),
            Path(str(lock) + "-shm"),
        ):
            safe_runtime_file(path, missing=True)
        if not lock.exists():
            return False
        try:
            with closing(sqlite3.connect(lock, timeout=0)) as connection:
                connection.execute("BEGIN EXCLUSIVE")
                connection.rollback()
        except sqlite3.OperationalError:
            return True
        return False
