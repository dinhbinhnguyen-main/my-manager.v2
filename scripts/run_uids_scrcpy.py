#!/usr/bin/env python3
"""Launch Redroid Containers and Scrcpy for a specific list of UIDs."""

import queue
import signal
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import typer
from rich.console import Console
from rich.table import Table

from src.automation.base_automator import BaseAutomator
from src.automation.session_runner import (
    acquire_proxy_with_cancel,
    ensure_container_running,
    is_cancelled,
    release_session_resources,
    sleep_interruptible,
)
from src.core.constants import FB_KATANA_PACKAGE, MAX_CONCURRENT_REDROID_CONTAINERS
from src.core.logger import setup_logging
from src.db.database import init_db
from src.db.repository import AccountRepository, ProxyRepository, RedroidRepository
from src.redroid.manager import RedroidManager
from src.redroid.scrcpy_manager import ScrcpyManager

setup_logging()
init_db()

console = Console()
app = typer.Typer(help="Launch Redroid containers & Scrcpy for a specific list of UIDs.")


def _parse_uid_list(uids: Optional[str], uid_file: Optional[Path]) -> List[str]:
    result: List[str] = []
    seen = set()

    def _add(raw: str) -> None:
        clean = raw.strip().strip('"').strip("'")
        if clean and clean not in seen:
            seen.add(clean)
            result.append(clean)

    if uids:
        for item in uids.split(","):
            _add(item)

    if uid_file:
        if not uid_file.exists():
            raise FileNotFoundError(f"UID file not found: {uid_file}")
        for line in uid_file.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            for item in line.split(","):
                _add(item)

    return result


def _container_exists(manager: RedroidManager, uid: str) -> Optional[str]:
    """Return container_name if both DB record and Docker container exist, else None."""
    inst = RedroidRepository.get_by_account_uid(uid)
    if not inst:
        return None
    if manager.get_live_docker_status(inst.container_name) == "not_found":
        return None
    return inst.container_name


