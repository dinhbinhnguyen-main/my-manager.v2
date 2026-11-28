#!/usr/bin/env python3
"""
Launch Redroid Containers and Scrcpy by Account Rotation Group.

Workflow:
1. Partitions database accounts into 7 deterministic groups corresponding to the 7 weekdays (Monday -> Sunday).
2. Determines target day's group (default: today's weekday, or specified via --day).
3. Concurrency dynamically adapts to the count of proxies with status = 'available' in the database.
4. Each worker thread:
   - Leases (acquires) an available proxy.
   - Starts or creates the Redroid container bound to that proxy.
   - Launches Scrcpy GUI window (and optionally opens the Facebook app).
   - Monitors and waits for user to close the Scrcpy window.
   - Upon closure: Automatically stops the container, releases the proxy back to 'available',
     and immediately starts the next account in the queue.

Usage:
  python scripts/run_group_scrcpy.py --dry-run
  python scripts/run_group_scrcpy.py --day monday
  python scripts/run_group_scrcpy.py --day 2
  python scripts/run_group_scrcpy.py --day today --max-concurrency 2
"""

import os
import sys
import time
import signal
import queue
import logging
import threading
from pathlib import Path
from typing import Optional, List, Dict, Any

# Add project root directory to sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import typer
from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.progress import (
    Progress,
    SpinnerColumn,
    TextColumn,
    BarColumn,
    TaskProgressColumn,
    MofNCompleteColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)

from src.core.logger import setup_logging
from src.core.constants import MAX_CONCURRENT_REDROID_CONTAINERS
from src.core.models import Account, Proxy, ProxyStatus
from src.db.database import init_db
from src.db.repository import (
    AccountRepository,
    ProxyRepository,
    RedroidRepository,
)
from src.automation.daily_rotation import (
    parse_target_weekday,
    partition_accounts_by_weekday,
    WEEKDAY_LABELS,
)
from src.redroid.manager import RedroidManager
from src.redroid.scrcpy_manager import ScrcpyManager
from src.redroid.proxy_configurator import ContainerProxyConfigurator
from src.automation.base_automator import BaseAutomator

setup_logging()
init_db()

logger = logging.getLogger(__name__)
console = Console()

app = typer.Typer(help="Launch Redroid containers & Scrcpy by group with dynamic proxy concurrency")

# Global stop event and state tracker for graceful shutdown
stop_event = threading.Event()
active_workers_lock = threading.Lock()
active_instances: Dict[str, Dict[str, Any]] = {}


def handle_sigint(sig, frame):
    """Graceful interrupt handler to clean up open Scrcpy windows, containers, and proxy leases."""
    console.print("\n[bold red]🛑 Interrupt signal (Ctrl+C) received. Stopping active instances and releasing resources...[/bold red]")
    stop_event.set()
    with active_workers_lock:
        for uid, info in list(active_instances.items()):
            try:
                scrcpy_mgr: ScrcpyManager = info.get("scrcpy_mgr")
                adb_port = info.get("adb_port")
                if scrcpy_mgr and adb_port:
                    scrcpy_mgr.close_scrcpy(adb_port)
            except Exception:
                pass
            try:
                redroid_mgr: RedroidManager = info.get("redroid_mgr")
                c_name = info.get("container_name")
                if redroid_mgr and c_name:
                    redroid_mgr.stop_instance(c_name)
            except Exception:
                pass
            try:
                proxy_id = info.get("proxy_id")
                if proxy_id:
                    ProxyRepository.release_proxy_by_id(proxy_id)
            except Exception:
                pass
    sys.exit(0)


signal.signal(signal.SIGINT, handle_sigint)


def get_available_proxies() -> List[Proxy]:
    """Retrieves proxies from database that are currently unassigned and marked 'available'."""
    all_proxies = ProxyRepository.list_all()
    available: List[Proxy] = []
    for p in all_proxies:
        st = p.status.value if hasattr(p.status, "value") else str(p.status)
        if st.lower() == "available" and not p.assigned_account_uid:
            available.append(p)
    return available


