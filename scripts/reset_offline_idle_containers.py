#!/usr/bin/env python3
"""Safely reset offline-created unauthenticated Redroid containers for idle accounts.

Why:
  Offline-created containers (e.g., group_id = -2 / -1) had `http_proxy = :0` persisted
  into Android 12 `settings_global.xml` before `clear_proxy()` / `stop_instance()` were fixed,
  and may carry stale offline / pre-fix device identities. Removing the unauthenticated
  container + /data volume + old DeviceProfile while keeping the account row intact lets
  the next run (`Quick Run` or `login_scrcpy_queue.py`) auto-provision a fresh online
  container via `create_instance(use_proxy=True)` with `DEFAULT_FB_APK_PATH`.
"""

import platform
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import typer
from rich.console import Console
from rich.table import Table

from src.core.constants import FB_KATANA_PACKAGE
from src.core.logger import setup_logging
from src.core.models import Account, AccountStatus
from src.db.database import init_db
from src.db.repository import AccountRepository, DeviceProfileRepository, RedroidRepository
from src.redroid.manager import RedroidManager

setup_logging()
init_db()

console = Console()
app = typer.Typer(
    help="Reset unauthenticated offline Redroid containers for idle accounts while preserving DB accounts."
)


def _parse_uids(raw_uids: Optional[str]) -> List[str]:
    if not raw_uids:
        return []
    seen = set()
    result: List[str] = []
    for item in raw_uids.split(","):
        uid = item.strip().strip('"').strip("'")
        if uid and uid not in seen:
            seen.add(uid)
            result.append(uid)
    return result


def _inspect_fb_auth_on_disk(storage_dir: Path) -> str:
    """Returns 'AUTH_OK', 'NO_AUTH', 'NO_DIR', or 'UNKNOWN' (fail-safe)."""
    rel_auth = f"data/{FB_KATANA_PACKAGE}/app_light_prefs/{FB_KATANA_PACKAGE}/authentication"

    if platform.system() == "Darwin" and str(storage_dir).startswith("/home/"):
        cmd = (
            f"if [ ! -d '{storage_dir}' ]; then echo NO_DIR; "
            f"elif [ -s '{storage_dir}/{rel_auth}' ]; then echo AUTH_OK; "
            f"else echo NO_AUTH; fi"
        )
        try:
            res = subprocess.run(
                ["limactl", "shell", "redroid", "sudo", "sh", "-c", cmd],
                capture_output=True,
                text=True,
                timeout=15,
            )
            out = (res.stdout or "").strip()
            if res.returncode == 0 and out in ("AUTH_OK", "NO_AUTH", "NO_DIR"):
                return out
        except Exception:
            return "UNKNOWN"
        return "UNKNOWN"

    if not storage_dir.exists():
        return "NO_DIR"
    auth_file = storage_dir / rel_auth
    if auth_file.exists() and auth_file.stat().st_size > 0:
        return "AUTH_OK"
    return "NO_AUTH"


def _sync_logged_in_group0_accounts(dry_run: bool) -> int:
    """Checks group_id=0 idle accounts and promotes ones with valid FB auth on disk to 'live'."""
    g0_idle = AccountRepository.list_by_group(group_id=0, status=AccountStatus.IDLE.value, limit=1000)
    updated = 0
    for acc in g0_idle:
        storage_dir = RedroidManager.get_container_storage_dir(acc.uid)
        auth_state = _inspect_fb_auth_on_disk(storage_dir)
        if auth_state == "AUTH_OK":
            if dry_run:
                console.print(f"[cyan][DRY-RUN][/cyan] Would mark group=0 UID {acc.uid} as 'live' (auth found on disk).")
            else:
                AccountRepository.update_status(acc.uid, AccountStatus.LIVE, note=acc.note)
                console.print(f"[green]✓ Synced group=0 UID {acc.uid} -> live[/green]")
            updated += 1
    return updated


