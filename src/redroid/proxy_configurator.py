"""Proxy configurator for Redroid containers using Android Global HTTP Proxy and QUIC/IP guards."""

import base64
import ipaddress
import logging
import subprocess
import time
from typing import Optional, Tuple
from urllib.parse import urlparse

import requests

from src.core.constants import get_adb_target

logger = logging.getLogger(__name__)

_HOST_IP_CACHE: dict = {"ts": 0.0, "ip": None}
_HOST_IP_CACHE_TTL = 60.0


def _is_truthy_setting(key: str, default: str = "true") -> bool:
    try:
        from src.db.repository import SettingRepository

        val = SettingRepository.get(key, default)
        return str(val).strip().lower() not in ("false", "0", "no", "off")
    except Exception:
        return default.lower() == "true"


class ContainerProxyConfigurator:
    """Configures proxy redirection, QUIC blocking, and outbound IP verification on Redroid."""

    def __init__(self, adb_target: str):
        self.adb_target = adb_target

    @classmethod
    def block_quic_udp_443(cls, container_name: str) -> bool:
        """Blocks outbound UDP:443 inside container so Facebook cannot bypass HTTP proxy via QUIC."""
        if not container_name:
            return False
        cmd = (
            "iptables -C OUTPUT -p udp --dport 443 -j DROP 2>/dev/null "
            "|| iptables -I OUTPUT -p udp --dport 443 -j DROP"
        )
        try:
            res = subprocess.run(
                ["docker", "exec", "-u", "0", container_name, "sh", "-c", cmd],
                capture_output=True,
                text=True,
                timeout=6,
            )
            if res.returncode == 0:
                logger.info(f"Blocked QUIC UDP:443 inside container '{container_name}'.")
                return True
            logger.warning(
                f"Could not apply QUIC UDP:443 iptables rule on '{container_name}': {res.stderr.strip()}"
            )
        except Exception as e:
            logger.warning(f"Error applying QUIC UDP:443 rule on '{container_name}': {e}")
        return False

    @classmethod
    def apply_zero_second_firewall(
        cls,
        container_name: str,
        proxy_host: Optional[str] = None,
        proxy_port: Optional[int] = None,
        offline_only: bool = False,
        max_wait_sec: float = 4.0,
    ) -> bool:
        """
        Installs strict fail-closed OUTPUT firewall (`MM_PROXY_GUARD` + IPv6 block) immediately
        after container start/run so Facebook/Android cannot leak host IP via QUIC, DNS, STUN, or raw TCP.
        """
        if not container_name:
            return False

        if not offline_only and (not proxy_host or not proxy_port):
            logger.error(f"Refusing to apply firewall on '{container_name}': missing proxy_host/proxy_port")
            return False

        proxy_rules = ""
        if not offline_only and proxy_host and proxy_port:
            proxy_rules = (
                f"iptables -A MM_PROXY_GUARD -p tcp -d {proxy_host} --dport {int(proxy_port)} -j ACCEPT; "
                "iptables -A MM_PROXY_GUARD -p udp -d 1.1.1.1 --dport 53 -j ACCEPT; "
                "iptables -A MM_PROXY_GUARD -p tcp -d 1.1.1.1 --dport 53 -j ACCEPT; "
                "iptables -A MM_PROXY_GUARD -p udp -d 1.0.0.1 --dport 53 -j ACCEPT; "
                "iptables -A MM_PROXY_GUARD -p tcp -d 1.0.0.1 --dport 53 -j ACCEPT; "
                "iptables -A MM_PROXY_GUARD -p udp -d 8.8.8.8 --dport 53 -j ACCEPT; "
                "iptables -A MM_PROXY_GUARD -p tcp -d 8.8.8.8 --dport 53 -j ACCEPT; "
                "iptables -A MM_PROXY_GUARD -p udp -d 8.8.4.4 --dport 53 -j ACCEPT; "
                "iptables -A MM_PROXY_GUARD -p tcp -d 8.8.4.4 --dport 53 -j ACCEPT; "
            )

        fw_script = (
            "set -e; "
            "if command -v ip6tables >/dev/null 2>&1; then "
            "  ip6tables -N MM_PROXY_GUARD6 2>/dev/null || ip6tables -F MM_PROXY_GUARD6; "
            "  ip6tables -D OUTPUT -j MM_PROXY_GUARD6 2>/dev/null || true; "
            "  ip6tables -A MM_PROXY_GUARD6 -o lo -j ACCEPT; "
            "  ip6tables -A MM_PROXY_GUARD6 -j DROP; "
            "  ip6tables -I OUTPUT 1 -j MM_PROXY_GUARD6; "
            "fi; "
            "iptables -N MM_PROXY_GUARD 2>/dev/null || iptables -F MM_PROXY_GUARD; "
            "iptables -D OUTPUT -j MM_PROXY_GUARD 2>/dev/null || true; "
            "iptables -A MM_PROXY_GUARD -o lo -j ACCEPT; "
            "iptables -A MM_PROXY_GUARD -p tcp --sport 5555 -j ACCEPT; "
            "iptables -A MM_PROXY_GUARD -p tcp --sport 8000 -j ACCEPT; "
            "iptables -A MM_PROXY_GUARD -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT 2>/dev/null "
            "|| iptables -A MM_PROXY_GUARD -m state --state ESTABLISHED,RELATED -j ACCEPT 2>/dev/null || true; "
            f"{proxy_rules}"
            "(iptables -A MM_PROXY_GUARD -p tcp -j REJECT --reject-with tcp-reset 2>/dev/null "
            "|| iptables -A MM_PROXY_GUARD -p tcp -j DROP); "
            "(iptables -A MM_PROXY_GUARD -j REJECT --reject-with icmp-port-unreachable 2>/dev/null "
            "|| iptables -A MM_PROXY_GUARD -j DROP); "
            "iptables -I OUTPUT 1 -j MM_PROXY_GUARD; "
            "iptables -L MM_PROXY_GUARD -n >/dev/null"
        )

        deadline = time.monotonic() + max_wait_sec
        last_err = ""
        while time.monotonic() < deadline:
            try:
                res = subprocess.run(
                    ["docker", "exec", "-u", "0", container_name, "sh", "-c", fw_script],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if res.returncode == 0:
                    mode_desc = "OFFLINE-ONLY" if offline_only else f"PROXY {proxy_host}:{proxy_port}"
                    logger.info(f"🛡️ Applied zero-second MM_PROXY_GUARD ({mode_desc}) on '{container_name}'.")
                    return True
                last_err = (res.stderr or res.stdout or "").strip()
            except Exception as e:
                last_err = str(e)
            time.sleep(0.08)

        logger.error(f"Failed to apply zero-second MM_PROXY_GUARD on '{container_name}': {last_err}")
        return False

    @classmethod
    def disable_captive_portal_and_set_dns(cls, adb_target: str) -> None:
        """Disables Android captive portal probes and sets Zero-ECS Cloudflare DNS."""
        cmd = (
            "settings put global captive_portal_mode 0; "
            "settings put global captive_portal_detection_enabled 0; "
            "setprop net.dns1 1.1.1.1; "
            "setprop net.dns2 1.0.0.1"
        )
        try:
            subprocess.run(["adb", "-s", adb_target, "shell", cmd], capture_output=True, timeout=6)
        except Exception as e:
            logger.debug(f"Captive portal / DNS tweak skipped on {adb_target}: {e}")

    @classmethod
    def get_host_public_ip(cls, timeout: float = 4.0) -> Optional[str]:
        """Retrieves and briefly caches the host machine's public outbound IP address."""
        now = time.monotonic()
        if _HOST_IP_CACHE["ip"] and (now - _HOST_IP_CACHE["ts"]) < _HOST_IP_CACHE_TTL:
            return _HOST_IP_CACHE["ip"]

        for url in ("https://api.ipify.org", "http://ip-api.com/line/?fields=query"):
            try:
                resp = requests.get(url, timeout=timeout)
                if resp.status_code == 200:
                    cand = resp.text.strip().splitlines()[0].strip()
                    ipaddress.ip_address(cand)
                    _HOST_IP_CACHE["ip"] = cand
                    _HOST_IP_CACHE["ts"] = now
                    return cand
            except Exception:
                continue
        return None

    @staticmethod
    def _extract_ip_from_output(raw_out: str) -> str:
        """Extracts a valid IP address from HTTP response body or plain-text stdout."""
        if not raw_out:
            return ""
        text = raw_out.replace("\r\n", "\n")
        if "\n\n" in text:
            text = text.split("\n\n", 1)[1]
        for token in text.split():
            cand = token.strip()
            try:
                ipaddress.ip_address(cand)
                return cand
            except ValueError:
                continue
        return ""

    @classmethod
    def verify_container_public_ip(
        cls,
        adb_target: str,
        expected_proxy_host: Optional[str] = None,
        host_ip: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Verifies outbound internet connectivity from inside the container via Android's
        configured global HTTP proxy (using built-in `nc` or fallback `curl`/`wget`)
        and fails closed if unreachable or if container IP leaks the host's public IP.
        """
        container_ip = ""
        try:
            settings_res = subprocess.run(
                [
                    "adb",
                    "-s",
                    adb_target,
                    "shell",
                    "settings get global http_proxy; settings get global global_http_proxy_username; settings get global global_http_proxy_password",
                ],
                capture_output=True,
                text=True,
                timeout=6,
            )
            lines = [ln.strip() for ln in (settings_res.stdout or "").splitlines()]
            proxy_hp = lines[0] if lines and lines[0] not in ("", "null", ":0") else ""
            proxy_user = lines[1] if len(lines) > 1 and lines[1] not in ("", "null") else ""
            proxy_pass = lines[2] if len(lines) > 2 and lines[2] not in ("", "null") else ""
        except Exception:
            proxy_hp, proxy_user, proxy_pass = "", "", ""

        if proxy_hp and ":" in proxy_hp:
            p_host, p_port = proxy_hp.rsplit(":", 1)
            if p_port.isdigit():
                auth_hdr = ""
                if proxy_user and proxy_pass:
                    token = base64.b64encode(f"{proxy_user}:{proxy_pass}".encode("utf-8")).decode("ascii")
                    auth_hdr = f"Proxy-Authorization: Basic {token}\\r\\n"
                nc_cmd = (
                    f"printf 'GET http://api.ipify.org/ HTTP/1.1\\r\\n"
                    f"Host: api.ipify.org\\r\\n"
                    f"{auth_hdr}"
                    f"Connection: close\\r\\n\\r\\n' | nc -w 5 {p_host} {p_port}"
                )
                try:
                    res = subprocess.run(
                        ["adb", "-s", adb_target, "shell", nc_cmd],
                        capture_output=True,
                        text=True,
                        timeout=8,
                    )
                    container_ip = cls._extract_ip_from_output(res.stdout or "")
                except Exception as e:
                    return False, f"Container proxy IP probe failed: {e}"

        if not container_ip:
            probe_cmd = (
                "curl -s --max-time 6 https://api.ipify.org 2>/dev/null "
                "|| curl -s --max-time 6 http://ip-api.com/line/?fields=query 2>/dev/null "
                "|| wget -qO- -T 6 http://ip-api.com/line/?fields=query 2>/dev/null"
            )
            try:
                res = subprocess.run(
                    ["adb", "-s", adb_target, "shell", probe_cmd],
                    capture_output=True,
                    text=True,
                    timeout=8,
                )
                container_ip = cls._extract_ip_from_output(res.stdout or "")
            except Exception as e:
                return False, f"Container IP probe execution failed: {e}"

        if not container_ip:
            return False, "Container failed outbound IP check (no internet or proxy unreachable)"

        resolved_host_ip = host_ip if host_ip is not None else cls.get_host_public_ip()
        if resolved_host_ip and container_ip == resolved_host_ip:
            return (
                False,
                f"IP leak detected: container outbound IP {container_ip} matches host IP {resolved_host_ip}",
            )

        logger.info(
            f"Verified container outbound IP on {adb_target}: {container_ip}"
            + (f" (expected proxy host: {expected_proxy_host})" if expected_proxy_host else "")
        )
        return True, container_ip

    @classmethod
    def verify_container_network_isolation(
        cls,
        adb_target: str,
        expected_proxy_host: Optional[str] = None,
        host_ip: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Dual-check network isolation before launching Facebook:
        1) Positive tunnel check: Proxy path returns valid outbound IP != Host IP.
        2) Negative leak check: Direct raw TCP connection bypassing proxy MUST be blocked by MM_PROXY_GUARD.
        """
        resolved_host_ip = host_ip if host_ip is not None else cls.get_host_public_ip()
        ok, detail = cls.verify_container_public_ip(
            adb_target,
            expected_proxy_host=expected_proxy_host,
            host_ip=resolved_host_ip,
        )
        if not ok:
            return False, detail

        leak_cmd = (
            "printf 'GET / HTTP/1.1\\r\\nHost: api.ipify.org\\r\\nConnection: close\\r\\n\\r\\n' "
            "| nc -w 2 api.ipify.org 80 2>/dev/null || true"
        )
        try:
            res = subprocess.run(
                ["adb", "-s", adb_target, "shell", leak_cmd],
                capture_output=True,
                text=True,
                timeout=6,
            )
            direct_ip = cls._extract_ip_from_output(res.stdout or "")
            if direct_ip:
                return False, f"Direct TCP leak detected inside container (got {direct_ip} bypassing proxy)"
        except Exception as e:
            logger.debug(f"Direct leak probe check finished with error (expected when blocked): {e}")

        return True, detail

    @classmethod
    def configure_proxy_for_container(cls, container_name_or_target: str, proxy_url: str) -> bool:
        """Configures proxy on a container or ADB target (e.g. '127.0.0.1:6584' or 'redroid_fb_...')."""
        if not proxy_url:
            return False
        target = str(container_name_or_target)
        resolved_container_name: Optional[str] = None
        if not (":" in target and target.split(":")[-1].isdigit()):
            from src.db.repository import RedroidRepository

            clean_uid = target.replace("redroid_fb_", "")
            inst = RedroidRepository.get_by_account_uid(clean_uid)
            if not inst:
                for row in RedroidRepository.list_all():
                    if row.container_name == target or row.container_id == target:
                        inst = row
                        break
            if inst:
                target = get_adb_target(inst.adb_port)
                resolved_container_name = inst.container_name
            elif target.startswith("redroid_fb_"):
                resolved_container_name = target

        ok = cls(target).setup_proxy(proxy_url)
        if ok and resolved_container_name and _is_truthy_setting("block_quic_udp_443", "true"):
            cls.block_quic_udp_443(resolved_container_name)
        return ok

    def setup_proxy(self, proxy_url: str) -> bool:
        """
        Sets up global HTTP proxy on the Android system via ADB settings.
        Handles format: http://host:port or http://user:pass@host:port
        """
        if not proxy_url:
            return False

        # If a proxy rotation API URL is passed (e.g. proxyxoay.shop or USB4G /rotate/{port}), rotate & resolve
        from src.proxy.service import ProxyService
        proxy_url = ProxyService.normalize_rotation_url(proxy_url)
        if ProxyService.is_rotation_api_url(proxy_url):
            logger.info(f"Resolving HTTP proxy IP:PORT from rotation API URL: {proxy_url[:45]}...")
            try:
                success, parsed_proxy, msg, status = ProxyService.rotate_proxy_api(proxy_url)
                if success and parsed_proxy and "formatted_url" in parsed_proxy:
                    proxy_url = parsed_proxy["formatted_url"]
                else:
                    # Fallback to current_proxy_http in database if rotation was in cooldown or failed
                    from src.db.repository import ProxyRepository

                    for p in ProxyRepository.list_all():
                        if p.url == proxy_url and p.current_proxy_http:
                            parsed_fallback = ProxyService.parse_proxy_http_string(p.current_proxy_http)
                            if parsed_fallback:
                                proxy_url = parsed_fallback["formatted_url"]
                                logger.info(f"Using cached current_proxy_http for container: {proxy_url}")
                                break
            except Exception as e:
                logger.warning(f"Error rotating/resolving proxy API URL: {e}")

        # If passed as raw host:port or host:port:user:pass without protocol
        if "://" not in proxy_url and ":" in proxy_url:
            try:
                from src.proxy.service import ProxyService

                parsed_raw = ProxyService.parse_proxy_http_string(proxy_url)
                if parsed_raw:
                    proxy_url = parsed_raw["formatted_url"]
                else:
                    proxy_url = f"http://{proxy_url}"
            except Exception:
                proxy_url = f"http://{proxy_url}"

        parsed = urlparse(proxy_url)
        proxy_ip = parsed.hostname
        proxy_port = parsed.port

        if not proxy_ip or not proxy_port:
            logger.error(f"Invalid proxy URL provided: {proxy_url}")
            return False

        logger.info(f"Setting Android Global HTTP Proxy on {self.adb_target} -> {proxy_ip}:{proxy_port}")

        commands = [
            "settings delete global global_proxy_pac_url",
            "settings delete global global_http_proxy_exclusion_list",
            f"settings put global http_proxy {proxy_ip}:{proxy_port}",
            f"settings put global global_http_proxy_host {proxy_ip}",
            f"settings put global global_http_proxy_port {proxy_port}",
        ]

        if parsed.username and parsed.password:
            commands.extend([
                f"settings put global global_http_proxy_username {parsed.username}",
                f"settings put global global_http_proxy_password {parsed.password}",
            ])

        for cmd in commands:
            subprocess.run(["adb", "-s", self.adb_target, "shell", cmd], capture_output=True, text=True)

        self.disable_captive_portal_and_set_dns(self.adb_target)

        verify = subprocess.run(
            ["adb", "-s", self.adb_target, "shell", "settings", "get", "global", "http_proxy"],
            capture_output=True,
            text=True,
        )
        current_val = verify.stdout.strip()
        logger.info(f"Verified Android HTTP Proxy on {self.adb_target}: '{current_val}'")
        return current_val == f"{proxy_ip}:{proxy_port}"

    def clear_proxy(self):
        """Clears global proxy settings in Android without writing ':0' (which locks Android 12 ProxyTracker)."""
        logger.info(f"Clearing proxy configuration on {self.adb_target}")
        commands = [
            "settings delete global http_proxy",
            "settings delete global global_http_proxy_host",
            "settings delete global global_http_proxy_port",
            "settings delete global global_http_proxy_exclusion_list",
            "settings delete global global_proxy_pac_url",
            "settings delete global global_http_proxy_username",
            "settings delete global global_http_proxy_password",
        ]
        for cmd in commands:
            subprocess.run(["adb", "-s", self.adb_target, "shell", cmd], capture_output=True)