def run_account_scrcpy_session(
    acc: Account,
    day_name: str,
    worker_id: int,
    progress: Progress,
    worker_task_id: int,
    open_fb: bool = True,
    redroid_mgr: Optional[RedroidManager] = None,
    scrcpy_mgr: Optional[ScrcpyManager] = None,
) -> bool:
    """
    Executes a single account lifecycle:
    1. Acquires an available proxy lease from database.
    2. Starts/Provisions the Redroid container and configures Android proxy.
    3. Launches Scrcpy GUI window and optionally opens Facebook app.
    4. Blocks until user closes Scrcpy window.
    5. Clean up: Stops container and releases proxy back to 'available'.
    """
    uid = acc.uid
    account_name = acc.username or "No Name"
    if not redroid_mgr:
        redroid_mgr = RedroidManager()
    if not scrcpy_mgr:
        scrcpy_mgr = ScrcpyManager()

    progress.console.print(f"\n[bold cyan]━━━━━━━━━━━━━ [START] UID: {uid} ({account_name}) [Worker #{worker_id}] ━━━━━━━━━━━━━[/bold cyan]")
    progress.update(
        worker_task_id,
        description=f"[yellow]Worker #{worker_id}: Acquiring proxy for UID {uid}...[/yellow]",
    )

    proxy: Optional[Proxy] = None
    redroid_inst = None
    proc = None

    try:
        if stop_event.is_set():
            return False

        # 1. Acquire available proxy
        max_proxy_wait = 60
        wait_start = time.time()
        while time.time() - wait_start < max_proxy_wait:
            if stop_event.is_set():
                return False
            proxy = ProxyRepository.acquire_available_proxy(uid)
            if proxy:
                break
            time.sleep(2.0)

        if not proxy:
            progress.console.print(f"[bold red]❌ UID {uid}: Failed to acquire available proxy after {max_proxy_wait}s. Skipping.[/bold red]")
            return False

        proxy_label = proxy.name or (proxy.url[:40] + "..." if len(proxy.url) > 40 else proxy.url)
        progress.console.print(f"[green]✔ UID {uid}: Leased Proxy #{proxy.id} ({proxy_label})[/green]")

        with active_workers_lock:
            active_instances[uid] = {
                "proxy_id": proxy.id,
                "redroid_mgr": redroid_mgr,
                "scrcpy_mgr": scrcpy_mgr,
            }

        if stop_event.is_set():
            return False

        # 2. Start or Provision Redroid Container
        progress.update(
            worker_task_id,
            description=f"[cyan]Worker #{worker_id}: Booting container for UID {uid}...[/cyan]",
        )
        redroid_inst = RedroidRepository.get_by_account_uid(uid)
        if not redroid_inst:
            progress.console.print(f"[cyan]📦 UID {uid}: Container not found. Auto-provisioning new Redroid container...[/cyan]")
            redroid_inst = redroid_mgr.create_instance(account_uid=uid, proxy_url=proxy.url, use_proxy=True)
            AccountRepository.bind_container(uid, redroid_inst.container_id, redroid_inst.device_profile_id or "")
        else:
            live_status = redroid_mgr.get_live_docker_status(redroid_inst.container_name)
            if live_status == "running":
                progress.console.print(f"[cyan]📦 Container '{redroid_inst.container_name}' already running. Reapplying proxy...[/cyan]")
                ContainerProxyConfigurator.configure_proxy_for_container(redroid_inst.container_name, proxy.url)
            elif live_status == "stopped":
                progress.console.print(f"[cyan]📦 Container '{redroid_inst.container_name}' stopped. Starting container...[/cyan]")
                redroid_mgr.start_instance(redroid_inst.container_name, proxy_url=proxy.url, use_proxy=True)
            else:  # not_found in Docker
                progress.console.print(f"[yellow]📦 Container '{redroid_inst.container_name}' missing from Docker. Recreating...[/yellow]")
                redroid_inst = redroid_mgr.create_instance(account_uid=uid, proxy_url=proxy.url, use_proxy=True)
                AccountRepository.bind_container(uid, redroid_inst.container_id, redroid_inst.device_profile_id or "")

        with active_workers_lock:
            active_instances[uid]["container_name"] = redroid_inst.container_name
            active_instances[uid]["adb_port"] = redroid_inst.adb_port

        adb_port = redroid_inst.adb_port
        progress.console.print(f"[green]✔ Container ready on ADB port {adb_port}.[/green]")

        # 3. Launch Facebook App if requested
        if open_fb and not stop_event.is_set():
            progress.update(
                worker_task_id,
                description=f"[cyan]Worker #{worker_id}: Launching Facebook app for UID {uid}...[/cyan]",
            )
            progress.console.print(f"[dim cyan]🚀 Launching Facebook app on port {adb_port}...[/dim cyan]")
            try:
                automator = BaseAutomator(adb_port=adb_port)
                if automator.initialize():
                    automator.open_facebook_app(deeplink="fb://feed", max_attempts=3)
                    automator.close()
            except Exception as e:
                progress.console.print(f"[dim yellow]Notice during Facebook app launch: {e}[/dim yellow]")

        if stop_event.is_set():
            return False

        # 4. Launch Scrcpy GUI Window
        title = f"Redroid [{uid}] {account_name} (Port {adb_port}) - {day_name}"
        progress.console.print(f"[bold green]🖥️ Opening Scrcpy window for UID {uid} ('{title}')...[/bold green]")
        proc = scrcpy_mgr.open_scrcpy_process(adb_port, window_title=title, force_reopen=True)

        if not proc and not scrcpy_mgr.get_running_scrcpy_pids().get(adb_port):
            progress.console.print(f"[bold red]❌ Failed to start Scrcpy for port {adb_port}![/bold red]")
            return False

        # 5. Monitor and wait for user to close Scrcpy window
        progress.update(
            worker_task_id,
            description=f"[bold green]Worker #{worker_id}: Active on UID {uid} (Port {adb_port} - Scrcpy open)[/bold green]",
        )
        progress.console.print(
            f"[bold yellow]👉 Scrcpy window active for UID {uid}.\n"
            f"   (Perform your actions on screen. When you CLOSE the Scrcpy window, "
            f"the container will stop, proxy will release, and next UID will start!)[/bold yellow]"
        )
        scrcpy_mgr.wait_for_scrcpy_close(adb_port, proc=proc)
        progress.console.print(f"[bold green]✔ Scrcpy window closed for UID {uid}.[/bold green]")
        return True

    except Exception as e:
        progress.console.print(f"[bold red]❌ Error during session for UID {uid}: {e}[/bold red]")
        logger.exception(f"Error executing Scrcpy session for UID {uid}")
        return False

    finally:
        # 6. Resource cleanup: Stop container & release proxy lease
        progress.update(
            worker_task_id,
            description=f"[yellow]Worker #{worker_id}: Stopping container & releasing proxy...[/yellow]",
        )
        if redroid_inst:
            progress.console.print(f"[yellow]⏹ Stopping container '{redroid_inst.container_name}' to free host resources...[/yellow]")
            try:
                redroid_mgr.stop_instance(redroid_inst.container_name)
            except Exception as se:
                logger.warning(f"Error stopping container: {se}")

        if proxy and proxy.id:
            progress.console.print(f"[dim green]🔄 Releasing Proxy #{proxy.id} back to 'available' pool...[/dim green]")
            try:
                ProxyRepository.release_proxy_by_id(proxy.id)
            except Exception as pe:
                logger.warning(f"Error releasing proxy lease: {pe}")

        with active_workers_lock:
            active_instances.pop(uid, None)

        progress.update(
            worker_task_id,
            description=f"[dim]Worker #{worker_id}: Idle (Waiting for next account)[/dim]",
        )


