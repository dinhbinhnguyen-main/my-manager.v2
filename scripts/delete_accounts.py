#!/usr/bin/env python3
"""Batch delete Facebook accounts and related DB/container/disk data.

Usage examples:
  # Preview accounts to delete by UID list
  python scripts/delete_accounts.py --uids "61599900011122,61599900022233" --dry-run

  # Delete accounts + related DB records from file (keep Redroid containers)
  python scripts/delete_accounts.py --file uids.txt --yes

  # Delete accounts + related DB records + Redroid Docker containers & disk storage
  python scripts/delete_accounts.py --uids "61599900011122,61599900022233" --delete-container --yes

  # Delete all checkpoint accounts in group 0 along with their containers
  python scripts/delete_accounts.py --status checkpoint --group-id 0 --delete-container
"""

import sys
from pathlib import Path
from typing import List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import typer
from rich.console import Console
from rich.table import Table

from src.core.logger import setup_logging
from src.core.models import Account
from src.db.database import get_db_cursor, init_db
from src.db.repository import AccountRepository, RedroidRepository
from src.proxy.service import ProxyService
from src.redroid.manager import RedroidManager

setup_logging()
init_db()

console = Console()
app = typer.Typer(
    help="Batch delete Facebook accounts and related DB records, with optional Redroid container & storage purge."
)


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


def _collect_targets(
    uids: Optional[str],
    uid_file: Optional[Path],
    status: Optional[str],
    group_id: Optional[int],
) -> List[Tuple[str, Optional[Account]]]:
    """Resolve target UIDs and matching Account records."""
    raw_targets = _parse_uid_list(uids, uid_file)
    targets: List[Tuple[str, Optional[Account]]] = []
    seen_uids = set()

    if raw_targets:
        for raw in raw_targets:
            acc = AccountRepository.get_by_id_or_uid(raw)
            uid = acc.uid if acc else raw
            if uid in seen_uids:
                continue
            if acc and status:
                acc_status = acc.status.value if hasattr(acc.status, "value") else str(acc.status)
                if acc_status != status:
                    continue
            if acc and group_id is not None and acc.group_id != group_id:
                continue
            seen_uids.add(uid)
            targets.append((uid, acc))
        return targets

    # No explicit UIDs -> filter from DB by status / group_id
    accs = AccountRepository.list_all(status=status, group_id=group_id, limit=10000)
    for acc in accs:
        if acc.uid not in seen_uids:
            seen_uids.add(acc.uid)
            targets.append((acc.uid, acc))
    return targets


def _delete_related_db_records(uid: str, device_profile_id: Optional[str]) -> dict:
    """Delete account and all related DB rows (jobs, tasks, post_history, orphaned device_profile)."""
    counts = {
        "accounts": 0,
        "automation_jobs": 0,
        "automation_tasks": 0,
        "post_history": 0,
        "device_profiles": 0,
    }
    with get_db_cursor() as cursor:
        cursor.execute("DELETE FROM accounts WHERE uid = ?", (uid,))
        counts["accounts"] = cursor.rowcount

        cursor.execute("DELETE FROM automation_jobs WHERE account_uid = ?", (uid,))
        counts["automation_jobs"] = cursor.rowcount

        cursor.execute("DELETE FROM automation_tasks WHERE account_uid = ?", (uid,))
        counts["automation_tasks"] = cursor.rowcount

        cursor.execute("DELETE FROM post_history WHERE account_uid = ?", (uid,))
        counts["post_history"] = cursor.rowcount

        if device_profile_id:
            cursor.execute(
                "SELECT 1 FROM accounts WHERE device_profile_id = ? LIMIT 1",
                (device_profile_id,),
            )
            used_by_acc = cursor.fetchone()
            cursor.execute(
                "SELECT 1 FROM redroid_instances WHERE device_profile_id = ? LIMIT 1",
                (device_profile_id,),
            )
            used_by_inst = cursor.fetchone()
            if not used_by_acc and not used_by_inst:
                cursor.execute("DELETE FROM device_profiles WHERE id = ?", (device_profile_id,))
                counts["device_profiles"] = cursor.rowcount

    return counts


