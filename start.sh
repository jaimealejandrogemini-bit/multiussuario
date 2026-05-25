#!/usr/bin/env bash
# ============================================================================
# TelcoOps-Mini — Startup Script
# ============================================================================
# Usage:   ./start.sh              (normal)
#          ./start.sh --fresh      (delete DB, start clean)
#          ./start.sh --help       (this message)
# ============================================================================
set -e

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR"

# ── helpers ──────────────────────────────────────────────────────────────────
info()  { printf "\r[ \033[00;34m..\033[0m ] %s\n" "$1"; }
ok()    { printf "\r[ \033[00;32mOK\033[0m ] %s\n" "$1"; }
fail()  { printf "\r[\033[0;31mFAIL\033[0m] %s\n" "$1"; exit 1; }

# ── flags ────────────────────────────────────────────────────────────────────
FRESH=false
for arg in "$@"; do
    case "$arg" in
        --fresh) FRESH=true ;;
        --help)
            sed -n '2,8p' "$0"
            exit 0
            ;;
    esac
done

# ── 1. kill stale processes on port 18001 (mock device server) ──────────────
info "Checking port 18001..."
PID_18001=$(lsof -ti tcp:18001 2>/dev/null || true)
if [ -n "$PID_18001" ]; then
    info "Killing stale process on port 18001 (PID $PID_18001)..."
    kill "$PID_18001" 2>/dev/null || true
    sleep 1
    # force kill if still alive
    if kill -0 "$PID_18001" 2>/dev/null; then
        kill -9 "$PID_18001" 2>/dev/null || true
    fi
    ok "Port 18001 freed."
else
    ok "Port 18001 is free."
fi

# ── 2. clean stale ZODB locks ────────────────────────────────────────────────
info "Cleaning ZODB locks..."
LOCKFILE="data/Data.fs.lock"
if [ -f "$LOCKFILE" ]; then
    rm -f "$LOCKFILE"
    ok "Stale lock removed."
fi
# Also clean ZODB temp files from unclean shutdowns
for f in data/Data.fs.tmp data/Data.fs.index; do
    [ -f "$f" ] && rm -f "$f"
done

# ── 3. fresh start? delete DB ────────────────────────────────────────────────
if [ "$FRESH" = true ]; then
    info "Deleting database for fresh start..."
    rm -f data/Data.fs data/Data.fs.lock data/Data.fs.tmp data/Data.fs.index
    rm -rf backups/*.tar.gz 2>/dev/null || true
    ok "Database deleted."
fi

# ── 4. ensure data/ and backups/ directories exist ────────────────────────────
mkdir -p data backups

# ── 5. (optional) start Ollama if not running ────────────────────────────────
if command -v ollama &>/dev/null; then
    if ! pgrep -f "ollama serve" >/dev/null 2>&1; then
        info "Starting Ollama server..."
        ollama serve &
        # Wait until it responds (up to 30s)
        for i in $(seq 1 30); do
            if curl -s http://localhost:11434/api/tags >/dev/null 2>&1; then
                ok "Ollama ready."
                break
            fi
            if [ "$i" -eq 30 ]; then
                info "Ollama not responding — continuing anyway (chatbot won't work)."
            fi
            sleep 1
        done
    else
        ok "Ollama already running."
    fi
else
    info "Ollama not installed — chatbot won't be available."
fi

# ── 6. launch the application ─────────────────────────────────────────────────
ok "Starting TelcoOps-Mini..."
exec python3 -m src.main
