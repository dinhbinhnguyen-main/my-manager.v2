"""Unit tests for portable export/import migration script."""

import sqlite3
from typer.testing import CliRunner

from scripts.migrate_data import app
from src.db import database


def test_export_and_import_roundtrip(tmp_path, monkeypatch):
    src_dir = tmp_path / "old_ws"
    src_data = src_dir / "data"
    (src_data / "logos").mkdir(parents=True)
    (src_data / "logos" / "logo_un_color_white.png").write_bytes(b"pngdata")

    monkeypatch.setattr(database, "DB_PATH", src_data / "manager.db")
    monkeypatch.setattr(database, "DATA_DIR", src_data)
    database.init_db(force=True)

    conn = sqlite3.connect(src_data / "manager.db")
    conn.execute("INSERT INTO accounts (uid, password, status) VALUES ('123456', 'pw', 'live')")
    conn.commit()
    conn.close()

    archive = tmp_path / "bundle.tar.gz"
    runner = CliRunner()

    exp = runner.invoke(app, ["export", "--source-dir", str(src_dir), "--output", str(archive)])
    assert exp.exit_code == 0, exp.output
    assert archive.exists()

    dst_dir = tmp_path / "new_ws"
    fake_appimage = tmp_path / "MyManager.AppImage"
    fake_appimage.write_text("#!/bin/sh\n")

    imp = runner.invoke(
        app,
        [
            "import",
            str(archive),
            "--target-dir",
            str(dst_dir),
            "--appimage",
            str(fake_appimage),
        ],
    )
    assert imp.exit_code == 0, imp.output

    dst_db = dst_dir / "data" / "manager.db"
    assert dst_db.exists()
    c2 = sqlite3.connect(dst_db)
    acc = c2.execute("SELECT uid FROM accounts WHERE uid='123456'").fetchone()
    container_val = c2.execute("SELECT value FROM settings WHERE name='container'").fetchone()[0]
    logo_val = c2.execute("SELECT value FROM settings WHERE name='watermark_logo_path'").fetchone()[0]
    c2.close()

    assert acc[0] == "123456"
    assert container_val == str((dst_dir / "data" / "containers").resolve())
    assert logo_val == str((dst_dir / "data" / "logos" / "logo_un_color_white.png").resolve())
    assert (dst_dir / "run-appimage.sh").exists()
