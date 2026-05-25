"""Technician window — assigned tickets, device status, and topology."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime

import FreeSimpleGUI as sg

from src.auth import Session
from src.bridge import Bridge, make_bridge
from src.db import get_root, open_connection
from src.gui.device_panel import device_status_lines, device_status_summary
from src.gui.graph_view import (
    NODE_RADIUS,
    draw_topology_on_canvas,
)
from src.gui.theme import (
    BTN_DANGER,
    BTN_PRIMARY,
    BTN_SIZE_NORMAL,
    BTN_SUCCESS,
    COLOR_DOWN,
    COLOR_UNKNOWN,
    COLOR_UP,
    COLOR_WARNING,
    FONT_BODY,
    FONT_SMALL,
    FONT_SUBTITLE,
    FONT_TITLE,
    ICON_CONFIRM,
    ICON_DOWN,
    ICON_LOGOUT,
    ICON_REFRESH,
    ICON_TICKET,
    ICON_UP,
    PAD_OUTER,
    PAD_SECTION,
    spinner_frame,
    ticket_row_colors,
)
from src.noc_state import set_override
from src.tickets import close_ticket, get_tickets_for_tech
from src.topology import get_graph_data

logger = logging.getLogger(__name__)

REFRESH_MS = 3000
_MAX_PENDING_S = 15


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


def _worker(bridge: Bridge, tech_username: str) -> None:
    while True:
        request = bridge.poll_request(timeout=1.0)
        if request is None:
            continue
        action = request.get("action")
        if action == "shutdown":
            break
        if action == "get_tickets":
            tickets = get_tickets_for_tech(tech_username)
            bridge.send_response({"action": "tickets", "data": tickets})
        elif action == "get_devices":
            devices = _read_all_devices()
            bridge.send_response({"action": "devices", "data": devices})
        elif action == "close_ticket":
            ticket_id = request["ticket_id"]
            note = request.get("note", "")
            ok = close_ticket(ticket_id, tech_username, note)
            bridge.send_response({"action": "close_result", "ok": ok, "ticket_id": ticket_id})
        elif action == "bring_up":
            device_id = request["device_id"]
            try:
                set_override(device_id, None)
                bridge.send_response({"action": "bring_up_result", "ok": True, "device_id": device_id})
            except Exception as exc:
                bridge.send_response({"action": "bring_up_result", "ok": False, "error": str(exc)})
        elif action == "get_topology":
            data = get_graph_data()
            bridge.send_response({"action": "topology", "data": data})


def open_tech_window(session: Session) -> None:
    bridge = make_bridge()
    worker_thread = threading.Thread(
        target=_worker, args=(bridge, session.username),
        daemon=True, name=f"tech-worker-{session.username}",
    )
    worker_thread.start()

    headings = ["ID", "Dispositivo", "Cliente", "Estado", "Creado", "Tecnico"]
    col_widths = [8, 22, 14, 12, 16, 14]

    DEMO_DEVICES = [
        ("dev-001", "Router Principal - Bogota"),
        ("dev-002", "Switch Planta Baja - Bogota"),
        ("dev-003", "Router Sucursal - Tunja"),
        ("dev-004", "Enlace Fibra - Medellin"),
        ("dev-005", "Servidor Datacenter - Bogota"),
    ]

    # ── Tab 1: Mis Tickets ──────────────────────────────────────────────
    tickets_layout = [
        [sg.Frame("Tickets Asignados", [
            [sg.Text(f"{ICON_TICKET} Tickets pendientes:",
                     font=FONT_SUBTITLE),
             sg.Text("", key="-TICKET_COUNT-", font=FONT_BODY,
                     text_color=COLOR_WARNING, size=(20, 1)),
             sg.Push(),
             sg.Text("", key="-SPINNER-", font=FONT_BODY,
                     text_color=COLOR_WARNING, size=(3, 1))],
            [sg.Text("Selecciona un ticket en la tabla y marcalo como"
                     " resuelto cuando hayas solucionado la incidencia.",
                     font=FONT_SMALL, text_color="#888888")],
            [sg.Table(values=[], headings=headings, key="-TABLE-",
                      col_widths=col_widths, auto_size_columns=False,
                      justification="center", num_rows=12,
                      enable_events=True,
                      select_mode=sg.TABLE_SELECT_MODE_BROWSE,
                      font=FONT_BODY, header_font=FONT_SUBTITLE,
                      alternating_row_color="#1e2a3a", row_colors=[],
                      expand_x=True, expand_y=True,
                      tooltip="Selecciona un ticket para cerrarlo")],
            [sg.Text("Nota de cierre:", size=(13, 1), font=FONT_BODY),
             sg.Input(key="-NOTE-", size=(34, 1), font=FONT_BODY,
                      tooltip="Describe la solucion aplicada (opcional)"),
             sg.Button(f"{ICON_CONFIRM} Cerrar Ticket", key="-CLOSE-",
                       size=(16, 1), button_color=BTN_SUCCESS, font=FONT_BODY)],
        ], font=FONT_SUBTITLE, pad=PAD_SECTION, expand_x=True, expand_y=True)],
    ]

    # ── Tab 2: Dispositivos ─────────────────────────────────────────────
    devices_layout = [
        [sg.Column([
            [sg.Frame("Estado de la Red", [
                [sg.Text("Panel en vivo de todos los dispositivos monitoreados."
                         " Verde = operativo, Rojo = caido.",
                         font=FONT_SMALL, text_color="#888888")],
                [sg.Text("Cargando...", key="-DEV_STATUS_SUMMARY-",
                         font=FONT_BODY, text_color=COLOR_UP, pad=PAD_SECTION)],
                [sg.HorizontalSeparator(pad=PAD_SECTION)],
                [sg.Text("Detalle por dispositivo:", font=FONT_SUBTITLE)],
                [sg.Multiline("", key="-DEV_STATUS_LIST-", font=FONT_BODY,
                              text_color="#cccccc", size=(50, 14),
                              disabled=True, background_color="#111111",
                              no_scrollbar=False, pad=PAD_SECTION, expand_x=True)],
            ], font=FONT_SUBTITLE, pad=PAD_SECTION, expand_x=True, expand_y=True)],
            [sg.Frame("Accion: Levantar Router", [
                [sg.Text("Restablece un router caido a estado operativo."
                         " No crea un ticket, solo re-activa el dispositivo.",
                         font=FONT_SMALL, text_color="#888888")],
                [sg.Text("Dispositivo:", size=(11, 1), font=FONT_BODY),
                 sg.Combo([label for _, label in DEMO_DEVICES],
                          key="-BRING_UP_DEVICE-",
                          default_value=DEMO_DEVICES[0][1],
                          size=(36, 1), readonly=True, font=FONT_BODY),
                 sg.Button(f"{ICON_UP} Levantar Router", key="-BRING_UP-",
                           size=(16, 1), button_color=BTN_SUCCESS, font=FONT_BODY)],
            ], font=FONT_SUBTITLE, pad=PAD_SECTION, expand_x=True)],
        ], pad=(0, 0), expand_x=True, expand_y=True)],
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
                         font=FONT_SMALL, text_color="#888888")],
                [sg.Multiline("", key="-TOP_INFO-", font=FONT_BODY,
                              text_color="#cccccc", size=(32, 12),
                              disabled=True, background_color="#111111",
                              no_scrollbar=True, pad=((4, 4), (4, 4)))],
            ], font=FONT_SUBTITLE, pad=PAD_SECTION, expand_y=True)],
        ], pad=(0, 0), vertical_alignment="top")],
    ]

    # ── main layout ─────────────────────────────────────────────────────
    layout = [
        [sg.Text(f"{ICON_UP} Panel de Tecnico", font=FONT_TITLE, pad=PAD_OUTER),
         sg.Text(f"— {session.full_name}", font=FONT_BODY, text_color="#aaaacc"),
         sg.Push(),
         sg.Button(f"{ICON_REFRESH} Actualizar", key="-REFRESH-",
                   size=BTN_SIZE_NORMAL, button_color=BTN_PRIMARY),
         sg.Button(f"{ICON_LOGOUT} Cerrar sesion", key="-LOGOUT-",
                   size=BTN_SIZE_NORMAL, button_color=BTN_DANGER)],
        [sg.HorizontalSeparator(pad=PAD_SECTION)],
        [sg.TabGroup([[
            sg.Tab("Mis Tickets", tickets_layout, key="-TAB_TICKETS-"),
            sg.Tab("Dispositivos", devices_layout, key="-TAB_DEVICES-"),
            sg.Tab("Topologia", topology_layout, key="-TAB_TOP-"),
        ]], expand_x=True, expand_y=True)],
        [sg.Text("", key="-MSG-", text_color=COLOR_UP, size=(60, 1), font=FONT_BODY,
                 relief=sg.RELIEF_SUNKEN, pad=((6, 6), (4, 4))),
         sg.Push(),
         sg.Text("", key="-CLOCK-", font=("Helvetica", 9), text_color="#888888",
                 size=(18, 1), justification="right", pad=((0, 6), (4, 4)))],
    ]

    window = sg.Window(
        f"TelcoOps-Mini — Tecnico: {session.username}",
        layout, finalize=True, resizable=True, size=(1100, 700),
    )
    window.bind("<F5>", "-F5-")
    window.set_min_size((700, 400))

    # Bind canvas click event for topology node selection
    tk_top_canvas = window["-TOP_CANVAS-"].Widget
    tk_top_canvas.bind("<Button-1>", lambda e: window.write_event_value("-TOP_CANVAS_CLICK-", (e.x, e.y)))

    bridge.send_request({"action": "get_tickets"})
    bridge.send_request({"action": "get_devices"})
    bridge.send_request({"action": "get_topology"})
    current_tickets: list = []
    selected_ticket_id: str | None = None
    current_devices: list[dict] = []

    pending_refresh = True
    pending_refresh_sent_at: float = time.monotonic()
    spin_tick = 0

    # topology state
    topo_nodes: list[dict] = []
    topo_edges: list[dict] = []
    topo_positions: dict[str, tuple[float, float]] = {}
    topo_selected: str | None = None

    def _refresh_topology_data() -> None:
        nonlocal topo_nodes, topo_edges, topo_positions
        data = get_graph_data()
        topo_nodes = data.get("nodes", [])
        topo_edges = data.get("edges", [])
        tk_canvas = window["-TOP_CANVAS-"].Widget
        topo_positions = draw_topology_on_canvas(tk_canvas, topo_nodes, topo_edges, topo_selected)
        down_count = sum(1 for n in topo_nodes if n["status"] == "down")
        window["-TOP_NODES-"].update(f"Nodos: {len(topo_nodes)}")
        window["-TOP_EDGES-"].update(f"Enlaces: {len(topo_edges)}")
        window["-TOP_DOWN-"].update(
            f"Caidos: {down_count}",
            text_color=COLOR_DOWN if down_count > 0 else COLOR_UP,
        )

    while True:
        event, values = window.read(timeout=REFRESH_MS)
        window["-CLOCK-"].update(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

        if event == sg.TIMEOUT_EVENT:
            now_t = time.monotonic()
            stale = (now_t - pending_refresh_sent_at) > _MAX_PENDING_S
            if stale and pending_refresh:
                logger.warning(
                    "Tech: pending get_tickets older than %ds — forcing release.",
                    _MAX_PENDING_S,
                )
                pending_refresh = False
                window["-SPINNER-"].update("")
            if not pending_refresh:
                bridge.send_request({"action": "get_tickets"})
                bridge.send_request({"action": "get_devices"})
                pending_refresh = True
                pending_refresh_sent_at = now_t
            if pending_refresh:
                spin_tick += 1
                window["-SPINNER-"].update(spinner_frame(spin_tick))

            # Periodic topology refresh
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
                        f"Ticket: {t.ticket_id} | {t.device_name} | {t.client_username}"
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

        elif event == "-BRING_UP-":
            selected_label = values["-BRING_UP_DEVICE-"]
            device_id = next(
                (did for did, label in DEMO_DEVICES if label == selected_label), None
            )
            if device_id:
                bridge.send_request({"action": "bring_up", "device_id": device_id})
                window["-MSG-"].update(
                    f"{ICON_UP} Restaurando '{selected_label}'..."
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

        for response in bridge.drain_responses():
            action = response.get("action")

            if action == "tickets":
                pending_refresh = False
                window["-SPINNER-"].update("")
                current_tickets = response["data"]
                rows = [_ticket_row(t) for t in current_tickets]
                row_colors = ticket_row_colors(current_tickets)
                preserved_idx = [
                    i for i, t in enumerate(current_tickets)
                    if t.ticket_id == selected_ticket_id
                ]
                window["-TABLE-"].update(
                    values=rows, row_colors=row_colors, select_rows=preserved_idx
                )
                count = len(current_tickets)
                if count == 0:
                    window["-TICKET_COUNT-"].update(
                        "Sin tickets asignados", text_color=COLOR_UNKNOWN
                    )
                    window["-MSG-"].update("No tienes tickets pendientes.")
                else:
                    window["-TICKET_COUNT-"].update(
                        f"{count} ticket{'s' if count != 1 else ''}"
                        f" activo{'s' if count != 1 else ''}",
                        text_color=COLOR_WARNING,
                    )

            elif action == "devices":
                current_devices = response["data"]
                summary_text, summary_color = device_status_summary(current_devices)
                window["-DEV_STATUS_SUMMARY-"].update(
                    summary_text, text_color=summary_color
                )
                window["-DEV_STATUS_LIST-"].update(
                    device_status_lines(current_devices)
                )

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

            elif action == "bring_up_result":
                if response.get("ok"):
                    dev_id = response.get("device_id", "")
                    label = next(
                        (lbl for did, lbl in DEMO_DEVICES if did == dev_id), dev_id
                    )
                    window["-MSG-"].update(
                        f"{ICON_UP} Router '{label}' restaurado correctamente."
                    )
                else:
                    window["-MSG-"].update(
                        f"{ICON_DOWN} Error al restaurar: {response.get('error')}"
                    )

    window.close()
    worker_thread.join(timeout=2)
