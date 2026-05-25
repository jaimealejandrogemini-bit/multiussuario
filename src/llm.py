"""Ollama client for the customer chatbot. Runs in a background thread.

Streaming-first design:
    - The worker streams tokens from Ollama's ``/api/chat`` endpoint and pushes
      them to the GUI via the bridge as ``chat_chunk`` messages so the user
      sees text appearing in real time.
    - A monotonically increasing ``request_id`` allows late chunks from a
      cancelled request to be discarded by the GUI.
    - A ``threading.Event`` (``cancel_event``) lets a new chat request abort
      the stream in flight.

Bridge contract (responses):
    - ``{"action": "chat_chunk",    "request_id": N, "text": "<delta>"}``
        Emitted for each incremental fragment of the assistant's reply.
    - ``{"action": "chat_done",     "request_id": N, "full_text": "..."}``
        Emitted once when streaming finishes successfully.
    - ``{"action": "chat_response", "request_id": N, "text": "..."}``
        Used for error messages and as a final aggregated payload after
        ``chat_done`` to keep clients that only listen for ``chat_response``
        working unchanged.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any

import httpx

from src.bridge import Bridge

logger = logging.getLogger(__name__)

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:0.5b")
HISTORY_MAX = int(os.environ.get("LLM_HISTORY_MAX", "6"))
STREAM_TIMEOUT = float(os.environ.get("LLM_STREAM_TIMEOUT", "120.0"))
WARMUP_TIMEOUT = float(os.environ.get("LLM_WARMUP_TIMEOUT", "60.0"))
PING_TIMEOUT = float(os.environ.get("LLM_PING_TIMEOUT", "3.0"))

# --- Prompt specialized for NOC ---
SYSTEM_PROMPT = """
Eres un Ingeniero de Soporte de Nivel 2 en un NOC regional de Backbone de Fibra Óptica.
Tu objetivo es diagnosticar fallos de red usando telemetría en tiempo real.

