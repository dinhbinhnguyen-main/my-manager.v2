"""Android container post-boot tweaks: fingerprint props, virtual keyboard, animations, and app permissions."""

import logging
import random
import subprocess
import time
from typing import Callable, Optional, Tuple

from src.core.constants import FB_KATANA_PACKAGE, get_adb_target
from src.core.fingerprint import DeviceProfile
from src.db.repository import RedroidRepository

logger = logging.getLogger(__name__)

_IME_DISABLE_SH = (
    "settings put secure show_ime_with_hard_keyboard 0; "
    "for pkg in $(pm list packages -d 2>/dev/null | grep -iE 'inputmethod|keyboard|gboard' | grep -v 'inputdevices' | cut -d: -f2); do "
    '  pm enable "$pkg" 2>/dev/null; '
    '  pm enable --user 0 "$pkg" 2>/dev/null; '
    "done; "
    "for ime in $(ime list -a -s 2>/dev/null); do "
    '  ime disable "$ime" 2>/dev/null; '
    "done"
)

_IME_ENABLE_SH = (
    "settings put secure show_ime_with_hard_keyboard 1; "
    "for pkg in $(pm list packages -d 2>/dev/null | grep -iE 'inputmethod|keyboard|gboard' | grep -v 'inputdevices' | cut -d: -f2); do "
    '  pm enable "$pkg" 2>/dev/null; '
    '  pm enable --user 0 "$pkg" 2>/dev/null; '
    "done; "
    "for ime in $(ime list -a -s 2>/dev/null); do "
    '  ime enable "$ime" 2>/dev/null; '
    '  ime set "$ime" 2>/dev/null; '
    "done"
)

_ANIMATION_DISABLE_SH = (
    "settings put global window_animation_scale 0.15; "
    "settings put global transition_animation_scale 0.15; "
    "settings put global animator_duration_scale 0.15;"
)


def _resolve_adb_port(target: str) -> Optional[int]:
    inst = RedroidRepository.get_by_identifier(target)
    if inst:
        return inst.adb_port
    if str(target).isdigit() and len(str(target)) <= 5:
        return int(target)
    return None


