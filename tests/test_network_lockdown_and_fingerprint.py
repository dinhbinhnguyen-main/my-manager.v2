"""Unit tests for zero-second network leak lockdown and Treble device fingerprint sync."""

from unittest.mock import MagicMock, patch
import pytest

from src.core.device_templates import extract_android_version
from src.core.fingerprint import (
    DeviceProfile,
    detect_redroid_android_version,
    generate_device_profile,
    is_valid_hardware_mac,
    is_valid_imei_15,
    normalize_persisted_profile,
)
from src.redroid.manager import RedroidManager
from src.redroid.proxy_configurator import ContainerProxyConfigurator


def test_detect_redroid_android_version():
    assert detect_redroid_android_version("remote-android/redroid:11.0.0-latest") == 11
    assert detect_redroid_android_version("redroid/redroid:12.0.0_64only-latest") == 12
    assert detect_redroid_android_version("redroid/redroid:13.0.0-latest") == 13


def test_generate_device_profile_matches_target_os_and_valid_ids():
    dp = generate_device_profile(android_version=11)
    assert extract_android_version(dp.fingerprint) == 11
    assert is_valid_imei_15(dp.imei)
    assert is_valid_hardware_mac(dp.mac_address)
    assert dp.hardware != "redroid"

    props = dp.to_build_prop_dict()
    assert props["ro.build.type"] == "user"
    assert props["ro.build.tags"] == "release-keys"
    assert props["ro.board.platform"] == dp.board
    for part in ("system", "vendor", "odm", "product", "system_ext"):
        assert props[f"ro.product.{part}.model"] == dp.model
        assert props[f"ro.{part}.build.fingerprint"] == dp.fingerprint
        assert props[f"ro.{part}.build.tags"] == "release-keys"
        assert props[f"ro.{part}.build.type"] == "user"
    assert props["ro.bootimage.build.fingerprint"] == dp.fingerprint
    for v in props.values():
        assert "redroid" not in str(v).lower()
        assert "test-keys" not in str(v).lower()
        assert "userdebug" not in str(v).lower()


def test_normalize_persisted_profile_preserves_resolution_and_identity():
    legacy = DeviceProfile(
        id="prof-1",
        brand="samsung",
        manufacturer="samsung",
        model="SM-S918B",
        product="dm3qxxx",
        device="dm3q",
        board="kalama",
        hardware="qcom",
        fingerprint="samsung/dm3qxxx/dm3q:13/TP1A.220624.014/S918BXXU1AWBD:user/release-keys",
        android_id="deadbeef12345678",
        imei="3520990406641",  # 13 digits legacy bug
        mac_address="00:16:3e:ce:4b:da",  # Xen virtual OUI
        serial="ABCDEF123456",
        width=1080,
        height=1920,
        dpi=420,
    )
    norm, changed = normalize_persisted_profile(legacy, target_android_ver=11)
    assert changed is True
    assert extract_android_version(norm.fingerprint) == 11
    assert norm.brand.lower() == "samsung"
    assert is_valid_imei_15(norm.imei)
    assert is_valid_hardware_mac(norm.mac_address)
    # Must preserve session continuity fields & screen resolution
    assert norm.android_id == "deadbeef12345678"
    assert norm.serial == "ABCDEF123456"
    assert norm.width == 1080
    assert norm.height == 1920
    assert norm.dpi == 420


def test_execution_service_requires_proxy_for_all_actions():
    from src.automation.execution_service import run_account_action

    with patch("src.automation.execution_service.AccountRepository.get_by_uid", return_value=None), \
         patch("src.automation.execution_service.acquire_proxy_with_cancel", return_value=(None, False, "No available proxy")):
        for act in ("single_listing", "scroll_feed", "login"):
            res = run_account_action("61592179602165", act)
            assert res["success"] is False
            assert "proxy" in (res.get("error") or "").lower()


def test_apply_zero_second_firewall_rejects_missing_proxy_unless_offline():
    assert ContainerProxyConfigurator.apply_zero_second_firewall("redroid_fb_test", None, None, offline_only=False) is False

    with patch("src.redroid.proxy_configurator.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        ok = ContainerProxyConfigurator.apply_zero_second_firewall(
            "redroid_fb_test", proxy_host="160.250.166.14", proxy_port=10865, offline_only=False
        )
        assert ok is True
        cmd = mock_run.call_args[0][0]
        script = cmd[-1]
        assert "MM_PROXY_GUARD" in script
        assert "160.250.166.14" in script
        assert "10865" in script
        assert "ip6tables" in script

        ok_off = ContainerProxyConfigurator.apply_zero_second_firewall(
            "redroid_fb_test", offline_only=True
        )
        assert ok_off is True
        script_off = mock_run.call_args[0][0][-1]
        assert "160.250.166.14" not in script_off
        assert "MM_PROXY_GUARD" in script_off


def test_verify_container_network_isolation_blocks_direct_leak():
    with patch.object(ContainerProxyConfigurator, "verify_container_public_ip", return_value=(True, "118.70.68.17")), \
         patch.object(ContainerProxyConfigurator, "get_host_public_ip", return_value="1.2.3.4"), \
         patch("src.redroid.proxy_configurator.subprocess.run") as mock_run:
        # Simulate direct TCP leak returning host IP
        mock_run.return_value = MagicMock(returncode=0, stdout="HTTP/1.1 200 OK\r\n\r\n1.2.3.4", stderr="")
        ok, detail = ContainerProxyConfigurator.verify_container_network_isolation("127.0.0.1:5555")
        assert ok is False
        assert "Direct TCP leak" in detail

        # Simulate direct TCP blocked by MM_PROXY_GUARD (empty output)
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        ok2, detail2 = ContainerProxyConfigurator.verify_container_network_isolation("127.0.0.1:5555")
        assert ok2 is True
        assert detail2 == "118.70.68.17"


