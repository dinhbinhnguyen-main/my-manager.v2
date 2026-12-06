"""Automated tests for UPGRADE_SPEC Phase 1, Phase 2, Phase 3 & Phase 4."""

import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image
from typer.testing import CliRunner

from src.ai.gemini_service import (
    DEFAULT_FALLBACK_MODEL,
    DEFAULT_PRIMARY_MODEL,
    DEFAULT_VISION_MODEL,
    GeminiService,
    normalize_model_name,
)
from src.ai.prompt_helper import AIPromptHelper
from src.automation.daily_rotation import get_daily_rotation_plan, partition_accounts_by_weekday
from src.automation.facebook.actions.single_listing import FBSingleListingAction
from src.automation.session_runner import ensure_container_running
from src.cli import setting_cmd
from src.core.fingerprint import BRAND_MAC_OUIS, VN_CARRIERS, generate_device_profile
from src.core.models import Account, AccountStatus, AutomationJob, Proxy, ProxyStatus, RedroidInstance
from src.db import database
from src.db.repository import (
    AccountRepository,
    AutomationJobRepository,
    DeviceProfileRepository,
    PostHistoryRepository,
    ProxyRepository,
    RedroidRepository,
    SettingRepository,
    recover_orphan_resources,
)
from src.products.crm_service import CRMProductService
from src.products.watermark import apply_watermark_to_image
from src.redroid.proxy_configurator import ContainerProxyConfigurator


class _IsolatedDBMixin:
    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._orig_db_path = database.DB_PATH
        database.DB_PATH = Path(self._tmp_dir.name) / "test_manager.db"
        database.init_db(force=True)
        with GeminiService._models_cache_lock:
            GeminiService._models_cache = {"ts": 0.0, "api_key_tail": "", "items": []}
        with GeminiService._health_lock:
            GeminiService._unhealthy_until.clear()

    def tearDown(self):
        database.DB_PATH = self._orig_db_path
        database._db_initialized = False
        self._tmp_dir.cleanup()


