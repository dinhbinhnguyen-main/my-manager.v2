"""Facebook Group Discussion Post Action (discussion_group).
Posts real estate discussion content with rewritten AI/template text and attached gallery images.
Supports 100% Vietnamese and English Facebook UI on Redroid/Android devices.
"""

import re
import sys
import json
import time
import shutil
import random
import logging
import traceback
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List, Dict, Any, Optional, Set, Tuple

from src.core.models import Account, AccountStatus
from src.db.repository import AccountRepository, PostHistoryRepository
from src.automation.base_automator import BaseAutomator
from src.automation.checkpoint_handler import CheckpointDetector, check_and_handle_identity_confirmation
from src.products import CRMProductService
from src.ai.gemini_service import GeminiService
from src.diagnostics.ui_dumper import dump_error_view
from src.automation.facebook.ui import check_and_handle_gallery_retry

logger = logging.getLogger(__name__)


# ==============================================================================
# STEP 1: OPEN FACEBOOK GROUPS TAB LIST VIA DEEPLINK
# ==============================================================================

def open_groups_tab_list(bot: BaseAutomator, timeout: int = 20) -> bool:
    """
    STEP 1:
    - Stop com.facebook.katana and reset to Home screen.
    - Open Facebook app using deeplink: 'fb://groups/tab/list'.
    - Wait logic: Wait for the Groups list tab UI ('Your groups' / 'Nhóm của bạn') to load.
    """
    bot.log("🏠 [Step 1] Resetting Facebook app state and navigating to Groups Tab List...")
    try:
        if bot.d:
            bot.d.app_stop("com.facebook.katana")
            bot.d.press("home")
        bot.smart_sleep(1.0)
    except Exception as e:
        logger.debug(f"Failed to reset app state: {e}")

    deeplink = "fb://groups/tab/list"
    bot.log(f"🚀 [Step 1] Launching deeplink: '{deeplink}'...")
    bot.launch_app("com.facebook.katana", deeplink)

    bot.log("⏳ Waiting for Groups Tab List page to finish loading...")
    start_time = time.time()
    while time.time() - start_time < timeout:
        if not bot.d:
            break

        # Check for indicators of groups tab
        your_groups = bot.d(textMatches=r"(?i).*Your groups.*|.*Nhóm của bạn.*|.*Nhóm bạn đã tham gia.*")
        pinned_hdr = bot.d(textMatches=r"(?i).*Pinned.*|.*Đã ghim.*|.*Other.*|.*Khác.*|.*Groups you manage.*|.*Nhóm do bạn quản lý.*")
        create_btn = bot.d(descriptionMatches=r"(?i).*Create group.*|.*Tạo nhóm.*")

        if your_groups.exists or pinned_hdr.exists or create_btn.exists:
            bot.log("✔️ Groups tab list page loaded successfully!")
            bot.smart_sleep(1.5)
            return True

        bot.smart_sleep(1.0)

    bot.log("⚠️ Timed out waiting for Groups Tab list page indicator. Checking if any group buttons are visible...")
    if bot.d and (bot.d(className="androidx.recyclerview.widget.RecyclerView").exists or bot.d(className="android.widget.Button").exists):
        return True

    raise Exception("❌ Failed to open Groups Tab List via deeplink 'fb://groups/tab/list'")


# ==============================================================================
# STEP 2: SELECT RANDOM GROUP MATCHING TRANSACTION TYPE
# ==============================================================================

CREATE_GROUP_KEYWORDS = (
    "tạo nhóm", "tạo nhóm mới",
    "create group", "create a group", "create new group",
    "crear grupo", "crear un grupo",
    "criar grupo", "criar um grupo",
    "créer un groupe", "creer un groupe",
    "gruppe erstellen",
    "crea gruppo", "crea un gruppo",
    "buat grup", "cipta kumpulan",
    "สร้างกลุ่ม",
    "グループを作成",
    "그룹 만들기",
    "创建小组", "创建群组", "建立社團", "建立群組",
    "создать группу",
    "grup oluştur",
    "utwórz grupę",
    "groep maken",
    "إنشاء مجموعة",
    "ग्रुप बनाएँ", "समूह बनाएँ",
    "gumawa ng grupo",
)

SYSTEM_GROUP_BUTTON_KEYWORDS = [
    "pinned", "đã ghim", "edit", "chỉnh sửa", "groups you manage", "nhóm do bạn quản lý",
    "groups you've joined", "nhóm bạn đã tham gia",
    "create", "tạo", "other", "khác", "sort", "sắp xếp", "sort your other groups",
    "sắp xếp nhóm khác của bạn", "sắp xếp các nhóm khác của bạn",
    "back", "quay lại", "search", "tìm kiếm", "your groups", "nhóm của bạn",
    "see all", "xem tất cả", "see all invites", "xem tất cả lời mời",
    "invites", "invitations", "lời mời", "member invites", "lời mời làm thành viên",
    "discover", "khám phá", "suggestions", "gợi ý", "groups for you", "nhóm dành cho bạn",
    "join", "tham gia", "join group", "tham gia nhóm", "joined", "đã tham gia",
    "decline", "từ chối", "remove", "gỡ",
    *CREATE_GROUP_KEYWORDS,
]
_SYSTEM_GROUP_BUTTON_KEYWORDS_SET = set(SYSTEM_GROUP_BUTTON_KEYWORDS)


def _normalize_system_label(val: str) -> str:
    """Normalize UI text/contentDescription by lowercasing and stripping accessibility role suffixes."""
    cleaned = (val or "").strip().lower()
    if not cleaned:
        return ""
    return re.sub(r"(?:[\s,·•-]+(?:button|nút)|button)$", "", cleaned).strip()


