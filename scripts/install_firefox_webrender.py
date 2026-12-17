#!/usr/bin/env python3
"""Batch-install Firefox APK/APKM onto Redroid containers and enable Software WebRender."""

import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import typer
from rich.console import Console
from rich.table import Table

from src.core.constants import APK_DIR, get_adb_target
from src.core.logger import setup_logging
from src.db.database import init_db
from src.db.repository import RedroidRepository
from src.redroid.device_tweaks import configure_firefox_software_webrender
from src.redroid.manager import RedroidManager

setup_logging()
init_db()

console = Console()
app = typer.Typer(help="Install Firefox onto Redroid containers for given UIDs and enable Software WebRender.")

FIREFOX_PACKAGE = "org.mozilla.firefox"


def _resolve_default_firefox_apk() -> Path:
    if APK_DIR.exists():
        candidates = [
            p for p in APK_DIR.iterdir()
            if p.is_file()
            and p.name.lower().startswith("firefox")
            and p.suffix.lower() in {".apk", ".apkm", ".xapk", ".apks"}
        ]
        if candidates:
            return max(candidates, key=lambda p: p.stat().st_mtime)
    return APK_DIR / "firefox_arm64-v8a_162.apkm"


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


def _ensure_firefox_profile_created(container_name: str, adb_port: int, timeout_sec: float = 15.0) -> bool:
    """Ensures Firefox has created its *.default* profile directory by launching it once if needed."""
    check_cmd = ["docker", "exec", "-u", "0", container_name, "sh", "-c", "ls -d /data/data/org.mozilla.firefox/files/mozilla/*.default* 2>/dev/null"]
    res = subprocess.run(check_cmd, capture_output=True, text=True)
    if res.returncode == 0 and res.stdout.strip():
        return True

    adb_target = get_adb_target(adb_port)
    subprocess.run(["adb", "-s", adb_target, "shell", f"am start -n {FIREFOX_PACKAGE}/.App"], capture_output=True, timeout=10)

    deadline = time.monotonic() + timeout_sec
    created = False
    while time.monotonic() < deadline:
        res = subprocess.run(check_cmd, capture_output=True, text=True)
        if res.returncode == 0 and res.stdout.strip():
            created = True
            break
        time.sleep(1.0)

    subprocess.run(["adb", "-s", adb_target, "shell", f"am force-stop {FIREFOX_PACKAGE}"], capture_output=True, timeout=5)
    return created


def _process_uid(
    manager: RedroidManager,
    uid: str,
    apk_path: Path,
    threads: int,
    force: bool,
    keep_open: bool,
) -> Tuple[str, str, bool]:
    inst_before = RedroidRepository.get_by_account_uid(uid) or RedroidRepository.get_by_identifier(uid)
    was_running = bool(inst_before and manager.get_live_docker_status(inst_before.container_name) == "running")

    status = manager.install_apk_status(
        uid,
        apk_path=str(apk_path),
        auto_start=True,
        use_proxy=False,
        stop_after=False,
        max_concurrent=threads,
        force=force,
    )
    if status == "failed":
        return uid, status, False

    inst = RedroidRepository.get_by_account_uid(uid) or RedroidRepository.get_by_identifier(uid)
    if not inst:
        return uid, "failed", False

    webrender_ok = False
    try:
        if _ensure_firefox_profile_created(inst.container_name, inst.adb_port):
            webrender_ok = configure_firefox_software_webrender(inst.container_name)
            if was_running:
                subprocess.run(
                    ["adb", "-s", get_adb_target(inst.adb_port), "shell", f"am force-stop {FIREFOX_PACKAGE}"],
                    capture_output=True,
                    timeout=5,
                )
    finally:
        if not keep_open and not was_running:
            try:
                manager.stop_instance(inst.container_name)
            except Exception:
                pass

    return uid, status, webrender_ok


@app.command()
def main(
    uids: Optional[str] = typer.Option(None, "--uids", "-u", help="Comma-separated list of Facebook UIDs"),
    uid_file: Optional[Path] = typer.Option(None, "--file", "-f", help="Text file containing UIDs (one per line or comma-separated)"),
    apk: Optional[Path] = typer.Option(None, "--apk", "-a", help="Path to Firefox APK/APKM (default: newest firefox* in data/apks/)"),
    threads: int = typer.Option(2, "--threads", "-t", help="Max concurrent threads (default: 2)"),
    force: bool = typer.Option(False, "--force", help="Force reinstall Firefox even if already installed"),
    keep_open: bool = typer.Option(False, "--keep-open", help="Keep containers running after installation"),
):
    """Install Firefox and enable Software WebRender for a list of UIDs."""
    target_uids = _parse_uid_list(uids, uid_file)
    if not target_uids:
        console.print("[bold red]Please provide --uids 'uid1,uid2,...' or --file path/to/uids.txt[/bold red]")
        raise typer.Exit(code=1)

    apk_path = apk or _resolve_default_firefox_apk()
    if not apk_path.exists():
        console.print(f"[bold red]Firefox APK not found at: {apk_path}[/bold red]")
        raise typer.Exit(code=1)

    console.print(
        f"[bold cyan]Installing Firefox ({apk_path.name}) + Software WebRender on {len(target_uids)} UID(s) "
        f"(threads={threads}, force={force})...[/bold cyan]"
    )

    manager = RedroidManager()
    results: Dict[str, Tuple[str, bool]] = {}
    worker_count = min(len(target_uids), max(1, threads))

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        futures = {
            executor.submit(_process_uid, manager, uid, apk_path, threads, force, keep_open): uid
            for uid in target_uids
        }
        for future in as_completed(futures):
            uid = futures[future]
            try:
                _, status, wr_ok = future.result()
                results[uid] = (status, wr_ok)
            except Exception as e:
                console.print(f"[bold red]Error processing {uid}: {e}[/bold red]")
                results[uid] = ("failed", False)

    table = Table(title="Firefox + Software WebRender Setup Results", show_lines=True)
    table.add_column("UID", style="cyan")
    table.add_column("APK Status", style="bold")
    table.add_column("Software WebRender", style="bold")

    for uid in target_uids:
        st, wr_ok = results.get(uid, ("failed", False))
        st_disp = f"[green]{st}[/green]" if st in ("created", "installed", "skipped") else f"[red]{st}[/red]"
        wr_disp = "[green]✔ Enabled[/green]" if wr_ok else "[red]✖ Failed[/red]"
        table.add_row(uid, st_disp, wr_disp)

    console.print(table)


if __name__ == "__main__":
    app()
