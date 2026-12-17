"""Redroid Container Lifecycle Manager."""

import json
import getpass
import os
import re
import time
import shutil
import zipfile
import logging
import subprocess
import sys
import platform
from typing import Optional, List, Dict, Tuple
from urllib.parse import urlparse

try:
    import docker
    from docker.errors import NotFound, APIError
except ImportError:
    docker = None
    NotFound = APIError = Exception

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from src.core.constants import (
    DEFAULT_REDROID_IMAGE,
    DEFAULT_ADB_START_PORT,
    DEFAULT_SCRCPY_START_PORT,
    DEFAULT_CONTAINER_PREFIX,
    MAX_CONCURRENT_REDROID_CONTAINERS,
    DEFAULT_FB_APK_PATH,
    FB_KATANA_PACKAGE,
    DATA_DIR,
    TRUST_KEYBOX_PATH,
    get_adb_host,
    get_adb_target,
)
from src.core.fingerprint import (
    DeviceProfile,
    detect_redroid_android_version,
    generate_device_profile,
    is_valid_hardware_mac,
    normalize_persisted_profile,
)
from src.core.models import Proxy, RedroidInstance
from src.db.repository import (
    AccountRepository,
    RedroidRepository,
    DeviceProfileRepository,
    SettingRepository,
)
from src.automation.adb_client import ADBClient
from src.redroid import apk_installer, device_tweaks
from src.redroid.apk_installer import extract_apk_package_name

logger = logging.getLogger(__name__)


from src.proxy.service import ProxyService
from src.redroid.proxy_configurator import ContainerProxyConfigurator


