#!/usr/bin/env python3
"""
Portable Export / Import tool for migrating my-manager.v2 data (SQLite DBs, logos, APKs, containers)
when moving the AppImage / workspace to a new directory or machine.

Usage:
  # 1. Export from current project (DB + CRM DB + logos; add --include-apks / --include-containers if needed):
  python scripts/migrate_data.py export -o my_manager_export.tar.gz

  # 2. Import into a new workspace directory where you moved the AppImage:
  python scripts/migrate_data.py import my_manager_export.tar.gz --target-dir /path/to/new-workspace
"""

import json
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

app = typer.Typer(help="Export and import my-manager.v2 database and assets for portable AppImage deployment.")
console = Console()


def _sqlite_hot_backup(src_db: Path, dst_db: Path) -> None:
    """Safely copies a live SQLite WAL database using the SQLite backup API."""
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(str(src_db), timeout=30.0)
    dst_conn = sqlite3.connect(str(dst_db))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()


def _db_summary(db_path: Path) -> dict:
    if not db_path.exists():
        return {}
    conn = sqlite3.connect(str(db_path))
    try:
        out = {}
        for tbl in ("accounts", "proxies", "redroid_instances", "device_profiles", "automation_jobs", "settings"):
            try:
                out[tbl] = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            except sqlite3.Error:
                pass
        return out
    finally:
        conn.close()


@app.command("export")
def export_data(
    source_dir: Path = typer.Option(BASE_DIR, "--source-dir", "-s", help="Source my-manager.v2 directory"),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="Output .tar.gz archive path"),
    include_apks: bool = typer.Option(False, "--include-apks", help="Include data/apks/ in archive"),
    include_containers: bool = typer.Option(False, "--include-containers", help="Include data/containers/ in archive (can be large)"),
) -> None:
    """Exports manager.db, crm_dev.db, logos (and optionally APKs/containers) into a portable .tar.gz archive."""
    src_dir = source_dir.resolve()
    data_dir = src_dir / "data"
    manager_db = data_dir / "manager.db"

    if not manager_db.exists():
        console.print(f"[bold red]❌ Không tìm thấy database tại: {manager_db}[/bold red]")
        raise typer.Exit(1)

    ts = time.strftime("%Y%m%d_%H%M%S")
    archive_path = (output or (Path.cwd() / f"my_manager_export_{ts}.tar.gz")).resolve()
    archive_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "bundle"
        stage_data = stage / "data"
        stage_data.mkdir(parents=True, exist_ok=True)

        console.print(f"[cyan]📦 Đang backup nóng {manager_db}...[/cyan]")
        _sqlite_hot_backup(manager_db, stage_data / "manager.db")

        crm_db = data_dir / "crm_dev.db"
        if crm_db.exists():
            console.print(f"[cyan]📦 Đang backup {crm_db}...[/cyan]")
            _sqlite_hot_backup(crm_db, stage_data / "crm_dev.db")

        logos_dir = data_dir / "logos"
        if logos_dir.exists():
            shutil.copytree(logos_dir, stage_data / "logos", dirs_exist_ok=True)

        if include_apks and (data_dir / "apks").exists():
            console.print("[cyan]📦 Đang đóng gói data/apks/...[/cyan]")
            shutil.copytree(data_dir / "apks", stage_data / "apks", dirs_exist_ok=True)

        if include_containers and (data_dir / "containers").exists():
            console.print("[cyan]📦 Đang đóng gói data/containers/ (có thể mất vài phút)...[/cyan]")
            shutil.copytree(data_dir / "containers", stage_data / "containers", dirs_exist_ok=True)

        counts = _db_summary(stage_data / "manager.db")
        manifest = {
            "exported_at": ts,
            "source_dir": str(src_dir),
            "counts": counts,
            "include_apks": include_apks,
            "include_containers": include_containers,
        }
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

        with tarfile.open(archive_path, "w:gz") as tar:
            tar.add(stage, arcname=".")

    size_mb = archive_path.stat().st_size / (1024 * 1024)
    console.print(f"[bold green]✅ Đã export thành công ({size_mb:.2f} MB):[/bold green] {archive_path}")
    console.print(f"[dim]Thống kê DB: {counts}[/dim]")


