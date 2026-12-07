"""Facebook Marketplace / Group Buy-Sell adaptive listing form filling & publishing."""

import logging
import re
import time
from random import randint
from typing import Any, Dict, Optional

from src.automation.base_automator import BaseAutomator
from src.automation.facebook.ui.gallery_picker import dismiss_listing_tooltip_popups

logger = logging.getLogger(__name__)


def _set_title(bot: BaseAutomator, title: str) -> None:
    """Enters listing title (max 90 characters, in UPPERCASE)."""
    if not bot.d:
        return
    t_clean = str(title).strip() if title else ""
    if not t_clean or t_clean.lower().startswith("```") or t_clean in ("{", "}", '""', "''") or len(t_clean) < 5:
        title_text = "BẤT ĐỘNG SẢN GIÁ TỐT"
    else:
        title_text = t_clean.upper()[:90]

    bot.log(f"✏️ Entering Title ({len(title_text)} chars): '{title_text[:40]}...'")

    title_elem = bot.d(resourceId="composer_v3_title")
    if not title_elem.exists:
        title_elem = bot.d(descriptionMatches="(?i)^(Title|Tiêu đề).*")
    if not title_elem.exists:
        title_elem = bot.get_widget_by_text("android.view.ViewGroup", "title", timeout=3) or bot.get_widget_by_text("android.view.ViewGroup", "tiêu đề", timeout=3)

    if not title_elem or not title_elem.exists:
        raise Exception("❌ Could not find Title input field.")

    bot.swipe_widget_to_center(title_elem)
    title_elem.click()
    bot.smart_sleep(0.5)

    title_input = bot.d(className="android.widget.EditText", descriptionMatches="(?i)^(Title|Tiêu đề).*")
    if not title_input.exists:
        title_input = bot.get_interactable_from_parent(title_elem, "android.widget.EditText", timeout=3)
    if not title_input.exists:
        title_input = bot.d(focused=True, className="android.widget.EditText")

    if title_input.exists:
        try:
            title_input.clear_text()
        except Exception:
            pass
        title_input.set_text(title_text)
    else:
        bot.d.send_keys(title_text)

    bot.smart_sleep(0.5)
    bot.hide_keyboard()


def _set_price(bot: BaseAutomator, price: Optional[Any] = None) -> None:
    """Enters listing price, stripping trailing zeros."""
    if not bot.d:
        return
    if price is not None and str(price).strip() != "":
        digits_only = re.sub(r"[^\d]", "", str(price))
        price_val = digits_only.rstrip("0") or digits_only or "1"
    else:
        price_val = str(randint(1, 100))

    bot.log(f"💰 Entering Price: {price_val} (original: {price})...")

    price_elem = bot.d(resourceId="composer_v3_price")
    if not price_elem.exists:
        price_elem = bot.d(descriptionMatches="(?i)^(Price|Giá).*")
    if not price_elem.exists:
        price_elem = bot.get_widget_by_text("android.view.ViewGroup", "price", timeout=3) or bot.get_widget_by_text("android.view.ViewGroup", "giá", timeout=3)

    if not price_elem or not price_elem.exists:
        raise Exception("❌ Could not find Price input field.")

    bot.swipe_widget_to_center(price_elem)
    price_elem.click()
    bot.smart_sleep(0.5)

    price_input = bot.d(className="android.widget.EditText", descriptionMatches="(?i)^(Price|Giá).*")
    if not price_input.exists:
        price_input = bot.get_interactable_from_parent(price_elem, "android.widget.EditText", timeout=3)
    if not price_input.exists:
        price_input = bot.d(focused=True, className="android.widget.EditText")

    if price_input.exists:
        try:
            price_input.clear_text()
        except Exception:
            pass
        price_input.set_text(price_val)
    else:
        bot.d.send_keys(price_val)

    bot.smart_sleep(0.5)
    bot.hide_keyboard()