class TestPhase1AIEngine(_IsolatedDBMixin, unittest.TestCase):
    def test_default_ai_and_contact_settings_seeded(self):
        self.assertEqual(SettingRepository.get("gemini_model"), DEFAULT_PRIMARY_MODEL)
        self.assertEqual(SettingRepository.get("gemini_vision_model"), DEFAULT_VISION_MODEL)
        self.assertEqual(SettingRepository.get("gemini_fallback_model"), DEFAULT_FALLBACK_MODEL)
        self.assertEqual(SettingRepository.get("contact_phone"), "0375155525")
        self.assertEqual(SettingRepository.get("contact_telegram"), "@dinhbinhnguyen")

    def test_normalize_model_name(self):
        self.assertEqual(normalize_model_name("models/gemini-4-hydrogen"), "gemini-4-hydrogen")
        self.assertEqual(normalize_model_name("  gemini-3.8-flash "), "gemini-3.8-flash")
        self.assertEqual(normalize_model_name("", default="gemini-3.8-flash"), "gemini-3.8-flash")

    def test_prompt_helper_uses_dynamic_contact_settings_and_persona(self):
        SettingRepository.set("contact_name", "Anh Minh")
        SettingRepository.set("contact_phone", "0909123456")
        SettingRepository.set("contact_telegram", "@minhbds")

        p1 = AIPromptHelper.build_real_estate_listing_prompt(
            "Nhà phố Đà Lạt", "75m2, 3PN", is_rental=False, account_uid="uid_1001"
        )
        self.assertIn("0909123456", p1)
        self.assertIn("Anh Minh", p1)
        self.assertIn("@minhbds", p1)

        p1_same = AIPromptHelper.build_real_estate_listing_prompt(
            "Nhà phố Đà Lạt", "75m2, 3PN", is_rental=False, account_uid="uid_1001"
        )
        self.assertEqual(p1, p1_same)

    def test_list_available_models_filters_and_caches(self):
        SettingRepository.set("gemini_api_key", "fake-key-123456")
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {
            "models": [
                {
                    "name": "models/gemini-3.8-flash",
                    "displayName": "Gemini 3.8 Flash",
                    "supportedGenerationMethods": ["generateContent"],
                },
                {
                    "name": "models/gemini-4-hydrogen",
                    "displayName": "Gemini 4 Hydrogen",
                    "supportedGenerationMethods": ["generateContent"],
                },
                {
                    "name": "models/gemini-3.8-flash-tts",
                    "displayName": "Gemini 3.8 Flash TTS",
                    "supportedGenerationMethods": ["generateContent"],
                },
                {
                    "name": "models/embedding-001",
                    "displayName": "Embedding",
                    "supportedGenerationMethods": ["embedContent"],
                },
            ]
        }

        svc = GeminiService()
        with patch("src.ai.gemini_service.requests.get", return_value=mock_resp) as mock_get:
            items = svc.list_available_models()
            ids = [m["id"] for m in items]
            self.assertEqual(ids, ["gemini-3.8-flash", "gemini-4-hydrogen"])
            # Cached on second call
            svc.list_available_models()
            self.assertEqual(mock_get.call_count, 1)
            # Forced refresh hits API again
            svc.list_available_models(force_refresh=True)
            self.assertEqual(mock_get.call_count, 2)

    def test_rewrite_uses_response_schema_and_falls_back_on_429(self):
        SettingRepository.set("gemini_api_key", "fake-key-123456")
        SettingRepository.set("gemini_model", "gemini-3.8-flash")
        SettingRepository.set("gemini_fallback_model", "gemini-3.5-flash-lite")

        called_urls = []
        captured_payloads = []

        def _fake_post(url, json=None, timeout=25.0):
            called_urls.append(url)
            captured_payloads.append(json)
            if "gemini-3.8-flash" in url:
                r = MagicMock(status_code=429, text="Quota exceeded")
                return r
            r = MagicMock(status_code=200)
            r.json.return_value = {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": '{"title": "🏡 Nhà phố P2 Đà Lạt 75m2 giá tốt", "description": "📍 Trung tâm Đà Lạt\\n📞 LH: 0375155525"}'
                                }
                            ]
                        }
                    }
                ]
            }
            return r

        svc = GeminiService()
        with patch("src.ai.gemini_service.requests.post", side_effect=_fake_post):
            res = svc.test_connection()

        self.assertTrue(res["ok"])
        self.assertEqual(res["model_used"], "gemini-3.5-flash-lite")
        self.assertTrue(res["fallback_triggered"])
        self.assertIn("Nhà phố P2 Đà Lạt", res["sample_title"])
        self.assertEqual(len(called_urls), 2)
        self.assertIn("responseSchema", captured_payloads[0]["generationConfig"])

    def test_multi_model_backup_chain_and_cooldown_circuit_breaker(self):
        SettingRepository.set("gemini_api_key", "fake-key-123456")
        SettingRepository.set("gemini_model", "gemini-3.8-flash")
        SettingRepository.set("gemini_fallback_model", "gemini-3.5-flash-lite")

        called_models = []

        def _fake_post(url, json=None, timeout=12.0):
            model_part = url.split("/models/")[1].split(":")[0]
            called_models.append(model_part)
            if model_part in ("gemini-3.8-flash", "gemini-3.5-flash-lite"):
                return MagicMock(status_code=503, text="Overloaded")
            r = MagicMock(status_code=200)
            r.json.return_value = {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": '{"title": "🏡 Nhà đẹp P2 Đà Lạt", "description": "📍 Trung tâm"}'}
                            ]
                        }
                    }
                ]
            }
            return r

        svc = GeminiService()
        with patch("src.ai.gemini_service.requests.post", side_effect=_fake_post):
            res1 = svc.test_connection()
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["model_used"], "gemini-3.1-flash-lite")
            self.assertTrue(res1["fallback_triggered"])
            self.assertEqual(
                called_models,
                ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
            )

            # Second call within 120s skips overloaded 3.8-flash & 3.5-flash-lite directly!
            called_models.clear()
            res2 = svc.test_connection()
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["model_used"], "gemini-3.1-flash-lite")
            self.assertEqual(called_models, ["gemini-3.1-flash-lite"])

    def test_rewrite_supports_products_route_keyword_arguments(self):
        SettingRepository.set("gemini_api_key", "fake-key-123456")
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "title": "✨ Biệt thự sân vườn P8 Đà Lạt",
                                        "description": "🏡 Diện tích 200m2 thoáng mát",
                                    }
                                )
                            }
                        ]
                    }
                }
            ]
        }

        svc = GeminiService()
        with patch("src.ai.gemini_service.requests.post", return_value=ok_resp):
            title, desc = svc.rewrite_real_estate_listing(
                raw_title="Biệt thự P8",
                raw_description="200m2",
                is_rental=False,
                product_info={"id": "p1"},
            )
        self.assertEqual(title, "✨ Biệt thự sân vườn P8 Đà Lạt")
        self.assertEqual(desc, "🏡 Diện tích 200m2 thoáng mát")

    def test_vision_model_used_and_fallback_for_image_discussion(self):
        SettingRepository.set("gemini_api_key", "fake-key-123456")
        SettingRepository.set("gemini_vision_model", "gemini-4-hydrogen")
        SettingRepository.set("gemini_fallback_model", "gemini-3.5-flash-lite")

        img_path = Path(self._tmp_dir.name) / "sample.jpg"
        img_path.write_bytes(b"\xff\xd8\xff\xe0test")

        called_urls = []

        def _fake_post(url, json=None, timeout=30.0):
            called_urls.append(url)
            r = MagicMock(status_code=200)
            r.json.return_value = {
                "candidates": [{"content": {"parts": [{"text": "Không gian thoáng sáng giữa lòng Đà Lạt."}]}}]
            }
            return r

        svc = GeminiService()
        with patch("src.ai.gemini_service.requests.post", side_effect=_fake_post):
            out = svc.generate_discussion_from_image(str(img_path))

        self.assertIn("gemini-4-hydrogen", called_urls[0])
        self.assertEqual(out, "Không gian thoáng sáng giữa lòng Đà Lạt.")

    def test_cli_ai_models_and_test_ai_commands(self):
        SettingRepository.set("gemini_api_key", "")
        runner = CliRunner()
        res_models = runner.invoke(setting_cmd.app, ["ai-models"])
        self.assertEqual(res_models.exit_code, 0)
        self.assertIn("gemini-3.8-flash", res_models.stdout)

        SettingRepository.set("gemini_api_key", "fake-key-123456")
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": '{"title": "🏡 Nhà đẹp trung tâm", "description": "Mô tả chi tiết"}'
                            }
                        ]
                    }
                }
            ]
        }
        with patch("src.ai.gemini_service.requests.post", return_value=ok_resp):
            res_test = runner.invoke(setting_cmd.app, ["test-ai", "--model", "gemini-4-hydrogen"])
        self.assertEqual(res_test.exit_code, 0)
        self.assertIn("gemini-4-hydrogen", res_test.stdout)