Reglas de Diagnóstico:
1. Si un nodo está en estado 'down', sospecha primero de: Corte de fibra física, fallo de transceptor SFP, o pérdida de potencia óptica (LOS).
2. Potencia óptica ideal: -15 dBm a -20 dBm. Si es menor a -30 dBm, declara una falla de atenuación.
3. Mantén tus respuestas técnicas, concisas y orientadas a la resolución de problemas (troubleshooting).
"""

# Module-level monotonic counter for chat requests.
_request_counter_lock = threading.Lock()
_request_counter = 0

# Module-level cancellation event for the currently running stream.
# Workers set this when a new chat request supersedes the previous one.
_active_cancel: threading.Event | None = None
_active_lock = threading.Lock()

def _build_context() -> str:
    from src.db import get_root, open_connection
    conn = open_connection()
    try:
        root = get_root(conn)
        devices = root["devices"]
        context = "TELEMETRIA DE RED ACTUAL:\n"
        for dev_id, dev in devices.items():
            power = dev.optical_power_dbm if dev.status == 'up' else -99.0
            context += f"- {dev.name}: Estado={dev.status}, Potencia={power:.2f} dBm\n"
        return context
    finally:
        conn.close()

# ... (rest of the file)


def _next_request_id() -> int:
    """Return the next monotonically increasing request id."""
    global _request_counter
    with _request_counter_lock:
        _request_counter += 1
        return _request_counter


def _build_system_prompt(
    client_username: str,
    open_tickets: list[dict],
    devices: list[dict] | None = None,
    services: list[dict] | None = None,
    closed_recent: list[dict] | None = None,
) -> str:
    """Build a ticket-analysis-oriented system prompt for the support chatbot.

    The chatbot's PRIMARY purpose is to help the client understand THEIR open
    tickets: what failed, when, who is assigned, last update, and a realistic
    expectation. Services and devices are CONTEXT to correlate failures.

    The prompt is rebuilt on every request so the model always sees the freshest
    snapshot. Format is intentionally explicit so the model cannot claim it
    lacks information.

    Args:
        client_username: The logged-in client's username.
        open_tickets: Snapshot of OPEN/in-progress tickets for this client.
        devices: Snapshot of the client's devices (id/name/type/status).
        services: Snapshot of the client's services (name/status/device).
        closed_recent: Up to 5 most recently closed tickets, for historical
            questions ("que paso con el incidente de ayer?").

    Returns:
        A system prompt string in Spanish.
    """
    devices = devices or []
    services = services or []
    open_tickets = open_tickets or []
    closed_recent = closed_recent or []

    # --- Resumen al frente: que esta caido y que no ---
    # Pre-computado para que el modelo NO tenga que filtrar la lista entera
    # buscando los DOWN — modelos chicos (qwen 0.5B) suelen listar todo.
    services_down = [s for s in services if s.get("status") == "down"]
    services_up = [s for s in services if s.get("status") == "up"]
    devices_down = [d for d in devices if d.get("status") == "down"]

    if services_down:
        summary_down = "SERVICIOS CON FALLA AHORA MISMO: " + ", ".join(
            f"{s.get('name', '?')}" for s in services_down
        )
    else:
        summary_down = "SERVICIOS CON FALLA AHORA MISMO: NINGUNO"
    if services_up:
        summary_up = "SERVICIOS FUNCIONANDO BIEN: " + ", ".join(
            f"{s.get('name', '?')}" for s in services_up
        )
    else:
        summary_up = "SERVICIOS FUNCIONANDO BIEN: NINGUNO"
    if devices_down:
        summary_dev = "DISPOSITIVOS CAIDOS: " + ", ".join(
            f"{d.get('name', '?')}" for d in devices_down
        )
    else:
        summary_dev = "DISPOSITIVOS CAIDOS: NINGUNO"
    summary_block = (
        "=== RESUMEN RAPIDO (usalo para responder con precision) ===\n"
        f"{summary_down}\n"
        f"{summary_up}\n"
        f"{summary_dev}"
    )

    # --- TICKETS ABIERTOS (la pieza central) ---
    if open_tickets:
        lines = []
        for t in open_tickets:
            notes = t.get("notes") or []
            notes_block = ""
            if notes:
                notes_block = "\n      Notas recientes:\n" + "\n".join(
                    f"        * {n}" for n in notes
                )
            source = t.get("source", "auto")
            origin_line = (
                "      Origen: REPORTE DEL CLIENTE (ticket manual)"
                if source == "manual"
                else "      Origen: detectado automaticamente por el monitor"
            )
            description = (t.get("description") or "").strip()
            description_line = (
                f"\n      Descripcion del cliente: {description}"
                if description else ""
            )
            lines.append(
                f"  - Ticket #{t.get('id', '?')}\n"
                f"      Dispositivo afectado: {t.get('device', '?')}\n"
                f"      Estado: {t.get('status', '?').upper()}\n"
                f"      Tecnico asignado: {t.get('assigned_tech', 'sin asignar')}\n"
                f"      Abierto: {t.get('created_at', '?')} ({t.get('age', '?')})\n"
                f"      Ultima actualizacion: {t.get('last_update', '?')}\n"
                f"{origin_line}"
                f"{description_line}"
                f"{notes_block}"
            )
        open_block = "TICKETS ABIERTOS DEL CLIENTE:\n" + "\n\n".join(lines)
    else:
        open_block = "TICKETS ABIERTOS DEL CLIENTE: NINGUNO (no hay incidentes activos)"

    # --- Tickets cerrados recientes (historial) ---
    if closed_recent:
        closed_lines = "\n".join(
            f"  - Ticket #{t.get('id', '?')}: {t.get('device', '?')} "
            f"— abierto {t.get('created_at', '?')}, cerrado {t.get('closed_at', '?')} "
            f"por {t.get('assigned_tech', 'sin asignar')}"
            for t in closed_recent
        )
        closed_block = f"TICKETS CERRADOS RECIENTES (historial):\n{closed_lines}"
    else:
        closed_block = "TICKETS CERRADOS RECIENTES: NINGUNO"

    # --- Servicios (contexto) ---
    if services:
        svc_lines = "\n".join(
            f"  - {s.get('name', '?')} "
            f"(equipo: {s.get('device_name') or s.get('device_id', '?')}) "
            f"— estado: {s.get('status', 'desconocido').upper()}"
            for s in services
        )
        services_block = f"SERVICIOS CONTRATADOS POR EL CLIENTE:\n{svc_lines}"
    else:
        services_block = "SERVICIOS CONTRATADOS: NINGUNO"

    # --- Dispositivos (contexto) ---
    if devices:
        dev_lines = "\n".join(
            f"  - {d.get('name', '?')} "
            f"(tipo: {d.get('type', '?')}) "
            f"— estado actual: {d.get('status', 'desconocido').upper()}"
            for d in devices
        )
        devices_block = f"DISPOSITIVOS DEL CLIENTE:\n{dev_lines}"
    else:
        devices_block = "DISPOSITIVOS DEL CLIENTE: NINGUNO"

    # Pre-compute SHORT canned answers (no template, just prose). qwen 0.5B
    # tends to copy the "PREGUNTA:/RESPUESTA:" structure literally, so we
    # phrase the examples as direct narrative cases instead.
    if services_down:
        down_names = ", ".join(s.get("name", "?") for s in services_down)
        ex_falla = (
            f"Cuando el cliente pregunte que servicios fallan, di algo como: "
            f"\"Tu servicio {down_names} esta presentando una falla. Ya "
            f"tenemos un tecnico trabajando para restablecerlo.\""
        )
    else:
        ex_falla = (
            "Cuando el cliente pregunte que servicios fallan, di algo como: "
            "\"Ninguno de tus servicios tiene falla en este momento; todo "
            "esta operativo.\""
        )

    if open_tickets:
        t0 = open_tickets[0]
        ex_ticket = (
            f"Cuando el cliente pregunte que pasa con su servicio, di algo "
            f"como: \"Tienes el ticket #{t0.get('id')} abierto por una falla "
            f"en {t0.get('device')}; lo esta atendiendo "
            f"{t0.get('assigned_tech')} desde {t0.get('age')}.\""
        )
        ex_cuando = (
            f"Cuando el cliente pregunte cuando se resuelve, di algo como: "
            f"\"{t0.get('assigned_tech')} ya esta trabajando en el ticket "
            f"#{t0.get('id')}; no tengo una fecha exacta, pero le daremos "
            f"seguimiento hasta resolverlo.\""
        )
    else:
        ex_ticket = (
            "Cuando el cliente pregunte que pasa con su servicio, di algo "
            "como: \"No tienes tickets abiertos en este momento; tus servicios "
            "estan operativos.\""
        )
        ex_cuando = ""

    examples = "\n".join(x for x in [ex_falla, ex_ticket, ex_cuando] if x)

    return (
        f"Eres un agente de soporte tecnico de TelcoOps atendiendo al cliente "
        f"'{client_username}'. Responde BREVE, con DATOS REALES, en espanol.\n\n"
        "GLOSARIO:\n"
        "  estado UP   = funcionando bien, SIN problema.\n"
        "  estado DOWN = CAIDO, con falla.\n"
        "Un servicio o dispositivo UP NO esta fallando. NUNCA lo cuentes "
        "como problema.\n\n"
        f"{summary_block}\n\n"
        f"{open_block}\n\n"
        f"{closed_block}\n\n"
        f"{services_block}\n\n"
        f"{devices_block}\n\n"
        "INSTRUCCIONES POR CASO (sigue ESTAS frases como referencia, "
        "paraframeando con naturalidad — NO uses el formato literal):\n\n"
        f"{examples}\n\n"
        "REGLAS ESTRICTAS:\n"
        "1. UNA O DOS oraciones cortas en espanol.\n"
        "2. NO listes servicios UP como si fueran problema.\n"
        "3. NO uses bullets, listas con * o estructura JSON.\n"
        "4. NO repitas la misma frase ni copies bloques literales del contexto.\n"
        "5. NO inventes datos.\n"
        f"6. Eres el agente SOLO de '{client_username}'. NO menciones a otros "
        "clientes."
    )


def _build_payload(
    messages: list[dict[str, str]], system_prompt: str, stream: bool = True
) -> dict[str, Any]:
    """Build the JSON payload for ``/api/chat``.

    Args:
        messages: Chat history messages to send (already trimmed).
        system_prompt: System prompt to prepend.
        stream: Whether to request streaming output.

    Returns:
        A dict ready to be JSON-serialized for Ollama.
    """
    return {
        "model": OLLAMA_MODEL,
        "messages": [{"role": "system", "content": system_prompt}] + messages,
        "stream": stream,
        "keep_alive": "60m",
        "options": {
            # Modelos chicos (qwen 0.5B) son menos creativos pero mas
            # consistentes con temperatura baja. num_predict=100 ya basta para
            # 1-2 oraciones; ata el techo y evita ramblings.
            "num_predict": 100,
            "temperature": 0.2,
            "top_p": 0.8,
            "repeat_penalty": 1.5,
        },
    }


def ping() -> dict[str, Any]:
    """Check Ollama availability and whether the configured model is loaded.

    Performs a fast ``GET /api/tags`` call. Network and HTTP errors are caught
    and reported via the returned dict rather than raised.

    Returns:
        Dict with keys:
            - ``ok`` (bool): Whether Ollama responded successfully.
            - ``model_loaded`` (bool): Whether ``OLLAMA_MODEL`` is in the list
              of locally pulled models.
            - ``error`` (str | None): Human-readable error if any.
    """
    try:
        with httpx.Client(timeout=PING_TIMEOUT) as client:
            resp = client.get(f"{OLLAMA_HOST}/api/tags")
            resp.raise_for_status()
            payload = resp.json()
        models = payload.get("models", []) or []
        names = {m.get("name", "") for m in models}
        # Ollama tags sometimes return names without the ``:latest`` suffix.
        normalized = {n.split(":")[0] for n in names}
        loaded = OLLAMA_MODEL in names or OLLAMA_MODEL.split(":")[0] in normalized
        return {"ok": True, "model_loaded": loaded, "error": None}
    except httpx.ConnectError as exc:
        return {"ok": False, "model_loaded": False, "error": f"offline: {exc}"}
    except httpx.TimeoutException:
        return {"ok": False, "model_loaded": False, "error": "timeout"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "model_loaded": False, "error": str(exc)}


_warmup_done = threading.Event()


def warmup_in_background() -> threading.Thread:
    """Launch _warmup_model in a daemon thread and return immediately.

    Designed to be called from main.py at startup so the (potentially very slow)
    first model load happens in parallel with the login screen.  When the LLM
    worker later starts, it checks ``_warmup_done`` and skips the redundant
    warm-up call if this background warm-up already completed.
    """
    def _bg() -> None:
        _warmup_model()
        _warmup_done.set()

    t = threading.Thread(target=_bg, daemon=True, name="llm-warmup")
    t.start()
    return t


def _warmup_model() -> None:
    """Pre-load the model into RAM so the first real request is fast.

    The warm-up is skipped silently if the model is not pulled, since waiting
    for the full ``STREAM_TIMEOUT`` window would freeze the worker for the
    rest of the session.
    """
    status = ping()
    if not status["ok"]:
        logger.warning("LLM warm-up skipped: Ollama unreachable (%s)", status["error"])
        return
    if not status["model_loaded"]:
        logger.warning(
            "LLM warm-up skipped: model %s is not pulled. "
            "Run: docker exec telco_ollama ollama pull %s",
            OLLAMA_MODEL,
            OLLAMA_MODEL,
        )
        return
    try:
        payload = {
            "model": OLLAMA_MODEL,
            "messages": [{"role": "user", "content": "ok"}],
            "stream": False,
            "keep_alive": "60m",
            "options": {"num_predict": 1},
        }
        with httpx.Client(timeout=WARMUP_TIMEOUT) as client:
            client.post(f"{OLLAMA_HOST}/api/chat", json=payload)
        logger.info("LLM warm-up complete for model %s", OLLAMA_MODEL)
    except Exception as exc:  # noqa: BLE001
        logger.warning("LLM warm-up failed: %s", exc)


def _stream_ollama(
    messages: list[dict[str, str]],
    system_prompt: str,
    request_id: int,
    bridge: Bridge,
    cancel_event: threading.Event,
) -> tuple[bool, str]:
    """Stream a chat completion from Ollama and forward chunks to the bridge.

    Args:
        messages: Chat history to send (trimmed, plus current user message).
        system_prompt: System prompt to prepend.
        request_id: The id assigned to this request — copied into every chunk.
        bridge: Bridge to push ``chat_chunk`` messages onto.
        cancel_event: Set externally to abort streaming early.

    Returns:
        Tuple ``(success, full_text)`` where ``success`` is False if an error
        was emitted (an explanatory ``chat_response`` is sent in that case).
    """
    payload = _build_payload(messages, system_prompt, stream=True)
    full_text_parts: list[str] = []
    chunk_count = 0
    started = time.monotonic()
    try:
        with httpx.Client(timeout=STREAM_TIMEOUT) as client:
            with client.stream(
                "POST", f"{OLLAMA_HOST}/api/chat", json=payload
            ) as response:
                response.raise_for_status()
                for raw_line in response.iter_lines():
                    if cancel_event.is_set():
                        logger.info(
                            "Stream req_id=%s cancelled after %d chunks",
                            request_id,
                            chunk_count,
                        )
                        return True, "".join(full_text_parts)
                    if not raw_line:
                        continue
                    try:
                        event = json.loads(raw_line)
                    except json.JSONDecodeError:
                        logger.warning(
                            "Bad JSON line from Ollama (req=%s): %r",
                            request_id,
                            raw_line[:120],
                        )
                        continue
                    delta = ""
                    msg = event.get("message")
                    if isinstance(msg, dict):
                        delta = msg.get("content", "") or ""
                    elif "response" in event:  # /api/generate fallback shape
                        delta = event.get("response", "") or ""
                    if delta:
                        full_text_parts.append(delta)
                        chunk_count += 1
                        bridge.send_response(
                            {
                                "action": "chat_chunk",
                                "request_id": request_id,
                                "text": delta,
                            }
                        )
                    if event.get("done"):
                        break
        elapsed = time.monotonic() - started
        full_text = "".join(full_text_parts).strip()
        if not full_text:
            bridge.send_response(
                {
                    "action": "chat_response",
                    "request_id": request_id,
                    "text": (
                        "El asistente respondio vacio. Intenta reformular tu "
                        "pregunta."
                    ),
                }
            )
            return False, ""
        logger.info(
            "Stream req_id=%s done: %d chunks in %.2fs",
            request_id,
            chunk_count,
            elapsed,
        )
        return True, full_text
    except httpx.ConnectError:
        bridge.send_response(
            {
                "action": "chat_response",
                "request_id": request_id,
                "text": (
                    "El asistente de IA no esta disponible (Ollama offline). "
                    "Tus tickets estan registrados en el sistema."
                ),
            }
        )
        return False, ""
    except httpx.TimeoutException:
        partial = "".join(full_text_parts).strip()
        if partial:
            logger.warning("Stream req_id=%s timeout with partial text", request_id)
            return True, partial
        bridge.send_response(
            {
                "action": "chat_response",
                "request_id": request_id,
                "text": (
                    "El modelo tardo demasiado (CPU sin GPU es lento). "
                    "Intenta de nuevo: la segunda respuesta es mas rapida."
                ),
            }
        )
        return False, ""
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            text = (
                f"Modelo '{OLLAMA_MODEL}' no encontrado. Ejecuta: "
                f"docker exec telco_ollama ollama pull {OLLAMA_MODEL}"
            )
        else:
            logger.error("Ollama HTTP error: %s", exc)
            text = f"Error del servidor IA: {exc.response.status_code}"
        bridge.send_response(
            {"action": "chat_response", "request_id": request_id, "text": text}
        )
        return False, ""
    except Exception as exc:  # noqa: BLE001
        logger.error("Stream req_id=%s unexpected error: %s", request_id, exc)
        partial = "".join(full_text_parts).strip()
        if partial:
            bridge.send_response(
                {
                    "action": "chat_response",
                    "request_id": request_id,
                    "text": (
                        "La conexion se interrumpio. Esto es lo que alcance a "
                        f"recibir: {partial}"
                    ),
                }
            )
        else:
            bridge.send_response(
                {
                    "action": "chat_response",
                    "request_id": request_id,
                    "text": f"Error al contactar el asistente: {exc}",
                }
            )
        return False, ""


def _handle_chat_request(
    request: dict[str, Any],
    bridge: Bridge,
    client_username: str,
    request_id: int | None = None,
    cancel_event: threading.Event | None = None,
) -> None:
    """Process a single ``chat`` request: stream tokens and emit completion.

    Args:
        request: Incoming request dict from the bridge.
        bridge: Bridge to emit chunk/done/response messages on.
        client_username: Owner of this LLM worker.
        request_id: Pre-allocated id; allocated here if omitted (kept optional
            for direct callers in tests).
        cancel_event: Externally-managed cancel signal. If omitted, this call
            registers a fresh event in the module-level slot and cancels any
            previously active stream.
    """
    global _active_cancel

    if request_id is None:
        request_id = _next_request_id()

    if cancel_event is None:
        # Standalone invocation (tests / direct callers): manage the cancel
        # slot ourselves so the supersede-previous-stream semantics still hold.
        with _active_lock:
            if _active_cancel is not None and not _active_cancel.is_set():
                _active_cancel.set()
            cancel_event = threading.Event()
            _active_cancel = cancel_event

    user_message = request.get("message", "")
    history = request.get("history", []) or []
    open_tickets = request.get("open_tickets", []) or []
    closed_recent = request.get("closed_recent", []) or []
    devices = request.get("devices", []) or []
    services = request.get("services", []) or []

    logger.info(
        "Chat request req_id=%s user=%s len=%d hist=%d "
        "ctx(open=%d, closed=%d, devices=%d, services=%d)",
        request_id,
        client_username,
        len(user_message),
        len(history),
        len(open_tickets),
        len(closed_recent),
        len(devices),
        len(services),
    )

    # Rebuild prompt on every request to capture freshest context.
    system_prompt = _build_system_prompt(
        client_username, open_tickets, devices, services, closed_recent
    ) + "\n\n" + _build_context()
    trimmed_history = history[-HISTORY_MAX:]
    messages = trimmed_history + [{"role": "user", "content": user_message}]

    success, full_text = _stream_ollama(
        messages, system_prompt, request_id, bridge, cancel_event
    )

    if success and not cancel_event.is_set():
        bridge.send_response(
            {
                "action": "chat_done",
                "request_id": request_id,
                "full_text": full_text,
            }
        )
        # Keep legacy listeners (those that only handle ``chat_response``)
        # working without modification.
        bridge.send_response(
            {
                "action": "chat_response",
                "request_id": request_id,
                "text": full_text,
            }
        )


def start_llm_worker(bridge: Bridge, client_username: str) -> threading.Thread:
    """Start a background thread that dispatches LLM chat requests.

    The dispatcher thread polls the bridge for incoming requests and spawns a
    short-lived worker thread for each ``chat`` so the dispatcher can keep
    reading new messages — that's what makes mid-stream cancellation work:
    when a newer chat arrives, the dispatcher sets the cancel event of the
    previous in-flight stream before launching the next one.

    Args:
        bridge: Bridge shared with the GUI thread.
        client_username: Logged-in client's username, used in the system
            prompt and in thread naming for log readability.

    Returns:
        The dispatcher daemon thread.

    Bridge contract (requests):
        ``{"action": "chat", "message": "...", "history": [...],
           "open_tickets": [...], "devices": [...]}``
        ``{"action": "shutdown"}``
    """

    def _spawn_chat(request: dict[str, Any]) -> None:
        global _active_cancel
        # Allocate id and register the cancel event on the dispatcher thread
        # so request ordering and supersedes-old-stream semantics hold even
        # when chat threads run concurrently.
        request_id = _next_request_id()
        cancel_event = threading.Event()
        with _active_lock:
            if _active_cancel is not None and not _active_cancel.is_set():
                logger.info(
                    "Cancelling previous stream because req_id=%s arrived",
                    request_id,
                )
                _active_cancel.set()
            _active_cancel = cancel_event

        def _run() -> None:
            try:
                _handle_chat_request(
                    request,
                    bridge,
                    client_username,
                    request_id=request_id,
                    cancel_event=cancel_event,
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("Unhandled error in chat handler: %s", exc)
                bridge.send_response(
                    {
                        "action": "chat_response",
                        "request_id": request_id,
                        "text": f"Error interno del asistente: {exc}",
                    }
                )

        threading.Thread(
            target=_run, daemon=True, name=f"llm-chat-{client_username}"
        ).start()

    def _dispatcher_loop() -> None:
        logger.info("LLM worker started for %s", client_username)
        if _warmup_done.is_set():
            logger.info("LLM worker: warmup already done by main, skipping.")
        else:
            _warmup_model()
            _warmup_done.set()
        while True:
            request = bridge.poll_request(timeout=1.0)
            if request is None:
                continue
            action = request.get("action")
            if action == "shutdown":
                logger.info("LLM worker shutting down.")
                # Wake up any in-flight stream so it stops promptly.
                with _active_lock:
                    if _active_cancel is not None:
                        _active_cancel.set()
                break
            if action != "chat":
                continue
            _spawn_chat(request)

    thread = threading.Thread(
        target=_dispatcher_loop,
        daemon=True,
        name=f"llm-dispatch-{client_username}",
    )
    thread.start()
    return thread
