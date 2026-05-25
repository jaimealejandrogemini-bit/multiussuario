"""End-to-end integration tests.

These tests exercise the full backend pipeline against a real in-memory ZODB:

    seed_default_users
        -> seed_services
        -> seed_devices_from_inventory
        -> monitor_loop (one tick) with patched health checks
        -> create_ticket callback fires
        -> close_ticket flips state and frees the technician

No GUI, no Ollama, no real network — just the production code paths driving
real domain objects so a regression in any one module shows up here.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import pytest
import transaction

import src.monitor as monitor_module
from src.auth import seed_default_users, seed_services
from src.db import open_connection
from src.monitor import monitor_loop, seed_devices_from_inventory
from src.tickets import (
    close_ticket,
    create_ticket,
    get_all_open_tickets,
    get_tickets_for_client,
)

_ALL_DEVICE_IDS = ("dev-001", "dev-002", "dev-003")


def _write_inventory(path: Path) -> None:
    """Write a minimal inventory.yaml (no overrides — handled via patches)."""
    path.write_text(
        "devices:\n"
        '  - id: "dev-001"\n'
        '    name: "Router Central"\n'
        '    type: "router"\n'
        '    host: "127.0.0.1"\n'
        "    port: 18001\n"
        '    owner_client: "cliente1"\n'
        "    services:\n"
        '      - "svc-001"\n'
        '  - id: "dev-002"\n'
        '    name: "Switch Planta Baja"\n'
        '    type: "switch"\n'
        '    host: "127.0.0.1"\n'
        "    port: 18001\n"
        '    owner_client: "cliente1"\n'
        "    services:\n"
        '      - "svc-002"\n'
        '  - id: "dev-003"\n'
        '    name: "Router Sucursal Norte"\n'
        '    type: "router"\n'
        '    host: "127.0.0.1"\n'
        "    port: 18001\n"
        '    owner_client: "cliente2"\n'
        "    services:\n"
        '      - "svc-003"\n'
        "links:\n"
        '  - from: "dev-001"\n'
        '    to: "dev-002"\n'
        "    type: fiber\n"
        "    distance_km: 2.0\n",
        encoding="utf-8",
    )


async def _drive_monitor_until_callback(
    expected_hits: int, timeout: float = 2.0, mock_results: dict[str, bool] | None = None,
) -> list[str]:
    """Run monitor_loop until ``expected_hits`` tickets have been created.

    Args:
        mock_results: Mapping of device_id -> is_up to patch check_device with.
            If None, all devices are considered down.
    """
    if mock_results is None:
        mock_results = {}

    hits: list[str] = []

    async def _fake_check(device):
        did = device["device_id"] if isinstance(device, dict) else device.device_id
        return mock_results.get(did, True)  # default: up

    async def on_down(device_id: str) -> None:
        await asyncio.to_thread(create_ticket, device_id)
        hits.append(device_id)

    task = asyncio.create_task(monitor_loop(ticket_callback=on_down))
    deadline = asyncio.get_event_loop().time() + timeout
    try:
        with patch.object(monitor_module, "check_device", _fake_check):
            while len(hits) < expected_hits:
                await asyncio.sleep(0.05)
                if asyncio.get_event_loop().time() > deadline:
                    break
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    return hits


@pytest.mark.asyncio
async def test_e2e_device_down_creates_ticket_and_close_resolves(
    memory_db, tmp_path, monkeypatch
):
    """End-to-end happy path.

    1. Seed users, services, devices.
    2. Simulate dev-001 down via patched check_device.
    3. Run monitor_loop for one tick.
    4. Verify ticket exists, is assigned to a real tech, and the client sees it.
    5. Close the ticket; verify it disappears from open queues.
    """
    inventory_file = tmp_path / "inventory.yaml"
    _write_inventory(inventory_file)
    monkeypatch.setattr(monitor_module, "INVENTORY_PATH", str(inventory_file))
    monkeypatch.setattr(monitor_module, "CHECK_INTERVAL", 999)

    seed_default_users()
    seed_services()
    seed_devices_from_inventory()

    mock_results = {"dev-001": False, "dev-002": True, "dev-003": True}
    hits = await _drive_monitor_until_callback(
        expected_hits=1, timeout=2.0, mock_results=mock_results,
    )
    assert "dev-001" in hits, "monitor_loop must invoke callback for dev-001"

    open_tickets = get_all_open_tickets()
    assert len(open_tickets) == 1
    ticket = open_tickets[0]
    assert ticket.device_id == "dev-001"
    assert ticket.client_username == "cliente1"
    # Must be assigned to one of the seeded techs.
    assert ticket.assigned_tech in {"tecnico1", "tecnico2"}

    # Client sees the ticket in their view.
    client_tickets = get_tickets_for_client("cliente1")
    assert any(t.ticket_id == ticket.ticket_id for t in client_tickets)

    # Closing it removes it from the open list and flips status.
    assert close_ticket(ticket.ticket_id, ticket.assigned_tech, "Resuelto") is True
    assert get_all_open_tickets() == []

    conn = open_connection()
    try:
        persisted = conn.root()["tickets"][ticket.ticket_id]
        assert persisted.status == "closed"
        # Closing note was recorded.
        assert any("Resuelto" in note for note in persisted.notes)
    finally:
        transaction.abort()
        conn.close()


@pytest.mark.asyncio
async def test_e2e_two_devices_down_balance_between_techs(
    memory_db, tmp_path, monkeypatch
):
    """Two near-simultaneous device failures must produce two distinct tickets
    that are split between the available technicians by load balancing.
    """
    inventory_file = tmp_path / "inventory.yaml"
    _write_inventory(inventory_file)
    monkeypatch.setattr(monitor_module, "INVENTORY_PATH", str(inventory_file))
    monkeypatch.setattr(monitor_module, "CHECK_INTERVAL", 999)

    seed_default_users()
    seed_services()
    seed_devices_from_inventory()

    mock_results = {"dev-001": False, "dev-002": True, "dev-003": False}
    hits = await _drive_monitor_until_callback(
        expected_hits=2, timeout=2.5, mock_results=mock_results,
    )
    assert set(hits) == {"dev-001", "dev-003"}

    open_tickets = get_all_open_tickets()
    device_ids = {t.device_id for t in open_tickets}
    assert device_ids == {"dev-001", "dev-003"}, (
        f"Expected one ticket per downed device, got: "
        f"{[t.device_id for t in open_tickets]}"
    )

    # Both tickets must not pile up on the same tech: load balancing should
    # put them on different techs (we seed two techs by default).
    assignments = Counter(t.assigned_tech for t in open_tickets)
    assert set(assignments.keys()) == {"tecnico1", "tecnico2"}
    assert all(count == 1 for count in assignments.values())


@pytest.mark.asyncio
async def test_backup_restore_preserves_overrides(tmp_path):
    """Backup taken while devices have override="up" must preserve that
    state after restore.

    The test uses a real file-based Data.fs in a temp directory so the
    full backup/restore cycle (tar.gz → extract → re-init) can be exercised.
    """
    zodb_path = tmp_path / "data" / "Data.fs"
    zodb_path.parent.mkdir(parents=True, exist_ok=True)

    import src.db as db_module
    import src.backup as backup_module

    # Write a minimal inventory before patching env
    inventory_file = tmp_path / "inventory.yaml"
    inventory_file.write_text(
        "devices:\n"
        '  - id: "dev-001"\n'
        '    name: "Router Central"\n'
        '    type: "router"\n'
        '    host: "127.0.0.1"\n'
        "    port: 18001\n"
        '    owner_client: "cliente1"\n'
        "    services: []\n"
        '  - id: "dev-002"\n'
        '    name: "Switch PB"\n'
        '    type: "switch"\n'
        '    host: "127.0.0.1"\n'
        "    port: 18001\n"
        '    owner_client: "cliente2"\n'
        "    services: []\n"
        "links: []\n",
        encoding="utf-8",
    )

    # Patch environment so backup/restore use the temp file
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("ZODB_PATH", str(zodb_path))
    monkeypatch.setenv("INVENTORY_PATH", str(inventory_file))

    # --- Phase 1: fresh DB with overrides ---
    db_module.close_db()
    monkeypatch.setattr(db_module, "_db", None)
    db_module.init_db(str(zodb_path))

    from src.monitor import seed_devices_from_inventory
    from src.auth import seed_default_users

    monkeypatch.setattr("src.monitor.INVENTORY_PATH", str(inventory_file))

    seed_default_users()
    seed_devices_from_inventory()

    from src.noc_state import set_override

    set_override("dev-001", None)  # override="up"
    set_override("dev-002", None)  # override="up"

    # Verify overrides are in place
    conn = db_module.open_connection()
    root = conn.root()
    assert root["device_overrides"]["dev-001"] == "up"
    assert root["device_overrides"]["dev-002"] == "up"
    assert root["devices"]["dev-001"].status == "up"
    transaction.abort()
    conn.close()

    # --- Phase 2: backup ---
    backup_dir = tmp_path / "backups"
    backup_path = backup_module._backup_now(str(zodb_path), str(backup_dir))

    assert backup_path.endswith(".tar.gz")
    assert Path(backup_path).exists()

    # --- Phase 3: close DB, restore ---
    db_module.close_db()
    monkeypatch.setattr(db_module, "_db", None)

    overrides = backup_module.restore_backup(backup_path)

    # overrides must have been extracted from the archive
    assert overrides is not None
    assert overrides["dev-001"] == "up"
    assert overrides["dev-002"] == "up"

    # Re-init DB from the restored Data.fs
    db_module.init_db(str(zodb_path))

    # Apply overrides (as the admin worker does)
    for dev_id, status in overrides.items():
        set_override(dev_id, status)

    # --- Phase 4: verify ---
    conn = db_module.open_connection()
    root = conn.root()
    assert "device_overrides" in root
    assert root["device_overrides"]["dev-001"] == "up"
    assert root["device_overrides"]["dev-002"] == "up"
    assert root["devices"]["dev-001"].status == "up"
    assert root["devices"]["dev-002"].status == "up"
    transaction.abort()
    conn.close()

    # Cleanup
    db_module.close_db()
    monkeypatch.setattr(db_module, "_db", None)
    monkeypatch.undo()
