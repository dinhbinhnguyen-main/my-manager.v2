"""Facebook group navigation, Buy/Sell entry, group ranking, and cross-sharing selection."""

import logging
import re
import time
from typing import Dict, List, Optional, Set, Tuple

from src.automation.base_automator import BaseAutomator
from src.automation.checkpoint_handler import check_and_handle_identity_confirmation
from src.automation.facebook.ui.gallery_picker import dismiss_listing_tooltip_popups

logger = logging.getLogger(__name__)


def _extract_group_id(raw_input: str) -> str:
    raw_input = str(raw_input).strip()
    match = re.search(r"groups/([^/?]+)", raw_input)
    return match.group(1) if match else raw_input


def _parse_member_count(desc: str) -> int:
    if not desc:
        return 0
    match = re.search(r"([\d\.,]+)\s*([KMkmTrtrTt]?)\s*(?:members|thành viên|người tham gia)", desc, re.IGNORECASE)
    if not match:
        return 0
    num_str, multiplier = match.groups()
    try:
        num = float(num_str.replace(",", "."))
        m_up = multiplier.upper()
        if m_up == "K":
            num *= 1_000
        elif m_up in ("M", "TR", "T"):
            num *= 1_000_000
        return int(num)
    except Exception:
        return 0


def open_facebook_group(bot: BaseAutomator, raw_group: str, timeout: int = 15) -> bool:
    """Opens Facebook group via deeplink fb://group/<id> and waits for UI readiness."""
    group_id = _extract_group_id(raw_group)
    if not group_id:
        raise ValueError(f"Unable to extract Group ID from: '{raw_group}'")

    try:
        if bot.d:
            bot.d.app_stop("com.facebook.katana")
            bot.d.press("home")
        bot.smart_sleep(1.0)
    except Exception as e:
        logger.debug(f"Failed to reset app state: {e}")

    deeplink = f"fb://group/{group_id}"
    if hasattr(bot, "launch_app"):
        bot.launch_app("com.facebook.katana", deeplink=deeplink)
    elif hasattr(bot, "launch"):
        bot.launch(deeplink=deeplink)
    else:
        bot.d.app_start("com.facebook.katana")

    start_time = time.time()
    while time.time() - start_time < timeout:
        if not bot.d:
            break
        if bot.d.app_current().get("package") == "com.facebook.katana":
            buy_sell_btn = bot.d(descriptionMatches=r"(?i)^(buy and sell|buy & sell|mua và bán|mua & bán)(\s*,.*)?$")
            if any(
                el and el.exists
                for el in (
                    bot.get_button_by_text("what are you selling", timeout=1),
                    bot.get_button_by_text("item", timeout=1),
                    bot.get_button_by_text("bạn đang bán gì", timeout=1),
                    bot.get_button_by_text("public group", timeout=1),
                    bot.get_button_by_text("joined", timeout=1),
                    buy_sell_btn,
                )
            ):
                bot.smart_sleep(1.5)
                return True
        bot.smart_sleep(1.0)
    return True


