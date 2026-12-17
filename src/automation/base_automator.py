import re
import time
import random
import logging
import xml.etree.ElementTree as ET
from typing import Optional, List, Tuple, Any
import uiautomator2 as u2

from src.automation.adb_client import ADBClient

logger = logging.getLogger(__name__)


class BaseAutomator:
    def __init__(self, adb_port: int, package_name: str = "com.facebook.katana"):
        self.adb_port = adb_port
        self.package_name = package_name
        self.adb_client = ADBClient(port=adb_port)
        self.device: Optional[u2.Device] = None

    @property
    def device_id(self) -> str:
        """Convenience property for device identifier."""
        return str(self.adb_port)

    def log(self, message: str, level: Optional[str] = None):
        """Unified logging method compatible with v1 scripts, routing to semantic log levels."""
        if level:
            lvl = level.lower()
            if lvl == "success":
                logger.success(message) if hasattr(logger, "success") else logger.info(message)
                return
            elif lvl in ("error", "failed"):
                logger.error(message)
                return
            elif lvl in ("warning", "warn"):
                logger.warning(message)
                return
            elif lvl == "debug":
                logger.debug(message)
                return

        msg_lower = message.lower()
        if any(k in message for k in ["❌", "✖"]) or any(k in msg_lower for k in ["failed", "error:"]):
            logger.error(message)
        elif "⚠️" in message or "warning" in msg_lower or "warn" in msg_lower:
            logger.warning(message)
        elif any(k in message for k in ["✔️", "✔", "✅"]) or any(k in msg_lower for k in ["successfully", "succeeded", "completed"]):
            logger.success(message) if hasattr(logger, "success") else logger.info(message)
        else:
            logger.info(message)

    def initialize(self, max_retries: int = 5, retry_delay: float = 3.0) -> bool:
        """Connects ADB and initializes UIAutomator2 driver with background watchers, retrying until Android framework is ready."""
        if not self.adb_client.connect():
            return False

        # Ensure Android system has finished booting
        self.adb_client.wait_for_boot(timeout_sec=20)

        for attempt in range(1, max_retries + 1):
            try:
                self.device = u2.connect(self.adb_client.target)
                # Test connectivity to ensure Android AccessibilityService / SystemServer is ready
                _ = self.device.info
                self.adb_client.disable_soft_keyboard()
                self._setup_watchers()
                logger.info(f"UIAutomator2 connected & watchers active on {self.adb_client.target} (Attempt {attempt})")
                return True
            except Exception as e:
                logger.warning(
                    f"UIAutomator2 connection attempt {attempt}/{max_retries} on port {self.adb_port} failed ({e}). "
                    f"Waiting {retry_delay}s for Android framework services to be ready..."
                )
                time.sleep(retry_delay)

        logger.error(f"UIAutomator2 connection permanently failed on port {self.adb_port} after {max_retries} attempts.")
        return False

    def _setup_watchers(self):
        """Registers background watchers to auto-dismiss system popups."""
        if not self.device:
            return
        try:
            self.device.watcher("ALLOW_PERMISSION").when(
                "//android.widget.Button[contains(@text, 'Cho phép') or contains(@text, 'Allow') or contains(@text, 'CHO PHÉP')]"
            ).click()
            self.device.watcher("CLOSE_POPUP").when(
                "//android.widget.Button[contains(@text, 'Đóng') or contains(@text, 'Bỏ qua') or contains(@text, 'Lúc khác') or contains(@text, 'Close') or contains(@text, 'Skip') or contains(@text, 'Later')]"
            ).click()
            self.device.watcher("OK_BUTTON").when(
                "//android.widget.Button[@text='OK' or @text='Ok' or @text='ok']"
            ).click()
            self.device.watcher.start(interval=5.0)
        except Exception as e:
            logger.warning(f"Could not setup watchers: {e}")

    def stop_watchers(self):
        """Stops and removes active background watchers."""
        if not self.device:
            return
        try:
            if hasattr(self.device, "watcher"):
                self.device.watcher.reset()
        except Exception:
            pass

    def close(self):
        """Safely cleans up UIAutomator2 watchers and closes connection."""
        self.stop_watchers()
        self.device = None

    @property
    def d(self) -> Optional[u2.Device]:
        return self.device

    def get_elements_by_widget(self, widget_class: str, timeout: float = 10.0):
        """Retrieves UI elements of a specific widget class, waiting for them to appear."""
        selector = self.device(className=widget_class) if self.device else None
        if selector and timeout > 0:
            start_time = time.time()
            while time.time() - start_time < timeout:
                if selector.exists:
                    return selector
                time.sleep(0.5)
        return selector

    def get_widget_by_text(self, class_name: str, text: str, exact: bool = False, timeout: float = 10.0):
        """Finds a specific Android widget by its class name using 'text' or 'content-desc'."""
        if not self.device:
            return None
        safe_text = re.escape(text)
        text_pattern = f"(?i)^{safe_text}$" if exact else f"(?i).*{safe_text}.*"
        widget_text = self.device(className=class_name, textMatches=text_pattern)
        widget_desc = self.device(className=class_name, descriptionMatches=text_pattern)
        widget_native = self.device(className=class_name, text=text) if exact else self.device(className=class_name, textContains=text)

        if timeout > 0:
            start_time = time.time()
            while time.time() - start_time < timeout:
                if widget_text.exists: return widget_text
                if widget_desc.exists: return widget_desc
                if widget_native.exists: return widget_native
                time.sleep(0.5)

        if widget_text.exists: return widget_text
        if widget_desc.exists: return widget_desc
        return widget_native

    def get_button_by_text(self, text: str, exact: bool = False, timeout: float = 10.0):
        """Finds a Button or TextView based on either 'text' or 'content-desc' attributes."""
        if not self.device:
            return None
        safe_text = re.escape(text)
        text_pattern = f"(?i)^{safe_text}$" if exact else f"(?i).*{safe_text}.*"
        btn_text = self.device(className="android.widget.Button", textMatches=text_pattern, enabled=True)
        tv_text = self.device(className="android.widget.TextView", textMatches=text_pattern, enabled=True)
        btn_desc = self.device(className="android.widget.Button", descriptionMatches=text_pattern, enabled=True)
        tv_desc = self.device(className="android.widget.TextView", descriptionMatches=text_pattern, enabled=True)

        if timeout > 0:
            start_time = time.time()
            while time.time() - start_time < timeout:
                if btn_text.exists: return btn_text
                if tv_text.exists: return tv_text
                if btn_desc.exists: return btn_desc
                if tv_desc.exists: return tv_desc
                time.sleep(0.5)

        if btn_text.exists: return btn_text
        if tv_text.exists: return tv_text
        if btn_desc.exists: return btn_desc
        return tv_desc

    def get_interactable_from_parent(
        self, parent_selector, child_class: str = "android.view.ViewGroup", text: str = "", timeout: float = 10.0
    ):
        """Finds a child element within a parent container."""
        if not parent_selector or not parent_selector.exists:
            return parent_selector
        safe_text = re.escape(text)
        pattern = f"(?i).*{safe_text}.*"
        child_by_text = parent_selector.child(className=child_class, textMatches=pattern)
        child_by_desc = parent_selector.child(className=child_class, descriptionMatches=pattern)

        if timeout > 0:
            start_time = time.time()
            while time.time() - start_time < timeout:
                if child_by_text.exists: return child_by_text
                if child_by_desc.exists: return child_by_desc
                time.sleep(0.5)

        if child_by_text.exists: return child_by_text
        return child_by_desc

    def swipe_widget_to_center(self, widget, duration: float = 0.5) -> bool:
        """Swipes the screen to move a visible Widget to the center of the display.
        Clamps starting position to avoid statusbar (<22%) and navbar (>78%).
        """
        if not widget or not widget.exists or not self.device:
            return False
        try:
            screen_info = self.device.info
            screen_center_x = screen_info.get("displayWidth", 720) // 2
            screen_center_y = screen_info.get("displayHeight", 1280) // 2
            widget_center_x, raw_wy = widget.center()
            
            # Avoid swiping starting from statusbar top (<22%) or navbar bottom (>78%)
            h = screen_info.get("displayHeight", 1280)
            widget_center_y = min(max(raw_wy, int(h * 0.22)), int(h * 0.78))
            
            self.device.swipe(widget_center_x, widget_center_y, screen_center_x, screen_center_y, duration=duration)
            self.smart_sleep(0.8, 1.2)
            return True
        except Exception as e:
            logger.warning(f"Error while swiping widget to center: {e}")
            return False

    def _get_screen_signature(self) -> int:
        """Generates a unique signature of the screen content to detect scroll changes."""
        if not self.device:
            return 0
        try:
            xml_dump = self.device.dump_hierarchy()
            root = ET.fromstring(xml_dump)
            texts = []
            for node in root.iter():
                pkg = node.attrib.get("package", "")
                if "systemui" not in pkg.lower():
                    text = node.attrib.get("text", "")
                    desc = node.attrib.get("content-desc", "")
                    if text: texts.append(text)
                    if desc: texts.append(desc)
            return hash("".join(texts))
        except Exception:
            return 0

    def launch(self, deeplink: Optional[str] = None):
        """Launches target app, optionally using an Android Deep Link URL."""
        package = self.package_name or "com.facebook.katana"
        if package == "com.facebook.katana":
            target_deeplink = deeplink or "fb://feed"
            if self.device:
                logger.info(f"Launching Facebook app via Deep Link: '{target_deeplink}'")
                cmd = f"am start -a android.intent.action.VIEW -d '{target_deeplink}' {package}"
                self.device.shell(cmd)
            else:
                self.adb_client.launch_app(package)
            self.smart_sleep(2.0, 3.5)
            return

        if not self.device:
            self.adb_client.launch_app(package)
            return

        if deeplink:
            logger.info(f"Launching app via Deep Link: '{deeplink}'")
            cmd = f"am start -a android.intent.action.VIEW -d '{deeplink}' {package}"
            self.device.shell(cmd)
        else:
            self.device.app_start(package, stop=False)
        self.smart_sleep(2.0, 4.0)

    def _get_foreground_package(self) -> Optional[str]:
        """Returns current foreground package via UIAutomator2, checking mFocusedApp if translucent."""
        if not self.device:
            return None
        curr_pkg = None
        try:
            curr = self.device.app_current()
            if isinstance(curr, dict):
                curr_pkg = curr.get("package")
        except Exception:
            pass
        if curr_pkg and curr_pkg != "com.android.launcher3":
            return curr_pkg
        try:
            res = self.device.shell("dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'")
            out = getattr(res, "output", None) or str(res or "")
            if self.package_name and self.package_name in out:
                return self.package_name
        except Exception:
            pass
        return curr_pkg

    def open_facebook_app(self, deeplink: str = "fb://feed", max_attempts: int = 4) -> bool:
        """
        Launches Facebook application with a multi-attempt retry loop, handling APK check,
        deep linking (fb://feed), component launch fallback, and system popup dismissal.
        Similar to the resilient flow in FBLoginAction.
        """
        from src.redroid.apk_installer import get_default_fb_apk_path
        package = self.package_name or "com.facebook.katana"

        # 1. Ensure app is installed
        try:
            if not self.adb_client.is_app_installed(package):
                fb_apk_path = get_default_fb_apk_path()
                if fb_apk_path.exists():
                    logger.info(f"Facebook app not installed on port {self.adb_port}. Installing from {fb_apk_path}...")
                    self.adb_client.install_apk(str(fb_apk_path))
                    time.sleep(3.0)
                else:
                    logger.warning(f"Facebook app '{package}' is not installed and APK not found at {fb_apk_path}.")
        except Exception as e:
            logger.warning(f"Error checking/installing Facebook APK on port {self.adb_port}: {e}")

        # 2. Multi-attempt launch loop
        for attempt in range(1, max_attempts + 1):
            logger.info(f"Launching Facebook app via '{deeplink}' (Attempt {attempt}/{max_attempts})...")
            try:
                # Launch via am start with deeplink (or LoginActivity after first failed attempt)
                launch_cmd = (
                    f"am start -n {package}/.LoginActivity"
                    if attempt > 1
                    else f"am start -a android.intent.action.VIEW -d '{deeplink}' {package}"
                )
                if self.device:
                    self.device.shell(launch_cmd)
                else:
                    self.adb_client.execute_shell(launch_cmd)

                self.smart_sleep(2.5, 3.5)
                self.handle_system_popups()

                # Poll briefly for cold-start on slower VMs (e.g. Lima/SwiftShader)
                curr_pkg = None
                wait_deadline = time.time() + 10.0
                while time.time() < wait_deadline:
                    curr_pkg = self._get_foreground_package()
                    if curr_pkg == package:
                        logger.info(f"Facebook app opened successfully on attempt {attempt}/{max_attempts}.")
                        return True
                    time.sleep(1.0)

                # Fallback launch using LoginActivity
                logger.warning(f"Facebook app not in foreground after attempt {attempt}/{max_attempts} (current: '{curr_pkg}'). Retrying...")
                if self.device:
                    try:
                        self.device.shell(f"am start -n {package}/.LoginActivity")
                    except Exception:
                        pass
                time.sleep(4.0)
                if self._get_foreground_package() == package:
                    logger.info(f"Facebook app opened successfully via fallback on attempt {attempt}/{max_attempts}.")
                    return True
            except Exception as e:
                logger.warning(f"Error during Facebook launch attempt {attempt}/{max_attempts}: {e}")
                time.sleep(2.0)

        logger.error(f"Failed to open Facebook app ('{package}') after {max_attempts} attempts!")
        return False

    def ensure_foreground(self):
        """Ensures target app remains in foreground."""
        if not self.device:
            return
        try:
            curr = self.device.app_current()
            if curr.get("package") != self.package_name:
                logger.info(f"App '{self.package_name}' minimized or closed (current: '{curr.get('package')}'). Relaunching...")
                if self.package_name == "com.facebook.katana":
                    self.launch(deeplink="fb://feed")
                else:
                    self.launch()
        except Exception as e:
            logger.warning(f"Error checking app foreground state: {e}")

    def stop(self):
        """Stops target app."""
        if self.device:
            self.device.app_stop(self.package_name)
        else:
            self.adb_client.stop_app(self.package_name)

    def smart_sleep(self, min_sec: Optional[float] = None, max_sec: Optional[float] = None):
        """Sleeps for a random duration (min_sec..max_sec) or fixed duration (min_sec) to mimic human pause."""
        if min_sec is not None and max_sec is not None:
            time.sleep(random.uniform(min_sec, max_sec))
        elif min_sec is not None:
            time.sleep(min_sec)
        else:
            time.sleep(random.uniform(1.5, 3.5))

    def click_element(self, text: Optional[str] = None, resource_id: Optional[str] = None, xpath: Optional[str] = None, timeout: float = 10.0) -> bool:
        """Clicks an element by text, resource-id, or xpath with smart waiting."""
        if not self.device:
            return False

        try:
            if text:
                elem = self.device(text=text)
            elif resource_id:
                elem = self.device(resourceId=resource_id)
            elif xpath:
                elem = self.device.xpath(xpath)
            else:
                return False

            if elem.wait(timeout=timeout):
                elem.click()
                self.smart_sleep(1.0, 2.0)
                return True
        except Exception as e:
            logger.warning(f"Click element failed (text={text}, resource_id={resource_id}): {e}")
        return False

    def input_text(self, text: str, resource_id: Optional[str] = None, xpath: Optional[str] = None):
        """Inputs text into target field."""
        if not self.device:
            return

        if resource_id:
            elem = self.device(resourceId=resource_id)
            elem.click()
            self.smart_sleep(0.5, 1.0)
            elem.set_text(text)
        elif xpath:
            elem = self.device.xpath(xpath)
            elem.click()
            self.smart_sleep(0.5, 1.0)
            elem.set_text(text)
        else:
            self.device.send_keys(text)
        self.smart_sleep(0.8, 1.5)

    def swipe_up(self, scale: float = 0.6):
        """Swipes screen up (scrolls content down).
        Never touches the top statusbar (<22%) or bottom navigation bar (>78%).
        """
        if not self.device:
            return
        w, h = self.device.window_size()
        sy = int(h * 0.70)
        ey = max(int(h * 0.25), int(h * (0.70 - scale * 0.45)))
        self.device.swipe(w // 2, sy, w // 2, ey, steps=10)

    def swipe_down(self, scale: float = 0.4):
        """Swipes screen down (scrolls content up / re-read).
        Never touches the top statusbar (<22%) or bottom navigation bar (>78%).
        """
        if not self.device:
            return
        w, h = self.device.window_size()
        sy = int(h * 0.30)
        ey = min(int(h * 0.75), int(h * (0.30 + scale * 0.45)))
        self.device.swipe(w // 2, sy, w // 2, ey, steps=10)

    def try_click_see_more(self) -> bool:
        """Clicks 'See more' text expansion button if visible.

        Strictly excludes 3-dot overflow options menu ('See more options...', 'More options...').
        """
        if not self.device:
            return False

        # Dismiss 3-dots options sheet if accidentally open
        for kw in ["Save post", "Lưu bài viết", "Hide post", "Ẩn bài viết", "Report post", "Báo cáo bài viết"]:
            if self.device(text=kw).exists:
                logger.info(f"Detected open options bottom sheet ('{kw}'). Dismissing with Back...")
                self.device.press("back")
                self.smart_sleep(0.5, 1.0)
                break

        # 1. Native UIAutomator2 regex - exact match on text or description
        see_more_pattern = r"(?i)^(\.\.\.\s*|…\s*)?(See more|Xem thêm)$"
        btn = self.device(textMatches=see_more_pattern)
        if not btn.exists:
            btn = self.device(descriptionMatches=see_more_pattern)

        if btn.exists:
            try:
                info = btn.info
                desc = (info.get("contentDescription") or "").lower()
                text = (info.get("text") or "").lower()
                if "option" not in desc and "tùy chọn" not in desc and "option" not in text and "tùy chọn" not in text:
                    btn.click()
                    self.smart_sleep(1.5, 2.5)
                    return True
            except Exception as e:
                logger.debug(f"Error clicking see more button: {e}")

        # 2. Robust XPath fallback (strictly excluding options menu)
        xpaths = [
            "//*[(contains(@text, 'See more') or contains(@text, 'Xem thêm') or contains(@text, 'See More') or contains(@text, '… Xem thêm') or contains(@text, '… See more')) and not(contains(@text, 'option')) and not(contains(@text, 'tùy chọn')) and not(contains(@content-desc, 'option')) and not(contains(@content-desc, 'tùy chọn'))]",
            "//*[@clickable='true' and (@content-desc='See more' or @content-desc='Xem thêm' or @content-desc='See More')]"
        ]
        for xp in xpaths:
            elem = self.device.xpath(xp)
            if elem.exists:
                try:
                    elem.click()
                    self.smart_sleep(1.5, 2.5)
                    return True
                except Exception as e:
                    logger.debug(f"Error clicking see more via xpath: {e}")
        return False

    def try_like_post(self) -> bool:
        """Likes current post if an unliked button is visible on screen.

        Strictly excludes already liked posts ('Like button, pressed', 'Reacted:', 'Đã thích', etc.).
        """
        if not self.device:
            return False

        # Dismiss 3-dots options sheet if open
        for kw in ["Save post", "Lưu bài viết", "Hide post", "Ẩn bài viết"]:
            if self.device(text=kw).exists:
                logger.info(f"Detected open options bottom sheet ('{kw}'). Dismissing with Back...")
                self.device.press("back")
                self.smart_sleep(0.5, 1.0)
                break

        # Regex pattern matching UNLIKED states only
        # Word boundary \bpressed\b matches 'pressed' but NOT 'unpressed'
        unliked_pattern = r"(?i)^(?!.*(\bpressed\b|đã nhấn|reacted|đã thích)).*(Like button|Nút thích|Nút Thích|^Like$|^Thích$)"

        # 1. Native UIAutomator2 search
        like_btn = self.device(className="android.widget.Button", descriptionMatches=unliked_pattern)
        if not like_btn.exists:
            like_btn = self.device(descriptionMatches=unliked_pattern)
        if not like_btn.exists:
            like_btn = self.device(className="android.widget.Button", textMatches=r"(?i)^(Like|Thích)$")

        if like_btn.exists:
            try:
                # Check button bounds to ensure it's comfortably inside visible viewport
                bounds = like_btn.info.get("bounds", {})
                top = bounds.get("top", 0)
                bottom = bounds.get("bottom", 0)
                display_h = self.device.info.get("displayHeight", 1920)
                if top < 120 or bottom > display_h - 100:
                    logger.debug(f"Like button out of safe viewport bounds ([top={top}, bottom={bottom}]). Skipping.")
                else:
                    like_btn.click()
                    self.smart_sleep(1.5, 2.5)
                    return True
            except Exception as e:
                logger.debug(f"Error clicking like button: {e}")

        # 2. Robust XPath fallback (excluding already-liked indicators)
        xpaths = [
            "//android.widget.Button[(contains(@content-desc, 'Like button') or contains(@content-desc, 'Nút thích') or contains(@content-desc, 'Nút Thích') or @content-desc='Like' or @content-desc='Thích') and not(contains(@content-desc, ', pressed')) and not(contains(@content-desc, 'đã nhấn')) and not(contains(@content-desc, 'Reacted')) and not(contains(@content-desc, 'Đã thích'))]",
            "//android.widget.Button[(@text='Like' or @text='Thích') and not(contains(@content-desc, ', pressed')) and not(contains(@content-desc, 'đã nhấn'))]",
            "//*[@clickable='true' and (contains(@content-desc, 'Like button') or contains(@content-desc, 'Nút thích')) and not(contains(@content-desc, ', pressed')) and not(contains(@content-desc, 'đã nhấn')) and not(contains(@content-desc, 'Reacted'))]"
        ]
        for xp in xpaths:
            elem = self.device.xpath(xp)
            if elem.exists:
                try:
                    elem.click()
                    self.smart_sleep(1.5, 2.5)
                    return True
                except Exception as e:
                    logger.debug(f"Error clicking like via xpath: {e}")
        return False

    def scroll_down(self, steps: int = 10, *args, **kwargs):
        """Legacy helper for swipe up."""
        self.swipe_up(scale=0.6)
        self.smart_sleep(1.5, 3.0)

    def handle_system_popups(self):
        """Manually check system permission popups."""
        if not self.device:
            return
        popup_texts = ["Cho phép", "Allow", "WHILE USING THE APP", "Trong khi dùng ứng dụng", "Đồng ý", "Accept", "OK"]
        for txt in popup_texts:
            if self.device(text=txt).exists:
                self.device(text=txt).click()
                self.smart_sleep(0.5, 1.0)

    def launch_app(self, package_name: Optional[str] = None, deeplink: Optional[str] = None):
        """Launches target package, optionally with a deeplink URL."""
        pkg = package_name or self.package_name
        if deeplink:
            self.launch(deeplink=deeplink)
        else:
            if self.device:
                self.device.app_start(pkg, stop=False)
            else:
                self.adb_client.launch_app(pkg)
            self.smart_sleep(2.0, 3.0)

    def push_media(self, image_paths: List[str], user_id: int = 0) -> List[str]:
        """Cleans existing media, prepares storage, and pushes new images to Redroid gallery."""
        import os
        from pathlib import Path
        pushed_remotes: List[str] = []
        if not self.adb_client:
            return pushed_remotes

        self.log("🧹 Preparing device media storage...")
        self.adb_client.clear_media_storage()
        self.adb_client.ensure_storage_ready()
        self.adb_client.grant_app_permissions(self.package_name)

        if not image_paths:
            return pushed_remotes

        self.log(f"📤 Pushing {len(image_paths)} image(s) to Redroid device storage...")
        for idx, img in enumerate(image_paths):
            if not os.path.exists(img):
                self.log(f"⚠️ Image not found on host: {img}", level="warning")
                continue
            ext = Path(img).suffix.lower() or ".jpg"
            remote_path = f"/sdcard/DCIM/Camera/media_{idx}{ext}"
            if self.adb_client.push_file(img, remote_path):
                pushed_remotes.append(remote_path)
                self.adb_client.scan_media_file(remote_path)
            else:
                self.log(f"❌ Failed to push image: {img}", level="error")

        self.smart_sleep(1.5, 2.5)
        return pushed_remotes

    def cleanup_media(self):
        """Cleans up leftover media and temporary files on Redroid container."""
        if self.adb_client:
            self.adb_client.clear_media_storage()

    def is_keyboard_shown(self) -> bool:
        """Checks if soft keyboard is currently visible on screen."""
        try:
            if self.device:
                res = self.device.shell("dumpsys input_method")
                output = res.output if hasattr(res, 'output') else str(res)
                if "mInputShown=true" in output or "mIsInputViewShown=true" in output:
                    return True
        except Exception:
            pass
        return False

    def hide_keyboard(self) -> bool:
        """Hides on-screen soft keyboard using KEYCODE_ESCAPE (never back)."""
        try:
            if self.adb_client:
                self.adb_client.disable_soft_keyboard()
            if self.device:
                self.device.shell("input keyevent 111")
                self.smart_sleep(0.3)
                return True
        except Exception as e:
            logger.debug(f"Could not hide keyboard: {e}")
        return False

    def check_is_logged_in(self, timeout: float = 3.0, wait_after_launch: float = 0.0) -> Tuple[bool, str]:
        """Checks if Facebook app on this device/container is currently logged in."""
        from src.automation.facebook.login import check_is_logged_in
        return check_is_logged_in(self, timeout=timeout, wait_after_launch=wait_after_launch)

    def is_logged_in(self) -> bool:
        """Returns True if Facebook app on this device/container is currently logged in."""
        from src.automation.facebook.login import is_logged_in
        return is_logged_in(self)

    def teardown(self):
        """Teardown alias for close."""
        self.close()


