"""Authentication: login, roles, in-memory sessions."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict

import bcrypt
import transaction
from ZODB.Connection import Connection

from src.db import open_connection, with_retry
from src.models import Role, Service, User

logger = logging.getLogger(__name__)

# In-memory session store: {session_id: Session}
_sessions: Dict[str, "Session"] = {}


@dataclass
class Session:
    """Active user session (stored only in RAM)."""

    session_id: str
    username: str
    role: Role
    full_name: str
    created_at: datetime = field(default_factory=datetime.utcnow)


def hash_password(plain: str) -> str:
    """Hash a plaintext password with bcrypt."""
    return bcrypt.hashpw(plain.encode(), bcrypt.gensalt()).decode()


def verify_password(plain: str, hashed: str) -> bool:
    """Verify a plaintext password against a bcrypt hash."""
    return bcrypt.checkpw(plain.encode(), hashed.encode())


def login(username: str, password: str) -> Session | None:
    """Authenticate user and create a session.

    Args:
        username: The username to authenticate.
        password: The plaintext password.

    Returns:
        A Session if credentials are valid, None otherwise.
    """
    conn = open_connection()
    try:
        root = conn.root()
        users = root.get("users", {})
        user: User | None = users.get(username)
        if user is None:
            logger.warning("Login attempt for unknown user: %s", username)
            return None
        if not verify_password(password, user.hashed_password):
            logger.warning("Bad password for user: %s", username)
            return None
        session = Session(
            session_id=str(uuid.uuid4()),
            username=user.username,
            role=user.role,
            full_name=user.full_name,
        )
        _sessions[session.session_id] = session
        logger.info("User %s logged in (role=%s)", username, user.role)
        return session
    finally:
        transaction.abort()
        conn.close()


def logout(session_id: str) -> None:
    """Remove a session from memory."""
    _sessions.pop(session_id, None)
    logger.info("Session %s logged out.", session_id)


def get_session(session_id: str) -> Session | None:
    """Retrieve an active session by ID."""
    return _sessions.get(session_id)


def create_user(
    username: str,
    password: str,
    role: Role,
    full_name: str,
) -> User:
    """Create and persist a new user.

    Args:
        username: Unique username.
        password: Plaintext password (will be hashed).
        role: One of 'admin', 'tech', 'client'.
        full_name: Display name.

    Returns:
        The created User object.

    Raises:
        ValueError: If the username already exists.
    """
    hashed = hash_password(password)
    user = User(
        username=username,
        hashed_password=hashed,
        role=role,
        full_name=full_name,
    )

    def _write(conn: Connection) -> User:
        root = conn.root()
        if username in root["users"]:
            raise ValueError(f"User '{username}' already exists.")
        root["users"][username] = user
        logger.info("Created user %s (role=%s)", username, role)
        return user

    return with_retry(_write)


def seed_default_users() -> None:
    """Insert default users if they don't already exist.

    Default users:
      - admin1 / admin123 (admin)
      - tecnico1 / tech123 (tech)
      - tecnico2 / tech456 (tech)
      - cliente1 / client123 (client)
      - cliente2 / client456 (client)
    """
    defaults = [
        ("admin1", "admin123", "admin", "Administrador Principal"),
        ("tecnico1", "tech123", "tech", "Juan Técnico"),
        ("tecnico2", "tech456", "tech", "María Técnico"),
        ("cliente1", "client123", "client", "Empresa ABC"),
        ("cliente2", "client456", "client", "Empresa XYZ"),
    ]

    def _write(conn: Connection) -> None:
        root = conn.root()
        for username, password, role, full_name in defaults:
            if username not in root["users"]:
                hashed = hash_password(password)
                root["users"][username] = User(username, hashed, role, full_name)  # type: ignore[arg-type]
                logger.info("Seeded user: %s", username)

    with_retry(_write)


def seed_services() -> None:
    """Insert default services linked to devices if they don't exist.

    Services match inventory.yaml svc-001..svc-005:
      - svc-001: Internet Fibra 100MB (cliente1, dev-001)
      - svc-002: VPN Corporativa (cliente1, dev-002)
      - svc-003: Internet Dedicado 50MB (cliente2, dev-003)
      - svc-004: Enlace MPLS Principal (cliente2, dev-004)
      - svc-005: Hosting Datacenter (cliente1, dev-005)
    """
    defaults = [
        ("svc-001", "Internet Fibra 100MB", "cliente1", "dev-001"),
        ("svc-002", "VPN Corporativa", "cliente1", "dev-002"),
        ("svc-003", "Internet Dedicado 50MB", "cliente2", "dev-003"),
        ("svc-004", "Enlace MPLS Principal", "cliente2", "dev-004"),
        ("svc-005", "Hosting Datacenter", "cliente1", "dev-005"),
    ]

    def _write(conn: Connection) -> None:
        root = conn.root()
        for svc_id, name, client, device_id in defaults:
            if svc_id not in root["services"]:
                root["services"][svc_id] = Service(svc_id, name, client, device_id)
                logger.info("Seeded service: %s", svc_id)

    with_retry(_write)
