"""Backups of the station computer's database and receipt files (security audit S-04).

`flask --app backend.app backup` (or backup.bat, run nightly by Windows Task Scheduler):
  * copies the SQLite database with SQLite's own backup method (a consistent copy, including changes
    still in the WAL file - a plain file copy can miss them or be half-written), checks the copy,
  * copies receipt files that are not in the backup folder yet,
  * deletes database copies older than BACKUP_KEEP_DAYS.
BACKUP_DIR should be OFF this computer's disk (an external drive or a synced cloud folder), or a
ransomware attack or a dead disk takes the backups with the database.
Online databases (PostgreSQL) are backed up by the database host instead.
"""
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from flask import current_app

from ..extensions import db

PREFIX = "petrol_station_"


def backup_dir():
    configured = current_app.config.get("BACKUP_DIR")
    if configured:
        return Path(configured)
    return Path(current_app.config["FRONTEND_DIR"]).parent / "database" / "backups" / "daily"


def run_backup(now=None):
    """Make a backup now. Returns a summary dict; raises RuntimeError when it cannot be made."""
    url = db.engine.url
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        raise RuntimeError("This server uses an online database: use the database host's backups "
                           "(for example point-in-time restore) instead.")
    now = now or datetime.now()
    target_dir = backup_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{PREFIX}{now:%Y%m%d_%H%M%S}.db"
    with closing(sqlite3.connect(url.database)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
    with closing(sqlite3.connect(target)) as check:
        result = check.execute("PRAGMA integrity_check").fetchone()[0]
    if result != "ok":
        target.unlink(missing_ok=True)
        raise RuntimeError(f"The backup copy failed its check ({result}); nothing was kept. Try again.")

    receipts = 0
    uploads = Path(current_app.config["UPLOAD_DIR"])
    if uploads.is_dir():
        saved = target_dir / "receipts"
        saved.mkdir(exist_ok=True)
        for f in uploads.iterdir():
            if f.is_file() and not f.name.startswith(".") and not (saved / f.name).exists():
                shutil.copy2(f, saved / f.name)
                receipts += 1

    keep_days = int(current_app.config.get("BACKUP_KEEP_DAYS") or 30)
    cutoff = now - timedelta(days=keep_days)
    removed = 0
    for old in target_dir.glob(f"{PREFIX}*.db"):
        try:
            made = datetime.strptime(old.stem[len(PREFIX):], "%Y%m%d_%H%M%S")
        except ValueError:
            continue
        if made < cutoff:
            old.unlink(missing_ok=True)
            removed += 1
    return {"file": str(target), "size_mb": round(target.stat().st_size / 1024 / 1024, 2),
            "new_receipts": receipts, "old_copies_removed": removed, "folder": str(target_dir)}
