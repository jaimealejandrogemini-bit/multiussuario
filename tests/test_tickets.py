"""Tests for ticket creation and assignment (tickets.py)."""

import transaction

from src.auth import create_user
from src.db import open_connection
from src.models import Device
from src.tickets import (
    close_ticket,
    create_manual_ticket,
    create_ticket,
    get_all_open_tickets,
    get_tickets_for_client,
    get_tickets_for_tech,
)


def _seed_device(device_id: str, owner: str = "cliente1") -> None:
    conn = open_connection()
    root = conn.root()
    device = Device(device_id, f"Device {device_id}", "router", "10.0.0.1", 80, owner)
    root["devices"][device_id] = device
    transaction.commit()
    conn.close()


def test_create_ticket(memory_db):
    _seed_device("dev-001")
    create_user("tecnico1", "pass", "tech", "Tech One")

    ticket = create_ticket("dev-001")
    assert ticket is not None
    assert ticket.device_id == "dev-001"
    assert ticket.status == "open"
    assert ticket.assigned_tech == "tecnico1"


def test_create_ticket_no_device(memory_db):
    result = create_ticket("nonexistent")
    assert result is None


def test_create_ticket_assigns_least_loaded_tech(memory_db):
    _seed_device("dev-001", "cliente1")
    _seed_device("dev-002", "cliente1")

    create_user("tech_a", "pass", "tech", "Tech A")
    create_user("tech_b", "pass", "tech", "Tech B")

    t1 = create_ticket("dev-001")
    # tech_a or tech_b gets it; whoever got it, dev-002 should go to the other
    t2 = create_ticket("dev-002")

    assert t1 is not None
    assert t2 is not None
    # The two tickets should not be assigned to the same tech (load balancing)
    assert t1.assigned_tech != t2.assigned_tech


def test_no_duplicate_open_tickets(memory_db):
    _seed_device("dev-dup")
    t1 = create_ticket("dev-dup")
    t2 = create_ticket("dev-dup")
    assert t1 is not None
    assert t2 is not None
    assert t1.ticket_id == t2.ticket_id


def test_close_ticket(memory_db):
    _seed_device("dev-001")
    create_user("tech1", "pass", "tech", "Tech One")
    ticket = create_ticket("dev-001")
    assert ticket is not None

    ok = close_ticket(ticket.ticket_id, "tech1", "Resuelto")
    assert ok is True

    tickets = get_tickets_for_tech("tech1")
    assert not any(t.ticket_id == ticket.ticket_id for t in tickets)


def test_get_tickets_for_client(memory_db):
    _seed_device("dev-001", "cliente1")
    create_ticket("dev-001")

    tickets = get_tickets_for_client("cliente1")
    assert len(tickets) >= 1
    assert all(t.client_username == "cliente1" for t in tickets)


def test_get_tickets_for_tech(memory_db):
    _seed_device("dev-001")
    create_user("techX", "pass", "tech", "Tech X")
    ticket = create_ticket("dev-001")
    assert ticket is not None

    tickets = get_tickets_for_tech("techX")
    assert any(t.ticket_id == ticket.ticket_id for t in tickets)


def test_get_all_open_tickets(memory_db):
    """get_all_open_tickets returns every ticket that is not closed."""
    _seed_device("dev-101", "cliente1")
    _seed_device("dev-102", "cliente2")
    create_user("tech_all", "pass", "tech", "Tech All")

    t1 = create_ticket("dev-101")
    t2 = create_ticket("dev-102")
    assert t1 is not None
    assert t2 is not None

    open_tickets = get_all_open_tickets()
    ids = {t.ticket_id for t in open_tickets}
    assert t1.ticket_id in ids
    assert t2.ticket_id in ids


def test_get_all_open_tickets_excludes_closed(memory_db):
    """Closed tickets must not appear in get_all_open_tickets."""
    _seed_device("dev-201")
    create_user("tech_closed", "pass", "tech", "Tech Closed")
    ticket = create_ticket("dev-201")
    assert ticket is not None

    close_ticket(ticket.ticket_id, "tech_closed", "Done")
    open_tickets = get_all_open_tickets()
    ids = {t.ticket_id for t in open_tickets}
    assert ticket.ticket_id not in ids


def test_close_ticket_nonexistent_returns_false(memory_db):
    """Attempting to close a non-existent ticket returns False."""
    result = close_ticket("no-such-id", "tech_any")
    assert result is False