def _is_system_button(text: str, desc: str) -> bool:
    """Checks if a UI element is a system navigation/header button rather than a group item."""
    candidates = [_normalize_system_label(text), _normalize_system_label(desc)]
    candidates = [c for c in candidates if c]
    if not candidates:
        return True

    for v in candidates:
        if v in _SYSTEM_GROUP_BUTTON_KEYWORDS_SET:
            return True
        if any(v == kw or v.startswith(kw + " ") or v.startswith(kw + ",") for kw in CREATE_GROUP_KEYWORDS):
            return True
        if any(v.startswith(kw + " button") for kw in SYSTEM_GROUP_BUTTON_KEYWORDS):
            return True
    return False


def is_group_matching_transaction_type(group_title: str, transaction_type: str = "rental") -> Tuple[bool, bool]:
    """
    Strictly evaluates if a group title matches the target transaction type.
    Returns: (is_priority_match, is_conflicting)
    - is_priority_match: True if title directly matches transaction type (e.g. 'bán' for sale, 'cho thuê' for rental).
    - is_conflicting: True if group is exclusively for the opposite transaction type.
    """
    title = group_title.lower()
    t_type = str(transaction_type or "rental").lower().strip()

    rental_keywords = [
        "cho thuê", "cho thue", "for rent", "nhà trọ", "phòng trọ", "nha tro",
        "phong tro", "apartment for rent", "house for rent", "căn hộ cho thuê",
        "can ho cho thue", "nhà cho thuê", "nha cho thue", "tìm phòng", "tim phong",
        "ở ghép", "o ghep", "homestay", "mặt bằng cho thuê", "mat bang cho thue",
        "thuê", "thue", "rent", "rental"
    ]

    sale_exclusive_keywords = [
        "bán", "ban", "mua bán", "mua ban", "sale", "mua", "đất nền",
        "dat nen", "bán nhà", "ban nha", "bán đất", "ban dat", "chính chủ"
    ]

    has_rental = any(r in title for r in rental_keywords) or bool(re.search(r'\b(thue|rent|rental)\b', title))
    has_sale = any(s in title for s in sale_exclusive_keywords) or bool(re.search(r'\b(ban|sale|mua)\b', title))
    is_general_bds = any(g in title for g in ["bất động sản", "bat dong san", "bds", "nhà đất", "nha dat", "đất", "dat"])

    if t_type in ("sale", "ban", "mua_ban", "0"):
        if has_rental:
            # Allow only if it is explicitly a dual buy/sell + rent group (e.g. 'buy, sell & rent')
            if ("mua bán" in title or "mua ban" in title or "bán" in title) and not any(ex in title for ex in ["nhà trọ", "phòng trọ", "ở ghép"]):
                return True, False
            return False, True
        if has_sale:
            return True, False
        if is_general_bds:
            return False, False
        return False, False

    elif t_type in ("rental", "rent", "thue", "cho_thue", "1"):
        if has_rental:
            return True, False
        if has_sale and not has_rental:
            if any(ex in title for ex in ["đất nền", "đất sào", "chuyên bán", "bán đất", "mua bán đất"]):
                return False, True
            return False, False
        if is_general_bds:
            return False, False
        return False, False

    return True, False


def select_random_group_by_transaction_type(
    bot: BaseAutomator,
    transaction_type: Optional[str] = "rental",
    max_scrolls: int = 2,
    timeout: int = 15
) -> str:
    """
    STEP 2:
    - Scans groups listed in 'Your groups' tab.
    - Performs random scrolls down to discover more groups.
    - Filters groups matching transaction_type.
    - Randomly clicks an eligible group item.
    - Waits for the group main page to load.
    Returns the selected group name/title.
    """
    bot.log(f"🔍 [Step 2] Selecting random group matching transaction_type '{transaction_type}'...")

    if not bot.d:
        raise Exception("Device is not connected.")

    # 1. Random scroll down to discover groups
    actual_scrolls = random.randint(1, max_scrolls) if max_scrolls > 1 else max_scrolls
    bot.log(f"📜 Scrolling down {actual_scrolls} time(s) to discover groups in the list...")
    for s_idx in range(actual_scrolls):
        bot.swipe_up(scale=random.uniform(0.4, 0.7))
        bot.smart_sleep(1.5)

    # 2. Extract group candidate buttons from current view
    seen_titles: Set[str] = set()
    priority_candidates: List[Tuple[Any, str]] = []
    secondary_candidates: List[Tuple[Any, str]] = []

    def _collect_groups_from_view():
        if not bot.d:
            return
        btn_elements = bot.d(className="android.widget.Button")
        for idx in range(btn_elements.count):
            try:
                elem = btn_elements[idx]
                info = elem.info
                text = (info.get("text") or "").strip()
                desc = (info.get("contentDescription") or "").strip()
                title = text or desc

                if not title or len(title) < 4:
                    continue
                if _is_system_button(text, desc):
                    continue
                if title in seen_titles:
                    continue

                seen_titles.add(title)
                is_priority, is_conflicting = is_group_matching_transaction_type(title, transaction_type or "rental")
                if is_conflicting:
                    bot.log(f"   🚫 Skipping conflicting group: '{title}'")
                    continue

                if is_priority:
                    priority_candidates.append((elem, title))
                    bot.log(f"   ⭐ Priority group match: '{title}'")
                else:
                    secondary_candidates.append((elem, title))
                    bot.log(f"   ✔️ General group candidate: '{title}'")
            except Exception as e:
                logger.debug(f"Error inspecting button {idx}: {e}")

    _collect_groups_from_view()

    if not priority_candidates:
        bot.log("ℹ️ No priority group on current view, scrolling slightly up to re-check...")
        bot.swipe_down(scale=0.3)
        bot.smart_sleep(1.5)
        _collect_groups_from_view()

    bot.log(f"📊 Found {len(priority_candidates)} priority group(s) and {len(secondary_candidates)} secondary group(s) for transaction_type '{transaction_type}'.")

    pool = priority_candidates if priority_candidates else secondary_candidates
    if not pool:
        bot.log("❌ Failed to find any suitable group to click in group list tab.")
        raise Exception(f"❌ No matching groups found in Groups list tab for transaction_type '{transaction_type}'.")

    chosen_elem, chosen_name = random.choice(pool)
    bot.log(f"🎯 [Step 2] Selected target Group: '{chosen_name}' (from {len(pool)} candidates). Clicking...")
    chosen_elem.click()
    bot.smart_sleep(3.0)

    # 3. Wait for group feed page to load
    start_time = time.time()
    while time.time() - start_time < timeout:
        if not bot.d:
            break
        write_box = bot.d(textMatches=r"(?i).*Write something.*|.*Viết gì đó.*|.*Bạn đang nghĩ gì.*|.*Tạo bài viết.*|.*Bạn viết gì đi.*")
        write_desc = bot.d(descriptionMatches=r"(?i).*Write something.*|.*Viết gì đó.*|.*Bạn đang nghĩ gì.*|.*Tạo bài viết.*|.*Bạn viết gì đi.*")
        group_feed = bot.d(textMatches=r"(?i).*Joined.*|.*Đã tham gia.*|.*Invite.*|.*Mời.*|.*Featured.*|.*Đáng chú ý.*")

        if write_box.exists or write_desc.exists or group_feed.exists:
            bot.log(f"✔️ Successfully opened Group '{chosen_name}'!")
            return chosen_name
        bot.smart_sleep(1.0)

    bot.log(f"ℹ️ Proceeding with group '{chosen_name}'...")
    return chosen_name