def check_and_click_buy_sell_tab(bot: BaseAutomator) -> bool:
    """Clicks 'Buy and Sell' / 'Mua và bán' tab if present on group view."""
    if not bot.d:
        return False

    buy_sell_patterns = [
        r"(?i)^(buy and sell|buy & sell|mua và bán|mua & bán)(\s*,.*)?$",
        r"(?i)^mua bán(\s*,.*)?$",
    ]
    excluded_keywords = [
        "members", "thành viên", "public group", "private group",
        "nhóm công khai", "nhóm riêng tư", "đã tham gia", "joined",
        "invite", "mời", "follow", "theo dõi",
    ]

    def _is_invalid(val: str) -> bool:
        lower = (val or "").lower()
        return any(ex in lower for ex in excluded_keywords)

    try:
        for p in buy_sell_patterns:
            for selector, key in (
                (dict(className="android.widget.Button", descriptionMatches=p), "contentDescription"),
                (dict(className="android.widget.Button", textMatches=p), "text"),
                (dict(clickable=True, descriptionMatches=p), "contentDescription"),
                (dict(clickable=True, textMatches=p), "text"),
            ):
                nodes = bot.d(**selector)
                if nodes.exists and nodes.count > 0:
                    for idx in range(nodes.count):
                        try:
                            elem = nodes[idx]
                            info = elem.info
                            if _is_invalid(info.get(key, "")):
                                continue
                            if info.get("bounds", {}).get("top", 0) >= 180:
                                elem.click()
                                bot.smart_sleep(2.0)
                                return True
                        except Exception:
                            pass

        for kw in ["buy and sell", "mua và bán", "buy & sell"]:
            btn = bot.get_button_by_text(kw, timeout=0.5)
            if btn and btn.exists:
                try:
                    info = btn.info
                    txt = info.get("text", "") or info.get("contentDescription", "")
                    if not _is_invalid(txt) and info.get("bounds", {}).get("top", 0) >= 180:
                        btn.click_exists(timeout=2)
                        bot.smart_sleep(2.0)
                        return True
                except Exception:
                    pass
    except Exception as ex:
        logger.debug(f"Error checking 'Buy and Sell' tab: {ex}")

    return False


def click_what_are_you_selling(bot: BaseAutomator, timeout: int = 20) -> bool:
    """Finds and clicks 'What are you selling?', handles intermediate Items screen, and waits for listing form."""
    check_and_click_buy_sell_tab(bot)

    sell_keywords = ["what are you selling", "bạn đang bán gì", "sell something", "bán gì đó", "tạo bài niêm yết", "item"]
    sell_patterns = [
        r"(?i).*What are you selling.*",
        r"(?i).*Bạn đang bán gì.*",
        r"(?i).*Sell something.*",
        r"(?i).*Bán gì đó.*",
        r"(?i).*Tạo bài niêm yết.*",
    ]

    def _try_click_sell() -> bool:
        if bot.d:
            for p in sell_patterns:
                for sel in (dict(textMatches=p), dict(descriptionMatches=p)):
                    el = bot.d(**sel)
                    if el.exists:
                        el.click()
                        return True
        for kw in sell_keywords:
            btn = bot.get_button_by_text(kw, timeout=1)
            if btn and btn.exists:
                btn.click_exists(timeout=2)
                return True
            wg = bot.get_widget_by_text("android.view.ViewGroup", kw, timeout=0.5)
            if wg and wg.exists:
                wg.click()
                return True
        return False

    clicked = _try_click_sell()
    if not clicked:
        for _ in range(3):
            bot.swipe_up(scale=0.35)
            bot.smart_sleep(1.2)
            if check_and_click_buy_sell_tab(bot):
                bot.smart_sleep(1.0)
            if _try_click_sell():
                clicked = True
                break

    if not clicked:
        raise Exception("❌ Could not find 'What are you selling?' button on group page after 3 scrolls.")

    start_time = time.time()
    while time.time() - start_time < timeout:
        dismiss_listing_tooltip_popups(bot)
        for discard_kw in ["discard", "bỏ bài viết", "bỏ bản nháp"]:
            discard_btn = bot.get_button_by_text(discard_kw, timeout=0.3)
            if discard_btn and discard_btn.exists:
                discard_btn.click_exists(timeout=2)
                bot.smart_sleep(1.0)
                break

        for item_kw in ["items", "mặt hàng"]:
            for cand in (
                bot.get_button_by_text(item_kw, timeout=0.5),
                bot.get_widget_by_text("android.view.ViewGroup", item_kw, timeout=0.5),
                bot.d(descriptionMatches=f"(?i).*{item_kw}.*") if bot.d else None,
                bot.d(textMatches=f"(?i)^{item_kw}$") if bot.d else None,
            ):
                if cand and cand.exists:
                    cand.click_exists(timeout=2) if hasattr(cand, "click_exists") else cand.click()
                    bot.smart_sleep(1.5)
                    break

        is_form_loaded = bool(
            bot.d
            and (
                bot.d(resourceId="composer_v3_title").exists
                or bot.d(textMatches=r"(?i)^Title$|^Tiêu đề$").exists
                or bot.d(descriptionMatches=r"(?i)^Title.*|^Tiêu đề.*").exists
                or bot.d(textMatches=r"(?i)^Add photos$|^Thêm ảnh$").exists
                or bot.d(descriptionMatches=r"(?i).*Add photos.*|.*Thêm ảnh.*").exists
                or bot.d(textMatches=r"(?i)^Price$|^Giá$").exists
                or bot.d(descriptionMatches=r"(?i)^Price.*|^Giá.*").exists
            )
        )
        if not is_form_loaded:
            for kw in ("add photos", "thêm ảnh", "next"):
                el = bot.get_button_by_text(kw, timeout=0.5)
                if el and el.exists:
                    is_form_loaded = True
                    break

        if is_form_loaded:
            bot.smart_sleep(1.5)
            dismiss_listing_tooltip_popups(bot)
            return True

        if check_and_handle_identity_confirmation(bot):
            raise Exception("CONFIRM_IDENTITY: Account requires identity verification.")
        bot.smart_sleep(1.0)

    if check_and_handle_identity_confirmation(bot):
        raise Exception("CONFIRM_IDENTITY: Account requires identity verification.")
    raise Exception("❌ Listing form did not open after clicking 'What are you selling?'.")


