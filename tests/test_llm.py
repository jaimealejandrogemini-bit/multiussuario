"""Tests for LLM worker, prompt builder, streaming and ping (llm.py)."""

from __future__ import annotations

import json
import threading
import time
from unittest.mock import patch

import httpx

from src.bridge import make_bridge
from src.llm import (
    HISTORY_MAX,
    _build_payload,
    _build_system_prompt,
    _stream_ollama,
    ping,
    start_llm_worker,
)

# ---------- _build_system_prompt tests ----------

def test_prompt_includes_username():
    prompt = _build_system_prompt("cliente1", [], devices=[])
    assert "cliente1" in prompt


def test_prompt_no_tickets():
    prompt = _build_system_prompt("cliente1", [])
    assert "TICKETS ABIERTOS DEL CLIENTE: NINGUNO" in prompt


def test_prompt_with_tickets():
    tickets = [
        {
            "id": "abc123",
            "device": "Router Central",
            "status": "open",
            "created_at": "2026-05-11 10:00",
        }
    ]
    prompt = _build_system_prompt("cliente1", tickets)
    assert "abc123" in prompt
    assert "Router Central" in prompt


def test_prompt_no_devices():
    prompt = _build_system_prompt("cliente1", [], devices=None)
    assert "TICKETS ABIERTOS DEL CLIENTE: NINGUNO" in prompt
    assert "DISPOSITIVOS DEL CLIENTE: NINGUNO" in prompt


def test_prompt_all_devices_up():
    devices = [
        {"id": "dev-001", "name": "Router Central", "type": "router", "status": "up"}
    ]
    prompt = _build_system_prompt("cliente1", [], devices=devices)
    assert "Router Central" in prompt
    # Device block shows "estado actual: UP" (and never DOWN for an up device).
    assert "estado actual: UP" in prompt
    assert "estado actual: DOWN" not in prompt


def test_prompt_device_down_triggers_alert():
    devices = [
        {"id": "dev-001", "name": "Router Central", "type": "router", "status": "down"}
    ]
    prompt = _build_system_prompt("cliente1", [], devices=devices)
    assert "DOWN" in prompt
    assert "Router Central" in prompt


def test_prompt_mixed_device_statuses():
    devices = [
        {"id": "dev-001", "name": "Router Central", "type": "router", "status": "up"},
        {"id": "dev-002", "name": "Switch Baja", "type": "switch", "status": "down"},
    ]
    prompt = _build_system_prompt("cliente1", [], devices=devices)
    assert "DOWN" in prompt
    assert "Switch Baja" in prompt
    assert "Router Central" in prompt


def test_prompt_ticket_analysis_includes_diagnostic_fields():
    """The chatbot's PRIMARY purpose is ticket analysis. The prompt for an
    open ticket must include: id, device, status, assigned tech, age, last
    update and recent notes — that's what the model needs to actually analyze
    the incident, not just list it."""
    open_tickets = [
        {
            "id": "abc12345",
            "device": "Router Central",
            "status": "in_progress",
            "assigned_tech": "tecnico1",
            "created_at": "2026-05-16 09:30",
            "age": "hace 2 hora(s)",
            "last_update": "2026-05-16 10:15",
            "notes": ["[2026-05-16 10:15] Tecnico revisando enlace WAN"],
        }
    ]
    prompt = _build_system_prompt("cliente1", open_tickets)
    # The ticket itself
    assert "abc12345" in prompt
    assert "Router Central" in prompt
    # The diagnostic fields that turn a list into an analysis
    assert "tecnico1" in prompt
    assert "hace 2 hora(s)" in prompt
    assert "revisando enlace WAN" in prompt
    # The prompt explicitly identifies the chatbot as a support agent.
    assert "soporte" in prompt.lower()
    # And gives per-case instructions so the model can imitate the phrasing.
    assert "INSTRUCCIONES POR CASO" in prompt


def test_prompt_includes_manual_ticket_description():
    """Manual tickets carry the client's own description — the prompt must
    expose it so the model can echo back the customer's wording."""
    open_tickets = [
        {
            "id": "man12345",
            "device": "Router Central",
            "status": "open",
            "assigned_tech": "tecnico1",
            "created_at": "2026-05-16 09:30",
            "age": "hace 10 minuto(s)",
            "last_update": "2026-05-16 09:30",
            "notes": [],
            "source": "manual",
            "description": "Mi internet va muy lento desde la mañana",
        }
    ]
    prompt = _build_system_prompt("cliente1", open_tickets)
    assert "REPORTE DEL CLIENTE" in prompt
    assert "muy lento desde la" in prompt


