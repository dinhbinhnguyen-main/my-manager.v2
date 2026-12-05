"""SSE Event Bus bridging BackgroundTaskManager and log streams to FastAPI StreamingResponse."""

import json
import time
import logging
import asyncio
import threading
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Dict, Set

from src.automation.task_manager import task_manager, get_run_context


class SSELogHandler(logging.Handler):
    """Forwards Python logger records under `src` to SSE clients with run_id/uid context."""

    def __init__(self, bus: "SSEEventBus") -> None:
        super().__init__(level=logging.INFO)
        self._bus = bus

    def emit(self, record: logging.LogRecord) -> None:
        try:
            run_id, uid = get_run_context()
            msg = record.getMessage()
            self._bus.publish(
                "log_line",
                {
                    "run_id": run_id,
                    "level": record.levelname.lower(),
                    "uid": uid,
                    "logger": record.name,
                    "message": msg,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
        except Exception:
            pass


class SSEEventBus:
    """Thread-safe pub/sub bus delivering events from worker threads to asyncio SSE clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: Set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
        self._attached = False
        self._log_handler: SSELogHandler | None = None

    def attach(self) -> None:
        with self._lock:
            if not self._attached:
                task_manager.subscribe(self.publish)
                self._log_handler = SSELogHandler(self)
                logging.getLogger("src").addHandler(self._log_handler)
                self._attached = True

    def detach(self) -> None:
        with self._lock:
            if self._attached:
                task_manager.unsubscribe(self.publish)
                if self._log_handler:
                    logging.getLogger("src").removeHandler(self._log_handler)
                    self._log_handler = None
                self._attached = False

    def publish(self, event_type: str, data: Dict[str, Any]) -> None:
        payload = {"event": event_type, "data": data, "ts": time.time()}
        with self._lock:
            subs = list(self._subscribers)
        for loop, q in subs:
            try:
                loop.call_soon_threadsafe(q.put_nowait, payload)
            except Exception:
                pass

    async def stream(self, heartbeat_seconds: float = 15.0) -> AsyncGenerator[str, None]:
        self.attach()
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=256)
        entry = (loop, q)
        with self._lock:
            self._subscribers.add(entry)
        try:
            # Send initial connected snapshot
            init_data = json.dumps({"runs": task_manager.list_runs()[:20]}, ensure_ascii=False)
            yield f"event: connected\ndata: {init_data}\n\n"
            while True:
                try:
                    item = await asyncio.wait_for(q.get(), timeout=heartbeat_seconds)
                    ev = item["event"]
                    data_str = json.dumps(item["data"], ensure_ascii=False, default=str)
                    yield f"event: {ev}\ndata: {data_str}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            with self._lock:
                self._subscribers.discard(entry)


event_bus = SSEEventBus()