def _set_category(bot: BaseAutomator, category_name: str = "Miscellaneous", max_swipes: int = 10) -> None:
    """Selects listing category if Category field is present on UI."""
    if not bot.d:
        return
    category_btn = bot.d(descriptionMatches="(?i)^(Category|Hạng mục).*")
    if not category_btn or not category_btn.exists:
        category_btn = bot.get_button_by_text("category", timeout=1) or bot.get_button_by_text("hạng mục", timeout=1)
    if not category_btn or not category_btn.exists:
        category_btn = bot.get_widget_by_text("android.view.ViewGroup", "category", timeout=1) or bot.get_widget_by_text("android.view.ViewGroup", "hạng mục", timeout=1)

    if not category_btn or not category_btn.exists:
        return

    target_category = category_name or "Miscellaneous"
    bot.swipe_widget_to_center(category_btn)
    category_btn.click()
    bot.smart_sleep(1.5)

    cat_keywords = (
        ["miscellaneous", "linh tinh", "khác", "mục linh tinh", "hàng linh tinh"]
        if target_category.lower() == "miscellaneous"
        else [target_category, "miscellaneous", "linh tinh", "khác"]
    )

    def _click_save_if_present() -> bool:
        for skw in ["save", "lưu"]:
            s_btn = bot.get_button_by_text(skw, timeout=1)
            if s_btn and s_btn.exists:
                s_btn.click_exists(timeout=2)
                bot.smart_sleep(1.5)
                return True
            if bot.d:
                for sel in (dict(descriptionMatches=f"(?i)^{skw}$"), dict(textMatches=f"(?i)^{skw}$")):
                    el = bot.d(**sel)
                    if el.exists:
                        el.click()
                        bot.smart_sleep(1.5)
                        return True
        return False

    def _check_already_checked() -> bool:
        for kw in cat_keywords:
            if (
                bot.d(className="android.widget.RadioButton", descriptionMatches=f"(?i).*{kw}.*", checked=True).exists
                or bot.d(className="android.widget.RadioButton", textMatches=f"(?i).*{kw}.*", checked=True).exists
            ):
                return True
            rb = bot.d(className="android.widget.RadioButton", descriptionMatches=f"(?i).*{kw}.*")
            if rb.exists:
                try:
                    if rb.info.get("checked", False):
                        return True
                except Exception:
                    pass
        return False

    def _find_and_click_radio() -> bool:
        for kw in cat_keywords:
            for sel in (
                dict(className="android.widget.RadioButton", descriptionMatches=f"(?i).*{kw}.*"),
                dict(className="android.widget.RadioButton", textMatches=f"(?i).*{kw}.*"),
                dict(className="android.widget.TextView", textMatches=f"(?i).*{kw}.*"),
            ):
                el = bot.d(**sel)
                if el.exists:
                    el.click()
                    bot.smart_sleep(1.0)
                    return True
            btn = bot.get_button_by_text(kw, timeout=0.5)
            if btn and btn.exists:
                btn.click_exists(timeout=2)
                bot.smart_sleep(1.0)
                return True
        return False

    if _check_already_checked():
        _click_save_if_present()
        return

    if _find_and_click_radio():
        _click_save_if_present()
        return

    found = False
    for _ in range(max_swipes):
        sig1 = bot._get_screen_signature()
        bot.swipe_up(scale=0.5)
        bot.smart_sleep(1.0)
        if _check_already_checked() or _find_and_click_radio():
            _click_save_if_present()
            found = True
            break
        sig2 = bot._get_screen_signature()
        if sig1 == sig2 and sig1 != 0:
            break

    if not found and not _click_save_if_present():
        close_btn = bot.d(description="Close")
        if close_btn.exists:
            close_btn.click_exists(timeout=2)