class TestPhase2Orchestration(_IsolatedDBMixin, unittest.TestCase):
    def test_rotation_day_backfill_and_status_invariance(self):
        # Create 14 live accounts in group 0
        uids = [f"6150000000{i:02d}" for i in range(1, 15)]
        for u in uids:
            saved = AccountRepository.add(
                Account(uid=u, password="p", group_id=0, status=AccountStatus.LIVE)
            )
            self.assertIsNotNone(saved.rotation_day)

        before_buckets = partition_accounts_by_weekday(group_id=0, status_filter="live")
        uid_to_day_before = {
            acc.uid: day for day, accs in before_buckets.items() for acc in accs
        }
        self.assertEqual(len(uid_to_day_before), 14)

        # Flip 3 accounts to LIMITED / CHECKPOINT — remaining accounts must NOT shift days!
        AccountRepository.update_status(uids[1], AccountStatus.LIMITED)
        AccountRepository.update_status(uids[5], AccountStatus.CHECKPOINT)
        AccountRepository.update_status(uids[9], AccountStatus.BANNED)

        after_buckets = partition_accounts_by_weekday(group_id=0, status_filter="live")
        uid_to_day_after = {
            acc.uid: day for day, accs in after_buckets.items() for acc in accs
        }
        self.assertEqual(len(uid_to_day_after), 11)
        for uid, day_after in uid_to_day_after.items():
            self.assertEqual(
                day_after,
                uid_to_day_before[uid],
                f"Account {uid} shifted rotation day from {uid_to_day_before[uid]} to {day_after}",
            )

    def test_explicit_rotation_day_override_and_modes(self):
        a1 = AccountRepository.add(Account(uid="700001", password="p", group_id=0, status=AccountStatus.LIVE))
        AccountRepository.set_rotation_day(a1.uid, 4)
        plan = get_daily_rotation_plan(group_id=0, target_day="friday", status_filter="live")
        self.assertEqual([a.uid for a in plan["listing_accounts"]], ["700001"])

        # uid_modulo mode (700001 % 7 = 6 -> Sunday)
        buckets_uid = partition_accounts_by_weekday(group_id=0, status_filter="live", anchor_mode="uid_modulo")
        self.assertEqual([a.uid for a in buckets_uid[int("700001") % 7]], ["700001"])

    def test_atomic_proxy_acquire_no_duplicate_under_concurrency(self):
        for i in range(1, 4):
            ProxyRepository.add(Proxy(name=f"P{i}", url=f"http://proxy{i}.local:8080", status=ProxyStatus.AVAILABLE))

        # Test concurrent acquisition bypassing in-process threading lock to exercise SQLite BEGIN IMMEDIATE
        barrier = threading.Barrier(8)

        def _claim(uid: str):
            barrier.wait(timeout=5.0)
            conn = database.get_db_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.cursor()
                cur.execute(
                    """
                    UPDATE proxies
                    SET status = 'working', assigned_account_uid = ?
                    WHERE id = (
                        SELECT id FROM proxies
                        WHERE status = 'available'
                          AND (assigned_account_uid IS NULL OR assigned_account_uid = '')
                        ORDER BY id ASC
                        LIMIT 1
                    )
                    RETURNING id;
                    """,
                    (uid,),
                )
                row = cur.fetchone()
                conn.commit()
                return row["id"] if row else None
            finally:
                conn.close()

        with ThreadPoolExecutor(max_workers=8) as ex:
            results = list(ex.map(_claim, [f"uid_{i}" for i in range(8)]))

        claimed_ids = [r for r in results if r is not None]
        self.assertEqual(len(claimed_ids), 3)
        self.assertEqual(len(set(claimed_ids)), 3)

        # Also verify ProxyRepository.acquire_available_proxy idempotency for same UID
        p4 = ProxyRepository.add(Proxy(name="P4", url="http://proxy4.local:8080", status=ProxyStatus.AVAILABLE))
        first = ProxyRepository.acquire_available_proxy("uid_single")
        second = ProxyRepository.acquire_available_proxy("uid_single")
        self.assertIsNotNone(first)
        self.assertEqual(first.id, p4.id)
        self.assertEqual(second.id, p4.id)

    def test_recover_orphan_resources_preserves_active_uids(self):
        ProxyRepository.add(
            Proxy(
                name="ActiveProxy",
                url="http://p_active:8080",
                status=ProxyStatus.WORKING,
                assigned_account_uid="uid_active",
            )
        )
        ProxyRepository.add(
            Proxy(
                name="OrphanProxy",
                url="http://p_orphan:8080",
                status=ProxyStatus.WORKING,
                assigned_account_uid="uid_orphan",
            )
        )
        j_active = AutomationJobRepository.create(
            AutomationJob(
                name="Active",
                group_tag="g1",
                account_uid="uid_active",
                actions_json='[{"action":"scroll_feed"}]',
            )
        )
        AutomationJobRepository.update_status(j_active.id, status="running")

        j_orphan = AutomationJobRepository.create(
            AutomationJob(
                name="Orphan",
                group_tag="g1",
                account_uid="uid_orphan",
                actions_json='[{"action":"scroll_feed"}]',
            )
        )
        AutomationJobRepository.update_status(j_orphan.id, status="running")

        res = recover_orphan_resources(active_uids={"uid_active"}, check_live_containers=False)
        self.assertEqual(res["jobs_recovered"], 1)
        self.assertEqual(res["proxies_released"], 1)

        self.assertEqual(AutomationJobRepository.get_by_id(j_active.id).status.value, "running")
        orphan_job = AutomationJobRepository.get_by_id(j_orphan.id)
        self.assertEqual(orphan_job.status.value, "failed")
        self.assertEqual(orphan_job.result_message, "Interrupted by process restart")

        working = ProxyRepository.list_all(status="working")
        avail = ProxyRepository.list_all(status="available")
        self.assertEqual([p.assigned_account_uid for p in working], ["uid_active"])
        self.assertEqual(len(avail), 1)
        self.assertIsNone(avail[0].assigned_account_uid)


