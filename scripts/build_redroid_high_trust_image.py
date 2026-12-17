#!/usr/bin/env python3
"""Build custom Redroid 12 ARM64 high-trust Docker image (`redroid/redroid:12.0.0_64only_trust`).

Layers included:
1. Base: `redroid/redroid:12.0.0_64only-latest` (AOSP 12 ARM64)
2. Root: Magisk (bootless ramdisk/init overlay via `ayasa520/redroid-script`)
3. GMS: Lean `NikGapps Core` (`ExtraFiles`, `GoogleServicesFramework`, `GooglePlayStore`, `GmsCore`)
   installed under `/system/product` (avoids MindTheGapps 1MB binder_linux overflow).
4. Staged Trust Modules under `/system/etc/redroid_trust_modules/`:
   - `ReZygisk-v1.0.0-release.zip`
   - `Nohello-v0.0.7-53-4d53ecf-release.zip`
   - `PlayIntegrityFork-v19.zip`
   - `Tricky-Store-v1.4.1-245-72b2e84-release.zip`
   - `Vector-v2.2-3080-Release.zip` (LSPosed/Vector)
   - `sensor-disabler-v3.0.2.apk`
5. Lightweight battery/temperature simulation helper `/system/bin/mm_battery_sim.sh`.
"""

from __future__ import annotations

import platform
import shlex
import subprocess
import sys
from pathlib import Path

BASE_IMAGE = "redroid/redroid:12.0.0_64only-latest"
TARGET_IMAGE = "redroid/redroid:12.0.0_64only_trust"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS_DIR = PROJECT_ROOT / "data" / "trust" / "artifacts"

NIKGAPPS_ZIP = "NikGapps-core-arm64-12-20241231-signed.zip"
MINDTHEGAPPS_ZIP = "MindTheGapps-12.1.0-arm64-20240619.zip"
MAGISK_APK = "Magisk-v31.1.apk"
NIKGAPPS_CORE_ZIPS = (
    "AppSet/Core/ExtraFiles.zip",
    "AppSet/Core/GoogleServicesFramework.zip",
    "AppSet/Core/GooglePlayStore.zip",
    "AppSet/Core/GmsCore.zip",
)

TRUST_MODULES = (
    "ReZygisk-v1.0.0-release.zip",
    "Nohello-v0.0.7-53-4d53ecf-release.zip",
    "PlayIntegrityFork-v19.zip",
    "Tricky-Store-v1.4.1-245-72b2e84-release.zip",
    "Vector-v2.2-3080-Release.zip",
    "sensor-disabler-v3.0.2.apk",
)

BATTERY_SIM_SH = """#!/system/bin/sh
# Lightweight battery & thermal simulation for Redroid (avoids 0% / AC-only flags)
LEVEL="${1:-67}"
TEMP="${2:-325}"
dumpsys battery set ac 0
dumpsys battery set usb 0
dumpsys battery set status 3
dumpsys battery set level "$LEVEL"
dumpsys battery set temp "$TEMP"
dumpsys battery set present 1
"""


def _verify_local_artifacts() -> None:
    missing = []
    for fname in (MAGISK_APK, NIKGAPPS_ZIP, MINDTHEGAPPS_ZIP, *TRUST_MODULES):
        p = ARTIFACTS_DIR / fname
        if not p.is_file() or p.stat().st_size == 0:
            missing.append(fname)
    if missing:
        raise FileNotFoundError(
            f"Missing required Phase 1 artifacts in {ARTIFACTS_DIR}: {', '.join(missing)}"
        )


