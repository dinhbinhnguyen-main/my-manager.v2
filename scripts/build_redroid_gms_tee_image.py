#!/usr/bin/env python3
"""Build custom Redroid 12 ARM64 Docker image with:
1. Hardware-backed TEE Keymaster 3.0 emulation (`KM_SECURITY_LEVEL_TRUSTED_ENVIRONMENT`
   + `HARDWARE_KEYMASTER_3` in `/vendor/lib64/libkeymaster3device.so`).
2. Lightweight microG (`GmsCore` v0.3.18.252432 + `FakeStore` v0.2.1 `com.android.vending`)
   with privileged permission allowlists (avoids MindTheGapps 1MB binder_linux overflow).
"""

import platform
import subprocess
import sys

BASE_IMAGE = "redroid/redroid:12.0.0_64only-latest"
TARGET_IMAGE = "redroid/redroid:12.0.0_64only_microg_tee"

MICROG_GMS_URL = "https://github.com/microg/GmsCore/releases/download/v0.3.18.252432/com.google.android.gms-252432036.apk"
FAKESTORE_URL = "https://github.com/microg/FakeStore/releases/download/v0.2.1/com.android.vending-83700037.apk"

PRIVAPP_XML = """<?xml version="1.0" encoding="utf-8"?>
<permissions>
    <privapp-permissions package="com.google.android.gms">
        <permission name="android.permission.ACCESS_BACKGROUND_LOCATION" />
        <permission name="android.permission.ACCESS_COARSE_LOCATION" />
        <permission name="android.permission.ACCESS_FINE_LOCATION" />
        <permission name="android.permission.BATTERY_STATS" />
        <permission name="android.permission.CHANGE_DEVICE_IDLE_TEMP_WHITELIST" />
        <permission name="android.permission.CHANGE_NETWORK_STATE" />
        <permission name="android.permission.FAKE_PACKAGE_SIGNATURE" />
        <permission name="android.permission.GET_APP_OPS_STATS" />
        <permission name="android.permission.INTERACT_ACROSS_USERS" />
        <permission name="android.permission.LOCATION_HARDWARE" />
        <permission name="android.permission.MANAGE_USERS" />
        <permission name="android.permission.MODIFY_PHONE_STATE" />
        <permission name="android.permission.NETWORK_SCAN" />
        <permission name="android.permission.READ_PRIVILEGED_PHONE_STATE" />
        <permission name="android.permission.START_ACTIVITIES_FROM_BACKGROUND" />
        <permission name="android.permission.UPDATE_APP_OPS_STATS" />
        <permission name="android.permission.WRITE_SECURE_SETTINGS" />
    </privapp-permissions>
    <privapp-permissions package="com.android.vending">
        <permission name="android.permission.FAKE_PACKAGE_SIGNATURE" />
        <permission name="android.permission.INSTALL_PACKAGES" />
        <permission name="android.permission.DELETE_PACKAGES" />
    </privapp-permissions>
</permissions>
"""

BUILD_SCRIPT = f"""
set -euo pipefail
WORKDIR=/tmp/redroid-gms-tee
mkdir -p "$WORKDIR/tee_patch/vendor/lib64"
cd "$WORKDIR"

# 1. Extract stock libkeymaster3device.so from base image and patch to TRUSTED_ENVIRONMENT + KM3
CID=$(docker create {BASE_IMAGE})
trap 'docker rm -f "$CID" >/dev/null 2>&1 || true' EXIT
docker cp "$CID:/vendor/lib64/libkeymaster3device.so" "$WORKDIR/libkeymaster3device.so.orig"
docker rm -f "$CID" >/dev/null 2>&1 || true
trap - EXIT

python3 - << 'PYEOF'
import pathlib

src = pathlib.Path("/tmp/redroid-gms-tee/libkeymaster3device.so.orig")
data = bytearray(src.read_bytes())
patches = [
    (0x1AAA0, bytes.fromhex("e2031f2a"), bytes.fromhex("22008052"), "C2 mov w2, #1 (TRUSTED_ENVIRONMENT)"),
    (0x1AB6C, bytes.fromhex("e2031f2a"), bytes.fromhex("22008052"), "C1 mov w2, #1 (TRUSTED_ENVIRONMENT)"),
    (0x1ACF8, bytes.fromhex("091040b9"), bytes.fromhex("69008052"), "getHardwareFeatures mov w9, #3"),
]
for off, expected, repl, desc in patches:
    actual = bytes(data[off:off+4])
    if actual != expected:
        raise RuntimeError(f"Unexpected bytes at 0x{{off:x}} ({{desc}}): got {{actual.hex()}}, expected {{expected.hex()}}")
    data[off:off+4] = repl
    print(f"Patched 0x{{off:x}}: {{desc}}")

dst = pathlib.Path("/tmp/redroid-gms-tee/tee_patch/vendor/lib64/libkeymaster3device.so")
dst.write_bytes(bytes(data))
dst.chmod(0o644)
PYEOF

# 2. Download lightweight microG GmsCore + FakeStore
if [ ! -s microg_gmscore.apk ]; then
    echo "Downloading microG GmsCore..."
    curl -fL --retry 3 -o microg_gmscore.apk "{MICROG_GMS_URL}"
fi
if [ ! -s microg_fakestore.apk ]; then
    echo "Downloading microG FakeStore..."
    curl -fL --retry 3 -o microg_fakestore.apk "{FAKESTORE_URL}"
fi

rm -rf overlay
mkdir -p overlay/system/priv-app/GmsCore overlay/system/priv-app/Phonesky overlay/system/etc/permissions overlay/vendor/lib64
cp microg_gmscore.apk overlay/system/priv-app/GmsCore/GmsCore.apk
cp microg_fakestore.apk overlay/system/priv-app/Phonesky/Phonesky.apk
cp tee_patch/vendor/lib64/libkeymaster3device.so overlay/vendor/lib64/libkeymaster3device.so

cat << 'XMLEOF' > overlay/system/etc/permissions/privapp-permissions-microg.xml
{PRIVAPP_XML}
XMLEOF

chmod -R a+rX overlay

cat << 'EOF' > Dockerfile
FROM {BASE_IMAGE}
COPY overlay/ /
EOF

docker build -t {TARGET_IMAGE} .
docker images {TARGET_IMAGE}
"""


def main() -> int:
    if platform.system() == "Darwin":
        cmd = ["limactl", "shell", "redroid", "sudo", "bash", "-c", BUILD_SCRIPT]
    else:
        cmd = ["bash", "-c", BUILD_SCRIPT]
    res = subprocess.run(cmd)
    return res.returncode


if __name__ == "__main__":
    sys.exit(main())
