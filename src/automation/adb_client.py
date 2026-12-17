"""ADB Client wrapper and app manager for Redroid instances."""

import re
import time
import logging
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import List, Optional, Tuple

from src.core.constants import DEFAULT_ADB_START_PORT, get_adb_host

logger = logging.getLogger(__name__)


class ADBClient:
    def __init__(self, host: Optional[str] = None, port: int = DEFAULT_ADB_START_PORT):
        self.host = host or get_adb_host()
        self.port = port
        self.target = f"{self.host}:{port}"

    def connect(self) -> bool:
        """Connects ADB daemon to target port."""
        res = subprocess.run(["adb", "connect", self.target], capture_output=True, text=True)
        if "connected to" in res.stdout or "already connected" in res.stdout:
            logger.info(f"ADB connected successfully to {self.target}")
            return True
        logger.error(f"ADB connection failed to {self.target}: {res.stdout} {res.stderr}")
        return False

    def disconnect(self):
        """Disconnects ADB from target."""
        subprocess.run(["adb", "disconnect", self.target], capture_output=True)

    def wait_for_boot(self, timeout_sec: int = 45) -> bool:
        """Waits until Android system server and package manager finish booting."""
        start_time = time.time()
        while time.time() - start_time < timeout_sec:
            if self.connect():
                res = subprocess.run(
                    ["adb", "-s", self.target, "shell", "getprop", "sys.boot_completed"],
                    capture_output=True,
                    text=True,
                )
                if res.stdout.strip() == "1":
                    time.sleep(1)
                    return True
            time.sleep(2)
        return False

    def is_app_installed(self, package_name: str) -> bool:
        """Checks if a given package is installed in Redroid."""
        res = subprocess.run(
            ["adb", "-s", self.target, "shell", "pm", "list", "packages", package_name],
            capture_output=True, text=True
        )
        packages = [
            line.strip().replace("package:", "")
            for line in res.stdout.splitlines()
            if "package:" in line
        ]
        return package_name in packages or f"package:{package_name}" in res.stdout

    BUNDLE_EXTENSIONS = {".apkm", ".xapk", ".apks"}
    _ABI_PATTERNS = (
        ("arm64-v8a", ("arm64-v8a", "arm64_v8a")),
        ("armeabi-v7a", ("armeabi-v7a", "armeabi_v7a")),
        ("armeabi", ("armeabi",)),
        ("x86_64", ("x86_64", "x86-64")),
        ("x86", ("x86",)),
    )

    def _get_device_abilist(self) -> List[str]:
        """Reads supported CPU ABIs from the Redroid device in priority order."""
        try:
            res = subprocess.run(
                ["adb", "-s", self.target, "shell", "getprop ro.product.cpu.abilist"],
                capture_output=True, text=True, timeout=5,
            )
            raw = (res.stdout or "").strip()
            if not raw:
                res2 = subprocess.run(
                    ["adb", "-s", self.target, "shell", "getprop ro.product.cpu.abi"],
                    capture_output=True, text=True, timeout=5,
                )
                raw = (res2.stdout or "").strip()
            if raw:
                return [a.strip().lower() for a in raw.split(",") if a.strip()]
        except Exception:
            pass
        return ["arm64-v8a", "armeabi-v7a", "x86_64", "x86"]

    @classmethod
    def _detect_apk_abi(cls, filename: str) -> Optional[str]:
        low = filename.lower()
        for canonical, aliases in cls._ABI_PATTERNS:
            for alias in aliases:
                if re.search(rf"(?:^|[._-]){re.escape(alias)}(?:[._-]|$)", low):
                    return canonical
        return None

    @classmethod
    def _select_bundle_apks(cls, extracted_apks: List[Path], device_abilist: List[str]) -> List[Path]:
        """Selects base + non-ABI splits + best matching ABI split(s) for `device_abilist`."""
        base_apks: List[Path] = []
        non_abi_splits: List[Path] = []
        abi_splits: List[Tuple[str, Path]] = []

        for apk in sorted(extracted_apks, key=lambda p: p.name.lower()):
            name_low = apk.name.lower()
            if name_low == "base.apk" or name_low.endswith("_base.apk"):
                base_apks.append(apk)
                continue
            abi = cls._detect_apk_abi(apk.name)
            if abi:
                abi_splits.append((abi, apk))
            else:
                non_abi_splits.append(apk)

        selected: List[Path] = list(base_apks) + list(non_abi_splits)
        if abi_splits:
            chosen_abi = None
            available_abis = {abi for abi, _ in abi_splits}
            for dev_abi in device_abilist:
                if dev_abi in available_abis:
                    chosen_abi = dev_abi
                    break
            if chosen_abi:
                selected.extend(p for abi, p in abi_splits if abi == chosen_abi)
            else:
                logger.warning(f"No ABI split matched device abilist {device_abilist}; available: {sorted(available_abis)}")

        return selected or list(extracted_apks)

    def install_apk(self, apk_path: str) -> bool:
        """Installs a standalone `.apk` or split bundle (`.apkm`, `.xapk`, `.apks`) into Redroid."""
        logger.info(f"Installing {apk_path} on {self.target}...")
        p = Path(apk_path)
        if p.suffix.lower() not in self.BUNDLE_EXTENSIONS:
            res = subprocess.run(
                ["adb", "-s", self.target, "install", "-r", "-g", "-i", "com.android.vending", apk_path],
                capture_output=True, text=True
            )
            if "Success" in res.stdout:
                logger.info(f"APK installed successfully on {self.target}")
                return True
            logger.error(f"Failed to install APK: {res.stdout} {res.stderr}")
            return False

        with tempfile.TemporaryDirectory(prefix="mm_apk_bundle_") as tmp_dir:
            tmp_path = Path(tmp_dir)
            try:
                with zipfile.ZipFile(str(p), "r") as zf:
                    for member in zf.infolist():
                        if member.filename.lower().endswith(".apk") and not member.is_dir():
                            target_file = tmp_path / Path(member.filename).name
                            with zf.open(member) as src, open(target_file, "wb") as dst:
                                dst.write(src.read())
            except Exception as e:
                logger.error(f"Failed to extract APK bundle '{apk_path}': {e}")
                return False

            extracted_apks = list(tmp_path.glob("*.apk"))
            if not extracted_apks:
                logger.error(f"No .apk files found inside bundle '{apk_path}'")
                return False

            device_abilist = self._get_device_abilist()
            selected_apks = self._select_bundle_apks(extracted_apks, device_abilist)
            logger.info(
                f"Installing {len(selected_apks)}/{len(extracted_apks)} bundle APK(s) "
                f"for ABI {device_abilist} on {self.target}..."
            )
            cmd = ["adb", "-s", self.target, "install-multiple", "-r", "-g", "-i", "com.android.vending", *[str(a) for a in selected_apks]]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if "Success" in res.stdout:
                logger.info(f"Bundle APK installed successfully on {self.target}")
                return True
            logger.error(f"Failed to install bundle APK: {res.stdout} {res.stderr}")
            return False

    def launch_app(self, package_name: str):
        """Launches an application by package name."""
        logger.info(f"Launching {package_name} on {self.target}...")
        resolve_res = subprocess.run(
            ["adb", "-s", self.target, "shell", f"cmd package resolve-activity --brief {package_name}"],
            capture_output=True, text=True
        )
        lines = [line.strip() for line in resolve_res.stdout.splitlines() if line.strip() and not line.startswith("priority=")]
        if lines:
            target_activity = lines[-1]
            subprocess.run(
                ["adb", "-s", self.target, "shell", "am", "start", "-n", target_activity],
                capture_output=True
            )
        else:
            subprocess.run(
                ["adb", "-s", self.target, "shell", "monkey", "-p", package_name, "-c", "android.intent.category.LAUNCHER", "1"],
                capture_output=True
            )

    def stop_app(self, package_name: str):
        """Force stops an application."""
        subprocess.run(
            ["adb", "-s", self.target, "shell", "am", "force-stop", package_name],
            capture_output=True
        )

    def clear_app_data(self, package_name: str):
        """Clears app cache and user data."""
        subprocess.run(
            ["adb", "-s", self.target, "shell", "pm", "clear", package_name],
            capture_output=True
        )

    def root(self) -> bool:
        """Restarts adbd with root permissions if available."""
        res = subprocess.run(["adb", "-s", self.target, "root"], capture_output=True, text=True)
        return res.returncode == 0

    def execute_shell(self, command: str) -> subprocess.CompletedProcess:
        """Executes a shell command via ADB and returns CompletedProcess."""
        return subprocess.run(
            ["adb", "-s", self.target, "shell", command],
            capture_output=True,
            text=True
        )

    def clear_media_storage(self) -> bool:
        """Cleans up all leftover images and videos from Redroid gallery storage and resets Android MediaStore."""
        cmd = (
            "su 0 sh -c \""
            "rm -rf /sdcard/DCIM/Camera/* /sdcard/DCIM/.thumbnails/* /sdcard/Pictures/* /sdcard/Pictures/PhoneFarm/* /sdcard/Download/* "
            "/data/media/0/DCIM/Camera/* /data/media/0/Pictures/* 2>/dev/null; "
            "content delete --uri content://media/external/images/media 2>/dev/null; "
            "content delete --uri content://media/external/video/media 2>/dev/null\""
        )
        res = self.execute_shell(cmd)
        return res.returncode == 0

    def clear_facebook_cache(self) -> bool:
        """Clears Facebook temporary caches while strictly preserving user credentials and login sessions."""
        self.stop_app("com.facebook.katana")
        cmd = (
            "su 0 sh -c \""
            "rm -rf /data/data/com.facebook.katana/cache/* 2>/dev/null; "
            "rm -rf /data/user/0/com.facebook.katana/cache/* 2>/dev/null; "
            "rm -rf /sdcard/Android/data/com.facebook.katana/cache/* 2>/dev/null\""
        )
        res = self.execute_shell(cmd)
        return res.returncode == 0

    def ensure_storage_ready(self) -> bool:
        """Ensures /sdcard/DCIM/Camera, Pictures, Download directories exist with open 777 permissions and proper media ownership."""
        cmd = (
            "su 0 sh -c \""
            "mkdir -p /sdcard/DCIM/Camera /sdcard/Pictures /sdcard/Download /data/media/0/DCIM/Camera 2>/dev/null && "
            "chmod -R 777 /data/media/0 2>/dev/null; "
            "chown -R media_rw:media_rw /data/media/0 2>/dev/null; "
            "chmod -R 777 /sdcard/DCIM 2>/dev/null; "
            "chmod -R 777 /sdcard/Pictures 2>/dev/null; "
            "chmod -R 777 /sdcard/Download 2>/dev/null\""
        )
        res = self.execute_shell(cmd)
        return res.returncode == 0

    def grant_app_permissions(self, package_name: str = "com.facebook.katana"):
        """Grants external storage and media permissions to the application."""
        permissions = [
            "android.permission.READ_EXTERNAL_STORAGE",
            "android.permission.WRITE_EXTERNAL_STORAGE",
            "android.permission.ACCESS_MEDIA_LOCATION",
            "android.permission.READ_MEDIA_IMAGES",
            "android.permission.READ_MEDIA_VIDEO",
        ]
        for perm in permissions:
            self.execute_shell(f"pm grant {package_name} {perm} 2>/dev/null")

    def push_file(self, local_path: str, remote_path: str) -> bool:
        """Pushes a file into Redroid storage with permission validation and error handling."""
        import os
        from pathlib import Path

        if not os.path.exists(local_path):
            logger.error(f"Cannot push file: local file '{local_path}' does not exist.")
            return False

        # Ensure destination parent directory exists and is writable
        parent_dir = str(Path(remote_path).parent)
        self.execute_shell(f"mkdir -p '{parent_dir}' && chmod 777 '{parent_dir}' 2>/dev/null")

        res = subprocess.run(
            ["adb", "-s", self.target, "push", local_path, remote_path],
            capture_output=True,
            text=True
        )
        if res.returncode != 0:
            logger.error(f"Failed to push '{local_path}' to '{self.target}:{remote_path}': {res.stderr.strip()}")
            return False

        # Ensure the file is readable by all applications (mode 666 / 777)
        self.execute_shell(f"chmod 666 '{remote_path}' 2>/dev/null")
        logger.info(f"Successfully pushed '{local_path}' -> '{self.target}:{remote_path}'")
        return True

    def scan_media_file(self, remote_path: str) -> bool:
        """Triggers Android MediaStore scanner for a specific file path."""
        res = subprocess.run(
            ["adb", "-s", self.target, "shell", "am", "broadcast", "--user", "0", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE", "-d", f"file://{remote_path}"],
            capture_output=True,
            text=True
        )
        return res.returncode == 0

    def remove_file(self, remote_path: str) -> bool:
        """Removes a file from Redroid storage and unregisters it from MediaStore."""
        self.execute_shell(f"rm -f '{remote_path}' 2>/dev/null")
        self.scan_media_file(remote_path)
        return True

    def configure_keyboard(self):
        """Disables on-screen virtual keyboard from popping up on screen."""
        subprocess.run(
            ["adb", "-s", self.target, "shell", "settings", "put", "secure", "show_ime_with_hard_keyboard", "0"],
            capture_output=True
        )
        subprocess.run(
            ["adb", "-s", self.target, "shell", "pm disable-user --user 0 com.android.inputmethod.latin 2>/dev/null"],
            capture_output=True
        )

    def disable_soft_keyboard(self):
        """Disables on-screen virtual keyboard."""
        self.configure_keyboard()


