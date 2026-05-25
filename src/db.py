"""ZODB connection management with transaction retry on ConflictError."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from typing import TypeVar

import transaction
import ZODB
import ZODB.FileStorage
import ZODB.MappingStorage
import ZODB.POSException
from ZODB.Connection import Connection

logger = logging.getLogger(__name__)

T = TypeVar("T")

_db: ZODB.DB | None = None


def get_storage(  # noqa: E501
    path: str | None = None,
) -> ZODB.FileStorage.FileStorage | ZODB.MappingStorage.MappingStorage:
    """Return a FileStorage or MappingStorage (for tests)."""
    if path is None:
        path = os.environ.get("ZODB_PATH")
    if path is None:
        _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(_root, "data", "Data.fs")
    if path == ":memory:":
        return ZODB.MappingStorage.MappingStorage()
    return ZODB.FileStorage.FileStorage(path)


def init_db(path: str | None = None) -> ZODB.DB:
    """Initialize the ZODB database (call once at startup)."""
    global _db
    if _db is not None:
        return _db
    storage = get_storage(path)
    _db = ZODB.DB(storage)
    _ensure_root_structure()
    logger.info("ZODB initialized at path=%s", path or os.environ.get("ZODB_PATH"))
    return _db


def get_db() -> ZODB.DB:
    """Return the global DB instance (must call init_db first)."""
    if _db is None:
        raise RuntimeError("Database not initialized. Call init_db() first.")
    return _db


def open_connection() -> Connection:
    """Open a new ZODB connection from the pool."""
    return get_db().open()


def get_root(conn: Connection) -> dict:
    """Return the root mapping from an existing connection.

    Args:
        conn: An open ZODB connection.

    Returns:
        The root dict-like mapping for the database.
    """
    return conn.root()


def _ensure_root_structure() -> None:
    """Bootstrap root keys if this is a fresh database."""
    conn = open_connection()
    try:
        root = conn.root()
        changed = False
        for key in ("users", "devices", "tickets", "services", "links"):
            if key not in root:
                from persistent.mapping import PersistentMapping
                root[key] = PersistentMapping()
                changed = True
        if changed:
            transaction.commit()
        else:
            transaction.abort()
    except Exception:
        transaction.abort()
        raise
    finally:
        conn.close()


def with_retry(fn: Callable[[Connection], T], max_retries: int = 3, delay: float = 0.1) -> T:
    """Execute fn inside a transaction with retry on ConflictError.

    Opens a fresh ZODB connection on every attempt and passes it as the sole
    argument to ``fn``.  ``fn`` must NOT call ``commit`` or ``abort``; the
    retry wrapper owns the transaction lifecycle.

    Args:
        fn: Callable that receives an open ``Connection`` and performs ZODB
            writes.  Must not commit or abort the transaction.
        max_retries: Maximum number of retry attempts.
        delay: Initial delay between retries (doubles each retry).

    Returns:
        The return value of fn.

    Raises:
        ZODB.POSException.ConflictError: If all retries are exhausted.
        Exception: Any non-ConflictError raised by fn.
    """
    last_exc: Exception | None = None

    for attempt in range(max_retries):
        conn = open_connection()
        try:
            result = fn(conn)
            transaction.commit()
            return result
        except ZODB.POSException.ConflictError as exc:
            transaction.abort()
            last_exc = exc
            wait = delay * (2**attempt)
            logger.warning(
                "ConflictError on attempt %d/%d — retrying in %.2fs",
                attempt + 1,
                max_retries,
                wait,
            )
            time.sleep(wait)
        except Exception:
            transaction.abort()
            raise
        finally:
            conn.close()

    raise last_exc  # type: ignore[misc]


def close_db() -> None:
    """Close the database (call at shutdown)."""
    global _db
    if _db is not None:
        _db.close()
        _db = None
        logger.info("ZODB closed.")
