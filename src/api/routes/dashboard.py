"""Dashboard summary & Daily Rotation endpoints."""

from typing import Any, Optional
from fastapi import APIRouter, Query
from pydantic import BaseModel

from src.core.constants import MAX_CONCURRENT_REDROID_CONTAINERS
from src.db.repository import AccountRepository, PostHistoryRepository, ProxyRepository, SettingRepository
from src.redroid.manager import RedroidManager
from src.automation.daily_rotation import get_daily_rotation_plan, execute_daily_rotation
from src.automation.execution_service import run_group_scrcpy_queue
from src.automation.task_manager import task_manager, ManagedRun

router = APIRouter(prefix="/api", tags=["dashboard"])


class RotationStartRequest(BaseModel):
    group_id: int = 0
    day: Optional[Any] = None
    status: str = "live"
    threads: int = 2
    max_concurrency: Optional[int] = None
    open_fb: bool = True
    property_id: Optional[str] = None
    use_ai: bool = True


@router.get("/dashboard/summary")
def get_dashboard_summary():
    account_counts = AccountRepository.count_by_status()
    all_proxies = ProxyRepository.list_all()
    proxy_counts = {
        "total": len(all_proxies),
        "available": sum(1 for p in all_proxies if p.status.value == "available"),
        "working": sum(1 for p in all_proxies if p.status.value == "working"),
        "cooldown": sum(1 for p in all_proxies if p.status.value == "cooldown"),
        "dead": sum(1 for p in all_proxies if p.status.value == "dead"),
    }
    try:
        running_containers = len(RedroidManager().get_running_container_names())
    except Exception:
        running_containers = 0

    max_containers = int(
        SettingRepository.get("max_concurrent_containers", str(MAX_CONCURRENT_REDROID_CONTAINERS))
        or MAX_CONCURRENT_REDROID_CONTAINERS
    )
    try:
        post_history = PostHistoryRepository.get_coverage_summary()
    except Exception:
        post_history = {
            "posts_today": 0,
            "posts_7d": 0,
            "unique_properties_7d": 0,
            "top_properties": [],
            "recent_posts": [],
        }

    return {
        "accounts": account_counts,
        "proxies": proxy_counts,
        "containers": {"running": running_containers, "max": max_containers},
        "active_runs": task_manager.active_count(),
        "post_history": post_history,
    }


@router.get("/rotation/plan")
def get_rotation_plan(
    group_id: int = Query(0),
    day: Optional[str] = Query(None),
    status: str = Query("live"),
):
    plan = get_daily_rotation_plan(group_id=group_id, target_day=day, status_filter=status)
    # Serialize Account models to dicts
    serialized_buckets = {}
    for k, accs in (plan.get("buckets") or {}).items():
        serialized_buckets[str(k)] = [a.model_dump(mode="json") for a in accs]
    return {
        "target_weekday": plan.get("target_weekday"),
        "weekday_label": plan.get("weekday_label"),
        "total_accounts": plan.get("total_accounts", 0),
        "listing_accounts": [a.model_dump(mode="json") for a in (plan.get("listing_accounts") or [])],
        "warmup_accounts": [a.model_dump(mode="json") for a in (plan.get("warmup_accounts") or [])],
        "buckets": serialized_buckets,
    }


@router.post("/rotation/start-scrcpy")
def start_rotation_scrcpy(req: RotationStartRequest):
    def _runner(run: ManagedRun):
        return run_group_scrcpy_queue(
            group_id=req.group_id,
            target_day=req.day,
            status_filter=req.status,
            max_concurrency=req.max_concurrency,
            open_fb=req.open_fb,
            cancel_event=run.cancel_event,
            on_progress=lambda evt: task_manager.update_progress(run.run_id, **evt),
        )

    run = task_manager.submit_run(
        run_type="rotation_scrcpy",
        title=f"Scrcpy Queue (Group {req.group_id}, Day={req.day or 'today'})",
        target_fn=_runner,
    )
    return run.to_dict()


@router.post("/rotation/start-listing")
def start_rotation_listing(req: RotationStartRequest):
    def _runner(run: ManagedRun):
        return execute_daily_rotation(
            group_id=req.group_id,
            target_day=req.day,
            status_filter=req.status,
            listing_only=True,
            threads=req.threads,
            property_id=req.property_id,
            use_ai=req.use_ai,
            cancel_event=run.cancel_event,
            on_progress=lambda evt: task_manager.update_progress(run.run_id, **evt),
        )

    run = task_manager.submit_run(
        run_type="rotation_listing",
        title=f"Daily Listing (Group {req.group_id}, Day={req.day or 'today'})",
        target_fn=_runner,
    )
    return run.to_dict()


@router.post("/rotation/start-full")
def start_rotation_full(req: RotationStartRequest):
    def _runner(run: ManagedRun):
        return execute_daily_rotation(
            group_id=req.group_id,
            target_day=req.day,
            status_filter=req.status,
            listing_only=False,
            threads=req.threads,
            property_id=req.property_id,
            use_ai=req.use_ai,
            cancel_event=run.cancel_event,
            on_progress=lambda evt: task_manager.update_progress(run.run_id, **evt),
        )

    run = task_manager.submit_run(
        run_type="rotation_full",
        title=f"Full Daily Rotation (Group {req.group_id}, Day={req.day or 'today'})",
        target_fn=_runner,
    )
    return run.to_dict()
