"""Singleton BackgroundTaskManager managing non-blocking runs and safe cancellation."""

import uuid
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from src.db.repository import RedroidRepository, ProxyRepository
from src.redroid.manager import RedroidManager
from src.redroid.scrcpy_manager import ScrcpyManager

logger = logging.getLogger(__name__)
_run_context = threading.local()
MAX_RUN_HISTORY = 100


def set_run_context(run_id: Optional[str], uid: Optional[str] = None) -> None:
    _run_context.run_id = run_id
    _run_context.uid = uid


def get_run_context() -> tuple[Optional[str], Optional[str]]:
    return getattr(_run_context, "run_id", None), getattr(_run_context, "uid", None)


def clear_run_context() -> None:
    _run_context.run_id = None
    _run_context.uid = None


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class ManagedRun:
    run_id: str
    run_type: str
    title: str
    status: str = "pending"  # pending | running | cancelling | finished | cancelled | failed
    cancel_event: threading.Event = field(default_factory=threading.Event)
    started_at: str = field(default_factory=_utc_iso)
    finished_at: Optional[str] = None
    progress: Dict[str, Any] = field(
        default_factory=lambda: {"total": 0, "completed": 0, "failed": 0, "active_uids": []}
    )
    error: Optional[str] = None
    result: Optional[Any] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "run_type": self.run_type,
            "title": self.title,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "progress": dict(self.progress),
            "error": self.error,
            "result": self.result,
        }


class BackgroundTaskManager:
    """Thread-safe singleton tracking all active and recent background automation runs."""

    _instance: Optional["BackgroundTaskManager"] = None
    _init_lock = threading.Lock()

    def __new__(cls) -> "BackgroundTaskManager":
        with cls._init_lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._runs: Dict[str, ManagedRun] = {}
                cls._instance._threads: Dict[str, threading.Thread] = {}
                cls._instance._listeners: List[Callable[[str, Dict[str, Any]], None]] = []
                cls._instance._lock = threading.RLock()
            return cls._instance

    def subscribe(self, listener: Callable[[str, Dict[str, Any]], None]) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def unsubscribe(self, listener: Callable[[str, Dict[str, Any]], None]) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _emit(self, event_type: str, data: Dict[str, Any]) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(event_type, data)
            except Exception:
                pass

    def emit_log(self, run_id: Optional[str], level: str, message: str, uid: Optional[str] = None) -> None:
        self._emit(
            "log_line",
            {
                "run_id": run_id,
                "level": level,
                "uid": uid,
                "message": message,
                "timestamp": _utc_iso(),
            },
        )

    def update_progress(self, run_id: str, **kwargs: Any) -> None:
        with self._lock:
            run = self._runs.get(run_id)
            if not run:
                return
            for k, v in kwargs.items():
                run.progress[k] = v
            snapshot = run.to_dict()
        self._emit("task_update", snapshot)

    def submit_run(
        self,
        run_type: str,
        title: str,
        target_fn: Callable[[ManagedRun], Any],
        total: int = 0,
    ) -> ManagedRun:
        run_id = uuid.uuid4().hex[:10]
        run = ManagedRun(
            run_id=run_id,
            run_type=run_type,
            title=title,
            status="running",
            progress={"total": total, "completed": 0, "failed": 0, "active_uids": []},
        )
        with self._lock:
            self._runs[run_id] = run
            self._prune_history_locked()

        self._emit("task_update", run.to_dict())

        def _runner():
            set_run_context(run_id, None)
            try:
                res = target_fn(run)
                with self._lock:
                    run.result = res
                    if run.cancel_event.is_set():
                        run.status = "cancelled"
                    else:
                        run.status = "finished"
                    run.finished_at = _utc_iso()
                    run.progress["active_uids"] = []
                    snapshot = run.to_dict()
                self._emit("task_update", snapshot)
            except Exception as e:
                logger.error(f"Background run {run_id} ({title}) failed: {e}", exc_info=True)
                with self._lock:
                    run.error = str(e)
                    run.status = "cancelled" if run.cancel_event.is_set() else "failed"
                    run.finished_at = _utc_iso()
                    run.progress["active_uids"] = []
                    snapshot = run.to_dict()
                self._emit("task_update", snapshot)
            finally:
                with self._lock:
                    self._threads.pop(run_id, None)
                clear_run_context()

        t = threading.Thread(target=_runner, name=f"bg-run-{run_id}", daemon=True)
        with self._lock:
            self._threads[run_id] = t
        t.start()
        return run

    def _prune_history_locked(self) -> None:
        """Retains at most MAX_RUN_HISTORY completed runs to bound memory usage."""
        completed = [
            (rid, r.finished_at or r.started_at)
            for rid, r in self._runs.items()
            if r.status in ("finished", "cancelled", "failed")
        ]
        if len(completed) <= MAX_RUN_HISTORY:
            return
        completed.sort(key=lambda item: item[1])
        for rid, _ in completed[: len(completed) - MAX_RUN_HISTORY]:
            self._runs.pop(rid, None)
            self._threads.pop(rid, None)

    def list_runs(self) -> List[Dict[str, Any]]:
        with self._lock:
            runs = sorted(self._runs.values(), key=lambda r: r.started_at, reverse=True)
            return [r.to_dict() for r in runs]

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            run = self._runs.get(run_id)
            return run.to_dict() if run else None

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for r in self._runs.values() if r.status in ("pending", "running", "cancelling"))

    def cancel_run(self, run_id: str, force_stop_containers: bool = True) -> Optional[Dict[str, Any]]:
        with self._lock:
            run = self._runs.get(run_id)
            if not run:
                return None
            run.cancel_event.set()
            if run.status in ("pending", "running"):
                run.status = "cancelling"
            active_uids = list(run.progress.get("active_uids") or [])
            snapshot = run.to_dict()

        self._emit("task_update", snapshot)

        if force_stop_containers and active_uids:
            self._cleanup_uids(active_uids)

        return self.get_run(run_id)

    def _cleanup_uids(self, uids: List[str]) -> None:
        mgr = RedroidManager()
        scrcpy_mgr = ScrcpyManager()
        for uid in uids:
            try:
                inst = RedroidRepository.get_by_account_uid(uid)
                if inst:
                    try:
                        scrcpy_mgr.close_scrcpy(inst.adb_port)
                    except Exception:
                        pass
                    try:
                        mgr.stop_instance(inst.container_name)
                    except Exception:
                        pass
            except Exception as e:
                logger.warning(f"Cleanup container error for UID {uid}: {e}")
            try:
                for p in ProxyRepository.list_all(status="working"):
                    if p.assigned_account_uid == uid and p.id is not None:
                        ProxyRepository.release_proxy_by_id(p.id)
            except Exception as e:
                logger.warning(f"Cleanup proxy error for UID {uid}: {e}")

    def cancel_all(self, force_stop_containers: bool = True) -> int:
        with self._lock:
            active_ids = [
                rid for rid, r in self._runs.items() if r.status in ("pending", "running", "cancelling")
            ]
        for rid in active_ids:
            self.cancel_run(rid, force_stop_containers=force_stop_containers)
        return len(active_ids)


task_manager = BackgroundTaskManager()