class TestPhase3AntiCheckpoint(_IsolatedDBMixin, unittest.TestCase):
    def test_device_profile_mac_oui_and_vn_carrier_persistence(self):
        valid_carriers = {(c["name"], c["numeric"], c["iso"]) for c in VN_CARRIERS}
        for _ in range(15):
            dp = generate_device_profile()
            self.assertFalse(dp.mac_address.lower().startswith("00:16:3e"))
            brand_key = dp.brand.lower()
            if brand_key in BRAND_MAC_OUIS:
                self.assertIn(dp.mac_address[:8].lower(), BRAND_MAC_OUIS[brand_key])
            self.assertIn(
                (dp.sim_operator_name, dp.sim_operator_numeric, dp.sim_country_iso),
                valid_carriers,
            )
            props = dp.to_build_prop_dict()
            for key in (
                "ro.product.board",
                "persist.sys.timezone",
                "persist.sys.locale",
                "gsm.sim.operator.alpha",
                "gsm.sim.operator.numeric",
                "gsm.sim.operator.iso-country",
            ):
                self.assertIn(key, props)
                self.assertTrue(props[key])
            self.assertNotIn("ro.hardware", props)

        dp = generate_device_profile(0)
        DeviceProfileRepository.add(dp)
        AccountRepository.add(Account(uid="88001", password="p", device_profile_id=dp.id))
        loaded = DeviceProfileRepository.get_by_account_uid("88001")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.id, dp.id)
        self.assertEqual(loaded.mac_address, dp.mac_address)
        self.assertEqual(loaded.sim_operator_numeric, dp.sim_operator_numeric)

    def test_verify_container_ip_detects_leak_and_blocks_launch(self):
        # 1. Leak detected when container IP == host IP
        adb_ok = MagicMock(returncode=0, stdout="14.161.22.10\n")
        with patch("src.redroid.proxy_configurator.subprocess.run", return_value=adb_ok):
            ok_leak, msg_leak = ContainerProxyConfigurator.verify_container_public_ip(
                "127.0.0.1:6555", host_ip="14.161.22.10"
            )
            self.assertFalse(ok_leak)
            self.assertIn("IP leak detected", msg_leak)

            ok_proxy, ip_out = ContainerProxyConfigurator.verify_container_public_ip(
                "127.0.0.1:6555", host_ip="1.2.3.4"
            )
            self.assertTrue(ok_proxy)
            self.assertEqual(ip_out, "14.161.22.10")

        # 2. Empty output fails closed
        adb_empty = MagicMock(returncode=1, stdout="")
        with patch("src.redroid.proxy_configurator.subprocess.run", return_value=adb_empty):
            ok_empty, _ = ContainerProxyConfigurator.verify_container_public_ip(
                "127.0.0.1:6555", host_ip="1.2.3.4"
            )
            self.assertFalse(ok_empty)

        # 3. block_quic_udp_443 executes iptables DROP rule
        with patch("src.redroid.proxy_configurator.subprocess.run", return_value=MagicMock(returncode=0)) as run_mock:
            self.assertTrue(ContainerProxyConfigurator.block_quic_udp_443("redroid_fb_88002"))
            cmd_args = run_mock.call_args[0][0]
            self.assertIn("iptables", " ".join(cmd_args))
            self.assertIn("443", " ".join(cmd_args))
            self.assertIn("DROP", " ".join(cmd_args))

        # 3b. verify_container_public_ip parses HTTP response from nc through Android http_proxy
        settings_out = MagicMock(returncode=0, stdout="160.250.166.26:10946\nnull\nnull\n")
        nc_out = MagicMock(returncode=0, stdout="HTTP/1.1 200 OK\r\nServer: cloudflare\r\n\r\n1.55.218.0\n")
        with patch("src.redroid.proxy_configurator.subprocess.run", side_effect=[settings_out, nc_out]):
            ok_nc, ip_nc = ContainerProxyConfigurator.verify_container_public_ip(
                "127.0.0.1:6572", host_ip="14.161.22.10"
            )
            self.assertTrue(ok_nc)
            self.assertEqual(ip_nc, "1.55.218.0")

        # 4. ensure_container_running raises RuntimeError when IP verification fails
        inst = RedroidInstance(
            container_id="cid88002",
            container_name="redroid_fb_88002",
            adb_port=6556,
            scrcpy_port=8556,
            status="running",
            account_uid="88002",
        )
        RedroidRepository.add_or_update(inst)
        fake_mgr = MagicMock()
        fake_mgr.get_live_docker_status.return_value = "running"

        with patch.object(ContainerProxyConfigurator, "configure_proxy_for_container", return_value=True), patch.object(
            ContainerProxyConfigurator, "block_quic_udp_443", return_value=True
        ), patch.object(
            ContainerProxyConfigurator,
            "verify_container_public_ip",
            return_value=(False, "IP leak detected"),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                ensure_container_running(
                    uid="88002",
                    proxy_url="http://10.20.30.40:8080",
                    use_proxy=True,
                    manager=fake_mgr,
                )
            self.assertIn("Proxy IP verification failed", str(ctx.exception))

    def test_per_session_image_perturbation_changes_hash_and_writes_exif(self):
        src_path = Path(self._tmp_dir.name) / "source_house.jpg"
        # Create textured RGB image so micro-crop/jitter guarantees pixel variation
        img = Image.new("RGB", (480, 360))
        pixels = [((x * 3 + y * 5) % 256, (x * 7) % 256, (y * 11) % 256) for y in range(360) for x in range(480)]
        img.putdata(pixels)
        img.save(src_path, "JPEG", quality=95)

        dp = generate_device_profile(0)  # samsung SM-S918B
        out1 = Path(self._tmp_dir.name) / "out1.jpg"
        out2 = Path(self._tmp_dir.name) / "out2.jpg"

        ok1 = apply_watermark_to_image(str(src_path), str(out1), unique_session=True, inject_exif=True, device_profile=dp)
        ok2 = apply_watermark_to_image(str(src_path), str(out2), unique_session=True, inject_exif=True, device_profile=dp)
        self.assertTrue(ok1 and ok2)

        sha1 = hashlib.sha256(out1.read_bytes()).hexdigest()
        sha2 = hashlib.sha256(out2.read_bytes()).hexdigest()
        self.assertNotEqual(sha1, sha2)

        with Image.open(out1) as im1:
            exif1 = im1.getexif()
            self.assertEqual(exif1.get(0x010F), dp.manufacturer)
            self.assertEqual(exif1.get(0x0110), dp.model)
            sub_ifd = exif1.get_ifd(0x8769)
            self.assertIn(0x9003, sub_ifd)


class TestPhase4InventoryCoverage(_IsolatedDBMixin, unittest.TestCase):
    def _create_temp_crm_db(self) -> Path:
        crm_path = Path(self._tmp_dir.name) / "crm_test.db"
        conn = sqlite3.connect(str(crm_path))
        conn.execute(
            """
            CREATE TABLE Property (
                id TEXT PRIMARY KEY,
                productCode TEXT,
                title TEXT,
                propertyType TEXT,
                transactionType TEXT,
                priceVnd REAL,
                landAreaM2 REAL,
                floorAreaM2 REAL,
                floors INTEGER,
                totalBedrooms INTEGER,
                bathrooms INTEGER,
                street TEXT,
                ward TEXT,
                city TEXT,
                province TEXT,
                fullAddress TEXT,
                legalNotes TEXT,
                ownershipForm TEXT,
                accessType TEXT,
                furnitureStatus TEXT,
                description TEXT,
                images TEXT,
                thumbnailUrl TEXT,
                status TEXT,
                approvalStatus TEXT,
                updatedAt TEXT
            )
            """
        )
        rows = [
            ("prop_A", "BDS-A", "Nha A", "TOWNHOUSE", "RENT", 15000000, 70, "SELLING", "APPROVED"),
            ("prop_B", "BDS-B", "Nha B", "TOWNHOUSE", "RENT", 18000000, 80, "SELLING", "APPROVED"),
            ("prop_C", "BDS-C", "Nha C", "TOWNHOUSE", "RENT", 20000000, 90, "SELLING", "APPROVED"),
        ]
        for pid, code, title, ptype, ttype, price, area, st, app in rows:
            conn.execute(
                """
                INSERT INTO Property (id, productCode, title, propertyType, transactionType, priceVnd, landAreaM2, status, approvalStatus)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, code, title, ptype, ttype, price, area, st, app),
            )
        conn.commit()
        conn.close()
        SettingRepository.set("crm_db_path", str(crm_path))
        return crm_path

    def test_post_history_repository_and_coverage_summary(self):
        PostHistoryRepository.record_post(
            account_uid="uid_1",
            property_id="prop_A",
            product_code="BDS-A",
            action_name="single_listing",
            target_group="Cho Thue Nha Da Lat",
            post_type="listing",
            title="Nha pho A",
        )
        PostHistoryRepository.record_post(
            account_uid="uid_2",
            property_id="prop_A",
            product_code="BDS-A",
            action_name="single_listing",
            target_group="Bat Dong San Lam Dong",
            post_type="listing",
            title="Nha pho A",
        )
        PostHistoryRepository.record_post(
            account_uid="uid_2",
            property_id="prop_B",
            product_code="BDS-B",
            action_name="discussion_group",
            target_group="Cho Thue Nha Da Lat",
            post_type="discussion",
            title="Nha pho B",
        )

        self.assertEqual(
            PostHistoryRepository.get_recent_groups_for_property("prop_A", days=7),
            {"Cho Thue Nha Da Lat", "Bat Dong San Lam Dong"},
        )
        summary = PostHistoryRepository.get_coverage_summary()
        self.assertEqual(summary["posts_today"], 3)
        self.assertEqual(summary["posts_7d"], 3)
        self.assertEqual(summary["unique_properties_7d"], 2)
        self.assertEqual(summary["top_properties"][0]["property_id"], "prop_A")
        self.assertEqual(summary["top_properties"][0]["count"], 2)
        self.assertEqual(len(summary["recent_posts"]), 3)

    def test_smart_crm_selection_dedup_and_least_posted_priority(self):
        self._create_temp_crm_db()
        svc = CRMProductService()

        # prop_A posted by uid_1; prop_B posted in Group Alpha -> only prop_C is clean for (uid_1, Group Alpha)
        PostHistoryRepository.record_post(
            account_uid="uid_1",
            property_id="prop_A",
            product_code="BDS-A",
            action_name="single_listing",
            target_group="Other Group",
        )
        PostHistoryRepository.record_post(
            account_uid="uid_other",
            property_id="prop_B",
            product_code="BDS-B",
            action_name="single_listing",
            target_group="Group Alpha",
        )

        with patch.object(svc, "sync_crm_database", return_value=True):
            picked = svc.get_random_crm_property(
                transaction_type="rental", account_uid="uid_1", target_group="Group Alpha"
            )
            self.assertIsNotNone(picked)
            self.assertEqual(picked["id"], "prop_C")

            # For a fresh account/group, prop_C (0 posts) must beat prop_A (1) and prop_B (1)
            picked_least = svc.get_random_crm_property(
                transaction_type="rental", account_uid="uid_fresh", target_group="Group Beta"
            )
            self.assertIsNotNone(picked_least)
            self.assertEqual(picked_least["id"], "prop_C")

            # Once prop_C also has 2 posts, prop_A & prop_B (1 post each) are prioritized
            PostHistoryRepository.record_post("uid_x", "prop_C", "BDS-C", "single_listing", "G1")
            PostHistoryRepository.record_post("uid_y", "prop_C", "BDS-C", "single_listing", "G2")
            picked_balanced = svc.get_random_crm_property(
                transaction_type="rental", account_uid="uid_fresh", target_group="Group Beta"
            )
            self.assertIn(picked_balanced["id"], {"prop_A", "prop_B"})

    def test_single_listing_records_post_history_and_excludes_recent_groups(self):
        PostHistoryRepository.record_post(
            account_uid="uid_prev",
            property_id="prop_99",
            product_code="BDS-99",
            action_name="single_listing",
            target_group="Already Posted Group",
        )

        fake_bot = MagicMock()
        fake_bot.device = MagicMock()
        acc = Account(uid="uid_99", password="p", transaction_type="rental")
        action = FBSingleListingAction(fake_bot, acc)

        seen_excluded = []

        def _fake_select(bot, transaction_type="rental", excluded_groups=None, max_scrolls=2, timeout=15):
            seen_excluded.append(set(excluded_groups or set()))
            return "Fresh Group"

        with patch("src.automation.facebook.actions.single_listing.open_groups_tab_list"), patch.object(
            action.detector, "is_checkpoint", return_value=(False, "")
        ), patch(
            "src.automation.facebook.actions.single_listing.select_random_group_with_exclusion",
            side_effect=_fake_select,
        ), patch(
            "src.automation.facebook.actions.single_listing.execute_single_group_post",
            return_value=True,
        ):
            ok = action.execute_single_listing_pipeline(
                target_groups_count=1,
                transaction_type="rental",
                title="Test Nha Pho",
                description="Mo ta",
                property_id="prop_99",
                product_code="BDS-99",
            )

        self.assertTrue(ok)
        self.assertIn("Already Posted Group", seen_excluded[0])
        summary = PostHistoryRepository.get_coverage_summary()
        self.assertEqual(summary["posts_today"], 2)
        self.assertEqual(summary["recent_posts"][0]["target_group"], "Fresh Group")
        self.assertEqual(summary["recent_posts"][0]["account_uid"], "uid_99")


if __name__ == "__main__":
    unittest.main()
