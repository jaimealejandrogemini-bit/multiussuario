"""Ticket creation, assignment, and management."""

from __future__ import annotations

import logging

import transaction
from ZODB.Connection import Connection

from src.db import open_connection, with_retry
from src.models import Ticket

logger = logging.getLogger(__name__)


def _get_tech_with_least_load(users: dict, tickets: dict) -> str | None:
    """Return the username of the tech with the fewest open tickets.

    Counts open tickets directly from the tickets collection to avoid stale
    data in User.active_tickets (which can lag after unexpected failures).

    Args:
        users: The ZODB users mapping (root['users']).
        tickets: The ZODB tickets mapping (root['tickets']).

    Returns:
        Username of the least-loaded tech, or None if no techs exist.
    """
    techs = [u for u in users.values() if u.role == "tech"]
    if not techs:
        return None
    open_counts: dict[str, int] = {u.username: 0 for u in techs}
    for ticket in tickets.values():
        if ticket.status != "closed" and ticket.assigned_tech in open_counts:
            open_counts[ticket.assigned_tech] += 1
    return min(techs, key=lambda u: open_counts[u.username]).username


def create_ticket(device_id: str) -> Ticket | None:
    """Create an AUTOMATIC ticket for a downed device.

    Invoked by the monitor loop when a device transitions to DOWN. Suppresses
    duplicates: if there is already an open ticket for the same device, returns
    that one unchanged. Assigns to the tech with the fewest open tickets.

    Args:
        device_id: ID of the device that went down.

    Returns:
        The created Ticket, or None if device not found.
    """

    def _write(conn: Connection) -> Ticket | None:
        root = conn.root()
        device = root["devices"].get(device_id)
        if device is None:
            logger.error("Cannot create ticket: device %s not found.", device_id)
            return None

        # Avoid duplicate open tickets for the same device (auto only).
        # A manual ticket on the same device is allowed alongside an auto one
        # because they capture different information (client report vs. probe).
        for ticket in root["tickets"].values():
            if (
                ticket.device_id == device_id
                and ticket.status == "open"
                and getattr(ticket, "source", "auto") == "auto"
            ):
                logger.info(
                    "Auto-ticket already open for device %s.", device_id
                )
                return ticket

        assigned_tech = _get_tech_with_least_load(root["users"], root["tickets"])
        ticket = Ticket(
            device_id=device_id,
            device_name=device.name,
            client_username=device.owner_client,
            assigned_tech=assigned_tech,
            source="auto",
        )
        root["tickets"][ticket.ticket_id] = ticket
        logger.info(
            "Ticket %s created for device %s, assigned to %s",
            ticket.ticket_id,
            device_id,
            assigned_tech,
        )
        return ticket

    return with_retry(_write)


def create_manual_ticket(
    client_username: str,
    description: str,
    device_id: str | None = None,
) -> Ticket | None:
    """Create a MANUAL ticket reported by the client through the GUI.

    Use cases the automatic monitor cannot detect: slow internet, intermittent
    drops, mis-configurations, billing issues. The client writes a free-form
    description; the device is optional (some complaints aren't tied to a
    single piece of equipment).

    Manual tickets coexist with auto-tickets — they are NOT suppressed when an
    auto-ticket already exists on the same device, because they carry
    different information (the client's symptoms vs. the probe's failure).

    Args:
        client_username: The client filing the report.
        description: Free-form text written by the client (required).
        device_id: Optional device the report is about. If supplied, must
            belong to this client; if None, the ticket is created with
            ``device_id="(sin dispositivo)"``.

    Returns:
        The created Ticket, or None if device_id was supplied but invalid /
        not owned by the client.
    """
    description = (description or "").strip()
    if not description:
        logger.warning("Manual ticket rejected: empty description.")
        return None

    def _write(conn: Connection) -> Ticket | None:
        root = conn.root()
        device_name = "(sin dispositivo)"
        resolved_device_id = device_id or "(sin dispositivo)"
        if device_id:
            device = root["devices"].get(device_id)
            if device is None:
                logger.warning(
                    "Manual ticket rejected: device %s not found.", device_id
                )
                return None
            if device.owner_client != client_username:
                logger.warning(
                    "Manual ticket rejected: device %s not owned by %s.",
                    device_id, client_username,
                )
                return None
            device_name = device.name
            resolved_device_id = device.device_id

        assigned_tech = _get_tech_with_least_load(root["users"], root["tickets"])
        ticket = Ticket(
            device_id=resolved_device_id,
            device_name=device_name,
            client_username=client_username,
            assigned_tech=assigned_tech,
            source="manual",
            description=description,
        )
        # Seed the timeline with the client's report so the tech sees it
        # immediately in the notes section.
        ticket.add_note(f"Reporte del cliente: {description}")
        root["tickets"][ticket.ticket_id] = ticket
        logger.info(
            "Manual ticket %s created by %s (device=%s, tech=%s)",
            ticket.ticket_id,
            client_username,
            resolved_device_id,
            assigned_tech,
        )
        return ticket

    return with_retry(_write)


def close_ticket(ticket_id: str, tech_username: str, note: str = "") -> bool:
    """Close a ticket.

    Args:
        ticket_id: ID of the ticket to close.
        tech_username: The tech closing the ticket (must be assigned or admin).
        note: Optional closing note.

    Returns:
        True if closed successfully, False if ticket not found.
    """
    def _write(conn: Connection) -> bool:
        root = conn.root()
        ticket = root["tickets"].get(ticket_id)
        if ticket is None:
            return False
        ticket.close(note)
        logger.info("Ticket %s closed by %s.", ticket_id, tech_username)
        return True

    return with_retry(_write)


def get_tickets_for_client(client_username: str) -> list[Ticket]:
    """Return all tickets belonging to a client.

    Args:
        client_username: The client's username.

    Returns:
        List of Ticket objects.
    """
    conn = open_connection()
    try:
        root = conn.root()
        result = [
            t for t in root["tickets"].values()
            if t.client_username == client_username
        ]
        transaction.abort()
        return sorted(result, key=lambda t: t.created_at, reverse=True)
    finally:
        conn.close()


def get_tickets_for_tech(tech_username: str) -> list[Ticket]:
    """Return open tickets assigned to a tech.

    Args:
        tech_username: The tech's username.

    Returns:
        List of open Ticket objects assigned to this tech.
    """
    conn = open_connection()
    try:
        root = conn.root()
        result = [
            t for t in root["tickets"].values()
            if t.assigned_tech == tech_username and t.status != "closed"
        ]
        transaction.abort()
        return sorted(result, key=lambda t: t.created_at, reverse=True)
    finally:
        conn.close()


def get_all_open_tickets() -> list[Ticket]:
    """Return all open tickets (for admin view)."""
    conn = open_connection()
    try:
        root = conn.root()
        result = [t for t in root["tickets"].values() if t.status != "closed"]
        transaction.abort()
        return sorted(result, key=lambda t: t.created_at, reverse=True)
    finally:
        conn.close()
