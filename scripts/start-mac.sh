#!/usr/bin/env bash
# Lancement 1-clic Nexus — Optimisé Apple Silicon (Mac M1..M6 mémoire unifiée Metal / MLX)
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"

export OLLAMA_FLASH_ATTENTION=1
export OLLAMA_KV_CACHE_TYPE=q8_0
export OLLAMA_KEEP_ALIVE=10m
export OLLAMA_HOST=127.0.0.1:11434

cd "$ROOT_DIR"
exec python3 nexus.py --open "$@"