def _run_container_or_adb_sh(
    c_name: str,
    adb_port: Optional[int],
    script: str,
    use_su_adb: bool = False,
) -> bool:
    """Runs a shell snippet inside container via `docker exec -u 0`, falling back to `adb shell`."""
    try:
        res = subprocess.run(
            ["docker", "exec", "-u", "0", c_name, "sh", "-c", script],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode == 0:
            return True
    except Exception as e:
        logger.debug(f"Docker exec tweak skipped for {c_name}: {e}")

    if adb_port:
        adb_target = get_adb_target(adb_port)
        adb_script = f"su 0 sh -c '{script}'" if use_su_adb else script
        try:
            subprocess.run(["adb", "-s", adb_target, "shell", adb_script], capture_output=True, timeout=10)
            return True
        except Exception as e:
            logger.debug(f"ADB tweak skipped for {adb_target}: {e}")

    return False


def apply_post_boot_fingerprint(adb_port: int, profile: DeviceProfile) -> None:
    """Applies runtime properties (android_id, locale, timezone, VN SIM carrier, battery, developer flag) via ADB."""
    adb_target = get_adb_target(adb_port)
    time.sleep(3)
    subprocess.run(["adb", "connect", adb_target], capture_output=True)
    battery_level = random.randint(45, 85)
    battery_temp = random.randint(310, 365)
    shell_script = (
        f"settings put secure android_id {profile.android_id}; "
        "settings put global development_settings_enabled 0; "
        f"setprop persist.sys.timezone '{profile.timezone}'; "
        f"setprop persist.sys.locale '{profile.locale}'; "
        f"setprop gsm.sim.operator.alpha '{profile.sim_operator_name}'; "
        f"setprop gsm.sim.operator.numeric '{profile.sim_operator_numeric}'; "
        f"setprop gsm.sim.operator.iso-country '{profile.sim_country_iso}'; "
        "setprop gsm.sim.state 'READY'; "
        f"setprop gsm.operator.alpha '{profile.sim_operator_name}'; "
        f"setprop gsm.operator.numeric '{profile.sim_operator_numeric}'; "
        f"setprop gsm.operator.iso-country '{profile.sim_country_iso}'; "
        f"dumpsys battery set level {battery_level}; "
        "dumpsys battery set ac 0; "
        "dumpsys battery set usb 0; "
        "dumpsys battery set status 3; "
        f"dumpsys battery set temp {battery_temp}; "
        "dumpsys battery set present 1"
    )
    subprocess.run(
        ["adb", "-s", adb_target, "shell", shell_script],
        capture_output=True,
    )


def hide_virtual_keyboard(target: str, resolve_target_fn: Callable[[str], Tuple[str, Optional[str]]]) -> bool:
    c_name, _ = resolve_target_fn(target)
    return _run_container_or_adb_sh(c_name, _resolve_adb_port(target), _IME_DISABLE_SH, use_su_adb=True)


def show_virtual_keyboard(target: str, resolve_target_fn: Callable[[str], Tuple[str, Optional[str]]]) -> bool:
    c_name, _ = resolve_target_fn(target)
    return _run_container_or_adb_sh(c_name, _resolve_adb_port(target), _IME_ENABLE_SH, use_su_adb=True)


def is_virtual_keyboard_hidden(target: str, resolve_target_fn: Callable[[str], Tuple[str, Optional[str]]]) -> bool:
    c_name, _ = resolve_target_fn(target)
    try:
        res = subprocess.run(
            [
                "docker",
                "exec",
                "-u",
                "0",
                c_name,
                "sh",
                "-c",
                "settings get secure show_ime_with_hard_keyboard 2>/dev/null",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0:
            return res.stdout.strip() == "0"
    except Exception:
        pass
    return False


def disable_system_animations(target: str, resolve_target_fn: Callable[[str], Tuple[str, Optional[str]]]) -> bool:
    c_name, _ = resolve_target_fn(target)
    return _run_container_or_adb_sh(c_name, _resolve_adb_port(target), _ANIMATION_DISABLE_SH, use_su_adb=False)


_FIREFOX_SW_WEBRENDER_JS = (
    'user_pref("gfx.webrender.software", true);\n'
    'user_pref("gfx.webrender.all", false);\n'
    'user_pref("layers.acceleration.disabled", true);\n'
    'user_pref("gfx.canvas.accelerated", false);\n'
    'user_pref("webgl.disabled", true);\n'
)


def configure_firefox_software_webrender(container_name: str) -> bool:
    """Forces Software WebRender in any existing Firefox GeckoView profile inside the container."""
    script = (
        "MOZ_DIR=/data/data/org.mozilla.firefox/files/mozilla; "
        "[ -d \"$MOZ_DIR\" ] || exit 0; "
        "for prof in \"$MOZ_DIR\"/*.default*; do "
        "  [ -d \"$prof\" ] || continue; "
        "  owner=$(stat -c '%u:%g' \"$prof\" 2>/dev/null); "
        "  cat << 'EOF' > \"$prof/user.js\"\n"
        f"{_FIREFOX_SW_WEBRENDER_JS}"
        "EOF\n"
        "  [ -n \"$owner\" ] && chown \"$owner\" \"$prof/user.js\" 2>/dev/null; "
        "  chmod 600 \"$prof/user.js\" 2>/dev/null; "
        "done"
    )
    try:
        res = subprocess.run(
            ["docker", "exec", "-u", "0", container_name, "sh", "-c", script],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return res.returncode == 0
    except Exception as e:
        logger.debug(f"Firefox Software WebRender tweak skipped for {container_name}: {e}")
        return False


def reset_unauthenticated_fb_state(container_name: str, adb_port: int, package_name: str = FB_KATANA_PACKAGE) -> bool:
    """
    If Facebook app has NOT logged in yet (no `authentication` file in `app_light_prefs`),
    clears stale offline/failed-login app data (`default_phone_id`, `app_sessionless_gatekeepers`,
    `lsp_preload`) AFTER proxy & fingerprint are active so first launch matches a clean online install.
    """
    check_auth_cmd = [
        "docker",
        "exec",
        "-u",
        "0",
        container_name,
        "sh",
        "-c",
        f"test -s /data/data/{package_name}/app_light_prefs/{package_name}/authentication && echo AUTH_OK || echo NO_AUTH",
    ]
    try:
        res = subprocess.run(check_auth_cmd, capture_output=True, text=True, timeout=6)
        if "AUTH_OK" in (res.stdout or ""):
            return False
    except Exception:
        return False

    adb_target = get_adb_target(adb_port)
    try:
        clr = subprocess.run(
            ["adb", "-s", adb_target, "shell", f"pm clear {package_name}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if "Success" in (clr.stdout or ""):
            ensure_app_permissions(container_name, package_name=package_name)
            logger.info(f"Cleared unauthenticated '{package_name}' state on '{container_name}' after proxy setup.")
            return True
    except Exception as e:
        logger.debug(f"Could not clear unauthenticated FB state on {container_name}: {e}")
    return False


def ensure_app_permissions(container_name: str, package_name: str = FB_KATANA_PACKAGE) -> bool:
    """Ensures app sandbox directory ownership (CE + DE) and media storage permissions inside container."""
    script = f"""
    APP_UID=$(awk '$1=="{package_name}"{{print $2; exit}}' /data/system/packages.list 2>/dev/null)
    if [ -z "$APP_UID" ]; then
        UID_LINE=$(grep 'name="{package_name}"' /data/system/packages.xml 2>/dev/null)
        if [ -n "$UID_LINE" ]; then
            APP_UID=$(echo "$UID_LINE" | sed -n 's/.*userId="\\([0-9]*\\)".*/\\1/p')
        fi
    fi
    if [ -n "$APP_UID" ]; then
        mkdir -p /data/data/{package_name} /data/user_de/0/{package_name} 2>/dev/null
        chown -R $APP_UID:$APP_UID /data/data/{package_name} 2>/dev/null
        chmod 700 /data/data/{package_name} 2>/dev/null
        chown -R $APP_UID:$APP_UID /data/user_de/0/{package_name} 2>/dev/null
        chmod 700 /data/user_de/0/{package_name} 2>/dev/null
        if [ -d /data/misc/profiles/cur/0/{package_name} ]; then
            chown -R $APP_UID:$APP_UID /data/misc/profiles/cur/0/{package_name} 2>/dev/null
            chmod 700 /data/misc/profiles/cur/0/{package_name} 2>/dev/null
        fi
    fi
    mkdir -p /data/media/0/DCIM/Camera /data/media/0/Pictures /data/media/0/Download 2>/dev/null
    chown -R media_rw:media_rw /data/media/0 2>/dev/null
    chmod -R 777 /data/media/0 2>/dev/null
    chmod -R 777 /sdcard/DCIM 2>/dev/null
    chmod -R 777 /sdcard/Pictures 2>/dev/null
    chmod -R 777 /sdcard/Download 2>/dev/null
    pm grant {package_name} android.permission.READ_EXTERNAL_STORAGE 2>/dev/null
    pm grant {package_name} android.permission.WRITE_EXTERNAL_STORAGE 2>/dev/null
    pm grant {package_name} android.permission.ACCESS_MEDIA_LOCATION 2>/dev/null
    pm grant {package_name} android.permission.READ_MEDIA_IMAGES 2>/dev/null
    pm grant {package_name} android.permission.READ_MEDIA_VIDEO 2>/dev/null
    exit 0
    """
    try:
        res = subprocess.run(
            ["docker", "exec", "-u", "0", container_name, "sh", "-c", script],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if res.returncode == 0:
            logger.info(f"Verified app permissions for '{package_name}' in '{container_name}'.")
            return True
        logger.warning(f"ensure_app_permissions returned code {res.returncode}: {res.stderr.strip()}")
        return False
    except Exception as e:
        logger.warning(f"Failed to ensure permissions for '{package_name}' in '{container_name}': {e}")
        return False
