"""Pure-Python automation execution service (shared by FastAPI Sidecar, CLI, and Scripts)."""

import json
import logging
import queue
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import requests

from src.automation.base_automator import BaseAutomator
from src.automation.daily_rotation import parse_target_weekday, partition_accounts_by_weekday
from src.automation.facebook.login import record_login_result
from src.automation.facebook.router import FBActionRouter
from src.automation.session_runner import (
    acquire_proxy_with_cancel,
    ensure_container_running,
    is_cancelled,
    release_session_resources,
    sleep_interruptible,
)
from src.core.constants import FB_KATANA_PACKAGE, MAX_CONCURRENT_REDROID_CONTAINERS, get_adb_target
from src.core.models import Account
from src.db.repository import AccountRepository, ProxyRepository, RedroidRepository
from src.diagnostics.ui_dumper import dump_bot_view
from src.redroid.manager import RedroidManager
from src.redroid.proxy_configurator import ContainerProxyConfigurator
from src.redroid.scrcpy_manager import ScrcpyManager

logger = logging.getLogger(__name__)

PROXY_REQUIRED_ACTIONS = {
    "open_facebook_scrcpy",
    "open_scrcpy",
    "open_facebook",
    "open_app",
    "view_account",
    "fb_scrcpy",
    "fb_open_scrcpy",
    "login",
    "fb_login",
    "check_group_limit",
    "check_limit",
    "group_limit",
}

SCRCPY_WAIT_ACTIONS = {
    "open_facebook_scrcpy",
    "open_scrcpy",
    "open_facebook",
    "open_app",
    "view_account",
    "fb_scrcpy",
    "fb_open_scrcpy",
}

AUTO_STOP_ACTIONS = SCRCPY_WAIT_ACTIONS | {
    "login",
    "fb_login",
    "check_login",
    "is_logged_in",
    "check_group_limit",
    "check_limit",
    "group_limit",
    "fb_check_limit",
}


def _emit(on_progress: Optional[Callable[[Dict[str, Any]], None]], payload: Dict[str, Any]) -> None:
    if on_progress:
        try:
            on_progress(payload)
        except Exception:
            pass


