#!/usr/bin/env python3
"""Sequential Facebook login + manual scrcpy handoff script.

For each UID:
1. Starts Redroid container (with proxy) and opens Scrcpy (virtual keyboard enabled).
2. Runs FBLoginAction up to clicking the Log In button (`stop_after_login_click=True`).
3. Waits for the user to close the Scrcpy window manually.
4. Optionally updates account login status, stops the container, releases proxy, and moves to the next UID.
"""

import sys
import threading
from pathlib import Path
from typing import List, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import typer
from rich.console import Console

from src.automation.base_automator import BaseAutomator
from src.automation.facebook.login import FBLoginAction, check_is_logged_in
from src.automation.session_runner import (
    acquire_proxy_with_cancel,
    ensure_container_running,
    release_session_resources,
)
from src.core.logger import setup_logging
from src.core.models import AccountStatus
from src.db.database import init_db
from src.db.repository import AccountRepository
from src.redroid.manager import RedroidManager
from src.redroid.scrcpy_manager import ScrcpyManager

setup_logging()
init_db()

console = Console()
app = typer.Typer(help="Run FB login up to clicking Log In, wait for manual scrcpy close, then stop container & move to next UID.")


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


@app.command()
def main(
    uids: Optional[str] = typer.Option(None, "--uids", "-u", help="Comma-separated list of Facebook UIDs"),
    uid_file: Optional[Path] = typer.Option(None, "--file", "-f", help="Text file containing UIDs (one per line or comma-separated)"),
    proxy_url: Optional[str] = typer.Option(None, "--proxy", "-p", help="Optional proxy URL/name override"),
    no_proxy: bool = typer.Option(False, "--no-proxy", help="Run offline without proxy (not recommended for FB login)"),
    check_status: bool = typer.Option(True, "--check-status/--no-check-status", help="Check & update account status in DB after scrcpy closes"),
):
    """Run sequential FB login + manual scrcpy wait queue."""
    target_uids = _parse_uid_list(uids, uid_file)
    if not target_uids:
        console.print("[bold red]Please provide --uids 'uid1,uid2,...' or --file path/to/uids.txt[/bold red]")
        raise typer.Exit(code=1)

    use_proxy = not no_proxy
    manager = RedroidManager()
    scrcpy_mgr = ScrcpyManager()
    cancel_event = threading.Event()

    total = len(target_uids)
    console.print(f"[bold cyan]Starting sequential login + scrcpy queue for {total} UID(s)...[/bold cyan]")

    for idx, uid in enumerate(target_uids, 1):
        acc = AccountRepository.get_by_uid(uid)
        if not acc:
            console.print(f"[bold red][{idx}/{total}] UID {uid} not found in database. Skipping.[/bold red]")
            continue

        console.print(f"\n[bold cyan]=== [{idx}/{total}] UID: {uid} ({acc.username or 'N/A'}) ===[/bold cyan]")
        proxy = None
        inst = None
        automator = None
        proc = None

        try:
            if use_proxy and not proxy_url:
                proxy, cancelled, err_msg = acquire_proxy_with_cancel(
                    uid=uid,
                    require_proxy=True,
                    cancel_event=cancel_event,
                )
                if cancelled:
                    break
                if err_msg or not proxy:
                    console.print(f"[bold red][{idx}/{total}] Proxy error for {uid}: {err_msg}[/bold red]")
                    continue

            inst = ensure_container_running(
                uid=uid,
                proxy_url=proxy_url or (proxy.url if proxy else None),
                use_proxy=use_proxy,
                manager=manager,
                proxy=proxy,
                cancel_event=cancel_event,
            )

            title = f"[{idx}/{total}] FB Login - UID: {uid} (Port: {inst.adb_port})"
            proc = scrcpy_mgr.open_scrcpy_process(
                adb_port=inst.adb_port,
                window_title=title,
                force_reopen=True,
            )
            if not proc:
                console.print(f"[bold yellow][{idx}/{total}] Warning: could not open scrcpy window on port {inst.adb_port}.[/bold yellow]")

            automator = BaseAutomator(adb_port=inst.adb_port)
            action = FBLoginAction(automator, acc)
            clicked = action.execute(stop_after_login_click=True)

            if clicked:
                console.print(
                    f"[bold green][{idx}/{total}] Clicked Log In for {uid}. "
                    f"Close the scrcpy window when done to stop this container and continue...[/bold green]"
                )
            else:
                console.print(
                    f"[bold yellow][{idx}/{total}] Login action did not reach/click Log In for {uid}. "
                    f"You can inspect/handle it in scrcpy; close scrcpy when done to continue...[/bold yellow]"
                )

            # Stop background watchers before handing off to manual Scrcpy so error/2FA dialogs are never auto-dismissed
            automator.stop_watchers()

            if proc:
                scrcpy_mgr.wait_for_scrcpy_close(inst.adb_port, proc=proc)
            else:
                input("Press Enter after finishing to stop container and continue...")

            if check_status and automator:
                try:
                    logged_in, reason = check_is_logged_in(automator, timeout=2.0)
                    if logged_in:
                        AccountRepository.update_status(uid, AccountStatus.LIVE, reason)
                        console.print(f"[bold green][{idx}/{total}] Updated {uid} -> LIVE ({reason})[/bold green]")
                    elif reason.startswith("CHECKPOINT:"):
                        AccountRepository.update_status(uid, AccountStatus.CHECKPOINT, reason)
                        console.print(f"[bold red][{idx}/{total}] Updated {uid} -> CHECKPOINT ({reason})[/bold red]")
                    else:
                        console.print(f"[yellow][{idx}/{total}] Status for {uid} unchanged: {reason}[/yellow]")
                except Exception as ce:
                    console.print(f"[yellow][{idx}/{total}] Could not check post-scrcpy status for {uid}: {ce}[/yellow]")

        except KeyboardInterrupt:
            console.print("\n[bold yellow]Interrupted by user. Cleaning up current container...[/bold yellow]")
            cancel_event.set()
            break
        except Exception as e:
            console.print(f"[bold red][{idx}/{total}] Error for {uid}: {e}[/bold red]")
        finally:
            release_session_resources(
                uid=uid,
                container_target=inst.container_name if inst else None,
                proxy=proxy,
                stop_container=True,
                manager=manager,
                scrcpy_mgr=scrcpy_mgr,
                close_scrcpy_port=inst.adb_port if inst else None,
                automator=automator,
            )
            console.print(f"[dim][{idx}/{total}] Closed container & released proxy for {uid}.[/dim]")

    console.print("\n[bold green]Queue finished.[/bold green]")


if __name__ == "__main__":
    app()
