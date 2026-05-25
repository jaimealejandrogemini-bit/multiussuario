"""Tests for ZODB connection and transaction management (db.py)."""

import pytest
import transaction
from ZODB.Connection import Connection

from src.db import close_db, get_root, open_connection, with_retry
from src.models import User


def test_root_structure(memory_db):
    conn = open_connection()
    root = conn.root()
    for key in ("users", "devices", "tickets", "services"):
        assert key in root, f"Root missing key: {key}"
    transaction.abort()
    conn.close()


def test_write_and_read_user(memory_db):
    conn = open_connection()
    root = conn.root()
    u = User("bob", "hashed", "tech", "Bob Tech")
    root["users"]["bob"] = u
    transaction.commit()
    conn.close()

    conn2 = open_connection()
    root2 = conn2.root()
    assert "bob" in root2["users"]
    assert root2["users"]["bob"].role == "tech"
    transaction.abort()
    conn2.close()


def test_with_retry_success(memory_db):
    def write_op(conn: Connection) -> str:
        root = conn.root()
        root["users"]["retry_user"] = User("retry_user", "hash", "client", "Test")
        return "ok"

    result = with_retry(write_op)
    assert result == "ok"

    conn = open_connection()
    assert "retry_user" in conn.root()["users"]
    transaction.abort()
    conn.close()


def test_with_retry_on_conflict(memory_db, monkeypatch):
    """Verify that with_retry retries on ConflictError."""
    import ZODB.POSException
    call_count = {"n": 0}

    def flaky_op(conn: Connection) -> str:
        call_count["n"] += 1
        if call_count["n"] < 3:
            raise ZODB.POSException.ConflictError()
        conn.root()["users"]["conflict_resolved"] = User("conflict_resolved", "h", "client", "R")
        return "done"

    result = with_retry(flaky_op, max_retries=5, delay=0.001)
    assert result == "done"
    assert call_count["n"] == 3


def test_get_root_returns_mapping(memory_db):
    """get_root with an explicit connection returns the root mapping."""
    conn = open_connection()
    try:
        root = get_root(conn)
        for key in ("users", "devices", "tickets", "services"):
            assert key in root, f"Root mapping missing key: {key}"
        transaction.abort()
    finally:
        conn.close()


def test_with_retry_exhausted_raises(memory_db):
    """with_retry must re-raise ConflictError when retries are exhausted."""
    import ZODB.POSException

    def always_conflict(conn: Connection) -> None:
        raise ZODB.POSException.ConflictError()

    with pytest.raises(ZODB.POSException.ConflictError):
        with_retry(always_conflict, max_retries=2, delay=0.001)


def test_close_db_sets_global_none(monkeypatch):
    """close_db() sets the module-level _db back to None."""
    import ZODB
    import ZODB.MappingStorage

    import src.db as db_module

    # Set up a fresh in-memory DB without overwriting the fixture's db
    storage = ZODB.MappingStorage.MappingStorage()
    tmp_db = ZODB.DB(storage)
    monkeypatch.setattr(db_module, "_db", tmp_db)
    close_db()
    assert db_module._db is None
