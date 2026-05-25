"""Client window — services, tickets, and streaming Ollama chat."""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime

import FreeSimpleGUI as sg
import transaction

from src.auth import Session
from src.bridge import Bridge, make_bridge
from src.db import get_root, open_connection
from src.gui.theme import (
    BTN_DANGER,
    BTN_PRIMARY,
    BTN_SIZE_NORMAL,
    COLOR_DOWN,
    COLOR_STREAMING,
    COLOR_UNKNOWN,
    COLOR_UP,
    COLOR_WARNING,
    FONT_BODY,
    FONT_MONO,
    FONT_SMALL,
    FONT_SUBTITLE,
    FONT_TITLE,
    ICON_CHAT,
    ICON_CONFIRM,
    ICON_LOGOUT,
    ICON_NEW,
    ICON_REFRESH,
    ICON_TICKET,
    ICON_WARNING,
    PAD_OUTER,
    PAD_SECTION,
    chat_bubble_colors,
    spinner_frame,
    status_dot,
    ticket_row_colors,
)
from src.llm import start_llm_worker
from src.tickets import create_manual_ticket

logger = logging.getLogger(__name__)

REFRESH_MS = 1000
_LLM_TIMEOUT_S = int(os.environ.get("LLM_GUI_WATCHDOG_S", "180"))
_PING_INTERVAL_S = 30


