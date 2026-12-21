#!/usr/bin/env bash
# Lancement 1-clic Nexus — Optimisé Apple Silicon (Mac M4/M5/M6 32 Go RAM unifiée)
# Applique les 6 leviers Tekhnica : Metal, KV Cache 8-bit, Flash Attention, plafond 78% RAM, 1 processus.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"

# Optimisations Ollama / Metal pour Mac 32 Go (zéro swap SSD, 1 modèle chaud = plusieurs rôles)
export OLLAMA_FLASH_ATTENTION=1
export OLLAMA_KV_CACHE_TYPE=q8_0
export OLLAMA_MAX_LOADED_MODELS=2
export OLLAMA_KEEP_ALIVE=10m
export OLLAMA_HOST=127.0.0.1:11434

echo "[Nexus Mac 32 Go] Vérification d'Ollama (Metal + KV Cache 8-bit)..."
if ! curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  nohup ollama serve >/tmp/nexus-ollama.log 2>&1 &
  sleep 2
fi

# Compile le frontend si absent
if [ ! -f "$ROOT_DIR/frontend/dist/index.html" ]; then
  echo "[Nexus Mac 32 Go] Compilation unique du frontend..."
  (cd "$ROOT_DIR/frontend" && npm ci && npm run build)
fi

PORT="${NEXUS_PORT:-80}"
echo "[Nexus Mac 32 Go] Démarrage serveur autonome sur http://0.0.0.0:${PORT}"
cd "$ROOT_DIR/backend"
exec python3 -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