class RedroidManager:
    def __init__(self, image: str = DEFAULT_REDROID_IMAGE):
        self.image = image
        self._lock = threading.Lock()
        # All container operations use the Docker CLI via subprocess; avoid leaking unused SDK socket pools.
        self.docker_client = None

    @staticmethod
    def get_containers_root_path() -> Path:
        """Returns the containers root directory from settings DB (using native Lima VM ext4 path on macOS)."""
        is_darwin = platform.system() == "Darwin"
        lima_vm_default = Path(f"/home/{getpass.getuser()}.guest/redroid_containers")
        try:
            custom_path = SettingRepository.get("container", "").strip()
            if custom_path:
                # On macOS Lima VM, mounting a host VirtioFS path (/Users/...) as /data breaks Android 12 Zygote
                if is_darwin and (
                    custom_path == str(DATA_DIR / "containers")
                    or custom_path.startswith("/Users/")
                ):
                    return lima_vm_default
                return Path(custom_path)
        except Exception as e:
            logger.warning(f"Could not read 'container' from settings: {e}")
        return lima_vm_default if is_darwin else (DATA_DIR / "containers")

    @classmethod
    def get_container_storage_dir(cls, account_uid: str) -> Path:
        """Calculates storage directory for an account container, handling VM symlinks if present."""
        clean_uid = re.sub(r'[\'"\s]', "", str(account_uid))
        containers_root = cls.get_containers_root_path()
        if containers_root.is_symlink() and not containers_root.exists():
            # Symlink points to a path inside the Linux VM (e.g., /home/user.guest/redroid_containers)
            vm_containers_root = Path(os.readlink(containers_root))
            return vm_containers_root / clean_uid
        if platform.system() == "Darwin" and str(containers_root).startswith("/home/"):
            return containers_root / clean_uid
        storage_dir = containers_root / clean_uid
        storage_dir.mkdir(parents=True, exist_ok=True)
        return storage_dir

    @staticmethod
    def _is_port_occupied(port: int) -> bool:
        """Checks if a TCP port is currently occupied on the host."""
        import socket

        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                return s.connect_ex((get_adb_host(), port)) == 0
        except Exception:
            return False

    def find_available_adb_port(self, account_uid: Optional[str] = None) -> int:
        """Finds an unused ADB port starting from DEFAULT_ADB_START_PORT, checking both DB and OS socket."""
        if account_uid:
            account_uid = re.sub(r'[\'"\s]', "", str(account_uid))
        existing = RedroidRepository.list_all()
        if account_uid:
            for inst in existing:
                clean_inst_uid = re.sub(r'[\'"\s]', "", str(inst.account_uid or ""))
                if (
                    clean_inst_uid == account_uid
                    and inst.adb_port >= DEFAULT_ADB_START_PORT
                ):
                    scrcpy_port = inst.adb_port + 2000
                    if not self._is_port_occupied(
                        inst.adb_port
                    ) and not self._is_port_occupied(scrcpy_port):
                        return inst.adb_port
        used_ports = {
            inst.adb_port
            for inst in existing
            if not account_uid or inst.account_uid != account_uid
        }
        port = DEFAULT_ADB_START_PORT
        while True:
            scrcpy_port = port + 2000
            if (
                port not in used_ports
                and not self._is_port_occupied(port)
                and not self._is_port_occupied(scrcpy_port)
            ):
                return port
            port += 1

    def get_running_container_names(self) -> set:
        """Returns the set of container names currently running in Docker in a single fast query."""
        try:
            res = subprocess.run(
                [
                    "docker",
                    "ps",
                    "--filter",
                    f"name={DEFAULT_CONTAINER_PREFIX}",
                    "--format",
                    "{{.Names}}",
                ],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if res.returncode == 0:
                return {n.strip() for n in res.stdout.splitlines() if n.strip()}
        except Exception as e:
            logger.warning(f"Error checking live running Docker containers: {e}")
        return set()

    def get_total_running_containers(self) -> int:
        """Returns the count of currently running Redroid containers in Docker."""
        return len(self.get_running_container_names())

    def evict_oldest_idle_container_if_needed(
        self, exclude_target: Optional[str] = None, max_concurrent: Optional[int] = None
    ) -> bool:
        """
        If total running containers >= limit (default MAX_CONCURRENT_REDROID_CONTAINERS),
        evicts (stops) the oldest container that is currently IDLE (not actively executing an automation job).
        Returns True if an idle container was evicted or running count < limit,
        False if limit reached and all running containers are actively executing jobs.
        """
        running_count = self.get_total_running_containers()
        limit = max_concurrent or MAX_CONCURRENT_REDROID_CONTAINERS
        if running_count < limit:
            return True

        from src.db.repository import AutomationJobRepository

        # Find account UIDs of jobs currently running automation steps
        active_jobs = AutomationJobRepository.list_jobs(status="running")
        active_uids = {job.account_uid for job in active_jobs if job.account_uid}

        # Query Docker for running redroid containers
        try:
            res = subprocess.run(
                [
                    "docker",
                    "ps",
                    "--filter",
                    f"name={DEFAULT_CONTAINER_PREFIX}",
                    "--format",
                    "{{.Names}}",
                ],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0:
                running_names = [
                    n.strip() for n in res.stdout.splitlines() if n.strip()
                ]
            else:
                running_names = []
        except Exception as e:
            logger.warning(f"Error querying docker ps for eviction check: {e}")
            running_names = []

        if not running_names:
            all_insts = RedroidRepository.list_all()
            running_names = [
                inst.container_name
                for inst in all_insts
                if self.get_live_docker_status(inst.container_name) == "running"
            ]

        exclude_c_name, exclude_uid = (None, None)
        if exclude_target:
            exclude_c_name, exclude_uid = self.resolve_target(exclude_target)

        idle_candidates = []
        for c_name in running_names:
            resolved_name, acc_uid = self.resolve_target(c_name)

            if exclude_c_name and (
                resolved_name == exclude_c_name or c_name == exclude_c_name
            ):
                continue
            if exclude_uid and acc_uid == exclude_uid:
                continue

            if acc_uid and acc_uid in active_uids:
                continue

            started_at = ""
            try:
                inspect_res = subprocess.run(
                    ["docker", "inspect", "--format={{.State.StartedAt}}", c_name],
                    capture_output=True,
                    text=True,
                )
                if inspect_res.returncode == 0:
                    started_at = inspect_res.stdout.strip()
            except Exception:
                pass

            idle_candidates.append(
                {
                    "container_name": c_name,
                    "account_uid": acc_uid,
                    "started_at": started_at,
                }
            )

        if not idle_candidates:
            logger.warning(
                f"Limit reached ({running_count}/{limit}), but cannot auto-evict: All running containers are actively executing automation jobs."
            )
            return False

        # Sort by StartedAt (ISO 8601 string sort works chronologically, empty string goes first)
        idle_candidates.sort(key=lambda x: x["started_at"] or "0")
        oldest = idle_candidates[0]

        logger.info(
            f"Auto-evicting oldest IDLE container '{oldest['container_name']}' (UID: {oldest['account_uid']}, StartedAt: {oldest['started_at']}) to free slot for new container."
        )
        self.stop_instance(oldest["container_name"])
        return True

    def ensure_docker_ready(self, timeout_sec: float = 30.0) -> bool:
        """Waits briefly for the Docker daemon (e.g. Lima VM on macOS) to accept connections."""
        deadline = time.monotonic() + timeout_sec
        first_warned = False
        while True:
            try:
                res = subprocess.run(
                    ["docker", "info", "--format", "{{.ServerVersion}}"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if res.returncode == 0:
                    return True
                err = (res.stderr or "").strip()
            except Exception as e:
                err = str(e)

            if time.monotonic() >= deadline:
                logger.error(f"Docker daemon did not become ready within {int(timeout_sec)}s: {err}")
                return False

            if not first_warned:
                logger.info(f"Waiting for Docker daemon / Lima VM to be ready ({err})...")
                first_warned = True
            time.sleep(2.0)

    @staticmethod
    def _parse_proxy_host_port(proxy_url: Optional[str]) -> Tuple[Optional[str], Optional[int]]:
        if not proxy_url:
            return None, None
        parsed = urlparse(proxy_url if "://" in proxy_url else f"http://{proxy_url}")
        return parsed.hostname, parsed.port

    def _apply_zero_second_firewall_or_fail(
        self,
        container_name: str,
        proxy_formatted_url: Optional[str],
        offline_only: bool = False,
    ) -> None:
        proxy_host, proxy_port = self._parse_proxy_host_port(proxy_formatted_url)
        ok = ContainerProxyConfigurator.apply_zero_second_firewall(
            container_name=container_name,
            proxy_host=proxy_host,
            proxy_port=proxy_port,
            offline_only=offline_only,
        )
        if not ok:
            subprocess.run(["docker", "stop", container_name], capture_output=True)
            RedroidRepository.update_status(container_name, "stopped")
            raise RuntimeError(
                f"Zero-second firewall lockdown failed for '{container_name}'. Container stopped (fail-closed)."
            )

    def _build_docker_run_cmd(
        self,
        container_name: str,
        adb_port: int,
        scrcpy_port: int,
        storage_dir: Path,
        device_profile: DeviceProfile,
    ) -> List[str]:
        build_prop_params = device_profile.to_build_prop_dict()
        cmd_args = [f"{k}={v}" for k, v in build_prop_params.items()]
        cmd_args.append(f"androidboot.serialno={device_profile.serial}")
        cmd_args.append(f"androidboot.redroid_width={device_profile.width}")
        cmd_args.append(f"androidboot.redroid_height={device_profile.height}")
        cmd_args.append(f"androidboot.redroid_dpi={device_profile.dpi}")
        cmd_args.append("androidboot.use_memfd=1")
        cmd_args.append("ro.setupwizard.mode=DISABLED")
        cmd_args.append("ro.kernel.qemu=0")
        cmd_args.append("ro.boot.qemu=0")

        fps_val = int(os.getenv("REDROID_FPS", "15"))
        cmd_args.append(f"androidboot.redroid_fps={fps_val}")

        gpu_mode = os.getenv("REDROID_GPU_MODE", "guest").strip().lower()
        use_host_gpu = False
        if gpu_mode == "host" or (gpu_mode == "auto" and platform.system() == "Linux" and Path("/dev/dri/renderD128").exists()):
            use_host_gpu = True
            cmd_args.append("androidboot.redroid_gpu_mode=host")
            cmd_args.append("androidboot.redroid_gpu_node=/dev/dri/renderD128")
        else:
            cmd_args.append("androidboot.redroid_gpu_mode=guest")

        extra_docker_flags: List[str] = []
        if use_host_gpu:
            extra_docker_flags.extend(["--device", "/dev/dri"])
        if is_valid_hardware_mac(device_profile.mac_address):
            extra_docker_flags.extend(["--mac-address", device_profile.mac_address])
        if TRUST_KEYBOX_PATH.is_file():
            extra_docker_flags.extend(["-v", f"{TRUST_KEYBOX_PATH}:/data/adb/tricky_store/keybox.xml:ro"])

        return [
            "docker",
            "run",
            "-d",
            "--name",
            container_name,
            "--privileged",
        ] + extra_docker_flags + [
            "-v",
            f"{storage_dir}:/data",
            "-p",
            f"{adb_port}:5555",
            "-p",
            f"{scrcpy_port}:8000",
            self.image,
        ] + cmd_args

    def _container_needs_recreate(self, container_name: str, profile: DeviceProfile) -> bool:
        """Checks if an existing container's Docker Cmd / MAC is out of sync with `profile`."""
        try:
            res = subprocess.run(
                [
                    "docker",
                    "inspect",
                    "--format={{json .Config.Cmd}}||{{range .NetworkSettings.Networks}}{{.MacAddress}}{{end}}",
                    container_name,
                ],
                capture_output=True,
                text=True,
                timeout=6,
            )
            if res.returncode != 0:
                logger.warning(f"Docker inspect failed for '{container_name}' recreate check: {res.stderr.strip()}")
                return False
            raw = res.stdout.strip()
            cmd_raw, mac_raw = (raw.split("||", 1) + [""])[:2]
            cmd_list = json.loads(cmd_raw) if cmd_raw else []
            cmd_set = set(str(x) for x in cmd_list)

            required = {
                f"ro.build.fingerprint={profile.fingerprint}",
                "ro.build.tags=release-keys",
                "ro.build.type=user",
                f"ro.product.vendor.model={profile.model}",
                f"ro.vendor.build.fingerprint={profile.fingerprint}",
                f"ro.vendor_dlkm.build.fingerprint={profile.fingerprint}",
                f"androidboot.serialno={profile.serial}",
            }
            if not required.issubset(cmd_set):
                return True
            if mac_raw.strip() and is_valid_hardware_mac(profile.mac_address):
                if mac_raw.strip().lower() != profile.mac_address.strip().lower():
                    return True
            return False
        except Exception as e:
            logger.debug(f"Could not inspect container '{container_name}' for recreate check: {e}")
            return False

    def create_instance(
        self,
        account_uid: str,
        device_profile: Optional[DeviceProfile] = None,
        proxy_url: Optional[str] = None,
        apk_path: Optional[str] = None,
        use_proxy: bool = True,
        max_concurrent: Optional[int] = None,
        offline_only: bool = False,
        cancel_event: Optional[threading.Event] = None,
        existing_proxy: Optional[Proxy] = None,
    ) -> RedroidInstance:
        """Spawns a new Redroid docker container with assigned device fingerprint, zero-second firewall, and Facebook APK."""
        self.ensure_docker_ready(timeout_sec=30.0)
        account_uid = re.sub(r'[\'"\s]', "", str(account_uid))
        running_count = self.get_total_running_containers()
        limit = max_concurrent or MAX_CONCURRENT_REDROID_CONTAINERS
        if running_count >= limit:
            evicted = self.evict_oldest_idle_container_if_needed(
                exclude_target=account_uid, max_concurrent=limit
            )
            if not evicted:
                msg = f"Cannot create container for UID {account_uid}: Maximum concurrent running container limit reached ({running_count}/{limit}) and all containers are actively executing jobs."
                logger.error(msg)
                raise RuntimeError(msg)

        target_ver = detect_redroid_android_version(self.image)
        if not device_profile:
            persisted = DeviceProfileRepository.get_by_account_uid(account_uid)
            if persisted:
                device_profile, _ = normalize_persisted_profile(persisted, target_android_ver=target_ver)
                logger.info(
                    f"Reusing persisted DeviceProfile '{device_profile.id}' ({device_profile.brand} {device_profile.model}) for UID {account_uid}"
                )
            else:
                device_profile = generate_device_profile(android_version=target_ver)
        else:
            device_profile, _ = normalize_persisted_profile(device_profile, target_android_ver=target_ver)

        DeviceProfileRepository.add(device_profile)

        # Acquire, rotate, and pre-flight probe Proxy BEFORE creating/starting container (Fail-Closed)
        parsed_proxy = None
        if use_proxy and not offline_only:
            _, parsed_proxy, proxy_msg = ProxyService.acquire_and_rotate_proxy(
                account_uid=account_uid,
                proxy_url_override=proxy_url,
                cancel_event=cancel_event,
                existing_proxy=existing_proxy,
                verify_outbound=True,
            )
            if not parsed_proxy:
                raise RuntimeError(
                    f"Fail-closed: could not acquire/verify proxy before creating container for UID {account_uid}: {proxy_msg}"
                )
            logger.info(
                f"Assigned & verified proxy {parsed_proxy['formatted_url']} for UID {account_uid}"
            )
        elif offline_only:
            logger.info(f"Offline-only firewall mode enabled for UID {account_uid} (100% internet blocked).")

        with self._lock:
            adb_port = self.find_available_adb_port(account_uid=account_uid)
            scrcpy_port = adb_port + 2000
            container_name = f"{DEFAULT_CONTAINER_PREFIX}{account_uid}"
            storage_dir = self.get_container_storage_dir(account_uid)

            logger.info(
                f"Creating Redroid container {container_name} on ADB port {adb_port}..."
            )

            # Ensure any old container with the same name is removed
            subprocess.run(["docker", "rm", "-f", container_name], capture_output=True)

            docker_cmd = self._build_docker_run_cmd(
                container_name=container_name,
                adb_port=adb_port,
                scrcpy_port=scrcpy_port,
                storage_dir=storage_dir,
                device_profile=device_profile,
            )

            try:
                res = subprocess.run(
                    docker_cmd, capture_output=True, text=True, check=True
                )
                container_id = res.stdout.strip()[:12]
                logger.info(f"Container created successfully: {container_id}")

                instance = RedroidInstance(
                    container_id=container_id,
                    container_name=container_name,
                    adb_port=adb_port,
                    scrcpy_port=scrcpy_port,
                    status="running",
                    account_uid=account_uid,
                    proxy_url=parsed_proxy["formatted_url"] if parsed_proxy else None,
                    device_profile_id=device_profile.id,
                )
                RedroidRepository.add_or_update(instance)
            except subprocess.CalledProcessError as e:
                logger.error(f"Failed to create Redroid container: {e.stderr}")
                if use_proxy and not offline_only:
                    ProxyService.release_proxy(account_uid)
                raise RuntimeError(f"Docker container creation failed: {e.stderr}")

        # Apply zero-second firewall immediately after container creation
        self._apply_zero_second_firewall_or_fail(
            container_name=container_name,
            proxy_formatted_url=parsed_proxy["formatted_url"] if parsed_proxy else None,
            offline_only=offline_only,
        )

        # Post-boot initialization outside creation lock
        try:
            adb_client = ADBClient(port=adb_port)
            logger.info(
                f"Waiting for Redroid OS (Port {adb_port}) to finish booting..."
            )
            adb_client.wait_for_boot(timeout_sec=45)

            # One-time bootstrap for high-trust images (Magisk modules, TrickyStore, PIF, Vector/LSPosed)
            self._bootstrap_trust_stack(
                container_name=container_name,
                adb_port=adb_port,
                proxy_formatted_url=parsed_proxy["formatted_url"] if parsed_proxy else None,
                offline_only=offline_only,
            )

            # Apply additional hardware identity props via ADB shell
            self._apply_post_boot_fingerprint(adb_port, device_profile)

            # Configure proxy inside Redroid if available
            if use_proxy and not offline_only and parsed_proxy:
                configurator = ContainerProxyConfigurator(get_adb_target(adb_port))
                if not configurator.setup_proxy(parsed_proxy["formatted_url"]):
                    logger.warning(
                        f"Proxy verification failed for new container '{container_name}' ({parsed_proxy['formatted_url']})."
                    )

            # Install Facebook APK & Firefox (with Software WebRender) automatically
            self._install_facebook_apk(adb_port, apk_path=apk_path)
            self.ensure_app_permissions(container_name)
            apk_installer.install_firefox_with_webrender(
                container_name,
                adb_port,
                adb_client_cls=ADBClient,
            )
            self.hide_virtual_keyboard(container_name)
            self.disable_system_animations(container_name)

            logger.info(
                f"Container '{container_name}' created and initialized. Waiting 5s for container to stabilize..."
            )
            time.sleep(5.0)

            return instance
        except Exception as e:
            logger.warning(
                f"Post-boot setup encountered an error for container '{container_name}': {e}"
            )
            return instance

    def _bootstrap_trust_stack(
        self,
        container_name: str,
        adb_port: int,
        proxy_formatted_url: Optional[str],
        offline_only: bool,
    ) -> bool:
        """Installs staged Magisk/Zygisk/TrickyStore/PIF/Vector modules once per container."""
        try:
            probe = subprocess.run(
                [
                    "docker",
                    "exec",
                    "-u",
                    "0",
                    container_name,
                    "sh",
                    "-c",
                    "[ -d /system/etc/redroid_trust_modules ] && [ ! -f /data/adb/.mm_trust_bootstrapped ] && echo NEEDS_BOOTSTRAP || echo SKIP",
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if "NEEDS_BOOTSTRAP" not in (probe.stdout or ""):
                return False

            logger.info(f"[{container_name}] Bootstrapping high-trust Magisk/Zygisk/TrickyStore stack...")
            spoof_provider = "0" if TRUST_KEYBOX_PATH.is_file() else "1"
            adb_pub_path = Path.home() / ".android" / "adbkey.pub"
            adb_pub_key = ""
            if adb_pub_path.is_file():
                adb_pub_key = adb_pub_path.read_text(encoding="utf-8", errors="ignore").strip()

            adb_key_sh = ""
            if adb_pub_key:
                adb_key_sh = f"""
mkdir -p /data/misc/adb
chown 1000:2000 /data/misc/adb
chmod 0770 /data/misc/adb
cat << 'ADBEOF' > /data/misc/adb/adb_keys
{adb_pub_key}
ADBEOF
chown 1000:2000 /data/misc/adb/adb_keys
chmod 0640 /data/misc/adb/adb_keys
"""

            bootstrap_sh = f"""
set -e
{adb_key_sh}
MAGISK_BIN=/sbin/magisk
[ -x "$MAGISK_BIN" ] || MAGISK_BIN=/system/etc/init/magisk/magisk
for mod in /system/etc/redroid_trust_modules/*.zip; do
  [ -f "$mod" ] && "$MAGISK_BIN" --install-module "$mod" || true
done
"$MAGISK_BIN" --sqlite "REPLACE INTO settings (key, value) VALUES('zygisk', 0);" || true

mkdir -p /data/adb/tricky_store
cat << 'EOF' > /data/adb/tricky_store/target.txt
com.google.android.gms!
com.android.vending!
com.facebook.katana!
com.facebook.lite!
com.android.chrome!
EOF
chmod 0644 /data/adb/tricky_store/target.txt

if [ -d /data/adb/modules_update/playintegrityfix ] || [ -d /data/adb/modules/playintegrityfix ]; then
  PIF_DIR=/data/adb/modules_update/playintegrityfix
  [ -d "$PIF_DIR" ] || PIF_DIR=/data/adb/modules/playintegrityfix
  cat << 'PIFEOF' > "$PIF_DIR/custom.pif.prop"
MANUFACTURER=Google
MODEL=Pixel 8 Pro
FINGERPRINT=google/husky_beta/husky:14/AP31.240617.015/12207491:user/release-keys
PRODUCT=husky_beta
DEVICE=husky
SECURITY_PATCH=2024-08-05
DEVICE_INITIAL_SDK_INT=34
spoofBuild=1
spoofProps=1
spoofProvider={spoof_provider}
spoofSignature=0
spoofVendingFinger=0
spoofVendingSdk=0
PIFEOF
  chmod 0644 "$PIF_DIR/custom.pif.prop"
fi

if [ -f /system/etc/redroid_trust_modules/sensor-disabler-v3.0.2.apk ]; then
  pm install -r /system/etc/redroid_trust_modules/sensor-disabler-v3.0.2.apk >/dev/null 2>&1 || true
fi

touch /data/adb/.mm_trust_bootstrapped
"""
            res = subprocess.run(
                ["docker", "exec", "-u", "0", container_name, "sh", "-c", bootstrap_sh],
                capture_output=True,
                text=True,
                timeout=90,
            )
            if res.returncode != 0:
                logger.warning(f"[{container_name}] Trust bootstrap script exited {res.returncode}: {res.stderr.strip()}")

            logger.info(f"[{container_name}] Restarting container to activate ReZygisk/TrickyStore/PIF/Vector...")
            subprocess.run(["docker", "restart", container_name], capture_output=True, timeout=45)
            self._apply_zero_second_firewall_or_fail(
                container_name=container_name,
                proxy_formatted_url=proxy_formatted_url,
                offline_only=offline_only,
            )
            ADBClient(port=adb_port).wait_for_boot(timeout_sec=45)
            time.sleep(3.0)

            # Enable Sensor Disabler in Vector (LSPosed) CLI if available
            vector_sh = """
if [ -x /data/adb/modules/zygisk_vector/cli ]; then
  /data/adb/modules/zygisk_vector/cli modules set com.mrchandler.disableprox enable >/dev/null 2>&1 || true
  /data/adb/modules/zygisk_vector/cli scope set com.mrchandler.disableprox com.facebook.katana/0 com.facebook.lite/0 >/dev/null 2>&1 || true
fi
"""
            subprocess.run(
                ["docker", "exec", "-u", "0", container_name, "sh", "-c", vector_sh],
                capture_output=True,
                text=True,
                timeout=20,
            )
            logger.info(f"[{container_name}] High-trust stack bootstrap complete.")
            return True
        except Exception as e:
            logger.warning(f"[{container_name}] Trust stack bootstrap failed: {e}")
            return False

    def _apply_post_boot_fingerprint(self, adb_port: int, profile: DeviceProfile):
        """Connects via ADB and applies Android ID, MAC, and device settings."""
        device_tweaks.apply_post_boot_fingerprint(adb_port, profile)
        self.hide_virtual_keyboard(str(adb_port))

    def hide_virtual_keyboard(self, target: str) -> bool:
        return device_tweaks.hide_virtual_keyboard(target, self.resolve_target)

    def show_virtual_keyboard(self, target: str) -> bool:
        return device_tweaks.show_virtual_keyboard(target, self.resolve_target)

    def is_virtual_keyboard_hidden(self, target: str) -> bool:
        return device_tweaks.is_virtual_keyboard_hidden(target, self.resolve_target)

    def disable_system_animations(self, target: str) -> bool:
        return device_tweaks.disable_system_animations(target, self.resolve_target)

    def ensure_app_permissions(self, container_name: str, package_name: str = FB_KATANA_PACKAGE) -> bool:
        return device_tweaks.ensure_app_permissions(container_name, package_name=package_name)

    def _install_facebook_apk(self, adb_port: int, apk_path: Optional[str] = None):
        apk_installer.install_facebook_apk(adb_port, apk_path=apk_path, adb_client_cls=ADBClient)

    def install_apk_status(
        self,
        target: str,
        apk_path: str,
        auto_start: bool = True,
        use_proxy: bool = False,
        stop_after: bool = True,
        max_concurrent: int = 4,
        force: bool = False,
    ) -> str:
        return apk_installer.install_apk_status(
            self,
            target=target,
            apk_path=apk_path,
            auto_start=auto_start,
            use_proxy=use_proxy,
            stop_after=stop_after,
            max_concurrent=max_concurrent,
            force=force,
            adb_client_cls=ADBClient,
        )

    def install_apk(
        self,
        target: str,
        apk_path: str,
        auto_start: bool = True,
        use_proxy: bool = False,
        stop_after: bool = True,
        max_concurrent: int = 4,
        force: bool = False,
    ) -> bool:
        status = self.install_apk_status(
            target,
            apk_path=apk_path,
            auto_start=auto_start,
            use_proxy=use_proxy,
            stop_after=stop_after,
            max_concurrent=max_concurrent,
            force=force,
        )
        return status in ("created", "installed", "skipped")

    def install_apk_batch(
        self,
        targets: List[str],
        apk_path: str,
        max_workers: int = 4,
        use_proxy: bool = False,
        stop_after: bool = True,
        force: bool = False,
    ) -> Dict[str, str]:
        return apk_installer.install_apk_batch(
            self,
            targets=targets,
            apk_path=apk_path,
            max_workers=max_workers,
            use_proxy=use_proxy,
            stop_after=stop_after,
            force=force,
        )

    def resolve_target(self, target: str) -> Tuple[str, Optional[str]]:
        """
        Resolves container name and account UID from container_id, name, account_uid, or ADB port.
        Returns: (container_name_or_id, account_uid)
        """
        record = RedroidRepository.get_by_identifier(target)
        if record:
            return record.container_name, record.account_uid
        if target.startswith(DEFAULT_CONTAINER_PREFIX):
            return target, target.replace(DEFAULT_CONTAINER_PREFIX, "")
        if len(target) > 5 and target.isdigit():
            # Looks like a Facebook UID
            return f"{DEFAULT_CONTAINER_PREFIX}{target}", target
        return target, None

    def get_live_docker_status(self, container_name_or_id: str) -> str:
        """Queries Docker for actual live status (running, exited, created, missing)."""
        res = subprocess.run(
            ["docker", "inspect", "--format={{.State.Status}}", container_name_or_id],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            status = res.stdout.strip().lower()
            return "running" if status == "running" else "stopped"
        return "not_found"

    def stop_instance(self, target: str):
        """Stops Facebook & clears stale proxy inside container, stops Docker container, and releases proxy."""
        c_name, acc_uid = self.resolve_target(target)
        try:
            if self.get_live_docker_status(c_name) == "running":
                subprocess.run(
                    [
                        "docker",
                        "exec",
                        "-u",
                        "0",
                        c_name,
                        "sh",
                        "-c",
                        (
                            f"am force-stop {FB_KATANA_PACKAGE} 2>/dev/null || true; "
                            "settings delete global http_proxy 2>/dev/null || true; "
                            "settings delete global global_http_proxy_host 2>/dev/null || true; "
                            "settings delete global global_http_proxy_port 2>/dev/null || true; "
                            "settings delete global global_http_proxy_exclusion_list 2>/dev/null || true; "
                            "settings delete global global_proxy_pac_url 2>/dev/null || true"
                        ),
                    ],
                    capture_output=True,
                    timeout=4,
                )
        except Exception:
            pass
        subprocess.run(["docker", "stop", c_name], capture_output=True)
        RedroidRepository.update_status(c_name, "stopped")
        if acc_uid:
            ProxyService.release_proxy(acc_uid)
        logger.info(f"Container '{c_name}' stopped and proxy released.")

    def stop_all_instances(self) -> int:
        """Stops all currently running Redroid containers, updates DB statuses, and releases all bound proxies."""
        try:
            res = subprocess.run(
                [
                    "docker",
                    "ps",
                    "--filter",
                    f"name={DEFAULT_CONTAINER_PREFIX}",
                    "--format",
                    "{{.Names}}",
                ],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0:
                running_names = [
                    n.strip() for n in res.stdout.splitlines() if n.strip()
                ]
            else:
                running_names = []
        except Exception as e:
            logger.warning(f"Error querying running docker containers: {e}")
            running_names = []

        stopped_count = 0
        for c_name in running_names:
            self.stop_instance(c_name)
            stopped_count += 1

        logger.info(f"Stopped all {stopped_count} running Redroid containers.")
        return stopped_count

    def _resolve_proxy_url_ref(self, proxy_url: Optional[str]) -> Optional[str]:
        if not proxy_url:
            return proxy_url
        from src.db.repository import ProxyRepository
        proxies = ProxyRepository.list_all()
        if str(proxy_url).isdigit():
            matched = [p for p in proxies if p.id == int(proxy_url)]
            return matched[0].url if matched else proxy_url
        matched = [p for p in proxies if p.name == proxy_url or p.url == proxy_url]
        return matched[0].url if matched else proxy_url

    def _acquire_proxy_before_boot(
        self,
        acc_uid: Optional[str],
        proxy_url: Optional[str],
        use_proxy: bool,
        offline_only: bool,
        cancel_event: Optional[threading.Event] = None,
        existing_proxy: Optional[Proxy] = None,
    ) -> Optional[str]:
        """Acquires, rotates, and pre-flight probes a proxy BEFORE starting/creating container (fail-closed)."""
        if offline_only or not use_proxy:
            return None
        resolved_ref = self._resolve_proxy_url_ref(proxy_url)
        if acc_uid:
            _, parsed_proxy, proxy_msg = ProxyService.acquire_and_rotate_proxy(
                account_uid=acc_uid,
                proxy_url_override=resolved_ref,
                cancel_event=cancel_event,
                existing_proxy=existing_proxy,
                verify_outbound=True,
            )
            if not parsed_proxy:
                raise RuntimeError(
                    f"Fail-closed: could not acquire/verify proxy for UID {acc_uid}: {proxy_msg}"
                )
            return parsed_proxy["formatted_url"]

        if resolved_ref:
            _, parsed_proxy, proxy_msg = ProxyService.acquire_and_rotate_proxy(
                account_uid="standalone",
                proxy_url_override=resolved_ref,
                cancel_event=cancel_event,
                verify_outbound=True,
            )
            if not parsed_proxy:
                raise RuntimeError(f"Fail-closed: proxy verification failed: {proxy_msg}")
            return parsed_proxy["formatted_url"]

        raise RuntimeError("Fail-closed: proxy required but no account UID or proxy URL provided.")

    def _apply_proxy_for_container(
        self,
        c_name: str,
        acc_uid: Optional[str],
        inst: Optional[RedroidInstance],
        formatted_proxy_url: Optional[str],
        use_proxy: bool,
        offline_only: bool = False,
    ) -> None:
        """Applies Android global HTTP proxy (or clears it in offline_only mode) on a running container."""
        if not inst or not inst.adb_port:
            return
        configurator = ContainerProxyConfigurator(get_adb_target(inst.adb_port))
        if offline_only or not use_proxy or not formatted_proxy_url:
            configurator.clear_proxy()
            return

        inst.proxy_url = formatted_proxy_url
        RedroidRepository.add_or_update(inst)
        if configurator.setup_proxy(formatted_proxy_url):
            logger.info(
                f"Assigned and configured proxy '{formatted_proxy_url}' for container '{c_name}'."
            )
        else:
            raise RuntimeError(
                f"Fail-closed: Android global http_proxy verification failed for '{c_name}' ({formatted_proxy_url})."
            )

    def start_instance(
        self,
        target: str,
        proxy_url: Optional[str] = None,
        use_proxy: bool = True,
        max_concurrent: Optional[int] = None,
        offline_only: bool = False,
        cancel_event: Optional[threading.Event] = None,
        existing_proxy: Optional[Proxy] = None,
        ensure_fb_installed: bool = True,
    ):
        """
        Starts an existing Redroid container with:
        1) Pre-boot proxy rotation & pre-flight probe (fail-closed)
        2) Rolling DB fingerprint normalization + container recreate (preserving /data) if stale
        3) Zero-second MM_PROXY_GUARD iptables/ip6tables lockdown immediately after start
        """
        self.ensure_docker_ready(timeout_sec=30.0)
        c_name, acc_uid = self.resolve_target(target)
        if not use_proxy and not offline_only:
            raise RuntimeError("Fail-closed: starting container without proxy is only permitted when offline_only=True.")

        # Check if container exists in Docker
        docker_status = self.get_live_docker_status(c_name)
        if docker_status == "running":
            logger.info(f"Container '{c_name}' is already running.")
            inst = RedroidRepository.get_by_identifier(c_name)
            formatted_proxy_url = self._acquire_proxy_before_boot(
                acc_uid=acc_uid,
                proxy_url=proxy_url,
                use_proxy=use_proxy,
                offline_only=offline_only,
                cancel_event=cancel_event,
                existing_proxy=existing_proxy,
            )
            subprocess.run(
                ["docker", "exec", "-u", "0", c_name, "sh", "-c", f"am force-stop {FB_KATANA_PACKAGE} 2>/dev/null || true"],
                capture_output=True,
                timeout=4,
            )
            self._apply_zero_second_firewall_or_fail(c_name, formatted_proxy_url, offline_only=offline_only)
            self._apply_proxy_for_container(c_name, acc_uid, inst, formatted_proxy_url, use_proxy, offline_only=offline_only)
            return
        elif docker_status == "not_found":
            acc = AccountRepository.get_by_uid(acc_uid) if acc_uid else None
            if acc:
                logger.info(
                    f"Container '{c_name}' does not exist in Docker. Auto-provisioning new container for UID '{acc_uid}' ({acc.username})..."
                )
                new_inst = self.create_instance(
                    account_uid=acc_uid,
                    proxy_url=proxy_url,
                    use_proxy=use_proxy,
                    max_concurrent=max_concurrent,
                    offline_only=offline_only,
                    cancel_event=cancel_event,
                    existing_proxy=existing_proxy,
                )
                AccountRepository.bind_container(
                    acc_uid, new_inst.container_id, new_inst.device_profile_id or ""
                )
                logger.info(
                    f"Successfully auto-provisioned container for UID '{acc_uid}' (Port {new_inst.adb_port})."
                )
                return
            else:
                uid_hint = f" --uid {acc_uid}" if acc_uid else ""
                msg = f"Container '{c_name}' does not exist in Docker. Please create it first using: python main-cli.py redroid create{uid_hint}"
                logger.error(msg)
                raise RuntimeError(msg)

        running_count = self.get_total_running_containers()
        limit = max_concurrent or MAX_CONCURRENT_REDROID_CONTAINERS
        if running_count >= limit:
            evicted = self.evict_oldest_idle_container_if_needed(
                exclude_target=c_name, max_concurrent=limit
            )
            if not evicted:
                msg = f"Cannot start container '{c_name}': Maximum concurrent running container limit reached ({running_count}/{limit}) and all containers are actively executing jobs."
                logger.error(msg)
                raise RuntimeError(msg)

        # 1) Acquire, rotate, and probe proxy BEFORE starting container
        formatted_proxy_url = self._acquire_proxy_before_boot(
            acc_uid=acc_uid,
            proxy_url=proxy_url,
            use_proxy=use_proxy,
            offline_only=offline_only,
            cancel_event=cancel_event,
            existing_proxy=existing_proxy,
        )

        # 2) Normalize persisted DeviceProfile & check if container shell needs rolling recreate
        inst = RedroidRepository.get_by_identifier(c_name)
        target_ver = detect_redroid_android_version(self.image)
        persisted_dp = None
        if acc_uid:
            persisted_dp = (
                DeviceProfileRepository.get_by_id(inst.device_profile_id)
                if (inst and inst.device_profile_id)
                else None
            ) or DeviceProfileRepository.get_by_account_uid(acc_uid)
            if persisted_dp:
                persisted_dp, changed = normalize_persisted_profile(persisted_dp, target_android_ver=target_ver)
                if changed:
                    DeviceProfileRepository.add(persisted_dp)
                    logger.info(
                        f"🔧 Normalized DeviceProfile '{persisted_dp.id}' for UID {acc_uid}: "
                        f"{persisted_dp.brand} {persisted_dp.model} (MAC={persisted_dp.mac_address}, IMEI={persisted_dp.imei})"
                    )

        recreated = False
        if inst and persisted_dp and acc_uid and self._container_needs_recreate(c_name, persisted_dp):
            logger.info(
                f"🔄 Rolling recreate of container '{c_name}' to sync Treble fingerprint & hardware MAC (preserving /data)..."
            )
            storage_dir = self.get_container_storage_dir(acc_uid)
            adb_port = inst.adb_port if inst.adb_port >= DEFAULT_ADB_START_PORT else self.find_available_adb_port(account_uid=acc_uid)
            scrcpy_port = inst.scrcpy_port or (adb_port + 2000)
            subprocess.run(["docker", "rm", "-f", c_name], capture_output=True)
            docker_cmd = self._build_docker_run_cmd(
                container_name=c_name,
                adb_port=adb_port,
                scrcpy_port=scrcpy_port,
                storage_dir=storage_dir,
                device_profile=persisted_dp,
            )
            res = subprocess.run(docker_cmd, capture_output=True, text=True)
            if res.returncode != 0:
                err = res.stderr.strip() or f"Failed to recreate container '{c_name}'"
                logger.error(f"Cannot recreate container '{c_name}': {err}")
                raise RuntimeError(f"Cannot recreate container '{c_name}': {err}")
            new_cid = res.stdout.strip()[:12]
            inst.container_id = new_cid
            inst.adb_port = adb_port
            inst.scrcpy_port = scrcpy_port
            inst.status = "running"
            inst.device_profile_id = persisted_dp.id
            inst.proxy_url = formatted_proxy_url
            RedroidRepository.add_or_update(inst)
            AccountRepository.bind_container(acc_uid, new_cid, persisted_dp.id)
            recreated = True
            logger.info(f"Container '{c_name}' recreated cleanly ({new_cid}) with /data preserved.")

        if not recreated:
            start_res = subprocess.run(
                ["docker", "start", c_name], capture_output=True, text=True
            )
            if start_res.returncode != 0:
                err = start_res.stderr.strip() or f"Failed to start container '{c_name}'"
                logger.error(f"Cannot start container '{c_name}': {err}")
                raise RuntimeError(f"Cannot start container '{c_name}': {err}")
            RedroidRepository.update_status(c_name, "running")
            logger.info(f"Container '{c_name}' started.")

        # 3) Zero-second firewall lockdown IMMEDIATELY after container start/recreate
        self._apply_zero_second_firewall_or_fail(
            c_name,
            proxy_formatted_url=formatted_proxy_url,
            offline_only=offline_only,
        )

        inst = RedroidRepository.get_by_identifier(c_name)
        if inst and inst.adb_port:
            adb_client = ADBClient(port=inst.adb_port)
            logger.info(
                f"Waiting for container '{c_name}' (Port {inst.adb_port}) to finish booting..."
            )
            adb_client.wait_for_boot(timeout_sec=30)
            if ensure_fb_installed and not adb_client.is_app_installed(FB_KATANA_PACKAGE):
                logger.info(
                    f"Facebook app '{FB_KATANA_PACKAGE}' not installed on '{c_name}'. Installing default APK (keeping container running)..."
                )
                self._install_facebook_apk(inst.adb_port)
            subprocess.run(
                ["adb", "-s", get_adb_target(inst.adb_port), "shell", f"am force-stop {FB_KATANA_PACKAGE}"],
                capture_output=True,
                timeout=5,
            )

        # Configure Android global HTTP proxy FIRST (or clear if offline_only) before waking/resetting apps
        self._apply_proxy_for_container(
            c_name,
            acc_uid,
            inst,
            formatted_proxy_url=formatted_proxy_url,
            use_proxy=use_proxy,
            offline_only=offline_only,
        )

        # Ensure correct app sandbox permissions for Facebook app
        self.ensure_app_permissions(c_name)
        self.hide_virtual_keyboard(c_name)
        self.disable_system_animations(c_name)
        device_tweaks.configure_firefox_software_webrender(c_name)

        if acc_uid and inst and inst.adb_port and persisted_dp:
            device_tweaks.apply_post_boot_fingerprint(inst.adb_port, persisted_dp)

        if inst and inst.adb_port and use_proxy and not offline_only:
            if not device_tweaks.reset_unauthenticated_fb_state(c_name, inst.adb_port):
                subprocess.run(
                    ["adb", "-s", get_adb_target(inst.adb_port), "shell", f"am force-stop {FB_KATANA_PACKAGE}"],
                    capture_output=True,
                    timeout=5,
                )

        # Stabilization delay after starting container
        logger.info(
            f"Container '{c_name}' started and configured. Waiting 5s for container to stabilize..."
        )
        time.sleep(5.0)

    def _delete_container_storage(self, storage_dir: Path):
        """Deletes container data directory on disk, bypassing root/read-only ownership created by Android/Docker."""
        parent = storage_dir.parent
        is_vm_path = (parent.is_symlink() and not parent.exists()) or (
            platform.system() == "Darwin" and str(storage_dir).startswith("/home/")
        )

        if not is_vm_path and not storage_dir.exists():
            return

        import shutil
        import stat

        # Helper to make files/folders writable when encountering PermissionError in rmtree
        def _onerror_chmod(func, path, exc_info):
            try:
                os.chmod(path, stat.S_IRWXU | stat.S_IRWXG | stat.S_IRWXO)
                func(path)
            except Exception:
                pass

        # 1. Try standard host cleanup first: ensure write permissions on all subdirectories (e.g. lib-compressed)
        if not is_vm_path:
            try:
                subprocess.run(
                    ["chmod", "-R", "u+rwX", str(storage_dir)], capture_output=True
                )
                if sys.version_info >= (3, 12):
                    shutil.rmtree(
                        storage_dir,
                        on_exc=lambda func, path, exc: _onerror_chmod(func, path, None),
                    )
                else:
                    shutil.rmtree(storage_dir, onerror=_onerror_chmod)
                if not storage_dir.exists():
                    logger.info(f"Deleted container data directory at '{storage_dir}'.")
                    return
            except Exception:
                pass

        # 2. Use Docker helper to purge root-owned or VM-resident directory cleanly
        parent_dir = (
            Path(os.readlink(parent))
            if (parent.is_symlink() and not parent.exists())
            else parent
        )
        dir_name = storage_dir.name
        try:
            res = subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "-v",
                    f"{parent_dir}:/parent",
                    "alpine:latest",
                    "sh",
                    "-c",
                    f"chmod -R 777 /parent/{dir_name} 2>/dev/null || true; rm -rf /parent/{dir_name}",
                ],
                capture_output=True,
                timeout=20,
            )
            if res.returncode == 0:
                logger.info(
                    f"Deleted container data directory via Docker cleanup: '{parent_dir / dir_name}'."
                )
                return
        except Exception as e:
            logger.warning(f"Docker cleanup attempt failed: {e}")

        # 3. Fallback: try sudo rm -rf if passwordless sudo or standard cleanup
        if not is_vm_path:
            try:
                subprocess.run(
                    ["sudo", "-n", "chmod", "-R", "777", str(storage_dir)],
                    capture_output=True,
                )
                subprocess.run(
                    ["sudo", "-n", "rm", "-rf", str(storage_dir)], capture_output=True
                )
            except Exception:
                pass

            if storage_dir.exists():
                logger.warning(
                    f"Could not delete container data directory '{storage_dir}' due to root permissions."
                )

    def remove_instance(self, target: str):
        """Stops and removes a Redroid container, cleans DB record, releases proxy, and deletes container data directory."""
        c_name, acc_uid = self.resolve_target(target)
        if not acc_uid:
            inst = RedroidRepository.get_by_identifier(target)
            if inst and inst.account_uid:
                acc_uid = inst.account_uid
            elif target.isdigit() and len(target) > 5:
                acc_uid = target

        subprocess.run(["docker", "rm", "-f", c_name], capture_output=True)
        if acc_uid:
            ProxyService.release_proxy(acc_uid)
            storage_dir = self.get_container_storage_dir(acc_uid)
            self._delete_container_storage(storage_dir)

        RedroidRepository.delete_by_container(c_name)
        logger.info(f"Container '{c_name}' removed from Docker, DB, and Disk.")