def test_prompt_marks_auto_ticket_origin():
    open_tickets = [
        {
            "id": "auto1234",
            "device": "Switch X",
            "status": "in_progress",
            "assigned_tech": "tecnico1",
            "created_at": "2026-05-16 09:30",
            "age": "hace 5 minuto(s)",
            "last_update": "2026-05-16 09:30",
            "notes": [],
            "source": "auto",
            "description": "",
        }
    ]
    prompt = _build_system_prompt("cliente1", open_tickets)
    assert "detectado automaticamente" in prompt


def test_prompt_includes_closed_recent_history():
    """The model must be able to answer 'que paso con el ticket de ayer'."""
    closed = [
        {
            "id": "old12345",
            "device": "Switch Datacenter",
            "created_at": "2026-05-15 08:00",
            "closed_at": "2026-05-15 09:30",
            "assigned_tech": "tecnico2",
            "notes": [],
        }
    ]
    prompt = _build_system_prompt("cliente1", [], closed_recent=closed)
    assert "TICKETS CERRADOS RECIENTES" in prompt
    assert "old12345" in prompt
    assert "Switch Datacenter" in prompt
    assert "tecnico2" in prompt


def test_prompt_includes_services_block():
    services = [
        {
            "id": "svc-001",
            "name": "Internet Fibra 100MB",
            "status": "up",
            "device_id": "dev-001",
            "device_name": "Router Central",
        }
    ]
    prompt = _build_system_prompt("cliente1", [], services=services)
    assert "SERVICIOS CONTRATADOS" in prompt
    assert "Internet Fibra 100MB" in prompt
    assert "Router Central" in prompt
    assert "UP" in prompt


def test_prompt_forbids_asking_client_for_data():
    """The new prompt must explicitly tell the LLM NOT to ask the client for
    context it already has, which was the root cause of the bug where the
    model kept asking 'a que servicio te refieres'."""
    prompt = _build_system_prompt("cliente1", [], devices=[], services=[])
    # The prompt must contain explicit forbidden behaviours so the model
    # cannot fall back to "no tengo informacion" or "a que te refieres".
    assert "NO inventes" in prompt
    assert "NO repitas" in prompt
    assert "RESUMEN RAPIDO" in prompt


# ---------- _build_payload tests ----------

def test_build_payload_has_no_seed_key():
    """Regression: seed=-1 is invalid in Ollama, payload must omit it."""
    payload = _build_payload([{"role": "user", "content": "hi"}], "system")
    assert "seed" not in payload["options"]


def test_build_payload_options_tuned_for_support_chat():
    """Options must favour short, consistent, repetition-free answers — the
    chatbot is a tier-1 support agent, not a creative writer."""
    payload = _build_payload([{"role": "user", "content": "hi"}], "system")
    opts = payload["options"]
    assert opts["num_predict"] == 100
    assert opts["temperature"] == 0.2
    assert opts["top_p"] == 0.8
    assert opts["repeat_penalty"] == 1.5


def test_build_payload_defaults_to_streaming():
    payload = _build_payload([{"role": "user", "content": "hi"}], "system")
    assert payload["stream"] is True
    assert payload["keep_alive"] == "60m"


def test_build_payload_prepends_system_message():
    payload = _build_payload([{"role": "user", "content": "hello"}], "SYS")
    assert payload["messages"][0] == {"role": "system", "content": "SYS"}
    assert payload["messages"][1] == {"role": "user", "content": "hello"}


# ---------- streaming helpers ----------


class _FakeStreamResponse:
    """Mimics the context manager returned by ``httpx.Client.stream``."""

    def __init__(self, lines: list[str], status_code: int = 200):
        self._lines = lines
        self.status_code = status_code

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("POST", "http://x")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError(
                "boom", request=request, response=response
            )

    def iter_lines(self):
        yield from self._lines


