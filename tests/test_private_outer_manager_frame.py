import hashlib
import json
import struct
import zlib
from types import SimpleNamespace

import pytest

from scripts import verify_private_carrier_entry as gate
from scripts.private_outer_installer import manager_frame as frame


def rgb_png(rows):
    def chunk(kind, data):
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    scan = b"".join(
        b"\0" + b"".join(bytes([0 if dark else 255]) * 3 for dark in row) for row in rows
    )
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", len(rows[0]), len(rows), 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(scan))
        + chunk(b"IEND", b"")
    )


@pytest.fixture
def rendered():
    rows = [bytearray(64) for _ in range(50)]
    origins = {
        "title": (3, 3),
        "new_state": (4, 8),
        "primary": (2, 15),
        "refresh": (29, 15),
        "versions": (2, 20),
        "remove": (2, 27),
        "reinstall": (12, 27),
        "details": (39, 39),
    }
    labels = {}
    for index, (name, (x, y)) in enumerate(origins.items()):
        seed = 0b10000001 | (index << 1)
        mask = bytes((seed >> i) & 1 for i in range(7, -1, -1)) + bytes([1, 0, 0, 0, 0, 0, 0, 1])
        rows[y][x : x + 8], rows[y + 1][x : x + 8] = mask[:8], mask[8:]
        labels[name] = {
            "text": name,
            "source_rect": [x, y, x + 8, y + 2],
            "seed_row": 0,
            "seed_bits_hex": hex(seed),
            "mask_sha256": hashlib.sha256(mask).hexdigest(),
        }
    return rows, {"labels": labels, "threshold": 160, "artifact": "test", "png_sha256": "test"}


def test_partial_wrong_duplicate_and_reordered_captions_are_rejected(rendered):
    rows, ref = rendered
    assert frame.complete_layout(frame.locate_text(rows, ref))
    x, y, _, _ = ref["labels"]["primary"]["source_rect"]
    # The identifying row still matches, but part of the second row is missing.
    rows[y + 1][x] = 0
    assert not frame.complete_layout(frame.locate_text(rows, ref))
    rows[y + 1][x] = 1
    rows[y + 8][x : x + 8] = rows[y][x : x + 8]
    rows[y + 9][x : x + 8] = rows[y + 1][x : x + 8]
    assert len(frame.locate_text(rows, ref)["primary"]) == 2
    unique = {k: [list(v["source_rect"])] for k, v in ref["labels"].items()}
    unique["versions"], unique["title"] = unique["title"], unique["versions"]
    assert not frame.complete_layout(unique)


def test_taskbar_and_foreign_window_overlaps_are_detected():
    assert frame.intersection([44, 51, 1024, 768], [0, 728, 1024, 768]) == [44, 728, 1024, 768]
    assert frame.intersection([44, 11, 1024, 728], [0, 728, 1024, 768]) is None
    assert frame.intersection([44, 11, 1024, 728], [100, 250, 130, 280]) == [100, 250, 130, 280]


def test_only_consecutive_uncovered_complete_frames_become_the_retained_screenshot(
    rendered, monkeypatch, tmp_path
):
    rows, ref = rendered
    refpath = tmp_path / "small-reference.json"
    refpath.write_text(json.dumps(ref))
    monkeypatch.setattr(frame, "REFERENCE", refpath)
    monkeypatch.setattr(frame.time, "sleep", lambda _: None)
    top = {"hwnd": 45, "title": gate.TITLE, "class": "TkTopLevel", "rect": [0, 0, 64, 50]}
    complete = rgb_png(rows)
    blank = rgb_png([bytearray(64) for _ in range(50)])
    assert frame.ink_rows(complete, 160) == rows
    screens = iter([blank, complete, blank, complete, complete, complete])

    def snap(child, window, path):
        raw = next(screens)
        with path.open("xb") as f:
            f.write(raw)
        return {"path": path.name, **gate.descriptor(path)}

    class View:
        def __init__(self, *_):
            self.user = SimpleNamespace(GetDpiForWindow=lambda _: 96)
            # Third full rendering is covered after its capture and cannot
            # validate the preceding frame or count toward the next pair.
            self.visible = iter([True, True, True, True, True, False, True, True, True, True])

        def current(self):
            return top

        def work_area(self):
            return top["rect"]

        def position_for_capture(self, work):
            return work

        def visibility(self, *_):
            return {"visible": next(self.visible)}

    monkeypatch.setattr(frame, "OwnedWindow", View)
    report = {}
    assert (
        frame.capture(gate, SimpleNamespace(screenshot=snap), object(), top, tmp_path, report)
        == top
    )
    assert report["manager_paint"]["qualified_sequence"] == 5
    assert (tmp_path / "manager-early.png").read_bytes() == blank
    assert (tmp_path / "manager.png").read_bytes() == complete
    assert len(report["manager_paint"]["observations"]) == 5
