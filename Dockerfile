FROM python:3.12-slim

WORKDIR /app

# Dependencias del sistema:
#   - gcc: compilar wheels de ZODB y bcrypt cuando no haya binarios prebuilt
#   - curl: pull-model y debugging
#   - tk: requerido por FreeSimpleGUI (tkinter) si se ejecuta la GUI dentro del
#     contenedor con un servidor X (VcXsrv, WSLg, etc.). El healthcheck no toca
#     la GUI; tk solo se carga si arrancas `run` con DISPLAY exportado.
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    curl \
    tk \
    && rm -rf /var/lib/apt/lists/*

# Instalar dependencias Python.
# pyproject.toml se copia ANTES que el resto del codigo para que la capa de
# pip install quede cacheada y no se reconstruya cuando solo cambia src/.
COPY pyproject.toml .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir .

# Copiar fuentes
COPY . .

# Directorios de datos y backups
RUN mkdir -p /app/data /app/backups

# Entrypoint con soporte de subcomandos: run (default), pull-model, healthcheck.
RUN chmod +x /app/scripts/entrypoint.sh /app/scripts/pull_model.sh
ENTRYPOINT ["/app/scripts/entrypoint.sh"]
CMD ["run"]
