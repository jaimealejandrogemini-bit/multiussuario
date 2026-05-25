# TelcoOps-Mini

Sistema mínimo y funcional de monitoreo de telecomunicaciones con gestión automática de tickets y chatbot local (Ollama).

## Características

- Monitoreo periódico de dispositivos de red simulados (routers, switches, enlaces).
- Creación automática de tickets cuando un dispositivo cae.
- **Creación manual de tickets desde el cliente** — botón "➕ Reportar problema"
  en la ventana del cliente para incidencias que el monitor no detecta (internet
  lento, drops intermitentes, dudas). El ticket lleva la descripción del cliente
  como contexto para el técnico y el chatbot.
- Asignación de tickets al técnico con menos carga.
- Interfaz multiventana (técnico, cliente, administrador) en un solo proceso.
- Chatbot de soporte con **qwen2.5:0.5b** via Ollama (exclusivo para clientes),
  con **streaming en tiempo real** de la respuesta token a token y **cancelación
  automática** de la generación anterior cuando el cliente envía un nuevo mensaje.
- Indicador de estado del LLM en la barra de estado del cliente (basado en
  `llm.ping()`).
- Backup automático diario + backup manual desde el panel de administrador.
- Persistencia con ZODB FileStorage; concurrencia con asyncio + threading + queue.Queue.

### Resiliencia del LLM

