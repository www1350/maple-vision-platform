"""Current-host counter semantics, unavailable values and native API execution."""

import ctypes
import json
import os
import sys
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from maple_vision import local_environment as environment


def test_cpu_memory_and_disk_have_separate_sources_and_exact_byte_values(tmp_path, monkeypatch):
    monkeypatch.setattr(environment.os, "cpu_count", lambda: 12)
    monkeypatch.setattr(environment.sys, "platform", "linux")
    counters = {"SC_PHYS_PAGES": 2**22, "SC_PAGE_SIZE": 4096}
    monkeypatch.setattr(environment.os, "sysconf", counters.__getitem__, raising=False)
    paths = []

    def disk(path):
        paths.append(path)
        return SimpleNamespace(free=2**63 + 37)

    monkeypatch.setattr(environment.shutil, "disk_usage", disk)
    before = datetime.now(UTC)
    card = environment.observe_local_resources(tmp_path)
    after = datetime.now(UTC)
    observed = datetime.fromisoformat(card["observed_at_utc"])
    assert before.timestamp() - 0.001 <= observed.timestamp() <= after.timestamp()
    assert card["logical_cpu_count"]["value"] == 12
    assert card["physical_memory_total_bytes"]["value"] == "17179869184"
    assert card["workspace_free_bytes"]["value"] == "9223372036854775845"
    assert paths == [tmp_path]
    assert all(
        card[name]["unavailable_reason"] is None
        for name in ("logical_cpu_count", "physical_memory_total_bytes", "workspace_free_bytes")
    )
    assert str(tmp_path) not in json.dumps(card)


@pytest.mark.parametrize("value", [None, 0, -1, True, 1.5, 1_000_001])
def test_invalid_cpu_count_is_unknown_not_zero(tmp_path, monkeypatch, value):
    monkeypatch.setattr(environment.os, "cpu_count", lambda: value)
    result = environment.observe_local_resources(tmp_path)["logical_cpu_count"]
    assert result["value"] is None
    assert result["unavailable_reason"] == "counter_unavailable"


@pytest.mark.parametrize("value", [0, -1, True, None, 2**64])
def test_invalid_physical_memory_counter_is_unknown(tmp_path, monkeypatch, value):
    monkeypatch.setattr(environment.sys, "platform", "linux")
    monkeypatch.setattr(environment.os, "sysconf", lambda _: value, raising=False)
    result = environment.observe_local_resources(tmp_path)["physical_memory_total_bytes"]
    assert result["value"] is None
    assert result["unavailable_reason"] == "counter_unavailable"


def test_unsupported_memory_platform_does_not_invent_or_call_a_system_probe(tmp_path, monkeypatch):
    monkeypatch.setattr(environment.sys, "platform", "unimplemented-host")

    def forbidden(*args):
        pytest.fail("unsupported platform invoked a physical memory API")

    monkeypatch.setattr(environment, "_windows_physical_memory", forbidden)
    monkeypatch.setattr(environment.os, "sysconf", forbidden, raising=False)
    card = environment.observe_local_resources(tmp_path)
    assert card["physical_memory_total_bytes"] == {
        "value": None,
        "source": "unavailable",
        "unavailable_reason": "unsupported_platform",
    }
    assert card["workspace_free_bytes"]["value"] is not None


def test_os_errors_are_independent_and_do_not_expose_private_error_text(tmp_path, monkeypatch):
    def unavailable(*args):
        raise OSError("PRIVATE host path or platform detail")

    monkeypatch.setattr(environment.sys, "platform", "linux")
    monkeypatch.setattr(environment.os, "cpu_count", unavailable)
    monkeypatch.setattr(environment.os, "sysconf", unavailable, raising=False)
    monkeypatch.setattr(environment.shutil, "disk_usage", unavailable)
    card = environment.observe_local_resources(tmp_path)
    for name in ("logical_cpu_count", "physical_memory_total_bytes", "workspace_free_bytes"):
        assert card[name]["value"] is None
        assert card[name]["unavailable_reason"] == "counter_unavailable"
    assert "PRIVATE" not in json.dumps(card)


@pytest.mark.parametrize("value", [-1, True, 1.5, None, 2**64])
def test_invalid_disk_counter_is_unknown(tmp_path, monkeypatch, value):
    monkeypatch.setattr(environment.shutil, "disk_usage", lambda _: SimpleNamespace(free=value))
    result = environment.observe_local_resources(tmp_path)["workspace_free_bytes"]
    assert result["value"] is None and result["unavailable_reason"] == "counter_unavailable"


def test_full_disk_is_measured_zero_not_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(environment.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    result = environment.observe_local_resources(tmp_path)["workspace_free_bytes"]
    assert result["value"] == "0" and result["unavailable_reason"] is None


@pytest.mark.parametrize("native_result", [0, 1])
def test_windows_memory_structure_and_failure_result(tmp_path, monkeypatch, native_result):
    calls = []

    class NativeMemory:
        def __call__(self, pointer):
            calls.append(pointer._obj.length)
            pointer._obj.total_physical = 24 * 1024**3
            return native_result

    native = NativeMemory()

    def load(name, **kwargs):
        assert name == "kernel32" and kwargs == {"use_last_error": True}
        return SimpleNamespace(GlobalMemoryStatusEx=native)

    monkeypatch.setattr(environment.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WinDLL", load, raising=False)
    result = environment.observe_local_resources(tmp_path)["physical_memory_total_bytes"]
    assert calls == [64]
    assert native.restype is ctypes.c_int
    assert len(native.argtypes) == 1
    assert result["source"] == "windows:GlobalMemoryStatusEx.ullTotalPhys"
    assert result["value"] == (str(24 * 1024**3) if native_result else None)
    assert result["unavailable_reason"] == (None if native_result else "counter_unavailable")


@pytest.mark.skipif(sys.platform not in {"win32", "linux"}, reason="native Windows/Linux counters")
def test_actual_native_host_counters_without_mocking(tmp_path):
    card = environment.observe_local_resources(tmp_path)
    assert card["logical_cpu_count"]["value"] == os.cpu_count()
    assert int(card["physical_memory_total_bytes"]["value"]) > 0
    assert int(card["workspace_free_bytes"]["value"]) >= 0
    expected_source = (
        "windows:GlobalMemoryStatusEx.ullTotalPhys"
        if sys.platform == "win32"
        else "linux:sysconf.SC_PHYS_PAGES*SC_PAGE_SIZE"
    )
    assert card["physical_memory_total_bytes"]["source"] == expected_source
    for name in ("logical_cpu_count", "physical_memory_total_bytes", "workspace_free_bytes"):
        assert card[name]["unavailable_reason"] is None
