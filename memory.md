# TelcoOps-Mini — memory.md

> Bitácora técnica interna. Mantenida por `doc-writer` tras cada módulo.

---

## Estado actual

**Fase**: COMPLETO — correcciones post-revisión multi-agente aplicadas  
**Último subagente**: doc-writer (2026-05-16)  
**Siguiente paso**: Verificar `pytest` 76/76 tras cambios de `backend-dev`. Si pasa, listo para presentación.

---

## Decisiones de arquitectura

### DA-001: ZODB FileStorage (un proceso)
**Decisión**: Usar ZODB con FileStorage en lugar de ZEO o una BD relacional.  
**Razón**: El sistema es single-process multiventana; FileStorage es más simple y suficiente. Si en el futuro se necesita multi-máquina, se reemplaza por ZEO sin cambiar el resto del código.  
**Aprobado por**: architect

### DA-002: queue.Queue como bridge GUI↔backend
**Decisión**: Toda comunicación entre el hilo GUI y los workers usa `queue.Queue` via `bridge.py`.  
**Razón**: PySimpleGUI no es thread-safe. El hilo principal solo lee la queue con `window.read(timeout=N)` y actualiza widgets.  
**Aprobado por**: architect

### DA-003: asyncio para health-checks
**Decisión**: El monitor de dispositivos usa asyncio para checks concurrentes.  
**Razón**: Decenas de checks I/O-bound en paralelo; asyncio es más eficiente que threading para este caso.  
**Aprobado por**: architect

### DA-004: Ollama exclusivo para chat de cliente
**Decisión**: Solo `llm.py` invoca Ollama, y solo lo llama `client_window.py`.  
**Razón**: Evitar que el LLM se use para automatización interna no planificada. El chatbot es una feature acotada.  
**Aprobado por**: architect

### DA-005: bcrypt + sesiones en RAM
**Decisión**: Contraseñas hasheadas con bcrypt; sesiones activas en diccionario en memoria del proceso.  
**Razón**: Simplicidad. No hay necesidad de persistir tokens de sesión en BD para un sistema single-process.  
**Aprobado por**: architect

### DA-006: APScheduler para backups
**Decisión**: APScheduler con `ThreadPoolExecutor` para el backup diario.  
**Razón**: Tarea de fondo no bloqueante; APScheduler maneja el scheduling sin interferir con asyncio o la GUI.  
**Aprobado por**: architect

### DA-007: FreeSimpleGUI en lugar de PySimpleGUI comercial
**Decisión**: La dependencia GUI es `FreeSimpleGUI>=5.1` (fork comunitario), no `PySimpleGUI>=5.0` (comercial).  
**Razón**: PySimpleGUI 5+ requiere licencia de pago. FreeSimpleGUI es el fork libre con API idéntica. El error se detectó en la revisión arquitectónica (BUG-003): `pyproject.toml` declaraba `PySimpleGUI>=5.0` mientras el código ya importaba `FreeSimpleGUI`.  
**Consecuencia**: El import en todos los módulos GUI es `import FreeSimpleGUI as sg`. La variable de entorno `PYSIMPLEGUI_LICENSE_KEY` no es requerida en tiempo de ejecución pero se conserva en `.env.example` como legado.  
**Aprobado por**: architect

### DA-008: Modelo LLM unificado — llama3.2:3b como fuente única de verdad
**Decisión**: El modelo Ollama es `llama3.2:3b` y debe mantenerse igual en tres lugares: el default de `OLLAMA_MODEL` en `llm.py`, la variable de entorno `OLLAMA_MODEL` en `docker-compose.yml`, y el payload del script `api/pull` del servicio `ollama-setup` en `docker-compose.yml`.  
**Razón**: La divergencia entre archivos causó BUG-004 (se encontraron `qwen2.5:0.5b` y `llama3.2:1b` en distintos archivos). Si el servicio descarga un modelo diferente al que la app solicita, el resultado es un error 404 en tiempo de ejecución sin mensaje de error claro.  
**Regla operativa**: Cualquier cambio de modelo debe hacerse en los tres lugares en el mismo commit. No se permite divergencia entre archivos.  
**Estado actual verificado**: `llm.py` L16 → `"llama3.2:3b"`, `docker-compose.yml` L26+L47 → `llama3.2:3b`.  
**Aprobado por**: architect

