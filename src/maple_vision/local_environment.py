"""Small current-host observations, separate from immutable acceptance bindings.

These counters describe the operating system's host view, not a performance
qualification, container quota, free RAM guarantee or storage reservation.
Only the configured workspace's volume is queried; paths and OS error messages
are not returned to the browser.
"""

import ctypes
import os
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _reading(
    value: int | None,
    source: str,
    *,
    unavailable_reason: str | None = None,
    byte_count: bool = False,
) -> dict[str, Any]:
    return {
        # Decimal byte strings preserve even large volume counters in JavaScript.
        "value": str(value) if byte_count and value is not None else value,
        "source": source,
        "unavailable_reason": unavailable_reason,
    }


def _positive(value: object) -> int:
    if type(value) is not int or not 0 < value < 2**64:
        raise ValueError("invalid positive host counter")
    return value


def _windows_physical_memory() -> int:
    class MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("length", ctypes.c_uint32),
            ("memory_load", ctypes.c_uint32),
            ("total_physical", ctypes.c_uint64),
            ("available_physical", ctypes.c_uint64),
            ("total_page_file", ctypes.c_uint64),
            ("available_page_file", ctypes.c_uint64),
            ("total_virtual", ctypes.c_uint64),
            ("available_virtual", ctypes.c_uint64),
            ("available_extended_virtual", ctypes.c_uint64),
        ]

    kernel = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    read = kernel.GlobalMemoryStatusEx
    read.argtypes = [ctypes.POINTER(MemoryStatus)]
    read.restype = ctypes.c_int
    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not read(ctypes.byref(status)):
        raise OSError("physical memory counter unavailable")
    return _positive(status.total_physical)


def observe_local_resources(workspace: Path) -> dict[str, Any]:
    """Read CPU, RAM total and workspace-volume free space once, without writes."""
    observed_at = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    cpu_source = "os.cpu_count"
    try:
        logical_cpus = _positive(os.cpu_count())
        # A bounded count remains exactly representable for the browser.
        if logical_cpus > 1_000_000:
            raise ValueError("logical CPU count exceeds observation bound")
        cpu = _reading(logical_cpus, cpu_source)
    except (OSError, ValueError):
        cpu = _reading(None, cpu_source, unavailable_reason="counter_unavailable")

    memory_source = "unavailable"
    try:
        if sys.platform == "win32":
            memory_source = "windows:GlobalMemoryStatusEx.ullTotalPhys"
            memory_bytes = _windows_physical_memory()
        elif sys.platform.startswith("linux"):
            memory_source = "linux:sysconf.SC_PHYS_PAGES*SC_PAGE_SIZE"
            memory_bytes = _positive(os.sysconf("SC_PHYS_PAGES")) * _positive(
                os.sysconf("SC_PAGE_SIZE")
            )
        else:
            memory_bytes = None
        memory = _reading(
            _positive(memory_bytes) if memory_bytes is not None else None,
            memory_source,
            unavailable_reason="unsupported_platform" if memory_bytes is None else None,
            byte_count=True,
        )
    except (AttributeError, OSError, ValueError):
        memory = _reading(None, memory_source, unavailable_reason="counter_unavailable")

    storage_source = "shutil.disk_usage(active_workspace).free"
    try:
        free_bytes = shutil.disk_usage(workspace).free
        if type(free_bytes) is not int or not 0 <= free_bytes < 2**64:
            raise ValueError("invalid free space counter")
        storage = _reading(free_bytes, storage_source, byte_count=True)
    except (OSError, ValueError):
        storage = _reading(None, storage_source, unavailable_reason="counter_unavailable")

    return {
        "observed_at_utc": observed_at,
        "scope": "workbench_host_snapshot_not_compatibility_or_reservation",
        "logical_cpu_count": cpu,
        "physical_memory_total_bytes": memory,
        "workspace_free_bytes": storage,
    }
