"""Automation Job Runner with proxy pool dynamic concurrency throttling and cooperative cancellation."""

import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, Optional

from src.automation.facebook.router import execute_action
from src.automation.session_runner import (
    acquire_proxy_with_cancel,
    ensure_container_running,
    is_cancelled,
    release_session_resources,
    sleep_interruptible,
)
from src.core.constants import MAX_CONCURRENT_REDROID_CONTAINERS
from src.core.models import AutomationJob
from src.db.repository import AutomationJobRepository, ProxyRepository, recover_orphan_resources
from src.redroid.manager import RedroidManager
from src.services.redis_tracker import RedisTracker

logger = logging.getLogger(__name__)


def _parse_job_actions(actions_json: Optional[str], job_id: Optional[int]) -> list[Dict[str, Any]]:
    raw_actions = json.loads(actions_json) if actions_json else []
    if not isinstance(raw_actions, list) or not raw_actions:
        raise ValueError(f"Job actions_json must be a non-empty list of action objects, got: {actions_json}")

    normalized = []
    for idx, step in enumerate(raw_actions):
        if not isinstance(step, dict):
            raise ValueError(f"Step {idx + 1} must be an object/dict, got: {type(step).__name__}")

        action_name = step.get("action") or step.get("name")
        params = step.get("params")
        if not isinstance(params, dict):
            params = {k: v for k, v in step.items() if k not in ("action", "name", "step")}
        else:
            extra = {k: v for k, v in step.items() if k not in ("action", "name", "step", "params")}
            params = {**extra, **params}

        if not action_name:
            if any(k in step for k in ("max_swipes", "min_delay", "max_delay", "max_likes", "scroll_count")):
                logger.warning(f"[Job-{job_id}] Step {idx + 1} inferring action 'scroll_feed'.")
                action_name = "scroll_feed"
            elif any(k in step for k in ("group_ids", "share_groups_count")):
                logger.warning(f"[Job-{job_id}] Step {idx + 1} inferring action 'list_group_share'.")
                action_name = "list_group_share"
            elif any(k in step for k in ("transaction_type", "listing_type")):
                logger.warning(f"[Job-{job_id}] Step {idx + 1} inferring action 'marketplace'.")
                action_name = "marketplace"
            else:
                raise ValueError(f"Step {idx + 1} is missing required 'action' field: {step}")

        normalized.append({"action": str(action_name).strip(), "params": params})
    return normalized