class _FakeHttpxClient:
    """Drop-in fake for ``httpx.Client`` used in stream tests."""

    def __init__(self, lines: list[str], status_code: int = 200):
        self._lines = lines
        self._status = status_code

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def stream(self, method, url, json=None):  # noqa: A002 - matches httpx api
        return _FakeStreamResponse(self._lines, status_code=self._status)


def _ndjson(*chunks: dict) -> list[str]:
    """Serialize chat events as ndjson lines."""
    return [json.dumps(c) for c in chunks]


# ---------- _stream_ollama tests ----------


def test_stream_ollama_parses_ndjson_and_emits_chunks():
    bridge = make_bridge()
    cancel = threading.Event()
    lines = _ndjson(
        {"message": {"content": "Hola"}, "done": False},
        {"message": {"content": " mundo"}, "done": False},
        {"message": {"content": "!"}, "done": True},
    )
    with patch("src.llm.httpx.Client", return_value=_FakeHttpxClient(lines)):
        success, full_text = _stream_ollama(
            [{"role": "user", "content": "hi"}], "sys", 42, bridge, cancel
        )
    assert success is True
    assert full_text == "Hola mundo!"
    responses = bridge.drain_responses()
    chunks = [r for r in responses if r["action"] == "chat_chunk"]
    assert [c["text"] for c in chunks] == ["Hola", " mundo", "!"]
    # Every chunk carries the request_id we passed in.
    assert all(c["request_id"] == 42 for c in chunks)


def test_stream_ollama_skips_bad_json_lines():
    bridge = make_bridge()
    cancel = threading.Event()
    lines = [
        "not-json-at-all",
        json.dumps({"message": {"content": "ok"}, "done": True}),
    ]
    with patch("src.llm.httpx.Client", return_value=_FakeHttpxClient(lines)):
        success, full_text = _stream_ollama(
            [{"role": "user", "content": "hi"}], "sys", 1, bridge, cancel
        )
    assert success is True
    assert full_text == "ok"


def test_stream_ollama_aborts_on_cancel_event():
    bridge = make_bridge()
    cancel = threading.Event()
    cancel.set()  # cancel before we even start consuming lines
    lines = _ndjson(
        {"message": {"content": "should-not-be-emitted"}, "done": False},
        {"message": {"content": "or-this"}, "done": True},
    )
    with patch("src.llm.httpx.Client", return_value=_FakeHttpxClient(lines)):
        success, _ = _stream_ollama(
            [{"role": "user", "content": "hi"}], "sys", 7, bridge, cancel
        )
    assert success is True
    # Cancelled before any chunk was forwarded.
    chunks = [r for r in bridge.drain_responses() if r["action"] == "chat_chunk"]
    assert chunks == []


def test_stream_ollama_emits_chat_response_on_connection_error():
    bridge = make_bridge()
    cancel = threading.Event()

    class _Boom:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def stream(self, *args, **kwargs):
            raise httpx.ConnectError("nope")

    with patch("src.llm.httpx.Client", return_value=_Boom()):
        success, _ = _stream_ollama(
            [{"role": "user", "content": "hi"}], "sys", 9, bridge, cancel
        )
    assert success is False
    responses = bridge.drain_responses()
    assert any(
        r["action"] == "chat_response" and "Ollama offline" in r["text"]
        for r in responses
    )


# ---------- ping() tests ----------


def test_ping_ok_with_model_loaded():
    fake_payload = {"models": [{"name": "llama3.2:3b"}, {"name": "qwen:1b"}]}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return fake_payload

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url):
            return _Resp()

    with patch("src.llm.httpx.Client", return_value=_Client()), \
         patch("src.llm.OLLAMA_MODEL", "llama3.2:3b"):
        result = ping()
    assert result["ok"] is True
    assert result["model_loaded"] is True
    assert result["error"] is None


def test_ping_ok_but_model_missing():
    fake_payload = {"models": [{"name": "qwen:1b"}]}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return fake_payload

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url):
            return _Resp()

    with patch("src.llm.httpx.Client", return_value=_Client()), \
         patch("src.llm.OLLAMA_MODEL", "llama3.2:3b"):
        result = ping()
    assert result["ok"] is True
    assert result["model_loaded"] is False