# ==============================================================================
# ONBOARDING / WELCOME OVERLAY DISMISSAL
# ==============================================================================

DISMISS_BUTTON_PATTERNS = [
    r"(?i)^Next$",
    r"(?i)^Skip$",
    r"(?i)^Tiếp$",
    r"(?i)^Tiếp tục$",
    r"(?i)^Bỏ qua$",
    r"(?i)^Đóng$",
    r"(?i)^Close$",
    r"(?i)^Got it$",
    r"(?i)^Đã hiểu$",
    r"(?i)^Hoàn tất$",
    r"(?i)^Done$",
    r"(?i)^Dismiss$"
]

def dismiss_group_onboarding_screens(bot: BaseAutomator, max_attempts: int = 4) -> bool:
    """
    Checks and dismisses any overlay onboarding/welcome screens (e.g. Welcome message,
    Group rules, Introduce yourself) by clicking 'Next' / 'Skip' up to max_attempts times.
    """
    if not bot.d:
        return False

    write_patterns = [
        r"(?i).*Write something.*",
        r"(?i).*Bạn viết gì đi.*",
        r"(?i).*Viết gì đó.*",
        r"(?i).*Bạn đang nghĩ gì.*",
        r"(?i).*Tạo bài viết.*",
        r"(?i).*Hãy viết gì đó.*"
    ]

    def _has_write_button() -> bool:
        if not bot.d: return False
        for p in write_patterns:
            if bot.d(textMatches=p).exists or bot.d(descriptionMatches=p).exists:
                return True
        return False

    for attempt in range(max_attempts):
        if _has_write_button():
            bot.log(f"✔️ Target 'Write something' button is visible (dismiss attempt {attempt}).")
            return True

        clicked = False
        bot.log(f"🛡️ Checking for onboarding overlay screens (attempt {attempt + 1}/{max_attempts})...")

        for p in DISMISS_BUTTON_PATTERNS:
            btn = bot.d(textMatches=p)
            if btn.exists:
                bot.log(f"👆 Found and clicking onboarding dismiss button (text: '{p}')...")
                btn.click()
                clicked = True
                bot.smart_sleep(1.5)
                break

            desc_btn = bot.d(descriptionMatches=p)
            if desc_btn.exists:
                bot.log(f"👆 Found and clicking onboarding dismiss button (desc: '{p}')...")
                desc_btn.click()
                clicked = True
                bot.smart_sleep(1.5)
                break

        if not clicked:
            bot.log("ℹ️ No overlay dismiss button found on current screen.")
            break

        if _has_write_button():
            bot.log("🎉 'Write something' button is now visible after dismissing onboarding screen!")
            return True

    return _has_write_button()


# ==============================================================================
# STEP 3: CLICK 'WRITE SOMETHING...' BUTTON
# ==============================================================================

def click_write_something_button(bot: BaseAutomator, timeout: int = 15) -> bool:
    """
    STEP 3:
    - Finds and clicks 'Write something...' / 'Bạn viết gì đi...' / 'Viết gì đó...' in group feed.
    - Includes onboarding screen dismissal and up to 3 scroll retries.
    """
    bot.log("✍️ [Step 3] Finding and clicking 'Write something...' button...")

    # Dismiss any onboarding overlay if write button is not visible
    dismiss_group_onboarding_screens(bot, max_attempts=4)

    write_patterns = [
        r"(?i)^Write something\.\.\.$",
        r"(?i)^Bạn viết gì đi\.\.\.$",
        r"(?i)^Viết gì đó\.\.\.$",
        r"(?i)^Bạn đang nghĩ gì\?*$",
        r"(?i)^Tạo bài viết.*",
        r"(?i)^Hãy viết gì đó\.\.\.$",
        r"(?i).*write something.*",
        r"(?i).*viết gì đó.*",
        r"(?i).*bạn đang nghĩ gì.*"
    ]

    def _try_click_write() -> bool:
        if not bot.d:
            return False

        for p in write_patterns:
            btn = bot.d(textMatches=p)
            if btn.exists:
                bot.log(f"👆 Clicking 'Write something...' button (via text: {p})...")
                btn.click()
                bot.smart_sleep(2.0)
                return True

            desc_btn = bot.d(descriptionMatches=p)
            if desc_btn.exists:
                bot.log(f"👆 Clicking 'Write something...' button (via description: {p})...")
                desc_btn.click()
                bot.smart_sleep(2.0)
                return True

        for kw in ["write something", "viết gì đó", "bạn đang nghĩ gì", "bạn viết gì đi", "tạo bài viết"]:
            w_btn = bot.get_button_by_text(kw, timeout=1)
            if w_btn and w_btn.exists:
                bot.log(f"👆 Clicking button '{kw}'...")
                w_btn.click()
                bot.smart_sleep(2.0)
                return True

        create_post_field = bot.d(className="android.widget.AutoCompleteTextView") or bot.d(className="android.widget.EditText")
        if create_post_field.exists:
            bot.log("ℹ️ Composer form is already open.")
            return True

        return False

    if _try_click_write():
        return True

    for scroll_idx in range(3):
        dismiss_group_onboarding_screens(bot, max_attempts=2)
        if _try_click_write():
            return True

        bot.log(f"📜 [Scroll {scroll_idx + 1}/3] Scrolling down to find 'Write something...' button...")
        bot.swipe_up(scale=0.35)
        bot.smart_sleep(1.2)
        if _try_click_write():
            return True

    bot.log("❌ Could not find 'Write something...' button in group feed after 3 scrolls.")
    raise Exception("❌ Could not find 'Write something...' button.")


