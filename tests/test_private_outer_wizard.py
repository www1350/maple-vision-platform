import pytest

from scripts.private_outer_installer.verify_wizard import NAME, matches


@pytest.mark.parametrize(
    ("stage", "label", "button", "allowed"),
    [
        ("welcome", f"欢迎使用 {NAME} 安装程序", "安装(&I)", True),
        ("welcome", f"欢迎使用 {NAME} 安装程序", "下一步(&N) >", True),
        ("finish", f"{NAME} 安装程序结束", "完成(&F)", True),
        ("welcome", f"欢迎使用 {NAME} 安装程序", "取消(&C)", False),
        ("welcome", f"欢迎使用 {NAME} 卸载程序", "安装(&I)", False),
        ("finish", f"欢迎使用 {NAME} 安装程序", "完成(&F)", False),
        ("finish", f"{NAME} 安装程序结束", None, False),
    ],
)
def test_only_named_wizard_pages_with_their_own_action_match(stage, label, button, allowed):
    page = {
        "visible_labels": [{"class": "Static", "text": label}],
        "primary": {"text": button} if button else None,
    }
    assert matches(stage, page) is allowed


def test_wizard_text_requires_ink_inside_both_observed_control_rectangles():
    import struct
    import zlib

    from scripts.private_outer_installer.verify_wizard import text_pixels

    def chunk(kind, data):
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    # The left half contains dark pixels from a wizard illustration. The
    # blank title and the painted body have their own distinct label bounds.
    black, white = bytes(3), bytes([255]) * 3
    scanlines = b"\0" + black * 3 + white * 3 + b"\0" + black * 3 + white + black * 2
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 6, 2, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(scanlines))
        + chunk(b"IEND", b"")
    )
    window = [40, 60, 46, 62]
    assert text_pixels(png, window, {"title": [43, 60, 46, 61], "body": [43, 61, 46, 62]}) == {
        "title": 0,
        "body": 2,
    }
    with pytest.raises(AssertionError, match="clipped"):
        text_pixels(png, window, {"body": [43, 61, 47, 62]})