def test_ping_handles_connection_error():
    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url):
            raise httpx.ConnectError("offline")

    with patch("src.llm.httpx.Client", return_value=_Client()):
        result = ping()
    assert result["ok"] is False
    assert result["model_loaded"] is False
    assert result["error"] is not None


# ---------- worker integration tests ----------


def _wait_for(bridge, predicate, timeout=2.0):
    """Drain responses until ``predicate(responses_so_far)`` is truthy."""
    deadline = time.time() + timeout
    collected: list[dict] = []
    while time.time() < deadline:
        collected.extend(bridge.drain_responses())
        if predicate(collected):
            return collected
        time.sleep(0.02)
    return collected


def _stub_stream(text: str):
    """Build a side_effect that emits ``text`` as one chunk via the bridge."""

    def _impl(messages, system_prompt, request_id, bridge, cancel_event):
        bridge.send_response(
            {"action": "chat_chunk", "request_id": request_id, "text": text}
        )
        return True, text

    return _impl


def test_llm_worker_emits_chunk_done_and_response(memory_db):
    bridge = make_bridge()
    with patch("src.llm._stream_ollama", side_effect=_stub_stream("Hola.")), \
         patch("src.llm._warmup_model"), \
         patch("src.llm._build_context", return_value=""):
        thread = start_llm_worker(bridge, "cliente1")
        bridge.send_request(
            {
                "action": "chat",
                "message": "Hola",
                "history": [],
                "open_tickets": [],
                "devices": [],
            }
        )
        collected = _wait_for(
            bridge, lambda r: any(x["action"] == "chat_done" for x in r)
        )
        bridge.send_request({"action": "shutdown"})
        thread.join(timeout=3)

    actions = [r["action"] for r in collected]
    assert "chat_chunk" in actions
    assert "chat_done" in actions
    # Legacy fallback emitted for non-streaming listeners.
    assert "chat_response" in actions
    # request_id stamped on every message.
    assert all("request_id" in r for r in collected)


def test_llm_worker_ignores_unknown_actions(memory_db):
    bridge = make_bridge()
    with patch("src.llm._stream_ollama", side_effect=_stub_stream("ok")), \
         patch("src.llm._warmup_model"), \
         patch("src.llm._build_context", return_value=""):
        thread = start_llm_worker(bridge, "cliente1")
        bridge.send_request({"action": "unknown_action"})
        time.sleep(0.2)
        responses = bridge.drain_responses()
        bridge.send_request({"action": "shutdown"})
        thread.join(timeout=3)

    assert responses == []


def test_llm_worker_shuts_down_cleanly(memory_db):
    bridge = make_bridge()
    with patch("src.llm._stream_ollama", side_effect=_stub_stream("ok")), \
         patch("src.llm._warmup_model"), \
         patch("src.llm._build_context", return_value=""):
        thread = start_llm_worker(bridge, "cliente1")
        bridge.send_request({"action": "shutdown"})
        thread.join(timeout=3)

    assert not thread.is_alive()


def test_llm_worker_sends_devices_to_prompt(memory_db):
    bridge = make_bridge()
    captured_args: dict = {}

    def mock_build(username, tickets, devices=None, services=None, closed_recent=None):
        captured_args["devices"] = devices
        captured_args["services"] = services
        captured_args["closed_recent"] = closed_recent
        return "system prompt"

    with patch("src.llm._build_system_prompt", side_effect=mock_build), \
         patch("src.llm._stream_ollama", side_effect=_stub_stream("ok")), \
         patch("src.llm._warmup_model"), \
         patch("src.llm._build_context", return_value=""):
        thread = start_llm_worker(bridge, "cliente1")
        devices = [
            {"id": "dev-001", "name": "Router", "type": "router", "status": "up"}
        ]
        bridge.send_request(
            {
                "action": "chat",
                "message": "Hola",
                "history": [],
                "open_tickets": [],
                "devices": devices,
            }
        )
        _wait_for(bridge, lambda r: any(x["action"] == "chat_done" for x in r))
        bridge.send_request({"action": "shutdown"})
        thread.join(timeout=3)

    assert captured_args.get("devices") == devices


