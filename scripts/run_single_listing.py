#!/usr/bin/env python3
"""
Standalone Runner Script for Single Listing by Property ID (or Random CRM Property).

Usage:
  # 1. Super fast: Random property + today's rotation group (completely automatic):
  python scripts/run_single_listing.py -r --auto-stop

  # 2. Preview today's plan with random property without running containers:
  python scripts/run_single_listing.py -r --dry-run

  # 3. Random property for Monday's rotation group:
  python scripts/run_single_listing.py -r -d monday --dry-run

  # 4. Run for ALL live accounts in group 0 (instead of today's partition):
  python scripts/run_single_listing.py -r --all-group --dry-run

  # 5. Using explicit Property ID:
  python scripts/run_single_listing.py -p 1234 -c 3 -m 2 --auto-stop
"""

import sys
import re
from pathlib import Path
from typing import List, Optional
from concurrent.futures import ThreadPoolExecutor

# Add project root to sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import typer
from rich.console import Console
from rich.table import Table

from src.core.logger import setup_logging
from src.db.database import init_db
from src.db.repository import AccountRepository
from src.services.v1_bridge import V1DatabaseBridge
from src.automation.daily_rotation import (
    parse_target_weekday,
    partition_accounts_by_weekday,
    WEEKDAY_LABELS,
)
from src.cli.run_cmd import _run_single_account, _parse_uids

setup_logging()
init_db()

app = typer.Typer(help="Execute Facebook Single Listing by Property ID for targeted accounts")
console = Console()