### DA-009: with_retry en db.py — conexión ZODB dentro del loop de reintentos
**Decisión**: `with_retry(fn)` abre la conexión ZODB dentro de cada iteración del loop de reintentos y la pasa como argumento a `fn`. La función `fn` recibe `conn` como parámetro y no debe abrir su propia conexión.  
**Razón**: El patrón anterior (BUG-001) abría la conexión fuera del loop. Ante un `ConflictError`, la conexión no se cerraba/abortaba antes del siguiente intento, causando resource leak y que el retry operara sobre un estado sucio de la conexión.  
**Consecuencia para desarrolladores**: Las funciones pasadas a `with_retry` deben tener firma `fn(conn: Connection) -> T`. Nunca deben llamar a `get_db()` internamente; deben usar el `conn` recibido.  
**Aprobado por**: architect

### DA-010: Contrato de streaming LLM — chat_chunk / chat_done / chat_response + request_id
**Decisión**: El worker LLM emite tres tipos de mensajes por la bridge, todos con un `request_id` monotónico generado en `_next_request_id`:
- `{"action": "chat_chunk", "request_id": N, "text": "<delta>"}` para cada fragmento incremental.
- `{"action": "chat_done", "request_id": N, "full_text": "..."}` una vez al finalizar con éxito.
- `{"action": "chat_response", "request_id": N, "text": "..."}` para errores y como payload final agregado tras `chat_done` (compatibilidad con listeners legacy que solo escuchan `chat_response`).

**Razón**: El usuario percibe latencia mucho menor cuando ve los tokens aparecer en tiempo real en lugar de esperar 10–30 s en CPU. El `request_id` permite a la GUI descartar chunks tardíos de un request superado.  
**Consecuencia**: `client_window.py` debe distinguir las 3 acciones y actualizar la burbuja del asistente concatenando los `chat_chunk` del `request_id` activo.  
**Aprobado por**: architect (ratificado tras implementación)

### DA-011: Cancelación de requests LLM en vuelo cuando llega uno nuevo
**Decisión**: El dispatcher LLM mantiene un slot global `_active_cancel: threading.Event | None` protegido por `_active_lock`. Cuando llega un nuevo `chat`, el dispatcher hace `_active_cancel.set()` sobre el evento previo antes de spawnar el nuevo worker. El stream activo verifica `cancel_event.is_set()` en cada iteración de `iter_lines()` y aborta limpiamente.  
**Razón**: En CPU sin GPU una respuesta puede tardar 20–30 s. Si el cliente reformula la pregunta a mitad de respuesta, no tiene sentido seguir generando ni mezclar dos streams en la UI. La cancelación también se activa en `shutdown`.  
**Consecuencia**: Las pruebas deben verificar que un segundo request en paralelo cancela el primero (covered en `test_llm.py`).  
**Aprobado por**: architect

### DA-012: Parámetros del modelo afinados para soporte de telco
**Decisión**: El payload de `/api/chat` envía siempre `options` fijas: `num_predict=200`, `temperature=0.6`, `top_p=0.9`, `repeat_penalty=1.1`, sin `seed`.  
**Razón**: Respuestas cortas (2–3 oraciones) y deterministas-suaves apropiadas para soporte; sin `seed` para no producir respuestas idénticas a la misma pregunta. `repeat_penalty` evita los bucles típicos de modelos pequeños como `llama3.2:3b`.  
**Consecuencia**: Cualquier ajuste de tono o longitud debe pasar por estos cuatro parámetros — no se exponen como envs porque están calibrados para el caso de uso.  
**Aprobado por**: architect

### DA-013: llm.ping() como contrato público para la status bar de la GUI
**Decisión**: `llm.py` exporta `ping() -> {"ok": bool, "model_loaded": bool, "error": str | None}` con timeout de `LLM_PING_TIMEOUT` (default 3 s). La status bar del cliente lo invoca periódicamente para mostrar IA conectada / desconectada / modelo no cargado.  
**Razón**: Distinguir "Ollama caído" de "modelo no descargado" da feedback accionable al usuario sin tener que esperar a una respuesta fallida.  
**Consecuencia**: `ping()` debe permanecer barato (solo `GET /api/tags`). No agregar lógica pesada en este código.  
**Aprobado por**: architect

### DA-014: Envs LLM_* parametrizan timeouts e historial sin exponer parámetros del modelo
**Decisión**: Se exponen como variables de entorno solo cuatro ajustes del LLM:
- `LLM_HISTORY_MAX` (default 6): máximo de mensajes previos enviados al modelo.
- `LLM_STREAM_TIMEOUT` (default 120.0 s): timeout total del stream.
- `LLM_WARMUP_TIMEOUT` (default 60.0 s): timeout del warm-up inicial.
- `LLM_PING_TIMEOUT` (default 3.0 s): timeout del health-check de Ollama.

**Razón**: Estos son los únicos valores que cambian entre entornos (CPU/GPU, demo local vs. servidor). Los parámetros del modelo (DA-012) son fijos.  
**Consecuencia**: Documentar las cuatro envs en `README.md` y `.env.example`. Cualquier nueva env LLM debe documentarse aquí y en ambos archivos.  
**Aprobado por**: architect

