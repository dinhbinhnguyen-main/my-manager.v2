"""Automation Quick-Run, Scenario Batches, Jobs, and Background Runs endpoints."""

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from src.core.models import AutomationJob, JobStatus
from src.db.repository import AutomationJobRepository
from src.automation.job_runner import JobRunner
from src.automation.execution_service import run_account_action
from src.automation.task_manager import task_manager, ManagedRun, set_run_context, clear_run_context

router = APIRouter(prefix="/api/automation", tags=["automation"])


class QuickRunRequest(BaseModel):
    action: str
    uids: List[str]
    params: Dict[str, Any] = {}
    concurrency: int = 2
    auto_stop: bool = False


class CreateBatchRequest(BaseModel):
    tag: str
    uids: List[str]
    steps: List[Dict[str, Any]]
    auto_stop: bool = True


class RunBatchRequest(BaseModel):
    tag: str
    threads: int = 2


class ResetJobsRequest(BaseModel):
    tag: Optional[str] = None
    failed_only: bool = True


@router.post("/quick-run")
def quick_run(req: QuickRunRequest):
    uids = [u.strip() for u in req.uids if u.strip()]
    if not uids:
        raise HTTPException(status_code=400, detail="At least one UID is required")

    def _runner(run: ManagedRun):
        completed = 0
        failed = 0
        active: List[str] = []

        def _exec_one(uid: str):
            nonlocal completed, failed
            if run.cancel_event.is_set():
                return
            set_run_context(run.run_id, uid)
            active.append(uid)
            task_manager.update_progress(run.run_id, active_uids=list(active))
            try:
                res = run_account_action(
                    uid=uid,
                    action=req.action,
                    params=req.params,
                    auto_stop=req.auto_stop,
                    cancel_event=run.cancel_event,
                    on_progress=lambda evt: task_manager.emit_log(run.run_id, "info", evt.get("message", ""), uid=uid),
                )
            finally:
                clear_run_context()
            if uid in active:
                active.remove(uid)
            if res.get("success"):
                completed += 1
            else:
                failed += 1
            task_manager.update_progress(
                run.run_id,
                completed=completed,
                failed=failed,
                active_uids=list(active),
            )

        with ThreadPoolExecutor(max_workers=max(1, min(req.concurrency, len(uids)))) as pool:
            list(pool.map(_exec_one, uids))
        return {"total": len(uids), "completed": completed, "failed": failed}

    run = task_manager.submit_run(
        run_type="quick_run",
        title=f"Quick Run: {req.action} ({len(uids)} UIDs)",
        target_fn=_runner,
        total=len(uids),
    )
    return run.to_dict()


@router.get("/jobs")
def list_jobs(
    tag: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=1000),
):
    jobs = AutomationJobRepository.list_jobs(group_tag=tag, status=status)[:limit]
    return {"items": [j.model_dump(mode="json") for j in jobs], "total": len(jobs)}


@router.post("/batches")
def create_batch(req: CreateBatchRequest):
    if not req.uids or not req.steps:
        raise HTTPException(status_code=400, detail="Both uids and steps are required")
    created = 0
    for uid in req.uids:
        clean_uid = uid.strip()
        if not clean_uid:
            continue
        job = AutomationJob(
            name=f"{req.tag}_{clean_uid}",
            group_tag=req.tag,
            account_uid=clean_uid,
            actions_json=json.dumps(req.steps, ensure_ascii=False),
            status=JobStatus.PENDING,
        )
        AutomationJobRepository.create(job)
        created += 1
    return {"created": created, "tag": req.tag}


@router.post("/batches/run")
def run_batch(req: RunBatchRequest):
    def _runner(run: ManagedRun):
        runner = JobRunner(threads=req.threads)
        return runner.run_batch(
            group_tag=req.tag,
            cancel_event=run.cancel_event,
            on_progress=lambda evt: task_manager.update_progress(run.run_id, **evt),
        )

    run = task_manager.submit_run(
        run_type="batch_run",
        title=f"Batch Run: {req.tag}",
        target_fn=_runner,
    )
    return run.to_dict()


@router.post("/jobs/reset")
def reset_jobs(req: ResetJobsRequest):
    count = AutomationJobRepository.reset(
        group_tag=req.tag,
        status_filter="failed" if req.failed_only else None,
    )
    return {"reset": count, "tag": req.tag, "failed_only": req.failed_only}


@router.get("/runs")
def list_runs():
    return {"items": task_manager.list_runs()}


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: str, force_stop_containers: bool = Query(True)):
    res = task_manager.cancel_run(run_id, force_stop_containers=force_stop_containers)
    if not res:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found")
    return res