@app.command()
def main(
    group: int = typer.Option(-2, "--group", "-g", help="Target group_id to scan (e.g. -2 or -1)"),
    limit: int = typer.Option(5, "--limit", "-n", help="Max number of idle accounts to reset (0 = all)"),
    uids: Optional[str] = typer.Option(None, "--uids", "-u", help="Explicit comma-separated UIDs to reset"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview eligible UIDs without deleting containers"),
    sync_group0_live: bool = typer.Option(
        False,
        "--sync-group0-live",
        help="Also promote group=0 idle accounts with valid FB auth on disk to 'live'",
    ),
):
    """Reset unauthenticated offline containers for idle accounts so next run provisions cleanly online."""
    manager = RedroidManager()
    manager.ensure_docker_ready(timeout_sec=30.0)

    if sync_group0_live:
        _sync_logged_in_group0_accounts(dry_run=dry_run)

    explicit_uids = _parse_uids(uids)
    candidates: List[Account] = []
    if explicit_uids:
        for uid in explicit_uids:
            acc = AccountRepository.get_by_uid(uid)
            if not acc:
                console.print(f"[yellow]⚠ UID {uid} not found in DB, skipping.[/yellow]")
                continue
            candidates.append(acc)
    else:
        fetch_limit = limit if limit > 0 else 5000
        candidates = AccountRepository.list_by_group(
            group_id=group,
            status=AccountStatus.IDLE.value,
            limit=fetch_limit,
        )

    if not candidates:
        console.print("[yellow]No matching idle accounts found.[/yellow]")
        raise typer.Exit(code=0)

    table = Table(title=f"Reset Offline Idle Containers ({'DRY-RUN' if dry_run else 'EXECUTED'})")
    table.add_column("UID", style="cyan")
    table.add_column("Group", justify="right")
    table.add_column("Old Container")
    table.add_column("Auth On Disk")
    table.add_column("Result", style="green")

    reset_uids: List[str] = []
    for acc in candidates:
        if acc.status != AccountStatus.IDLE:
            table.add_row(acc.uid, str(acc.group_id), acc.container_id or "-", "-", f"[yellow]Skipped (status={acc.status.value})[/yellow]")
            continue

        inst = RedroidRepository.get_by_account_uid(acc.uid)
        old_dp_id = acc.device_profile_id or (inst.device_profile_id if inst else None)
        old_cid = acc.container_id or (inst.container_id if inst else None) or "-"
        storage_dir = RedroidManager.get_container_storage_dir(acc.uid)
        auth_state = _inspect_fb_auth_on_disk(storage_dir)

        if auth_state in ("AUTH_OK", "UNKNOWN"):
            reason = "auth exists" if auth_state == "AUTH_OK" else "cannot verify disk"
            table.add_row(acc.uid, str(acc.group_id), old_cid, auth_state, f"[yellow]Skipped ({reason})[/yellow]")
            continue

        if dry_run:
            table.add_row(acc.uid, str(acc.group_id), old_cid, auth_state, "[cyan]Would reset (container + /data + dp)[/cyan]")
            reset_uids.append(acc.uid)
            continue

        manager.remove_instance(acc.uid)
        AccountRepository.unbind_container(acc.uid)
        if old_dp_id:
            DeviceProfileRepository.delete(old_dp_id)

        table.add_row(acc.uid, str(acc.group_id), old_cid, auth_state, "[green]Reset OK (ready for online create)[/green]")
        reset_uids.append(acc.uid)

    console.print(table)
    console.print(f"\n[bold]Total {'eligible' if dry_run else 'reset'} UID(s):[/bold] {len(reset_uids)}")
    if reset_uids:
        joined = ",".join(reset_uids)
        console.print(f"[bold cyan]Test login queue command:[/bold cyan]\npython scripts/login_scrcpy_queue.py --uids \"{joined}\"")


if __name__ == "__main__":
    app()
