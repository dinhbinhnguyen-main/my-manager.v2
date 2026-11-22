"""Facebook group limit & identity confirmation check action.

Detects if an account is restricted from accessing groups or posting to groups
(e.g., 'Confirm your identity to access groups' / 'Record a video selfie' /
'Temporarily restricted from posting to groups' / Action block dialogs).
"""

import time
import logging
from typing import Tuple, Optional, List

from src.core.models import Account, AccountStatus
from src.db.repository import AccountRepository
from src.automation.base_automator import BaseAutomator
from src.automation.checkpoint_handler import CheckpointDetector

logger = logging.getLogger(__name__)

# Dual-language regex patterns for Group Limit & Identity Confirmation
GROUP_LIMIT_PATTERNS = [
    # 1. Identity confirmation to access / join groups (ImmersiveActivity / video selfie)
    r"(?i).*confirm your identity to access groups.*",
    r"(?i).*before you can access groups.*",
    r"(?i).*before you can join groups.*",
    r"(?i).*record a video selfie.*",
    r"(?i).*we noticed unusual activity.*",
    r"(?i).*xác nhận danh tính để truy cập nhóm.*",
    r"(?i).*trước khi có thể truy cập nhóm.*",
    r"(?i).*trước khi có thể tham gia nhóm.*",
    r"(?i).*quay video selfie.*",
    r"(?i).*hoạt động bất thường.*",
    r"(?i).*xác nhận danh tính.*nhóm.*",

    # 2. General Identity confirmation screen
    r"(?i).*confirm identity.*",
    r"(?i).*confirm your identity.*",
    r"(?i).*xác nhận danh tính.*",
    r"(?i).*xác minh danh tính.*",

    # 3. Action Block / Posting restriction in groups
    r"(?i).*temporarily restricted from (joining and )?posting to groups.*",
    r"(?i).*temporarily restricted from performing this action.*",
    r"(?i).*can't post to this group right now.*",
    r"(?i).*banned from buying and selling.*",
    r"(?i).*you can't use this feature right now.*",
    r"(?i).*you're temporarily blocked.*",
    r"(?i).*action blocked.*",
    r"(?i).*tạm thời bị hạn chế.*đăng bài.*nhóm.*",
    r"(?i).*tạm thời bị hạn chế.*tham gia.*đăng.*nhóm.*",
    r"(?i).*không thể đăng bài lên nhóm này.*",
    r"(?i).*cấm đăng bài bán hàng.*",
    r"(?i).*bạn tạm thời bị chặn.*",
    r"(?i).*hành động bị chặn.*",
    r"(?i).*bị tạm khóa.*",
]

# Raw lowercase substrings for fast XML hierarchy matching
GROUP_LIMIT_RAW_KEYWORDS = [
    "confirm your identity to access groups",
    "before you can access groups",
    "before you can join groups",
    "record a video selfie",
    "we noticed unusual activity",
    "xác nhận danh tính để truy cập nhóm",
    "trước khi có thể truy cập nhóm",
    "trước khi có thể tham gia nhóm",
    "quay video selfie",
    "hoạt động bất thường",
    "temporarily restricted from posting",
    "temporarily restricted from joining",
    "can't post to this group",
    "banned from buying and selling",
    "tạm thời bị hạn chế",
    "không thể đăng bài lên nhóm",
    "cấm đăng bài bán hàng",
    "confirm identity",
    "xác nhận danh tính",
]

# Selectors for group composer ('Write something...' / 'Sell something')
COMPOSER_PATTERNS = [
    r"(?i).*Write something.*",
    r"(?i).*Viết gì đó.*",
    r"(?i).*Bạn viết gì đi.*",
    r"(?i).*Bạn đang nghĩ gì.*",
    r"(?i).*Tạo bài viết.*",
    r"(?i).*Sell something.*",
    r"(?i).*Bán gì đó.*",
    r"(?i).*What are you selling.*",
]