# ==============================================================================
# STEP 4: CLICK 'CREATE YOUR POST...' INPUT FIELD
# ==============================================================================

def click_create_post_input_field(bot: BaseAutomator, timeout: int = 15) -> Any:
    """
    STEP 4:
    - Finds and clicks 'Create your post...' / 'Tạo bài viết công khai...' text field.
    """
    bot.log("📝 [Step 4] Finding and focusing 'Create your post...' input field...")

    input_patterns = [
        r"(?i).*Create your post.*",
        r"(?i).*Tạo bài viết.*",
        r"(?i).*Bạn đang nghĩ gì.*",
        r"(?i).*Viết gì đó.*",
        r"(?i).*Hãy viết gì đó.*",
        r"(?i).*What's on your mind.*"
    ]

    retried_write_btn = False
    start_time = time.time()
    while time.time() - start_time < timeout:
        if not bot.d:
            break

        actv = bot.d(className="android.widget.AutoCompleteTextView")
        if actv.exists:
            bot.log("👆 Focusing AutoCompleteTextView composer field...")
            actv.click()
            bot.smart_sleep(1.5)
            return actv

        edit_tv = bot.d(className="android.widget.EditText")
        if edit_tv.exists:
            bot.log("👆 Focusing EditText composer field...")
            edit_tv.click()
            bot.smart_sleep(1.5)
            return edit_tv

        for p in input_patterns:
            field = bot.d(textMatches=p)
            if field.exists:
                bot.log(f"👆 Focusing composer field matching text: '{p}'...")
                field.click()
                bot.smart_sleep(1.5)
                return field

            field_desc = bot.d(descriptionMatches=p)
            if field_desc.exists:
                bot.log(f"👆 Focusing composer field matching desc: '{p}'...")
                field_desc.click()
                bot.smart_sleep(1.5)
                return field_desc

        # If composer didn't open after 5s and 'Bạn viết gì đi...' is still on screen, retry clicking it once
        if not retried_write_btn and (time.time() - start_time) >= 5.0:
            write_btn = bot.d(textMatches=r"(?i)^Bạn viết gì đi\.\.\.$|^Write something\.\.\.$")
            if not write_btn.exists:
                write_btn = bot.d(descriptionMatches=r"(?i)^Tạo bài viết.*|^Create a post.*")
            if write_btn.exists:
                bot.log("🔄 Composer did not open; retrying click on 'Write something...' button...")
                write_btn.click()
                retried_write_btn = True
                bot.smart_sleep(2.5)
                continue

        # Check for Confirm Identity screen blocking composer
        if check_and_handle_identity_confirmation(bot):
            raise Exception("CONFIRM_IDENTITY: Account requires identity verification.")

        bot.smart_sleep(1.0)

    # Final check before failing
    if check_and_handle_identity_confirmation(bot):
        raise Exception("CONFIRM_IDENTITY: Account requires identity verification.")

    bot.log("❌ Could not find 'Create your post...' field in composer.")
    raise Exception("❌ Could not find 'Create your post...' input field.")


# ==============================================================================
# STEP 5: PASTE REWRITTEN AI CONTENT OR DEFAULT TEMPLATE
# ==============================================================================

def paste_discussion_content(bot: BaseAutomator, content: str, timeout: int = 15) -> bool:
    """
    STEP 5:
    - Inputs post text content into the active composer field.
    """
    bot.log("💬 [Step 5] Inputting post content into composer text field...")

    if not content or not content.strip():
        content = "Thảo luận bài viết bất động sản chính chủ."

    actv = bot.d(className="android.widget.AutoCompleteTextView") if bot.d else None
    edit_tv = bot.d(className="android.widget.EditText") if bot.d else None

    target_field = None
    if actv and actv.exists:
        target_field = actv
    elif edit_tv and edit_tv.exists:
        target_field = edit_tv

    if target_field:
        try:
            bot.log(f"📋 Setting text into input field ({len(content)} chars)...")
            target_field.set_text(content)
            bot.smart_sleep(1.5)
            return True
        except Exception as e:
            bot.log(f"⚠️ set_text failed ({e}), attempting fallback input_text...")

    bot.input_text(content)
    bot.smart_sleep(1.5)
    return True


# ==============================================================================
# STEP 6: CLICK 'DONE' / 'NEXT' BUTTON
# ==============================================================================

