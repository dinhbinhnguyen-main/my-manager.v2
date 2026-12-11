"""Unified Redroid session lifecycle helpers (proxy lease, container start, cancel, cleanup)."""

import logging
import threading
import time
from typing import Any, Callable, Optional, Tuple

from src.core.constants import get_adb_target
from src.core.models import Proxy, RedroidInstance
from src.db.repository import AccountRepository, ProxyRepository, RedroidRepository, SettingRepository
from src.redroid.manager import RedroidManager
from src.redroid.proxy_configurator import ContainerProxyConfigurator
from src.redroid.scrcpy_manager import ScrcpyManager

logger = logging.getLogger(__name__)


def is_cancelled(cancel_event: Optional[threading.Event]) -> bool:
    return bool(cancel_event and cancel_event.is_set())


def sleep_interruptible(seconds: float, cancel_event: Optional[threading.Event]) -> bool:
    """Sleeps up to `seconds`, returning True immediately if `cancel_event` is set."""
    if cancel_event is None:
        time.sleep(seconds)
        return False
    return cancel_event.wait(timeout=seconds)


def acquire_proxy_with_cancel(
    uid: str,
    require_proxy: bool = True,
    max_wait_sec: float = 90.0,
    poll_interval_sec: float = 2.0,
    cancel_event: Optional[threading.Event] = None,
) -> Tuple[Optional[Proxy], bool, Optional[str]]:
    """
    Polls ProxyRepository for an available proxy up to `max_wait_sec`.
    Returns `(proxy, cancelled, error_message)`.
    """
    poll_start = time.time()
    while True:
        if is_cancelled(cancel_event):
            return None, True, "Cancelled while waiting for proxy"
        proxy = ProxyRepository.acquire_available_proxy(uid)
        if proxy or not require_proxy:
            return proxy, False, None
        if time.time() - poll_start >= max_wait_sec:
            return None, False, f"No available proxy in pool for UID {uid} after {int(max_wait_sec)}s"
        sleep_interruptible(poll_interval_sec, cancel_event)


def _setting_enabled(key: str, default: str = "true") -> bool:
    try:
        val = SettingRepository.get(key, default)
        return str(val).strip().lower() not in ("false", "0", "no", "off")
    except Exception:
        return default.lower() == "true"


def ensure_container_running(
    uid: str,
    proxy_url: Optional[str] = None,
    use_proxy: bool = True,
    manager: Optional[RedroidManager] = None,
    proxy: Optional[Proxy] = None,
    cancel_event: Optional[threading.Event] = None,
) -> RedroidInstance:
    """Ensures the Redroid container for `uid` is running with zero-second firewall and dual-check isolation."""
    if use_proxy and not proxy_url and not proxy:
        raise RuntimeError(f"Fail-closed: proxy is required to start container for UID {uid}.")

    resolved_proxy_url = proxy_url or (proxy.url if proxy else None)
    mgr = manager or RedroidManager()
    inst = RedroidRepository.get_by_account_uid(uid)
    if not inst:
        inst = mgr.create_instance(
            account_uid=uid,
            proxy_url=resolved_proxy_url,
            use_proxy=use_proxy,
            cancel_event=cancel_event,
            existing_proxy=proxy,
        )
        AccountRepository.bind_container(uid, inst.container_id, inst.device_profile_id or "")
    else:
        mgr.start_instance(
            inst.container_name,
            proxy_url=resolved_proxy_url,
            use_proxy=use_proxy,
            cancel_event=cancel_event,
            existing_proxy=proxy,
        )
        inst = RedroidRepository.get_by_account_uid(uid) or inst

    if isinstance(inst, RedroidInstance) and use_proxy and resolved_proxy_url:
        if _setting_enabled("strict_verify_container_ip_before_launch", "true"):
            ok, detail = ContainerProxyConfigurator.verify_container_network_isolation(
                get_adb_target(inst.adb_port)
            )
            if not ok:
                try:
                    mgr.stop_instance(inst.container_name)
                except Exception:
                    pass
                raise RuntimeError(
                    f"Proxy IP verification failed (network isolation) for '{inst.container_name}': {detail}"
                )

    return inst


def release_session_resources(
    uid: str,
    container_target: Optional[str] = None,
    proxy: Optional[Proxy] = None,
    stop_container: bool = False,
    manager: Optional[RedroidManager] = None,
    scrcpy_mgr: Optional[ScrcpyManager] = None,
    close_scrcpy_port: Optional[int] = None,
    automator: Any = None,
) -> None:
    """Safely closes automator/scrcpy, stops container when requested, and releases proxy lock."""
    if automator is not None:
        try:
            automator.close()
        except Exception:
            pass

    if close_scrcpy_port is not None:
        try:
            (scrcpy_mgr or ScrcpyManager()).close_scrcpy(close_scrcpy_port)
        except Exception:
            pass

    if stop_container and container_target:
        try:
            (manager or RedroidManager()).stop_instance(container_target)
        except Exception as se:
            logger.warning(f"Failed to stop container {container_target}: {se}")

    if proxy and proxy.id is not None:
        try:
            ProxyRepository.release_proxy_by_id(proxy.id)
        except Exception as pe:
            logger.warning(f"Failed to release proxy #{proxy.id}: {pe}")
    elif uid:
        try:
            ProxyRepository.release_proxy_by_account_uid(uid)
        except Exception:
            pass
