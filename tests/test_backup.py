"""Tests for ZODB backup (backup.py)."""

from __future__ import annotations

import tarfile
from pathlib import Path

from src.backup import _backup_now, run_backup, start_scheduler, stop_scheduler

# ---------------------------------------------------------------------------
# _backup_now – core archiving logic
# ---------------------------------------------------------------------------


def test_backup_creates_tar_gz(tmp_path):
    """_backup_now must create a .tar.gz archive in the target directory."""
    db_file = tmp_path / "Data.fs"
    db_file.write_bytes(b"fake zodb data")
    backup_dir = tmp_path / "backups"

    archive_path = _backup_now(str(db_file), str(backup_dir))

    assert Path(archive_path).exists()
    assert archive_path.endswith(".tar.gz")


def test_backup_archive_contains_db_file(tmp_path):
    """The created archive must contain the ZODB file."""
    db_file = tmp_path / "Data.fs"
    db_file.write_bytes(b"fake zodb data")
    backup_dir = tmp_path / "backups"

    archive_path = _backup_now(str(db_file), str(backup_dir))

    with tarfile.open(archive_path, "r:gz") as tar:
        names = tar.getnames()
    assert "Data.fs" in names


def test_backup_includes_sidecar_files(tmp_path):
    """Sidecar files (.index, .tmp, .lock) present alongside Data.fs are bundled."""
    db_file = tmp_path / "Data.fs"
    db_file.write_bytes(b"fake zodb data")
    index_file = tmp_path / "Data.index"
    index_file.write_bytes(b"index data")
    backup_dir = tmp_path / "backups"

    archive_path = _backup_now(str(db_file), str(backup_dir))

    with tarfile.open(archive_path, "r:gz") as tar:
        names = tar.getnames()
    assert "Data.index" in names


def test_backup_without_db_file_creates_empty_archive(tmp_path):
    """If Data.fs does not exist _backup_now still creates an archive (possibly empty)."""
    nonexistent_db = tmp_path / "NoData.fs"
    backup_dir = tmp_path / "backups"

    archive_path = _backup_now(str(nonexistent_db), str(backup_dir))

    assert Path(archive_path).exists()
    with tarfile.open(archive_path, "r:gz") as tar:
        names = tar.getnames()
    # The main file should NOT be present since it didn't exist
    assert "NoData.fs" not in names


def test_backup_creates_backup_dir_if_missing(tmp_path):
    """_backup_now must create the backup directory if it does not exist."""
    db_file = tmp_path / "Data.fs"
    db_file.write_bytes(b"data")
    nested_dir = tmp_path / "deep" / "nested" / "backups"

    _backup_now(str(db_file), str(nested_dir))

    assert nested_dir.exists()


def test_backup_filename_has_timestamp(tmp_path):
    """Archive filename must embed a timestamp in YYYYMMDD_HHMMSS format."""
    import re

    db_file = tmp_path / "Data.fs"
    db_file.write_bytes(b"data")
    backup_dir = tmp_path / "backups"

    archive_path = _backup_now(str(db_file), str(backup_dir))
    filename = Path(archive_path).name

    assert re.search(r"\d{8}_\d{6}", filename), (
        f"Timestamp pattern not found in filename: {filename}"
    )


# ---------------------------------------------------------------------------
# run_backup – reads env vars and delegates to _backup_now
# ---------------------------------------------------------------------------


def test_run_backup_uses_env_vars(tmp_path, monkeypatch):
    """run_backup must honour ZODB_PATH and BACKUP_DIR env vars."""
    db_file = tmp_path / "Data.fs"
    db_file.write_bytes(b"data")
    backup_dir = tmp_path / "backups"

    monkeypatch.setenv("ZODB_PATH", str(db_file))
    monkeypatch.setenv("BACKUP_DIR", str(backup_dir))

    archive_path = run_backup()

    assert Path(archive_path).exists()
    assert str(backup_dir) in archive_path


# ---------------------------------------------------------------------------
# Scheduler lifecycle
# ---------------------------------------------------------------------------


def test_start_and_stop_scheduler():
    """Scheduler must start and stop cleanly without raising."""
    import src.backup as backup_module

    # Ensure a clean slate regardless of test ordering
    stop_scheduler()
    assert backup_module._scheduler is None

    start_scheduler()
    assert backup_module._scheduler is not None

    stop_scheduler()
    assert backup_module._scheduler is None


def test_start_scheduler_is_idempotent():
    """Calling start_scheduler twice must not create a second scheduler."""
    import src.backup as backup_module

    stop_scheduler()
    start_scheduler()
    first = backup_module._scheduler
    start_scheduler()  # should be a no-op
    assert backup_module._scheduler is first  # same object, not replaced

    stop_scheduler()