def click_done_or_next_button(bot: BaseAutomator, timeout: int = 10) -> bool:
    """
    STEP 6:
    - Clicks 'Done' / 'Next' / 'Xong' / 'Tiếp' button to complete text input mode.
    """
    bot.log("👌 [Step 6] Clicking 'Done' / 'Next' button after text input...")

    done_keywords = ["done", "xong", "next", "tiếp", "tiếp tục", "hoàn tất"]

    start_time = time.time()
    while time.time() - start_time < timeout:
        if not bot.d:
            break

        # If Gallery / Photo/video button is already visible, we are already on the main composer view.
        gallery_desc = bot.d(descriptionMatches=r"(?i).*Gallery.*|.*Ảnh.*|.*Ảnh/video.*|.*Photo/video.*")
        gallery_text = bot.d(textMatches=r"(?i).*Gallery.*|.*Ảnh.*|.*Ảnh/video.*|.*Photo/video.*")
        if gallery_desc.exists or gallery_text.exists:
            bot.log("ℹ️ Already on main composer view with Gallery button visible.")
            return True

        # Exact match only: avoid substring matches like 'tiếp' matching 'Video trực tiếp'
        for kw in done_keywords:
            btn = bot.d(textMatches=f"(?i)^{kw}$")
            if btn.exists:
                bot.log(f"👆 Clicking '{kw}' button (via text)...")
                btn.click()
                bot.smart_sleep(1.5)
                return True

            btn_desc = bot.d(descriptionMatches=f"(?i)^{kw}$")
            if btn_desc.exists:
                bot.log(f"👆 Clicking '{kw}' button (via desc)...")
                btn_desc.click()
                bot.smart_sleep(1.5)
                return True

        bot.smart_sleep(1.0)

    bot.log("⚠️ 'Done' button not found or already dismissed. Hiding soft keyboard if needed...")
    try:
        bot.hide_keyboard()
        bot.smart_sleep(1.0)
    except Exception:
        pass
    return True


# ==============================================================================
# STEP 7: CLICK 'GALLERY' / 'PHOTO/VIDEO' BUTTON
# ==============================================================================

def click_gallery_button(bot: BaseAutomator, timeout: int = 15) -> bool:
    """
    STEP 7:
    - Finds and clicks 'Gallery' / 'Ảnh/video' / 'Ảnh' button to open media picker.
    """
    bot.log("🖼️ [Step 7] Finding and clicking 'Gallery / Photo/video' button...")

    gallery_patterns = [
        r"(?i)^Gallery$",
        r"(?i)^Ảnh/video$",
        r"(?i)^Ảnh$",
        r"(?i)^Photo/video$",
        r"(?i)^Photo/Video$",
        r"(?i)^Thư viện$",
        r"(?i)^Thư viện ảnh$",
        r"(?i)^Bộ sưu tập$",
        r"(?i).*gallery.*",
        r"(?i).*ảnh/video.*",
        r"(?i).*photo/video.*"
    ]

    start_time = time.time()
    while time.time() - start_time < timeout:
        if not bot.d:
            break

        for p in gallery_patterns:
            btn_desc = bot.d(descriptionMatches=p)
            if btn_desc.exists:
                bot.log(f"👆 Clicking Gallery button (via desc: {p})...")
                btn_desc.click()
                bot.smart_sleep(2.0)
                return True

            btn_text = bot.d(textMatches=p)
            if btn_text.exists:
                bot.log(f"👆 Clicking Gallery button (via text: {p})...")
                btn_text.click()
                bot.smart_sleep(2.0)
                return True

        photo_item = bot.d(descriptionMatches=r"(?i).*Photo, item \d+.*|.*Ảnh, mục \d+.*|.*Photo.*taken on.*|.*Ảnh chụp vào ngày.*")
        picker_open = (
            bot.d(descriptionMatches=r"(?i)^Chọn nhiều file$|^Select multiple$|^Chọn album.*").exists
            or bot.d(textMatches=r"(?i)^Chọn nhiều file$|^Select multiple$").exists
        )
        has_retry = bot.d(textMatches=r"(?i)^retry$|^thử lại$").exists or bot.d(textMatches=r"(?i).*unexpected error.*|.*đã xảy ra lỗi.*").exists
        if photo_item.exists or picker_open or has_retry:
            bot.log("ℹ️ Media picker / Gallery is already open (or in retry state).")
            return True

        bot.smart_sleep(1.0)

    bot.log("❌ Could not find 'Photo/video' button.")
    raise Exception("❌ Could not find 'Photo/video' button.")


# ==============================================================================
# STEP 8: SELECT IMAGES (REVERSE 5-4-3-2-1 ORDER WITH DEDUPLICATION)
# ==============================================================================

def _has_selected_photos(bot: BaseAutomator) -> bool:
    """Checks if any photo is already selected in the gallery picker."""
    if not bot.d:
        return False
    try:
        if bot.d(className="android.widget.CompoundButton", checked=True).exists:
            return True
        if bot.d(className="android.widget.CompoundButton", selected=True).exists:
            return True
        if bot.d(className="android.widget.CheckBox", checked=True).exists:
            return True
        if bot.d(className="android.widget.CheckBox", selected=True).exists:
            return True
        if bot.d(className="android.widget.TextView", textMatches=r"^[1-9]\d*$").exists:
            return True
    except Exception:
        pass
    return False


