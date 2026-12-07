from unittest.mock import MagicMock

from src.automation.facebook.actions.discussion_group import _is_system_button
from src.automation.facebook.actions.single_listing import select_random_group_with_exclusion


def test_is_system_button_excludes_create_group_variants():
    system_cases = [
        ("Tạo nhóm", "Tạo nhóm"),
        ("Tạo nhóm", ""),
        ("", "Tạo nhóm, Nút"),
        ("", "Tạo nhóm Button"),
        ("", "Tạo nhómButton"),
        ("Tạo nhóm mới", ""),
        ("Create group", "Create group"),
        ("", "Create a group, Button"),
        ("Create new group", ""),
        ("Crear grupo", ""),
        ("Créer un groupe", ""),
        ("Gruppe erstellen", ""),
        ("Crea gruppo", ""),
        ("Buat grup", ""),
        ("สร้างกลุ่ม", ""),
        ("グループを作成", ""),
        ("그룹 만들기", ""),
        ("创建小组", ""),
        ("建立社團", ""),
        ("Создать группу", ""),
        ("Grup oluştur", ""),
        ("Xem tất cả lời mời", ""),
        ("", "Xem tất cả lời mời, Nút"),
        ("See all invites", "See all invites, Button"),
        ("Xem tất cả", ""),
        ("See all", ""),
        ("Nhóm bạn đã tham gia", ""),
        ("Tham gia", "Tham gia"),
        ("Join", "Join, Button"),
        ("Tham gia nhóm", ""),
        ("Join group", ""),
    ]
    for text, desc in system_cases:
        assert _is_system_button(text, desc) is True, f"Expected system button for ({text!r}, {desc!r})"


def test_is_system_button_allows_real_groups():
    real_groups = [
        ("Cho Thuê Nhà Đà Lạt", "Cho Thuê Nhà Đà Lạt"),
        ("Mua Bán Nhà Đất TP.HCM", ""),
        ("Tạo Dựng Bất Động Sản", ""),
        ("Create Wealth Real Estate", ""),
    ]
    for text, desc in real_groups:
        assert _is_system_button(text, desc) is False, f"Did not expect system button for ({text!r}, {desc!r})"


def _make_mock_button(text: str = "", desc: str = ""):
    btn = MagicMock()
    btn.exists = True
    btn.info = {"text": text, "contentDescription": desc}
    return btn


def test_select_random_group_with_exclusion_never_clicks_create_group(monkeypatch):
    monkeypatch.setattr(
        "src.automation.facebook.actions.single_listing.dismiss_group_onboarding_screens",
        lambda bot, max_attempts=4: None,
    )

    create_vi_btn = _make_mock_button(text="Tạo nhóm", desc="Tạo nhóm")
    create_vi_btn2 = _make_mock_button(text="", desc="Tạo nhóm, Nút")
    create_en_btn = _make_mock_button(text="Create group", desc="Create group, Button")
    real_group_btn = _make_mock_button(text="Cho Thuê Nhà Đà Lạt", desc="Cho Thuê Nhà Đà Lạt")

    feed_marker = MagicMock()
    feed_marker.exists = True
    missing_marker = MagicMock()
    missing_marker.exists = False

    def device_query(**kwargs):
        if kwargs.get("className") == "android.widget.Button":
            return [create_vi_btn, create_vi_btn2, create_en_btn, real_group_btn]
        if "textMatches" in kwargs and "Write something" in kwargs["textMatches"]:
            return feed_marker
        return missing_marker

    bot = MagicMock()
    bot.d = MagicMock(side_effect=device_query)

    chosen = select_random_group_with_exclusion(bot, transaction_type="rental", max_scrolls=1)

    assert chosen == "Cho Thuê Nhà Đà Lạt"
    create_vi_btn.click.assert_not_called()
    create_vi_btn2.click.assert_not_called()
    create_en_btn.click.assert_not_called()
    real_group_btn.click.assert_called_once()