def _build_shell_script() -> str:
    art_quoted = shlex.quote(str(ARTIFACTS_DIR))
    art_py = repr(str(ARTIFACTS_DIR))
    magisk_py = repr(MAGISK_APK)
    nik_py = repr(NIKGAPPS_ZIP)
    mtg_py = repr(MINDTHEGAPPS_ZIP)
    core_zips_py = repr(NIKGAPPS_CORE_ZIPS)
    modules_list = " ".join(shlex.quote(m) for m in TRUST_MODULES)

    return f"""
set -euo pipefail
ARTIFACTS_DIR={art_quoted}
WORKDIR=/tmp/redroid-high-trust-build
rm -rf "$WORKDIR"
mkdir -p "$WORKDIR/overlay/system/product" "$WORKDIR/overlay/system/etc/redroid_trust_modules" "$WORKDIR/overlay/system/bin"
cd "$WORKDIR"

echo "[1/4] Preparing Magisk v31.1 overlay..."
python3 - << 'PYEOF'
import gzip
import pathlib
import re
import zipfile

magisk_apk = pathlib.Path({art_py}) / {magisk_py}
work_magisk = pathlib.Path("/tmp/redroid-high-trust-build/magisk")
magisk_dir = work_magisk / "system" / "etc" / "init" / "magisk"
magisk_dir.mkdir(parents=True, exist_ok=True)
(work_magisk / "sbin").mkdir(parents=True, exist_ok=True)

with zipfile.ZipFile(magisk_apk, "r") as zf:
    for info in zf.infolist():
        if info.is_dir():
            continue
        if info.filename.startswith("lib/arm64-v8a/") and info.filename.endswith(".so"):
            m = re.search(r"lib(.*)\\.so$", pathlib.Path(info.filename).name)
            if m:
                out = magisk_dir / m.group(1)
                out.write_bytes(zf.read(info.filename))
                out.chmod(0o755)
        elif info.filename.startswith("assets/") and info.filename.endswith(".sh"):
            out = magisk_dir / pathlib.Path(info.filename).name
            out.write_bytes(zf.read(info.filename))
            out.chmod(0o644)

(magisk_dir / "magisk.apk").write_bytes(magisk_apk.read_bytes())
(magisk_dir / "magisk.apk").chmod(0o644)

original_bootanim = '''
service bootanim /system/bin/bootanimation
    class core animation
    user graphics
    group graphics audio
    disabled
    oneshot
    ioprio rt 0
    task_profiles MaxPerformance
    
'''
bootanim_component = '''
on post-fs-data
    start logd
    exec u:r:su:s0 root root -- /system/etc/init/magisk/magiskpolicy --live --magisk
    exec u:r:magisk:s0 root root -- /system/etc/init/magisk/magiskpolicy --live --magisk
    exec u:r:update_engine:s0 root root -- /system/etc/init/magisk/magiskpolicy --live --magisk
    exec u:r:su:s0 root root -- /system/etc/init/magisk/magisk --auto-selinux --setup-sbin /system/etc/init/magisk /sbin
    mkdir /data/adb 0700 root root
    mkdir /data/adb/magisk 0755 root root
    exec -- /system/bin/sh -c "cd /system/etc/init/magisk && cp -p busybox magisk magiskboot magiskinit magiskpolicy *.sh /data/adb/magisk/"
    exec u:r:su:s0 root root -- /sbin/magisk --auto-selinux --post-fs-data
on nonencrypted
    exec u:r:su:s0 root root -- /sbin/magisk --auto-selinux --service
on property:vold.decrypt=trigger_restart_framework
    exec u:r:su:s0 root root -- /sbin/magisk --auto-selinux --service
on property:sys.boot_completed=1
    exec u:r:su:s0 root root -- /sbin/magisk --auto-selinux --boot-complete
    exec -- /system/bin/sh -c "if ! pm path --user 0 com.topjohnwu.magisk >/dev/null; then pm install /system/etc/init/magisk/magisk.apk; fi"
   
on property:init.svc.zygote=restarting
    exec u:r:su:s0 root root -- /sbin/magisk --auto-selinux --zygote-restart
   
on property:init.svc.zygote=stopped
    exec u:r:su:s0 root root -- /sbin/magisk --auto-selinux --zygote-restart
'''

bootanim_rc = work_magisk / "system" / "etc" / "init" / "bootanim.rc"
(work_magisk / "system" / "etc" / "init" / "bootanim.rc.gz").write_bytes(
    gzip.compress(original_bootanim.encode("utf-8"))
)
bootanim_rc.write_text(original_bootanim + bootanim_component, encoding="utf-8")
bootanim_rc.chmod(0o644)
print("Prepared Magisk v31.1 overlay.")
PYEOF

echo "[2/4] Extracting lean NikGapps Core into /system/product..."
python3 - << 'PYEOF'
import io
import pathlib
import zipfile

nik_path = pathlib.Path({art_py}) / {nik_py}
mtg_path = pathlib.Path({art_py}) / {mtg_py}
product_root = pathlib.Path("/tmp/redroid-high-trust-build/overlay/system/product")
core_zips = {core_zips_py}

extracted = 0
with zipfile.ZipFile(nik_path, "r") as outer:
    for inner_name in core_zips:
        with zipfile.ZipFile(io.BytesIO(outer.read(inner_name)), "r") as inner:
            for member in inner.infolist():
                if member.is_dir() or not member.filename.startswith("___"):
                    continue
                rel_path = member.filename.lstrip("_").replace("___", "/")
                target = product_root / rel_path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(inner.read(member.filename))
                extracted += 1

with zipfile.ZipFile(mtg_path, "r") as mtg:
    phonesky_bytes = mtg.read("system/product/priv-app/Phonesky/Phonesky.apk")
    phonesky_dst = product_root / "priv-app" / "Phonesky" / "Phonesky.apk"
    phonesky_dst.parent.mkdir(parents=True, exist_ok=True)
    phonesky_dst.write_bytes(phonesky_bytes)

print(f"Extracted {{extracted}} NikGapps Core files + arm64 Phonesky.apk into /system/product")
PYEOF

echo "[3/4] Staging trust modules and mm_battery_sim.sh..."
for fname in {modules_list}; do
    cp "$ARTIFACTS_DIR/$fname" "$WORKDIR/overlay/system/etc/redroid_trust_modules/$fname"
done

cat << 'BATEOF' > "$WORKDIR/overlay/system/bin/mm_battery_sim.sh"
{BATTERY_SIM_SH.strip()}
BATEOF

chmod -R a+rX "$WORKDIR/magisk" "$WORKDIR/overlay"
chmod 0755 "$WORKDIR/overlay/system/bin/mm_battery_sim.sh"
find "$WORKDIR/magisk/system/etc/init/magisk" -maxdepth 1 -type f ! -name "*.apk" ! -name "*.sh" -exec chmod 0755 {{}} + 2>/dev/null || true

echo "[4/4] Building Docker image {TARGET_IMAGE}..."
cat << 'DFEOF' > "$WORKDIR/Dockerfile"
FROM {BASE_IMAGE}
COPY magisk/ /
COPY overlay/ /
DFEOF

docker build -t {TARGET_IMAGE} "$WORKDIR"
docker images {TARGET_IMAGE}
"""


def main() -> int:
    _verify_local_artifacts()
    script = _build_shell_script()
    if platform.system() == "Darwin":
        cmd = ["limactl", "shell", "redroid", "sudo", "bash", "-c", script]
    else:
        cmd = ["bash", "-c", script]
    res = subprocess.run(cmd)
    return res.returncode


if __name__ == "__main__":
    sys.exit(main())
