#!/usr/bin/env sh
# ==============================================================================
# Nexus — Installateur & Déployeur 1-ligne universel (Linux / macOS)
#
# Usage distant (1 ligne) :
#   curl -fsSL https://raw.githubusercontent.com/mateolassegue/Nexus/main/install-nexus.sh | sh
#
# Usage local (depuis le dépôt) :
#   ./install-nexus.sh [--port 8000] [--memory-limit 16] [--storage-limit 50]
# ==============================================================================
set -eu

REPO_URL="${NEXUS_REPO_URL:-https://github.com/mateolassegue/Nexus.git}"
INSTALL_DIR="${NEXUS_DIR:-$HOME/nexus}"

need_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "❌ Prérequis manquant : $1" >&2
    exit 1
  fi
}

need_cmd python3

# Si déjà dans un dépôt Nexus (nexus.py présent), on lance directement sur place
if [ -f "./nexus.py" ] && [ -d "./backend" ]; then
  TARGET_DIR="$(pwd)"
else
  need_cmd git
  if [ -d "$INSTALL_DIR/.git" ]; then
    echo "[Nexus] Mise à jour du dépôt existant dans $INSTALL_DIR..."
    git -C "$INSTALL_DIR" pull --ff-only || true
  else
    echo "[Nexus] Clonage de Nexus dans $INSTALL_DIR..."
    git clone "$REPO_URL" "$INSTALL_DIR"
  fi
  TARGET_DIR="$INSTALL_DIR"
fi

cd "$TARGET_DIR"
exec python3 nexus.py "$@"