def ensure_select_multiple_mode(bot: BaseAutomator) -> bool:
    """Checks if Facebook gallery picker has a 'Select multiple' button and enables it."""
    if not bot.d:
        return False
    try:
        multi_text = bot.d(textMatches=r"(?i).*(select multiple|chọn nhiều|chọn nhiều ảnh|chọn nhiều mục).*")
        if multi_text.exists:
            info = multi_text.info
            if not info.get("selected") and not info.get("checked"):
                bot.log(f"👆 Found 'Select multiple' button. Enabling...")
                multi_text.click_exists(timeout=2)
                bot.smart_sleep(1.0)
                return True
            return True

        multi_desc = bot.d(descriptionMatches=r"(?i).*(select multiple|chọn nhiều|chọn nhiều ảnh|chọn nhiều mục).*")
        if multi_desc.exists:
            info = multi_desc.info
            if not info.get("selected") and not info.get("checked"):
                bot.log(f"👆 Found 'Select multiple' button. Enabling...")
                multi_desc.click_exists(timeout=2)
                bot.smart_sleep(1.0)
                return True
            return True

        multi_id = bot.d(resourceIdMatches=r"(?i).*(select_multiple|multi_select|multiple_selection).*")
        if multi_id.exists:
            bot.log("👆 Found 'Select multiple' button by resourceId. Enabling...")
            multi_id.click_exists(timeout=2)
            bot.smart_sleep(1.0)
            return True

        for kw in ["select multiple", "chọn nhiều", "chọn nhiều ảnh", "chọn nhiều mục"]:
            b = bot.get_button_by_text(kw, timeout=1)
            if b and b.exists:
                bot.log(f"👆 Clicking '{kw}' button...")
                b.click_exists(timeout=2)
                bot.smart_sleep(1.0)
                return True
    except Exception as ex:
        logger.debug(f"Error checking 'Select multiple' mode: {ex}")

    return False


