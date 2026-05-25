"""Shared test fixtures for TelcoOps-Mini."""

import os

import pytest
import transaction
import ZODB
import ZODB.MappingStorage
from persistent.mapping import PersistentMapping

# Use in-memory storage for all tests
os.environ["ZODB_PATH"] = ":memory:"
os.environ["OLLAMA_HOST"] = "http://localhost:11434"
os.environ["INVENTORY_PATH"] = "inventory.yaml"

# Root keys required by every subsystem
_ROOT_KEYS = ("users", "devices", "tickets", "services", "links")


@pytest.fixture
def memory_db(monkeypatch):
    """Provide an isolated in-memory ZODB instance for each test.

    Patches ``src.db._db`` so that every call to ``open_connection()`` /
    ``get_db()`` inside the test uses this fresh in-memory database instead
    of the global file-backed one.  The fixture also clears the auth module's
    in-memory session store so session state never leaks between tests.
    """
    import src.auth as auth_module
    import src.db as db_module

    storage = ZODB.MappingStorage.MappingStorage()
    db = ZODB.DB(storage)
    monkeypatch.setattr(db_module, "_db", db)

    # Bootstrap root structure
    conn = db.open()
    root = conn.root()
    for key in _ROOT_KEYS:
        if key not in root:
            root[key] = PersistentMapping()
    transaction.commit()
    conn.close()

    # Ensure in-memory sessions start clean for each test
    monkeypatch.setattr(auth_module, "_sessions", {})

    yield db

    db.close()
    monkeypatch.setattr(db_module, "_db", None)
