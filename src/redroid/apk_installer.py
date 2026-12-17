"""APK manifest inspection and single/batch installation helpers for Redroid."""

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.automation.adb_client import ADBClient
from src.core.constants import BASE_DIR, DEFAULT_FB_APK_PATH, DEFAULT_OUTLOOK_APK_PATH, FB_KATANA_PACKAGE
from src.db.repository import AccountRepository, RedroidRepository, SettingRepository

logger = logging.getLogger(__name__)


def _get_apk_path_from_setting(setting_name: str, fallback: Path) -> Path:
    """Reads an APK path from the settings table, resolving relative paths against BASE_DIR."""
    try:
        val = (SettingRepository.get(setting_name, "") or "").strip()
        if val:
            p = Path(val)
            return p if p.is_absolute() else (BASE_DIR / p)
    except Exception:
        pass
    return fallback


def get_default_fb_apk_path() -> Path:
    return _get_apk_path_from_setting("DEFAULT_FB_APK_PATH", DEFAULT_FB_APK_PATH)


def get_default_outlook_apk_path() -> Path:
    return _get_apk_path_from_setting("DEFAULT_OUTLOOK_APK_PATH", DEFAULT_OUTLOOK_APK_PATH)


def extract_apk_package_name(apk_path: str) -> Optional[str]:
    """Extracts Android package name from a `.apk` or bundle (`.apkm`, `.xapk`, `.apks`)."""
    if not apk_path:
        return None
    p = Path(apk_path)
    if not p.exists():
        return None

    if p.suffix.lower() in {".apkm", ".xapk", ".apks"}:
        try:
            with zipfile.ZipFile(str(p), "r") as z:
                names = set(z.namelist())
                for meta_name in ("manifest.json", "info.json"):
                    if meta_name in names:
                        try:
                            meta = json.loads(z.read(meta_name).decode("utf-8", errors="ignore"))
                            pkg = meta.get("package_name") or meta.get("pname") or meta.get("package")
                            if isinstance(pkg, str) and "." in pkg:
                                return pkg.strip()
                        except Exception:
                            pass
                apk_entries = [n for n in z.namelist() if n.lower().endswith(".apk")]
                base_entry = next(
                    (n for n in apk_entries if Path(n).name.lower() in ("base.apk", "base-master.apk")),
                    apk_entries[0] if apk_entries else None,
                )
                if base_entry:
                    with tempfile.TemporaryDirectory(prefix="mm_pkg_probe_") as td:
                        tmp_apk = Path(td) / Path(base_entry).name
                        with z.open(base_entry) as src, open(tmp_apk, "wb") as dst:
                            dst.write(src.read())
                        return extract_apk_package_name(str(tmp_apk))
        except Exception:
            pass
        return None

    for tool in ["apkanalyzer", "/opt/homebrew/bin/apkanalyzer", "aapt", "aapt2"]:
        tool_path = shutil.which(tool) or (tool if os.path.exists(tool) else None)
        if tool_path:
            try:
                if "apkanalyzer" in tool_path:
                    res = subprocess.run(
                        [tool_path, "manifest", "application-id", str(p)],
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    if res.returncode == 0 and res.stdout.strip():
                        return res.stdout.strip()
                elif "aapt" in tool_path:
                    res = subprocess.run(
                        [tool_path, "dump", "badging", str(p)],
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    m = re.search(r"package: name='([^']+)'", res.stdout)
                    if m:
                        return m.group(1)
            except Exception:
                pass

    try:
        with zipfile.ZipFile(str(p), "r") as z:
            manifest_data = z.read("AndroidManifest.xml")
            strings = re.findall(rb"([a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)+)", manifest_data)
            for s in strings:
                decoded = s.decode("ascii", errors="ignore")
                if "." in decoded and not decoded.startswith(("android.", "http", "schemas.", "androidx.", "kotlin")):
                    if "facebook" in decoded or "katana" in decoded:
                        return decoded
                    if re.match(r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$", decoded):
                        return decoded
    except Exception:
        pass

    lower_name = p.name.lower()
    if "facebook" in lower_name or "fb" in lower_name or "katana" in lower_name:
        return FB_KATANA_PACKAGE

    return None


def install_facebook_apk(
    adb_port: int,
    apk_path: Optional[str] = None,
    adb_client_cls: Any = ADBClient,
) -> None:
    """Automatically installs Facebook APK into Redroid container via ADB if not already installed."""
    target_apk = Path(apk_path) if apk_path else get_default_fb_apk_path()
    client = adb_client_cls(port=adb_port)

    logger.info(f"Waiting for Redroid (Port {adb_port}) to finish booting before checking APK...")
    if not client.wait_for_boot(timeout_sec=45):
        logger.warning(f"Redroid container on port {adb_port} did not complete boot in time.")
        return

    pkg_name = extract_apk_package_name(str(target_apk)) or FB_KATANA_PACKAGE
    if client.is_app_installed(pkg_name):
        logger.info(f"App package '{pkg_name}' is already installed on port {adb_port}.")
        return

    if not target_apk.exists():
        logger.warning(f"APK not found at '{target_apk}'.")
        return

    logger.info(f"Installing APK '{target_apk}' on port {adb_port}...")
    client.install_apk(str(target_apk))


def install_firefox_with_webrender(
    container_name: str,
    adb_port: int,
    adb_client_cls: Any = ADBClient,
) -> bool:
    """Installs Firefox APK if present in data/apks, initializes its profile, and enables Software WebRender."""
    from src.core.constants import FIREFOX_PACKAGE, get_adb_target, resolve_default_firefox_apk_path
    from src.redroid import device_tweaks

    target_apk = resolve_default_firefox_apk_path()
    if not target_apk.exists():
        logger.debug(f"Firefox APK not found at '{target_apk}'; skipping auto-install.")
        return False

    client = adb_client_cls(port=adb_port)
    if not client.is_app_installed(FIREFOX_PACKAGE):
        logger.info(f"Installing Firefox APK '{target_apk}' on port {adb_port}...")
        if not client.install_apk(str(target_apk)):
            logger.warning(f"Failed to install Firefox APK '{target_apk}' on port {adb_port}.")
            return False

    device_tweaks.ensure_app_permissions(container_name, package_name=FIREFOX_PACKAGE)

    # Launch Firefox briefly if *.default* profile does not exist yet so user.js can be written immediately
    check_cmd = [
        "docker",
        "exec",
        "-u",
        "0",
        container_name,
        "sh",
        "-c",
        "ls -d /data/data/org.mozilla.firefox/files/mozilla/*.default* 2>/dev/null",
    ]
    res = subprocess.run(check_cmd, capture_output=True, text=True)
    if res.returncode != 0 or not res.stdout.strip():
        adb_target = get_adb_target(adb_port)
        subprocess.run(
            ["adb", "-s", adb_target, "shell", f"am start -n {FIREFOX_PACKAGE}/.App"],
            capture_output=True,
            timeout=10,
        )
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            chk = subprocess.run(check_cmd, capture_output=True, text=True)
            if chk.returncode == 0 and chk.stdout.strip():
                break
            time.sleep(1.0)
        subprocess.run(
            ["adb", "-s", adb_target, "shell", f"am force-stop {FIREFOX_PACKAGE}"],
            capture_output=True,
            timeout=5,
        )

    return device_tweaks.configure_firefox_software_webrender(container_name)


def install_apk_status(
    manager: Any,
    target: str,
    apk_path: str,
    auto_start: bool = True,
    use_proxy: bool = False,
    stop_after: bool = True,
    max_concurrent: int = 4,
    force: bool = False,
    adb_client_cls: Any = ADBClient,
) -> str:
    """Installs an APK onto a Redroid container and returns 'created' | 'installed' | 'skipped' | 'failed'."""
    target_apk = Path(apk_path)
    if not target_apk.exists():
        msg = f"APK file not found at path '{target_apk}'"
        logger.error(msg)
        raise FileNotFoundError(msg)

    pkg_name = extract_apk_package_name(str(target_apk))
    c_name, acc_uid = manager.resolve_target(target)
    inst = RedroidRepository.get_by_identifier(target)
    if not inst and acc_uid:
        inst = RedroidRepository.get_by_account_uid(acc_uid)

    target_container_name = c_name

    try:
        if not inst:
            if target.isdigit() and len(target) <= 5:
                adb_port = int(target)
                c_name = f"port_{adb_port}"
                target_container_name = c_name
            else:
                acc = AccountRepository.get_by_uid(acc_uid) if acc_uid else None
                if not acc and not acc_uid and target:
                    acc = AccountRepository.get_by_uid(target)
                    if acc:
                        acc_uid = acc.uid

                if acc and auto_start:
                    try:
                        inst = manager.create_instance(
                            account_uid=acc.uid,
                            apk_path=str(target_apk),
                            use_proxy=use_proxy,
                            max_concurrent=max_concurrent,
                            offline_only=(not use_proxy),
                        )
                        AccountRepository.bind_container(acc.uid, inst.container_id, inst.device_profile_id or "")
                        target_container_name = inst.container_name
                        return "created"
                    except Exception as e:
                        logger.error(f"Failed to auto-provision container for UID '{acc.uid}': {e}")
                        return "failed"
                return "failed"
        else:
            c_name = inst.container_name
            target_container_name = c_name
            adb_port = inst.adb_port
            if not acc_uid and inst.account_uid:
                acc_uid = inst.account_uid

        live_status = manager.get_live_docker_status(c_name)
        if live_status != "running":
            if not auto_start:
                logger.error(f"Container '{c_name}' is not running.")
                return "failed"
            if live_status == "not_found" and acc_uid:
                try:
                    inst = manager.create_instance(
                        account_uid=acc_uid,
                        apk_path=str(target_apk),
                        use_proxy=use_proxy,
                        max_concurrent=max_concurrent,
                        offline_only=(not use_proxy),
                    )
                    AccountRepository.bind_container(acc_uid, inst.container_id, inst.device_profile_id or "")
                    target_container_name = inst.container_name
                    return "created"
                except Exception as e:
                    logger.error(f"Failed to auto-recreate container for UID '{acc_uid}': {e}")
                    return "failed"

            manager.start_instance(
                c_name,
                use_proxy=use_proxy,
                max_concurrent=max_concurrent,
                offline_only=(not use_proxy),
                ensure_fb_installed=False,
            )

        client = adb_client_cls(port=adb_port)
        if not client.wait_for_boot(timeout_sec=35):
            logger.warning(f"Redroid container on port {adb_port} did not boot in time.")
            return "failed"

        already_installed = bool(pkg_name and client.is_app_installed(pkg_name))
        if already_installed and not force:
            logger.info(f"Package '{pkg_name}' already installed on '{c_name}'. Skipping (pass --force to reinstall/upgrade).")
            manager.ensure_app_permissions(c_name, package_name=pkg_name)
            return "skipped"

        if force and already_installed and pkg_name:
            logger.info(f"Force reinstall: uninstalling existing '{pkg_name}' on '{c_name}' before installing '{target_apk}'...")
            subprocess.run(["adb", "-s", client.target, "uninstall", pkg_name], capture_output=True, text=True, timeout=30)

        logger.info(f"Installing APK '{target_apk}' on ADB port {adb_port} (force={force})...")
        installed_ok = client.install_apk(str(target_apk))

        if installed_ok:
            if pkg_name:
                manager.ensure_app_permissions(c_name, package_name=pkg_name)
            return "installed"
        return "failed"
    finally:
        if stop_after and target_container_name:
            try:
                manager.stop_instance(target_container_name)
            except Exception as e:
                logger.warning(f"Error stopping container '{target_container_name}': {e}")


def install_apk_batch(
    manager: Any,
    targets: List[str],
    apk_path: str,
    max_workers: int = 4,
    use_proxy: bool = False,
    stop_after: bool = True,
    force: bool = False,
) -> Dict[str, str]:
    """Installs an APK onto multiple Redroid containers in parallel."""
    if not targets:
        return {}

    results: Dict[str, str] = {}

    def _worker(tgt: str) -> Tuple[str, str]:
        try:
            status = manager.install_apk_status(
                tgt,
                apk_path=apk_path,
                auto_start=True,
                use_proxy=use_proxy,
                stop_after=stop_after,
                max_concurrent=max_workers,
                force=force,
            )
            return tgt, status
        except Exception as e:
            logger.error(f"Failed to install APK for target '{tgt}': {e}")
            return tgt, "failed"

    workers_count = min(len(targets), max_workers) if max_workers > 0 else 1
    with ThreadPoolExecutor(max_workers=workers_count) as executor:
        future_to_tgt = {executor.submit(_worker, tgt): tgt for tgt in targets}
        for future in as_completed(future_to_tgt):
            tgt, status = future.result()
            results[tgt] = status

    return {tgt: results.get(tgt, "failed") for tgt in targets}
