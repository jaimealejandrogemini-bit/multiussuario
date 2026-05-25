"""Empaqueta TelcoOps-Mini en un ZIP listo para mover a otro computador.

Incluye:
    - Codigo fuente, tests, scripts, configuracion.
    - Base de datos ZODB (data/Data.fs y data/Data.fs.index).
    - Backups historicos (backups/*.tar.gz).
    - inventory.yaml, docker-compose.yml, Dockerfile, .env.example.

Excluye:
    - .git/, .venv/, __pycache__/, .pytest_cache/, .ruff_cache/
    - Data.fs.lock y Data.fs.tmp (artefactos de proceso vivo).
    - telco_ops.log* (logs locales).
    - .env (puede contener secretos).
    - .claude/ (configuracion local del IDE).

Uso:
    python scripts/export_state.py
    python scripts/export_state.py --output mi_export.zip
    python scripts/export_state.py --no-data    # solo codigo (para git)
"""
from __future__ import annotations

import argparse
import os
import sys
import zipfile
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Carpetas que NO viajan en el export.
EXCLUDE_DIRS = {
    ".git",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".idea",
    ".vscode",
    ".claude",
    "dist",
    "build",
}

# Archivos que NO viajan (match por nombre exacto o sufijo).
EXCLUDE_FILES_EXACT = {
    ".env",
    "Data.fs.lock",
    "Data.fs.tmp",
    ".coverage",
    ".DS_Store",
    "Thumbs.db",
}
EXCLUDE_SUFFIXES = (".pyc", ".pyo", ".egg-info")


def _should_skip(path: Path) -> bool:
    """Decide si un path debe excluirse del ZIP."""
    # Cualquier componente del path en EXCLUDE_DIRS -> fuera.
    for part in path.parts:
        if part in EXCLUDE_DIRS:
            return True
    if path.is_file():
        if path.name in EXCLUDE_FILES_EXACT:
            return True
        if path.name.startswith("telco_ops.log"):
            return True
        if any(path.name.endswith(suf) for suf in EXCLUDE_SUFFIXES):
            return True
    return False


def collect_files(include_data: bool) -> list[Path]:
    """Walk del proyecto recolectando archivos validos para el export."""
    files: list[Path] = []
    for root, dirs, filenames in os.walk(PROJECT_ROOT):
        root_path = Path(root)
        # Poda directorios excluidos en-place para no recurrir.
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        for fn in filenames:
            full = root_path / fn
            if _should_skip(full):
                continue
            rel = full.relative_to(PROJECT_ROOT)
            # Si el usuario pidio --no-data, descartar data/ y backups/.
            if not include_data:
                first = rel.parts[0] if rel.parts else ""
                if first in ("data", "backups"):
                    continue
            files.append(rel)
    return files


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        "-o",
        default=None,
        help="Ruta del ZIP de salida. Por defecto: telco_ops_export_YYYYMMDD_HHMM.zip",
    )
    parser.add_argument(
        "--no-data",
        action="store_true",
        help="Excluir data/ y backups/. Util para subir a git.",
    )
    args = parser.parse_args()

    if args.output:
        out_path = Path(args.output)
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M")
        out_path = PROJECT_ROOT / f"telco_ops_export_{stamp}.zip"

    print(f"Empaquetando desde: {PROJECT_ROOT}")
    print(f"Salida:             {out_path}")
    print(f"Incluye datos:      {'NO (solo codigo)' if args.no_data else 'SI'}")
    print()

    files = collect_files(include_data=not args.no_data)
    if not files:
        print("ERROR: no se encontraron archivos para empaquetar.", file=sys.stderr)
        return 1

    total_bytes = 0
    with zipfile.ZipFile(
        out_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as zf:
        for rel in sorted(files):
            full = PROJECT_ROOT / rel
            zf.write(full, arcname=str(Path("telco-ops-mini") / rel))
            total_bytes += full.stat().st_size

    size_mb = out_path.stat().st_size / (1024 * 1024)
    print(f"Listo: {len(files)} archivos, {total_bytes / (1024*1024):.1f} MB "
          f"sin comprimir, {size_mb:.1f} MB comprimido.")
    print()
    print("Para usar el export en el otro computador:")
    print("  1. Descomprime el ZIP.")
    print("  2. cp .env.example .env  (ajusta variables si hace falta)")
    print("  3. docker compose up                  # opcion contenedor")
    print("  4. python -m pip install .            # opcion nativa")
    print("     python -m src.main")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
