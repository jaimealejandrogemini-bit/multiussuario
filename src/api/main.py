"""FastAPI application for TelcoOps-Mini NOC."""

from __future__ import annotations

import logging

import transaction
from fastapi import Body, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from src.auth import login as auth_login
from src.auth import seed_default_users
from src.backup import run_backup
from src.db import get_root, init_db, open_connection
from src.llm import ping as llm_ping
from src.monitor import set_device_override
from src.tickets import get_all_open_tickets
from src.topology import (
    find_critical_links,
    find_impacted_devices,
    find_path,
    get_graph_data,
)

logger = logging.getLogger(__name__)

app = FastAPI(title="TelcoOps NOC API")

class LoginRequest(BaseModel):
    username: str
    password: str

class ChatRequest(BaseModel):
    message: str
    username: str

@app.post("/auth/login")
async def login(req: LoginRequest):
    session = auth_login(req.username, req.password)
    if not session:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    return {
        "username": session.username,
        "full_name": session.full_name,
        "role": session.role
    }

@app.get("/devices/{device_id}/details")
async def get_device_details(device_id: str):
    conn = open_connection()
    try:
        root = get_root(conn)
        dev = root["devices"].get(device_id)
        if not dev:
            raise HTTPException(status_code=404, detail="Dispositivo no encontrado")

        return {
            "id": dev.device_id,
            "name": dev.name,
            "status": dev.status,
            "city": dev.location_city,
            "power": dev.optical_power_dbm,
            "latency": 5.0 + (dev.temperature_c * 0.1),
            "temp": dev.temperature_c
        }
    finally:
        conn.close()

@app.post("/chat")
async def chat(req: ChatRequest):
    try:
        from src.llm import _handle_chat_request
        class MockBridge:
            def __init__(self): self.responses = []
            def send_response(self, resp): self.responses.append(resp)
        bridge = MockBridge()

        request = {"message": req.message, "history": []}
        _handle_chat_request(request, bridge, req.username)

        full_response = ""
        for r in bridge.responses:
            if r.get("action") == "chat_done":
                full_response = r.get("full_text")
                break

        return {"response": full_response or "El asistente no pudo procesar la solicitud técnica."}
    except Exception as e:
        logger.error(f"Chat Error: {e}")
        return {"response": f"Error interno: {str(e)}"}

@app.post("/devices/{device_id}/override")
async def override_device(device_id: str, status_data: dict = Body(...)):
    try:
        # status_data puede ser {"status": "down"} o {"status": "null"}
        status = status_data.get("status")
        set_device_override(device_id, status if status != "null" else None)
        return {"status": "ok"}
    except Exception as e:
        logger.error(f"Error en override: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/backup")
async def backup():
    try:
        run_backup()
        return {"status": "ok"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# Enable CORS for React development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/health")
async def health():
    return {"status": "ok", "llm": llm_ping()}

@app.get("/inventory/topology")
async def get_topology():
    """Return network topology as nodes and edges for graph visualization."""
    conn = open_connection()
    try:
        root = get_root(conn)
        devices = root["devices"]

        nodes = []
        edges = []

        for dev_id, dev in devices.items():
            nodes.append({
                "id": dev_id,
                "label": dev.name,
                "type": dev.device_type,
                "status": dev.status,
                "city": getattr(dev, "location_city", "Unknown"),
                "power": getattr(dev, "optical_power_dbm", 0.0)
            })

            # Create edge if uplink exists
            uplink_id = getattr(dev, "uplink_id", None)
            if uplink_id and uplink_id in devices:
                edges.append({
                    "from": uplink_id,
                    "to": dev_id,
                    "type": "fiber"
                })

        transaction.abort()
        return {"nodes": nodes, "edges": edges}
    finally:
        conn.close()

@ app.get("/topology/graph")
async def get_topology_graph():
    return get_graph_data()

@ app.get("/topology/path")
async def topology_path(source: str, target: str):
    path = find_path(source, target)
    if path is None:
        raise HTTPException(status_code=404, detail="No path found between devices")
    return {"path": path}

@ app.get("/topology/impact/{device_id}")
async def topology_impact(device_id: str):
    impacted = find_impacted_devices(device_id)
    return {"device_id": device_id, "impacted": impacted, "count": len(impacted)}

@ app.get("/topology/critical-links")
async def topology_critical_links():
    links = find_critical_links()
    return {"critical_links": links, "count": len(links)}

# Inicializar BD al cargar el módulo
try:
    init_db()
    seed_default_users()
    logger.info("Base de datos inicializada correctamente.")
except Exception as e:
    # Si falla el logger, imprimir a stderr
    print(f"Error inicializando BD: {e}")

@app.get("/tickets")
async def get_tickets():
    tickets = get_all_open_tickets()
    return [
        {
            "id": t.ticket_id,
            "device": t.device_name,
            "status": t.status,
            "created_at": t.created_at.isoformat(),
            "tech": t.assigned_tech
        } for t in tickets
    ]

@app.get("/monitoring/status")
async def get_monitoring_status():
    conn = open_connection()
    try:
        root = get_root(conn)
        status_update = {
            dev_id: dev.status
            for dev_id, dev in root["devices"].items()
        }
        transaction.abort()
        return {"type": "status_update", "data": status_update}
    finally:
        conn.close()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
