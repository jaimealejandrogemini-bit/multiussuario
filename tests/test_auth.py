"""Tests for authentication (auth.py)."""

import pytest
import transaction

from src.auth import (
    create_user,
    hash_password,
    login,
    logout,
    seed_default_users,
    seed_services,
    verify_password,
)


def test_hash_and_verify():
    hashed = hash_password("secret123")
    assert verify_password("secret123", hashed)
    assert not verify_password("wrong", hashed)


def test_create_user(memory_db):
    user = create_user("alice", "pass123", "tech", "Alice Tech")
    assert user.username == "alice"
    assert user.role == "tech"


def test_create_duplicate_user_raises(memory_db):
    create_user("dup", "pass", "client", "Dup")
    with pytest.raises(ValueError, match="already exists"):
        create_user("dup", "pass", "client", "Dup2")


def test_login_success(memory_db):
    create_user("tech1", "mypassword", "tech", "Tech One")
    session = login("tech1", "mypassword")
    assert session is not None
    assert session.username == "tech1"
    assert session.role == "tech"
    assert session.session_id


def test_login_wrong_password(memory_db):
    create_user("tech2", "correct", "tech", "Tech Two")
    session = login("tech2", "wrong")
    assert session is None


def test_login_unknown_user(memory_db):
    session = login("nobody", "pass")
    assert session is None


def test_logout(memory_db):
    from src.auth import get_session
    create_user("tech3", "pass", "tech", "Tech Three")
    session = login("tech3", "pass")
    assert session is not None
    session_id = session.session_id
    assert get_session(session_id) is not None
    logout(session_id)
    assert get_session(session_id) is None


def test_seed_default_users_creates_all_roles(memory_db):
    """seed_default_users must insert at least one user of each role."""
    from src.db import open_connection

    seed_default_users()
    conn = open_connection()
    users = dict(conn.root()["users"])
    transaction.abort()
    conn.close()

    roles = {u.role for u in users.values()}
    assert "admin" in roles
    assert "tech" in roles
    assert "client" in roles


def test_seed_default_users_is_idempotent(memory_db):
    """Calling seed_default_users twice must not raise and must not duplicate users."""
    from src.db import open_connection

    seed_default_users()
    seed_default_users()  # second call should be a no-op

    conn = open_connection()
    count = len(conn.root()["users"])
    transaction.abort()
    conn.close()
    # Default seeds 5 users; exact count must stay stable
    assert count == 5


def test_seed_services_creates_services(memory_db):
    """seed_services must populate the 'services' collection."""
    from src.db import open_connection

    seed_services()
    conn = open_connection()
    services = dict(conn.root()["services"])
    transaction.abort()
    conn.close()

    assert len(services) >= 1
    for svc in services.values():
        assert svc.client_username
        assert svc.device_id


def test_seed_services_is_idempotent(memory_db):
    """Calling seed_services twice must not raise or duplicate entries."""
    from src.db import open_connection

    seed_services()
    seed_services()

    conn = open_connection()
    count = len(conn.root()["services"])
    transaction.abort()
    conn.close()
    assert count == 5  # exactly 5 default services


# ---------------------------------------------------------------------------
# Login coverage per role — admin / tech / client must each be able to log in
# with the default seeded credentials and the returned session must carry the
# matching role. Regression for any future refactor of seed_default_users.
# ---------------------------------------------------------------------------


def test_login_admin_role(memory_db):
    """Default admin user can log in and session.role == 'admin'."""
    seed_default_users()
    session = login("admin1", "admin123")
    assert session is not None
    assert session.role == "admin"
    assert session.username == "admin1"


def test_login_tech_role(memory_db):
    """Default tech user can log in and session.role == 'tech'."""
    seed_default_users()
    session = login("tecnico1", "tech123")
    assert session is not None
    assert session.role == "tech"
    assert session.username == "tecnico1"


def test_login_client_role(memory_db):
    """Default client user can log in and session.role == 'client'."""
    seed_default_users()
    session = login("cliente1", "client123")
    assert session is not None
    assert session.role == "client"
    assert session.username == "cliente1"
