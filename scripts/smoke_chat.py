"""Standalone smoke test for the LLM ticket-analysis chatbot — no GUI, no login.

Sets up a realistic scenario for cliente1:
  1. Forces dev-002 (Switch Planta Baja) to DOWN status in ZODB.
  2. Creates an open ticket against dev-002 assigned to tecnico1.
  3. Adds a couple of technician notes to the ticket.
  4. Reads the full snapshot the GUI would build.
  5. Runs 3 representative customer questions through the model.

If the answers reference the ticket #ID, the device by name, the technician
and the notes, the ticket-analysis integration is working.
"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Force stdout to UTF-8 so the LLM's Spanish output (with accents and quotes)
# does not crash on Windows' default cp1252 encoding.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import httpx
import transaction

from src.auth import seed_default_users, seed_services
from src.db import close_db, get_root, init_db, open_connection, with_retry
from src.llm import OLLAMA_HOST, OLLAMA_MODEL, _build_payload, _build_system_prompt
from src.monitor import seed_devices_from_inventory
from src.tickets import create_ticket, get_tickets_for_client
from datetime import datetime


def _force_scenario() -> str:
    """Force dev-002 DOWN, create an open ticket on it, add tech notes.

    Returns:
        The ticket_id created (or reused).
    """
    def _make_down(conn):
        root = conn.root()
        dev = root["devices"].get("dev-002")
        if dev is not None:
            dev.status = "down"
        for svc in root["services"].values():
            if svc.device_id == "dev-002":
                svc.status = "down"

    with_retry(_make_down)

    # Reuse existing open ticket on dev-002 if any, else create.
    existing = [
        t
        for t in get_tickets_for_client("cliente1")
        if t.device_id == "dev-002" and t.status != "closed"
    ]
    if existing:
        ticket_id = existing[0].ticket_id
    else:
        ticket = create_ticket("dev-002")
        ticket_id = ticket.ticket_id if ticket is not None else None
        if ticket_id is None:
            # Fallback: look it up
            ticket_id = [
                t.ticket_id
                for t in get_tickets_for_client("cliente1")
                if t.device_id == "dev-002" and t.status != "closed"
            ][0]

    # Force assigned_tech and add notes.
    def _enrich(conn):
        root = conn.root()
        for t in root["tickets"].values():
            if t.ticket_id == ticket_id:
                t.assigned_tech = "tecnico1"
                t.status = "in_progress"
                t.notes.append(
                    f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M')}] "
                    "Tecnico en sitio, revisando alimentacion del switch"
                )
                t.notes.append(
                    f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M')}] "
                    "Detectado puerto SFP defectuoso, solicitando repuesto"
                )

    with_retry(_enrich)
    return ticket_id


def _read_cliente1_snapshot() -> dict:
    now = datetime.utcnow()

    def _age(c: datetime) -> str:
        mins = int((now - c).total_seconds() // 60)
        if mins < 1:
            return "hace menos de un minuto"
        if mins < 60:
            return f"hace {mins} minuto(s)"
        return f"hace {mins // 60} hora(s)"

    # Materialise EVERYTHING inside a single ZODB connection — Persistent
    # objects are lazy-loaded and accessing them after the connection closes
    # raises ConnectionStateError.
    conn = open_connection()
    try:
        root = get_root(conn)
        devices_by_id = {
            d.device_id: {
                "id": d.device_id,
                "name": d.name,
                "type": d.device_type,
                "status": d.status,
            }
            for d in root["devices"].values()
        }
        services = []
        for s in root["services"].values():
            if s.client_username != "cliente1":
                continue
            dev = devices_by_id.get(s.device_id, {})
            services.append(
                {
                    "id": s.service_id,
                    "name": s.name,
                    "status": s.status,
                    "device_id": s.device_id,
                    "device_name": dev.get("name", s.device_id),
                }
            )
        devices = [
            d for d in devices_by_id.values()
            if any(svc["device_id"] == d["id"] for svc in services)
        ]

        all_tickets = [
            t for t in root["tickets"].values()
            if t.client_username == "cliente1"
        ]
        open_tickets = [
            {
                "id": t.ticket_id,
                "device": t.device_name,
                "status": t.status,
                "assigned_tech": t.assigned_tech or "sin asignar",
                "created_at": t.created_at.strftime("%Y-%m-%d %H:%M"),
                "age": _age(t.created_at),
                "last_update": t.updated_at.strftime("%Y-%m-%d %H:%M"),
                "notes": list(t.notes)[-3:],
            }
            for t in all_tickets
            if t.status != "closed"
        ]
        closed = sorted(
            [t for t in all_tickets if t.status == "closed"],
            key=lambda t: t.updated_at,
            reverse=True,
        )[:5]
        closed_recent_list = [
            {
                "id": t.ticket_id,
                "device": t.device_name,
                "created_at": t.created_at.strftime("%Y-%m-%d %H:%M"),
                "closed_at": t.updated_at.strftime("%Y-%m-%d %H:%M"),
                "assigned_tech": t.assigned_tech or "sin asignar",
                "notes": list(t.notes)[-3:],
            }
            for t in closed
        ]
        transaction.abort()
    finally:
        conn.close()

    return {
        "services": services,
        "devices": devices,
        "open_tickets": open_tickets,
        "closed_recent": closed_recent_list,
    }


def _ask(prompt_text: str, system_prompt: str) -> tuple[str, float]:
    payload = _build_payload(
        [{"role": "user", "content": prompt_text}], system_prompt, stream=False
    )
    t0 = time.monotonic()
    with httpx.Client(timeout=600.0) as client:
        resp = client.post(f"{OLLAMA_HOST}/api/chat", json=payload)
        resp.raise_for_status()
        data = resp.json()
    return data["message"]["content"], time.monotonic() - t0


def main() -> int:
    init_db(os.environ.get("ZODB_PATH", "data/Data.fs"))
    seed_default_users()
    seed_devices_from_inventory()
    seed_services()

    print("== Preparando escenario: dev-002 (Switch Planta Baja) DOWN ==")
    ticket_id = _force_scenario()
    print(f"   Ticket abierto/forzado: #{ticket_id}\n")

    snap = _read_cliente1_snapshot()
    print(f"== Snapshot ==")
    print(f"  Tickets abiertos: {len(snap['open_tickets'])}")
    for t in snap["open_tickets"]:
        print(
            f"    - #{t['id']} {t['device']} ({t['status']}) "
            f"tec={t['assigned_tech']} {t['age']}"
        )
        for n in t["notes"]:
            print(f"        nota: {n}")
    print(f"  Servicios: {[s['name'] + '=' + s['status'] for s in snap['services']]}")
    print()

    system_prompt = _build_system_prompt(
        "cliente1",
        snap["open_tickets"],
        snap["devices"],
        snap["services"],
        snap["closed_recent"],
    )

    questions = [
        "Que esta pasando con mi servicio?",
        f"Cuanto lleva abierto el ticket {ticket_id} y quien lo esta atendiendo?",
        "Cuando se va a resolver?",
    ]
    print(f"== Llamando a {OLLAMA_HOST} con {OLLAMA_MODEL} ==\n")
    for i, q in enumerate(questions, 1):
        print(f"---- Pregunta {i} ----")
        print(f"  CLIENTE: {q}")
        ans, dt = _ask(q, system_prompt)
        print(f"  AGENTE ({dt:.0f}s): {ans}\n")

    close_db()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