def _read_client_snapshot(client_username: str) -> dict:
    now = datetime.utcnow()

    def _humanize_age(created: datetime) -> str:
        delta = now - created
        mins = int(delta.total_seconds() // 60)
        if mins < 1:
            return "hace menos de un minuto"
        if mins < 60:
            return f"hace {mins} minuto(s)"
        hours = mins // 60
        if hours < 24:
            return f"hace {hours} hora(s)"
        days = hours // 24
        return f"hace {days} dia(s)"

    conn = open_connection()
    try:
        root = get_root(conn)
        devices_by_id = {
            d.device_id: {
                "id": d.device_id, "name": d.name, "type": d.device_type,
                "status": d.status,
            }
            for d in root["devices"].values()
        }
        services_for_llm = []
        service_rows_for_ui = []
        for s in root["services"].values():
            if s.client_username != client_username:
                continue
            dev_info = devices_by_id.get(s.device_id, {})
            services_for_llm.append({
                "id": s.service_id, "name": s.name, "status": s.status,
                "device_id": s.device_id,
                "device_name": dev_info.get("name", s.device_id),
                "device_status": dev_info.get("status", "unknown"),
            })
            service_rows_for_ui.append({
                "service_id": s.service_id, "name": s.name, "status": s.status,
                "device_id": s.device_id, "client_username": s.client_username,
            })
        devices = [
            d for d in devices_by_id.values()
            if any(svc["device_id"] == d["id"] for svc in services_for_llm)
        ]

        all_tickets_raw = [
            t for t in root["tickets"].values()
            if t.client_username == client_username
        ]
        all_tickets_raw.sort(key=lambda t: t.created_at, reverse=True)
        ticket_rows_for_ui = [{
            "ticket_id": t.ticket_id, "device_id": t.device_id,
            "device_name": t.device_name,
            "client_username": t.client_username,
            "assigned_tech": t.assigned_tech,
            "status": t.status, "created_at": t.created_at,
            "updated_at": t.updated_at,
        } for t in all_tickets_raw]
        open_tickets_for_llm = [{
            "id": t.ticket_id, "device": t.device_name,
            "status": t.status,
            "assigned_tech": t.assigned_tech or "sin asignar",
            "created_at": t.created_at.strftime("%Y-%m-%d %H:%M"),
            "age": _humanize_age(t.created_at),
            "last_update": t.updated_at.strftime("%Y-%m-%d %H:%M"),
            "notes": list(t.notes)[-3:],
            "source": getattr(t, "source", "auto"),
            "description": getattr(t, "description", "") or "",
        } for t in all_tickets_raw if t.status != "closed"]
        closed_recent_raw = sorted(
            [t for t in all_tickets_raw if t.status == "closed"],
            key=lambda t: t.updated_at, reverse=True,
        )[:5]
        closed_recent_for_llm = [{
            "id": t.ticket_id, "device": t.device_name,
            "created_at": t.created_at.strftime("%Y-%m-%d %H:%M"),
            "closed_at": t.updated_at.strftime("%Y-%m-%d %H:%M"),
            "assigned_tech": t.assigned_tech or "sin asignar",
            "notes": list(t.notes)[-3:],
        } for t in closed_recent_raw]
        transaction.abort()
    finally:
        conn.close()

    return {
        "services": service_rows_for_ui,
        "services_for_llm": services_for_llm,
        "tickets": ticket_rows_for_ui,
        "open_tickets_for_llm": open_tickets_for_llm,
        "closed_recent_for_llm": closed_recent_for_llm,
        "devices": devices,
    }


def _data_worker(data_bridge: Bridge, client_username: str) -> None:
    from src.llm import ping as llm_ping

    last_ping = 0.0
    while True:
        request = data_bridge.poll_request(timeout=1.0)
        now = time.monotonic()
        if now - last_ping >= _PING_INTERVAL_S:
            try:
                status = llm_ping()
            except Exception as exc:
                status = {"ok": False, "model_loaded": False, "error": str(exc)}
            data_bridge.send_response({"action": "llm_status", **status})
            last_ping = now

        if request is None:
            continue
        action = request.get("action")
        if action == "shutdown":
            break
        if action == "get_data":
            data = _read_client_snapshot(client_username)
            data_bridge.send_response({"action": "data", **data})
        elif action == "ping_now":
            try:
                status = llm_ping()
            except Exception as exc:
                status = {"ok": False, "model_loaded": False, "error": str(exc)}
            data_bridge.send_response({"action": "llm_status", **status})
            last_ping = time.monotonic()


def _service_label(s: dict, devices: list[dict]) -> str:
    service_device_id = s.get("device_id")
    service_name = s.get("name", "?")
    dev_status = "unknown"
    for d in devices:
        if d.get("id") == service_device_id:
            dev_status = d.get("status", "unknown")
            break
    dot, _colour = status_dot(dev_status)
    status_label = {
        "up": "activo", "down": "CAIDO", "unknown": "desconocido",
    }.get(dev_status, dev_status)
    return f"{dot} {service_name}  [{status_label}]"


def _llm_status_indicator(status: dict | None) -> tuple[str, str, str]:
    if status is None:
        return ("○", COLOR_UNKNOWN, "Ollama: comprobando...")
    if status.get("ok") and status.get("model_loaded"):
        return ("●", COLOR_UP, "Ollama: listo")
    if status.get("ok"):
        return ("●", COLOR_WARNING, "Ollama: modelo no descargado")
    err = status.get("error") or "offline"
    short = err.split(":", 1)[0]
    return ("●", COLOR_DOWN, f"Ollama: {short}")


def _open_report_dialog(
    parent_window: sg.Window, client_username: str, devices: list[dict],
) -> tuple[bool, str]:
    NO_DEVICE = "(sin dispositivo especifico)"
    device_options = [NO_DEVICE] + [
        f"{d.get('name', '?')} ({d.get('id', '?')})" for d in devices
    ]
    device_lookup = {
        f"{d.get('name', '?')} ({d.get('id', '?')})": d.get("id")
        for d in devices
    }

    layout = [
        [sg.Text(f"{ICON_NEW} Reportar un problema", font=FONT_TITLE,
                 pad=((0, 0), (4, 8)))],
        [sg.Text("Describe que esta pasando y crearemos un ticket"
                 " de soporte para ti.",
                 font=FONT_SMALL, text_color="#aaaacc")],
        [sg.HorizontalSeparator()],
        [sg.Text("Dispositivo:", size=(12, 1), font=FONT_BODY),
         sg.Combo(device_options, default_value=NO_DEVICE,
                  key="-RPT_DEVICE-", size=(38, 1), font=FONT_BODY,
                  readonly=True)],
        [sg.Text("Descripcion:", size=(12, 1), font=FONT_BODY),
         sg.Multiline(key="-RPT_DESC-", size=(38, 5), font=FONT_BODY,
                      no_scrollbar=False)],
        [sg.Text("", key="-RPT_MSG-", text_color=COLOR_DOWN, size=(50, 1))],
        [sg.Push(),
         sg.Button(f"{ICON_CONFIRM} Crear ticket", key="-RPT_OK-",
                   button_color=BTN_PRIMARY, font=FONT_BODY),
         sg.Button("Cancelar", key="-RPT_CANCEL-",
                   button_color=BTN_DANGER, font=FONT_BODY)],
    ]

    dlg = sg.Window(
        "Reportar problema", layout, modal=True, finalize=True,
        keep_on_top=True, margins=(16, 12),
    )
    try:
        dlg.TKroot.focus_force()
    except Exception:
        pass

    success = False
    final_msg = ""
    try:
        while True:
            ev, vals = dlg.read()
            if ev in (sg.WIN_CLOSED, "-RPT_CANCEL-"):
                final_msg = ""
                break
            if ev == "-RPT_OK-":
                description = (vals.get("-RPT_DESC-") or "").strip()
                if not description:
                    dlg["-RPT_MSG-"].update(
                        "La descripcion no puede estar vacia."
                    )
                    continue
                chosen = vals.get("-RPT_DEVICE-", NO_DEVICE)
                device_id = (
                    device_lookup.get(chosen) if chosen != NO_DEVICE else None
                )

                dlg["-RPT_OK-"].update(disabled=True)
                dlg["-RPT_CANCEL-"].update(disabled=True)
                dlg["-RPT_MSG-"].update(
                    "Creando ticket...", text_color="#aaaacc"
                )

                holder: list = []
                done = threading.Event()

                def _bg() -> None:
                    try:
                        t = create_manual_ticket(
                            client_username, description, device_id
                        )
                        holder.append(t)
                    except Exception as exc:
                        logger.error(
                            "Manual ticket failed: %s", exc, exc_info=True
                        )
                        holder.append(None)
                    finally:
                        done.set()

                threading.Thread(
                    target=_bg, daemon=True, name="manual-ticket"
                ).start()
                while not done.is_set():
                    dlg.read(timeout=100)

                ticket = holder[0] if holder else None
                if ticket is None:
                    dlg["-RPT_MSG-"].update(
                        "No se pudo crear el ticket. Revisa los datos."
                    )
                    dlg["-RPT_OK-"].update(disabled=False)
                    dlg["-RPT_CANCEL-"].update(disabled=False)
                    continue
                success = True
                final_msg = (
                    f"Ticket #{ticket.ticket_id} creado y asignado a"
                    f" {ticket.assigned_tech or 'soporte'}."
                )
                break
    finally:
        dlg.close()
    return success, final_msg


def open_client_window(session: Session) -> None:
    data_bridge = make_bridge()
    llm_bridge = make_bridge()

    data_thread = threading.Thread(
        target=_data_worker, args=(data_bridge, session.username),
        daemon=True, name=f"client-data-{session.username}",
    )
    data_thread.start()
    llm_thread = start_llm_worker(llm_bridge, session.username)

    ticket_headings = ["ID", "Dispositivo", "Estado", "Creado"]
    ticket_col_widths = [8, 20, 12, 16]

    # ── Chat column ─────────────────────────────────────────────────────
    chat_layout = [
        [sg.Multiline(key="-CHAT-", size=(58, 16), disabled=True,
                       write_only=True, autoscroll=True, font=FONT_MONO,
                       background_color="#0d1117", text_color="#e0e0e0",
                       no_scrollbar=False, expand_x=True)],
        [sg.Input(key="-MSG_INPUT-", size=(46, 1), font=FONT_BODY,
                   do_not_clear=True,
                   tooltip="Escribe tu consulta y presiona Enter",
                   expand_x=True),
         sg.Button(f"{ICON_CHAT} Enviar", key="-SEND-",
                   bind_return_key=True, size=(10, 1),
                   button_color=BTN_PRIMARY, font=FONT_BODY)],
        [sg.Text("", key="-CHAT_STATUS-", text_color=COLOR_WARNING,
                 size=(58, 1), font=("Helvetica", 9),
                 relief=sg.RELIEF_SUNKEN, pad=((4, 4), (2, 2)))],
    ]

    # ── Services/tickets column ─────────────────────────────────────────
    info_layout = [
        [sg.Frame("Mis Servicios", [
            [sg.Text("Servicios contratados y su estado actual:",
                     font=FONT_SMALL, text_color="#888888")],
            [sg.Listbox(values=[], key="-SERVICES-", size=(36, 5),
                         enable_events=False, font=FONT_BODY,
                         no_scrollbar=False)],
        ], font=FONT_SUBTITLE, pad=PAD_SECTION, expand_x=True)],
        [sg.Frame("Mis Tickets", [
            [sg.Text("Historial de incidencias reportadas:",
                     font=FONT_SMALL, text_color="#888888")],
            [sg.Table(values=[], headings=ticket_headings,
                      key="-TICKETS-", col_widths=ticket_col_widths,
                      auto_size_columns=False, justification="center",
                      num_rows=7, font=FONT_BODY,
                      header_font=FONT_SUBTITLE,
                      alternating_row_color="#1e2a3a", row_colors=[],
                      expand_x=True)],
            [sg.Push(),
             sg.Button(f"{ICON_NEW} Reportar problema", key="-REPORT-",
                       button_color=BTN_PRIMARY, font=FONT_BODY)],
        ], font=FONT_SUBTITLE, pad=PAD_SECTION, expand_x=True, expand_y=True)],
    ]

    # ── main layout ─────────────────────────────────────────────────────
    layout = [
        [sg.Text(f"{ICON_CHAT} Portal Cliente", font=FONT_TITLE, pad=PAD_OUTER),
         sg.Text(f"— {session.full_name}", font=FONT_BODY, text_color="#aaaacc"),
         sg.Push(),
         sg.Button(f"{ICON_REFRESH} Actualizar", key="-REFRESH-",
                   size=BTN_SIZE_NORMAL, button_color=BTN_PRIMARY),
         sg.Button(f"{ICON_LOGOUT} Cerrar sesion", key="-LOGOUT-",
                   size=BTN_SIZE_NORMAL, button_color=BTN_DANGER)],
        [sg.HorizontalSeparator(pad=PAD_SECTION)],
        [sg.Column(info_layout, vertical_alignment="top", pad=PAD_SECTION),
         sg.VSeparator(),
         sg.Column([
             [sg.Frame(f"{ICON_CHAT} Chat con Soporte IA (qwen2.5:0.5b)", [
                 [sg.Text("Pregunta sobre tus servicios, tickets o cualquier"
                          " incidencia tecnica.",
                          font=FONT_SMALL, text_color="#888888")],
                 *chat_layout,
             ], font=FONT_SUBTITLE, pad=PAD_SECTION, expand_x=True,
               expand_y=True)],
         ], vertical_alignment="top", pad=PAD_SECTION, expand_x=True)],
        [sg.Text("", key="-STATUS_BAR-", text_color=COLOR_UNKNOWN,
                 size=(40, 1), font=("Helvetica", 9),
                 relief=sg.RELIEF_SUNKEN, pad=((6, 6), (4, 4))),
         sg.Text("○", key="-LLM_DOT-", text_color=COLOR_UNKNOWN,
                 font=("Helvetica", 11, "bold"), size=(2, 1),
                 pad=((0, 2), (4, 4))),
         sg.Text("Ollama: comprobando...", key="-LLM_HEALTH-",
                 text_color=COLOR_UNKNOWN, font=("Helvetica", 9),
                 size=(28, 1), pad=((0, 6), (4, 4))),
         sg.Push(),
         sg.Text("", key="-CLOCK-", font=("Helvetica", 9),
                 text_color="#888888", size=(18, 1),
                 justification="right", pad=((0, 6), (4, 4)))],
    ]

    window = sg.Window(
        f"TelcoOps-Mini — Cliente: {session.username}",
        layout, finalize=True, resizable=True, size=(1020, 620),
    )
    window.bind("<F5>", "-F5-")
    window.set_min_size((800, 500))

    window["-CHAT-"].update(
        f"Bienvenido/a {session.full_name}.\n"
        "Puedes preguntarme sobre tus servicios, tickets o cualquier"
        " incidencia.\n"
        "Ejemplos: '¿que pasa con mi servicio?',"
        " '¿tengo algun ticket abierto?'\n"
        + "─" * 52 + "\n\n"
    )

    chat_history: list[dict] = []
    open_tickets_for_llm: list[dict] = []
    closed_recent_for_llm: list[dict] = []
    client_devices: list[dict] = []
    client_services_for_llm: list[dict] = []

    waiting_for_llm = False
    current_request_id: int | None = None
    building_row_start: int | None = None
    building_text = ""
    last_chunk_at: float = 0.0
    llm_sent_at: float = 0.0
    spin_tick = 0

    _last_service_labels: list[str] = []
    _last_ticket_rows: list[list] = []
    last_llm_status: dict | None = None

    data_bridge.send_request({"action": "get_data"})
    data_bridge.send_request({"action": "ping_now"})

    user_color = chat_bubble_colors("user")[1]
    asst_color = chat_bubble_colors("assistant")[1]
    _BUILD_MARK = "asst_build_start"

    def _append_user_line(text: str) -> None:
        window["-CHAT-"].update(
            f"Tu: {text}\n", append=True, text_color_for_value=user_color
        )

    def _begin_assistant_row() -> None:
        nonlocal building_row_start, building_text
        widget = window["-CHAT-"].Widget
        building_text = ""
        try:
            widget.configure(state="normal")
            try:
                widget.mark_unset(_BUILD_MARK)
            except Exception:
                pass
            widget.mark_set(_BUILD_MARK, "end-1c")
            widget.mark_gravity(_BUILD_MARK, "left")
            widget.insert("end", "Asistente: ▍")
            widget.configure(state="disabled")
            widget.see("end")
            building_row_start = True
        except Exception as exc:
            logger.warning("Could not start assistant row: %s", exc)
            building_row_start = None
            window["-CHAT-"].update(
                "Asistente: ▍", append=True, text_color_for_value=asst_color
            )

    def _replace_building_row(new_text: str, *, cursor: bool) -> None:
        widget = window["-CHAT-"].Widget
        try:
            if building_row_start and _BUILD_MARK in widget.mark_names():
                widget.configure(state="normal")
                widget.delete(_BUILD_MARK, "end")
                cursor_mark = "▍" if cursor else ""
                widget.insert("end", f"Asistente: {new_text}{cursor_mark}")
                widget.configure(state="disabled")
                widget.see("end")
            else:
                window["-CHAT-"].update(
                    f"Asistente: {new_text}\n", append=True
                )
        except Exception as exc:
            logger.warning("Could not patch chat row: %s", exc)
            window["-CHAT-"].update(
                f"Asistente: {new_text}\n", append=True
            )

    def _finalise_building_row(final_text: str) -> None:
        _replace_building_row(final_text, cursor=False)
        widget = window["-CHAT-"].Widget
        try:
            widget.mark_unset(_BUILD_MARK)
        except Exception:
            pass
        window["-CHAT-"].update("\n", append=True)

    def _abandon_building_row(reason: str | None = None) -> None:
        nonlocal building_row_start
        widget = window["-CHAT-"].Widget
        if not building_row_start:
            return
        try:
            widget.configure(state="normal")
            if _BUILD_MARK in widget.mark_names():
                widget.delete(_BUILD_MARK, "end")
                widget.mark_unset(_BUILD_MARK)
            if reason:
                widget.insert(
                    "end",
                    f"[respuesta anterior cancelada: {reason}]\n",
                )
            widget.configure(state="disabled")
            widget.see("end")
        except Exception:
            pass
        building_row_start = None

    def _enable_send() -> None:
        window["-SEND-"].update(disabled=False)
        try:
            window["-MSG_INPUT-"].set_focus()
        except Exception:
            pass

    while True:
        event, values = window.read(timeout=REFRESH_MS)
        window["-CLOCK-"].update(
            datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        )

        if event == sg.TIMEOUT_EVENT:
            data_bridge.send_request({"action": "get_data"})

            if waiting_for_llm:
                ref = last_chunk_at if last_chunk_at else llm_sent_at
                elapsed = time.monotonic() - ref
                spin_tick += 1
                frame = spinner_frame(spin_tick)
                window["-CHAT_STATUS-"].update(
                    f"{frame} El asistente esta pensando... ({int(elapsed)}s)",
                    text_color=COLOR_STREAMING,
                )
                if elapsed > _LLM_TIMEOUT_S:
                    waiting_for_llm = False
                    current_request_id = None
                    _abandon_building_row(reason="sin respuesta")
                    window["-CHAT_STATUS-"].update(
                        f"{ICON_WARNING} El asistente no respondio a tiempo."
                        " Verifica que Ollama este corriendo.",
                        text_color=COLOR_DOWN,
                    )
                    _enable_send()
            else:
                window["-CHAT_STATUS-"].update("")

        elif event in (sg.WIN_CLOSED, "-LOGOUT-"):
            data_bridge.send_request({"action": "shutdown"})
            llm_bridge.send_request({"action": "shutdown"})
            break

        elif event in ("-REFRESH-", "-F5-"):
            data_bridge.send_request({"action": "get_data"})
            data_bridge.send_request({"action": "ping_now"})

        elif event == "-REPORT-":
            ok, msg = _open_report_dialog(
                window, session.username, client_devices
            )
            if ok:
                data_bridge.send_request({"action": "get_data"})
                window["-CHAT_STATUS-"].update(msg, text_color=COLOR_UP)
            elif msg:
                window["-CHAT_STATUS-"].update(msg, text_color=COLOR_DOWN)

        elif event == "-SEND-":
            msg = values["-MSG_INPUT-"].strip()
            if not msg:
                continue

            if waiting_for_llm:
                _abandon_building_row(reason="nueva pregunta")
            _append_user_line(msg)
            window["-MSG_INPUT-"].update("")
            _begin_assistant_row()

            window["-CHAT_STATUS-"].update(
                f"{spinner_frame(0)} El asistente esta pensando...",
                text_color=COLOR_STREAMING,
            )
            window["-SEND-"].update(disabled=True)
            waiting_for_llm = True
            current_request_id = None
            building_text = ""
            llm_sent_at = time.monotonic()
            last_chunk_at = 0.0
            spin_tick = 0
            chat_history.append({"role": "user", "content": msg})
            llm_bridge.send_request({
                "action": "chat",
                "message": msg,
                "history": list(chat_history[:-1]),
                "open_tickets": open_tickets_for_llm,
                "closed_recent": closed_recent_for_llm,
                "devices": client_devices,
                "services": client_services_for_llm,
            })

        for resp in data_bridge.drain_responses():
            action = resp.get("action")
            if action == "data":
                services = resp.get("services", [])
                tickets = resp.get("tickets", [])
                open_tickets_for_llm = resp.get("open_tickets_for_llm", [])
                closed_recent_for_llm = resp.get(
                    "closed_recent_for_llm", []
                )
                client_devices = resp.get("devices", [])
                client_services_for_llm = resp.get(
                    "services_for_llm", []
                )

                service_labels = [
                    _service_label(s, client_devices) for s in services
                ] or ["Sin servicios registrados"]
                if service_labels != _last_service_labels:
                    window["-SERVICES-"].update(service_labels)
                    _last_service_labels = service_labels

                ticket_rows = [
                    [
                        t["ticket_id"],
                        t["device_name"],
                        {
                            "open": "Abierto",
                            "in_progress": "En progreso",
                            "closed": "Cerrado",
                        }.get(t["status"], t["status"]),
                        t["created_at"].strftime("%Y-%m-%d %H:%M"),
                    ]
                    for t in tickets
                ]
                if ticket_rows != _last_ticket_rows:
                    row_colors = ticket_row_colors(tickets)
                    window["-TICKETS-"].update(
                        values=ticket_rows, row_colors=row_colors
                    )
                    _last_ticket_rows = ticket_rows

                open_count = len(open_tickets_for_llm)
                down_devices = [
                    d for d in client_devices
                    if d.get("status") == "down"
                ]
                if down_devices:
                    bar_msg = (
                        f"{ICON_WARNING} {len(down_devices)}"
                        " dispositivo(s) con falla"
                    )
                    bar_color = COLOR_DOWN
                elif open_count:
                    bar_msg = (
                        f"{ICON_TICKET} {open_count} ticket(s) abierto(s)"
                    )
                    bar_color = COLOR_WARNING
                else:
                    bar_msg = (
                        f"{ICON_CONFIRM} Todos tus servicios"
                        " estan operativos"
                    )
                    bar_color = COLOR_UP
                window["-STATUS_BAR-"].update(
                    bar_msg, text_color=bar_color
                )

            elif action == "llm_status":
                last_llm_status = {
                    "ok": resp.get("ok", False),
                    "model_loaded": resp.get("model_loaded", False),
                    "error": resp.get("error"),
                }
                dot, color, label = _llm_status_indicator(last_llm_status)
                window["-LLM_DOT-"].update(dot, text_color=color)
                window["-LLM_HEALTH-"].update(label, text_color=color)

        for resp in llm_bridge.drain_responses():
            action = resp.get("action")
            resp_id = resp.get("request_id")

            if (
                waiting_for_llm
                and current_request_id is None
                and resp_id is not None
            ):
                current_request_id = resp_id

            if (
                resp_id is not None
                and current_request_id is not None
                and resp_id != current_request_id
            ):
                continue

            if action == "chat_chunk":
                delta = resp.get("text", "")
                if not delta:
                    continue
                building_text += delta
                last_chunk_at = time.monotonic()
                _replace_building_row(building_text, cursor=True)

            elif action == "chat_done":
                full_text = (
                    resp.get("full_text", "") or building_text
                )
                _finalise_building_row(full_text)
                chat_history.append(
                    {"role": "assistant", "content": full_text}
                )
                window["-CHAT_STATUS-"].update("")
                _enable_send()
                waiting_for_llm = False
                current_request_id = None
                building_text = ""
                building_row_start = None

            elif action == "chat_response":
                text = resp.get("text", "")
                if not waiting_for_llm:
                    continue
                _finalise_building_row(text)
                window["-CHAT_STATUS-"].update(
                    f"{ICON_WARNING} {text[:80]}",
                    text_color=COLOR_DOWN,
                )
                _enable_send()
                waiting_for_llm = False
                current_request_id = None
                building_text = ""
                building_row_start = None

    window.close()
    data_thread.join(timeout=2)
    llm_thread.join(timeout=2)
