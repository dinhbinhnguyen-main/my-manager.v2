"""Unit tests for Redroid APK install and auto-provision logic."""

import unittest
from unittest.mock import MagicMock, patch
from pathlib import Path

from src.redroid.manager import RedroidManager, extract_apk_package_name
from src.core.models import Account, RedroidInstance
from src.db.database import init_db


class TestRedroidInstall(unittest.TestCase):
    def setUp(self):
        init_db()

    def test_extract_apk_package_name_facebook(self):
        pkg = extract_apk_package_name("data/apks/facebook.apk")
        self.assertEqual(pkg, "com.facebook.katana")

    def test_install_apk_status_auto_provisions_if_container_not_found(self):
        manager = RedroidManager()
        account = Account(uid="test_uid_9999", username="test_user", password="dummy_password")

        with patch("src.db.repository.RedroidRepository.get_by_identifier", return_value=None), \
             patch("src.db.repository.RedroidRepository.get_by_account_uid", return_value=None), \
             patch("src.db.repository.AccountRepository.get_by_uid", return_value=account), \
             patch.object(manager, "create_instance") as mock_create, \
             patch.object(manager, "stop_instance") as mock_stop, \
             patch("src.db.repository.AccountRepository.bind_container") as mock_bind:

            mock_inst = MagicMock()
            mock_inst.container_id = "cid12345"
            mock_inst.container_name = "redroid_test_uid_9999"
            mock_inst.adb_port = 5555
            mock_inst.device_profile_id = "prof1"
            mock_create.return_value = mock_inst

            status = manager.install_apk_status("test_uid_9999", "data/apks/facebook.apk", auto_start=True, use_proxy=False, stop_after=True)
            self.assertEqual(status, "created")
            mock_create.assert_called_once_with(
                account_uid="test_uid_9999",
                apk_path="data/apks/facebook.apk",
                use_proxy=False,
                max_concurrent=4,
                offline_only=True,
            )
            mock_bind.assert_called_once_with("test_uid_9999", "cid12345", "prof1")
            mock_stop.assert_called_once_with("redroid_test_uid_9999")

    def test_install_apk_status_skips_if_already_installed(self):
        manager = RedroidManager()
        existing_inst = RedroidInstance(
            container_id="cid_existing",
            container_name="redroid_test_uid",
            adb_port=5555,
            scrcpy_port=7555,
            status="running",
            account_uid="test_uid_8888",
        )

        with patch("src.db.repository.RedroidRepository.get_by_identifier", return_value=existing_inst), \
             patch.object(manager, "get_live_docker_status", return_value="running"), \
             patch("src.redroid.manager.ADBClient") as mock_adb_cls, \
             patch.object(manager, "stop_instance") as mock_stop, \
             patch.object(manager, "ensure_app_permissions") as mock_perm:

            mock_client = MagicMock()
            mock_client.wait_for_boot.return_value = True
            mock_client.is_app_installed.return_value = True  # Already installed!
            mock_adb_cls.return_value = mock_client

            status = manager.install_apk_status("test_uid_8888", "data/apks/facebook.apk", auto_start=True, stop_after=True)
            self.assertEqual(status, "skipped")
            mock_client.install_apk.assert_not_called()
            mock_perm.assert_called_once_with("redroid_test_uid", package_name="com.facebook.katana")
            mock_stop.assert_called_once_with("redroid_test_uid")

    def test_install_apk_status_installs_if_not_installed(self):
        manager = RedroidManager()
        existing_inst = RedroidInstance(
            container_id="cid_existing",
            container_name="redroid_test_uid",
            adb_port=5555,
            scrcpy_port=7555,
            status="running",
            account_uid="test_uid_7777",
        )

        with patch("src.db.repository.RedroidRepository.get_by_identifier", return_value=existing_inst), \
             patch.object(manager, "get_live_docker_status", return_value="running"), \
             patch("src.redroid.manager.ADBClient") as mock_adb_cls, \
             patch.object(manager, "stop_instance") as mock_stop, \
             patch.object(manager, "ensure_app_permissions") as mock_perm:

            mock_client = MagicMock()
            mock_client.wait_for_boot.return_value = True
            mock_client.is_app_installed.return_value = False  # Not yet installed!
            mock_client.install_apk.return_value = True
            mock_adb_cls.return_value = mock_client

            status = manager.install_apk_status("test_uid_7777", "data/apks/facebook.apk", auto_start=True, stop_after=True)
            self.assertEqual(status, "installed")
            mock_client.install_apk.assert_called_once_with("data/apks/facebook.apk")
            mock_perm.assert_called_once_with("redroid_test_uid", package_name="com.facebook.katana")
            mock_stop.assert_called_once_with("redroid_test_uid")

    def test_install_apk_batch_multithreaded(self):
        manager = RedroidManager()
        with patch.object(manager, "install_apk_status", return_value="installed") as mock_status:
            targets = ["uid1", "uid2", "uid3", "uid4"]
            res = manager.install_apk_batch(targets, "data/apks/facebook.apk", max_workers=4, use_proxy=False, stop_after=True)
            self.assertEqual(len(res), 4)
            for t in targets:
                self.assertEqual(res[t], "installed")
            self.assertEqual(mock_status.call_count, 4)

    def test_bundle_apk_extract_package_and_install_multiple_abi_filter(self):
        import json
        import tempfile
        import zipfile
        from pathlib import Path
        from src.automation.adb_client import ADBClient
        from src.redroid.apk_installer import extract_apk_package_name

        with tempfile.TemporaryDirectory() as td:
            bundle = Path(td) / "outlook.apkm"
            with zipfile.ZipFile(bundle, "w") as zf:
                zf.writestr("info.json", json.dumps({"pname": "com.microsoft.office.outlook"}))
                zf.writestr("base.apk", b"dummy-base")
                zf.writestr("split_config.arm64_v8a.apk", b"dummy-arm64")
                zf.writestr("split_config.armeabi_v7a.apk", b"dummy-armv7")
                zf.writestr("split_config.xxhdpi.apk", b"dummy-dpi")

            self.assertEqual(extract_apk_package_name(str(bundle)), "com.microsoft.office.outlook")

            client = ADBClient(port=6555)
            # Simulate macOS M2 64-only container: abilist = arm64-v8a only
            with patch.object(client, "_get_device_abilist", return_value=["arm64-v8a"]), \
                 patch("src.automation.adb_client.subprocess.run", return_value=MagicMock(stdout="Success\n", stderr="")) as mock_run:
                ok = client.install_apk(str(bundle))
                self.assertTrue(ok)
                cmd = mock_run.call_args[0][0]
                self.assertEqual(cmd[:5], ["adb", "-s", client.target, "install-multiple", "-r"])
                installed_names = [Path(arg).name for arg in cmd[6:]]
                self.assertIn("base.apk", installed_names)
                self.assertIn("split_config.arm64_v8a.apk", installed_names)
                self.assertIn("split_config.xxhdpi.apk", installed_names)
                self.assertNotIn("split_config.armeabi_v7a.apk", installed_names)


if __name__ == "__main__":
    unittest.main()
