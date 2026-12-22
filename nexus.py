#!/usr/bin/env python3
"""Nexus — Lanceur & Déployeur autonome universel (Linux / macOS / Windows / Colab).

Une seule commande (`python3 nexus.py`) pour :
  1. Scanner dynamiquement la machine (RAM libre, VRAM GPU, espace disque).
  2. Préparer automatiquement .env, le venv Python isolé et le build frontend React.
  3. Démarrer Ollama en arrière-plan (si installé) avec un profil mémoire adapté.
  4. Détecter l'IP LAN de l'appareil et choisir automatiquement le premier port libre
     (essaie le port 80 pour un accès direct sur http://<IP>, puis bascule sur une
     liste ordonnée de ports de secours si occupé ou non privilégié).
  5. Lancer le serveur web unifié (API FastAPI + Frontend compilé).
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from typing import Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = ROOT_DIR / "backend"
FRONTEND_DIR = ROOT_DIR / "frontend"
VENV_DIR = ROOT_DIR / ".venv"
DEFAULT_PORTS: List[int] = [80, 8000, 8080, 8088, 8888, 3000, 5000, 9000, 8001, 8002]


# ---------------------------------------------------------------------------
# Utilitaires système & détection matérielle (100 % stdlib, cross-platform)
# ---------------------------------------------------------------------------

def detect_ram_gb() -> Tuple[float, float]:
    """Retourne (ram_total_gb, ram_available_gb)."""
    system = platform.system()
    if os.name == "nt":
        try:
            class _MEM(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            st = _MEM()
            st.dwLength = ctypes.sizeof(_MEM)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return (
                    round(st.ullTotalPhys / (1024 ** 3), 1),
                    round(st.ullAvailPhys / (1024 ** 3), 1),
                )
        except Exception:
            pass
    if system == "Darwin":
        try:
            total = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=2).strip())
            total_gb = round(total / (1024 ** 3), 1)
            return total_gb, round(total_gb * 0.7, 1)
        except Exception:
            pass
    try:
        info: Dict[str, int] = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if ":" in line:
                    k, v = line.split(":", 1)
                    parts = v.strip().split()
                    if parts and parts[0].isdigit():
                        info[k.strip()] = int(parts[0])
        total_gb = round(info.get("MemTotal", 0) / (1024 ** 2), 1)
        avail_gb = round(info.get("MemAvailable", info.get("MemFree", 0)) / (1024 ** 2), 1)
        return total_gb, avail_gb
    except Exception:
        return 16.0, 10.0


def detect_gpu_vram_gb() -> Tuple[str, float, float]:
    """Retourne (gpu_name, vram_total_gb, vram_free_gb)."""
    if shutil.which("nvidia-smi"):
        try:
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
                text=True,
                timeout=3,
                stderr=subprocess.DEVNULL,
            ).strip()
            if out:
                parts = [p.strip() for p in out.splitlines()[0].split(",")]
                if len(parts) >= 3:
                    return (
                        parts[0],
                        round(float(parts[1]) / 1024.0, 1),
                        round(float(parts[2]) / 1024.0, 1),
                    )
        except Exception:
            pass
    if platform.system() == "Darwin":
        try:
            chip = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True, timeout=2).strip()
            return f"{chip} (Metal unifiée)", 0.0, 0.0
        except Exception:
            pass
    return "CPU uniquement", 0.0, 0.0


def detect_disk_gb() -> Tuple[float, float]:
    """Retourne (disk_total_gb, disk_free_gb)."""
    du = shutil.disk_usage(ROOT_DIR)
    return round(du.total / (1024 ** 3), 1), round(du.free / (1024 ** 3), 1)


def detect_lan_ip() -> str:
    """Détecte l'adresse IP LAN de l'appareil."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    try:
        return socket.gethostbyname(socket.gethostname())
    except Exception:
        return "127.0.0.1"


def is_port_free(host: str, port: int) -> bool:
    """Vérifie qu'un port est libre ET bindable par l'utilisateur courant."""
    # 1) Vérifie qu'aucun service ne répond déjà en loopback sur ce port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.25)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            return False
    # 2) Tente un vrai bind sur l'interface cible (détecte aussi PermissionError sur port 80)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def select_first_free_port(host: str, candidates: List[int]) -> int:
    """Parcourt la liste ordonnée des ports et retourne le premier libre."""
    for port in candidates:
        if 1 <= port <= 65535 and is_port_free(host, port):
            return port
    # Ultime recours : port éphémère attribué par l'OS
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


