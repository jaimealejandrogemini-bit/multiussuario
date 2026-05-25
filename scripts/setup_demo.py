"""Set up a realistic demo scenario for cliente1.

- dev-002 (Switch Planta Baja) → DOWN
- svc-002 (VPN Corporativa) → DOWN
- Open ticket on dev-002 assigned to tecnico1, with 2 tech notes.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.auth import seed_default_users, seed_services
from src.db import close_db, init_db, with_retry
from src.monitor import seed_devices_from_inventory
from src.tickets import create_ticket, get_tickets_for_client


def main() -> int:
    init_db(os.environ.get("ZODB_PATH", "data/Data.fs"))
    seed_default_users()
    seed_devices_from_inventory()
    seed_services()

    # Force dev-002 + svc-002 DOWN
    def _force_down(conn):
        root = conn.root()
        dev = root["devices"].get("dev-002")
        if dev is not None:
            dev.status = "down"
        for svc in root["services"].values():
            if svc.device_id == "dev-002":
                svc.status = "down"

    with_retry(_force_down)

    # Open ticket on dev-002 if not already
    existing = [
        t for t in get_tickets_for_client("cliente1")
        if t.device_id == "dev-002" and t.status != "closed"
    ]
    if existing:
        ticket_id = existing[0].ticket_id
        print(f"OK: ticket abierto ya existia: #{ticket_id}")
    else:
        ticket = create_ticket("dev-002")
        ticket_id = ticket.ticket_id if ticket else "?"
        print(f"OK: ticket nuevo creado: #{ticket_id}")

    # Enrich ticket with tech assignment and notes
    def _enrich(conn):
        root = conn.root()
        for t in root["tickets"].values():
            if t.ticket_id == ticket_id:
                t.assigned_tech = "tecnico1"
                t.status = "in_progress"
                if not t.notes:
                    ts = datetime.utcnow().strftime("%Y-%m-%d %H:%M")
                    t.notes.append(
                        f"[{ts}] Tecnico en sitio, revisando alimentacion del switch"
                    )
                    t.notes.append(
                        f"[{ts}] Detectado puerto SFP defectuoso, solicitando repuesto"
                    )

    with_retry(_enrich)
    print(f"OK: escenario listo. Logueate como cliente1/client123 y pregunta")
    print(f"    al chat: 'Que pasa con mi servicio?'")
    close_db()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
