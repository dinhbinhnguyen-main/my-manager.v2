from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.automation.daily_rotation import execute_daily_rotation
from src.automation.execution_service import run_account_action
from src.core.constants import BASE_DIR
from src.core.models import Account, AccountStatus, Proxy, ProxyStatus
from src.diagnostics.ui_dumper import dump_bot_view


def test_dump_bot_view_writes_expected_files(tmp_path):
    xml_content = '<hierarchy rotation="0"><node class="android.widget.TextView" text="Feed" bounds="[0,0][100,100]" /></hierarchy>'
    fake_d = MagicMock()
    fake_d.dump_hierarchy.return_value = xml_content
    fake_d.app_current.return_value = {"package": "com.facebook.katana"}
    fake_d.screenshot.side_effect = lambda p: Path(p).write_bytes(b"PNGDATA")

    bot = SimpleNamespace(d=fake_d, adb_port=5555, device_id="127.0.0.1:5555", account_uid="10001")
    out_dir = tmp_path / "daily_dumpts" / "10001"

    ok = dump_bot_view(bot, output_dir=out_dir, account_uid="10001", step_name="pre_scroll_feed")

    assert ok is True
    assert (out_dir / "dumped_view.xml").read_text(encoding="utf-8") == xml_content
    assert (out_dir / "dumped_view.json").exists()
    assert (out_dir / "dumped_screen.png").read_bytes() == b"PNGDATA"


def test_execute_daily_rotation_sets_daily_dumpts_dir():
    acc_listing = Account(id=1, uid="111", password="p", status=AccountStatus.LIVE, rotation_day=0, transaction_type="rental")
    acc_feed = Account(id=2, uid="222", password="p", status=AccountStatus.LIVE, rotation_day=1, transaction_type="sale")
    plan = {
        "group_id": 0,
        "target_day_idx": 0,
        "target_weekday": 0,
        "target_day_name": "Monday",
        "weekday_label": "Monday",
        "day_en": "Monday",
        "total_accounts": 2,
        "listing_accounts": [acc_listing],
        "feed_accounts": [acc_feed],
        "warmup_accounts": [acc_feed],
        "buckets": {0: [acc_listing], 1: [acc_feed], 2: [], 3: [], 4: [], 5: [], 6: []},
    }
    captured = []

    def fake_run_account_action(uid, action, params=None, **kwargs):
        captured.append((uid, action, params))
        return {"success": True}

    proxy = Proxy(id=1, name="p1", url="http://1.2.3.4:8080", status=ProxyStatus.AVAILABLE)
    with patch("src.automation.daily_rotation.get_daily_rotation_plan", return_value=plan), \
         patch("src.automation.daily_rotation.print_rotation_plan_table"), \
         patch("src.automation.daily_rotation.recover_orphan_resources"), \
         patch("src.automation.daily_rotation.ProxyRepository.release_stale_proxies"), \
         patch("src.automation.daily_rotation.ProxyRepository.list_all", return_value=[proxy]), \
         patch("src.automation.execution_service.run_account_action", side_effect=fake_run_account_action):
        stats = execute_daily_rotation(target_day="2", concurrency=1)

    assert stats["completed"] == 2
    assert captured[0][0] == "111"
    assert captured[0][1] == "single_listing"
    assert captured[0][2]["pre_action_dump_dir"] == str(BASE_DIR / "tests" / "daily_dumpts" / "111")
    assert captured[1][0] == "222"
    assert captured[1][1] == "scroll_feed"
    assert captured[1][2]["pre_action_dump_dir"] == str(BASE_DIR / "tests" / "daily_dumpts" / "222")


def test_run_account_action_dumps_after_facebook_launch_before_dispatch(tmp_path):
    call_order = []
    dump_dir = tmp_path / "daily_dumpts" / "999"

    fake_automator = MagicMock()
    fake_automator.package_name = "com.facebook.katana"
    fake_automator.initialize.return_value = True
    fake_automator._get_foreground_package.return_value = "com.facebook.katana"
    fake_automator.launch.side_effect = lambda **kw: call_order.append(("launch", kw))

    def fake_dump(bot, output_dir, **kw):
        call_order.append(("dump", str(output_dir)))
        return True

    def fake_dispatch(automator, acc, action_name, params):
        call_order.append(("dispatch", action_name))
        return True

    proxy = Proxy(id=1, name="p1", url="http://1.2.3.4:8080", status=ProxyStatus.AVAILABLE)
    inst = SimpleNamespace(adb_port=5555, container_name="redroid_999")

    with patch("src.automation.execution_service.RedroidManager"), \
         patch("src.automation.execution_service.AccountRepository.get_by_uid", return_value=Account(uid="999", password="p")), \
         patch("src.automation.execution_service.acquire_proxy_with_cancel", return_value=(proxy, False, None)), \
         patch("src.automation.execution_service.ensure_container_running", return_value=inst), \
         patch("src.automation.execution_service._log_container_ip"), \
         patch("src.automation.execution_service.BaseAutomator", return_value=fake_automator), \
         patch("src.automation.execution_service.dump_bot_view", side_effect=fake_dump), \
         patch("src.automation.execution_service.FBActionRouter.dispatch", side_effect=fake_dispatch), \
         patch("src.automation.execution_service.release_session_resources"):
        res = run_account_action(
            uid="999",
            action="scroll_feed",
            params={"pre_action_dump_dir": str(dump_dir)},
            auto_stop=True,
        )

    assert res["success"] is True
    assert call_order == [
        ("launch", {"deeplink": "fb://feed"}),
        ("dump", str(dump_dir)),
        ("dispatch", "scroll_feed"),
    ]