@app.command("import")
def import_data(
    archive: Path = typer.Argument(..., help="Path to .tar.gz exported by `migrate_data.py export`"),
    target_dir: Path = typer.Option(BASE_DIR, "--target-dir", "-t", help="Target workspace directory for AppImage"),
    containers_dir: Optional[Path] = typer.Option(
        None,
        "--containers-dir",
        "-c",
        help="Custom Redroid containers path (defaults to <target_dir>/data/containers)",
    ),
    appimage_path: Optional[Path] = typer.Option(
        None,
        "--appimage",
        help="Optional path to moved AppImage to generate a ready-to-run launcher script",
    ),
) -> None:
    """Imports exported DB and assets into `target_dir/data/` and updates container/logo paths."""
    arc = archive.resolve()
    if not arc.exists():
        console.print(f"[bold red]❌ Không tìm thấy file archive: {arc}[/bold red]")
        raise typer.Exit(1)

    dst_dir = target_dir.resolve()
    dst_data = dst_dir / "data"
    dst_data.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        extract_dir = Path(tmp) / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)

        with tarfile.open(arc, "r:gz") as tar:
            tar.extractall(extract_dir, filter="data")

        src_data = extract_dir / "data"
        src_mgr_db = src_data / "manager.db"
        if not src_mgr_db.exists():
            console.print("[bold red]❌ File archive không hợp lệ (thiếu data/manager.db).[/bold red]")
            raise typer.Exit(1)

        # Backup existing target DBs before overwriting
        ts = time.strftime("%Y%m%d_%H%M%S")
        for db_name in ("manager.db", "crm_dev.db"):
            existing = dst_data / db_name
            if existing.exists() and existing.stat().st_size > 0:
                bak_dir = dst_data / "backups" / f"before_import_{ts}"
                _sqlite_hot_backup(existing, bak_dir / db_name)
                console.print(f"[yellow]ℹ Đã sao lưu DB cũ tại target: {bak_dir / db_name}[/yellow]")

        _sqlite_hot_backup(src_mgr_db, dst_data / "manager.db")
        if (src_data / "crm_dev.db").exists():
            _sqlite_hot_backup(src_data / "crm_dev.db", dst_data / "crm_dev.db")

        for folder in ("logos", "apks", "containers"):
            s_sub = src_data / folder
            if s_sub.exists():
                console.print(f"[cyan]📂 Đang khôi phục data/{folder}/...[/cyan]")
                shutil.copytree(s_sub, dst_data / folder, dirs_exist_ok=True)

    # Remap path settings inside imported manager.db
    resolved_containers = (containers_dir.resolve() if containers_dir else (dst_data / "containers")).resolve()
    resolved_containers.mkdir(parents=True, exist_ok=True)
    default_logo = dst_data / "logos" / "logo_un_color_white.png"

    conn = sqlite3.connect(str(dst_data / "manager.db"), timeout=30.0)
    try:
        conn.execute(
            "INSERT INTO settings (name, value) VALUES ('container', ?) "
            "ON CONFLICT(name) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP",
            (str(resolved_containers),),
        )
        if default_logo.exists():
            conn.execute(
                "INSERT INTO settings (name, value) VALUES ('watermark_logo_path', ?) "
                "ON CONFLICT(name) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP",
                (str(default_logo),),
            )
        conn.commit()
    finally:
        conn.close()

    if appimage_path:
        app_p = appimage_path.resolve()
        launcher = dst_dir / "run-appimage.sh"
        launcher.write_text(
            f"#!/usr/bin/env bash\n"
            f'export MY_MANAGER_BASE_DIR="{dst_dir}"\n'
            f'exec "{app_p}" "$@"\n',
            encoding="utf-8",
        )
        launcher.chmod(0o755)
        console.print(f"[green]🚀 Đã tạo script khởi chạy AppImage: {launcher}[/green]")

    counts = _db_summary(dst_data / "manager.db")
    console.print(f"[bold green]✅ Import hoàn tất vào: {dst_dir}[/bold green]")
    console.print(f"[cyan]   • Container path: {resolved_containers}[/cyan]")
    console.print(f"[dim]   • Thống kê DB: {counts}[/dim]")
    console.print(
        f'\n[yellow]Mở AppImage với dữ liệu này bằng lệnh:[/yellow]\n'
        f'  MY_MANAGER_BASE_DIR="{dst_dir}" "{appimage_path.resolve() if appimage_path else "/path/to/My Manager v2_2.0.0_amd64.AppImage"}"'
    )


if __name__ == "__main__":
    app()