def test_llm_worker_trims_history(memory_db):
    """History longer than HISTORY_MAX must be trimmed before streaming."""
    bridge = make_bridge()
    captured_messages: dict = {}

    def fake_stream(messages, system_prompt, request_id, bridge_, cancel_event):
        captured_messages["messages"] = messages
        bridge_.send_response(
            {"action": "chat_chunk", "request_id": request_id, "text": "x"}
        )
        return True, "x"

    long_history = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"}
        for i in range(HISTORY_MAX + 10)
    ]

    with patch("src.llm._stream_ollama", side_effect=fake_stream), \
         patch("src.llm._warmup_model"), \
         patch("src.llm._build_context", return_value=""):
        thread = start_llm_worker(bridge, "cliente1")
        bridge.send_request(
            {
                "action": "chat",
                "message": "pregunta final",
                "history": long_history,
                "open_tickets": [],
                "devices": [],
            }
        )
        _wait_for(bridge, lambda r: any(x["action"] == "chat_done" for x in r))
        bridge.send_request({"action": "shutdown"})
        thread.join(timeout=3)

    assert "messages" in captured_messages
    assert len(captured_messages["messages"]) <= HISTORY_MAX + 1


def test_llm_worker_assigns_monotonic_request_ids(memory_db):
    bridge = make_bridge()

    def fake_stream(messages, system_prompt, request_id, bridge_, cancel_event):
        bridge_.send_response(
            {"action": "chat_chunk", "request_id": request_id, "text": "x"}
        )
        return True, "x"

    with patch("src.llm._stream_ollama", side_effect=fake_stream), \
         patch("src.llm._warmup_model"), \
         patch("src.llm._build_context", return_value=""):
        thread = start_llm_worker(bridge, "cliente1")
        for _ in range(3):
            bridge.send_request(
                {
                    "action": "chat",
                    "message": "hola",
                    "history": [],
                    "open_tickets": [],
                    "devices": [],
                }
            )
        # Wait for three chat_done events.
        collected = _wait_for(
            bridge,
            lambda r: sum(1 for x in r if x["action"] == "chat_done") >= 3,
            timeout=3.0,
        )
        bridge.send_request({"action": "shutdown"})
        thread.join(timeout=3)

    done_ids = [r["request_id"] for r in collected if r["action"] == "chat_done"]
    assert len(done_ids) == 3
    # Strictly increasing.
    assert done_ids == sorted(done_ids)
    assert len(set(done_ids)) == 3


def test_llm_worker_cancels_previous_stream_when_new_request_arrives(memory_db):
    """A second request must trigger cancellation of the first stream."""
    bridge = make_bridge()
    started = threading.Event()
    cancel_observed: dict = {"cancelled": False}

    def slow_stream(messages, system_prompt, request_id, bridge_, cancel_event):
        started.set()
        # Wait up to 2s for the cancel signal from a newer request.
        for _ in range(200):
            if cancel_event.is_set():
                cancel_observed["cancelled"] = True
                return True, ""
            time.sleep(0.01)
        return True, "late"

    def fast_stream(messages, system_prompt, request_id, bridge_, cancel_event):
        bridge_.send_response(
            {"action": "chat_chunk", "request_id": request_id, "text": "fast"}
        )
        return True, "fast"

    stream_impls = [slow_stream, fast_stream]

    def dispatch(messages, system_prompt, request_id, bridge_, cancel_event):
        impl = stream_impls.pop(0) if stream_impls else fast_stream
        return impl(messages, system_prompt, request_id, bridge_, cancel_event)

    with patch("src.llm._stream_ollama", side_effect=dispatch), \
         patch("src.llm._warmup_model"), \
         patch("src.llm._build_context", return_value=""):
        thread = start_llm_worker(bridge, "cliente1")
        bridge.send_request(
            {
                "action": "chat",
                "message": "slow one",
                "history": [],
                "open_tickets": [],
                "devices": [],
            }
        )
        # Wait until the slow stream is actually running.
        assert started.wait(timeout=2.0)
        bridge.send_request(
            {
                "action": "chat",
                "message": "newer one",
                "history": [],
                "open_tickets": [],
                "devices": [],
            }
        )
        _wait_for(
            bridge,
            lambda r: any(
                x["action"] == "chat_done" and x.get("full_text") == "fast"
                for x in r
            ),
            timeout=3.0,
        )
        bridge.send_request({"action": "shutdown"})
        thread.join(timeout=3)

    assert cancel_observed["cancelled"] is True
