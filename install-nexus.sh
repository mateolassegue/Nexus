#!/usr/bin/env sh
set -eu

# Installateur & Lanceur 1-clic pour Nexus (Linux / macOS)
echo "=== Nexus — Installation & Lancement 1-clic ==="

# 1. Détection mémoire RAM pour profil adaptatif
RAM_GB=16
if [ -r /proc/meminfo ]; then
  RAM_KB=$(awk '/MemTotal/ {print $2}' /proc/meminfo)
  RAM_GB=$((RAM_KB / 1024 / 1024))
elif command -v sysctl >/dev/null 2>&1; then
  RAM_BYTES=$(sysctl -n hw.memsize 2>/dev/null || echo 17179869184)
  RAM_GB=$((RAM_BYTES / 1024 / 1024 / 1024))
fi

if [ "$RAM_GB" -ge 48 ]; then MAX_MODELS=5
elif [ "$RAM_GB" -ge 20 ]; then MAX_MODELS=3
elif [ "$RAM_GB" -ge 12 ]; then MAX_MODELS=2
else MAX_MODELS=1
fi

export OLLAMA_MAX_LOADED_MODELS="$MAX_MODELS"
echo "RAM détectée : ${RAM_GB} Go -> OLLAMA_MAX_LOADED_MODELS=${MAX_MODELS}"

# 2. Dépendances Backend
cd backend
[ -f .env ] || cp ../.env.example .env
python3 -m pip install --quiet -r requirements.txt
cd ..

# 3. Dépendances Frontend
cd frontend
[ -d node_modules ] || npm install --no-audit --no-fund
cd ..

# 4. Ollama si présent
if command -v ollama >/dev/null 2>&1; then
  if ! curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
    nohup ollama serve >/tmp/nexus-ollama.log 2>&1 &
    sleep 2
  fi
fi

# 5. Démarrage Backend + Frontend
(cd backend && nohup python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000 >/tmp/nexus-backend.log 2>&1 &)
(cd frontend && nohup npm run dev -- --host 127.0.0.1 --port 5173 >/tmp/nexus-frontend.log 2>&1 &)

sleep 2
echo "✅ Nexus est lancé : http://127.0.0.1:5173 (API : http://127.0.0.1:8000/docs)"
