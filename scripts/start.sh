#!/usr/bin/env sh
set -eu

# Script de lancement simple — Tekhnica AI Cockpit
# Option : --with-n8n  (active le profil Docker `automation`)
# Option : --host-llm  (active le pont local vers Ollama/llama.cpp sur l'hôte)

WITH_N8N=0
WITH_HOST_LLM=0

for arg in "$@"; do
  case "$arg" in
    --with-n8n) WITH_N8N=1 ;;
    --host-llm) WITH_HOST_LLM=1 ;;
    *) echo "Option inconnue : $arg"; exit 1 ;;
  esac
done

if [ ! -f ".env" ]; then
  echo "Création de .env à partir de .env.example..."
  cp .env.example .env
  echo "⚠️  Pensez à personnaliser SECRET_KEY, ENCRYPTION_KEY et LITELLM_MASTER_KEY dans .env."
fi

mkdir -p data/nas-demo/alpha-electronique/datasheets data/nas-demo/beta-bureau-etudes/erp

COMPOSE_FILES="-f docker-compose.yml"
if [ "$WITH_HOST_LLM" -eq 1 ]; then
  COMPOSE_FILES="$COMPOSE_FILES -f docker-compose.host-llm.yml"
fi

PROFILE_ARGS=""
if [ "$WITH_N8N" -eq 1 ]; then
  PROFILE_ARGS="--profile automation"
fi

echo "Démarrage de Tekhnica AI Cockpit..."
# shellcheck disable=SC2086
docker compose $COMPOSE_FILES $PROFILE_ARGS up -d --build

echo ""
echo "✅ Tekhnica AI Cockpit est démarré (100 % local, zéro sortie Internet)."
echo "   Interface HTTPS : https://localhost:8443"
echo "   Documentation API : https://localhost:8443/docs"
echo "   Passerelle LiteLLM (IDE) : https://localhost:8443/litellm/v1"
if [ "$WITH_N8N" -eq 1 ]; then
  echo "   Automatisation n8n : https://localhost:8443/n8n/"
fi