@app.command()
def main(
    day: Optional[str] = typer.Option(
        None,
        "--day",
        "-d",
        help="Target weekday (e.g., 'monday', 'tuesday', '2', '3', ..., 'cn', 'today'). Default: current day",
    ),
    group_id: int = typer.Option(
        0,
        "--group-id",
        "-g",
        help="Account group_id in database (default: 0)",
    ),
    status: str = typer.Option(
        "live",
        "--status",
        "-s",
        help="Filter account status (live, idle, all. Default: live)",
    ),
    max_concurrency: Optional[int] = typer.Option(
        None,
        "--max-concurrency",
        "-m",
        help="Upper limit for concurrency (defaults to count of available proxies)",
    ),
    open_app: bool = typer.Option(
        True,
        "--open-app/--no-app",
        help="Automatically launch Facebook app upon container boot (Default: True)",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Preview account partition, target group, and available proxies without running containers",
    ),
    list_uids: bool = typer.Option(
        False,
        "--list-uids",
        "-l",
        help="Print list of account UIDs partitioned by weekday and exit",
    ),
):
    """
    Launch Redroid containers & Scrcpy by account group with dynamic proxy concurrency.
    """
    # 1. Parse target weekday and partition accounts
    raw_day_specified = day is not None and str(day).strip() != ""
    day_idx = parse_target_weekday(day)
    vi_label, en_label = WEEKDAY_LABELS.get(day_idx, ("Unknown", "Unknown"))
    day_name = f"{en_label} ({vi_label})"

    console.print(f"[bold cyan]🔍 Partitioning accounts (group_id = {group_id}, status = '{status}')...[/bold cyan]")
    buckets = partition_accounts_by_weekday(group_id=group_id, status_filter=status)
    group_accounts = buckets.get(day_idx, [])

    # If --list-uids is requested, print the account list by day and exit immediately
    if list_uids:
        if raw_day_specified:
            # Print UIDs specifically for the specified weekday
            console.print(f"\n[bold green]📅 Account Roster for {day_name} (Total: {len(group_accounts)} accounts):[/bold green]")
            table = Table(title=f"UID List: {day_name}", show_lines=True)
            table.add_column("#", justify="center", style="dim", width=4)
            table.add_column("UID", style="bold cyan", width=18)
            table.add_column("Account Name", style="white")
            table.add_column("Status", style="green", width=12)

            for idx, acc in enumerate(group_accounts, 1):
                st = acc.status.value if hasattr(acc.status, "value") else str(acc.status)
                table.add_row(str(idx), acc.uid, acc.username or "N/A", st)
            console.print(table)

            if group_accounts:
                uids_csv = ",".join(a.uid for a in group_accounts)
                console.print(f"\n[bold white]Comma-separated UIDs ({len(group_accounts)}):[/bold white]\n[cyan]{uids_csv}[/cyan]")
        else:
            # Print full 7-day schedule breakdown
            total_all = sum(len(b) for b in buckets.values())
            console.print(f"\n[bold green]📅 7-Day Account Schedule Overview (Total: {total_all} accounts, Group ID: {group_id}):[/bold green]")

            overview_table = Table(title="🗓️ 7-Day Distribution Overview", show_lines=True)
            overview_table.add_column("Day Index", justify="center", style="dim", width=10)
            overview_table.add_column("Weekday", style="bold cyan", width=20)
            overview_table.add_column("Count", justify="right", style="bold green", width=10)
            overview_table.add_column("Sample UIDs (First 3)", style="white")

            for d in range(7):
                vi, en = WEEKDAY_LABELS[d]
                d_accs = buckets.get(d, [])
                sample = ", ".join(a.uid for a in d_accs[:3])
                if len(d_accs) > 3:
                    sample += f" (+{len(d_accs) - 3} more)"
                overview_table.add_row(f"Day {d}", f"{en} ({vi})", f"{len(d_accs)}", sample)
            console.print(overview_table)

            # Detailed table and comma-separated string for each day
            for d in range(7):
                vi, en = WEEKDAY_LABELS[d]
                d_name = f"{en} ({vi})"
                d_accs = buckets.get(d, [])

                console.print(f"\n[bold cyan]━━━━━━━━━━━━━ {d_name} (Total: {len(d_accs)}) ━━━━━━━━━━━━━[/bold cyan]")
                day_table = Table(show_lines=True)
                day_table.add_column("#", justify="center", style="dim", width=4)
                day_table.add_column("UID", style="bold cyan", width=18)
                day_table.add_column("Account Name", style="white")
                day_table.add_column("Status", style="green", width=12)

                for idx, acc in enumerate(d_accs, 1):
                    st = acc.status.value if hasattr(acc.status, "value") else str(acc.status)
                    day_table.add_row(str(idx), acc.uid, acc.username or "N/A", st)
                console.print(day_table)

                if d_accs:
                    uids_csv = ",".join(a.uid for a in d_accs)
                    console.print(f"[bold dim]Comma-separated UIDs ({d_name}):[/bold dim]\n[cyan]{uids_csv}[/cyan]")
        return

    # 2. Check currently available proxies
    available_proxies = get_available_proxies()
    avail_count = len(available_proxies)

    # 3. Compute concurrency based on available proxies
    if max_concurrency and max_concurrency > 0:
        concurrency = min(avail_count, max_concurrency)
    else:
        concurrency = avail_count

    # Enforce safe container limit to prevent host system exhaustion
    if concurrency > MAX_CONCURRENT_REDROID_CONTAINERS:
        console.print(
            f"[yellow]⚠️ Available proxies ({concurrency}) exceed safe hardware container limit ({MAX_CONCURRENT_REDROID_CONTAINERS}). "
            f"Capping concurrency at {MAX_CONCURRENT_REDROID_CONTAINERS}.[/yellow]"
        )
        concurrency = MAX_CONCURRENT_REDROID_CONTAINERS

    # 4. Display Plan Summary Table
    summary_table = Table(title=f"📋 Execution Plan: {day_name} (Group ID: {group_id})", show_lines=True)
    summary_table.add_column("Parameter", style="bold cyan")
    summary_table.add_column("Value", style="white")

    summary_table.add_row("Target Weekday", f"[bold green]{day_name}[/bold green]")
    summary_table.add_row("Total Accounts in Group", f"[bold yellow]{len(group_accounts)}[/bold yellow] accounts")
    summary_table.add_row("Available Proxies Count", f"[bold green]{avail_count}[/bold green] proxy URL(s)")
    summary_table.add_row("Effective Concurrency", f"[bold magenta]{concurrency}[/bold magenta] parallel worker(s)")
    summary_table.add_row("Auto-Launch Facebook App", "Enabled" if open_app else "Disabled")
    console.print(summary_table)

    if dry_run:
        console.print(f"\n[bold yellow]🔍 [DRY RUN] Accounts assigned to {day_name}:[/bold yellow]")
        roster_table = Table(show_lines=True)
        roster_table.add_column("#", justify="center", style="dim")
        roster_table.add_column("UID", style="cyan")
        roster_table.add_column("Account Name", style="white")
        roster_table.add_column("Status", style="green")

        for idx, acc in enumerate(group_accounts, 1):
            status_str = acc.status.value if hasattr(acc.status, "value") else str(acc.status)
            roster_table.add_row(str(idx), acc.uid, acc.username or "N/A", status_str)
        console.print(roster_table)

        console.print("\n[bold green]Available Proxies in Pool:[/bold green]")
        if available_proxies:
            for p in available_proxies:
                console.print(f"  • ID #{p.id} | Name: {p.name or 'N/A'} | URL: {p.url[:50]}...")
        else:
            console.print("  [yellow](None available currently)[/yellow]")
        return

    if not group_accounts:
        console.print(f"[bold yellow]⚠️ No accounts found in group {day_name} with status = '{status}'. Exiting.[/bold yellow]")
        return

    if concurrency <= 0:
        console.print(
            "[bold red]❌ No proxies with status = 'available' found in database!\n"
            "   Concurrency strictly depends on available proxies; cannot launch workers.\n"
            "   Tips: Check proxy list: python main-cli.py proxy list\n"
            "         Or reset proxy status: python main-cli.py proxy set-status <id> available[/bold red]"
        )
        return

    # 5. Populate account queue and start ThreadPool with live Rich Progress UI
    acc_queue: queue.Queue = queue.Queue()
    for acc in group_accounts:
        acc_queue.put(acc)

    redroid_mgr = RedroidManager()
    scrcpy_mgr = ScrcpyManager()
    total_tasks = len(group_accounts)

    console.print(
        f"\n[bold green]🚀 Commencing execution of {total_tasks} account(s) for {day_name} "
        f"with Concurrency = {concurrency} (bound to {avail_count} available proxy URL(s))...[/bold green]\n"
    )

    # Initialize intuitive Rich Progress display
    progress = Progress(
        SpinnerColumn(),
        TextColumn("[bold cyan]{task.description}[/bold cyan]"),
        BarColumn(bar_width=36, style="grey37", complete_style="bold green"),
        MofNCompleteColumn(),
        TaskProgressColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
        console=console,
        transient=False,
    )

    with progress:
        # Main overall progress bar
        main_task_id = progress.add_task(
            f"Overall Progress [{en_label}]",
            total=total_tasks,
        )

        # Individual worker status indicators
        worker_task_ids: Dict[int, int] = {}
        for wid in range(1, concurrency + 1):
            worker_task_ids[wid] = progress.add_task(
                f"[dim]Worker #{wid}: Initializing...[/dim]",
                total=None,
            )

        def worker_loop(wid: int):
            while not stop_event.is_set():
                try:
                    account: Account = acc_queue.get_nowait()
                except queue.Empty:
                    break

                try:
                    run_account_scrcpy_session(
                        acc=account,
                        day_name=day_name,
                        worker_id=wid,
                        progress=progress,
                        worker_task_id=worker_task_ids[wid],
                        open_fb=open_app,
                        redroid_mgr=redroid_mgr,
                        scrcpy_mgr=scrcpy_mgr,
                    )
                except Exception as e:
                    progress.console.print(f"[bold red]Worker #{wid} encountered an exception on UID {account.uid}: {e}[/bold red]")
                finally:
                    progress.advance(main_task_id, 1)
                    acc_queue.task_done()

            progress.update(
                worker_task_ids[wid],
                description=f"[bold dim]Worker #{wid}: Completed / Idle[/bold dim]",
            )

        threads: List[threading.Thread] = []
        for wid in range(1, concurrency + 1):
            t = threading.Thread(target=worker_loop, args=(wid,), daemon=True)
            t.start()
            threads.append(t)

        try:
            while any(t.is_alive() for t in threads):
                time.sleep(0.5)
        except KeyboardInterrupt:
            handle_sigint(None, None)

    console.print(f"\n[bold green]🎉 All {total_tasks} account(s) in group {day_name} have completed![/bold green]")


if __name__ == "__main__":
    app()