def select_pushed_images(bot: BaseAutomator, photo_count: int = 1, timeout: int = 15) -> int:
    """
    STEP 8:
    - Selects the pushed images from the gallery / Camera Roll picker.
    - STRICTLY selects in reverse order (5-4-3-2-1) so the first pushed photo becomes Photo 1.
    """
    bot.log(f"📸 [Step 8] Selecting {photo_count} image(s) from Gallery in reverse order...")

    start_time = time.time()
    photos_ready = False
    while time.time() - start_time < timeout:
        if not bot.d:
            break

        # Check and handle gallery retry error if it appears during photo loading
        if check_and_handle_gallery_retry(bot):
            bot.log("🔄 Clicked 'Retry' while loading Gallery images (Discussion). Resetting timeout to continue scanning...")
            start_time = time.time()
            bot.smart_sleep(1.0)
            continue

        photo_elem = bot.d(descriptionMatches=r"(?i).*Photo, item \d+.*|.*Ảnh, mục \d+.*|.*Photo.*taken on.*|.*Ảnh.*chụp.*")
        grid = bot.d(className="android.widget.GridView")
        comp_btn = bot.d(className="android.widget.CompoundButton")

        if photo_elem.exists or grid.exists or comp_btn.exists:
            photos_ready = True
            break
        bot.smart_sleep(1.0)

    if not photos_ready:
        if check_and_handle_gallery_retry(bot):
            bot.smart_sleep(2.0)
        else:
            bot.log("⚠️ Photo grid not immediately detected, waiting a moment...")
            bot.smart_sleep(1.5)

    if _has_selected_photos(bot):
        bot.log("📸 Photo(s) ALREADY selected in Gallery. Skipping re-selection.")
        return photo_count

    ensure_select_multiple_mode(bot)

    target_num = max(1, photo_count)
    selected_count = 0

    camera_images = bot.d(className="android.view.ViewGroup", clickable=True, descriptionMatches=r"(?i).*Photo.*taken on.*|.*Photo, item \d+.*|.*Ảnh.*chụp.*|.*Ảnh, mục \d+.*")
    if not camera_images.exists or camera_images.count == 0:
        camera_images = bot.d(className="android.widget.CompoundButton", descriptionMatches=r"(?i).*Photo.*taken on.*|.*Photo, item \d+.*|.*Ảnh.*chụp.*|.*Ảnh, mục \d+.*")
    if not camera_images.exists or camera_images.count == 0:
        camera_images = bot.d(className="android.widget.Button", descriptionMatches=r"(?i).*Photo.*taken on.*|.*Photo, item \d+.*|.*Ảnh.*chụp.*|.*Ảnh, mục \d+.*")
    if not camera_images.exists or camera_images.count == 0:
        camera_images = bot.d(descriptionMatches=r"(?i)^Photo, item \d+.*|^Ảnh, mục \d+.*")
    if not camera_images.exists or camera_images.count == 0:
        camera_images = bot.d(descriptionMatches=r"(?i).*Photo.*taken on.*|.*Ảnh.*chụp.*")
    if not camera_images.exists or camera_images.count == 0:
        camera_images = bot.d(className="android.widget.CheckBox")

    if camera_images.exists and camera_images.count > 0:
        unique_items = []
        seen_bounds = set()
        for idx in range(camera_images.count):
            try:
                img = camera_images[idx]
                info = img.info
                b = info.get("bounds")
                if b:
                    key = (b.get("left") // 10, b.get("top") // 10, b.get("right") // 10, b.get("bottom") // 10)
                    if key not in seen_bounds:
                        seen_bounds.add(key)
                        unique_items.append((img, info))
            except Exception as ex:
                logger.debug(f"Error inspecting photo item {idx}: {ex}")

        if unique_items:
            unique_items.sort(key=lambda x: (x[1].get('bounds', {}).get('top', 0), x[1].get('bounds', {}).get('left', 0)))
            total_avail = len(unique_items)
            actual_num = min(total_avail, max(1, target_num))
            target_indices = list(range(total_avail - 1, total_avail - 1 - actual_num, -1))
            bot.log(f"📸 Gallery has {total_avail} photo(s). Selecting {actual_num} photo(s) from bottom up (indices: {target_indices})...")

            # Deselect any checked photo that is NOT in target_indices
            for i in range(total_avail):
                if i not in target_indices:
                    try:
                        img_widget, info = unique_items[i]
                        if info.get("checked") or info.get("selected"):
                            bot.log(f"   🧹 Deselecting stale photo at index {i}...")
                            img_widget.click_exists(timeout=2)
                            bot.smart_sleep(0.3)
                    except Exception:
                        pass

            # Select target photos from bottom up
            for order, idx in enumerate(target_indices, start=1):
                try:
                    img_widget, info = unique_items[idx]
                    img_widget.click_exists(timeout=2)
                    selected_count += 1
                    bot.log(f"   ✔️ Selected photo item {order}/{actual_num} (index {idx}, bottom-up)")
                    bot.smart_sleep(0.6)
                except Exception as ce:
                    logger.debug(f"Error selecting photo index {idx}: {ce}")

            return selected_count

    bot.log("⚠️ Could not locate photo elements in Gallery.")
    return selected_count


# ==============================================================================
# STEP 9: CLICK 'NEXT' BUTTON AFTER PHOTO SELECTION
# ==============================================================================

def click_next_after_photos(bot: BaseAutomator, timeout: int = 15) -> bool:
    """
    STEP 9:
    - Clicks 'Next' / 'Tiếp' button to confirm selected photos and return to composer.
    """
    bot.log("➡️ [Step 9] Clicking 'Next' button to confirm selected photos...")

    next_keywords = ["next", "tiếp", "tiếp tục", "xong", "done", "chọn", "thêm"]

    start_time = time.time()
    while time.time() - start_time < timeout:
        if not bot.d:
            break

        post_btn = bot.d(textMatches=r"(?i)^Post$|^Đăng$") or bot.d(descriptionMatches=r"(?i)^Post$|^Đăng$")
        if post_btn.exists:
            bot.log("ℹ️ Returned to composer form. Post button is visible.")
            return True

        for kw in next_keywords:
            btn = bot.d(textMatches=f"(?i)^{kw}$")
            if btn.exists:
                bot.log(f"👆 Clicking '{kw}' button (via text)...")
                btn.click()
                bot.smart_sleep(2.0)
                return True

            desc_btn = bot.d(descriptionMatches=f"(?i)^{kw}$")
            if desc_btn.exists:
                bot.log(f"👆 Clicking '{kw}' button (via desc)...")
                desc_btn.click()
                bot.smart_sleep(2.0)
                return True

            w_btn = bot.get_button_by_text(kw, timeout=1)
            if w_btn and w_btn.exists:
                bot.log(f"👆 Clicking widget '{kw}'...")
                w_btn.click()
                bot.smart_sleep(2.0)
                return True

        bot.smart_sleep(1.0)

    bot.log("⚠️ Could not find Next button or already on composer form.")
    return True


# ==============================================================================
# STEP 10: CLICK 'POST' BUTTON
# ==============================================================================

def click_post_button(bot: BaseAutomator, timeout: int = 25) -> bool:
    """
    STEP 10:
    - Finds and clicks 'Post' button in composer.
    - Waits for post publication confirmation.
    """
    bot.log("🚀 [Step 10] Finding and clicking 'Post' button...")

    post_keywords = ["post", "đăng", "đăng bài", "publish", "chia sẻ"]

    start_time = time.time()
    clicked = False

    while time.time() - start_time < timeout:
        if not bot.d:
            break

        for kw in post_keywords:
            btn = bot.d(textMatches=f"(?i)^{kw}$")
            if btn.exists:
                bot.log(f"👆 Clicking '{kw}' button (via text)...")
                btn.click()
                clicked = True
                break

            desc_btn = bot.d(descriptionMatches=f"(?i)^{kw}$")
            if desc_btn.exists:
                bot.log(f"👆 Clicking '{kw}' button (via desc)...")
                desc_btn.click()
                clicked = True
                break

            w_btn = bot.get_button_by_text(kw, timeout=1)
            if w_btn and w_btn.exists:
                bot.log(f"👆 Clicking widget '{kw}'...")
                w_btn.click()
                clicked = True
                break

        if clicked:
            bot.log("⏳ Waiting for post to finish publishing (10s)...")
            bot.smart_sleep(10.0, 10.5)

            write_box = bot.d(textMatches=r"(?i).*Write something.*|.*Viết gì đó.*|.*Bạn đang nghĩ gì.*")
            if write_box.exists or not bot.d(textMatches=r"(?i)^Post$|^Đăng$").exists:
                bot.log("🎉 Post successfully published!")
                return True
            else:
                bot.smart_sleep(2.0)
                return True

        bot.smart_sleep(1.0)

    if not clicked:
        bot.log("❌ Could not find or click 'Post' button.")
        raise Exception("❌ Could not find or click 'Post' button.")

    return True


# ==============================================================================
# CLASS-BASED ACTION WRAPPER FOR MY-MANAGER.V2
# ==============================================================================

class FBDiscussionGroupAction:
    def __init__(self, automator: BaseAutomator, account: Account):
        self.automator = automator
        self.account = account
        if hasattr(self.automator, "__dict__"):
            self.automator.account_uid = self.account.uid
        self.detector = CheckpointDetector(automator.device)
        self.v1_bridge = CRMProductService()
        self.ai_service = GeminiService()

    def execute_discussion_pipeline(
        self,
        content: str,
        image_paths: Optional[List[str]] = None,
        group_id: Optional[str] = None,
        transaction_type: Optional[str] = "rental",
        max_scrolls: int = 2,
        property_id: Optional[str] = None,
        product_code: Optional[str] = None,
    ) -> bool:
        """Executes full 10-step Facebook Discussion Group pipeline."""
        logger.info(f"Starting 10-Step Discussion Group post pipeline for {self.account.uid} (Trans: '{transaction_type}')...")

        pushed_remotes: List[str] = []
        current_step = "step_0_push_media"
        is_success = False

        try:
            # Step 0: Deploy media to device gallery
            if image_paths:
                pushed_remotes = self.automator.push_media(image_paths)

            # Step 1: Open Groups tab list or specific group
            current_step = "step_1_open_groups"
            if group_id:
                clean_gid = str(group_id).strip().replace("https://www.facebook.com/groups/", "").strip("/")
                logger.info(f"Navigating directly to group {clean_gid}...")
                deeplink = f"fb://group/{clean_gid}"
                self.automator.launch_app("com.facebook.katana", deeplink)
                self.automator.smart_sleep(3.0)
            else:
                open_groups_tab_list(self.automator, timeout=20)

                # Checkpoint safety check
                is_cp, cp_msg = self.detector.is_checkpoint()
                if is_cp:
                    AccountRepository.update_status(self.account.uid, AccountStatus.CHECKPOINT, cp_msg)
                    return False

                # Step 2: Select random group matching transaction_type
                current_step = "step_2_select_random_group"
                select_random_group_by_transaction_type(
                    self.automator,
                    transaction_type=transaction_type,
                    max_scrolls=max_scrolls,
                    timeout=15
                )

            # Step 3: Click 'Write something...'
            current_step = "step_3_click_write_something"
            click_write_something_button(self.automator, timeout=15)

            # Check for Confirm Identity screen after clicking write something
            if check_and_handle_identity_confirmation(self.automator, self.account.uid):
                self.automator.log("🚨 Account required Confirm Identity after clicking write something. Aborting pipeline.")
                return False

            # Step 4: Click 'Create your post...' input field
            current_step = "step_4_click_create_post_field"
            click_create_post_input_field(self.automator, timeout=15)

            # Step 5: Input rewritten AI / template content
            current_step = "step_5_paste_content"
            paste_discussion_content(self.automator, content=content, timeout=15)

            # Step 6: Click 'Done' / 'Next'
            current_step = "step_6_click_done_or_next"
            click_done_or_next_button(self.automator, timeout=10)

            # Step 7 & 8: If images available, open Gallery and select photos
            if image_paths and pushed_remotes:
                current_step = "step_7_click_gallery_button"
                click_gallery_button(self.automator, timeout=15)

                current_step = "step_8_select_pushed_images"
                photo_count = min(len(image_paths), 5)
                select_pushed_images(self.automator, photo_count=photo_count, timeout=15)

                current_step = "step_9_click_next_after_photos"
                click_next_after_photos(self.automator, timeout=15)

            # Step 10: Click 'Post' button
            current_step = "step_10_click_post_button"
            click_post_button(self.automator, timeout=25)

            try:
                PostHistoryRepository.record_post(
                    account_uid=self.account.uid,
                    property_id=str(property_id or "custom"),
                    product_code=product_code,
                    action_name="discussion_group",
                    target_group=str(group_id) if group_id else "random_group",
                    post_type="discussion",
                    title=content.splitlines()[0][:120] if content else None,
                )
            except Exception as he:
                logger.warning(f"Failed to record post_history for {self.account.uid}: {he}")

            is_success = True
            logger.info(f"✅ Successfully completed Discussion Group action for account {self.account.uid}!")
            return True

        except Exception as e:
            logger.exception(f"Error during Discussion Group execution at {current_step}: {e}")
            return False

        finally:
            if not is_success:
                dump_error_view(self.automator, account_uid=self.account.uid, step_name=current_step)
            if pushed_remotes:
                self.automator.cleanup_media()

    def execute(
        self,
        use_v1_product: bool = True,
        use_ai: bool = True,
        group_id: Optional[str] = None,
        custom_content: Optional[str] = None,
        image_paths: Optional[List[str]] = None,
        transaction_type: Optional[str] = None
    ) -> bool:
        """
        Public entry point for 'discussion_group' action in my-manager.v2.
        - Fetches real estate listing from v1 DB if use_v1_product is True.
        - Rewrites post using Gemini AI in 100% natural Vietnamese if use_ai is True.
        - Executes the 10-step UIAutomator2 pipeline.
        """
        logger.info(f"Preparing Discussion Group action for {self.account.uid} (use_v1_product={use_v1_product}, use_ai={use_ai})...")

        category = getattr(self.account, 'category', 'real_estate') or 'real_estate'
        trans_type = transaction_type or getattr(self.account, 'transaction_type', 'rental') or 'rental'

        images: List[str] = list(image_paths or [])
        content: str = ""
        product = None

        if use_v1_product:
            product = self.v1_bridge.get_random_product_for_account(self.account, target_group=group_id)
            if not product:
                logger.warning(f"No active product found for category '{category}', transaction_type '{trans_type}' in v1 DB. Using fallback content.")
                content = custom_content or "Thảo luận chia sẻ bất động sản chính chủ Đà Lạt."
            else:
                prod_trans = str(product.get("transaction_type", "")).lower().strip()
                if prod_trans in ("rental", "1", "thue", "cho_thue"):
                    trans_type = "rental"
                elif prod_trans in ("sale", "0", "ban", "mua_ban"):
                    trans_type = "sale"

                is_rental = trans_type == "rental"
                raw_title, raw_desc = self.v1_bridge.format_product_summary(product)
                if not images:
                    images = self.v1_bridge.get_product_images(
                        str(product.get("id")), account_uid=self.account.uid
                    )[:5]

                if use_ai:
                    logger.info(f"Calling Gemini AI to rewrite discussion post (is_rental={is_rental})...")
                    rewritten = self.ai_service.rewrite_real_estate_post(
                        raw_title, raw_desc, is_rental=is_rental, account_uid=self.account.uid
                    )
                    if rewritten and len(rewritten.strip()) >= 15 and not rewritten.strip().startswith("```"):
                        content = rewritten.strip()
                    else:
                        content = f"{raw_title}\n\n{raw_desc}"
                else:
                    content = f"{raw_title}\n\n{raw_desc}"
        else:
            if custom_content:
                content = custom_content
            else:
                content = "Thảo luận bài viết bất động sản chính chủ Đà Lạt."

        return self.execute_discussion_pipeline(
            content=content,
            image_paths=images,
            group_id=group_id,
            transaction_type=trans_type,
            property_id=str(product.get("id")) if product else None,
            product_code=(product.get("product_code") or product.get("pid")) if product else None,
        )