@app.command()
def main(
    uids: Optional[str] = typer.Option(
        None, "--uids", "-u", help="Comma-separated list of account UIDs or DB IDs"
    ),
    uid_file: Optional[Path] = typer.Option(
        None, "--file", "-f", help="Text file containing UIDs (one per line or comma-separated)"
    ),
    status: Optional[str] = typer.Option(
        None, "--status", "-s", help="Filter by account status (e.g. checkpoint, idle, live)"
    ),
    group_id: Optional[int] = typer.Option(
        None, "--group-id", "-g", help="Filter by account group_id"
    ),
    delete_container: bool = typer.Option(
        False,
        "--delete-container/--keep-container",
        "-c",
        help="Also stop & remove Redroid Docker container, redroid_instances record, and disk storage",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Preview matched accounts and actions without deleting anything"
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Skip confirmation prompt"
    ),
):
    """Batch delete accounts and related data from DB (and optionally Redroid containers)."""
    if not any([uids, uid_file, status, group_id is not None]):
        console.print(
            "[bold red]Please provide at least one filter: --uids, --file, --status, or --group-id.[/bold red]"
        )
        raise typer.Exit(code=1)

    targets = _collect_targets(uids=uids, uid_file=uid_file, status=status, group_id=group_id)
    if not targets:
        console.print("[yellow]No matching accounts found.[/yellow]")
        return

    table = Table(title=f"Accounts Scheduled for Deletion ({len(targets)})", show_lines=True)
    table.add_column("#", justify="center", style="dim", width=4)
    table.add_column("UID", style="bold cyan", width=20)
    table.add_column("Username", style="white")
    table.add_column("Status", style="yellow", width=12)
    table.add_column("Group", justify="right", width=6)
    table.add_column("Container", style="magenta")

    for idx, (uid, acc) in enumerate(targets, 1):
        inst = RedroidRepository.get_by_account_uid(uid)
        st = (
            (acc.status.value if hasattr(acc.status, "value") else str(acc.status))
            if acc
            else "NOT_IN_DB"
        )
        table.add_row(
            str(idx),
            uid,
            (acc.username or "N/A") if acc else "N/A",
            st,
            str(acc.group_id) if acc else "-",
            inst.container_name if inst else "-",
        )

    console.print(table)
    mode_label = (
        "[bold red]DB + Redroid Container + Disk Storage[/bold red]"
        if delete_container
        else "[bold yellow]DB records + release proxy only (keep containers)[/bold yellow]"
    )
    console.print(f"Deletion mode: {mode_label}")

    if dry_run:
        console.print("[cyan]Dry run complete. Nothing was deleted.[/cyan]")
        return

    if not yes:
        confirmed = typer.confirm(f"Delete {len(targets)} account(s) with mode above?")
        if not confirmed:
            console.print("[yellow]Cancelled.[/yellow]")
            raise typer.Exit(code=0)

    docker_mgr = RedroidManager() if delete_container else None
    deleted_accounts = 0
    purged_containers = 0

    for idx, (uid, acc) in enumerate(targets, 1):
        inst = RedroidRepository.get_by_account_uid(uid)
        profile_id = (acc.device_profile_id if acc else None) or (
            inst.device_profile_id if inst else None
        )

        # Always release any working proxy assigned to this UID
        ProxyService.release_proxy(uid)

        if delete_container and docker_mgr is not None:
            container_target = inst.container_name if inst else uid
            docker_mgr.remove_instance(container_target)
            storage_dir = docker_mgr.get_container_storage_dir(uid)
            if storage_dir.exists():
                docker_mgr._delete_container_storage(storage_dir)
            if inst:
                RedroidRepository.delete_by_container(inst.container_name)
            purged_containers += 1

        counts = _delete_related_db_records(uid, profile_id)
        if counts["accounts"] > 0:
            deleted_accounts += 1

        console.print(
            f"[green][{idx}/{len(targets)}] {uid}:[/green] "
            f"accounts={counts['accounts']}, jobs={counts['automation_jobs']}, "
            f"tasks={counts['automation_tasks']}, history={counts['post_history']}, "
            f"profile={counts['device_profiles']}"
            + (", container=purged" if delete_container else "")
        )

    console.print(
        f"\n[bold green]Done.[/bold green] Deleted {deleted_accounts}/{len(targets)} account(s)"
        + (f", purged {purged_containers} container target(s)." if delete_container else ".")
    )


if __name__ == "__main__":
    app()
