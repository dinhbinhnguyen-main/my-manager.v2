"""Facebook UI gallery photo picker, tooltip dismissal, and retry helpers."""

import logging
import subprocess
import time
from typing import Callable, Optional

from src.automation.base_automator import BaseAutomator

logger = logging.getLogger(__name__)


def dismiss_listing_tooltip_popups(bot: BaseAutomator) -> bool:
    """Dismisses tooltips / popovers overlaid on the listing form that steal accessibility focus."""
    if not bot.d:
        return False

    tooltip_pattern = (
        r"(?i).*(improve your listing photos|tips for how to|listing photos here|"
        r"improve your listing|mẹo cải thiện ảnh|mẹo.*ảnh niêm yết|mẹo cho ảnh).*"
    )

    try:
        tip_desc = bot.d(descriptionMatches=tooltip_pattern)
        if tip_desc.exists:
            bot.log(f"🧹 Detected tooltip obstructing listing form (desc: '{tooltip_pattern}'). Dismissing...")
            tip_desc.click_exists(timeout=2)
            bot.smart_sleep(1.0)
            return True

        tip_text = bot.d(textMatches=tooltip_pattern)
        if tip_text.exists:
            bot.log(f"🧹 Detected tooltip obstructing listing form (text: '{tooltip_pattern}'). Dismissing...")
            tip_text.click_exists(timeout=2)
            bot.smart_sleep(1.0)
            return True

        tip_generic = bot.d(className="android.view.ViewGroup", descriptionMatches=r"(?i).*(tips|mẹo).*")
        if tip_generic.exists:
            bot.log("🧹 Detected tooltip popup ('tips'). Dismissing...")
            tip_generic.click_exists(timeout=2)
            bot.smart_sleep(1.0)
            return True

        popup_frame = bot.d(className="android.widget.FrameLayout", clickable=True)
        if popup_frame.exists:
            bounds = popup_frame.info.get("bounds", {})
            if bounds:
                height = bounds.get("bottom", 0) - bounds.get("top", 0)
                if 50 < height < 500:
                    tip_child = bot.d(descriptionMatches=r"(?i).*(tip|photo|ảnh|here|đây).*")
                    if tip_child.exists:
                        bot.log("🧹 Detected floating FrameLayout popup. Clicking to dismiss...")
                        popup_frame.click_exists(timeout=2)
                        bot.smart_sleep(1.0)
                        return True
    except Exception as ex:
        logger.debug(f"Error dismissing listing tooltip popups: {ex}")

    return False


def check_and_handle_gallery_retry(bot: BaseAutomator, wait_after_click: float = 2.5) -> bool:
    """Detects 'An unexpected error occurred' in Gallery and clicks Retry / Thử lại."""
    if not bot.d:
        return False

    try:
        err_text = bot.d(textMatches=r"(?i).*unexpected error.*|.*đã xảy ra lỗi.*")
        retry_btn = bot.d(textMatches=r"(?i)^retry$|^thử lại$")
        if not retry_btn.exists:
            retry_btn = bot.d(descriptionMatches=r"(?i)^retry$|^thử lại$")
        if not retry_btn.exists:
            retry_btn = bot.d(className="android.widget.Button", textMatches=r"(?i)^retry$|^thử lại$")

        if err_text.exists or (retry_btn and retry_btn.exists):
            bot.log("⚠️ Detected 'An unexpected error occurred' error in Gallery. Clicking 'Retry' button...")
            clicked = retry_btn.click_exists(timeout=3) if (retry_btn and retry_btn.exists) else False
            if not clicked:
                r = bot.get_button_by_text("retry", timeout=1.5) or bot.get_button_by_text("thử lại", timeout=1.5)
                if r and r.exists:
                    clicked = r.click_exists(timeout=2)

            if clicked:
                bot.log("🔄 Clicked 'Retry' button. Waiting for gallery to reload images...")
                bot.smart_sleep(wait_after_click)
                return True
            bot.log("⚠️ Found error state but could not click 'Retry' button.")
    except Exception as ex:
        logger.debug(f"Error checking/handling gallery retry: {ex}")

    return False