def test_closing_ticket_releases_logical_load(memory_db):
    """Closing a ticket must reduce the assigned tech's logical load so the
    next ticket can be re-assigned to that tech if appropriate.

    This is the regression for BUG-002: load was previously counted from
    ``User.active_tickets`` (which could go stale).  It must now be counted
    from open tickets in ``root['tickets']``.  Closing a ticket should make
    that tech eligible again.
    """
    _seed_device("dev-A", "cliente1")
    _seed_device("dev-B", "cliente1")
    _seed_device("dev-C", "cliente1")
    create_user("tech_load_a", "pass", "tech", "A")
    create_user("tech_load_b", "pass", "tech", "B")

    # First two tickets get split between the two techs (load balancing).
    t1 = create_ticket("dev-A")
    t2 = create_ticket("dev-B")
    assert t1 is not None and t2 is not None
    assert t1.assigned_tech != t2.assigned_tech

    # Close t1: its tech now has zero open tickets, t2's tech has 1.
    closed_tech = t1.assigned_tech
    assert close_ticket(t1.ticket_id, closed_tech, "fixed") is True

    # Third ticket must go to whoever just got freed (lowest load now).
    t3 = create_ticket("dev-C")
    assert t3 is not None
    assert t3.assigned_tech == closed_tech


# ---------- Manual tickets (filed by the client through the GUI) ----------

def test_manual_ticket_without_device(memory_db):
    """A client can file a ticket with no specific device (slow internet, etc)."""
    create_user("tecnico1", "pass", "tech", "Tech One")
    t = create_manual_ticket("cliente1", "Internet muy lento desde ayer")
    assert t is not None
    assert t.source == "manual"
    assert t.client_username == "cliente1"
    assert t.device_id == "(sin dispositivo)"
    assert t.assigned_tech == "tecnico1"
    # The client's wording is preserved on the ticket and added to the notes.
    assert "Internet muy lento" in t.description
    assert any("Internet muy lento" in n for n in t.notes)


def test_manual_ticket_with_device(memory_db):
    """The client picks a device they own; the ticket references it."""
    _seed_device("dev-007", "cliente1")
    create_user("tecnico1", "pass", "tech", "Tech One")
    t = create_manual_ticket(
        "cliente1", "El router se reinicia solo", device_id="dev-007"
    )
    assert t is not None
    assert t.source == "manual"
    assert t.device_id == "dev-007"
    assert t.device_name == "Device dev-007"


def test_manual_ticket_rejects_empty_description(memory_db):
    create_user("tecnico1", "pass", "tech", "Tech One")
    assert create_manual_ticket("cliente1", "") is None
    assert create_manual_ticket("cliente1", "   ") is None


def test_manual_ticket_rejects_foreign_device(memory_db):
    """A client cannot open a manual ticket about another client's device."""
    _seed_device("dev-otro", "cliente2")
    create_user("tecnico1", "pass", "tech", "Tech One")
    t = create_manual_ticket(
        "cliente1", "Mi equipo falla", device_id="dev-otro"
    )
    assert t is None


def test_manual_ticket_rejects_unknown_device(memory_db):
    create_user("tecnico1", "pass", "tech", "Tech One")
    t = create_manual_ticket(
        "cliente1", "Hay un problema", device_id="dev-nope"
    )
    assert t is None


def test_manual_ticket_coexists_with_auto_ticket(memory_db):
    """An auto-ticket on the same device should NOT block a manual one.

    They capture different things (the probe failure vs. the client report);
    the duplicate-suppression rule only applies to auto+auto.
    """
    _seed_device("dev-009", "cliente1")
    create_user("tecnico1", "pass", "tech", "Tech One")
    auto = create_ticket("dev-009")
    manual = create_manual_ticket(
        "cliente1", "Sigue lento incluso despues del reinicio",
        device_id="dev-009",
    )
    assert auto is not None and manual is not None
    assert auto.ticket_id != manual.ticket_id
    assert auto.source == "auto"
    assert manual.source == "manual"


def test_auto_ticket_does_not_duplicate(memory_db):
    """Regression: two auto-tickets on the same down device must NOT spawn
    two tickets — only manual tickets bypass that suppression."""
    _seed_device("dev-010", "cliente1")
    create_user("tecnico1", "pass", "tech", "Tech One")
    t1 = create_ticket("dev-010")
    t2 = create_ticket("dev-010")
    assert t1 is not None and t2 is not None
    assert t1.ticket_id == t2.ticket_id  # same ticket returned
