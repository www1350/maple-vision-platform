"""Developer readback of a saved .lnk via Unicode Shell APIs on Windows."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import sys
import uuid
from pathlib import Path


def read_link(link: Path) -> dict[str, str]:
    if os.name != "nt":
        raise ValueError("Windows Shell required")
    ole = ctypes.OleDLL("ole32")
    pobj = ctypes.c_void_p
    guid = ctypes.c_ubyte * 16

    def iid(value: str):
        return guid.from_buffer_copy(uuid.UUID(value).bytes_le)

    def method(obj, slot, *args):
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(pobj))).contents
        return ctypes.WINFUNCTYPE(ctypes.c_long, pobj, *args)(table[slot])

    def check(code, operation):
        if code < 0:
            raise OSError(f"{operation}: HRESULT 0x{code & 0xFFFFFFFF:08x}")

    cls = iid("00021401-0000-0000-c000-000000000046")
    shell_iid = iid("000214f9-0000-0000-c000-000000000046")
    file_iid = iid("0000010b-0000-0000-c000-000000000046")
    ole.CoInitializeEx.argtypes = [pobj, ctypes.c_ulong]
    ole.CoCreateInstance.argtypes = [
        ctypes.POINTER(guid),
        pobj,
        ctypes.c_ulong,
        ctypes.POINTER(guid),
        ctypes.POINTER(pobj),
    ]
    check(ole.CoInitializeEx(None, 2), "CoInitializeEx")
    shell, file = pobj(), pobj()
    try:
        check(
            ole.CoCreateInstance(
                ctypes.byref(cls), None, 1, ctypes.byref(shell_iid), ctypes.byref(shell)
            ),
            "CoCreateInstance",
        )
        check(
            method(shell, 0, ctypes.POINTER(guid), ctypes.POINTER(pobj))(
                shell, ctypes.byref(file_iid), ctypes.byref(file)
            ),
            "QueryInterface(IPersistFile)",
        )
        check(
            method(file, 5, ctypes.c_wchar_p, ctypes.c_ulong)(file, str(link), 0),
            "IPersistFile.Load",
        )
        fields = {}
        for name, slot in (("target", 3), ("working_directory", 8), ("arguments", 10)):
            buf = ctypes.create_unicode_buffer(32768)
            if slot == 3:
                result = method(shell, slot, ctypes.c_wchar_p, ctypes.c_int, pobj, ctypes.c_ulong)(
                    shell, buf, len(buf), None, 0
                )
            else:
                result = method(shell, slot, ctypes.c_wchar_p, ctypes.c_int)(shell, buf, len(buf))
            check(result, f"IShellLinkW.Get({name})")
            fields[name] = buf.value
        return fields
    finally:
        for obj in (file, shell):
            if obj:
                method(obj, 2)(obj)
        ole.CoUninitialize()


def same_bound_path(observed: str, expected: Path) -> bool:
    if not observed or not os.path.isabs(observed):
        return False
    try:
        return Path(observed).samefile(expected) and os.path.normcase(
            os.path.realpath(observed)
        ) == os.path.normcase(os.path.realpath(expected))
    except OSError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("link", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--observe", action="store_true")
    args = parser.parse_args()
    original = args.link.read_bytes()
    if not 76 <= len(original) <= 1024 * 1024:
        raise ValueError("unexpected Shell link size")
    fields = read_link(args.link)
    if args.link.read_bytes() != original:
        raise ValueError("Shell link changed during readback")
    report = {
        "reader": "IPersistFile.Load + IShellLinkW.GetPath/GetWorkingDirectory/GetArguments",
        "link": str(args.link),
        "link_sha256": hashlib.sha256(original).hexdigest(),
        "fields": fields,
        "expected_target": str(args.target),
        "expected_working_directory": str(args.directory),
        "target_bound": same_bound_path(fields["target"], args.target),
        "working_directory_bound": same_bound_path(fields["working_directory"], args.directory),
        "arguments_match": fields["arguments"] == "",
    }
    report["passed"] = all(
        report[k] for k in ("target_bound", "working_directory_bound", "arguments_match")
    )
    output = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(output)
    print(output)
    return 0 if report["passed"] or args.observe else 1


if __name__ == "__main__":
    sys.exit(main())