def _select_bottom_up_unique(bot: BaseAutomator, widgets: Any, photo_num: int, label: str) -> int:
    """Deduplicates photo widgets by bounds, sorts top->bottom, and selects `photo_num` from bottom up."""
    unique_items = []
    seen_bounds = set()
    for idx in range(widgets.count):
        try:
            item = widgets[idx]
            info = item.info
            b = info.get("bounds")
            if b:
                key = (b.get("left") // 10, b.get("top") // 10, b.get("right") // 10, b.get("bottom") // 10)
                if key not in seen_bounds:
                    seen_bounds.add(key)
                    unique_items.append((item, info))
        except Exception as ex:
            logger.debug(f"Error inspecting photo item {idx}: {ex}")

    if not unique_items:
        return 0

    unique_items.sort(key=lambda x: (x[1].get("bounds", {}).get("top", 0), x[1].get("bounds", {}).get("left", 0)))
    count = len(unique_items)
    actual_num = min(count, max(1, photo_num))
    target_indices = list(range(count - 1, count - 1 - actual_num, -1))
    bot.log(f"📸 {label} has {count} photo(s). Selecting {actual_num} photo(s) from bottom up (indices: {target_indices})...")

    for i in range(count):
        if i not in target_indices:
            try:
                item, info = unique_items[i]
                if info.get("selected") or info.get("checked"):
                    item.click_exists(timeout=2)
                    bot.smart_sleep(0.3)
            except Exception:
                pass

    selected_count = 0
    for order, idx in enumerate(target_indices, start=1):
        try:
            item, _ = unique_items[idx]
            item.click_exists(timeout=3)
            selected_count += 1
            bot.log(f"   ✔️ Selected photo {order}/{actual_num} (index {idx}, {label} bottom-up)")
            bot.smart_sleep(0.5)
        except Exception as ce:
            logger.debug(f"Error clicking photo {idx}: {ce}")
    return selected_count


def click_add_photos(
    bot: BaseAutomator,
    photo_num: int = 1,
    timeout: int = 15,
    max_retries: int = 2,
    reopen_sell_fn: Optional[Callable[[BaseAutomator, int], bool]] = None,
) -> bool:
    """Clicks 'Add photos', opens Camera Roll, selects `photo_num` images bottom-up, and confirms."""
    bot.log("🖼️ [Step 3] Finding and clicking 'Add photos' button...")

    try:
        dev_serial = getattr(bot, "device_id", None)
        if hasattr(bot, "adb_client") and bot.adb_client and getattr(bot.adb_client, "target", None):
            dev_serial = bot.adb_client.target
        if dev_serial:
            subprocess.run(["adb", "-s", dev_serial, "shell", "pm", "grant", "com.facebook.katana", "android.permission.READ_EXTERNAL_STORAGE"], capture_output=True)
            subprocess.run(["adb", "-s", dev_serial, "shell", "pm", "grant", "com.facebook.katana", "android.permission.READ_MEDIA_IMAGES"], capture_output=True)
    except Exception as pe:
        logger.debug(f"Pre-grant permissions error: {pe}")

    def _trigger_add_photos_button() -> bool:
        add_photo_keywords = [
            "add photos", "thêm ảnh", "add photo", "thêm hình ảnh",
            "thêm ảnh/video", "add photos/videos", "ảnh/video", "photo/video",
        ]
        if bot.d:
            res_elem = bot.d(resourceIdMatches=r"(?i).*(add_photos|composer_add_photos|marketplace_add_photos).*")
            if res_elem.exists:
                bot.log("👆 Found 'Add photos' by resourceId. Clicking...")
                res_elem.click()
                return True

        for kw in add_photo_keywords:
            btn = bot.get_button_by_text(kw, timeout=1.5)
            if btn and btn.exists:
                bot.log(f"👆 Clicking '{kw}' button...")
                btn.click_exists(timeout=2)
                return True
            wg = bot.get_widget_by_text("android.view.ViewGroup", kw, timeout=1.0)
            if wg and wg.exists:
                bot.log(f"👆 Clicking ViewGroup '{kw}'...")
                wg.click()
                return True
            if bot.d:
                u2_desc = bot.d(descriptionMatches=f"(?i).*{kw}.*")
                if u2_desc.exists:
                    u2_desc.click()
                    return True
                u2_text = bot.d(textMatches=f"(?i).*{kw}.*")
                if u2_text.exists:
                    u2_text.click()
                    return True
        return False

    def _is_gallery_ready() -> bool:
        if not bot.d:
            return False
        for selector in (
            dict(descriptionMatches=r"(?i).*Photo.*taken on.*|.*Photo taken on.*|.*Ảnh.*chụp.*"),
            dict(descriptionMatches=r"(?i)^Photo, item \d+.*"),
            dict(className="android.widget.Button", descriptionMatches=r"(?i)^Photo.*|^Ảnh.*"),
            dict(resourceIdMatches=".*camera_roll_image.*"),
            dict(className="android.widget.CheckBox"),
        ):
            cam_box = bot.d(**selector)
            if cam_box.exists and cam_box.count > 0:
                return True
        grid = bot.get_elements_by_widget("android.widget.GridView", timeout=1) or bot.d(className="android.widget.GridView")
        return bool(grid and grid.exists)

    max_open_attempts = max(max_retries, 20)
    gallery_ready = False

    for attempt in range(max_open_attempts):
        bot.log(f"🖼️ [Step 3] Finding and clicking 'Add photos' button (Attempt {attempt + 1}/{max_open_attempts})...")
        dismiss_listing_tooltip_popups(bot)

        if check_and_handle_gallery_retry(bot) and _is_gallery_ready():
            gallery_ready = True
            break

        if _is_gallery_ready():
            gallery_ready = True
            break

        if not _trigger_add_photos_button():
            if check_and_handle_gallery_retry(bot) or _is_gallery_ready():
                gallery_ready = True
                break
            if bot.d:
                bot.d.press("back")
                bot.smart_sleep(1.5)
                for discard_kw in ["discard", "bỏ bài viết", "bỏ bản nháp", "bỏ"]:
                    discard_btn = bot.get_button_by_text(discard_kw, timeout=0.8)
                    if discard_btn and discard_btn.exists:
                        discard_btn.click_exists(timeout=2)
                        bot.smart_sleep(1.0)
                        break
                if reopen_sell_fn is None:
                    from src.automation.facebook.ui.group_navigator import click_what_are_you_selling
                    reopen_sell_fn = click_what_are_you_selling
                try:
                    reopen_sell_fn(bot, 15)
                except Exception as re_err:
                    bot.log(f"⚠️ Error re-clicking sell button: {re_err}")
            bot.smart_sleep(1.5)
            continue

        bot.smart_sleep(2.0)
        if check_and_handle_gallery_retry(bot) and _is_gallery_ready():
            gallery_ready = True
            break
        if _is_gallery_ready():
            gallery_ready = True
            break

        if bot.d and (bot.d(descriptionMatches="(?i).*add photos.*").exists or bot.d(textMatches="(?i).*add photos.*").exists):
            bot.smart_sleep(1.0)
            continue
        gallery_ready = True
        break

    if not gallery_ready:
        raise Exception("❌ Could not open Camera Roll / Gallery.")

    def _is_back_on_listing_form() -> bool:
        if not bot.d:
            return False
        return (
            bot.d(resourceId="composer_v3_title").exists
            or bot.d(descriptionMatches=r"(?i)^Title.*").exists
            or bot.d(textMatches=r"(?i)^Title.*|^Tiêu đề.*").exists
            or bot.d(resourceId="composer_v3_price").exists
            or bot.d(textMatches=r"(?i)^Price.*|^Giá.*").exists
            or bot.d(textMatches=r"(?i).*What are you selling.*|.*Bạn đang bán gì.*").exists
        )

    def _click_next_confirm() -> bool:
        bot.smart_sleep(1.0)
        if _is_back_on_listing_form():
            return True
        next_btn = bot.d(resourceId="marketplace_camera_roll_android_next_button")
        if next_btn.exists:
            next_btn.click_exists(timeout=5)
            bot.smart_sleep(2.0)
            return True
        next_btn = bot.d(descriptionMatches=r"(?i)^(Next|Tiếp|Done|Xong|Add|Thêm|Add\s*\(\d+\)|Thêm\s*\(\d+\))$")
        if next_btn.exists:
            next_btn.click_exists(timeout=5)
            bot.smart_sleep(2.0)
            return True
        for kw in ["next", "tiếp", "done", "xong", "add", "thêm"]:
            btn = bot.get_button_by_text(kw, timeout=1)
            if btn and btn.exists:
                btn.click_exists(timeout=5)
                bot.smart_sleep(2.0)
                return True
            btn_txt = bot.d(textMatches=rf"(?i)^{kw}(\s*\(\d+\))?$")
            if btn_txt.exists:
                btn_txt.click()
                bot.smart_sleep(2.0)
                return True
        return _is_back_on_listing_form()

    def _has_selected_photos() -> bool:
        if not bot.d:
            return False
        if (
            bot.d(className="android.widget.CheckBox", selected=True).exists
            or bot.d(className="android.widget.CheckBox", checked=True).exists
            or bot.d(resourceIdMatches=".*camera_roll_image.*", selected=True).exists
            or bot.d(resourceIdMatches=".*camera_roll_image.*", checked=True).exists
            or bot.d(className="android.widget.ImageView", selected=True).exists
            or bot.d(className="android.widget.Button", descriptionMatches=r"(?i).*Photo.*|.*Ảnh.*", selected=True).exists
            or bot.d(className="android.widget.Button", descriptionMatches=r"(?i).*Photo.*|.*Ảnh.*", checked=True).exists
        ):
            return True
        cam_imgs = bot.d(resourceIdMatches=".*camera_roll_image.*")
        if cam_imgs.exists and cam_imgs.count > 0:
            for idx in range(cam_imgs.count):
                try:
                    info = cam_imgs[idx].info
                    if info.get("selected") or info.get("checked"):
                        return True
                except Exception:
                    pass
        return False

    def _ensure_select_multiple_mode() -> None:
        if not bot.d:
            return
        try:
            for selector in (
                dict(textMatches=r"(?i).*(select multiple|chọn nhiều|chọn nhiều ảnh|chọn nhiều mục).*"),
                dict(descriptionMatches=r"(?i).*(select multiple|chọn nhiều|chọn nhiều ảnh|chọn nhiều mục).*"),
            ):
                el = bot.d(**selector)
                if el.exists:
                    info = el.info
                    if not info.get("selected") and not info.get("checked"):
                        el.click_exists(timeout=2)
                        bot.smart_sleep(1.0)
                    return
            multi_id = bot.d(resourceIdMatches=r"(?i).*(select_multiple|multi_select|multiple_selection).*")
            if multi_id.exists:
                multi_id.click_exists(timeout=2)
                bot.smart_sleep(1.0)
                return
            for kw in ["select multiple", "chọn nhiều", "chọn nhiều ảnh", "chọn nhiều mục"]:
                b = bot.get_button_by_text(kw, timeout=1)
                if b and b.exists:
                    b.click_exists(timeout=2)
                    bot.smart_sleep(1.0)
                    return
        except Exception as ex:
            logger.debug(f"Error checking 'Select multiple' button: {ex}")

    start_time = time.time()
    photos_found = False
    selected_count = 0

    while time.time() - start_time < timeout:
        if not bot.d:
            break
        if check_and_handle_gallery_retry(bot):
            start_time = time.time()
            bot.smart_sleep(1.0)
            continue

        _ensure_select_multiple_mode()

        camera_images = None
        for selector in (
            dict(className="android.view.ViewGroup", clickable=True, descriptionMatches=r"(?i).*Photo.*taken on.*|.*Photo taken on.*|.*Ảnh.*chụp.*"),
            dict(descriptionMatches=r"(?i).*Photo.*taken on.*|.*Photo taken on.*|.*Ảnh.*chụp.*"),
            dict(descriptionMatches=r"(?i)^Photo, item \d+.*"),
            dict(className="android.widget.Button", descriptionMatches=r"(?i)^Photo.*|^Ảnh.*"),
            dict(resourceIdMatches=".*camera_roll_image.*"),
            dict(className="android.widget.CheckBox"),
        ):
            cand = bot.d(**selector)
            if cand.exists and cand.count > 0:
                camera_images = cand
                break

        if camera_images and camera_images.exists and camera_images.count > 0:
            cnt = _select_bottom_up_unique(bot, camera_images, photo_num, "Gallery")
            if cnt > 0:
                selected_count += cnt
                photos_found = True
                break

        grid_view = bot.get_elements_by_widget("android.widget.GridView", timeout=1) or bot.d(className="android.widget.GridView")
        if grid_view and grid_view.exists:
            photo_widgets = None
            for selector in (
                dict(className="android.view.ViewGroup", clickable=True, descriptionMatches=r"(?i).*Photo.*|.*Ảnh.*"),
                dict(className="android.widget.Button", descriptionMatches=r"(?i).*Photo.*|.*Ảnh.*"),
                dict(descriptionMatches=r"(?i).*Photo.*|.*Ảnh.*"),
            ):
                cand = bot.d(**selector)
                if cand.exists and cand.count > 0:
                    photo_widgets = cand
                    break
            if not photo_widgets:
                photo_widgets = bot.get_interactable_from_parent(
                    grid_view[0] if hasattr(grid_view, "__getitem__") else grid_view,
                    "android.view.ViewGroup",
                    text="photo",
                    timeout=5,
                )
            if photo_widgets and photo_widgets.exists and photo_widgets.count > 0:
                cnt = _select_bottom_up_unique(bot, photo_widgets, photo_num, "GridView")
                if cnt > 0:
                    selected_count += cnt
                    photos_found = True
                    break

        bot.smart_sleep(1.0)

    if not photos_found and not _has_selected_photos():
        raise Exception("❌ No photos detected or selected in Camera Roll/Gallery.")

    if not _click_next_confirm():
        raise Exception("❌ Could not find or click Next / Confirm button after selecting photos.")

    bot.log(f"✔️ Completed Step 3 (Selected {selected_count} photo(s)).")
    return True
