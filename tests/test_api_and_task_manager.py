"""Integration tests for FastAPI Sidecar endpoints, AccountRepository extensions, TaskManager, and safe cancellation."""

import time
import threading
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from src.api.server import app
from src.core.models import Account, AccountStatus, Proxy, ProxyStatus
from src.db import database
from src.db.repository import AccountRepository, ProxyRepository
from src.automation.execution_service import run_account_action
from src.automation.task_manager import task_manager


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    db_file = tmp_path / "test_manager.db"
    monkeypatch.setattr(database, "DB_PATH", db_file)
    database.init_db(force=True)
    return db_file


def test_health_accounts_and_rotation_plan(isolated_db):
    # Seed accounts via bulk import
    with TestClient(app) as client:
        h = client.get("/api/health")
        assert h.status_code == 200
        assert h.json()["db"] is True

        imp = client.post(
            "/api/accounts/bulk-import",
            json={
                "raw_text": "10001|pass1|JBSWY3DPEHPK3PXP|a@b.com|epass|Note1\n10002|pass2||c@d.com||Note2",
                "group_id": 0,
                "status": "live",
            },
        )
        assert imp.status_code == 200
        assert imp.json()["imported"] == 2

        acc_list = client.get("/api/accounts?q=10001&page=1&page_size=10")
        assert acc_list.status_code == 200
        data = acc_list.json()
        assert data["total"] == 1
        assert data["items"][0]["uid"] == "10001"

        totp = client.get("/api/accounts/10001/totp")
        assert totp.status_code == 200
        assert len(totp.json()["code"]) == 6

        plan = client.get("/api/rotation/plan?group_id=0&status=live")
        assert plan.status_code == 200
        assert plan.json()["total_accounts"] == 2

        summary = client.get("/api/dashboard/summary")
        assert summary.status_code == 200
        assert summary.json()["accounts"]["total"] == 2


def test_task_manager_cancel_releases_proxy(isolated_db):
    AccountRepository.add(Account(uid="99001", password="p", status=AccountStatus.LIVE))
    proxy = ProxyRepository.add(Proxy(name="TestProxy", url="http://1.2.3.4:8080", status=ProxyStatus.AVAILABLE))

    started_evt = threading.Event()
    release_block = threading.Event()

    def _fake_dispatch(automator, acc, action_name, params):
        started_evt.set()
        release_block.wait(timeout=5.0)
        return True

    fake_inst = MagicMock(container_name="redroid_fb_99001", container_id="cid1", device_profile_id="dp1", adb_port=5599)

    with patch("src.automation.execution_service.RedroidManager") as mgr_cls, patch(
        "src.automation.execution_service.BaseAutomator"
    ) as auto_cls, patch(
        "src.automation.execution_service.FBActionRouter.dispatch", side_effect=_fake_dispatch
    ), patch("src.automation.task_manager.RedroidManager"):
        mgr = mgr_cls.return_value
        mgr.create_instance.return_value = fake_inst
        mgr.get_live_docker_status.return_value = "running"

        auto = auto_cls.return_value
        auto.initialize.return_value = True

        with TestClient(app) as client:
            resp = client.post(
                "/api/automation/quick-run",
                json={"action": "scroll_feed", "uids": ["99001"], "auto_stop": True},
            )
            assert resp.status_code == 200
            run_id = resp.json()["run_id"]

            assert started_evt.wait(timeout=3.0), "Background worker did not start"

            # While running, proxy must be working
            working = ProxyRepository.list_all(status="working")
            assert len(working) == 1

            # Cancel the run via API
            cancel_resp = client.post(f"/api/automation/runs/{run_id}/cancel")
            assert cancel_resp.status_code == 200
            release_block.set()

            # Wait briefly for worker finally block
            for _ in range(30):
                r = client.get("/api/automation/runs").json()["items"]
                cur = next((x for x in r if x["run_id"] == run_id), None)
                if cur and cur["status"] in ("cancelled", "finished", "failed"):
                    break
                time.sleep(0.05)

            # Proxy must be back to available 100%
            avail = ProxyRepository.list_all(status="available")
            assert len(avail) == 1
            assert avail[0].id == proxy.id


def test_run_account_action_precancelled(isolated_db):
    ev = threading.Event()
    ev.set()
    res = run_account_action(uid="123", action="login", cancel_event=ev)
    assert res["cancelled"] is True
    assert res["success"] is False


def test_proxies_settings_and_batches_endpoints(isolated_db):
    with TestClient(app) as client:
        # Settings update & read
        put_res = client.put(
            "/api/settings",
            json={"settings": {"redroid_adb_host": "192.168.1.99", "max_concurrent_containers": "4"}},
        )
        assert put_res.status_code == 200
        get_res = client.get("/api/settings").json()
        assert get_res["settings"]["redroid_adb_host"] == "192.168.1.99"

        # Proxies bulk add & delete
        p_res = client.post(
            "/api/proxies",
            json={"name": "P", "urls_text": "http://1.1.1.1:80\nhttp://2.2.2.2:80"},
        )
        assert p_res.status_code == 200
        assert p_res.json()["created"] == 2

        # Batch create & jobs reset
        b_res = client.post(
            "/api/automation/batches",
            json={"tag": "t_batch", "uids": ["111", "222"], "steps": [{"action": "scroll_feed", "params": {}}]},
        )
        assert b_res.status_code == 200
        assert b_res.json()["created"] == 2

        jobs_res = client.get("/api/automation/jobs?tag=t_batch")
        assert jobs_res.status_code == 200
        assert jobs_res.json()["total"] == 2


