"""Redroid Container Lifecycle Manager."""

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
    get_adb_host,
    get_adb_target,
)
from src.core.fingerprint import DeviceProfile, generate_device_profile
from src.core.models import RedroidInstance
from src.db.repository import (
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

    def create_instance(
        self,
        account_uid: str,
        device_profile: Optional[DeviceProfile] = None,
        proxy_url: Optional[str] = None,
        apk_path: Optional[str] = None,
        use_proxy: bool = True,
        max_concurrent: Optional[int] = None,
    ) -> RedroidInstance:
        """Spawns a new Redroid docker container with assigned device fingerprint, optional proxy, and Facebook APK."""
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

        if not device_profile:
            persisted = DeviceProfileRepository.get_by_account_uid(account_uid)
            if persisted:
                device_profile = persisted
                logger.info(
                    f"Reusing persisted DeviceProfile '{device_profile.id}' ({device_profile.brand} {device_profile.model}) for UID {account_uid}"
                )
            else:
                device_profile = generate_device_profile()

        DeviceProfileRepository.add(device_profile)

        # Acquire and rotate a Proxy URL for this account if use_proxy is True
        parsed_proxy = None
        if use_proxy:
            proxy_obj, parsed_proxy, proxy_msg = ProxyService.acquire_and_rotate_proxy(
                account_uid=account_uid, proxy_url_override=proxy_url
            )
            if parsed_proxy:
                logger.info(
                    f"Assigned proxy {parsed_proxy['formatted_url']} to UID {account_uid}"
                )
            else:
                logger.warning(
                    f"Could not assign proxy for UID {account_uid}: {proxy_msg}"
                )
        else:
            logger.info(f"Proxy disabled for UID {account_uid} (using default IP).")

        with self._lock:
            adb_port = self.find_available_adb_port(account_uid=account_uid)
            scrcpy_port = adb_port + 2000
            container_name = f"{DEFAULT_CONTAINER_PREFIX}{account_uid}"
            storage_dir = self.get_container_storage_dir(account_uid)

            # Environment variables and build.prop parameters
            build_prop_params = device_profile.to_build_prop_dict()
            cmd_args = []
            for prop_key, prop_val in build_prop_params.items():
                cmd_args.append(f"{prop_key}={prop_val}")
            cmd_args.append(f"androidboot.redroid_width={device_profile.width}")
            cmd_args.append(f"androidboot.redroid_height={device_profile.height}")
            cmd_args.append(f"androidboot.redroid_dpi={device_profile.dpi}")
            cmd_args.append("androidboot.use_memfd=1")

            # Performance optimizations: FPS throttling (saves 40-60% CPU on guest rendering)
            fps_val = int(os.getenv("REDROID_FPS", "15"))
            cmd_args.append(f"androidboot.redroid_fps={fps_val}")

            # Optional GPU acceleration mode (host on Linux if /dev/dri exists or requested, guest fallback)
            gpu_mode = os.getenv("REDROID_GPU_MODE", "guest").strip().lower()
            use_host_gpu = False
            if gpu_mode == "host" or (gpu_mode == "auto" and platform.system() == "Linux" and Path("/dev/dri/renderD128").exists()):
                use_host_gpu = True
                cmd_args.append("androidboot.redroid_gpu_mode=host")
                cmd_args.append("androidboot.redroid_gpu_node=/dev/dri/renderD128")
            else:
                cmd_args.append("androidboot.redroid_gpu_mode=guest")

            logger.info(
                f"Creating Redroid container {container_name} on ADB port {adb_port}..."
            )

            # Ensure any old container with the same name is removed
            subprocess.run(["docker", "rm", "-f", container_name], capture_output=True)

            # Construct Docker run command
            extra_docker_flags = []
            if use_host_gpu:
                extra_docker_flags.extend(["--device", "/dev/dri"])

            docker_cmd = [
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
                # Release proxy lock on failure
                if use_proxy:
                    ProxyService.release_proxy(account_uid)
                raise RuntimeError(f"Docker container creation failed: {e.stderr}")

        # Post-boot initialization outside creation lock
        try:
            # Wait for Android OS to boot before applying post-boot configs
            adb_client = ADBClient(port=adb_port)
            logger.info(
                f"Waiting for Redroid OS (Port {adb_port}) to finish booting..."
            )
            adb_client.wait_for_boot(timeout_sec=45)

            # Apply additional hardware identity props via ADB shell
            self._apply_post_boot_fingerprint(adb_port, device_profile)

            # Configure proxy inside Redroid if available
            if use_proxy and parsed_proxy:
                configurator = ContainerProxyConfigurator(get_adb_target(adb_port))
                if not configurator.setup_proxy(parsed_proxy["formatted_url"]):
                    logger.warning(
                        f"Proxy verification failed for new container '{container_name}' ({parsed_proxy['formatted_url']})."
                    )

            # Install Facebook APK automatically
            self._install_facebook_apk(adb_port, apk_path=apk_path)
            self.ensure_app_permissions(container_name)
            self.hide_virtual_keyboard(container_name)
            self.disable_system_animations(container_name)

            logger.info(
                f"Container '{container_name}' created and initialized. Waiting 10s for container to stabilize..."
            )
            time.sleep(10.0)

            return instance
        except Exception as e:
            logger.warning(
                f"Post-boot setup encountered an error for container '{container_name}': {e}"
            )
            return instance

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
    ) -> str:
        return apk_installer.install_apk_status(
            self,
            target=target,
            apk_path=apk_path,
            auto_start=auto_start,
            use_proxy=use_proxy,
            stop_after=stop_after,
            max_concurrent=max_concurrent,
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
    ) -> bool:
        status = self.install_apk_status(
            target,
            apk_path=apk_path,
            auto_start=auto_start,
            use_proxy=use_proxy,
            stop_after=stop_after,
            max_concurrent=max_concurrent,
        )
        return status in ("created", "installed", "skipped")

    def install_apk_batch(
        self,
        targets: List[str],
        apk_path: str,
        max_workers: int = 4,
        use_proxy: bool = False,
        stop_after: bool = True,
    ) -> Dict[str, str]:
        return apk_installer.install_apk_batch(
            self,
            targets=targets,
            apk_path=apk_path,
            max_workers=max_workers,
            use_proxy=use_proxy,
            stop_after=stop_after,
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
        """Stops a Redroid container, updates DB status, and releases bound proxy."""
        c_name, acc_uid = self.resolve_target(target)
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

    def _apply_proxy_for_container(
        self,
        c_name: str,
        acc_uid: Optional[str],
        inst: Optional[RedroidInstance],
        proxy_url: Optional[str],
        use_proxy: bool,
    ) -> None:
        """Applies or clears Android global HTTP proxy on a running container."""
        if not inst or not inst.adb_port:
            return
        configurator = ContainerProxyConfigurator(get_adb_target(inst.adb_port))
        if not use_proxy:
            configurator.clear_proxy()
            logger.info(
                f"Container '{c_name}' running with default direct IP (global proxy cleared)."
            )
            return

        if not acc_uid and not proxy_url:
            return

        if acc_uid:
            _, parsed_proxy, proxy_msg = ProxyService.acquire_and_rotate_proxy(
                account_uid=acc_uid, proxy_url_override=proxy_url
            )
        else:
            parsed_proxy = {"formatted_url": proxy_url}
            proxy_msg = "direct proxy_url"

        if parsed_proxy:
            formatted = parsed_proxy["formatted_url"]
            inst.proxy_url = formatted
            RedroidRepository.add_or_update(inst)
            if configurator.setup_proxy(formatted):
                logger.info(
                    f"Assigned and configured proxy '{formatted}' for container '{c_name}'."
                )
            else:
                logger.warning(
                    f"Proxy verification failed for container '{c_name}' ({formatted})."
                )
        else:
            logger.warning(
                f"Could not assign proxy when starting container '{c_name}': {proxy_msg}"
            )

    def start_instance(
        self,
        target: str,
        proxy_url: Optional[str] = None,
        use_proxy: bool = True,
        max_concurrent: Optional[int] = None,
    ):
        """Starts an existing Redroid container, acquires/configures proxy (if use_proxy=True), and updates DB status."""
        self.ensure_docker_ready(timeout_sec=30.0)
        c_name, acc_uid = self.resolve_target(target)

        # Check if container exists in Docker
        docker_status = self.get_live_docker_status(c_name)
        if docker_status == "running":
            logger.info(f"Container '{c_name}' is already running.")
            inst = RedroidRepository.get_by_identifier(c_name)
            self._apply_proxy_for_container(c_name, acc_uid, inst, proxy_url, use_proxy)
            return
        elif docker_status == "not_found":
            from src.db.repository import AccountRepository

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

        # Resolve proxy_url target if passed as ID or Name
        if use_proxy and proxy_url and acc_uid:
            from src.db.repository import ProxyRepository

            if str(proxy_url).isdigit():
                proxies = ProxyRepository.list_all()
                matched = [p for p in proxies if p.id == int(proxy_url)]
                if matched:
                    proxy_url = matched[0].url
            else:
                proxies = ProxyRepository.list_all()
                matched = [
                    p for p in proxies if p.name == proxy_url or p.url == proxy_url
                ]
                if matched:
                    proxy_url = matched[0].url

        start_res = subprocess.run(
            ["docker", "start", c_name], capture_output=True, text=True
        )
        if start_res.returncode != 0:
            err = start_res.stderr.strip() or f"Failed to start container '{c_name}'"
            logger.error(f"Cannot start container '{c_name}': {err}")
            raise RuntimeError(f"Cannot start container '{c_name}': {err}")

        RedroidRepository.update_status(c_name, "running")
        logger.info(f"Container '{c_name}' started.")

        inst = RedroidRepository.get_by_identifier(c_name)
        if inst and inst.adb_port:
            adb_client = ADBClient(port=inst.adb_port)
            logger.info(
                f"Waiting for container '{c_name}' (Port {inst.adb_port}) to finish booting..."
            )
            adb_client.wait_for_boot(timeout_sec=30)

        # Ensure correct app sandbox permissions for Facebook app
        self.ensure_app_permissions(c_name)
        self.hide_virtual_keyboard(c_name)
        self.disable_system_animations(c_name)

        if acc_uid and inst and inst.adb_port:
            persisted_dp = (
                DeviceProfileRepository.get_by_id(inst.device_profile_id)
                if inst.device_profile_id
                else None
            ) or DeviceProfileRepository.get_by_account_uid(acc_uid)
            if persisted_dp:
                device_tweaks.apply_post_boot_fingerprint(inst.adb_port, persisted_dp)

        # Acquire and configure (or clear) proxy
        self._apply_proxy_for_container(c_name, acc_uid, inst, proxy_url, use_proxy)

        # Stabilization delay after starting container
        logger.info(
            f"Container '{c_name}' started and configured. Waiting 10s for container to stabilize..."
        )
        time.sleep(10.0)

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
