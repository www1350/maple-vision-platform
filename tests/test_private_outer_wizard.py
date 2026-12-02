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
