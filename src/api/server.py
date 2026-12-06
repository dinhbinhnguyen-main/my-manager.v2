"""FastAPI Sidecar Server for my-manager.v2 Tauri v2 Desktop App."""

import os
import sys
import time
import signal
import logging
import subprocess
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles

from src.core.constants import BASE_DIR, CRM_IMAGES_DIR, DUMPS_DIR
from src.db.database import init_db
from src.db.repository import SettingRepository, recover_orphan_resources
from src.redroid.manager import RedroidManager
from src.automation.task_manager import task_manager
from src.api.events import event_bus
from src.api.routes import dashboard, accounts, devices, automation, products, settings_proxies

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if sys.platform == "darwin":
        extra_paths = [
            "/opt/homebrew/bin",
            "/opt/homebrew/sbin",
            "/usr/local/bin",
            "/Applications/Docker.app/Contents/Resources/bin",
        ]
        cur_parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
        for ep in reversed(extra_paths):
            if ep not in cur_parts and os.path.isdir(ep):
                cur_parts.insert(0, ep)
        os.environ["PATH"] = os.pathsep.join(cur_parts)

        if not os.environ.get("DOCKER_HOST") and not os.path.exists("/var/run/docker.sock"):
            import glob

            lima_candidates = glob.glob("/Volumes/*/lima-redroid") + [
                os.path.expanduser("~/.lima"),
                os.path.expanduser("~/lima-redroid"),
            ]
            for lh in lima_candidates:
                redroid_dir = os.path.join(lh, "redroid")
                if os.path.isdir(redroid_dir):
                    os.environ.setdefault("LIMA_HOME", lh)
                    os.environ["DOCKER_HOST"] = f"unix://{os.path.join(redroid_dir, 'sock', 'docker.sock')}"
                    break

    init_db()
    recover_orphan_resources(check_live_containers=False)
    # Sync REDROID_ADB_HOST setting into environment if persisted
    saved_host = SettingRepository.get("redroid_adb_host", "")
    if saved_host:
        os.environ["REDROID_ADB_HOST"] = saved_host
    event_bus.attach()
    logger.info("FastAPI Sidecar started.")
    try:
        yield
    finally:
        logger.info("FastAPI Sidecar shutting down: cancelling active tasks...")
        task_manager.cancel_all(force_stop_containers=True)
        event_bus.detach()


app = FastAPI(
    title="my-manager.v2 Sidecar API",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:1420",
        "http://127.0.0.1:1420",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "tauri://localhost",
        "http://tauri.localhost",
        "https://tauri.localhost",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Static media mounts (CRM images + UI dumps)
CRM_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
DUMPS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/media/crm-images", StaticFiles(directory=str(CRM_IMAGES_DIR)), name="crm_images")
app.mount("/media/dumps", StaticFiles(directory=str(DUMPS_DIR)), name="dumps")


_HEALTH_CACHE_TTL = 10.0
_health_cache_lock = threading.Lock()
_health_cache: dict = {"ts": 0.0, "docker": False, "redis": False}


def _probe_docker_and_redis() -> tuple[bool, bool]:
    now = time.monotonic()
    with _health_cache_lock:
        if now - _health_cache["ts"] < _HEALTH_CACHE_TTL:
            return _health_cache["docker"], _health_cache["redis"]

    docker_ok = False
    try:
        res = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=5)
        docker_ok = res.returncode == 0
    except Exception:
        docker_ok = False

    redis_ok = False
    try:
        import redis as _redis_mod
        r = _redis_mod.Redis(host="localhost", port=6379, db=0, socket_timeout=0.5)
        try:
            redis_ok = bool(r.ping())
        finally:
            r.close()
    except Exception:
        redis_ok = False

    with _health_cache_lock:
        _health_cache["ts"] = now
        _health_cache["docker"] = docker_ok
        _health_cache["redis"] = redis_ok
    return docker_ok, redis_ok


@app.get("/api/ping")
def ping():
    """Ultra-lightweight liveness endpoint for Tauri watchdog (no DB/Docker/Redis I/O)."""
    return {"ok": True}


@app.get("/api/health")
def health_check():
    db_ok = True
    try:
        SettingRepository.list_all()
    except Exception:
        db_ok = False

    docker_ok, redis_ok = _probe_docker_and_redis()

    return {
        "status": "ok" if db_ok else "degraded",
        "os": sys.platform,
        "db": db_ok,
        "docker": docker_ok,
        "redis": redis_ok,
        "active_runs": task_manager.active_count(),
    }


@app.post("/api/system/shutdown")
def system_shutdown():
    cancelled = task_manager.cancel_all(force_stop_containers=True)

    def _delayed_exit():
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Timer(0.25, _delayed_exit).start()
    return {"shutting_down": True, "cancelled_runs": cancelled}


@app.get("/api/events/stream")
async def stream_events():
    return StreamingResponse(
        event_bus.stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


app.include_router(dashboard.router)
app.include_router(accounts.router)
app.include_router(devices.router)
app.include_router(automation.router)
app.include_router(products.router)
app.include_router(settings_proxies.router)
