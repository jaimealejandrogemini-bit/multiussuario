#!/bin/sh
# Descarga el modelo LLM configurado contra el servicio Ollama.
# Uso (desde el host):
#   docker compose run --rm app pull-model
#
# Variables de entorno consumidas:
#   OLLAMA_HOST  - URL del servicio Ollama (default: http://ollama:11434)
#   OLLAMA_MODEL - Nombre del modelo a descargar (default: qwen2.5:0.5b)
set -eu

HOST="${OLLAMA_HOST:-http://ollama:11434}"
MODEL="${OLLAMA_MODEL:-qwen2.5:0.5b}"

echo "[pull-model] Descargando modelo '${MODEL}' desde '${HOST}'..."

# Llama al endpoint /api/pull con stream=false para que el cliente espere a
# que la descarga termine antes de retornar. Si falla, devuelve exit != 0.
python - <<PY
import json
import os
import sys
import urllib.request
import urllib.error

host = "${HOST}".rstrip("/")
model = "${MODEL}"
url = f"{host}/api/pull"
data = json.dumps({"name": model, "stream": False}).encode("utf-8")
req = urllib.request.Request(
    url, data=data, headers={"Content-Type": "application/json"}, method="POST"
)
try:
    with urllib.request.urlopen(req, timeout=1800) as resp:
        body = resp.read().decode("utf-8", errors="replace")
        print(body)
except urllib.error.URLError as exc:
    print(f"[pull-model] Error al contactar Ollama: {exc}", file=sys.stderr)
    sys.exit(2)
PY

echo "[pull-model] Modelo '${MODEL}' listo."