# ---------------------------------------------------------------------------
# Préparation de l'environnement (.env, venv, frontend, Ollama)
# ---------------------------------------------------------------------------

def ensure_backend_env() -> Path:
    """Crée backend/.env avec des secrets uniques et une config locale prête à l'emploi."""
    env_file = BACKEND_DIR / ".env"
    if env_file.is_file():
        return env_file

    secret_key = secrets.token_hex(32)
    fernet_key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
    nas_demo = (ROOT_DIR / "data" / "nas-demo").resolve()

    content = "\n".join([
        "# Généré automatiquement par nexus.py (mode autonome vierge : 0 IA, 0 chaîne au départ)",
        "APP_ENV=development",
        "DEMO_MODE=true",
        "SEED_DEMO_DATA=true",
        "CLEAN_START=true",
        f"SECRET_KEY={secret_key}",
        f"ENCRYPTION_KEY={fernet_key}",
        "COOKIE_SECURE=false",
        "DATABASE_URL=sqlite:///./data/tekhnica.db",
        "EMBEDDING_ENDPOINT=http://127.0.0.1:11434/v1",
        "EMBEDDING_MODEL=nomic-embed-text:latest",
        f"NAS_ROOT_PATH={nas_demo}",
        "",
    ])
    env_file.write_text(content, encoding="utf-8")
    print(f"[Nexus] Configuration créée : {env_file}")
    return env_file


def apply_initial_resource_policy(args: argparse.Namespace) -> None:
    """Persiste les réglages initiaux des 2 environnements si passés en CLI."""
    if not any([args.memory_mode, args.memory_limit, args.storage_mode, args.storage_limit]):
        return
    policy_file = BACKEND_DIR / "data" / "resource_policy.json"
    policy: Dict[str, object] = {
        "memory": {"mode": "auto", "manual_limit_gb": None, "reserve_os_gb": None},
        "storage": {"mode": "auto", "manual_limit_gb": None, "reserve_os_gb": None},
    }
    if policy_file.is_file():
        try:
            policy.update(json.loads(policy_file.read_text(encoding="utf-8")))
        except Exception:
            pass

    mem = dict(policy["memory"])  # type: ignore[arg-type]
    if args.memory_mode:
        mem["mode"] = args.memory_mode
    if args.memory_limit is not None:
        mem["mode"] = "manual"
        mem["manual_limit_gb"] = round(max(1.0, float(args.memory_limit)), 2)
    elif args.memory_mode == "auto":
        mem["manual_limit_gb"] = None
    policy["memory"] = mem

    st = dict(policy["storage"])  # type: ignore[arg-type]
    if args.storage_mode:
        st["mode"] = args.storage_mode
    if args.storage_limit is not None:
        st["mode"] = "manual"
        st["manual_limit_gb"] = round(max(1.0, float(args.storage_limit)), 2)
    elif args.storage_mode == "auto":
        st["manual_limit_gb"] = None
    policy["storage"] = st

    policy_file.parent.mkdir(parents=True, exist_ok=True)
    policy_file.write_text(json.dumps(policy, ensure_ascii=False, indent=2), encoding="utf-8")


def _venv_python() -> Path:
    if os.name == "nt":
        return VENV_DIR / "Scripts" / "python.exe"
    return VENV_DIR / "bin" / "python"