def _log_container_ip(
    uid: str,
    adb_port: int,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> None:
    """Reads Android global http_proxy and checks outbound IP from inside the container via ADB."""
    adb_target = get_adb_target(adb_port)
    android_proxy = ""
    try:
        res = subprocess.run(
            ["adb", "-s", adb_target, "shell", "settings", "get", "global", "http_proxy"],
            capture_output=True,
            text=True,
            timeout=4,
        )
        raw = res.stdout.strip()
        if raw and raw not in ("null", ":0"):
            android_proxy = raw
    except Exception:
        pass

    public_info = ""
    try:
        probe = subprocess.run(
            [
                "adb",
                "-s",
                adb_target,
                "shell",
                "curl -s --max-time 4 http://ip-api.com/json 2>/dev/null || wget -qO- -T 4 http://ip-api.com/json 2>/dev/null",
            ],
            capture_output=True,
            text=True,
            timeout=6,
        )
        raw_json = (probe.stdout or "").strip()
        if raw_json.startswith("{"):
            resp = json.loads(raw_json)
            ip = resp.get("query") or "Unknown"
            loc = ", ".join(x for x in (resp.get("city") or "", resp.get("country") or "") if x)
            isp = resp.get("isp") or ""
            public_info = f"{ip} ({loc}{f' - {isp}' if isp else ''})" if loc or isp else ip
    except Exception:
        pass

    if not public_info and android_proxy:
        try:
            proxies = {"http": f"http://{android_proxy}", "https": f"http://{android_proxy}"}
            resp = requests.get("http://ip-api.com/json", proxies=proxies, timeout=4).json()
            ip = resp.get("query") or "Unknown"
            loc = ", ".join(x for x in (resp.get("city") or "", resp.get("country") or "") if x)
            isp = resp.get("isp") or ""
            public_info = f"{ip} ({loc}{f' - {isp}' if isp else ''}) [proxy-probed]" if loc or isp else f"{ip} [proxy-probed]"
        except Exception as e:
            public_info = f"Check IP failed ({str(e)[:45]})"
    elif not public_info:
        public_info = "In-container probe unavailable"

    msg = (
        f"Container IP (Port {adb_port}): {public_info} | Android http_proxy={android_proxy}"
        if android_proxy
        else f"Container IP (Port {adb_port}): {public_info} | Direct (No Proxy)"
    )
    if on_progress:
        _emit(on_progress, {"uid": uid, "stage": "container_ip", "message": msg})
    else:
        logger.info(msg)


def run_account_action(
    uid: str,
    action: str,
    params: Optional[Dict[str, Any]] = None,
    auto_stop: bool = False,
    cancel_event: Optional[threading.Event] = None,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Executes a single Facebook action on an account's Redroid container with safe cleanup."""
    uid = re.sub(r"[\'\"\s]", "", str(uid))
    params = dict(params or {})
    action_clean = str(action).lower().strip()
    manager = RedroidManager()

    if is_cancelled(cancel_event):
        return {"uid": uid, "action": action, "success": False, "cancelled": True, "error": "Cancelled before start"}

    acc = AccountRepository.get_by_uid(uid) or Account(uid=uid, password="", username=f"User_{uid}")

    is_proxy_required = True
    _emit(on_progress, {"uid": uid, "stage": "acquiring_proxy", "message": f"Acquiring proxy for {uid}..."})
    proxy, was_cancelled, proxy_err = acquire_proxy_with_cancel(
        uid=uid,
        require_proxy=is_proxy_required,
        max_wait_sec=90.0,
        cancel_event=cancel_event,
    )
    if was_cancelled:
        return {"uid": uid, "action": action, "success": False, "cancelled": True, "error": proxy_err}
    if not proxy:
        msg = proxy_err or f"No available proxy in pool for UID {uid} (proxy required for '{action}')"
        _emit(on_progress, {"uid": uid, "stage": "failed", "message": msg})
        return {"uid": uid, "action": action, "success": False, "cancelled": False, "error": msg}

    proxy_url = proxy.url
    redroid_inst = None
    automator = None
    cancelled = False

    try:
        if is_cancelled(cancel_event):
            cancelled = True
            return {"uid": uid, "action": action, "success": False, "cancelled": True, "error": "Cancelled"}

        _emit(on_progress, {"uid": uid, "stage": "starting_container", "message": f"Preparing Redroid container for {uid}..."})
        redroid_inst = ensure_container_running(
            uid=uid,
            proxy_url=proxy_url,
            use_proxy=True,
            manager=manager,
            proxy=proxy,
            cancel_event=cancel_event,
        )

        if is_cancelled(cancel_event):
            cancelled = True
            return {"uid": uid, "action": action, "success": False, "cancelled": True, "error": "Cancelled after container start"}

        _log_container_ip(uid, redroid_inst.adb_port, on_progress)

        _emit(on_progress, {"uid": uid, "stage": "connecting_adb", "message": f"Connecting UIAutomator2 on port {redroid_inst.adb_port}..."})
        automator = BaseAutomator(adb_port=redroid_inst.adb_port)
        if not automator.initialize():
            error_msg = f"Failed to connect ADB/UIAutomator2 to port {redroid_inst.adb_port}"
            if action_clean in ("login", "fb_login"):
                record_login_result(uid, False, "ERROR", error_msg)
            _emit(on_progress, {"uid": uid, "stage": "failed", "message": error_msg})
            return {"uid": uid, "action": action, "success": False, "cancelled": False, "error": error_msg}

        if is_cancelled(cancel_event):
            cancelled = True
            return {"uid": uid, "action": action, "success": False, "cancelled": True, "error": "Cancelled before action dispatch"}

        pre_action_dump_dir = params.get("pre_action_dump_dir")
        if pre_action_dump_dir:
            _emit(on_progress, {"uid": uid, "stage": "pre_action_dump", "message": f"Launching Facebook & dumping UI for {uid}..."})
            automator.launch(deeplink="fb://feed")
            if automator._get_foreground_package() != automator.package_name:
                automator.ensure_foreground()
            if automator._get_foreground_package() == automator.package_name:
                dump_bot_view(
                    automator,
                    output_dir=Path(pre_action_dump_dir),
                    account_uid=uid,
                    step_name=f"pre_{action_clean}",
                    mirror_to_latest=False,
                )
            else:
                logger.warning(f"Facebook app is not in foreground for {uid}; skipping pre-action UI dump.")

        _emit(on_progress, {"uid": uid, "stage": "running_action", "message": f"Running '{action}' on {uid}..."})
        res = bool(FBActionRouter.dispatch(automator, acc, action_name=action, params=params))

        if action_clean in ("login", "fb_login"):
            sleep_interruptible(10.0 if res else 3.0, cancel_event)
            auto_stop = True

        if action_clean in AUTO_STOP_ACTIONS:
            auto_stop = True

        _emit(
            on_progress,
            {
                "uid": uid,
                "stage": "completed" if res else "failed",
                "message": f"Action '{action}' {'succeeded' if res else 'failed'} for {uid}",
            },
        )
        return {
            "uid": uid,
            "action": action,
            "success": res,
            "cancelled": is_cancelled(cancel_event),
            "error": None if res else "Action returned False",
        }

    except Exception as e:
        logger.error(f"Error executing action '{action}' on UID {uid}: {e}", exc_info=True)
        _emit(on_progress, {"uid": uid, "stage": "failed", "message": f"Error for {uid}: {e}"})
        return {"uid": uid, "action": action, "success": False, "cancelled": is_cancelled(cancel_event), "error": str(e)}

    finally:
        release_session_resources(
            uid=uid,
            container_target=redroid_inst.container_name if redroid_inst else None,
            proxy=proxy,
            stop_container=bool((auto_stop or cancelled or is_cancelled(cancel_event)) and redroid_inst),
            manager=manager,
            automator=automator,
        )


def run_group_scrcpy_queue(
    group_id: int = 0,
    target_day: Optional[Any] = None,
    status_filter: str = "live",
    max_concurrency: Optional[int] = None,
    open_fb: bool = True,
    cancel_event: Optional[threading.Event] = None,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Runs a rolling Scrcpy queue for accounts in the target weekday bucket."""
    weekday_idx = parse_target_weekday(target_day)
    buckets = partition_accounts_by_weekday(group_id=group_id, status_filter=status_filter)
    accounts = buckets.get(weekday_idx, [])

    if not accounts:
        return {"total": 0, "completed": 0, "failed": 0, "cancelled": is_cancelled(cancel_event)}

    avail_proxies = ProxyRepository.list_all(status="available")
    proxy_count = len(avail_proxies)
    if proxy_count == 0:
        raise RuntimeError("No available proxies in pool (status='available').")

    hard_cap = max_concurrency or MAX_CONCURRENT_REDROID_CONTAINERS
    concurrency = max(1, min(proxy_count, hard_cap, len(accounts)))

    work_q: queue.Queue[Account] = queue.Queue()
    for acc in accounts:
        work_q.put(acc)

    lock = threading.Lock()
    stats = {"total": len(accounts), "completed": 0, "failed": 0, "active_uids": []}
    manager = RedroidManager()
    scrcpy_mgr = ScrcpyManager()

    def _worker():
        while not is_cancelled(cancel_event):
            try:
                acc = work_q.get_nowait()
            except queue.Empty:
                break

            uid = acc.uid
            proxy = None
            inst = None
            with lock:
                stats["active_uids"].append(uid)
            _emit(on_progress, dict(stats, current_uid=uid, stage="starting"))

            try:
                proxy, was_cancelled, _ = acquire_proxy_with_cancel(
                    uid=uid, require_proxy=True, max_wait_sec=90.0, cancel_event=cancel_event
                )
                if was_cancelled:
                    break
                if not proxy:
                    with lock:
                        stats["failed"] += 1
                    continue

                inst = ensure_container_running(
                    uid=uid,
                    proxy_url=proxy.url,
                    use_proxy=True,
                    manager=manager,
                    proxy=proxy,
                    cancel_event=cancel_event,
                )

                if open_fb and not is_cancelled(cancel_event):
                    try:
                        automator = BaseAutomator(adb_port=inst.adb_port)
                        if automator.initialize():
                            automator.launch_app(FB_KATANA_PACKAGE)
                            automator.close()
                    except Exception:
                        pass

                if not is_cancelled(cancel_event):
                    title = f"Redroid [UID: {uid}] (Port: {inst.adb_port})"
                    proc = scrcpy_mgr.open_scrcpy_process(adb_port=inst.adb_port, window_title=title)
                    if proc is not None:
                        while proc.poll() is None and not is_cancelled(cancel_event):
                            sleep_interruptible(0.5, cancel_event)
                    with lock:
                        stats["completed"] += 1
            except Exception as e:
                logger.error(f"Scrcpy queue error for {uid}: {e}")
                with lock:
                    stats["failed"] += 1
            finally:
                release_session_resources(
                    uid=uid,
                    container_target=inst.container_name if inst else None,
                    proxy=proxy,
                    stop_container=bool(inst),
                    manager=manager,
                    scrcpy_mgr=scrcpy_mgr,
                    close_scrcpy_port=inst.adb_port if inst else None,
                )
                with lock:
                    if uid in stats["active_uids"]:
                        stats["active_uids"].remove(uid)
                _emit(on_progress, dict(stats, current_uid=uid, stage="finished_item"))
                work_q.task_done()

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [pool.submit(_worker) for _ in range(concurrency)]
        for f in futures:
            f.result()

    return {
        "total": stats["total"],
        "completed": stats["completed"],
        "failed": stats["failed"],
        "cancelled": is_cancelled(cancel_event),
    }
