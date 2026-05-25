"""Centralized NOC State Manager."""

from __future__ import annotations

import logging

from src.db import with_retry

logger = logging.getLogger(__name__)


def update_device_status(device_id: str, new_status: str, force: bool = False) -> bool:
    """Updates device status and propagates to associated services.

    Returns:
        True if the status actually changed (transition), False if already
        at the requested status or device not found / overridden.
    """
    changed = False

    def _write(conn):
        nonlocal changed
        root = conn.root()
        overrides = root.get("device_overrides", {})

        if not force and device_id in overrides:
            return

        device = root["devices"].get(device_id)
        if device and device.status != new_status:
            device.status = new_status
            for svc_id in device.service_ids:
                svc = root["services"].get(svc_id)
                if svc:
                    svc.status = new_status
            changed = True
            logger.info("NOCState: %s updated to %s", device_id, new_status)

    with_retry(_write)
    return changed


def set_override(device_id: str, status: str | None) -> None:
    """Manually override device status.

    When *status* is ``"down"`` the device is force-set to DOWN and the
    monitor will not touch it.  When *status* is ``None`` the device is
    force-set to **UP** (i.e. an override of ``"up"`` is created), so the
    monitor never reverts it — this is what "Restaurar" and
    "Levantar Router" do.
    """
    target = status if status is not None else "up"

    def _write(conn):
        root = conn.root()
        if "device_overrides" not in root:
            root["device_overrides"] = {}

        root["device_overrides"][device_id] = target

        device = root["devices"].get(device_id)
        if device:
            device.status = target

    with_retry(_write)