def ensure_python_venv() -> Path:
    """Crée/synchronise le venv Python isolé (gère venv et fallback virtualenv)."""
    # Si un venv externe valide est déjà actif (ex. /content/venv sur Colab), on peut le réutiliser
    custom_venv = os.environ.get("NEXUS_VENV_PYTHON", "").strip()
    if custom_venv and Path(custom_venv).is_file():
        return Path(custom_venv)

    vpy = _venv_python()
    if not vpy.is_file():
        print(f"[Nexus] Création de l'environnement Python isolé ({VENV_DIR})...")
        created = False
        try:
            subprocess.check_call([sys.executable, "-m", "venv", str(VENV_DIR)])
            # Vérifie que pip est bien disponible dans le venv
            subprocess.check_call([str(vpy), "-m", "pip", "--version"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            created = True
        except Exception:
            if VENV_DIR.exists():
                shutil.rmtree(VENV_DIR, ignore_errors=True)

        if not created:
            print("[Nexus] Fallback sur virtualenv (compatible Ubuntu/Colab sans python3-venv)...")
            subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "virtualenv"])
            subprocess.check_call([sys.executable, "-m", "virtualenv", "-q", str(VENV_DIR)])

    req_file = BACKEND_DIR / "requirements.txt"
    req_hash = hashlib.sha256(req_file.read_bytes()).hexdigest()[:16]
    hash_marker = VENV_DIR / ".requirements_hash"
    if not hash_marker.is_file() or hash_marker.read_text(encoding="utf-8").strip() != req_hash:
        print("[Nexus] Installation des dépendances backend Python...")
        subprocess.check_call([str(vpy), "-m", "pip", "install", "-q", "-r", str(req_file)])
        hash_marker.write_text(req_hash, encoding="utf-8")

    return vpy


def ensure_frontend_build(rebuild: bool = False) -> None:
    """Compile le frontend React dans frontend/dist si absent ou demandé."""
    dist_index = FRONTEND_DIR / "dist" / "index.html"
    if dist_index.is_file() and not rebuild:
        return

    npm_cmd = shutil.which("npm.cmd") if os.name == "nt" else shutil.which("npm")
    if not npm_cmd:
        if dist_index.is_file():
            return
        print("[Nexus] ATTENTION : Node.js / npm introuvable — impossible de compiler le frontend.")
        print("        Installez Node.js 20+ (https://nodejs.org) puis relancez `python3 nexus.py`.")
        return

    if not (FRONTEND_DIR / "node_modules").is_dir():
        print("[Nexus] Installation des dépendances frontend (npm)...")
        subprocess.check_call([npm_cmd, "install", "--no-audit", "--no-fund", "--silent"], cwd=str(FRONTEND_DIR))

    print("[Nexus] Compilation de l'interface web Nexus...")
    subprocess.check_call([npm_cmd, "run", "build"], cwd=str(FRONTEND_DIR))


def ensure_ollama_running(max_models: int) -> bool:
    """Démarre Ollama en arrière-plan si installé et pas encore lancé."""
    if not shutil.which("ollama"):
        return False
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=1.5) as resp:
            if resp.status == 200:
                return True
    except Exception:
        pass

    env = os.environ.copy()
    env.setdefault("OLLAMA_FLASH_ATTENTION", "1")
    env.setdefault("OLLAMA_KV_CACHE_TYPE", "q8_0")
    env.setdefault("OLLAMA_MAX_LOADED_MODELS", str(max_models))
    print(f"[Nexus] Démarrage d'Ollama local (OLLAMA_MAX_LOADED_MODELS={max_models})...")
    log_path = Path(os.environ.get("TEMP", "/tmp")) / "nexus-ollama.log"
    with open(log_path, "ab") as log_f:
        subprocess.Popen(
            ["ollama", "serve"],
            stdout=log_f,
            stderr=log_f,
            env=env,
            start_new_session=(os.name != "nt"),
        )
    for _ in range(10):
        time.sleep(0.5)
        try:
            with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            continue
    return False


# ---------------------------------------------------------------------------
# Point d'entrée principal
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Nexus — Installation & déploiement autonome universel (IP auto + port libre + 2 environnements dynamiques)"
    )
    p.add_argument("--host", default="0.0.0.0", help="Interface d'écoute (défaut: 0.0.0.0 = accessible via l'IP de l'appareil)")
    p.add_argument("--port", type=int, default=None, help="Port prioritaire (essayé avant la liste de secours)")
    p.add_argument(
        "--ports",
        default=os.environ.get("NEXUS_PORTS", ""),
        help="Liste ordonnée de ports de secours séparés par des virgules (défaut: 80,8000,8080,8088,8888,3000,5000,9000,8001,8002)",
    )
    p.add_argument("--memory-mode", choices=["auto", "manual"], default=None, help="Mode Environnement 1 Mémoire RAM/VRAM")
    p.add_argument("--memory-limit", type=float, default=None, help="Plafond manuel mémoire IA en Go")
    p.add_argument("--storage-mode", choices=["auto", "manual"], default=None, help="Mode Environnement 2 Stockage IA/Presets")
    p.add_argument("--storage-limit", type=float, default=None, help="Quota manuel stockage en Go")
    p.add_argument("--skip-build", action="store_true", help="Ne pas compiler le frontend")
    p.add_argument("--rebuild", action="store_true", help="Forcer la recompilation du frontend")
    p.add_argument("--no-ollama", action="store_true", help="Ne pas démarrer Ollama automatiquement")
    p.add_argument("--open", dest="open_browser", action="store_true", help="Ouvrir le navigateur automatiquement")
    p.add_argument("--check", action="store_true", help="Afficher le diagnostic matériel/réseau et quitter sans démarrer le serveur")
    return p.parse_args()


