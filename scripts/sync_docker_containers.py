"""Synchronize and reconstruct manager.db records from existing Redroid Docker containers."""

import json
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.db.database import get_db_cursor, init_db


def sync_all() -> None:
    """Reconstructs device_profiles, redroid_instances, and accounts from Docker containers."""
    init_db(force=True)

    res = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True)
    container_names = [line.strip() for line in res.stdout.splitlines() if line.startswith("redroid_fb_")]
    print(f"Found {len(container_names)} Redroid containers in Docker.")

    inspected = []
    for i in range(0, len(container_names), 50):
        batch = container_names[i : i + 50]
        res_insp = subprocess.run(["docker", "inspect"] + batch, capture_output=True, text=True)
        if res_insp.returncode == 0:
            try:
                inspected.extend(json.loads(res_insp.stdout))
            except Exception as e:
                print(f"Batch parse error: {e}")

    with get_db_cursor() as cur:
        for c in inspected:
            c_id = c["Id"]
            c_name = c["Name"].lstrip("/")
            acc_uid = c_name.replace("redroid_fb_", "")
            status = "running" if c.get("State", {}).get("Running") else "stopped"

            port_bindings = c.get("HostConfig", {}).get("PortBindings", {})
            adb_port = 5555
            scrcpy_port = 8000
            if port_bindings.get("5555/tcp"):
                try:
                    adb_port = int(port_bindings["5555/tcp"][0].get("HostPort", 5555))
                except Exception:
                    pass
            if port_bindings.get("8000/tcp"):
                try:
                    scrcpy_port = int(port_bindings["8000/tcp"][0].get("HostPort", 8000))
                except Exception:
                    pass

            props = {}
            for arg in c.get("Config", {}).get("Cmd", []) or c.get("Args", []):
                if "=" in arg:
                    k, v = arg.split("=", 1)
                    props[k] = v

            dp_id = f"dp_{acc_uid}"
            brand = props.get("ro.product.brand", "google")
            manufacturer = props.get("ro.product.manufacturer", "Google")
            model = props.get("ro.product.model", "Pixel 7a")
            product = props.get("ro.product.name", "lynx")
            device = props.get("ro.product.device", "lynx")
            fingerprint = props.get("ro.build.fingerprint", "")
            serial = props.get("ro.serialno", "")
            width = int(props.get("androidboot.redroid_width", 720))
            height = int(props.get("androidboot.redroid_height", 1280))
            dpi = int(props.get("androidboot.redroid_dpi", 320))

            cur.execute(
                """
                INSERT INTO device_profiles (id, brand, manufacturer, model, product, device, board, hardware, fingerprint, android_id, imei, mac_address, serial, width, height, dpi, locale, timezone)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'vi-VN', 'Asia/Ho_Chi_Minh')
                ON CONFLICT(id) DO UPDATE SET
                    brand=excluded.brand, manufacturer=excluded.manufacturer, model=excluded.model,
                    fingerprint=excluded.fingerprint, serial=excluded.serial;
                """,
                (dp_id, brand, manufacturer, model, product, device, product, brand, fingerprint, serial, serial, "", serial, width, height, dpi),
            )
            cur.execute(
                """
                INSERT INTO redroid_instances (container_id, container_name, adb_port, scrcpy_port, status, account_uid, device_profile_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(container_id) DO UPDATE SET
                    container_name=excluded.container_name, adb_port=excluded.adb_port, scrcpy_port=excluded.scrcpy_port,
                    status=excluded.status, account_uid=excluded.account_uid, device_profile_id=excluded.device_profile_id;
                """,
                (c_id, c_name, adb_port, scrcpy_port, status, acc_uid, dp_id),
            )
            cur.execute(
                """
                INSERT INTO accounts (uid, username, password, status, container_id, device_profile_id)
                VALUES (?, ?, 'DefaultPassword123', 'idle', ?, ?)
                ON CONFLICT(uid) DO UPDATE SET container_id=excluded.container_id, device_profile_id=excluded.device_profile_id;
                """,
                (acc_uid, acc_uid, c_id, dp_id),
            )

    print("Docker container synchronization completed successfully.")


if __name__ == "__main__":
    sync_all()