class FBCheckGroupLimitAction:
    """Action to verify if a Facebook account has group restrictions or identity limits."""

    def __init__(self, automator: BaseAutomator, account: Account):
        self.automator = automator
        self.account = account
        self.detector = CheckpointDetector(automator.device)

    def log(self, message: str):
        logger.info(f"[{self.account.uid}] {message}")

    def check_limit_screen(self) -> Tuple[bool, str]:
        """
        Inspects current UI elements and XML dump for group limits or identity verification.
        Returns (is_limited, reason_detected).
        """
        if not self.automator or not self.automator.d:
            return False, ""

        try:
            # 1. Match UI elements by regex
            for pattern in GROUP_LIMIT_PATTERNS:
                text_el = self.automator.d(textMatches=pattern)
                desc_el = self.automator.d(descriptionMatches=pattern)
                if text_el.exists:
                    matched_txt = text_el.get_text() or pattern
                    return True, f"Matched UI text: '{matched_txt}'"
                if desc_el.exists:
                    matched_desc = desc_el.info.get("contentDescription") or pattern
                    return True, f"Matched UI description: '{matched_desc}'"

            # 2. Raw substring scan on XML hierarchy
            xml_dump = self.automator.d.dump_hierarchy().lower()
            for kw in GROUP_LIMIT_RAW_KEYWORDS:
                if kw in xml_dump:
                    return True, f"Matched XML keyword: '{kw}'"

        except Exception as e:
            logger.debug(f"[{self.account.uid}] Error checking limit screen: {e}")

        return False, ""

    def dismiss_limit_screen(self):
        """Attempts to dismiss the limit / identity confirmation screen cleanly."""
        if not self.automator or not self.automator.d:
            return

        try:
            # Check for 'Not now' / 'Lúc khác'
            not_now = self.automator.d(textMatches=r"(?i)Not now|Lúc khác")
            if not_now.exists:
                self.log("Clicking 'Not now' to dismiss limit screen...")
                not_now.click()
                self.automator.smart_sleep(1.0)
                return

            not_now_desc = self.automator.d(descriptionMatches=r"(?i)Not now|Lúc khác")
            if not_now_desc.exists:
                self.log("Clicking 'Not now' (desc) to dismiss limit screen...")
                not_now_desc.click()
                self.automator.smart_sleep(1.0)
                return

            # Check for 'Close' / 'Đóng'
            close_btn = self.automator.d(descriptionMatches=r"(?i)Close|Đóng")
            if close_btn.exists:
                self.log("Clicking 'Close' (desc) to dismiss limit screen...")
                close_btn.click()
                self.automator.smart_sleep(1.0)
                return

            close_txt = self.automator.d(textMatches=r"(?i)Close|Đóng")
            if close_txt.exists:
                self.log("Clicking 'Close' (text) to dismiss limit screen...")
                close_txt.click()
                self.automator.smart_sleep(1.0)
                return

            # Fallback: ESC key
            self.automator.d.shell("input keyevent 111")
            self.automator.smart_sleep(0.5)

        except Exception as e:
            logger.debug(f"[{self.account.uid}] Error dismissing limit screen: {e}")

    def _find_and_click_composer(self) -> bool:
        """Finds and clicks composer button ('Write something...' / 'Sell something')."""
        for _ in range(2):
            for p in COMPOSER_PATTERNS:
                btn_txt = self.automator.d(textMatches=p)
                if btn_txt.exists:
                    self.log(f"Found composer via text: '{p}'. Clicking...")
                    btn_txt.click()
                    return True

                btn_desc = self.automator.d(descriptionMatches=p)
                if btn_desc.exists:
                    self.log(f"Found composer via desc: '{p}'. Clicking...")
                    btn_desc.click()
                    return True

            # Scroll down slightly to find composer
            self.automator.scroll_down()
            self.automator.smart_sleep(1.5)

        return False

    def execute(self, group_id: Optional[str] = None, timeout: int = 20) -> bool:
        """
        Executes group limit verification for this account.
        
        Args:
            group_id: Optional Facebook group ID to check against.
                      If None, opens 'fb://groups/tab/list' or a known fallback group.
            timeout: Seconds to wait for pages to load.

        Returns:
            bool: True if account has full group access (no limit),
                  False if limited, in checkpoint, or unable to access groups.
        """
        self.log(f"🔍 Starting group limit check for UID {self.account.uid} (target group: {group_id or 'groups tab'})...")

        # Determine deeplink
        target_group = str(group_id).strip() if group_id else None
        if target_group:
            deeplink = f"fb://group/{target_group}"
        else:
            deeplink = "fb://groups/tab/list"

        try:
            # 1. Reset app state and launch via deeplink
            if self.automator.d:
                self.automator.d.app_stop("com.facebook.katana")
                self.automator.d.press("home")
            self.automator.smart_sleep(1.0)

            self.log(f"🚀 Opening Facebook via deeplink: '{deeplink}'...")
            self.automator.launch_app("com.facebook.katana", deeplink)

            # Wait progressively for app to load completely (polling for popups, checkpoints, limits)
            wait_limit = int(timeout) if timeout is not None else 20
            self.log(f"⏳ Waiting up to {wait_limit}s for Facebook to load and stabilize...")
            start_t = time.time()
            while time.time() - start_t < wait_limit:
                self.automator.smart_sleep(1.5)
                self.automator.handle_system_popups()

                # Check checkpoint
                is_cp, cp_msg = self.detector.is_checkpoint()
                if is_cp:
                    self.log(f"🚨 Checkpoint detected during group limit check: {cp_msg}")
                    AccountRepository.update_status(self.account.uid, AccountStatus.CHECKPOINT, note=f"Checkpoint: {cp_msg}")
                    return False

                # Check limit / identity confirmation
                is_limited, limit_msg = self.check_limit_screen()
                if is_limited:
                    self.log(f"🚨 [GROUP LIMIT DETECTED] Screen matches limit condition: {limit_msg}")
                    AccountRepository.update_status(self.account.uid, AccountStatus.LIMITED, note="Confirm identify")
                    self.dismiss_limit_screen()
                    return False

                # Check if group page or groups tab has finished loading
                if self.automator.d:
                    cur_app = self.automator.d.app_current()
                    if cur_app and cur_app.get("package") == "com.facebook.katana":
                        has_group_ui = (
                            self.automator.d(textMatches=r"(?i).*Your groups.*|.*Nhóm của bạn.*|.*Write something.*|.*Viết gì đó.*|.*Sell something.*|.*Bán gì đó.*").exists
                            or self.automator.d(className="androidx.recyclerview.widget.RecyclerView").exists
                        )
                        # Give at least 8s of initial loading before breaking early
                        if has_group_ui and (time.time() - start_t >= 8.0):
                            self.log(f"✔️ Facebook group interface recognized after {time.time() - start_t:.1f}s.")
                            break

            # 2. Final check after initial loading window
            is_cp, cp_msg = self.detector.is_checkpoint()
            if is_cp:
                self.log(f"🚨 Checkpoint detected: {cp_msg}")
                AccountRepository.update_status(self.account.uid, AccountStatus.CHECKPOINT, note=f"Checkpoint: {cp_msg}")
                return False

            is_limited, limit_msg = self.check_limit_screen()
            if is_limited:
                self.log(f"🚨 [GROUP LIMIT DETECTED] Screen matches limit condition: {limit_msg}")
                AccountRepository.update_status(self.account.uid, AccountStatus.LIMITED, note="Confirm identify")
                self.dismiss_limit_screen()
                return False

            # 4. If opened groups tab list without specific group, try to click first group item
            if not target_group:
                self.automator.smart_sleep(3.0)
                # Check again in case groups tab took longer to load
                is_limited, limit_msg = self.check_limit_screen()
                if is_limited:
                    self.log(f"🚨 [GROUP LIMIT DETECTED] On Groups Tab: {limit_msg}")
                    AccountRepository.update_status(self.account.uid, AccountStatus.LIMITED, note="Confirm identify")
                    self.dismiss_limit_screen()
                    return False

                # Click first visible group card/button in groups tab
                try:
                    group_items = self.automator.d(className="android.widget.Button")
                    clicked = False
                    for idx in range(min(len(group_items), 10)):
                        item = group_items[idx]
                        if not item.exists:
                            continue
                        txt = (item.get_text() or "").strip()
                        desc = (item.info.get("contentDescription") or "").strip()
                        combined = f"{txt} {desc}".lower()
                        # Skip system navigation headers
                        if any(sys_kw in combined for sys_kw in ["search", "create", "pinned", "other", "edit", "back", "setting"]):
                            continue
                        self.log(f"Clicking group item '{txt or desc}' to test entry...")
                        item.click()
                        clicked = True
                        break

                    if not clicked:
                        fallback_group = "5857815244230418"
                        self.log(f"No group item clicked from tab, opening fallback group: {fallback_group}...")
                        self.automator.launch_app("com.facebook.katana", f"fb://group/{fallback_group}")

                except Exception as click_err:
                    self.log(f"Could not click group item: {click_err}. Trying fallback group...")
                    self.automator.launch_app("com.facebook.katana", "fb://group/5857815244230418")

                self.log("⏳ Waiting 6.0s for group page to load...")
                self.automator.smart_sleep(6.0)

                # Check for limit screen after entering group
                is_limited, limit_msg = self.check_limit_screen()
                if is_limited:
                    self.log(f"🚨 [GROUP LIMIT DETECTED] After entering group: {limit_msg}")
                    AccountRepository.update_status(self.account.uid, AccountStatus.LIMITED, note="Confirm identify")
                    self.dismiss_limit_screen()
                    return False

            # 5. Try clicking composer to check for posting restrictions / action block
            self.log("Testing composer access ('Write something...' / 'Sell something')...")
            composer_clicked = self._find_and_click_composer()
            self.log("⏳ Waiting 4.0s for composer or block dialog...")
            self.automator.smart_sleep(4.0)

            # Check for limit / action block dialog triggered by clicking composer
            is_limited, limit_msg = self.check_limit_screen()
            if is_limited:
                self.log(f"🚨 [GROUP LIMIT DETECTED] Upon clicking composer: {limit_msg}")
                AccountRepository.update_status(self.account.uid, AccountStatus.LIMITED, note="Confirm identify")
                self.dismiss_limit_screen()
                return False

            if composer_clicked:
                self.log("✔️ Composer opened successfully without any restriction dialogs.")
                # Cleanly dismiss composer
                self.automator.d.shell("input keyevent 111")
                self.automator.smart_sleep(0.5)
                # Discard draft popup if appears
                discard_btn = self.automator.d(textMatches=r"(?i)Discard|Bỏ bài viết|Bỏ bản nháp|Bỏ")
                if discard_btn.exists:
                    discard_btn.click()
                    self.automator.smart_sleep(0.5)

            # 6. Verify account status - if no limits detected, account has group access
            self.log(f"✅ [GROUP LIMIT CHECK PASSED] Account UID {self.account.uid} has full group access (Not limited).")
            # Only update status to LIVE if currently IDLE or LIMITED
            current_status = self.account.status
            if current_status in [AccountStatus.IDLE, AccountStatus.LIMITED]:
                AccountRepository.update_status(self.account.uid, AccountStatus.LIVE, note="Group access OK")

            return True

        except Exception as e:
            self.log(f"❌ Error during group limit check: {e}")
            return False
