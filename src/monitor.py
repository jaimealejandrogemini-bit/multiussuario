"""Async health-check monitor for network devices."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
from typing import Any
import transaction
import yaml
from ZODB.Connection import Connection

from src.db import open_connection, with_retry
from src.models import Device
from src.noc_state import update_device_status

logger = logging.getLogger(__name__)

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INVENTORY_PATH = os.environ.get(
    "INVENTORY_PATH",
    os.path.join(_PROJECT_ROOT, "inventory.yaml"),
)
CHECK_INTERVAL = int(os.environ.get("CHECK_INTERVAL_SECONDS", "10"))
HTTP_TIMEOUT = float(os.environ.get("HTTP_TIMEOUT", "3.0"))


def load_inventory() -> dict[str, Any]:
    """Load device inventory from YAML file.

    Uses utf-8-sig to transparently strip a leading UTF-8 BOM if present,
    keeping the 'devices' key intact regardless of editor settings.
    """
    with open(INVENTORY_PATH, encoding="utf-8-sig") as f:
        return yaml.safe_load(f)


def seed_devices_from_inventory() -> None:
    """Populate ZODB with devices from inventory.yaml if not present."""
    inventory = load_inventory()

    def _write(conn: Connection) -> None:
        root = conn.root()
        for dev_data in inventory.get("devices", []):
            dev_id = dev_data["id"]
            if dev_id not in root["devices"]:
                device = Device(
                    device_id=dev_id,
                    name=dev_data["name"],
                    device_type=dev_data["type"],
                    host=dev_data["host"],
                    port=dev_data["port"],
                    owner_client=dev_data["owner_client"],
                )
                device.service_ids.extend(dev_data.get("services", []))
                # Cargar nuevos campos de NOC
                device.location_city = dev_data.get("city", "Unknown")
                device.uplink_id = dev_data.get("uplink_id")
                root["devices"][dev_id] = device
                logger.info("Seeded device: %s (%s)", dev_id, device.location_city)

    with_retry(_write)


async def check_device(
    device: Device | dict[str, Any],
    client: httpx.AsyncClient | None = None,
) -> bool:
    """Perform a health-check on a single device via TCP.

    Retries up to 3 times with a 0.5 s delay between attempts to minimise
    false negatives caused by transient connection jitter.

    Accepts either a live ``Device`` (with a still-open ZODB connection) or a
    plain dict snapshot with keys ``device_id``, ``host`` and ``port``. The
    snapshot form decouples health-checking from the ZODB connection lifetime.
    """
    if isinstance(device, dict):
        host = device["host"]
        port = device["port"]
    else:
        host = device.host
        port = device.port

    for attempt in range(3):
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout=HTTP_TIMEOUT
            )
            writer.close()
            await writer.wait_closed()
            return True
        except Exception:
            if attempt == 2:
                return False
            await asyncio.sleep(0.5)
    return False


async def run_health_checks(
    devices: list[Device] | list[dict[str, Any]],
) -> dict[str, bool]:
    """Check all devices concurrently via TCP."""
    ids = [
        d["device_id"] if isinstance(d, dict) else d.device_id for d in devices
    ]
    tasks = [check_device(d) for d in devices]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    status_map: dict[str, bool] = {}
    for device_id, result in zip(ids, results):
        if isinstance(result, Exception):
            logger.error("Health check FAILED for %s: %s", device_id, result)
            status_map[device_id] = False
        else:
            status_map[device_id] = bool(result)
            if not result:
                logger.warning("Health check %s returned DOWN", device_id)
    return status_map


def update_device_statuses(status_map: dict[str, bool]) -> list[str]:
    newly_down: list[str] = []
    for device_id, is_up in status_map.items():
        new_status = "up" if is_up else "down"
        changed = update_device_status(device_id, new_status, force=False)
        if new_status == "down" and changed:
            newly_down.append(device_id)
    return newly_down


async def monitor_loop(ticket_callback: Any = None) -> None:
    """Continuous monitoring loop. Runs forever until cancelled.

    Args:
        ticket_callback: Optional callable(device_id) called when a device goes
            down.  May be a plain synchronous function or an async coroutine
            function — both are handled transparently.
    """
    logger.info("Monitor loop started (interval=%ds)", CHECK_INTERVAL)
    while True:
        try:
            # Snapshot devices into plain dicts while the connection is open,
            # so the async health-checks below don't touch ZODB after close.
            conn = open_connection()
            try:
                root = conn.root()
                device_snapshots: list[dict[str, Any]] = [
                    {
                        "device_id": d.device_id,
                        "host": d.host,
                        "port": d.port,
                    }
                    for d in root["devices"].values()
                ]
                transaction.abort()
            finally:
                conn.close()

            status_map = await run_health_checks(device_snapshots)
            newly_down = update_device_statuses(status_map)

            for device_id in newly_down:
                logger.warning("Device DOWN: %s", device_id)
                if ticket_callback is not None:
                    if inspect.iscoroutinefunction(ticket_callback):
                        await ticket_callback(device_id)
                    else:
                        await asyncio.to_thread(ticket_callback, device_id)

        except asyncio.CancelledError:
            logger.info("Monitor loop cancelled.")
            raise
        except Exception as exc:
            logger.error("Monitor loop error: %s", exc, exc_info=True)

        await asyncio.sleep(CHECK_INTERVAL)