@app.command()
def main(
    property_id: Optional[str] = typer.Option(None, "--property-id", "-p", help="Target CRM Property ID or Product Code"),
    random_product: bool = typer.Option(False, "--random-product", "-r", help="Pick a random active property from CRM server"),
    transaction_type: str = typer.Option("rental", "--transaction-type", "-t", help="Transaction type for random property (rental, sale, transfer. Default: rental)"),
    uids: Optional[List[str]] = typer.Option(None, "--uids", "-u", help="Comma-separated or repeated Facebook account UIDs"),
    group_id: int = typer.Option(0, "--group-id", "-g", help="Account group_id in database (default: 0)"),
    day: Optional[str] = typer.Option(None, "--day", "-d", help="Target weekday for rotation group (e.g., 'monday', '2', 'today'). Default: today"),
    all_group: bool = typer.Option(False, "--all-group", help="Run for ALL accounts in group_id instead of today's partition"),
    group_count: int = typer.Option(3, "--group-count", "-c", help="Number of Facebook groups to post per account"),
    concurrency: int = typer.Option(2, "--concurrency", "-m", help="Concurrent worker containers"),
    use_ai: bool = typer.Option(True, "--use-ai/--no-ai", help="Enable Gemini AI content rewriting"),
    auto_stop: bool = typer.Option(False, "--auto-stop", help="Automatically stop container and release proxy upon completion"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview plan and target property without running containers"),
):
    """Executes single_listing action with specific or random property ID for live accounts."""
    bridge = V1DatabaseBridge()
    prop = None

    # 1. Resolve Property: either via --random-product (-r) or --property-id (-p)
    if random_product:
        console.print(f"[bold cyan]🎲 Fetching a random active property from CRM server (transaction_type: '{transaction_type}')...[/bold cyan]")
        prop = bridge.get_random_crm_property(transaction_type=transaction_type)
        if not prop:
            prop = bridge.get_random_active_product(transaction_type=transaction_type)

        if not prop:
            console.print(f"[bold red]❌ Error: No active selling property found on CRM server for transaction type '{transaction_type}'![/bold red]")
            raise typer.Exit(code=1)

        property_id = str(prop.get("pid") or prop.get("product_code") or prop.get("id"))
        console.print(f"[bold green]✔ Picked Random Property: [{prop.get('pid')}] {prop.get('title')} ({prop.get('transaction_type')})[/bold green]")
    elif property_id:
        console.print(f"[bold cyan]🔍 Checking Property ID '{property_id}' in CRM...[/bold cyan]")
        prop = bridge.get_crm_property_by_id(property_id)
        if not prop:
            console.print(f"[bold red]❌ Error: CRM Property with ID or productCode '{property_id}' not found![/bold red]")
            console.print("[dim yellow]Hint: Check 'Property' table in CRM database or run database sync.[/dim yellow]")
            raise typer.Exit(code=1)
        console.print(f"[green]✔ Found Property: [{prop.get('pid')}] {prop.get('title')} ({prop.get('transaction_type')})[/green]")
    else:
        console.print("[bold red]❌ Error: You must specify either --property-id (-p) or --random-product (-r)![/bold red]")
        raise typer.Exit(code=1)

    target_live_uids: List[str] = []

    # 1. Resolve accounts: explicit UIDs, all group accounts, or automatically today's rotation partition
    if uids:
        raw_uids = _parse_uids(uids)
        console.print(f"[cyan]Resolving {len(raw_uids)} input UID(s) from database (filtering for status = 'live')...[/cyan]")
        for uid in raw_uids:
            acc = AccountRepository.get_by_uid(uid)
            if not acc:
                console.print(f"[yellow]⚠️ UID {uid} not found in database. Skipping...[/yellow]")
                continue
            status_val = acc.status.value if hasattr(acc.status, "value") else str(acc.status)
            if status_val.lower() == "live":
                target_live_uids.append(uid)
            else:
                console.print(f"[dim yellow]⚠️ UID {uid} has status '{status_val}' (not 'live'). Skipping...[/dim yellow]")
    elif all_group:
        console.print(f"[cyan]Fetching ALL live accounts from group_id = {group_id}...[/cyan]")
        accounts = AccountRepository.list_by_group(group_id=group_id, status="live")
        target_live_uids = [acc.uid for acc in accounts if acc.uid]
    else:
        # Default: Automatically pick today's rotation group (or specified via --day)
        day_idx = parse_target_weekday(day)
        vi_label, en_label = WEEKDAY_LABELS.get(day_idx, ("Unknown", "Unknown"))
        day_name = f"{en_label} ({vi_label})"
        console.print(f"[bold cyan]📅 Automatically selecting rotation accounts for {day_name} (group_id = {group_id})...[/bold cyan]")
        buckets = partition_accounts_by_weekday(group_id=group_id, status_filter="live")
        target_accs = buckets.get(day_idx, [])
        target_live_uids = [acc.uid for acc in target_accs if acc.uid]
        console.print(f"[green]✔ Selected {len(target_live_uids)} live account(s) assigned to {day_name}.[/green]")

    if not target_live_uids:
        console.print("[bold red]❌ No eligible 'live' accounts found to execute. Exiting.[/bold red]")
        raise typer.Exit(code=1)

    # 2. Display summary table
    table = Table(title=f"Single Listing Plan (Property ID: {property_id})")
    table.add_column("Property Code", style="cyan")
    table.add_column("Type", style="magenta")
    table.add_column("Groups/Acc", style="yellow")
    table.add_column("Live Accounts Count", style="green")
    table.add_column("Concurrency", style="blue")
    table.add_column("Auto-Stop", style="red")

    table.add_row(
        str(prop.get("pid") or property_id),
        str(prop.get("transaction_type")),
        str(group_count),
        str(len(target_live_uids)),
        str(concurrency),
        str(auto_stop),
    )
    console.print(table)
    console.print(f"[dim]Live target UIDs: {', '.join(target_live_uids)}[/dim]\n")

    if dry_run:
        console.print("[bold yellow]🔍 [DRY RUN] Preview complete. No containers or automation steps were executed.[/bold yellow]")
        return

    params = {
        "group_count": group_count,
        "transaction_type": prop.get("transaction_type", "rental"),
        "use_ai": use_ai,
        "use_v1_product": True,
        "property_id": property_id,
    }

    # 3. Execute in parallel using ThreadPoolExecutor
    console.print(f"[bold green]🚀 Launching Single Listing across {len(target_live_uids)} live account(s)...[/bold green]")
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = [
            executor.submit(_run_single_account, uid, "single_listing", params, auto_stop)
            for uid in target_live_uids
        ]
        results = [f.result() for f in futures]

    success_count = sum(1 for r in results if r)
    console.print(
        f"\n[bold green]🏁 Completed execution! Succeeded: {success_count}/{len(target_live_uids)} accounts.[/bold green]"
    )


if __name__ == "__main__":
    app()