El sistema está diseñado para degradarse de forma elegante si Ollama no está
disponible. Si el contenedor de Ollama no responde, el modelo no está descargado
o se agota el tiempo de espera del streaming, el **monitor** sigue ejecutándose,
los **tickets** se siguen creando, asignando y cerrando, y las ventanas de
**técnico** y **administrador** funcionan sin cambios. Solo el **chat del cliente**
se degrada: muestra un mensaje informativo ("El asistente de IA no está disponible.
Tus tickets están registrados en el sistema.") en lugar de bloquearse. La barra
de estado del cliente refleja el estado real del LLM via `ping()`.

---

## Instalación y arranque

> El proyecto usa **FreeSimpleGUI** (fork libre de PySimpleGUI). No requiere licencia ni developer key.

### Con Docker (recomendado)

```bash
# 1. Configurar variables de entorno
cp .env.example .env

# 2. Levantar el sistema completo (descarga el modelo automáticamente)
docker compose up
```

### Desarrollo local

```bash
# Instalar dependencias
pip install -e ".[dev]"

# Configurar variables
export OLLAMA_HOST=http://localhost:11434

# Correr la aplicación
python -m src.main
```

---

## Configuración (variables de entorno)

Las variables se cargan desde `.env` (ver `.env.example`).

### Generales

| Variable | Default | Descripción |
|---|---|---|
| `OLLAMA_HOST` | `http://ollama:11434` | URL del servicio Ollama. |
| `OLLAMA_MODEL` | `qwen2.5:0.5b` | Modelo Ollama a usar. Debe coincidir con el modelo descargado. |
| `ZODB_PATH` | `/app/data/Data.fs` | Ruta del FileStorage de ZODB. |
| `BACKUP_DIR` | `/app/backups` | Directorio donde se escriben los snapshots tar.gz. |
| `CHECK_INTERVAL_SECONDS` | `10` | Intervalo entre health-checks del monitor. |
| `LOG_LEVEL` | `INFO` | DEBUG / INFO / WARNING / ERROR. |

### Ajustes del LLM (chat del cliente)

| Variable | Default | Descripción |
|---|---|---|
| `LLM_HISTORY_MAX` | `6` | Cantidad máxima de mensajes previos enviados al modelo como historial. Limitarlo reduce latencia y mantiene el prompt corto. |
| `LLM_STREAM_TIMEOUT` | `120.0` | Tiempo máximo (segundos) que el worker espera el stream completo de Ollama antes de cortar y emitir un mensaje de timeout al cliente. |
| `LLM_WARMUP_TIMEOUT` | `60.0` | Tiempo máximo (segundos) para el warm-up inicial del modelo cuando arranca el worker. Si se excede, el warm-up se omite silenciosamente y la primera petición real tomará más tiempo. |
| `LLM_PING_TIMEOUT` | `3.0` | Tiempo máximo (segundos) para la verificación de disponibilidad (`/api/tags`) que alimenta la barra de estado de la GUI. |

---

## Tests

```bash
pytest -v tests/
```

Suite actual: **89 tests** en verde. Incluye:

- Unitarios de `models`, `db`, `auth`, `bridge`, `monitor`, `tickets`, `backup`, `llm`.
- Tests de imports e instanciación de las ventanas GUI (sin display real).
- Tests de integración **E2E** que recorren el flujo completo:
  monitor detecta caída → ticket creado → asignación balanceada → close por técnico.

Los tests usan ZODB en memoria (`MappingStorage`) y mocks de httpx para Ollama, por
lo que no requieren red, contenedores ni archivos en disco.

---

## Usuarios precargados

| Usuario | Contraseña | Rol |
|---|---|---|
| `admin1` | `admin123` | Administrador |
| `tecnico1` | `tech123` | Técnico |
| `tecnico2` | `tech456` | Técnico |
| `cliente1` | `client123` | Cliente |
| `cliente2` | `client456` | Cliente |

---

## Roles y ventanas

### Técnico
- Ver cola de tickets abiertos asignados.
- Cerrar tickets con nota de resolución.
- Refresco automático cada 2 segundos.

### Cliente
- Ver sus servicios activos.
- Ver sus tickets (abiertos y cerrados).
- Chat con el asistente IA (Ollama qwen2.5:0.5b).

### Administrador
- Vista de todos los tickets abiertos del sistema.
- Cerrar cualquier ticket.
- Ejecutar backup manual desde el menú.

---

## Guía de Demo (para presentación)

### Escenario 1 — Ticket automático por dispositivo caído

1. Inicia sesión como **admin1 / admin123**.
2. En la sección **"Control de Demo"**, selecciona *Router Sucursal Norte (cliente2)* y pulsa **Simular Caída**.
3. Espera ~10 segundos: el monitor detecta el fallo y crea un ticket automáticamente.
4. El ticket aparece en la tabla del admin con estado `open`.
5. Inicia sesión como **cliente2 / client456** → el ticket es visible en "Mis tickets".

### Escenario 2 — Asignación de ticket al técnico con menos carga

1. Simula caídas de dos dispositivos distintos desde el panel de admin.
2. Inicia sesión como **tecnico1 / tech123** y como **tecnico2 / tech456**.
3. El sistema asigna cada ticket al técnico con menos carga activa (balanceo automático).

### Escenario 3 — Chat IA del cliente

1. Inicia sesión como **cliente1 / client123**.
2. En el panel derecho, escribe en el chat: *"¿Tengo algún ticket abierto?"*
3. La IA responde con el estado real de tus tickets y dispositivos.
4. Pregunta también: *"¿Cuándo se va a solucionar mi problema?"* → respuesta empática sin prometer tiempos.
5. Si Ollama no está disponible, el chat muestra un mensaje informativo en lugar de bloquearse.

### Escenario 4 — Restaurar y cerrar ticket

1. Desde el panel de admin, selecciona el mismo dispositivo y pulsa **Restaurar**.
2. El monitor retoma el monitoreo normal del dispositivo.
3. Selecciona el ticket en la tabla, escribe una nota ("Equipo restablecido") y pulsa **Cerrar Ticket**.
4. El técnico asignado ya no verá el ticket en su cola.

---

## Simulación de dispositivo caído (manual)

Para simular directamente desde archivo (sin GUI), editar `inventory.yaml`:

```yaml
device_overrides:
  "dev-003": "down"
```

En menos de 15 segundos, el monitor detectará el cambio, creará un ticket y
el cliente afectado lo verá en su panel.

---

## Exportar a otro computador

El script `scripts/export_state.py` empaqueta el proyecto entero en un ZIP
listo para copiar a otra máquina (USB, correo, drive).

```bash
# Export completo (código + datos + backups históricos)
python scripts/export_state.py

# Solo código, sin datos ni backups (útil para subir a git aparte del estado)
python scripts/export_state.py --no-data

# Nombre de salida personalizado
python scripts/export_state.py -o entrega_final.zip
```

El ZIP **incluye**: `src/`, `tests/`, `scripts/`, `data/Data.fs` (BD ZODB con
usuarios, dispositivos, tickets), `backups/*.tar.gz`, `inventory.yaml`,
`docker-compose.yml`, `Dockerfile`, `pyproject.toml`, `.env.example`,
`README.md`, `CLAUDE.md`, `memory.md`.

**Excluye**: `.git/`, `.venv/`, `__pycache__/`, `.pytest_cache/`,
`telco_ops.log*`, `Data.fs.lock`, `Data.fs.tmp`, `.env` (puede contener
secretos) y `.claude/` (configuración local).

### Para usar el export en la máquina destino

1. Descomprime el ZIP. Quedará una carpeta `telco-ops-mini/`.
2. Copia `.env.example` a `.env` (ajusta variables si hace falta).
3. Levanta el sistema con una de las dos opciones:
   ```bash
   docker compose up                  # contenedor (recomendado)
   # o nativo:
   python -m pip install .
   python -m src.main
   ```
4. Si llevas la BD (`data/Data.fs`), los **usuarios, dispositivos y tickets
   se conservan tal cual los dejaste**. Si no llevas la BD, el sistema
   reinicia con los datos seed por defecto.

### Mover solo los datos (no el código)

Si la otra máquina ya tiene el código y solo necesitas pasarle el **estado**
(tickets, usuarios, cambios de inventario), usa el backup nativo del sistema
en lugar del export completo:

- Desde el panel **admin** → botón **💾 Backup**, o programado a diario.
- Genera `backups/telco_backup_YYYYMMDD_HHMMSS.tar.gz`.
- En el destino: descomprime el `tar.gz` en `data/` y reinicia la app.

---

## Estructura del proyecto

```
telco-ops-mini/
├── .claude/agents/         # 6 subagentes Claude Code
├── CLAUDE.md               # Convenciones y reglas (solo edita architect)
├── memory.md               # Bitácora técnica
├── README.md               # Este archivo
├── docker-compose.yml
├── Dockerfile
├── .env.example
├── pyproject.toml
├── inventory.yaml          # Dispositivos de red simulados
├── data/                   # Data.fs ZODB (volumen Docker)
├── backups/                # Snapshots tar.gz
├── src/
│   ├── main.py             # Punto de entrada
│   ├── monitor.py          # Monitor asyncio
│   ├── tickets.py          # Gestión de tickets
│   ├── models.py           # Modelos ZODB Persistent
│   ├── db.py               # Conexión ZODB + retry
│   ├── auth.py             # Autenticación + sesiones
│   ├── llm.py              # Cliente Ollama (thread)
│   ├── backup.py           # APScheduler + tar.gz
│   ├── bridge.py           # queue.Queue GUI↔workers
│   └── gui/
│       ├── login_window.py
│       ├── tech_window.py
│       ├── client_window.py
│       └── admin_window.py
└── tests/
    ├── conftest.py
    ├── test_models.py
    ├── test_db.py
    ├── test_auth.py
    ├── test_monitor.py
    ├── test_tickets.py
    ├── test_bridge.py
    └── test_llm.py
```

---

## Arquitectura de concurrencia

| Subsistema | Mecanismo | Por qué |
|---|---|---|
| Health-check de red | asyncio | Decenas de checks I/O-bound en paralelo |
| Backup programado | APScheduler (thread) | Tarea de fondo no bloqueante |
| Llamadas a Ollama | threading | Latencia alta; no congela la GUI |
| GUI FreeSimpleGUI | hilo principal | FreeSimpleGUI no es thread-safe |
| Comunicación GUI↔backend | queue.Queue | Sin races entre threads |
| Escritura a ZODB | transaction + retry | Resolver ConflictError |
