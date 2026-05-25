"""TelcoOps-Mini entry point."""

from __future__ import annotations

import asyncio
import http.server
import logging
import os
import socketserver
import sys
import threading
from logging.handlers import RotatingFileHandler

import FreeSimpleGUI as sg

from src.auth import seed_default_users, seed_services
from src.backup import start_scheduler, stop_scheduler
from src.db import close_db, init_db
from src.gui.admin_window import open_admin_window
from src.gui.client_window import open_client_window
from src.gui.login_window import open_login_window
from src.gui.tech_window import open_tech_window
from src.gui.theme import apply_theme
from src.llm import warmup_in_background
from src.monitor import monitor_loop, seed_devices_from_inventory
from src.tickets import create_ticket
from src.topology import seed_topology_from_inventory

log_level = os.environ.get("LOG_LEVEL", "INFO").upper()
# Rotacion del log: 5MB por archivo, hasta 3 backups (telco_ops.log + .1 .2 .3).
# Evita que el log crezca sin limite en contenedores de larga vida.
_rotating_handler = RotatingFileHandler(
    "telco_ops.log",
    maxBytes=5 * 1024 * 1024,
    backupCount=3,
    encoding="utf-8",
)
logging.basicConfig(
    level=getattr(logging, log_level, logging.INFO),
    format="%(asctime)s [%(threadName)s] %(levelname)s %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        _rotating_handler,
    ],
)
logger = logging.getLogger(__name__)


def _start_mock_device_server(port: int = 18001) -> None:
    class _Silent(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    try:
        server = socketserver.TCPServer(("localhost", port), _Silent, bind_and_activate=False)
        server.allow_reuse_address = True
        server.server_bind()
        server.server_activate()
        t = threading.Thread(target=server.serve_forever, daemon=True, name="mock-devices")
        t.start()
        logger.info("Mock device server started on port %d", port)
    except OSError as exc:
        # Port already in use (e.g., app restarted quickly); not fatal.
        logger.warning("Mock device server skipped (port %d busy): %s", port, exc)


def _run_monitor_in_thread() -> None:
    """Run the asyncio monitor loop in a dedicated thread."""
    async def _main():
        async def on_device_down(device_id: str) -> None:
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, create_ticket, device_id)

        await monitor_loop(ticket_callback=on_device_down)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(_main())
    except Exception as exc:
        logger.error("Monitor thread crashed: %s", exc, exc_info=True)
    finally:
        loop.close()


def _open_window_for_role(session) -> None:
    """Dispatch to the correct window based on user role."""
    if session.role == "admin":
        open_admin_window(session)
    elif session.role == "tech":
        open_tech_window(session)
    elif session.role == "client":
        open_client_window(session)
    else:
        sg.popup_error(f"Rol desconocido: {session.role}")


def main() -> None:
    """Application entry point."""
    logger.info("TelcoOps-Mini starting...")

    _start_mock_device_server()

    _project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    zodb_path = os.environ.get(
        "ZODB_PATH",
        os.path.join(_project_root, "data", "Data.fs"),
    )
    init_db(zodb_path)
    logger.info("Database initialized.")

    seed_default_users()
    seed_devices_from_inventory()
    seed_services()
    seed_topology_from_inventory()
    logger.info("Seed data loaded.")

    start_scheduler()

    monitor_thread = threading.Thread(
        target=_run_monitor_in_thread,
        daemon=True,
        name="monitor-loop",
    )
    monitor_thread.start()
    logger.info("Monitor started.")

    # Precalentar el modelo LLM en paralelo: la primera carga en CPU puede tardar
    # significativo para el primer carga del modelo. Arrancarlo aqui (antes del login) significa que
    # cuando el cliente abra el chat el modelo ya esta en RAM.
    warmup_in_background()
    logger.info("LLM warmup launched in background.")

    apply_theme()  # DarkBlue3 + Helvetica 11 body font

    logger.info("GUI starting. Users can now log in.")
    try:
        while True:
            session = open_login_window()
            if session is None:
                logger.info("No session — exiting.")
                break
            _open_window_for_role(session)
    finally:
        stop_scheduler()
        close_db()
        logger.info("TelcoOps-Mini shut down cleanly.")


if __name__ == "__main__":
    main()