def select_marketplace_checkbox(bot: BaseAutomator) -> bool:
    if not bot.d:
        return False
    try:
        mp_box = bot.d(className="android.widget.CheckBox", descriptionMatches="(?i).*Marketplace.*")
        if not mp_box.exists:
            mp_box = bot.d(className="android.widget.CheckBox", textMatches="(?i).*Marketplace.*")
        if not mp_box.exists:
            mp_box = bot.d(descriptionMatches="(?i).*Marketplace.*")
        if mp_box.exists:
            if not mp_box.info.get("checked", False):
                mp_box.click_exists(timeout=3)
                bot.smart_sleep(0.8)
            return True
    except Exception as e:
        logger.debug(f"Error selecting Marketplace: {e}")
    return False


def wait_for_group_list(bot: BaseAutomator, timeout: int = 15) -> bool:
    start_time = time.time()
    while time.time() - start_time < timeout:
        checkboxes = bot.get_elements_by_widget("android.widget.CheckBox", timeout=1)
        if checkboxes and checkboxes.exists and checkboxes.count > 0:
            bot.smart_sleep(1.0)
            return True
        if bot.d(checkable=True).exists and bot.d(checkable=True).count > 0:
            bot.smart_sleep(1.0)
            return True
        for pub in ["Publish", "Đăng", "Đăng bài"]:
            if bot.d(textMatches=f"(?i)^{pub}.*").exists:
                return True
        bot.smart_sleep(1.0)
    return False


def collect_available_groups(bot: BaseAutomator, max_swipes: int = 5, swipe_delay: float = 1.5) -> Dict[str, int]:
    collected: Dict[str, int] = {}
    for _ in range(max_swipes):
        nodes = bot.get_elements_by_widget("android.widget.CheckBox", timeout=2)
        if not (nodes and nodes.exists):
            nodes = bot.d(checkable=True)
        if nodes and nodes.exists:
            for i in range(nodes.count):
                try:
                    desc = nodes[i].info.get("contentDescription", "") or nodes[i].info.get("text", "")
                    if desc and "Marketplace" not in desc and desc not in collected:
                        collected[desc] = _parse_member_count(desc)
                except Exception:
                    pass
        sig1 = bot._get_screen_signature()
        bot.swipe_up(scale=0.8)
        bot.smart_sleep(swipe_delay)
        sig2 = bot._get_screen_signature()
        if sig1 == sig2 and sig1 != 0:
            break
    return collected