@app.command()
def main(
    uids: Optional[str] = typer.Option(None, "--uids", "-u", help="Comma-separated list of UIDs (e.g. '6159990001,6159990002')"),
    uid_file: Optional[Path] = typer.Option(None, "--file", "-f", help="Text file containing UIDs (one per line or comma-separated)"),
    concurrency: Optional[int] = typer.Option(None, "--concurrency", "-c", help="Max concurrent containers/Scrcpy windows"),
    open_app: bool = typer.Option(True, "--open-app/--no-app", help="Automatically launch Facebook app upon boot"),
    no_proxy: bool = typer.Option(False, "--no-proxy", help="Run without proxy (not recommended)"),
    auto_stop: bool = typer.Option(True, "--auto-stop/--keep-running", help="Stop container when its Scrcpy window closes"),
    skip_missing: bool = typer.Option(
        True,
        "--skip-missing/--create-missing",
        help="Skip UIDs whose Redroid container does not exist (default: skip)",
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview target UIDs and concurrency without starting containers"),
):
    """Start Redroid container(s) & Scrcpy for the specified UIDs."""
    try:
        target_uids = _parse_uid_list(uids, uid_file)
    except FileNotFoundError as e:
        console.print(f"[bold red]{e}[/bold red]")
        raise typer.Exit(code=1)

    if not target_uids:
        console.print("[bold red]Please provide --uids 'uid1,uid2,...' or --file path/to/uids.txt[/bold red]")
        raise typer.Exit(code=1)

    manager = RedroidManager()
    skipped_uids: List[str] = []
    runnable_uids: List[str] = []
    container_map = {}

    for uid in target_uids:
        c_name = _container_exists(manager, uid)
        container_map[uid] = c_name
        if skip_missing and not c_name:
            skipped_uids.append(uid)
        else:
            runnable_uids.append(uid)

    use_proxy = not no_proxy
    avail_proxies = ProxyRepository.list_all(status="available") if use_proxy else []

    hard_cap = concurrency if (concurrency and concurrency > 0) else MAX_CONCURRENT_REDROID_CONTAINERS
    uid_count = len(runnable_uids)
    if use_proxy:
        effective_concurrency = max(1, min(len(avail_proxies), hard_cap, uid_count)) if (avail_proxies and uid_count) else 0
    else:
        effective_concurrency = max(1, min(hard_cap, uid_count)) if uid_count else 0

    if dry_run:
        table = Table(title=f"Execution Plan ({len(target_uids)} UIDs)", show_lines=True)
        table.add_column("#", justify="center", style="dim", width=4)
        table.add_column("UID", style="bold cyan")
        table.add_column("Account Name")
        table.add_column("Status", style="green")
        table.add_column("Container", style="magenta")
        for idx, uid in enumerate(target_uids, 1):
            acc = AccountRepository.get_by_uid(uid)
            name = (acc.username or "N/A") if acc else "Not in DB"
            st = (acc.status.value if hasattr(acc.status, "value") else str(acc.status)) if acc else "unknown"
            c_name = container_map.get(uid)
            c_label = c_name if c_name else ("[yellow]MISSING (skip)[/yellow]" if skip_missing else "[cyan]MISSING (will create)[/cyan]")
            table.add_row(str(idx), uid, name, st, c_label)
        console.print(table)
        proxy_info = f"Available proxies: {len(avail_proxies)} | " if use_proxy else "No-proxy mode | "
        console.print(f"[green]{proxy_info}Effective concurrency: {effective_concurrency} | Runnable: {uid_count} | Skipped: {len(skipped_uids)}[/green]")
        return

    for uid in skipped_uids:
        console.print(f"[yellow][{uid}] Container does not exist -> skipped (--skip-missing).[/yellow]")

    if not runnable_uids:
        console.print("[yellow]No runnable UIDs remaining after filtering missing containers.[/yellow]")
        return

    if use_proxy and not avail_proxies:
        console.print("[bold red]No available proxies in pool (status='available'). Use --no-proxy to bypass.[/bold red]")
        raise typer.Exit(code=1)

    cancel_event = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: cancel_event.set())

    work_q: queue.Queue[str] = queue.Queue()
    for uid in runnable_uids:
        work_q.put(uid)

    lock = threading.Lock()
    stats = {"total": len(target_uids), "completed": 0, "failed": 0, "skipped": len(skipped_uids)}
    scrcpy_mgr = ScrcpyManager()

    console.print(
        f"[bold green]🚀 Starting Redroid & Scrcpy for {len(runnable_uids)} UID(s) "
        f"(skipped={len(skipped_uids)}, concurrency={effective_concurrency}, use_proxy={use_proxy})...[/bold green]"
    )

    def _worker() -> None:
        while not is_cancelled(cancel_event):
            try:
                uid = work_q.get_nowait()
            except queue.Empty:
                break

            proxy = None
            inst = None
            try:
                if use_proxy:
                    console.print(f"[cyan][{uid}] Acquiring proxy...[/cyan]")
                    proxy, was_cancelled, err = acquire_proxy_with_cancel(
                        uid=uid, require_proxy=True, max_wait_sec=90.0, cancel_event=cancel_event
                    )
                    if was_cancelled:
                        break
                    if not proxy:
                        console.print(f"[red][{uid}] Failed to acquire proxy: {err}[/red]")
                        with lock:
                            stats["failed"] += 1
                        continue

                console.print(f"[cyan][{uid}] Starting Redroid container...[/cyan]")
                inst = ensure_container_running(
                    uid=uid,
                    proxy_url=proxy.url if proxy else None,
                    use_proxy=use_proxy,
                    manager=manager,
                    proxy=proxy,
                    cancel_event=cancel_event,
                )

                if open_app and not is_cancelled(cancel_event):
                    try:
                        automator = BaseAutomator(adb_port=inst.adb_port)
                        if automator.initialize():
                            automator.launch_app(FB_KATANA_PACKAGE)
                            automator.close()
                    except Exception:
                        pass

                if not is_cancelled(cancel_event):
                    title = f"Redroid [UID: {uid}] (Port: {inst.adb_port})"
                    console.print(f"[green][{uid}] Opening Scrcpy on port {inst.adb_port}... (close window to continue/exit)[/green]")
                    proc = scrcpy_mgr.open_scrcpy_process(adb_port=inst.adb_port, window_title=title)
                    if proc is not None:
                        while proc.poll() is None and not is_cancelled(cancel_event):
                            sleep_interruptible(0.5, cancel_event)
                    with lock:
                        stats["completed"] += 1
            except Exception as e:
                console.print(f"[red][{uid}] Error: {e}[/red]")
                with lock:
                    stats["failed"] += 1
            finally:
                release_session_resources(
                    uid=uid,
                    container_target=inst.container_name if inst else None,
                    proxy=proxy,
                    stop_container=bool(auto_stop and inst),
                    manager=manager,
                    scrcpy_mgr=scrcpy_mgr,
                    close_scrcpy_port=inst.adb_port if inst else None,
                )
                work_q.task_done()

    with ThreadPoolExecutor(max_workers=effective_concurrency) as pool:
        futures = [pool.submit(_worker) for _ in range(effective_concurrency)]
        for f in futures:
            f.result()

    console.print(
        f"[bold green]🎉 Done: total={stats['total']}, completed={stats['completed']}, "
        f"skipped={stats['skipped']}, failed={stats['failed']}, cancelled={is_cancelled(cancel_event)}[/bold green]"
    )


if __name__ == "__main__":
    app()