def _set_condition(bot: BaseAutomator, condition_name: str = "New", timeout: int = 5) -> None:
    """Selects Condition if field is visible and guarantees dismissal of the bottom sheet."""
    if not bot.d:
        return
    target_cond = condition_name or "New"

    def _is_picker_open() -> bool:
        return bool(
            bot.d
            and (
                bot.d(description="Reset").exists
                or bot.d(text="Reset").exists
                or bot.d(className="android.widget.RadioButton", descriptionMatches=f"(?i)^{re.escape(target_cond)}.*").exists
            )
        )

    def _dismiss_picker() -> None:
        for _ in range(3):
            if not _is_picker_open():
                break
            close_btn = bot.d(descriptionMatches="(?i)^Close$", className="android.widget.Button")
            if not close_btn.exists:
                close_btn = bot.d(description="Close")
            if close_btn.exists:
                close_btn.click_exists(timeout=2)
                bot.smart_sleep(0.8)

    if not _is_picker_open():
        cond_btn = bot.d(descriptionMatches="(?i)^(Condition|Tình trạng).*")
        if not cond_btn.exists:
            cond_btn = bot.get_button_by_text("condition", timeout=1) or bot.get_button_by_text("tình trạng", timeout=1)
        if not cond_btn or not cond_btn.exists:
            cond_btn = bot.get_widget_by_text("android.view.ViewGroup", "condition", timeout=1) or bot.get_widget_by_text("android.view.ViewGroup", "tình trạng", timeout=1)
        if not cond_btn or not cond_btn.exists:
            cond_btn = bot.d(textMatches="(?i)^(Condition|Tình trạng)$")
        if not cond_btn or not cond_btn.exists:
            return

        desc = ""
        try:
            desc = cond_btn.info.get("contentDescription") or ""
            if not desc:
                parent = cond_btn.up(className="android.widget.Button")
                if parent.exists:
                    desc = parent.info.get("contentDescription") or ""
        except Exception:
            pass

        already_selected = False
        if desc:
            parts = [p.strip() for p in desc.split(",") if p.strip()]
            if (len(parts) >= 2 and any(p.lower() == target_cond.lower() for p in parts[1:])) or re.search(
                rf"(?i)condition[,\s:]+{re.escape(target_cond)}", desc
            ):
                already_selected = True

        if not already_selected:
            try:
                cond_val_elem = bot.d(className="android.view.ViewGroup", textMatches=f"(?i)^{re.escape(target_cond)}$")
                if cond_val_elem.exists:
                    b_btn = cond_btn.info.get("bounds", {})
                    b_val = cond_val_elem.info.get("bounds", {})
                    if b_btn and b_val and b_btn.get("top", 0) <= b_val.get("top", 0) and b_btn.get("bottom", 0) >= b_val.get("bottom", 0):
                        already_selected = True
            except Exception:
                pass

        if already_selected:
            return

        if not cond_btn.click_exists(timeout=2):
            try:
                cx, cy = cond_btn.center()
                bot.d.click(cx, cy)
            except Exception:
                pass
        bot.smart_sleep(1.0)

    start_t = time.time()
    while time.time() - start_t < timeout and not _is_picker_open():
        bot.smart_sleep(0.3)

    try:
        new_option = None
        for sel in (
            dict(className="android.widget.RadioButton", descriptionMatches=f"(?i)^{re.escape(target_cond)}.*"),
            dict(className="android.widget.RadioButton", textMatches=f"(?i)^{re.escape(target_cond)}.*"),
            dict(text=target_cond),
            dict(descriptionMatches=f"(?i)^{re.escape(target_cond)}.*"),
        ):
            cand = bot.d(**sel)
            if cand.exists:
                new_option = cand
                break
        if not new_option:
            new_option = bot.get_button_by_text(target_cond, exact=False, timeout=2)
        if new_option and new_option.exists:
            new_option.click_exists(timeout=3)
            bot.smart_sleep(1.0)
    finally:
        _dismiss_picker()


