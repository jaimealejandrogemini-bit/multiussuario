"""Persistent domain objects for TelcoOps-Mini (ZODB)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from persistent import Persistent
from persistent.list import PersistentList
from persistent.mapping import PersistentMapping

Role = Literal["admin", "tech", "client"]
TicketStatus = Literal["open", "in_progress", "closed"]
TicketSource = Literal["auto", "manual"]
DeviceType = Literal["router", "switch", "olt", "edfa", "link"]
DeviceStatus = Literal["up", "down", "unknown"]


class User(Persistent):
    """System user with role-based access."""

    def __init__(
        self,
        username: str,
        hashed_password: str,
        role: Role,
        full_name: str,
    ) -> None:
        self.username = username
        self.hashed_password = hashed_password
        self.role = role
        self.full_name = full_name
        self.created_at: datetime = datetime.utcnow()

    def __repr__(self) -> str:
        return f"<User {self.username} ({self.role})>"


class Service(Persistent):
    """A network service associated with a client and a device."""

    def __init__(
        self,
        service_id: str,
        name: str,
        client_username: str,
        device_id: str,
    ) -> None:
        self.service_id = service_id
        self.name = name
        self.client_username = client_username
        self.device_id = device_id
        self.status: DeviceStatus = "unknown"
        self.latency_ms: float = 0.0
        self.bandwidth_mbps: float = 0.0

    def __repr__(self) -> str:
        return f"<Service {self.service_id} ({self.status})>"


class Device(Persistent):
    """A network device in the inventory."""

    def __init__(
        self,
        device_id: str,
        name: str,
        device_type: DeviceType,
        host: str,
        port: int,
        owner_client: str,
    ) -> None:
        self.device_id = device_id
        self.name = name
        self.device_type = device_type
        self.host = host
        self.port = port
        self.owner_client = owner_client
        self.status: DeviceStatus = "unknown"
        self.last_check: datetime | None = None
        self.service_ids: PersistentList[str] = PersistentList()
        # Atributos de especializacion Telecom (NOC)
        self.optical_power_dbm: float = 0.0
        self.temperature_c: float = 0.0
        self.uplink_id: str | None = None  # Para topologia de grafos
        self.location_city: str = "Unknown"

    def __repr__(self) -> str:
        return f"<Device {self.name} ({self.status})>"


class Ticket(Persistent):
    """Support ticket.

    Created automatically by the monitor when a device goes down (``source =
    "auto"``) OR manually by a client through the GUI (``source = "manual"``,
    carries a ``description`` written by the client).
    """

    def __init__(
        self,
        device_id: str,
        device_name: str,
        client_username: str,
        assigned_tech: str | None = None,
        source: TicketSource = "auto",
        description: str = "",
    ) -> None:
        self.ticket_id: str = str(uuid.uuid4())[:8]
        self.device_id = device_id
        self.device_name = device_name
        self.client_username = client_username
        self.assigned_tech = assigned_tech
        self.status: TicketStatus = "open"
        self.source: TicketSource = source
        self.description: str = description
        self.created_at: datetime = datetime.utcnow()
        self.updated_at: datetime = datetime.utcnow()
        self.notes: PersistentList[str] = PersistentList()

    def add_note(self, note: str) -> None:
        """Add a timestamped note to this ticket."""
        timestamp = datetime.utcnow().strftime("%Y-%m-%d %H:%M")
        self.notes.append(f"[{timestamp}] {note}")
        self.updated_at = datetime.utcnow()

    def close(self, closing_note: str = "") -> None:
        """Mark the ticket as closed."""
        self.status = "closed"
        self.updated_at = datetime.utcnow()
        if closing_note:
            self.add_note(f"Cerrado: {closing_note}")

    def __repr__(self) -> str:
        return f"<Ticket {self.ticket_id} device={self.device_id} status={self.status}>"


class Link(Persistent):
    """A network link (edge) between two devices in the topology graph."""

    def __init__(
        self,
        link_id: str,
        source_id: str,
        target_id: str,
        link_type: str = "fiber",
        distance_km: float = 0.0,
        latency_ms: float = 0.0,
        status: DeviceStatus = "unknown",
    ) -> None:
        self.link_id = link_id
        self.source_id = source_id
        self.target_id = target_id
        self.link_type = link_type
        self.distance_km = distance_km
        self.latency_ms = latency_ms
        self.status: DeviceStatus = status
        self.created_at: datetime = datetime.utcnow()

    def __repr__(self) -> str:
        return f"<Link {self.link_id}: {self.source_id} -- {self.target_id}>"


def make_db_root() -> PersistentMapping:
    """Create the initial root structure for ZODB."""
    root = PersistentMapping()
    root["users"] = PersistentMapping()
    root["devices"] = PersistentMapping()
    root["tickets"] = PersistentMapping()
    root["services"] = PersistentMapping()
    root["links"] = PersistentMapping()
    return root
