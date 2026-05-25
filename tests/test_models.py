"""Tests for domain models (models.py)."""

from src.models import Device, Service, Ticket, User


def test_user_creation():
    u = User("alice", "hashed", "tech", "Alice Smith")
    assert u.username == "alice"
    assert u.role == "tech"
    assert u.full_name == "Alice Smith"
    assert not hasattr(u, "active_tickets")


def test_device_creation():
    d = Device("dev-001", "Router A", "router", "10.0.0.1", 80, "cliente1")
    assert d.device_id == "dev-001"
    assert d.status == "unknown"
    assert d.last_check is None


def test_ticket_creation():
    t = Ticket("dev-001", "Router A", "cliente1", assigned_tech="tecnico1")
    assert t.device_id == "dev-001"
    assert t.status == "open"
    assert t.assigned_tech == "tecnico1"
    assert len(t.ticket_id) == 8


def test_ticket_add_note():
    t = Ticket("dev-001", "Router A", "cliente1")
    t.add_note("Revisando el equipo")
    assert len(t.notes) == 1
    assert "Revisando el equipo" in t.notes[0]


def test_ticket_close():
    t = Ticket("dev-001", "Router A", "cliente1")
    t.close("Equipo restablecido")
    assert t.status == "closed"
    assert any("Equipo restablecido" in note for note in t.notes)


def test_service_creation():
    s = Service("svc-001", "Internet Fibra", "cliente1", "dev-001")
    assert s.service_id == "svc-001"
    assert s.client_username == "cliente1"
    assert s.status == "unknown"


def test_user_roles():
    for role in ("admin", "tech", "client"):
        u = User("user", "hash", role, "Name")
        assert u.role == role