def scroll_to_top_of_list(bot: BaseAutomator, max_swipes: int = 6) -> None:
    if not bot.d:
        return
    try:
        w, h = bot.d.window_size()
        for _ in range(max_swipes):
            bot.d.swipe(w // 2, int(h * 0.30), w // 2, int(h * 0.72), steps=15)
            bot.smart_sleep(0.4)
    except Exception:
        pass


def select_target_groups(bot: BaseAutomator, target_descs: Set[str], max_swipes: int = 10, click_delay: float = 0.8) -> int:
    clicked_groups: Set[str] = set()
    total_target = len(target_descs)
    scroll_to_top_of_list(bot, max_swipes=6)
    bot.smart_sleep(1.0)

    def _find_match(box_desc: str) -> Optional[str]:
        if not box_desc:
            return None
        if box_desc in target_descs:
            return box_desc
        box_clean = box_desc.split(",")[0].strip().lower()
        if len(box_clean) >= 5:
            for t in target_descs:
                t_clean = t.split(",")[0].strip().lower()
                if t_clean and (t_clean in box_clean or box_clean in t_clean):
                    return t
        return None

    for _ in range(max_swipes):
        for nodes in (bot.get_elements_by_widget("android.widget.CheckBox", timeout=2), bot.d(checkable=True)):
            if nodes and nodes.exists:
                for i in range(nodes.count):
                    try:
                        box = nodes[i]
                        desc = box.info.get("contentDescription", "") or box.info.get("text", "")
                        matched = _find_match(desc)
                        if matched and matched not in clicked_groups:
                            if not box.info.get("checked", False):
                                box.click_exists(timeout=3)
                                bot.smart_sleep(click_delay)
                            clicked_groups.add(matched)
                    except Exception:
                        pass
            if len(clicked_groups) >= total_target:
                break
        if len(clicked_groups) >= total_target:
            break
        sig1 = bot._get_screen_signature()
        bot.swipe_up(scale=0.8)
        bot.smart_sleep(1.0)
        sig2 = bot._get_screen_signature()
        if sig1 == sig2 and sig1 != 0:
            break
    return len(clicked_groups)


def _is_matching_location(desc: str) -> bool:
    text = desc.lower()
    return any(loc in text for loc in ("đà lạt", "da lat", "dalat", "lâm đồng", "lam dong", "lamdong"))


def _is_matching_transaction_type(desc: str, transaction_type: str = "rental") -> bool:
    from src.automation.facebook.actions.discussion_group import is_group_matching_transaction_type
    is_prio, is_conf = is_group_matching_transaction_type(desc, transaction_type)
    return is_prio and not is_conf


def filter_and_rank_groups_by_transaction_type(
    collected_groups: Dict[str, int],
    transaction_type: str = "rental",
    min_members: int = 0,
) -> List[Tuple[str, int, bool]]:
    from src.automation.facebook.actions.discussion_group import is_group_matching_transaction_type

    location_matched = {
        desc: count for desc, count in collected_groups.items() if _is_matching_location(desc) and count >= min_members
    }
    if not location_matched:
        return []

    priority_groups, secondary_groups = [], []
    for desc, count in location_matched.items():
        is_priority, is_conflicting = is_group_matching_transaction_type(desc, transaction_type)
        if is_conflicting:
            continue
        (priority_groups if is_priority else secondary_groups).append((desc, count, is_priority))

    priority_groups.sort(key=lambda x: x[1], reverse=True)
    secondary_groups.sort(key=lambda x: x[1], reverse=True)
    return priority_groups + secondary_groups


def list_in_more_places(
    bot: BaseAutomator,
    share_groups_count: int = 5,
    max_swipes: int = 5,
    min_members: int = 0,
    transaction_type: str = "rental",
) -> int:
    """Selects Marketplace and up to `share_groups_count` location-matched groups sorted by member count."""
    wait_for_group_list(bot, timeout=10)
    select_marketplace_checkbox(bot)

    if share_groups_count <= 0:
        return 0

    target_count = min(share_groups_count, 20)
    collected = collect_available_groups(bot, max_swipes=max_swipes, swipe_delay=1.5)
    if not collected:
        return 0

    ranked = filter_and_rank_groups_by_transaction_type(
        collected, transaction_type=transaction_type, min_members=min_members
    )
    if not ranked:
        return 0

    target_descs = {desc for desc, _, _ in ranked[:target_count]}
    return select_target_groups(bot, target_descs, max_swipes=max(max_swipes + 2, 8), click_delay=0.8)