class JobRunner:
    def __init__(self, threads: int = 4):
        self.requested_threads = threads
        self.redis_tracker = RedisTracker()

    def _fail_job(self, job: AutomationJob, account_uid: str, message: str, container_id: str = "") -> None:
        AutomationJobRepository.update_status(job.id, status="failed", result_message=message)
        self.redis_tracker.update_job_state(
            job_id=job.id,
            account_uid=account_uid,
            status="failed",
            container_id=container_id,
            message=message,
        )

    def run_job_single(
        self,
        job: AutomationJob,
        cancel_event: Optional[threading.Event] = None,
    ) -> bool:
        """Executes a single automation job, managing proxy, Redroid lifecycle, and cancellation."""
        account_uid = re.sub(r"[\'\"\s]", "", str(job.account_uid or ""))
        logger.info(f"[Job-{job.id}] Starting execution for account {account_uid}...")

        if is_cancelled(cancel_event):
            self._fail_job(job, account_uid, "Cancelled before start")
            return False

        try:
            normalized_actions = _parse_job_actions(job.actions_json, job.id)
        except Exception as e:
            err_msg = f"Invalid job actions configuration: {e}"
            logger.error(f"[Job-{job.id}] {err_msg}")
            self._fail_job(job, account_uid, err_msg)
            return False

        proxy, was_cancelled, proxy_err = acquire_proxy_with_cancel(
            uid=account_uid,
            require_proxy=True,
            max_wait_sec=90.0,
            poll_interval_sec=3.0,
            cancel_event=cancel_event,
        )
        if was_cancelled:
            self._fail_job(job, account_uid, proxy_err or "Cancelled while waiting for proxy")
            return False
        if not proxy:
            msg = f"No available proxy to run job {job.id} for account {account_uid} after waiting 90s."
            logger.warning(f"[Job-{job.id}] {msg}")
            self._fail_job(job, account_uid, msg)
            return False

        redroid_mgr = RedroidManager()
        redroid_inst = None
        container_id = ""
        success = True
        err_msg = ""

        try:
            AutomationJobRepository.update_status(
                job.id, status="running", current_step_index=0, current_action="initializing_container"
            )
            self.redis_tracker.update_job_state(
                job_id=job.id,
                account_uid=account_uid,
                status="running",
                current_step=0,
                current_action="initializing_container",
                message="Launching Redroid container with proxy...",
            )

            redroid_inst = ensure_container_running(
                uid=account_uid,
                proxy_url=proxy.url,
                use_proxy=True,
                manager=redroid_mgr,
                proxy=proxy,
                cancel_event=cancel_event,
            )
            container_id = redroid_inst.container_id or redroid_inst.container_name
            AutomationJobRepository.update_status(job.id, status="running", container_id=container_id)

            total_steps = len(normalized_actions)
            for index, step in enumerate(normalized_actions):
                if is_cancelled(cancel_event):
                    success = False
                    err_msg = "Cancelled by user"
                    break

                action_name = step["action"]
                params = dict(step.get("params", {}))
                params["account_uid"] = account_uid

                logger.info(f"[Job-{job.id}] Step {index + 1}/{total_steps}: {action_name}")
                AutomationJobRepository.update_status(
                    job.id, status="running", current_step_index=index, current_action=action_name
                )
                self.redis_tracker.update_job_state(
                    job_id=job.id,
                    account_uid=account_uid,
                    status="running",
                    current_step=index + 1,
                    total_steps=total_steps,
                    current_action=action_name,
                    container_id=container_id,
                    message=f"Executing {action_name}",
                )

                res = execute_action(action_name, redroid_inst.adb_port, params)
                if res.get("status") != "success":
                    success = False
                    err_msg = res.get("message", f"Step '{action_name}' failed")
                    logger.error(f"[Job-{job.id}] Action {action_name} failed: {err_msg}")
                    break

                if sleep_interruptible(2.0, cancel_event):
                    success = False
                    err_msg = "Cancelled by user"
                    break

            if success:
                AutomationJobRepository.update_status(
                    job.id, status="finished", result_message="All scenario steps completed successfully"
                )
                self.redis_tracker.update_job_state(
                    job_id=job.id,
                    account_uid=account_uid,
                    status="finished",
                    current_step=total_steps,
                    total_steps=total_steps,
                    current_action="completed",
                    container_id=container_id,
                    message="Finished successfully",
                )
            else:
                self._fail_job(job, account_uid, err_msg, container_id=container_id)

        except Exception as e:
            logger.exception(f"[Job-{job.id}] Exception during job execution: {e}")
            success = False
            err_msg = str(e)
            self._fail_job(job, account_uid, f"Error: {err_msg}", container_id=container_id)

        finally:
            release_session_resources(
                uid=account_uid,
                container_target=redroid_inst.container_name if redroid_inst else container_id,
                proxy=proxy,
                stop_container=bool(redroid_inst or container_id),
                manager=redroid_mgr,
            )

        return success

    def run_batch(
        self,
        group_tag: Optional[str] = None,
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """Runs batch jobs dynamically throttled by min(available_proxies, user_threads, hardware cap)."""
        recover_orphan_resources(check_live_containers=True)
        pending_jobs = AutomationJobRepository.list_jobs(group_tag=group_tag, status="pending")
        if not pending_jobs:
            logger.info(f"No pending jobs found for group_tag='{group_tag or 'all'}'")
            return {"total": 0, "completed": 0, "failed": 0, "cancelled": is_cancelled(cancel_event)}

        ProxyRepository.release_stale_proxies()
        total_proxies = len(ProxyRepository.list_all())
        if total_proxies == 0:
            logger.error("No proxies registered in database! Please add proxies before running jobs.")
            return {"total": len(pending_jobs), "completed": 0, "failed": len(pending_jobs), "cancelled": False}

        effective_concurrency = max(1, min(total_proxies, self.requested_threads, MAX_CONCURRENT_REDROID_CONTAINERS))
        logger.info(f"Starting batch runner: concurrency={effective_concurrency}, jobs={len(pending_jobs)}")

        lock = threading.Lock()
        stats: Dict[str, Any] = {"total": len(pending_jobs), "completed": 0, "failed": 0, "active_uids": []}
        if on_progress:
            on_progress(dict(stats))

        def _exec_job(job: AutomationJob):
            if is_cancelled(cancel_event):
                return
            uid = re.sub(r"[\'\"\s]", "", str(job.account_uid or ""))
            with lock:
                stats["active_uids"].append(uid)
                if on_progress:
                    on_progress(dict(stats))
            try:
                ok = self.run_job_single(job, cancel_event=cancel_event)
            finally:
                with lock:
                    if uid in stats["active_uids"]:
                        stats["active_uids"].remove(uid)
                    if ok if "ok" in locals() else False:
                        stats["completed"] += 1
                    else:
                        stats["failed"] += 1
                    if on_progress:
                        on_progress(dict(stats))

        with ThreadPoolExecutor(max_workers=effective_concurrency) as executor:
            futures = [executor.submit(_exec_job, job) for job in pending_jobs]
            for future in futures:
                try:
                    future.result()
                except Exception as e:
                    logger.error(f"Worker thread error: {e}")

        return {
            "total": stats["total"],
            "completed": stats["completed"],
            "failed": stats["failed"],
            "cancelled": is_cancelled(cancel_event),
        }
