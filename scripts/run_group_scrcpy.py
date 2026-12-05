#!/usr/bin/env python3
"""Launch Redroid Containers and Scrcpy by Account Rotation Group."""

import signal
import sys
import threading
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import typer
from rich.console import Console
from rich.table import Table

from src.automation.daily_rotation import (
    WEEKDAY_LABELS,
    parse_target_weekday,
    partition_accounts_by_weekday,
)
from src.automation.execution_service import run_group_scrcpy_queue
from src.core.constants import MAX_CONCURRENT_REDROID_CONTAINERS
from src.core.logger import setup_logging
from src.db.database import init_db
from src.db.repository import ProxyRepository

setup_logging()
init_db()

console = Console()
app = typer.Typer(help="Launch Redroid containers & Scrcpy by account rotation group.")


@app.command()
def main(
    day: Optional[str] = typer.Option(None, "--day", "-d", help="Target weekday ('monday', '2', 'today'). Default: today"),
    group_id: int = typer.Option(0, "--group-id", "-g", help="Account group_id in database (default: 0)"),
    status: str = typer.Option("live", "--status", "-s", help="Filter account status (live, idle, all. Default: live)"),
    max_concurrency: Optional[int] = typer.Option(None, "--max-concurrency", "-m", help="Upper limit for concurrency"),
    open_app: bool = typer.Option(True, "--open-app/--no-app", help="Automatically launch Facebook app upon boot"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview account partition and available proxies without running"),
    list_uids: bool = typer.Option(False, "--list-uids", "-l", help="Print account UIDs partitioned by weekday and exit"),
):
    raw_day_specified = day is not None and str(day).strip() != ""
    day_idx = parse_target_weekday(day)
    day_name = WEEKDAY_LABELS.get(day_idx, "Unknown")

    buckets = partition_accounts_by_weekday(group_id=group_id, status_filter=status)
    group_accounts = buckets.get(day_idx, [])

    if list_uids:
        if raw_day_specified:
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
                console.print(f"[cyan]{','.join(a.uid for a in group_accounts)}[/cyan]")
        else:
            overview = Table(title="🗓️ 7-Day Distribution Overview", show_lines=True)
            overview.add_column("Day", style="bold cyan")
            overview.add_column("Count", justify="right", style="bold green")
            overview.add_column("Sample UIDs")
            for d in range(7):
                d_accs = buckets.get(d, [])
                overview.add_row(WEEKDAY_LABELS[d], str(len(d_accs)), ", ".join(a.uid for a in d_accs[:3]))
            console.print(overview)
        return

    avail_proxies = ProxyRepository.list_all(status="available")
    avail_count = len(avail_proxies)
    concurrency = min(avail_count, max_concurrency) if (max_concurrency and max_concurrency > 0) else avail_count
    concurrency = min(concurrency, MAX_CONCURRENT_REDROID_CONTAINERS)

    if dry_run:
        table = Table(title=f"Execution Plan: {day_name} (Group {group_id})", show_lines=True)
        table.add_column("UID", style="cyan")
        table.add_column("Name")
        table.add_column("Status", style="green")
        for acc in group_accounts:
            st = acc.status.value if hasattr(acc.status, "value") else str(acc.status)
            table.add_row(acc.uid, acc.username or "N/A", st)
        console.print(table)
        console.print(f"[green]Available proxies: {avail_count} | Effective concurrency: {concurrency}[/green]")
        return

    if not group_accounts:
        console.print(f"[yellow]No accounts found in {day_name} with status='{status}'.[/yellow]")
        return

    cancel_event = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: cancel_event.set())

    console.print(f"[bold green]🚀 Running Scrcpy queue for {day_name} ({len(group_accounts)} accounts)...[/bold green]")
    res = run_group_scrcpy_queue(
        group_id=group_id,
        target_day=day,
        status_filter=status,
        max_concurrency=max_concurrency,
        open_fb=open_app,
        cancel_event=cancel_event,
        on_progress=lambda evt: console.print(f"[cyan]{evt.get('stage', '')}[/cyan] UID={evt.get('current_uid', '')} done={evt.get('completed', 0)}/{evt.get('total', 0)}"),
    )
    console.print(f"[bold green]🎉 Completed: {res}[/bold green]")


if __name__ == "__main__":
    app()
