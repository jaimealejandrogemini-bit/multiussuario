"""Tests for device health-check monitor (monitor.py)."""

import asyncio
from unittest.mock import patch

import pytest
import transaction

from src.db import open_connection
from src.models import Device, Service
from src.monitor import (
    check_device,
    run_health_checks,
    update_device_statuses,
)
from src.noc_state import set_override


def _make_device(device_id: str, host: str = "10.0.0.1") -> Device:
    return Device(device_id, "Test Device", "router", host, 80, "cliente1")


@pytest.mark.asyncio
async def test_check_device_connection_error():
    """Device that fails HTTP returns False."""
    device = _make_device("dev-fail", host="192.0.2.1")  # Documentation IP, unreachable
    result = await check_device(device)
    assert result is False


@pytest.mark.asyncio
async def test_run_health_checks_concurrent():
    """Multiple devices can be checked concurrently."""
    devices = [_make_device(f"dev-{i:03d}") for i in range(5)]
    results = await run_health_checks(devices)
    assert len(results) == 5
    assert all(v is False for v in results.values())  # all unreachable


def test_update_device_statuses_propagates_to_services(memory_db):
    """Service.status must mirror its device's status after update_device_statuses."""
    conn = open_connection()
    root = conn.root()
    device = Device("dev-001", "Router A", "router", "10.0.0.1", 80, "cliente1")
    device.service_ids.append("svc-001")
    root["devices"]["dev-001"] = device
    svc = Service("svc-001", "Internet Fibra", "cliente1", "dev-001")
    root["services"]["svc-001"] = svc
    transaction.commit()
    conn.close()

    newly_down = update_device_statuses({"dev-001": False})

    assert "dev-001" in newly_down

    conn2 = open_connection()
    root2 = conn2.root()
    assert root2["devices"]["dev-001"].status == "down"
    assert root2["services"]["svc-001"].status == "down"
    transaction.abort()
    conn2.close()

    # Restore to up; service should follow
    update_device_statuses({"dev-001": True})

    conn3 = open_connection()
    root3 = conn3.root()
    assert root3["devices"]["dev-001"].status == "up"
    assert root3["services"]["svc-001"].status == "up"
    transaction.abort()
    conn3.close()


def test_update_device_statuses_unknown_device_ignored(memory_db):
    """Devices not in ZODB should be silently skipped without raising."""
    newly_down = update_device_statuses({"dev-nonexistent": False})
    assert "dev-nonexistent" not in newly_down


@pytest.mark.asyncio
async def test_monitor_loop_calls_ticket_callback(memory_db):
    """monitor_loop triggers the ticket callback for newly-down devices."""
    conn = open_connection()
    root = conn.root()
    device = Device("dev-loop", "Loop Device", "router", "10.0.0.1", 80, "cliente1")
    root["devices"]["dev-loop"] = device
    transaction.commit()
    conn.close()

    import src.monitor as monitor_module
    original_interval = monitor_module.CHECK_INTERVAL
    monitor_module.CHECK_INTERVAL = 999

    callback_hits = []

    async def fake_callback(device_id: str) -> None:
        callback_hits.append(device_id)

    # Patch check_device to simulate a device that is down
    async def _fake_check(device):
        return False  # simulate unreachable

    try:
        with patch.object(monitor_module, "check_device", _fake_check):
            task = asyncio.create_task(
                monitor_module.monitor_loop(ticket_callback=fake_callback)
            )
            await asyncio.sleep(0.3)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    finally:
        monitor_module.CHECK_INTERVAL = original_interval

    assert "dev-loop" in callback_hits


def test_update_device_statuses_respects_overrides(memory_db):
    """Overridden devices must NOT have their status changed by
    update_device_statuses even when the health-check says DOWN."""
    conn = open_connection()
    root = conn.root()
    device = Device("dev-001", "Router A", "router", "10.0.0.1", 80, "cliente1")
    device.status = "up"
    root["devices"]["dev-001"] = device
    root["device_overrides"] = {"dev-001": "up"}
    transaction.commit()
    conn.close()

    newly_down = update_device_statuses({"dev-001": False})

    assert "dev-001" not in newly_down, "overridden device must NOT appear as newly down"

    conn2 = open_connection()
    root2 = conn2.root()
    assert root2["devices"]["dev-001"].status == "up"
    transaction.abort()
    conn2.close()


def test_update_device_statuses_respects_overrides_up(memory_db):
    """Override="up" also protects from monitor flipping to DOWN."""
    # First create a device in ZODB
    conn = open_connection()
    root = conn.root()
    device = Device("dev-001", "Router A", "router", "10.0.0.1", 80, "cliente1")
    root["devices"]["dev-001"] = device
    transaction.commit()
    conn.close()

    set_override("dev-001", None)  # sets override="up" and status="up"

    newly_down = update_device_statuses({"dev-001": False})

    assert "dev-001" not in newly_down

    conn = open_connection()
    root = conn.root()
    assert root["devices"]["dev-001"].status == "up"
    transaction.abort()
    conn.close()