def _set_location(bot: BaseAutomator, city_name: str = "Da Lat") -> None:
    """Updates listing Location if needed."""
    if not bot.d:
        return
    target_city = city_name or "Da Lat"
    loc_btn = bot.d(descriptionMatches="(?i).*(Location|Vị trí).*")
    if not loc_btn.exists:
        loc_btn = bot.get_button_by_text("location", timeout=2) or bot.get_button_by_text("vị trí", timeout=2)
    if not loc_btn or not loc_btn.exists:
        return

    bot.swipe_widget_to_center(loc_btn)
    desc = ""
    try:
        desc = loc_btn.info.get("contentDescription", "") or loc_btn.info.get("text", "")
    except Exception:
        pass
    if target_city.lower() in desc.lower():
        return

    loc_btn.click()
    bot.smart_sleep(1.5)

    search_input = bot.d(className="android.widget.EditText")
    if not search_input.exists:
        search_input = bot.get_widget_by_text("android.widget.EditText", "Search", timeout=3)

    if search_input and search_input.exists:
        search_input.click()
        search_input.send_keys(target_city)
        bot.smart_sleep(1.5)
        city_suggestion = bot.get_button_by_text(target_city, timeout=5)
        if city_suggestion and city_suggestion.exists:
            city_suggestion.click()
            bot.smart_sleep(1.0)
        apply_btn = bot.get_button_by_text("apply", timeout=5) or bot.get_button_by_text("áp dụng", timeout=3)
        if apply_btn and apply_btn.exists:
            apply_btn.click()
            bot.smart_sleep(1.0)


def _set_description(bot: BaseAutomator, description: str) -> None:
    """Inputs listing description."""
    if not bot.d:
        return
    d_clean = str(description).strip() if description else ""
    if not d_clean or d_clean.lower().startswith("```") or d_clean in ("{", "}", '""', "''") or len(d_clean) < 10:
        desc_text = "Bất động sản chính chủ, giá tốt, vị trí thuận tiện. Liên hệ xem nhà đất ngay."
    else:
        desc_text = d_clean

    def _find_desc():
        for sel in (
            dict(resourceId="composer_v3_description"),
            dict(descriptionMatches="(?i).*Description.*"),
            dict(descriptionMatches="(?i).*Mô tả.*"),
            dict(text="Description"),
        ):
            el = bot.d(**sel)
            if el.exists:
                return el
        return bot.get_widget_by_text("android.view.ViewGroup", "description", timeout=2) or bot.get_widget_by_text(
            "android.view.ViewGroup", "mô tả", timeout=2
        )

    desc_elem = _find_desc()
    if not desc_elem or not desc_elem.exists:
        bot.swipe_up(scale=0.5)
        bot.smart_sleep(1.0)
        desc_elem = _find_desc()

    if desc_elem and desc_elem.exists:
        bot.swipe_widget_to_center(desc_elem)
        desc_elem.click()
        bot.smart_sleep(0.5)

        desc_input = desc_elem.child(className="android.widget.EditText")
        if not desc_input.exists:
            desc_input = bot.d(className="android.widget.EditText", descriptionMatches="(?i).*Description.*")
        if not desc_input.exists:
            desc_input = bot.get_interactable_from_parent(desc_elem, "android.widget.EditText", timeout=3)
        if not desc_input.exists:
            desc_input = bot.d(focused=True, className="android.widget.EditText")

        if desc_input.exists:
            try:
                desc_input.clear_text()
            except Exception:
                pass
            desc_input.set_text(desc_text)
        else:
            bot.d.send_keys(desc_text)

        bot.smart_sleep(0.5)
        bot.hide_keyboard()