def test_build_docker_run_cmd_includes_mac_and_hardware():
    mgr = RedroidManager(image="remote-android/redroid:11.0.0-latest")
    dp = generate_device_profile(android_version=11)
    cmd = mgr._build_docker_run_cmd(
        container_name="redroid_fb_123",
        adb_port=5555,
        scrcpy_port=7555,
        storage_dir=mgr.get_container_storage_dir("123"),
        device_profile=dp,
    )
    assert "--mac-address" in cmd
    idx = cmd.index("--mac-address")
    assert cmd[idx + 1] == dp.mac_address
    assert f"androidboot.serialno={dp.serial}" in cmd
    assert "ro.build.tags=release-keys" in cmd
    assert "ro.build.type=user" in cmd


def test_usb4g_proxy_api_detection_normalization_and_post_rotation():
    from src.proxy.service import ProxyService

    # Fixes missing slash typo and detects USB4G rotation URL
    norm = ProxyService.normalize_rotation_url("http:/192.168.1.12:5000/rotate/8081")
    assert norm == "http://192.168.1.12:5000/rotate/8081"
    assert ProxyService.is_usb4g_rotation_url("http:/192.168.1.12:5000/rotate/8081") is True
    assert ProxyService.is_rotation_api_url("http://192.168.1.12:5000/rotate/8081") is True

    # POST /rotate/8081 with x-api-key from SettingRepository
    fake_resp = MagicMock(status_code=200, content=b'{"status": "ok", "ip": "171.225.10.2"}')
    fake_resp.json.return_value = {"status": "ok", "ip": "171.225.10.2"}
    with patch("src.db.repository.SettingRepository.get", return_value="secret-4g-key"), \
         patch("src.proxy.service.requests.post", return_value=fake_resp) as mock_post:
        ok, parsed, msg, code = ProxyService.rotate_proxy_api("http:/192.168.1.12:5000/rotate/8081")
        assert ok is True
        assert code == 100
        assert parsed is not None
        assert parsed["host"] == "192.168.1.12"
        assert parsed["port"] == 8081
        assert parsed["formatted_url"] == "http://192.168.1.12:8081"
        assert mock_post.call_args[0][0] == "http://192.168.1.12:5000/rotate/8081"
        assert mock_post.call_args[1]["headers"] == {"X-API-Key": "secret-4g-key"}

    # Query ?x-api-key=... overrides setting and strips auth param from POST URL
    with patch("src.db.repository.SettingRepository.get", return_value=""), \
         patch("src.proxy.service.requests.post", return_value=fake_resp) as mock_post:
        ok, parsed, msg, code = ProxyService.rotate_proxy_api("http://192.168.1.12:5000/rotate/8082?x-api-key=qkey&force=true")
        assert ok is True
        assert parsed["formatted_url"] == "http://192.168.1.12:8082"
        assert mock_post.call_args[0][0] == "http://192.168.1.12:5000/rotate/8082?force=true"
        assert mock_post.call_args[1]["headers"] == {"X-API-Key": "qkey"}

    # 401/403 returns clear auth error
    unauth_resp = MagicMock(status_code=403, content=b'{"detail":"Invalid API Key"}', reason="Forbidden")
    unauth_resp.json.return_value = {"detail": "Invalid API Key"}
    with patch("src.db.repository.SettingRepository.get", return_value=""), \
         patch("src.proxy.service.requests.post", return_value=unauth_resp):
        ok, parsed, msg, code = ProxyService.rotate_proxy_api("http://192.168.1.12:5000/rotate/8081")
        assert ok is False
        assert code == 403
        assert "usb4g_proxy_api_key" in msg


def test_container_needs_recreate_detects_legacy_cmd_and_handles_empty_stopped_mac():
    import json

    mgr = RedroidManager(image="remote-android/redroid:11.0.0-latest")
    dp = generate_device_profile(android_version=11)

    legacy_cmd = json.dumps(["ro.product.model=SM-S908B", "ro.build.fingerprint=samsung/b0qxxx/b0q:12/SP1A/1:user/release-keys"])
    with patch("src.redroid.manager.subprocess.run", return_value=MagicMock(returncode=0, stdout=f"{legacy_cmd}||\n", stderr="")):
        assert mgr._container_needs_recreate("redroid_fb_old", dp) is True

    synced_cmd = json.dumps([f"{k}={v}" for k, v in dp.to_build_prop_dict().items()] + [f"androidboot.serialno={dp.serial}"])
    # Stopped container has empty NetworkSettings MAC -> should NOT trigger infinite recreate
    with patch("src.redroid.manager.subprocess.run", return_value=MagicMock(returncode=0, stdout=f"{synced_cmd}||\n", stderr="")):
        assert mgr._container_needs_recreate("redroid_fb_new", dp) is False


def test_stop_instance_and_clear_proxy_never_write_colon_zero():
    mgr = RedroidManager()
    executed_cmds = []

    def fake_run(cmd, **kwargs):
        executed_cmds.append(" ".join(str(c) for c in cmd))
        return MagicMock(returncode=0, stdout="running\n", stderr="")

    with patch("src.redroid.manager.subprocess.run", side_effect=fake_run), \
         patch("src.redroid.manager.RedroidRepository.update_status"), \
         patch("src.redroid.manager.ProxyService.release_proxy"):
        mgr.stop_instance("61593617848358")

    with patch("src.redroid.proxy_configurator.subprocess.run", side_effect=fake_run):
        ContainerProxyConfigurator("127.0.0.1:6586").clear_proxy()

    joined = "\n".join(executed_cmds)
    assert ":0" not in joined
    assert "settings delete global http_proxy" in joined



