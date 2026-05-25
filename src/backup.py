"""Scheduled and manual backup of ZODB Data.fs using APScheduler."""

from __future__ import annotations

import json
import logging
import os
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path

import transaction

from apscheduler.schedulers.background import BackgroundScheduler

logger = logging.getLogger(__name__)

# Maximum number of backup archives to keep (oldest removed first).
_MAX_BACKUPS = int(os.environ.get("MAX_BACKUPS", "10"))

_scheduler: BackgroundScheduler | None = None


def _backup_now(zodb_path: str, backup_dir: str) -> str:
    """Create a tar.gz snapshot of the ZODB file.

    Args:
        zodb_path: Path to Data.fs.
        backup_dir: Directory where backups are stored.

    Returns:
        Path to the created backup file.
    """
    Path(backup_dir).mkdir(parents=True, exist_ok=True)
    timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    archive_name = f"telco_backup_{timestamp}.tar.gz"
    archive_path = os.path.join(backup_dir, archive_name)

    db_path = Path(zodb_path)

    # Snapshot device overrides so restore can re-apply them even if the
    # Data.fs inside the archive does not contain them (e.g. old backups
    # or edge-cases where the root dict didn't persist them).
    overrides_tmp: str | None = None
    try:
        from src.db import open_connection

        conn = open_connection()
        root = conn.root()
        overrides = dict(root.get("device_overrides", {}))
        transaction.abort()
        conn.close()
    except Exception:
        overrides = {}

    if overrides:
        fd, overrides_tmp = tempfile.mkstemp(
            suffix=".json", prefix="overrides_", dir=backup_dir
        )
        with os.fdopen(fd, "w") as f:
            json.dump(overrides, f)

    with tarfile.open(archive_path, "w:gz") as tar:
        if db_path.exists():
            tar.add(db_path, arcname=db_path.name)
        # Also include .index and .tmp files if they exist
        for suffix in (".index", ".tmp", ".lock"):
            sidecar = db_path.with_suffix(suffix)
            if sidecar.exists():
                tar.add(sidecar, arcname=sidecar.name)
        # Incluir inventory.yaml (configuracion de dispositivos) si existe.
        # La ruta es configurable via INVENTORY_PATH para entornos donde el
        # inventario vive fuera del CWD por defecto.
        inv_path = Path(os.environ.get("INVENTORY_PATH", "inventory.yaml"))
        if inv_path.exists():
            tar.add(inv_path, arcname=inv_path.name)
        if overrides_tmp:
            tar.add(overrides_tmp, arcname="overrides.json")

    if overrides_tmp:
        os.unlink(overrides_tmp)

    logger.info("Backup created: %s", archive_path)

    # Cleanup old backups beyond MAX_BACKUPS
    _prune_old_backups(backup_dir)

    return archive_path


def _prune_old_backups(backup_dir: str) -> None:
    """Remove oldest backup archives exceeding MAX_BACKUPS."""
    try:
        backup_path = Path(backup_dir)
        archives = sorted(
            [f for f in backup_path.glob("telco_backup_*.tar.gz")],
            key=lambda f: f.stat().st_mtime,
        )
        while len(archives) > _MAX_BACKUPS:
            oldest = archives.pop(0)
            oldest.unlink(missing_ok=True)
            logger.info("Pruned old backup: %s", oldest.name)
    except Exception as exc:
        logger.warning("Backup pruning failed: %s", exc)


def run_backup() -> str:
    """Public entry point for manual backup trigger (e.g., from admin GUI).

    Returns:
        Path to the created backup file.
    """
    zodb_path = os.environ.get("ZODB_PATH", "data/Data.fs")
    backup_dir = os.environ.get("BACKUP_DIR", "backups")
    return _backup_now(zodb_path, backup_dir)


def start_scheduler() -> None:
    """Start the background scheduler for daily automated backups."""
    global _scheduler
    if _scheduler is not None:
        return

    zodb_path = os.environ.get("ZODB_PATH", "data/Data.fs")
    backup_dir = os.environ.get("BACKUP_DIR", "backups")

    _scheduler = BackgroundScheduler()
    _scheduler.add_job(
        func=_backup_now,
        trigger="interval",
        hours=24,
        args=[zodb_path, backup_dir],
        id="daily_backup",
        name="Daily ZODB Backup",
        replace_existing=True,
    )
    _scheduler.start()
    logger.info("Backup scheduler started (interval=24h).")


def stop_scheduler() -> None:
    """Stop the background scheduler."""
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
        logger.info("Backup scheduler stopped.")


def restore_backup(archive_path: str) -> dict[str, str] | None:
    """Restore ZODB database from a backup archive.

    Extracts the contents of *archive_path* (a tar.gz created by
    ``_backup_now``) into the database directory, replacing the current
    ``Data.fs`` and its sidecar files (``.index``, ``.tmp``, ``.lock``).

    The caller is responsible for ensuring the database is closed before
    calling this function.

    Args:
        archive_path: Path to the ``.tar.gz`` backup file.

    Returns:
        A dict mapping ``device_id -> status`` of device overrides that
        were saved alongside the backup, or ``None`` if no overrides file
        existed in the archive.

    Raises:
        FileNotFoundError: If the archive does not exist.
        Exception: Any extraction error.
    """
    archive = Path(archive_path)
    if not archive.exists():
        raise FileNotFoundError(f"Backup file not found: {archive_path}")

    zodb_path = os.environ.get("ZODB_PATH", "data/Data.fs")
    db_dir = Path(zodb_path).parent

    logger.info("Restoring backup from %s to %s", archive_path, db_dir)
    with tarfile.open(archive_path, "r:gz") as tar:
        tar.extractall(path=db_dir)

    # Read and return device overrides if present in the archive
    overrides_file = db_dir / "overrides.json"
    overrides: dict[str, str] | None = None
    if overrides_file.exists():
        with open(overrides_file) as f:
            overrides = json.load(f)
        overrides_file.unlink()

    logger.info("Backup restored successfully from %s", archive_path)
    return overrides
