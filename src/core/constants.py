"""Global constants for Redroid FB Manager (my-manager.v2)."""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"
APK_DIR = DATA_DIR / "apks"
DUMPS_DIR = DATA_DIR / "dumps"
TRUST_DIR = DATA_DIR / "trust"
TRUST_KEYBOX_PATH = TRUST_DIR / "keybox.xml"
DEFAULT_WATERMARK_LOGO = DATA_DIR / "logos" / "logo_un_color_white.png"

# Ensure runtime directories exist
DATA_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)
APK_DIR.mkdir(exist_ok=True)
DUMPS_DIR.mkdir(exist_ok=True)

CRM_SERVER_URL = os.getenv("CRM_SERVER_URL", "http://192.168.1.12:3000")
CRM_DB_PATH = DATA_DIR / "crm_dev.db"
CRM_IMAGES_DIR = DATA_DIR / "crm_images"
CRM_IMAGES_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "manager.db"
# Default Redroid docker settings
import platform

_is_macos = platform.system() == "Darwin"
_is_windows = platform.system() == "Windows"
_is_arm64 = platform.machine() in ("arm64", "aarch64")


def _resolve_apk_by_prefix(prefix: str, fallback_name: str) -> Path:
    """Resolve an APK/bundle path by filename prefix, preferring canonical names then newest arch-matching package."""
    stem = prefix.lower()
    for ext in (".apk", ".apkm"):
        canonical = APK_DIR / f"{stem}{ext}"
        if canonical.exists():
            return canonical
    if APK_DIR.exists():
        candidates = [
            p for p in APK_DIR.iterdir()
            if p.is_file()
            and p.name.lower().startswith(stem)
            and p.suffix.lower() in {".apk", ".apkm", ".xapk", ".apks"}
        ]
        if _is_arm64:
            arm64_candidates = [p for p in candidates if "arm64" in p.name.lower()]
            if arm64_candidates:
                return max(arm64_candidates, key=lambda p: p.stat().st_mtime)
        if candidates:
            return max(candidates, key=lambda p: p.stat().st_mtime)
    return APK_DIR / fallback_name


def resolve_default_fb_apk_path() -> Path:
    """Resolve the default Facebook APK/bundle path, preferring canonical names then newest arch-matching package."""
    return _resolve_apk_by_prefix("facebook", "facebook.apk")


def resolve_default_outlook_apk_path() -> Path:
    """Resolve the default Outlook APK/bundle path from data/apks."""
    return _resolve_apk_by_prefix("outlook", "outlook.apk")


def resolve_default_firefox_apk_path() -> Path:
    """Resolve the default Firefox APK/bundle path from data/apks."""
    return _resolve_apk_by_prefix("firefox", "firefox_arm64-v8a_162.apkm")


DEFAULT_FB_APK_PATH = resolve_default_fb_apk_path()
DEFAULT_OUTLOOK_APK_PATH = resolve_default_outlook_apk_path()
DEFAULT_FIREFOX_APK_PATH = resolve_default_firefox_apk_path()
LOGIN_RESULTS_JSON = LOG_DIR / "login_results.json"
LOGIN_RESULTS_LOG = LOG_DIR / "login_results.log"

# Package names for Facebook & browser
FB_KATANA_PACKAGE = "com.facebook.katana"
FB_LITE_PACKAGE = "com.facebook.lite"
FB_MESSENGER_PACKAGE = "com.facebook.orca"
FIREFOX_PACKAGE = "org.mozilla.firefox"

_env_image = os.getenv("REDROID_IMAGE")
if _is_arm64 and (not _env_image or "11.0.0" in _env_image):
    DEFAULT_REDROID_IMAGE = "redroid/redroid:12.0.0_64only_trust"
else:
    DEFAULT_REDROID_IMAGE = _env_image or "remote-android/redroid:11.0.0-latest"

REDROID_ADB_HOST = os.getenv("REDROID_ADB_HOST", "127.0.0.1")


def get_adb_host() -> str:
    """Returns the configured ADB host (supports local 127.0.0.1 or remote Linux host)."""
    return os.getenv("REDROID_ADB_HOST", REDROID_ADB_HOST)


def get_adb_target(port: int) -> str:
    """Returns '<host>:<port>' for ADB/UIAutomator2 connections."""
    return f"{get_adb_host()}:{port}"


DEFAULT_ADB_START_PORT = int(os.getenv("ADB_START_PORT", "6555" if _is_macos else "5555"))
DEFAULT_SCRCPY_START_PORT = DEFAULT_ADB_START_PORT + 2000
DEFAULT_CONTAINER_PREFIX = "redroid_fb_"
MAX_CONCURRENT_REDROID_CONTAINERS = int(
    os.getenv("MAX_CONCURRENT_REDROID_CONTAINERS", "1" if (_is_macos or _is_windows) else "4")
)


# Common user agents
ANDROID_USER_AGENTS = [
    "Mozilla/5.0 (Linux; Android 11; SM-G991B Build/RP1A.200720.012; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/114.0.5735.196 Mobile Safari/537.36 [FB_IAB/FB4A;FBAV/420.0.0.32.61;]",
    "Mozilla/5.0 (Linux; Android 12; Pixel 6 Build/SQ3A.220705.004; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/115.0.5790.166 Mobile Safari/537.36 [FB_IAB/FB4A;FBAV/422.0.0.24.78;]",
    "Mozilla/5.0 (Linux; Android 11; Redmi Note 11 Build/RKQ1.211119.001; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/113.0.5672.162 Mobile Safari/537.36 [FB_IAB/FB4A;FBAV/418.0.0.28.70;]",
]