def fill_listing_details(bot: BaseAutomator, payload: Dict[str, Any], max_scroll_cycles: int = 5) -> None:
    """Adaptive form filling: detects visible fields, sorts top-down, fills, and scrolls until done."""
    bot.log("📝 [Step 4] Starting adaptive listing details form filling...")
    title = payload.get("title", "")
    price = payload.get("price", "")
    category = payload.get("category") or "Miscellaneous"
    condition = payload.get("condition") or "New"
    location = payload.get("location", "Da Lat")
    description = payload.get("description", "")

    field_handlers = {
        "title": lambda: _set_title(bot, title),
        "price": lambda: _set_price(bot, price),
        "category": lambda: _set_category(bot, category),
        "condition": lambda: _set_condition(bot, condition),
        "location": lambda: _set_location(bot, location),
        "description": lambda: _set_description(bot, description),
    }

    def detect_field_position(field_name: str) -> Optional[int]:
        if not bot.d:
            return None
        el = None
        if field_name == "title":
            el = bot.d(resourceId="composer_v3_title")
            if not el.exists:
                el = bot.d(descriptionMatches="(?i)^(Title|Tiêu đề).*")
            if not el.exists:
                el = bot.d(textMatches="(?i)^(Title|Tiêu đề)$")
        elif field_name == "price":
            el = bot.d(resourceId="composer_v3_price")
            if not el.exists:
                el = bot.d(descriptionMatches="(?i)^(Price|Giá).*")
            if not el.exists:
                el = bot.d(textMatches="(?i)^(Price|Giá)$")
        elif field_name == "category":
            el = bot.d(descriptionMatches="(?i)^(Category|Hạng mục).*")
            if not el.exists:
                el = bot.get_button_by_text("category", timeout=0.2) or bot.get_button_by_text("hạng mục", timeout=0.2)
            if not el or not el.exists:
                el = bot.d(textMatches="(?i)^(Category|Hạng mục)$")
        elif field_name == "condition":
            el = bot.d(descriptionMatches="(?i)^(Condition|Tình trạng).*")
            if not el.exists:
                el = bot.get_button_by_text("condition", timeout=0.2) or bot.get_button_by_text("tình trạng", timeout=0.2)
            if not el or not el.exists:
                el = bot.d(textMatches="(?i)^(Condition|Tình trạng)$")
        elif field_name == "location":
            el = bot.d(descriptionMatches="(?i).*(Location|Vị trí).*")
            if not el.exists:
                el = bot.get_button_by_text("location", timeout=0.2) or bot.get_button_by_text("vị trí", timeout=0.2)
            if not el or not el.exists:
                el = bot.d(textMatches="(?i)^(Location|Vị trí)$")
        elif field_name == "description":
            el = bot.d(resourceId="composer_v3_description")
            if not el.exists:
                el = bot.d(descriptionMatches="(?i).*Description.*")
            if not el.exists:
                el = bot.d(descriptionMatches="(?i).*Mô tả.*")
            if not el.exists:
                el = bot.d(text="Description")
            if not el.exists:
                el = bot.get_widget_by_text("android.view.ViewGroup", "description", timeout=0.2)
            if not el or not el.exists:
                el = bot.get_widget_by_text("android.view.ViewGroup", "mô tả", timeout=0.2)

        if el and el.exists:
            try:
                bounds = el.info.get("bounds", {})
                if isinstance(bounds, dict) and "top" in bounds and 180 <= bounds["top"] <= 1850:
                    return bounds["top"]
            except Exception:
                pass
        return None

    completed_fields = set()
    all_fields = set(field_handlers.keys())
    dismiss_listing_tooltip_popups(bot)

    for _ in range(max_scroll_cycles):
        dismiss_listing_tooltip_popups(bot)
        remaining_fields = all_fields - completed_fields
        if not remaining_fields:
            break

        visible_fields = sorted(
            ((y, f) for f in remaining_fields if (y := detect_field_position(f)) is not None),
            key=lambda item: item[0],
        )
        for _, field in visible_fields:
            if field in completed_fields:
                continue
            try:
                field_handlers[field]()
            except Exception as fe:
                bot.log(f"⚠️ Error handling field [{field}]: {fe}")
            completed_fields.add(field)
            bot.smart_sleep(0.8)

        remaining_fields = all_fields - completed_fields
        if not remaining_fields or ({"title", "price", "description"}.issubset(completed_fields) and "location" in completed_fields):
            break

        sig1 = bot._get_screen_signature()
        bot.swipe_up(scale=0.5)
        bot.smart_sleep(1.5)
        sig2 = bot._get_screen_signature()

        if sig1 == sig2 and sig1 != 0:
            for field in list(remaining_fields):
                if detect_field_position(field) is not None:
                    try:
                        field_handlers[field]()
                        completed_fields.add(field)
                        bot.smart_sleep(0.8)
                    except Exception as fe:
                        bot.log(f"⚠️ Error handling field [{field}] at bottom: {fe}")
            break

    if "description" not in completed_fields:
        try:
            _set_description(bot, description)
            completed_fields.add("description")
        except Exception as e:
            bot.log(f"⚠️ Direct description fill failed: {e}")

    critical_missing = (all_fields - completed_fields) - {"condition"}
    if critical_missing:
        raise Exception(f"❌ Incomplete critical fields at end of Step 4: {critical_missing}")

    bot.log(f"✔️ [Step 4] Completed listing details ({len(completed_fields)}/{len(all_fields)} fields)!")


