# TelcoOps-Mini — CLAUDE.md

> Documento mantenido exclusivamente por el subagente `architect`.

## Visión

Sistema mínimo y funcional de monitoreo de telecomunicaciones con gestión
automática de tickets y chatbot local (Ollama). Prioridad: simplicidad.
Cada pieza debe justificar su existencia.

## Alcance

- Monitoreo de dispositivos de red simulados (routers, switches, enlaces).
- Creación automática de tickets cuando un dispositivo cae.
- Asignación de tickets al técnico con menos carga activa.
- Interfaz multiventana para técnicos, clientes y administrador.
- Chatbot local (qwen2.5:0.5b via Ollama) exclusivo para clientes — modelo unificado en `llm.py`, `docker-compose.yml` y `.env.example`.
- Backup diario del almacén ZODB + backup manual desde admin.

## NO-Alcance

- No es un sistema de producción real; los dispositivos son simulados.
- No hay red real ni SNMP; los health-checks son HTTP/ICMP simulados.
- No hay autenticación de 2 factores.
- No hay múltiples instancias distribuidas (ZODB FileStorage = un proceso).
- No hay integración con sistemas externos de ticketing (JIRA, ServiceNow).

## Stack técnico aprobado

| Componente | Tecnología | Justificación |
|---|---|---|
| Lenguaje | Python 3.12 | Base del proyecto |
| LLM local | Ollama + qwen2.5:0.5b | Chatbot del cliente (único modelo aprobado) |
| BD | ZODB FileStorage | Persistencia de objetos Python |
| GUI | FreeSimpleGUI >=5.1 | Multiventana en un proceso (fork libre de PySimpleGUI 5) |
| Contenedores | Docker + docker-compose | Aislar Ollama y app |
| Concurrencia | asyncio + threading | Ver tabla de concurrencia |
| Auth | bcrypt + sesiones RAM | Login con roles |
| Backups | APScheduler + tar.gz | Snapshot diario |
| Tests | pytest + pytest-asyncio | Validación automatizada |
| Formato | black + ruff | Consistencia de código |

## Modelo de concurrencia

| Subsistema | Mecanismo | Razón |
|---|---|---|
| Health-check de red | asyncio | I/O-bound, decenas en paralelo |
| Backup programado | APScheduler (thread) | Tarea de fondo no bloqueante |
| Llamadas a Ollama | threading | Latencia alta, no debe congelar GUI |
| Streaming LLM | threading + `threading.Event` (cancel) | Cancelar stream en curso cuando llega un request más nuevo |
| GUI FreeSimpleGUI | hilo principal | No es thread-safe en otros hilos |
| Comunicación GUI↔backend | queue.Queue | Cruzar threads sin races |
| Escritura a ZODB | transaction + retry | Resolver ConflictError |

## Convenciones de código

- **Formato**: black (line-length 88) + ruff (linting).
- **Type hints**: obligatorios en todas las funciones públicas.
- **Docstrings**: estilo Google.
- **Idioma del código**: inglés (variables, funciones, comentarios).
- **Idioma de commits**: español.
- **Imports**: stdlib → third-party → local, separados por línea en blanco.

## Comandos de desarrollo

```bash
# Levantar el sistema completo
docker compose up

# Descargar el modelo LLM (solo la primera vez)
docker compose run app pull-model

# Correr tests
pytest

# Correr la app directamente (desarrollo local)
python -m src.main
```

## Configuración por entorno

Variables de entorno reconocidas (ver `.env.example` para valores por defecto):

| Variable | Default | Propósito |
|---|---|---|
| `OLLAMA_HOST` | `http://localhost:11434` | Endpoint del servidor Ollama |
| `OLLAMA_MODEL` | `qwen2.5:0.5b` | Modelo a usar (regla dura #6) |
| `LLM_HISTORY_MAX` | `6` | Turnos de historial enviados al modelo |
| `LLM_STREAM_TIMEOUT` | `120` | Timeout (s) del request de streaming |
| `LLM_WARMUP_TIMEOUT` | `60` | Timeout (s) del warm-up inicial |
| `LLM_PING_TIMEOUT` | `3` | Timeout (s) del health-check `/api/tags` |
| `INVENTORY_PATH` | `inventory.yaml` | Ruta al inventario de dispositivos |

## Reglas duras (no negociables)

1. **Ollama SOLO** se invoca desde `llm.py` ← `client_window.py`. Ningún otro módulo llama a Ollama.
2. **Ninguna capa salta `db.py`** para tocar ZODB directamente. Toda operación de BD pasa por `db.py`.
3. **El hilo principal de la GUI no hace I/O bloqueante**. Toda operación lenta va a un worker thread y devuelve resultado por `queue.Queue`.
4. **Cada módulo terminado** debe pasar por `qa` (tests) y dejar entrada en `memory.md` (doc-writer).
5. **Ningún subagente agrega dependencias** sin aprobación explícita del `architect` registrada en `memory.md`.
6. **El modelo LLM es `qwen2.5:0.5b`**. Cualquier cambio de modelo debe actualizarse en `llm.py` (OLLAMA_MODEL default), `docker-compose.yml` (OLLAMA_MODEL env + pull script) y `.env.example` simultáneamente. No se permite divergencia entre archivos.
7. **`with_retry` en `db.py` abre la conexión ZODB dentro de cada intento del loop**, no antes. La función `fn` recibe la conexión como argumento y no debe abrir la propia.
8. **Carga de balanceo de tickets** se calcula contando tickets abiertos en `root["tickets"]`, nunca desde el contador `active_tickets` del objeto `User` (puede estar stale). El campo `User.active_tickets` está eliminado del modelo.
9. **Contrato de streaming GUI↔LLM**: toda respuesta del chatbot llega como secuencia de `chat_chunk` (con `request_id` monótono) seguida de un `chat_done`, o un único `chat_response` para errores y casos sin streaming. La GUI debe **ignorar** chunks/responses cuyo `request_id` sea inferior al actual, dado que un request nuevo cancela el anterior automáticamente en el worker.

## Setup obligatorio de FreeSimpleGUI

El proyecto usa **FreeSimpleGUI** (fork libre de PySimpleGUI 5, paquete `FreeSimpleGUI>=5.1`).
No requiere licencia ni registro; se instala con `pip install FreeSimpleGUI`.
`PYSIMPLEGUI_LICENSE_KEY` ya no se usa y no debe definirse.

> Nota: el import en el código es `import FreeSimpleGUI as sg`, NO `import PySimpleGUI`.
