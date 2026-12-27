#!/usr/bin/env sh
# ==============================================================================
# Nexus — Installateur & Déployeur 1-ligne universel (Linux / macOS)
# Installe automatiquement tous les prérequis (Git, Python 3, Node.js/npm,
# zstd, pciutils, Ollama), compile l'interface et démarre Nexus.
#
# Usage distant (1 ligne) :
#   curl -fsSL https://raw.githubusercontent.com/mateolassegue/Nexus/main/install-nexus.sh | sh
#
# Usage local (depuis le dépôt) :
#   ./install-nexus.sh [--port 8000] [--memory-limit 16] [--storage-limit 50]
#   ./install-nexus.sh --install-only
# ==============================================================================
set -eu

REPO_URL="${NEXUS_REPO_URL:-https://github.com/mateolassegue/Nexus.git}"
INSTALL_DIR="${NEXUS_DIR:-$HOME/nexus}"
OS_NAME="$(uname -s 2>/dev/null || echo Linux)"

SKIP_OLLAMA=0
SKIP_SYS_DEPS=0
for arg in "$@"; do
  case "$arg" in
    --no-ollama) SKIP_OLLAMA=1 ;;
    --no-install-deps) SKIP_SYS_DEPS=1 ;;
  esac
done

has_cmd() {
  command -v "$1" >/dev/null 2>&1
}

as_root() {
  if [ "$(id -u)" -eq 0 ]; then
    "$@"
  elif has_cmd sudo; then
    sudo "$@"
  else
    echo "❌ Droits administrateur (root/sudo) requis pour exécuter : $*" >&2
    return 1
  fi
}

APT_UPDATED=0
install_linux_pkgs() {
  if [ "$#" -eq 0 ]; then
    return 0
  fi
  if has_cmd apt-get; then
    if [ "$APT_UPDATED" -eq 0 ]; then
      as_root env DEBIAN_FRONTEND=noninteractive apt-get update -qq
      APT_UPDATED=1
    fi
    as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@"
  elif has_cmd dnf; then
    as_root dnf install -y -q "$@"
  elif has_cmd yum; then
    as_root yum install -y -q "$@"
  elif has_cmd pacman; then
    as_root pacman -Sy --noconfirm --needed "$@"
  elif has_cmd zypper; then
    as_root zypper --non-interactive install "$@"
  elif has_cmd apk; then
    as_root apk add --no-cache "$@"
  else
    echo "⚠️  Gestionnaire de paquets Linux non reconnu : installez manuellement $*" >&2
    return 1
  fi
}

ensure_system_prereqs() {
  if [ "$SKIP_SYS_DEPS" -eq 1 ]; then
    return 0
  fi

  if [ "$OS_NAME" = "Linux" ]; then
    MISSING=""
    has_cmd curl || MISSING="$MISSING curl"
    has_cmd git || MISSING="$MISSING git"
    has_cmd python3 || MISSING="$MISSING python3"
    if has_cmd apt-get; then
      python3 -m pip --version >/dev/null 2>&1 || MISSING="$MISSING python3-pip"
      python3 -m venv --help >/dev/null 2>&1 || MISSING="$MISSING python3-venv"
    fi
    if [ "$SKIP_OLLAMA" -eq 0 ]; then
      has_cmd zstd || MISSING="$MISSING zstd"
      has_cmd lspci || MISSING="$MISSING pciutils"
    fi
    if [ -n "$MISSING" ]; then
      echo "[Nexus] Installation des prérequis système ($MISSING )..."
      # shellcheck disable=SC2086
      install_linux_pkgs $MISSING || true
    fi

    # Node.js 20+ / npm pour compiler l'interface web React
    if ! has_cmd npm; then
      echo "[Nexus] Installation automatique de Node.js 20+ / npm..."
      if has_cmd apt-get; then
        install_linux_pkgs ca-certificates curl gnupg || true
        if [ "$(id -u)" -eq 0 ]; then
          curl -fsSL https://deb.nodesource.com/setup_20.x | bash - || true
        elif has_cmd sudo; then
          curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash - || true
        fi
        install_linux_pkgs nodejs || install_linux_pkgs nodejs npm || true
      else
        install_linux_pkgs nodejs npm || true
      fi
    fi

    # Ollama (moteur LLM local + embeddings RAG)
    if [ "$SKIP_OLLAMA" -eq 0 ] && ! has_cmd ollama; then
      echo "[Nexus] Installation automatique d'Ollama..."
      curl -fsSL https://ollama.com/install.sh | sh
    fi

  elif [ "$OS_NAME" = "Darwin" ]; then
    if has_cmd brew; then
      has_cmd git || brew install git
      has_cmd python3 || brew install python
      has_cmd npm || brew install node
      if [ "$SKIP_OLLAMA" -eq 0 ] && ! has_cmd ollama; then
        echo "[Nexus] Installation automatique d'Ollama via Homebrew..."
        brew install ollama
      fi
    else
      if [ "$SKIP_OLLAMA" -eq 0 ] && ! has_cmd ollama; then
        echo "⚠️  Homebrew introuvable : installez Ollama depuis https://ollama.com/download" >&2
      fi
    fi
  fi
}

need_cmd() {
  if ! has_cmd "$1"; then
    echo "❌ Prérequis manquant : $1" >&2
    exit 1
  fi
}

ensure_system_prereqs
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
