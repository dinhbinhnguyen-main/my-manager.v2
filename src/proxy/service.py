"""Proxy Rotation Service for proxyxoay.shop and Proxy Lifecycle Management."""

import ipaddress
import os
import re
import threading
import time
import logging
import requests
from typing import Optional, Dict, Any, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from src.core.models import Proxy, ProxyStatus
from src.db.repository import ProxyRepository

logger = logging.getLogger(__name__)


class ProxyService:
    @staticmethod
    def parse_proxy_http_string(proxyhttp_raw: str) -> Optional[Dict[str, Any]]:
        """
        Parses proxyhttp string into host, port, user, pass components.
        Examples:
          "160.250.166.28:10947::" -> host="160.250.166.28", port=10947, user=None, pass=None
          "160.250.166.28:10947:usr:pwd" -> host="160.250.166.28", port=10947, user="usr", pass="pwd"
        """
        if not proxyhttp_raw:
            return None

        parts = proxyhttp_raw.strip().split(":")
        if len(parts) < 2:
            return None

        host = parts[0].strip()
        try:
            port = int(parts[1].strip())
        except ValueError:
            return None

        user = parts[2].strip() if len(parts) > 2 and parts[2].strip() else None
        password = parts[3].strip() if len(parts) > 3 and parts[3].strip() else None

        if user and password:
            formatted_url = f"http://{user}:{password}@{host}:{port}"
        else:
            formatted_url = f"http://{host}:{port}"

        return {
            "host": host,
            "port": port,
            "user": user,
            "pass": password,
            "formatted_url": formatted_url,
            "raw": proxyhttp_raw,
        }

    @staticmethod
    def _extract_cooldown_seconds(msg: str) -> int:
        """
        Extracts remaining cooldown seconds specifically from status 101 message:
        e.g. 'Con 18s moi co the doi proxy' -> 18
        """
        if not msg:
            return 10
        match = re.search(r'(?:Con|chờ)\s*(\d+)\s*s', msg, re.IGNORECASE)
        if match:
            try:
                return int(match.group(1))
            except ValueError:
                pass
        match_generic = re.search(r'(\d+)\s*s\s*moi co the doi', msg, re.IGNORECASE)
        if match_generic:
            try:
                return int(match_generic.group(1))
            except ValueError:
                pass
        return 10

    @staticmethod
    def normalize_rotation_url(proxy_url: str) -> str:
        """Normalizes rotation URLs (fixes single-slash typos like `http:/host` -> `http://host`)."""
        clean = str(proxy_url or "").strip()
        clean = re.sub(r"^(https?):/(?!/)", r"\1://", clean, flags=re.IGNORECASE)
        return clean

    @staticmethod
    def is_usb4g_rotation_url(proxy_url: str) -> bool:
        """Returns True for USB4G Proxy API endpoints like `http://192.168.1.12:5000/rotate/8081`."""
        clean = ProxyService.normalize_rotation_url(proxy_url)
        if "://" not in clean:
            return False
        parsed = urlparse(clean)
        return bool(parsed.hostname and re.match(r"^/rotate/\d+/?$", parsed.path or ""))

    @staticmethod
    def _resolve_usb4g_api_key(query_items: list[Tuple[str, str]]) -> str:
        for k, v in query_items:
            if k.lower() in ("x-api-key", "api_key", "key") and v.strip():
                return v.strip()
        try:
            from src.db.repository import SettingRepository
            db_key = (SettingRepository.get("usb4g_proxy_api_key", "") or "").strip()
            if db_key:
                return db_key
        except Exception:
            pass
        return (os.getenv("USB4G_PROXY_API_KEY", "") or "").strip()

    @classmethod
    def _rotate_usb4g_proxy_api(cls, clean_url: str) -> Tuple[bool, Optional[Dict[str, Any]], str, int]:
        """Triggers POST `/rotate/{port}` on USB4G Proxy API and resolves `<host>:<port>` HTTP proxy."""
        parsed_url = urlparse(clean_url)
        match = re.match(r"^/rotate/(\d+)/?$", parsed_url.path or "")
        if not parsed_url.hostname or not match:
            return False, None, f"Invalid USB4G rotate URL: {clean_url}", -1

        proxy_host = parsed_url.hostname
        proxy_port = int(match.group(1))

        query_items = parse_qsl(parsed_url.query, keep_blank_values=True)
        api_key = cls._resolve_usb4g_api_key(query_items)

        q_user = None
        q_pass = None
        fwd_query = []
        for k, v in query_items:
            kl = k.lower()
            if kl in ("x-api-key", "api_key", "key"):
                continue
            elif kl in ("proxy_user", "user", "username"):
                q_user = v.strip() or None
            elif kl in ("proxy_pass", "pass", "password"):
                q_pass = v.strip() or None
            else:
                fwd_query.append((k, v))

        post_url = urlunparse((
            parsed_url.scheme,
            parsed_url.netloc,
            parsed_url.path,
            parsed_url.params,
            urlencode(fwd_query),
            "",
        ))
        headers = {"X-API-Key": api_key} if api_key else {}

        logger.info(f"Requesting USB4G proxy rotation via POST: {post_url}")
        try:
            resp = requests.post(post_url, headers=headers, timeout=35)
        except Exception as e:
            logger.error(f"Failed to request USB4G Proxy API URL: {e}")
            return False, None, f"Network/HTTP error: {e}", -1

        try:
            data = resp.json() if resp.content else {}
            if not isinstance(data, dict):
                data = {"detail": str(data)}
        except Exception:
            data = {"detail": (resp.text or "").strip()}

        detail = str(data.get("detail") or data.get("message") or "").strip()

        if resp.status_code in (401, 403):
            msg = f"USB4G auth error ({resp.status_code}): {detail or 'Invalid API Key'}. Set 'usb4g_proxy_api_key' in Settings or '?x-api-key=...' in URL."
            logger.error(msg)
            return False, None, msg, resp.status_code

        if resp.status_code == 429:
            msg = detail or "USB4G rotation cooldown (429)"
            logger.warning(f"USB4G rotation cooldown: {msg}")
            return False, None, msg, 101

        if resp.status_code != 200:
            msg = f"USB4G API error ({resp.status_code}): {detail or resp.reason}"
            logger.error(msg)
            return False, None, msg, resp.status_code

        if (
            data.get("success") is False
            or data.get("ok") is False
            or str(data.get("status", "")).lower() in ("error", "failed")
        ):
            msg = detail or f"USB4G rotation failed: {data}"
            logger.error(msg)
            return False, None, msg, -1

        raw_proxy = data.get("proxyhttp") or data.get("proxy_http") or data.get("proxy")
        if isinstance(raw_proxy, str) and raw_proxy.strip():
            raw_clean = re.sub(r"^https?://", "", raw_proxy.strip(), flags=re.IGNORECASE)
            parsed_p = cls.parse_proxy_http_string(raw_clean)
            if parsed_p:
                logger.info(f"USB4G proxy rotated successfully! Endpoint: {parsed_p['host']}:{parsed_p['port']}")
                return True, parsed_p, detail or f"USB4G rotated {parsed_p['host']}:{parsed_p['port']}", 100

        out_host = str(data.get("host") or proxy_host).strip()
        try:
            out_port = int(data.get("port") or proxy_port)
        except (TypeError, ValueError):
            out_port = proxy_port
        out_user = str(data.get("user") or data.get("username") or q_user or "").strip() or None
        out_pass = str(data.get("pass") or data.get("password") or q_pass or "").strip() or None

        formatted_url = (
            f"http://{out_user}:{out_pass}@{out_host}:{out_port}"
            if (out_user and out_pass)
            else f"http://{out_host}:{out_port}"
        )
        parsed_res = {
            "host": out_host,
            "port": out_port,
            "user": out_user,
            "pass": out_pass,
            "formatted_url": formatted_url,
            "raw": f"{out_host}:{out_port}",
        }
        logger.info(f"USB4G proxy rotated successfully! Endpoint: {out_host}:{out_port}")
        return True, parsed_res, detail or f"USB4G rotated {out_host}:{out_port}", 100

    @staticmethod
    def rotate_proxy_api(proxy_url: str) -> Tuple[bool, Optional[Dict[str, Any]], str, int]:
        """
        Requests proxy rotation from a Proxy Rotation API URL (supports both USB4G `POST /rotate/{port}`
        and legacy GET APIs like `proxyxoay.shop`).
        Returns: (success: bool, parsed_proxy: Optional[Dict], message: str, status_code: int)
        """
        clean_url = ProxyService.normalize_rotation_url(proxy_url)
        if ProxyService.is_usb4g_rotation_url(clean_url):
            return ProxyService._rotate_usb4g_proxy_api(clean_url)

        logger.info(f"Requesting proxy rotation from API: {clean_url}")
        try:
            resp = requests.get(clean_url, timeout=15)
            data = resp.json()
        except Exception as e:
            logger.error(f"Failed to request Proxy API URL: {e}")
            return False, None, f"Network/HTTP error: {e}", -1

        try:
            status_code = int(data.get("status", 0))
        except (ValueError, TypeError):
            status_code = 0

        message = data.get("message", "")
        proxy_http_raw = data.get("proxyhttp", "")

        # Status == 100 means proxy rotation succeeded!
        if status_code == 100:
            parsed = ProxyService.parse_proxy_http_string(proxy_http_raw)
            if parsed:
                logger.info(f"Proxy rotated successfully! (Status 100) New IP: {parsed['host']}:{parsed['port']}")
                return True, parsed, message, 100
            else:
                logger.error(f"Status 100 but invalid proxyhttp format: '{proxy_http_raw}'")
                return False, None, f"Invalid proxyhttp format: {proxy_http_raw}", 100

        # Status == 101 means cooldown (e.g. 'Con 18s moi co the doi proxy')
        elif status_code == 101:
            logger.warning(f"Proxy rotation cooldown (Status 101): {message}")
            return False, None, message, 101
        else:
            logger.error(f"Proxy API returned status {status_code}: {message}")
            return False, None, f"API error ({status_code}): {message}", status_code

    @staticmethod
    def is_rotation_api_url(proxy_url: str) -> bool:
        clean = ProxyService.normalize_rotation_url(proxy_url)
        low = clean.lower()
        return ProxyService.is_usb4g_rotation_url(clean) or "api" in low or "key=" in low or ".php" in low

    @staticmethod
    def probe_proxy_outbound_ip(
        formatted_url: str,
        host_ip: Optional[str] = None,
        timeout: float = 8.0,
    ) -> Tuple[bool, str]:
        """Verifies from host that `formatted_url` is reachable and its outbound IP differs from `host_ip`."""
        proxies = {"http": formatted_url, "https": formatted_url}
        outbound_ip = ""
        for attempt in range(2):
            for url in ("https://api.ipify.org", "http://ip-api.com/line/?fields=query"):
                try:
                    resp = requests.get(url, proxies=proxies, timeout=timeout)
                    if resp.status_code == 200:
                        cand = resp.text.strip().splitlines()[0].strip()
                        ipaddress.ip_address(cand)
                        outbound_ip = cand
                        break
                except Exception:
                    continue
            if outbound_ip:
                break
            if attempt == 0:
                time.sleep(1.5)
        if not outbound_ip:
            return False, f"Proxy endpoint '{formatted_url}' unreachable during pre-flight probe"

        if host_ip is None:
            from src.redroid.proxy_configurator import ContainerProxyConfigurator
            host_ip = ContainerProxyConfigurator.get_host_public_ip(timeout=4.0)

        if host_ip and outbound_ip == host_ip:
            return False, f"Proxy pre-flight leak: outbound IP {outbound_ip} matches host IP {host_ip}"
        return True, outbound_ip

    @classmethod
    def acquire_and_rotate_proxy(
        cls,
        account_uid: str,
        proxy_url_override: Optional[str] = None,
        max_retries: int = 10,
        cancel_event: Optional[threading.Event] = None,
        existing_proxy: Optional[Proxy] = None,
        verify_outbound: bool = True,
    ) -> Tuple[Optional[Proxy], Optional[Dict[str, Any]], str]:
        """
        Locks an available Proxy URL from DB for account_uid, calls rotation API, and returns parsed proxy dict.
        Strict logic based on API status:
        - If status == 100: Proxy rotated successfully -> Pre-flight probe & return.
        - If status == 101: Proxy in cooldown (e.g. 'Con 18s moi co the doi proxy') -> Interruptibly sleep XXs and retry.
        """
        if existing_proxy is not None:
            proxy = existing_proxy
        elif proxy_url_override:
            if not cls.is_rotation_api_url(proxy_url_override):
                raw = proxy_url_override.replace("http://", "").replace("https://", "")
                parsed_direct = cls.parse_proxy_http_string(raw)
                if not parsed_direct and "://" in proxy_url_override:
                    from urllib.parse import urlparse
                    u = urlparse(proxy_url_override)
                    if u.hostname and u.port:
                        parsed_direct = {
                            "host": u.hostname,
                            "port": u.port,
                            "user": u.username,
                            "pass": u.password,
                            "formatted_url": proxy_url_override,
                            "raw": proxy_url_override,
                        }
                if parsed_direct:
                    if verify_outbound:
                        ok, detail = cls.probe_proxy_outbound_ip(parsed_direct["formatted_url"])
                        if not ok:
                            return None, None, detail
                    dummy = Proxy(url=proxy_url_override, status=ProxyStatus.WORKING, assigned_account_uid=account_uid, current_proxy_http=parsed_direct["formatted_url"])
                    return dummy, parsed_direct, "Direct proxy validated."
            proxy = ProxyRepository.add(Proxy(url=proxy_url_override, status=ProxyStatus.WORKING, assigned_account_uid=account_uid))
        else:
            proxy = ProxyRepository.acquire_available_proxy(account_uid)

        if not proxy:
            return None, None, "No available Proxy URL in database (all are working or unavailable)."

        def _sleep(sec: float) -> bool:
            if cancel_event is not None:
                return cancel_event.wait(timeout=sec)
            time.sleep(sec)
            return False

        msg = "Unknown error"
        for attempt in range(1, max_retries + 1):
            if cancel_event is not None and cancel_event.is_set():
                return proxy, None, "Cancelled while acquiring proxy"

            success, parsed_proxy, msg, status_code = cls.rotate_proxy_api(proxy.url)

            # STATUS == 100 -> Successfully rotated to new IP, validate before starting container
            if success and parsed_proxy:
                if verify_outbound:
                    ok, detail = cls.probe_proxy_outbound_ip(parsed_proxy["formatted_url"])
                    if not ok:
                        logger.warning(f"Pre-flight probe failed after rotation (attempt {attempt}/{max_retries}): {detail}")
                        msg = detail
                        if _sleep(3):
                            return proxy, None, "Cancelled during proxy probe retry"
                        continue
                proxy_target = proxy.id if proxy.id else proxy.url
                ProxyRepository.update_current_proxy_http(proxy_target, parsed_proxy["formatted_url"])
                proxy.current_proxy_http = parsed_proxy["formatted_url"]
                return proxy, parsed_proxy, "Proxy acquired and rotated successfully."

            # STATUS == 101 -> Cooldown not finished, wait XX seconds before requesting URL again
            if status_code == 101:
                cooldown_sec = cls._extract_cooldown_seconds(msg)
                wait_sec = cooldown_sec + 2  # Add 2-second safety buffer
                logger.info(
                    f"❄️ [Status 101 - Cooldown] Worker UID {account_uid} frozen for {wait_sec}s "
                    f"waiting for proxy URL ({proxy.url}) cooldown to expire (Message: '{msg}')..."
                )
                print(
                    f"❄️ [Worker UID {account_uid}] Status 101 ({cooldown_sec}s remaining) -> Frozen for {wait_sec}s waiting for reset (Attempt {attempt}/{max_retries})..."
                )
                if _sleep(wait_sec):
                    return proxy, None, "Cancelled during proxy rotation cooldown"
            else:
                # Other system/network error (not status 101), wait 5s and retry
                logger.warning(f"Proxy API non-101 error: {msg}. Retrying in 5s...")
                if _sleep(5):
                    return proxy, None, "Cancelled during proxy API retry"

        return proxy, None, f"Failed to acquire new proxy after {max_retries} attempts: {msg}"

    @classmethod
    def release_proxy(cls, account_uid: str):
        """Releases proxy bound to account_uid back to available status."""
        logger.info(f"Releasing proxy bound to account UID {account_uid} back to 'available'...")
        ProxyRepository.release_proxy_by_account_uid(account_uid)
