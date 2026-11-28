#!/usr/bin/env python3
"""
Standalone Runner Script for Single Listing by Property ID.

Usage:
  # Using explicit list of UIDs (only live accounts will be executed):
  python scripts/run_single_listing.py -p 1234 -u "6159990001,6159990002"

  # Or using account group_id from database (automatically filters status = 'live'):
  python scripts/run_single_listing.py -p 1234 -g 0

  # Custom groups count and concurrency:
  python scripts/run_single_listing.py -p 1234 -g 0 -c 3 -m 2 --auto-stop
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
from src.cli.run_cmd import _run_single_account, _parse_uids

setup_logging()
init_db()

app = typer.Typer(help="Execute Facebook Single Listing by Property ID for targeted accounts")
console = Console()


@app.command()
def main(
    property_id: str = typer.Option(..., "--property-id", "-p", help="Target CRM Property ID or Product Code"),
    uids: Optional[List[str]] = typer.Option(None, "--uids", "-u", help="Comma-separated or repeated Facebook account UIDs"),
    group_id: Optional[int] = typer.Option(None, "--group-id", "-g", help="Account group_id in database to fetch live accounts"),
    group_count: int = typer.Option(3, "--group-count", "-c", help="Number of Facebook groups to post per account"),
    concurrency: int = typer.Option(2, "--concurrency", "-m", help="Concurrent worker containers"),
    use_ai: bool = typer.Option(True, "--use-ai/--no-ai", help="Enable Gemini AI content rewriting"),
    auto_stop: bool = typer.Option(False, "--auto-stop", help="Automatically stop container and release proxy upon completion"),
):
    """Executes single_listing action with specific property ID for live accounts."""
    console.print(f"[bold cyan]🔍 Checking Property ID '{property_id}' in CRM...[/bold cyan]")
    bridge = V1DatabaseBridge()
    prop = bridge.get_crm_property_by_id(property_id)
    if not prop:
        console.print(f"[bold red]❌ Error: CRM Property with ID or productCode '{property_id}' not found![/bold red]")
        console.print("[dim yellow]Hint: Check 'Property' table in CRM database or run database sync.[/dim yellow]")
        raise typer.Exit(code=1)

    console.print(f"[green]✔ Found Property: [{prop.get('pid')}] {prop.get('title')} ({prop.get('transaction_type')})[/green]")

    target_live_uids: List[str] = []

    # 1. Resolve accounts via explicit UIDs or via group_id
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
    elif group_id is not None:
        console.print(f"[cyan]Fetching live accounts from group_id = {group_id}...[/cyan]")
        accounts = AccountRepository.list_by_group(group_id=group_id, status="live")
        target_live_uids = [acc.uid for acc in accounts if acc.uid]
    else:
        console.print("[bold red]❌ Error: You must specify either --uids (-u) or --group-id (-g)![/bold red]")
        raise typer.Exit(code=1)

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