def click_next_button(bot: BaseAutomator, timeout: int = 15) -> bool:
    """Clicks 'Next' on listing form to proceed to group selection; returns False if direct Publish."""
    if not bot.d:
        return False
    bot.log("👉 [Step 5] Finding and clicking 'Next' button...")

    patterns = ["Next", "Tiếp", "Tiếp tục"]

    def _find_next():
        for p in patterns:
            for btn in (
                bot.d(text=p),
                bot.d(textMatches=f"(?i)^{p}$"),
                bot.d(descriptionMatches=f"(?i)^{p}.*"),
                bot.get_button_by_text(p.lower(), timeout=0.5),
            ):
                if btn and btn.exists:
                    return btn
        el = bot.d(resourceId="mp_composer_next")
        return el if el.exists else None

    next_btn = _find_next()
    if not next_btn:
        bot.hide_keyboard()
        bot.smart_sleep(0.5)
        next_btn = _find_next()

    if not next_btn:
        for pub in ["Publish", "Đăng", "Đăng bài", "Xong"]:
            if bot.d(textMatches=f"(?i)^{pub}.*").exists or bot.d(descriptionMatches=f"(?i)^{pub}.*").exists:
                bot.log(f"ℹ️ Found direct '{pub}' button; publishing directly.")
                return False
        raise Exception("❌ Could not find 'Next' or 'Publish' button on listing form.")

    next_btn.click_exists(timeout=5)
    bot.smart_sleep(2.5)
    return True


def click_publish_or_done(bot: BaseAutomator, timeout: int = 20) -> bool:
    """Clicks 'Publish' / 'Done' button and waits for listing creation to finalize."""
    if not bot.d:
        return False
    bot.log("🚀 [Step 7] Finding and clicking 'Publish' button...")

    patterns = ["Publish", "Đăng", "Đăng bài", "Xong", "Done"]
    publish_btn = None
    for p in patterns:
        for cand in (
            bot.d(text=p),
            bot.d(textMatches=f"(?i)^{p}$"),
            bot.d(descriptionMatches=f"(?i)^{p}.*"),
            bot.get_button_by_text(p.lower(), timeout=0.5),
        ):
            if cand and cand.exists:
                publish_btn = cand
                break
        if publish_btn:
            break

    if not publish_btn:
        cand = bot.d(resourceId="mp_composer_post")
        if cand.exists:
            publish_btn = cand

    if not publish_btn:
        cand = bot.d(resourceIdMatches="(?i).*composer.*post.*|.*publish.*")
        if cand.exists:
            publish_btn = cand

    if not publish_btn:
        try:
            w, h = bot.d.window_size()
            top_right_btn = bot.d(clickable=True, boundsInside=(int(0.7 * w), 0, w, int(0.12 * h)))
            if top_right_btn.exists:
                publish_btn = top_right_btn
        except Exception:
            pass

    if not publish_btn or not publish_btn.exists:
        raise Exception("❌ Could not find 'Publish' button on screen.")

    publish_btn.click_exists(timeout=5)
    bot.smart_sleep(5.0)

    start_time = time.time()
    while time.time() - start_time < timeout:
        current_app = bot.d.app_current()
        if current_app.get("package") == "com.facebook.katana":
            creating_badge = bot.get_widget_by_text("android.view.ViewGroup", "creating", timeout=1)
            dang_tao = bot.get_widget_by_text("android.view.ViewGroup", "đang tạo bài niêm yết", timeout=1)
            if (not creating_badge or not creating_badge.exists) and (not dang_tao or not dang_tao.exists):
                bot.log("✔️ Listing creation completed successfully!")
                bot.smart_sleep(2.0)
                return True
        bot.smart_sleep(1.0)

    raise Exception("❌ Publish step timed out waiting for completion confirmation.")