def test_concurrent_runs_sqlite_wal_and_cancel_all(isolated_db):
    # Seed 6 accounts and 6 proxies to stress SQLite WAL concurrency
    for i in range(6):
        AccountRepository.add(Account(uid=f"8800{i}", password="p", status=AccountStatus.LIVE))
        ProxyRepository.add(Proxy(name=f"P{i}", url=f"http://10.0.0.{i+1}:8080", status=ProxyStatus.AVAILABLE))

    fake_inst = MagicMock(container_name="c_test", container_id="cid", device_profile_id="dp", adb_port=5588)

    with patch("src.automation.execution_service.RedroidManager") as mgr_cls, patch(
        "src.automation.execution_service.BaseAutomator"
    ) as auto_cls, patch(
        "src.automation.execution_service.FBActionRouter.dispatch", return_value=True
    ), patch("src.automation.task_manager.RedroidManager"):
        mgr = mgr_cls.return_value
        mgr.create_instance.return_value = fake_inst
        mgr.get_live_docker_status.return_value = "running"
        auto = auto_cls.return_value
        auto.initialize.return_value = True

        with TestClient(app) as client:
            resp = client.post(
                "/api/automation/quick-run",
                json={
                    "action": "scroll_feed",
                    "uids": [f"8800{i}" for i in range(6)],
                    "concurrency": 6,
                    "auto_stop": True,
                },
            )
            assert resp.status_code == 200
            run_id = resp.json()["run_id"]

            for _ in range(60):
                runs = client.get("/api/automation/runs").json()["items"]
                cur = next((x for x in runs if x["run_id"] == run_id), None)
                if cur and cur["status"] in ("finished", "cancelled", "failed"):
                    break
                time.sleep(0.05)

            assert cur is not None
            assert cur["status"] == "finished"
            assert cur["progress"]["completed"] == 6
            assert len(ProxyRepository.list_all(status="available")) == 6


def test_sse_stream_connected_event(isolated_db):
    import asyncio
    from src.api.events import event_bus

    async def _read_first():
        gen = event_bus.stream(heartbeat_seconds=1.0)
        first = await gen.__anext__()
        await gen.aclose()
        return first

    chunk = asyncio.run(_read_first())
    assert chunk.startswith("event: connected\n")


def test_ping_and_batch_run_cancellation_releases_proxy(isolated_db):
    from src.core.models import AutomationJob, JobStatus
    from src.db.repository import AutomationJobRepository

    AccountRepository.add(Account(uid="77001", password="p", status=AccountStatus.LIVE))
    proxy = ProxyRepository.add(Proxy(name="BatchProxy", url="http://9.9.9.9:8080", status=ProxyStatus.AVAILABLE))
    AutomationJobRepository.create(
        AutomationJob(
            name="cancel_batch_job",
            group_tag="cancel_tag",
            account_uid="77001",
            actions_json='[{"action": "scroll_feed", "params": {"max_swipes": 1}}, {"action": "scroll_feed", "params": {"max_swipes": 1}}]',
            status=JobStatus.PENDING,
        )
    )

    step_started = threading.Event()
    step_release = threading.Event()

    def _fake_exec(action_name, adb_port, params):
        step_started.set()
        step_release.wait(timeout=5.0)
        return {"status": "success", "message": "ok"}

    fake_inst = MagicMock(container_name="redroid_fb_77001", container_id="cid77", device_profile_id="dp77", adb_port=5577)

    with patch("src.automation.session_runner.RedroidManager") as mgr_cls, patch(
        "src.automation.job_runner.RedroidManager"
    ) as jr_mgr_cls, patch(
        "src.automation.job_runner.execute_action", side_effect=_fake_exec
    ), patch("src.automation.task_manager.RedroidManager"):
        for cls in (mgr_cls, jr_mgr_cls):
            cls.return_value.create_instance.return_value = fake_inst
            cls.return_value.get_live_docker_status.return_value = "running"

        with TestClient(app) as client:
            ping_res = client.get("/api/ping")
            assert ping_res.status_code == 200
            assert ping_res.json() == {"ok": True}

            run_res = client.post("/api/automation/batches/run", json={"tag": "cancel_tag", "threads": 1})
            assert run_res.status_code == 200
            run_id = run_res.json()["run_id"]

            assert step_started.wait(timeout=3.0)
            client.post(f"/api/automation/runs/{run_id}/cancel")
            step_release.set()

            for _ in range(40):
                runs = client.get("/api/automation/runs").json()["items"]
                cur = next((x for x in runs if x["run_id"] == run_id), None)
                if cur and cur["status"] in ("cancelled", "finished", "failed"):
                    break
                time.sleep(0.05)

            assert cur is not None
            assert cur["status"] == "cancelled"
            assert len(ProxyRepository.list_all(status="available")) == 1
            assert ProxyRepository.list_all(status="available")[0].id == proxy.id