def main() -> int:
    args = parse_args()

    # 1. Scan dynamique de la machine (2 environnements)
    ram_total, ram_avail = detect_ram_gb()
    gpu_name, vram_total, vram_free = detect_gpu_vram_gb()
    disk_total, disk_free = detect_disk_gb()
    lan_ip = detect_lan_ip()

    dynamic_mem = round(vram_free + max(0.0, ram_avail - min(8.0, max(2.0, ram_total * 0.18))), 1)
    max_models = 5 if dynamic_mem >= 48 else (3 if dynamic_mem >= 24 else (2 if dynamic_mem >= 12 else 1))

    # 2. Liste ordonnée de ports (port demandé en priorité, puis liste de secours)
    candidates: List[int] = []
    if args.port:
        candidates.append(args.port)
    env_port = os.environ.get("NEXUS_PORT", "").strip()
    if env_port.isdigit() and int(env_port) not in candidates:
        candidates.append(int(env_port))
    parsed_list = [int(x.strip()) for x in args.ports.split(",") if x.strip().isdigit()] if args.ports else DEFAULT_PORTS
    for p in parsed_list:
        if p not in candidates:
            candidates.append(p)

    active_port = select_first_free_port(args.host, candidates)
    access_url = f"http://{lan_ip}" if active_port == 80 else f"http://{lan_ip}:{active_port}"
    local_url = f"http://127.0.0.1" if active_port == 80 else f"http://127.0.0.1:{active_port}"

    print("=" * 68)
    print("  NEXUS — Plateforme IA Locale Autonome")
    print("=" * 68)
    print(f"  Env 1 · Mémoire (Modèles IA) : RAM {ram_avail}/{ram_total} Go libre | GPU {gpu_name} ({vram_free}/{vram_total} Go VRAM libre)")
    print(f"          Budget dynamique     : ~{dynamic_mem} Go dispos -> {max_models} modèle(s) chaud(s) recommandé(s)")
    print(f"  Env 2 · Stockage (IA/Presets): {disk_free}/{disk_total} Go libres sur le disque")
    print(f"  Réseau · IP appareil         : {lan_ip} (port sélectionné : {active_port})")
    print(f"           Accès réseau (LAN)  : {access_url}")
    print(f"           Accès local         : {local_url}")
    print("=" * 68)

    if args.check:
        return 0

    # 3. Auto-configuration & build
    ensure_backend_env()
    apply_initial_resource_policy(args)
    vpy = ensure_python_venv()
    if not args.skip_build:
        ensure_frontend_build(rebuild=args.rebuild)
    if not args.no_ollama:
        ollama_ok = ensure_ollama_running(max_models)
        print(f"[Nexus] Ollama local : {'en ligne (127.0.0.1:11434)' if ollama_ok else 'non détecté (mode démo/connecteur distant)'}")

    # 4. Lancement du serveur web unifié (API + Frontend compilé)
    env = os.environ.copy()
    env["NEXUS_ACTIVE_PORT"] = str(active_port)
    env["NEXUS_LAN_IP"] = lan_ip
    env["NEXUS_PORT_CANDIDATES"] = ",".join(str(p) for p in candidates)

    if args.open_browser:
        def _open_later() -> None:
            time.sleep(2.5)
            webbrowser.open(local_url)
        import threading
        threading.Thread(target=_open_later, daemon=True).start()

    print(f"\n🚀 Nexus démarré → {access_url}  (API docs : {access_url}/docs)\n")
    cmd = [
        str(vpy),
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        args.host,
        "--port",
        str(active_port),
    ]
    return subprocess.call(cmd, cwd=str(BACKEND_DIR), env=env)


if __name__ == "__main__":
    raise SystemExit(main())
