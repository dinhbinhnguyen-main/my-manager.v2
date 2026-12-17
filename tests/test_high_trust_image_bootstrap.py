"""Unit tests for the high-trust Redroid 12 ARM64 image bootstrap & configuration."""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.core.constants import DEFAULT_REDROID_IMAGE, MAX_CONCURRENT_REDROID_CONTAINERS
from src.core.fingerprint import generate_device_profile
from src.redroid import device_tweaks
from src.redroid.manager import RedroidManager


def _make_manager() -> RedroidManager:
    mgr = RedroidManager.__new__(RedroidManager)
    mgr.image = "redroid/redroid:12.0.0_64only_trust"
    return mgr


def test_default_high_trust_constants():
    assert DEFAULT_REDROID_IMAGE == "redroid/redroid:12.0.0_64only_trust"
    assert MAX_CONCURRENT_REDROID_CONTAINERS >= 1


def test_build_docker_run_cmd_keybox_mount_and_qemu_props(tmp_path: Path):
    mgr = _make_manager()
    profile = generate_device_profile(android_version="12")

    missing_keybox = tmp_path / "missing_keybox.xml"
    with patch("src.redroid.manager.TRUST_KEYBOX_PATH", missing_keybox):
        cmd_no_kb = mgr._build_docker_run_cmd("redroid_fb_123", 6555, 8555, tmp_path, profile)
    assert "ro.kernel.qemu=0" in cmd_no_kb
    assert "ro.boot.qemu=0" in cmd_no_kb
    assert not any("/data/adb/tricky_store/keybox.xml:ro" in arg for arg in cmd_no_kb)

    real_keybox = tmp_path / "keybox.xml"
    real_keybox.write_text("<AndroidAttestation/>", encoding="utf-8")
    with patch("src.redroid.manager.TRUST_KEYBOX_PATH", real_keybox):
        cmd_with_kb = mgr._build_docker_run_cmd("redroid_fb_123", 6555, 8555, tmp_path, profile)
    assert f"{real_keybox}:/data/adb/tricky_store/keybox.xml:ro" in cmd_with_kb


def test_bootstrap_trust_stack_target_txt_pif_and_firewall_reapply(tmp_path: Path):
    mgr = _make_manager()
    mgr._apply_zero_second_firewall_or_fail = MagicMock()

    real_keybox = tmp_path / "keybox.xml"
    real_keybox.write_text("<AndroidAttestation/>", encoding="utf-8")

    captured_scripts = []

    def fake_run(cmd, *args, **kwargs):
        if cmd[:4] == ["docker", "exec", "-u", "0"]:
            sh = cmd[-1]
            captured_scripts.append(sh)
            if "NEEDS_BOOTSTRAP" in sh:
                return subprocess.CompletedProcess(cmd, 0, stdout="NEEDS_BOOTSTRAP\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    mock_adb = MagicMock()
    with (
        patch("src.redroid.manager.TRUST_KEYBOX_PATH", real_keybox),
        patch("src.redroid.manager.subprocess.run", side_effect=fake_run),
        patch("src.redroid.manager.ADBClient", return_value=mock_adb),
        patch("src.redroid.manager.time.sleep"),
    ):
        ok = mgr._bootstrap_trust_stack(
            container_name="redroid_fb_123",
            adb_port=6555,
            proxy_formatted_url="http://127.0.0.1:8081",
            offline_only=False,
        )

    assert ok is True
    bootstrap_sh = captured_scripts[1]
    for pkg in (
        "com.google.android.gms!",
        "com.android.vending!",
        "com.facebook.katana!",
        "com.facebook.lite!",
        "com.android.chrome!",
    ):
        assert pkg in bootstrap_sh
    assert "spoofProvider=0" in bootstrap_sh
    mgr._apply_zero_second_firewall_or_fail.assert_called_once_with(
        container_name="redroid_fb_123",
        proxy_formatted_url="http://127.0.0.1:8081",
        offline_only=False,
    )
    mock_adb.wait_for_boot.assert_called_once_with(timeout_sec=45)


def test_apply_post_boot_fingerprint_keeps_pif_separate():
    profile = generate_device_profile(android_version="12")
    cmds = []

    def fake_run(cmd, *args, **kwargs):
        cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with (
        patch("src.redroid.device_tweaks.time.sleep"),
        patch("src.redroid.device_tweaks.subprocess.run", side_effect=fake_run),
    ):
        device_tweaks.apply_post_boot_fingerprint(6555, profile)

    shell_cmd = cmds[-1][-1]
    assert "setprop gsm.sim.state 'READY'" in shell_cmd
    assert "dumpsys battery set ac 0" in shell_cmd
    assert "dumpsys battery set status 3" in shell_cmd
    assert "dumpsys battery set temp " in shell_cmd
    assert "custom.pif" not in shell_cmd