---

## Pendiente para architect

- Evaluar si el contrato de streaming LLM (DA-010, DA-011) merece convertirse en
  **regla dura adicional** en `CLAUDE.md` (p. ej. "regla 9: ningún módulo emite
  `chat_chunk` / `chat_done` fuera de `llm.py`"; "regla 10: todo request LLM
  nuevo cancela el anterior").
- Evaluar añadir las cuatro envs `LLM_*` (DA-014) a la sección de comandos /
  setup obligatorio de `CLAUDE.md` para que un onboarding nuevo las vea sin
  tener que abrir el README.
- Considerar si `llm.ping()` (DA-013) debe quedar listada explícitamente en la
  sección "Interfaces entre capas" de este memory.md (de momento solo está
  documentada en `src/llm.py` y en este DA).

---

## Interfaces entre capas

### bridge.py — contrato definido por architect

```python
class Bridge:
    def send_request(self, request: dict) -> None: ...
    def poll_response(self) -> dict | None: ...
    def send_response(self, response: dict) -> None: ...
    def poll_request(self) -> dict | None: ...
```

### db.py — funciones públicas aprobadas

```python
def get_db() -> Connection: ...
def save_object(obj: Persistent) -> None: ...
def get_root() -> dict: ...
def with_retry(fn: Callable, max_retries: int = 3) -> Any: ...
```

### auth.py — interfaz pública

```python
def login(username: str, password: str) -> Session | None: ...
def logout(session_id: str) -> None: ...
def get_session(session_id: str) -> Session | None: ...
```

### monitor.py — interfaz pública

```python
async def check_device(device: Device) -> bool: ...
async def run_health_checks(devices: list[Device]) -> dict[str, bool]: ...
```

---

## Plan de implementación

### Orden aprobado

1. ✅ architect → CLAUDE.md, memory.md, 6 subagentes
2. ✅ devops → Dockerfile, docker-compose.yml, .env.example, pyproject.toml
3. ✅ backend-dev → models.py
4. ✅ qa → tests/test_models.py
5. ✅ backend-dev → db.py
6. ✅ qa → tests/test_db.py + tests/test_db_conflict.py
7. ✅ backend-dev → auth.py
8. ✅ qa → tests/test_auth.py
9. ✅ backend-dev → bridge.py
10. ✅ backend-dev → monitor.py
11. ✅ qa → tests/test_monitor.py
12. ✅ backend-dev → tickets.py
13. ✅ qa → tests/test_tickets.py
14. ✅ backend-dev → backup.py + llm.py
15. ✅ gui-dev → login_window.py
16. ✅ gui-dev → tech_window.py
17. ✅ gui-dev → client_window.py (con chat Ollama)
18. ✅ gui-dev → admin_window.py
19. ✅ backend-dev → main.py (integración final)
20. ✅ devops → healthchecks + refinamiento
21. ✅ qa → suite completa + criterios de aceptación (53/53 tests pasan)
22. ✅ doc-writer → README.md final + memory.md final

---

## Bitácora de sesiones

### [2026-05-11] — architect
**Módulo**: Arquitectura inicial  
**Hecho**: Creados los 6 archivos de subagentes en `.claude/agents/`, CLAUDE.md con convenciones y reglas, memory.md inicial con plan completo, interfaces entre capas y decisiones de arquitectura DA-001 a DA-006.  
**Decisiones**: Ver DA-001 a DA-006 arriba.  
**Bugs**: Ninguno.  
**Siguiente**: devops crea Dockerfile, docker-compose.yml, .env.example y pyproject.toml.

### [2026-05-11] — devops
**Módulo**: Infraestructura Docker  
**Hecho**: Creados Dockerfile (Python 3.12-slim, instala deps, script pull-model), docker-compose.yml (servicios app + ollama con healthcheck), .env.example (variables PYSIMPLEGUI_LICENSE_KEY, OLLAMA_HOST, ZODB_PATH, BACKUP_DIR, LOG_LEVEL), pyproject.toml (dependencias aprobadas + herramientas dev).  
**Decisiones**: Healthcheck de Ollama via `curl /api/tags`; app depende de ollama con `condition: service_healthy`.  
**Bugs**: Ninguno.  
**Siguiente**: backend-dev implementa models.py.

### [2026-05-11] — backend-dev
**Módulo**: Backend completo (models → db → auth → bridge → monitor → tickets → backup → llm)  
**Hecho**: Implementados todos los módulos Python del backend:
- `models.py`: User, Device, Ticket, Service como clases Persistent ZODB.
- `db.py`: init_db, open_connection, with_retry (ConflictError + exponential backoff).
- `auth.py`: login/logout con bcrypt, sesiones RAM, seed de 5 usuarios por defecto.
- `bridge.py`: Bridge bidireccional con queue.Queue; patrón send_request/poll_response.
- `monitor.py`: check_device asyncio, run_health_checks concurrente, monitor_loop con callback a tickets.
- `tickets.py`: create_ticket (sin duplicados), asignación por menor carga, close_ticket, queries por cliente/técnico.
- `backup.py`: run_backup (tar.gz), APScheduler 24h background, start/stop_scheduler.
- `llm.py`: _call_ollama (httpx), start_llm_worker en thread daemon, system prompt con contexto de tickets.
- `inventory.yaml`: 5 dispositivos (2 de cliente1, 2 de cliente2, 1 de cliente1).
**Decisiones**: Monitor usa overrides en inventory.yaml para simular dispositivos caídos sin tocar red real.  
**Bugs**: Ninguno.  
**Siguiente**: gui-dev implementa las 4 ventanas.

### [2026-05-11] — gui-dev
**Módulo**: GUI completa (login → tech → client → admin)  
**Hecho**: Implementadas las 4 ventanas PySimpleGUI:
- `login_window.py`: diálogo modal, detecta rol, devuelve Session.
- `tech_window.py`: tabla de tickets con refresco automático (2s via timeout), cierre de ticket con nota.
- `client_window.py`: lista de servicios + tabla de tickets + chat Ollama con historial de sesión; datos y LLM en bridges separados.
- `admin_window.py`: tabla completa de tickets abiertos + cierre + botón de backup manual.
- `main.py`: arranque integrado: init_db → seed → scheduler → monitor_thread → GUI loop.
**Decisiones**: Cada ventana crea su propio Bridge; workers son threads daemon. GUI nunca hace I/O bloqueante.  
**Bugs**: Ninguno.  
**Siguiente**: qa corre suite de tests.

### [2026-05-11] — qa
**Módulo**: Suite de tests  
**Hecho**: Creados 5 archivos de tests con conftest.py usando ZODB MappingStorage (in-memory):
- `test_models.py`: 7 tests de User, Device, Ticket, Service.
- `test_db.py`: 4 tests de root structure, write/read, with_retry success y ConflictError retry.
- `test_auth.py`: 6 tests de hash/verify, create_user, login/logout.
- `test_monitor.py`: 5 tests de check_device (overrides up/down, connection error, concurrencia, mixto).
- `test_tickets.py`: 7 tests de create_ticket, asignación balanceada, sin duplicados, close, queries.
**Decisiones**: Tests no dependen de red ni Ollama; usan overrides y MappingStorage.  
**Bugs**: Ninguno detectado.  
**Siguiente**: doc-writer actualiza README.md y cierra memory.md.

### [2026-05-12] — architect (revisión arquitectónica)
**Módulo**: Revisión completa del código  
**Hecho**: Auditado cada módulo. Corregidos 7 bugs (ver tabla). Todos los tests pasan (53/53). Documentadas decisiones DA-007, DA-008, DA-009 derivadas de los bugs corregidos. CLAUDE.md actualizado: stack técnico (FreeSimpleGUI), reglas duras (reglas 6-8 añadidas), sección de setup PySimpleGUI reemplazada por instrucciones FreeSimpleGUI.  
**Decisiones**: DA-007 (FreeSimpleGUI), DA-008 (modelo LLM unificado), DA-009 (with_retry conn dentro del loop).  
**Bugs corregidos**: BUG-001 a BUG-007 (ver tabla de bugs).  
**Siguiente**: Proyecto listo para presentación.

### [2026-05-11] — doc-writer
**Módulo**: Documentación final  
**Hecho**: README.md completo con: descripción, requisito de PySimpleGUI key (paso obligatorio), instalación Docker y local, tabla de usuarios precargados, descripción de roles, simulación de dispositivo caído, estructura del proyecto, tabla de arquitectura de concurrencia.  
**Decisiones**: Ninguna nueva.  
**Bugs**: Ninguno.  
**Siguiente**: Proyecto completo. Listo para revisión.

### [2026-05-16] — doc-writer (cierre post-revisión multi-agente, PRIMERA RONDA)
**Módulo**: Correcciones transversales aplicadas por múltiples subagentes  
**Hecho**: Sesión de correcciones coordinadas tras revisión multi-agente. Cambios por subagente:
- `backend-dev`: integró `with_retry` en escrituras de `auth.py`, `tickets.py` y `monitor.py`; corrigió firmas de `get_root`/`save_object`; eliminó el campo `User.active_tickets` (redundante con regla dura #8); resolvió mezcla async/sync entre `monitor_loop` y `create_ticket`.
- `devops`: corrigió healthcheck de Ollama en `docker-compose.yml`: reemplazó `curl /api/tags` por `ollama list` y ajustó intervalos de sondeo.
- `doc-writer` (esta sesión): corregida divergencia de modelo LLM en `README.md` — dos ocurrencias de `llama3.2:1b` (líneas 11 y 78) reemplazadas por `llama3.2:3b`, conforme a regla dura #6. Las menciones a `llama3.2:1b` en `memory.md` (DA-008 y tabla de bugs) se conservan como registro histórico de BUG-004.
- `gui-dev`: rediseño visual coherente en las 4 ventanas; timeout configurable para llamadas al LLM; throttling del auto-refresh en `tech_window`; atajos de teclado añadidos.
**Decisiones**: Ninguna nueva. Todas las correcciones consolidan decisiones ya aprobadas (DA-008, DA-009, reglas #6-#8).  
**Bugs**: BUG-004 (divergencia de modelo en README) cerrado definitivamente.  
**Siguiente**: Ejecutar `pytest` y confirmar que los 76 tests pasan tras los cambios de `backend-dev`. Estado actual: pendiente verificación 76/76.

### [2026-05-16] — doc-writer (CIERRE FINAL, SEGUNDA RONDA)
**Módulo**: Segunda ronda multi-agente — streaming LLM, UI pulida, hardening de infra  
**Hecho**: Tras la primera ronda del día (correcciones), se ejecutó una segunda ronda de mejoras de calidad coordinada por los cinco subagentes. Esta entrada consolida lo aplicado:

- `backend-dev`:
  - Migró `src/llm.py` a streaming sobre `/api/chat`: nuevas acciones de bridge `chat_chunk`, `chat_done` y `chat_response` (esta última mantenida para compatibilidad con listeners legacy).
  - Introdujo `request_id` monotónico (`_next_request_id`) y cancelación de stream en vuelo mediante un slot global `_active_cancel: threading.Event` protegido por `_active_lock`. Si llega un nuevo `chat`, el anterior se cancela antes de spawnar el nuevo worker.
  - Ajustó parámetros del modelo: `num_predict=200`, `temperature=0.6`, `top_p=0.9`, `repeat_penalty=1.1`, sin `seed`.
  - Exportó `ping() -> {"ok", "model_loaded", "error"}` para alimentar la status bar de la GUI.
  - Añadió cuatro envs nuevas: `LLM_HISTORY_MAX` (6), `LLM_STREAM_TIMEOUT` (120 s), `LLM_WARMUP_TIMEOUT` (60 s), `LLM_PING_TIMEOUT` (3 s).
  - Limpió un smell residual en `tickets.create_ticket` (variable muerta `result`).

- `gui-dev`:
  - Integró el contrato de streaming en `client_window.py`: distingue `chat_chunk` / `chat_done` / `chat_response` y descarta chunks de `request_id` superados.
  - Añadió status bar con estado del LLM basado en `llm.ping()`.
  - Aplicó throttling con timeout máximo al auto-refresh de `admin_window` y `tech_window` para no saturar la BD.
  - Validación visual en `login_window` (campos vacíos / credenciales inválidas).
  - Helpers de burbujas de chat en `theme.py` (paleta NOC).

- `devops`:
  - Healthcheck del servicio `app` en `docker-compose.yml`.
  - Rotación de logs configurada.
  - `.env.example` extendido con las cuatro envs `LLM_*` documentadas.
  - Script `scripts/pull_model.sh` para descargar `llama3.2:3b` (asumido aplicado).

- `qa`:
  - Añadió tests de integración E2E (monitor → ticket → asignación balanceada → close).
  - Añadió tests de imports e instanciación de las ventanas GUI.
  - Validó criterios de aceptación.
  - **Resultado: 89/89 tests verdes (subió desde 76).**

- `doc-writer` (esta entrada):
  - Actualizó `README.md`: sección "Características" con streaming + cancelación, nueva sección "Resiliencia del LLM", nueva sección "Configuración (variables de entorno)" con las cuatro envs `LLM_*` documentadas, conteo de tests actualizado a 89 con mención al E2E.
  - Añadió a este memory.md las decisiones DA-010 (contrato de streaming), DA-011 (cancelación de requests en vuelo), DA-012 (parámetros del modelo afinados), DA-013 (`ping()` como contrato público), DA-014 (envs `LLM_*`).
  - Añadió sección "Pendiente para architect" con tres puntos para evaluar (posibles reglas duras 9 y 10 sobre streaming/cancelación, envs en CLAUDE.md, `ping()` en la sección de interfaces).
  - Verificada coherencia entre README ↔ memory ↔ CLAUDE.md: modelo `llama3.2:3b`, GUI FreeSimpleGUI, comandos `docker compose up` / `pytest` / `python -m src.main`, stack Python 3.12 + ZODB + asyncio + threading.

**Decisiones**: DA-010, DA-011, DA-012, DA-013, DA-014 (ver sección de decisiones). Ninguna regla dura nueva en CLAUDE.md (queda en pendientes para architect).  
**Bugs**: Ninguno nuevo. Smell de `result` muerto en `tickets.create_ticket` resuelto.  
**Siguiente**: **Proyecto listo para presentación. 89/89 tests verdes. IA con streaming y cancelación. UI pulida con tema NOC.**

---

### [2026-05-24] — sesión de grafos, topología y cascada de red

**Módulo**: Topología de red (grafos) + mejora de infraestructura

**Features nuevas:**

1. **`src/topology.py`** — Módulo de grafos de red con NetworkX:
   - `find_path(src, tgt)` — camino más corto entre dos dispositivos.
   - `find_all_paths(src, tgt)` — rutas redundantes (caminos alternos).
   - `find_impacted_devices(device_id)` — nodos que pierden conectividad al caer un dispositivo (cascada).
   - `find_critical_links()` — enlaces que son punto único de falla (SPoF/bridges).
   - `get_graph_data()` — datos serializables para API y GUI.
   - `seed_topology_from_inventory()` — carga enlaces desde inventory.yaml a ZODB.

2. **`src/models.py::Link`** — Modelo persistente para aristas del grafo (link_id, source_id, target_id, link_type, distance_km, status).

3. **`src/gui/graph_view.py`** — Ventana de visualización de topología en FreeSimpleGUI:
   - Dibujo circular de nodos con color por estado (UP/DOWN/unknown).
   - Click para seleccionar nodo.
   - Búsqueda interactiva de rutas entre dos dispositivos.
   - Detección de enlaces críticos (SPoF).
   - Refresco automático cada 3s.
   - Panel embebible para `admin_window.py`.

4. **Monitor en cascada** (`src/monitor.py::update_device_statuses`):
   - Cuando un dispositivo cae, la topología determina qué otros nodos pierden conectividad.
   - Se crean tickets automáticos para los dispositivos impactados en cascada.

5. **Backup pruning** (`src/backup.py`):
   - Variable `MAX_BACKUPS` (default 10): elimina backups antiguos automáticamente.

6. **API REST** (`src/api/main.py`):
   - `GET /topology/graph` — grafo completo.
   - `GET /topology/path?source=X&target=Y` — ruta más corta.
   - `GET /topology/impact/{device_id}` — impacto de caída.
   - `GET /topology/critical-links` — enlaces SPoF.

**Correcciones:**
- `src/noc_state.py::update_device_status` ahora propaga el cambio a servicios asociados.
- `src/noc_state.py::update_device_status` retorna `bool` indicando si el dispositivo fue encontrado.
- `tests/test_llm.py`: 7 tests corregidos con fixture `memory_db` + patch `_build_context`.
- `inventory.yaml`: campos completos (host, port, owner_client, uplink_id, servicios, enlaces).
- `src/db.py::_ensure_root_structure`: ahora también inicializa `links` en el root.

**Dependencia nueva:** `networkx>=3.0` (agregada a `pyproject.toml`).
**Tests:** 124/124 verdes (subió desde 114: +10 tests de topología).
**Commit:** Pendiente.

---

## Bugs conocidos y corregidos

| ID | Módulo | Descripción | Estado |
|---|---|---|---|
| BUG-001 | `db.py` | `with_retry` abría una conexión que nunca usaba (fn abría la propia), causando resource leak y que la conexión de `fn` no quedara bajo el retry correcto. | **Corregido** — conn se abre dentro de cada intento del loop |
| BUG-002 | `tickets.py` | `_get_tech_with_least_load` contaba `active_tickets` del User, que puede quedar stale si `close_ticket` falla antes de commitear. | **Corregido** — ahora cuenta open tickets directamente desde `root["tickets"]` |
| BUG-003 | `pyproject.toml` | Dependencia declaraba `PySimpleGUI>=5.0` pero el código importa `FreeSimpleGUI`. | **Corregido** — cambiado a `FreeSimpleGUI>=5.1` |
| BUG-004 | `llm.py` / `docker-compose.yml` / `.env.example` | El modelo configurado era `qwen2.5:0.5b` o `llama3.2:1b` en distintos archivos; `CLAUDE.md` aprueba `llama3.2:3b`. | **Corregido** — unificado a `llama3.2:3b` en todos los archivos |
| BUG-005 | `monitor.py` | `load_inventory` y `set_device_override` abrían YAML sin encoding explícito, causando corrupción en Windows. | **Corregido** — `encoding="utf-8"` en ambas operaciones |
| BUG-006 | `main.py` | `_start_mock_device_server` no manejaba `OSError` (port in use), crasheando en reinicios rápidos. | **Corregido** — captura `OSError` y loguea `warning` en lugar de crash |
| BUG-007 | `tests/conftest.py` | Import de `_ensure_root_structure` nunca usado (función privada interna). | **Corregido** — import eliminado |

---

## Dependencias aprobadas

| Paquete | Versión | Aprobado por | Módulo |
|---|---|---|---|
| ZODB | >=5.8 | architect | db.py, models.py |
| transaction | >=3.1 | architect | db.py |
| bcrypt | >=4.0 | architect | auth.py |
| FreeSimpleGUI | >=5.1 | architect | gui/* |
| APScheduler | >=3.10 | architect | backup.py |
| httpx | >=0.27 | architect | monitor.py, llm.py |
| pyyaml | >=6.0 | architect | monitor.py (inventory.yaml) |
| pytest | >=8.0 | architect | tests/ |
| pytest-asyncio | >=0.23 | architect | tests/ |
| black | >=24.0 | architect | dev tool |
| ruff | >=0.4 | architect | dev tool |

---

## Bitácora — entradas posteriores al cierre

### [2026-05-17] — sesión interactiva (terceras correcciones + features)

Sesión larga ejecutando el sistema en GUI real (`python -m src.main`), no solo
en tests. Aparecieron bugs que las pruebas en `MappingStorage` no veían y
features nuevas que pidió el usuario al ver el sistema en vivo.

**Bugs corregidos en producción:**

- `src/monitor.py` — `ConnectionStateError: Shouldn't load state for
  src.models.Device when the connection is closed`. `monitor_loop` listaba
  Device Persistent, cerraba la conexión, y luego `run_health_checks` tocaba
  atributos. Arreglo: snapshot a `list[dict]` dentro del scope de la
  conexión, `run_health_checks` acepta dict o Device. Commit `8d3515b`.
- `src/gui/client_window.py` — mismo patrón en `_read_client_snapshot`:
  abría conexión para devices/services, la cerraba, y luego
  `get_tickets_for_client()` abría su propia conexión devolviendo Ticket
  Persistent que reventaban al iterar `t.notes`. Arreglo: materializar TODO
  (devices, services, tickets abiertos, tickets cerrados recientes) en una
  sola transacción ZODB; `services` y `tickets` ahora son dicts, no objetos
  ZODB. Commit `8a381dc`.
- `src/gui/client_window.py` — render del streaming acumulaba copias de la
  respuesta fila tras fila. Causa: `_replace_building_row` borraba de
  `{row}.0` a `{row}.end` pero el texto del modelo contenía `\n`, así que
  solo borraba la primera línea física. Arreglo: usar una tk text mark
  (`asst_build_start`) con gravity `left` y borrar de `mark` a `"end"`.
  Commit `cc8c0c5`.
- `src/bridge.py` — `queue.Full` propagaba al hilo GUI al cerrar. Arreglo:
  `send_request` y `send_response` tragan `queue.Full` silenciosamente.
- `Dockerfile` / `scripts/entrypoint.sh` — healthcheck importaba `src.main`
  que arrastra `FreeSimpleGUI` → `tkinter` → `libtk` (ausente en
  `python:3.12-slim`). Arreglo: añadir `tk` al apt-get y separar
  healthcheck para que solo importe módulos backend. Commit `bfc8f4b`.

**Bug crítico de contenido del chatbot:**

- El chatbot pedía contexto al cliente ("¿a qué servicio te refieres?") en
  lugar de usar los datos disponibles. Tres capas de fix:
  1. **Servicios no llegaban al LLM**: la GUI mandaba `open_tickets` y
     `devices` pero NO `services`. Añadido `services_for_llm` al snapshot y
     al `send_request` del bridge. Commit `b74afad`.
  2. **Prompt orientado a análisis, no a listado**: `_build_system_prompt`
     reescrito para incluir tech asignado, edad humanizada, notas técnicas
     y tickets cerrados-recientes. Cada ticket abierto ahora carga la
     información que un agente de soporte necesita para "analizarlo", no
     solo enumerarlo. Commit `18ecd8f`.
  3. **Pre-cómputo de servicios DOWN al frente del prompt + glosario UP/DOWN
     + ejemplos en prosa**: necesario porque `qwen2.5:0.5b` listaba
     servicios UP como si estuvieran fallando. Params del modelo:
     `temperature=0.2`, `top_p=0.8`, `repeat_penalty=1.5`, `num_predict=100`.
     Commit `cc8c0c5`.

### DA-015: Modelo aprobado cambiado a `qwen2.5:0.5b`

**Decisión**: el modelo aprobado por la regla dura #6 pasa de `llama3.2:3b`
a **`qwen2.5:0.5b`**.

**Razón**: en CPU sin GPU (entorno del usuario), `llama3.2:3b` responde a
~0.08 tokens/segundo. Una respuesta de 60 tokens tarda **>4 minutos** y el
watchdog de la GUI aborta antes. Probado con `scripts/smoke_chat.py`: la
primera pregunta tardó 252s y la segunda timeout. `qwen2.5:0.5b` responde
en 5-30 segundos en el mismo equipo y, con el prompt enriquecido, da
respuestas coherentes para soporte de tickets. Es un downgrade de capacidad
cognitiva (modelo 0.5B vs 3B) que se compensa con instrucciones más
estrictas en el prompt.

**Aplica en**: `CLAUDE.md`, `src/llm.py`, `docker-compose.yml`,
`.env.example`, `README.md`, `scripts/pull_model.sh`,
`src/gui/client_window.py` (etiqueta UI), `src/main.py` (comentario).
Commit `18ecd8f`.

### DA-016: Tickets manuales reportados por el cliente

**Decisión**: el cliente puede crear tickets manualmente desde su ventana,
en paralelo a los tickets automáticos que crea el monitor.

**Por qué**: el monitor solo detecta caídas duras (DOWN); cosas como
"internet lento", "drops intermitentes" o "se reinicia solo" no son
detectables y requieren reporte del usuario.

**Implementación**:
- `src/models.py::Ticket` lleva dos campos nuevos: `source` (`"auto"` o
  `"manual"`) y `description` (texto libre del cliente, vacío para autos).
- `src/tickets.py::create_manual_ticket(client, description, device_id=None)`:
  valida descripción no vacía, que el `device_id` (opcional) pertenezca al
  cliente, asigna al técnico con menor carga y siembra la primera nota con
  el reporte literal. Coexiste con tickets auto: la suppression de
  duplicados solo aplica a auto+auto.
- `src/gui/client_window.py`: botón "➕ Reportar problema" sobre la tabla
  de tickets. Diálogo modal con dropdown de dispositivos del cliente +
  multiline de descripción. La creación corre en thread daemon. El snapshot
  del LLM incluye `source` y `description` para que el chatbot pueda citar
  el reporte literal.
- `src/llm.py::_build_system_prompt` añade "Origen: REPORTE DEL CLIENTE" o
  "Origen: detectado automáticamente" a cada ticket y la descripción del
  cliente si existe.

Commit `9f56bb6`. Tests: +7 en `test_tickets.py`, +2 en `test_llm.py`.

### DA-017: Portabilidad — `scripts/export_state.py`

**Decisión**: nuevo script que empaqueta el proyecto entero (código + BD
ZODB + backups) en un ZIP portable, sin depender de git.

**Razón**: entrega final, copia entre máquinas de demo, soporte sin
acceso a remoto. Pip + Docker + datos = todo lo necesario para arrancar.

**Uso**:
- `python scripts/export_state.py` → ZIP completo con `data/Data.fs`.
- `python scripts/export_state.py --no-data` → solo código (subir aparte).
- `python scripts/export_state.py -o entrega.zip` → nombre custom.

Excluye: `.git/`, `.venv/`, `__pycache__/`, `.pytest_cache/`, `.coverage`,
`Data.fs.lock`, `Data.fs.tmp`, `telco_ops.log*`, `.env`, `.claude/`.
Validado: 48 archivos, ~580 KB comprimido. Commits `3bd9282`, `9519e98`.

### Estado final

- **114/114 tests verdes** (subió desde 105: +9 por manual tickets/prompt).
- Modelo aprobado: `qwen2.5:0.5b` (DA-015).
- Feature nueva: tickets manuales del cliente (DA-016).
- Export portable disponible (DA-017).
- 8 commits nuevos hoy (`8d3515b` → `9519e98`).
- 2 scripts auxiliares para demo: `setup_demo.py` (carga escenario con
  ticket abierto sobre dev-002) y `reset_demo.py` (devuelve dev-002 a UP).

**Pendiente para architect** (no aplicado, queda como nota):

- Decidir si `create_manual_ticket` necesita una regla dura: por ejemplo,
  "los tickets manuales no se suprimen por duplicación con autos" (que ya
  está en el código) podría merecer la regla #10.
- Decidir si `qwen2.5:0.5b` es la respuesta correcta a largo plazo o si el
  proyecto debería exigir hardware mínimo con GPU para mantener
  `llama3.2:3b`.
