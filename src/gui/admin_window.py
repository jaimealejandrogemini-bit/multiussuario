"""Admin window — dashboard, tickets, and embedded topology graph."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime

import FreeSimpleGUI as sg

from src.auth import Session
from src.backup import run_backup
from src.bridge import Bridge, make_bridge
from src.db import get_root, open_connection
from src.gui.graph_view import (
    NODE_RADIUS,
    draw_topology_on_canvas,
)
from src.gui.theme import (
    BTN_DANGER,
    BTN_PRIMARY,
    BTN_SIZE_NORMAL,
    BTN_SUCCESS,
    BTN_WARNING,
    COLOR_DOWN,
    COLOR_UP,
    COLOR_WARNING,
    FONT_BODY,
    FONT_SMALL,
    FONT_SUBTITLE,
    FONT_TITLE,
    ICON_ADMIN,
    ICON_BACKUP,
    ICON_CONFIRM,
    ICON_DOWN,
    ICON_LOGOUT,
    ICON_REFRESH,
    ICON_TICKET,
    ICON_UP,
    ICON_WARNING,
    PAD_OUTER,
    PAD_SECTION,
    spinner_frame,
    ticket_row_colors,
)
from src.noc_state import set_override
from src.tickets import close_ticket, create_ticket, get_all_open_tickets
from src.topology import find_critical_links, get_graph_data

logger = logging.getLogger(__name__)

REFRESH_MS = 3000
_MAX_PENDING_S = 15
_MAX_BACKUP_S = 60

DEMO_DEVICES = [
    ("dev-001", "Router Central (cliente1)"),
    ("dev-002", "Switch Planta Baja (cliente1)"),
    ("dev-003", "Router Sucursal Norte (cliente2)"),
    ("dev-004", "Enlace Fibra Principal (cliente2)"),
    ("dev-005", "Switch Datacenter (cliente1)"),
]

# ── helpers ────────────────────────────────────────────────────────────────


def _ticket_row(t):
    status_display = {
        "open": "Abierto",
        "in_progress": "En progreso",
        "closed": "Cerrado",
    }.get(t.status, t.status)
    return [
        t.ticket_id,
        t.device_name,
        t.client_username,
        status_display,
        t.created_at.strftime("%Y-%m-%d %H:%M"),
        t.assigned_tech or "-",
    ]


def _read_all_devices() -> list[dict]:
    conn = open_connection()
    try:
        root = get_root(conn)
        import transaction
        transaction.abort()
        return [
            {"id": d.device_id, "name": d.name, "status": d.status}
            for d in root["devices"].values()
        ]
    finally:
        conn.close()


# ── worker thread ──────────────────────────────────────────────────────────


def _worker(bridge: Bridge, admin_username: str) -> None:
    while True:
        request = bridge.poll_request(timeout=1.0)
        if request is None:
            continue
        action = request.get("action")
        if action == "shutdown":
            break
        elif action == "get_tickets":
            tickets = get_all_open_tickets()
            bridge.send_response({"action": "tickets", "data": tickets})
        elif action == "get_devices":
            devices = _read_all_devices()
            bridge.send_response({"action": "devices", "data": devices})
        elif action == "close_ticket":
            ticket_id = request["ticket_id"]
            note = request.get("note", "")
            ok = close_ticket(ticket_id, admin_username, note)
            bridge.send_response({"action": "close_result", "ok": ok, "ticket_id": ticket_id})
        elif action == "backup":
            try:
                path = run_backup()
                bridge.send_response({"action": "backup_result", "ok": True, "path": path})
            except Exception as exc:
                bridge.send_response({"action": "backup_result", "ok": False, "error": str(exc)})
        elif action == "set_override":
            device_id = request["device_id"]
            status = request.get("status")
            try:
                set_override(device_id, status)
                if status == "down":
                    create_ticket(device_id)
                bridge.send_response({"action": "override_result", "ok": True, "device_id": device_id, "status": status})
            except Exception as exc:
                bridge.send_response({"action": "override_result", "ok": False, "error": str(exc)})
        elif action == "restore_backup":
            path = request.get("path", "")
            try:
                from src.backup import restore_backup
                from src.db import close_db, init_db
                close_db()
                overrides = restore_backup(path)
                init_db()
                if overrides:
                    for device_id, status in overrides.items():
                        set_override(device_id, status)
                bridge.send_response({"action": "restore_result", "ok": True})
            except Exception as exc:
                bridge.send_response({"action": "restore_result", "ok": False, "error": str(exc)})


# ── main window ────────────────────────────────────────────────────────────


def open_admin_window(session: Session) -> None:
    bridge = make_bridge()
    worker_thread = threading.Thread(
        target=_worker, args=(bridge, session.username),
        daemon=True, name=f"admin-worker-{session.username}",
    )
    worker_thread.start()

    headings = ["ID", "Dispositivo", "Cliente", "Estado", "Creado", "Tecnico"]
    col_widths = [8, 22, 14, 12, 16, 14]
    device_names = [label for _, label in DEMO_DEVICES]

    # ── Tab 1: Dashboard ────────────────────────────────────────────────
    dash_devices_frame = [
        [sg.Text("Resumen del estado de todos los dispositivos de red monitoreados.",
                 font=FONT_SMALL, text_color="#888888")],
        [sg.Text("Cargando...", key="-DASH_DEVICES-", font=FONT_BODY, pad=PAD_SECTION)],
    ]
    dash_tickets_frame = [
        [sg.Text("Tickets abiertos que requieren atencion.",
                 font=FONT_SMALL, text_color="#888888")],
        [sg.Text("Abiertos: 0", key="-DASH_TICKETS-", font=FONT_BODY,
                 pad=PAD_SECTION)],
    ]
    dashboard_layout = [
        [sg.Frame("Monitor de Red", dash_devices_frame,
                  font=FONT_SUBTITLE, pad=PAD_SECTION, expand_x=True),
         sg.Frame("Incidencias", dash_tickets_frame,
                  font=FONT_SUBTITLE, pad=PAD_SECTION, expand_x=True)],
        [sg.HorizontalSeparator(pad=PAD_SECTION)],
        [sg.Frame("Simulador de Fallas (Demo)", [
            [sg.Text("Selecciona un dispositivo y simula una caida para probar"
                     " la generacion automatica de tickets.",
                     font=FONT_SMALL, text_color="#888888")],
            [sg.Text("Dispositivo:", size=(11, 1), font=FONT_BODY),
             sg.Combo(device_names, key="-DEMO_DEVICE-", default_value=device_names[0],
                      size=(36, 1), readonly=True, font=FONT_BODY),
             sg.Button(f"{ICON_DOWN} Simular Caida", key="-SIM_DOWN-",
                       button_color=BTN_DANGER, size=(16, 1), font=FONT_BODY),
             sg.Button(f"{ICON_UP} Restaurar", key="-SIM_UP-",
                       button_color=BTN_SUCCESS, size=(14, 1), font=FONT_BODY)],
        ], font=FONT_SUBTITLE, pad=PAD_SECTION, expand_x=True)],
        [sg.Text("", key="-DASH_MSG-", font=FONT_BODY, size=(70, 1),
                 text_color=COLOR_UP, pad=PAD_SECTION)],
    ]

    # ── Tab 2: Tickets ──────────────────────────────────────────────────
    tickets_layout = [
        [sg.Frame("Gestion de Tickets", [
            [sg.Text(f"{ICON_TICKET} Tickets abiertos:",
                     font=FONT_SUBTITLE),
             sg.Text("", key="-TICKET_COUNT-", font=FONT_BODY,
                     text_color=COLOR_WARNING, size=(25, 1)),
             sg.Push(),
             sg.Text("", key="-TICKET_SPIN-", font=FONT_BODY,
                     text_color=COLOR_WARNING, size=(3, 1))],
            [sg.Text("Selecciona un ticket en la tabla y cierralo cuando el"
                     " problema este resuelto.",
                     font=FONT_SMALL, text_color="#888888")],
            [sg.Table(values=[], headings=headings, key="-TABLE-",
                      col_widths=col_widths, auto_size_columns=False,
                      justification="center", num_rows=10,
                      enable_events=True,
                      select_mode=sg.TABLE_SELECT_MODE_BROWSE,
                      font=FONT_BODY, header_font=FONT_SUBTITLE,
                      alternating_row_color="#1e2a3a", row_colors=[],
                      expand_x=True, expand_y=True,
                      tooltip="Selecciona un ticket para cerrarlo")],
            [sg.Text("Nota de cierre:", size=(13, 1), font=FONT_BODY),
             sg.Input(key="-NOTE-", size=(34, 1), font=FONT_BODY,
                      tooltip="Describe brevemente la solucion (opcional)"),
             sg.Button(f"{ICON_CONFIRM} Cerrar Ticket", key="-CLOSE-",
                       size=(16, 1), button_color=BTN_SUCCESS, font=FONT_BODY)],
        ], font=FONT_SUBTITLE, pad=PAD_SECTION, expand_x=True, expand_y=True)],
    ]

    # ── Tab 3: Topologia ────────────────────────────────────────────────
    topology_layout = [
        [sg.Column([
            [sg.Frame("Estadisticas de la Red", [
                [sg.Text("Nodos: 0", key="-TOP_NODES-", font=FONT_BODY, size=(14, 1)),
                 sg.Text("Enlaces: 0", key="-TOP_EDGES-", font=FONT_BODY, size=(14, 1)),
                 sg.Text("Caidos: 0", key="-TOP_DOWN-", font=FONT_BODY, size=(16, 1))],
            ], font=FONT_SUBTITLE, pad=PAD_SECTION, expand_x=True)],
            [sg.Frame("Visualizacion de Red", [
                [sg.Canvas(key="-TOP_CANVAS-", size=(580, 500),
                           background_color="#0d1117")],
            ], font=FONT_SUBTITLE, pad=PAD_SECTION, expand_x=True)],
        ], pad=(0, 0), expand_x=True, expand_y=True),
         sg.Column([
            [sg.Frame("Info del Dispositivo", [
                [sg.Text("Selecciona un nodo en el grafico para ver sus"
                         " caracteristicas.",
                         font=FONT_SMALL, text_color="#888888", key="-TOP_INFO_HELP-")],
                [sg.Multiline("", key="-TOP_INFO-", font=FONT_BODY,
                              text_color="#cccccc", size=(32, 12),
                              disabled=True, background_color="#111111",
                              no_scrollbar=True, pad=((4, 4), (4, 4)))],
            ], font=FONT_SUBTITLE, pad=PAD_SECTION, expand_y=True)],
            [sg.Frame("Analisis de Red", [
                [sg.Text("Identifica enlaces cuya falla aislaria"
                         " parte de la red:",
                         font=FONT_SMALL, text_color="#888888")],
                [sg.Button("Enlaces Criticos (SPoF)",
                           key="-CRITICAL-", size=(20, 2),
                           button_color=BTN_WARNING, font=FONT_BODY)],
            ], font=FONT_SUBTITLE, pad=PAD_SECTION)],
            [sg.Multiline("", key="-TOP_CRIT_RESULT-", font=FONT_BODY,
                          text_color=COLOR_UP, size=(32, 4),
                          disabled=True, background_color="#111111",
                          no_scrollbar=True, pad=((4, 4), (4, 4)))],
        ], pad=(0, 0), vertical_alignment="top")],
    ]

    # ── main layout ─────────────────────────────────────────────────────
    layout = [
        [sg.Text(f"{ICON_ADMIN} Panel de Administrador", font=FONT_TITLE, pad=PAD_OUTER),
         sg.Text(f"— {session.full_name}", font=FONT_BODY, text_color="#aaaacc"),
         sg.Push(),
         sg.Button(f"{ICON_REFRESH} Actualizar", key="-REFRESH-", size=BTN_SIZE_NORMAL,
                   button_color=BTN_PRIMARY),
         sg.Button(f"{ICON_BACKUP} Backup Manual", key="-BACKUP-", size=BTN_SIZE_NORMAL,
                   button_color=BTN_WARNING),
         sg.Text("", key="-BACKUP_SPIN-", font=FONT_BODY, text_color=COLOR_WARNING,
                 size=(3, 1)),
         sg.Button(f"{ICON_BACKUP} Restaurar Backup", key="-RESTORE_BACKUP-", size=BTN_SIZE_NORMAL,
                   button_color=BTN_DANGER),
         sg.Button(f"{ICON_LOGOUT} Cerrar sesion", key="-LOGOUT-", size=BTN_SIZE_NORMAL,
                   button_color=BTN_DANGER)],
        [sg.HorizontalSeparator(pad=PAD_SECTION)],
        [sg.TabGroup([[
            sg.Tab("Dashboard", dashboard_layout, key="-TAB_DASH-"),
            sg.Tab("Tickets", tickets_layout, key="-TAB_TICKETS-"),
            sg.Tab("Topologia", topology_layout, key="-TAB_TOP-"),
        ]], expand_x=True, expand_y=True)],
        [sg.Text("", key="-MSG-", text_color=COLOR_UP, size=(70, 1), font=FONT_BODY,
                 relief=sg.RELIEF_SUNKEN, pad=((6, 6), (4, 4))),
         sg.Push(),
         sg.Text("", key="-CLOCK-", font=("Helvetica", 9), text_color="#888888",
                 size=(18, 1), justification="right", pad=((0, 6), (4, 4)))],
    ]

    window = sg.Window(
        f"TelcoOps-Mini — Admin: {session.username}",
        layout, finalize=True, resizable=True, size=(1100, 700),
    )
    window.bind("<F5>", "-F5-")
    window.set_min_size((900, 550))

    # Bind canvas click event for topology node selection
    tk_top_canvas = window["-TOP_CANVAS-"].Widget
    tk_top_canvas.bind("<Button-1>", lambda e: window.write_event_value("-TOP_CANVAS_CLICK-", (e.x, e.y)))

    bridge.send_request({"action": "get_tickets"})
    bridge.send_request({"action": "get_devices"})

    # ── state ───────────────────────────────────────────────────────────
    current_tickets: list = []
    selected_ticket_id: str | None = None
    current_devices: list[dict] = []
    pending_refresh = True
    pending_refresh_sent_at: float = time.monotonic()
    backup_in_flight = False
    backup_started_at: float = 0.0
    spin_tick = 0

    # topology state
    topo_nodes: list[dict] = []
    topo_edges: list[dict] = []
    topo_positions: dict[str, tuple[float, float]] = {}
    topo_selected: str | None = None
    topo_drawn = False

    def _refresh_dashboard() -> None:
        up = sum(1 for d in current_devices if d.get("status") == "up")
        down = sum(1 for d in current_devices if d.get("status") == "down")
        unknown = sum(1 for d in current_devices if d.get("status") in ("unknown", None))
        total = len(current_devices)
        dash_dev = (
            f"{ICON_UP} {up} activos    "
            f"{ICON_DOWN} {down} caidos    "
            f"{ICON_WARNING} {unknown} desconocidos    "
            f"Total: {total}"
        )
        dash_color = COLOR_DOWN if down > 0 else (COLOR_WARNING if unknown > 0 else COLOR_UP)
        window["-DASH_DEVICES-"].update(dash_dev, text_color=dash_color)
        open_count = sum(1 for t in current_tickets if t.status != "closed")
        window["-DASH_TICKETS-"].update(
            f"Abiertos: {open_count}",
            text_color=COLOR_DOWN if open_count > 0 else COLOR_UP,
        )

    def _refresh_topology_data() -> None:
        nonlocal topo_nodes, topo_edges, topo_positions, topo_drawn
        data = get_graph_data()
        topo_nodes = data.get("nodes", [])
        topo_edges = data.get("edges", [])
        tk_canvas = window["-TOP_CANVAS-"].Widget
        topo_positions = draw_topology_on_canvas(tk_canvas, topo_nodes, topo_edges, topo_selected)
        topo_drawn = True
        down_count = sum(1 for n in topo_nodes if n["status"] == "down")
        window["-TOP_NODES-"].update(f"Nodos: {len(topo_nodes)}")
        window["-TOP_EDGES-"].update(f"Enlaces: {len(topo_edges)}")
        window["-TOP_DOWN-"].update(
            f"Caidos: {down_count}",
            text_color=COLOR_DOWN if down_count > 0 else COLOR_UP,
        )

    # ── event loop ──────────────────────────────────────────────────────
    while True:
        event, values = window.read(timeout=REFRESH_MS)
        window["-CLOCK-"].update(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

        if event == sg.TIMEOUT_EVENT:
            now_t = time.monotonic()
            stale = (now_t - pending_refresh_sent_at) > _MAX_PENDING_S
            if stale and pending_refresh:
                logger.warning(
                    "Admin: pending get_tickets older than %ds — forcing release.",
                    _MAX_PENDING_S,
                )
                pending_refresh = False
                window["-TICKET_SPIN-"].update("")
            if not pending_refresh:
                bridge.send_request({"action": "get_tickets"})
                bridge.send_request({"action": "get_devices"})
                pending_refresh = True
                pending_refresh_sent_at = now_t
            if pending_refresh:
                spin_tick += 1
                window["-TICKET_SPIN-"].update(spinner_frame(spin_tick))

            if backup_in_flight:
                elapsed_bk = now_t - backup_started_at
                window["-BACKUP_SPIN-"].update(spinner_frame(spin_tick))
                if elapsed_bk > _MAX_BACKUP_S:
                    backup_in_flight = False
                    window["-BACKUP-"].update(disabled=False)
                    window["-BACKUP_SPIN-"].update("")
                    window["-MSG-"].update(f"{ICON_WARNING} Backup tardó demasiado; revisa el log.")
            else:
                window["-BACKUP_SPIN-"].update("")

            # Periodic topology refresh (every ~6s to avoid flicker)
            if spin_tick % 2 == 0:
                _refresh_topology_data()

        elif event in (sg.WIN_CLOSED, "-LOGOUT-"):
            bridge.send_request({"action": "shutdown"})
            break

        elif event in ("-REFRESH-", "-F5-"):
            bridge.send_request({"action": "get_tickets"})
            bridge.send_request({"action": "get_devices"})
            pending_refresh = True
            pending_refresh_sent_at = time.monotonic()
            _refresh_topology_data()
            window["-MSG-"].update("Actualizando...")

        elif event == "-TABLE-":
            rows = values["-TABLE-"]
            if rows:
                idx = rows[0]
                if idx < len(current_tickets):
                    selected_ticket_id = current_tickets[idx].ticket_id
                    t = current_tickets[idx]
                    window["-MSG-"].update(
                        f"Ticket seleccionado: {t.ticket_id} | {t.device_name} | {t.client_username}"
                    )
            else:
                selected_ticket_id = None

        elif event == "-CLOSE-":
            if selected_ticket_id:
                note = values["-NOTE-"].strip()
                bridge.send_request({
                    "action": "close_ticket",
                    "ticket_id": selected_ticket_id,
                    "note": note,
                })
                window["-NOTE-"].update("")
                window["-CLOSE-"].update(disabled=True)
                selected_ticket_id = None
                window["-MSG-"].update("Cerrando ticket...")
            else:
                window["-MSG-"].update("Selecciona un ticket primero.")

        elif event == "-BACKUP-":
            if not backup_in_flight:
                backup_in_flight = True
                backup_started_at = time.monotonic()
                window["-BACKUP-"].update(disabled=True)
                window["-BACKUP_SPIN-"].update(spinner_frame(0))
                window["-MSG-"].update(f"{ICON_BACKUP} Ejecutando backup...")
                bridge.send_request({"action": "backup"})

        elif event == "-RESTORE_BACKUP-":
            path = sg.popup_get_file(
                "Selecciona un archivo de backup para restaurar",
                title="Restaurar Backup",
                file_types=(("Backup TAR.GZ", "*.tar.gz"),),
                no_window=False,
            )
            if path:
                confirm = sg.popup_yes_no(
                    f"{ICON_WARNING} ¿Restaurar backup {path}?\n\n"
                    "Se perdera la informacion actual. "
                    "La aplicacion se reiniciara.",
                    title="Confirmar restauracion",
                )
                if confirm == "Yes":
                    window["-MSG-"].update("Restaurando backup...")
                    bridge.send_request({"action": "restore_backup", "path": path})

        elif event in ("-SIM_DOWN-", "-SIM_UP-"):
            selected_label = values["-DEMO_DEVICE-"]
            device_id = next(
                (did for did, label in DEMO_DEVICES if label == selected_label), None
            )
            if device_id:
                if event == "-SIM_DOWN-":
                    bridge.send_request({
                        "action": "set_override",
                        "device_id": device_id,
                        "status": "down",
                    })
                    window["-MSG-"].update(
                        f"{ICON_WARNING} Simulando caida de '{selected_label}'..."
                        " espera ~10s para el ticket."
                    )
                else:
                    bridge.send_request({
                        "action": "set_override",
                        "device_id": device_id,
                        "status": None,
                    })
                    window["-MSG-"].update(
                        f"{ICON_UP} Restaurado '{selected_label}' al monitoreo normal."
                    )

        # ── Topology interactions ───────────────────────────────────────
        elif event == "-TOP_CANVAS_CLICK-":
            click_data = values["-TOP_CANVAS_CLICK-"]
            if click_data and len(click_data) == 2:
                cx, cy = click_data[0], click_data[1]
                clicked = None
                for n in topo_nodes:
                    pos = topo_positions.get(n["id"])
                    if not pos:
                        continue
                    dx = cx - pos[0]
                    dy = cy - pos[1]
                    if dx * dx + dy * dy <= NODE_RADIUS * NODE_RADIUS:
                        clicked = n["id"]
                        break
                if clicked:
                    topo_selected = clicked
                    node = next((n for n in topo_nodes if n["id"] == clicked), None)
                    if node:
                        lines = [
                            f"Dispositivo: {node.get('label', clicked)}",
                            f"ID: {clicked}",
                            f"Tipo: {node.get('type', '?')}",
                            f"Estado: {node.get('status', '?')}",
                            f"Ciudad: {node.get('city', '?')}",
                            f"Cliente: {node.get('owner', '?')}",
                            "",
                            f"Potencia optica: {node.get('power', 0):.1f} dBm",
                            f"Temperatura: {node.get('temperature', 0):.1f} °C",
                            f"Uplink: {node.get('uplink') or 'N/A'}",
                        ]
                        window["-TOP_INFO-"].update("\n".join(lines))
                    tk_canvas = window["-TOP_CANVAS-"].Widget
                    topo_positions = draw_topology_on_canvas(
                        tk_canvas, topo_nodes, topo_edges, topo_selected
                    )

        elif event == "-CRITICAL-":
            critical = find_critical_links()
            if critical:
                names = ", ".join(
                    f"{cl['source']}-{cl['target']}" for cl in critical
                )
                window["-TOP_CRIT_RESULT-"].update(
                    f"Enlaces criticos (SPoF):\n{names}",
                    text_color=COLOR_WARNING,
                )
            else:
                window["-TOP_CRIT_RESULT-"].update(
                    "No hay enlaces criticos unicos.", text_color=COLOR_UP
                )

        # ── drain bridge responses ──────────────────────────────────────
        for response in bridge.drain_responses():
            action = response.get("action")

            if action == "tickets":
                pending_refresh = False
                window["-TICKET_SPIN-"].update("")
                current_tickets = response["data"]
                rows = [_ticket_row(t) for t in current_tickets]
                row_colors = ticket_row_colors(current_tickets)
                window["-TABLE-"].update(values=rows, row_colors=row_colors)
                count = len(current_tickets)
                if count == 0:
                    window["-TICKET_COUNT-"].update(
                        "Sin tickets abiertos", text_color=COLOR_UP
                    )
                else:
                    window["-TICKET_COUNT-"].update(
                        f"{count} ticket{'s' if count != 1 else ''}"
                        f" abierto{'s' if count != 1 else ''}",
                        text_color=COLOR_DOWN if count > 3 else COLOR_WARNING,
                    )
                _refresh_dashboard()

            elif action == "devices":
                current_devices = response["data"]
                _refresh_dashboard()

            elif action == "close_result":
                window["-CLOSE-"].update(disabled=False)
                if response.get("ok"):
                    window["-MSG-"].update(
                        f"{ICON_CONFIRM} Ticket {response['ticket_id']}"
                        " cerrado correctamente."
                    )
                    bridge.send_request({"action": "get_tickets"})
                    pending_refresh = True
                    pending_refresh_sent_at = time.monotonic()
                else:
                    window["-MSG-"].update("No se pudo cerrar el ticket.")

            elif action == "backup_result":
                backup_in_flight = False
                window["-BACKUP-"].update(disabled=False)
                window["-BACKUP_SPIN-"].update("")
                if response.get("ok"):
                    window["-MSG-"].update(
                        f"{ICON_CONFIRM} Backup OK: {response['path']}"
                    )
                else:
                    window["-MSG-"].update(
                        f"{ICON_WARNING} Error en backup: {response.get('error')}"
                    )

            elif action == "restore_result":
                if response.get("ok"):
                    sg.popup_ok("Backup restaurado correctamente.\n\nLa aplicacion se reiniciara para aplicar los cambios.",
                                title="Restauracion exitosa")
                    bridge.send_request({"action": "shutdown"})
                    window.write_event_value(sg.WIN_CLOSED, "")
                else:
                    window["-MSG-"].update(
                        f"{ICON_WARNING} Error en restauracion: {response.get('error')}"
                    )

            elif action == "override_result":
                if response.get("ok"):
                    dev_id = response.get("device_id", "")
                    status = response.get("status")
                    label = next(
                        (lbl for did, lbl in DEMO_DEVICES if did == dev_id), dev_id
                    )
                    if status == "down":
                        window["-MSG-"].update(
                            f"{ICON_DOWN} Override aplicado:"
                            f" '{label}' marcado como DOWN."
                        )
                    else:
                        window["-MSG-"].update(
                            f"{ICON_UP} Override eliminado:"
                            f" '{label}' vuelve a monitoreo normal."
                        )
                else:
                    window["-MSG-"].update(
                        f"{ICON_WARNING} Error: {response.get('error')}"
                    )

    window.close()
    worker_thread.join(timeout=2)
