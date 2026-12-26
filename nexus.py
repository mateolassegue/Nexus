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
CONTAINER_PORTS: List[int] = [8000, 8080, 8088, 8888, 3000, 5000, 9000, 8001, 8002, 80]


def is_colab_or_container() -> bool:
    """Détecte un runtime Google Colab ou conteneur Docker où le port 8000 est prioritaire sur 80."""
    if os.environ.get("COLAB_RELEASE_TAG") or os.environ.get("COLAB_GPU") or Path("/content").is_dir():
        return True
    if Path("/.dockerenv").is_file():
        return True
    return False


def detect_tier_summary(ram_total: float, ram_avail: float, gpu_name: str, vram_total: float, vram_free: float) -> Dict[str, object]:
    """Calcule le palier matériel T1..T10 cohérent avec backend/app/data/ecosystem_presets.py."""
    is_apple_unified = (platform.system() == "Darwin" and vram_total <= 0)
    reserve_os = min(8.0, max(2.0, ram_total * 0.18))

    if vram_total > 0 and not is_apple_unified:
        # GPU dédié NVIDIA : la capacité rapide et le nombre de modèles chauds dépendent de la VRAM GPU
        if vram_total >= 90.0:
            return {"id": "T10", "name": "Station IA Pro (~10 000 €)", "boss": "qwen3:30b-a3b", "embed": "bge-m3", "max_models": 5, "ref_gb": round(max(0.0, vram_free - 0.5), 1), "ref_kind": "VRAM GPU"}
        if vram_total >= 64.0:
            return {"id": "T9", "name": "Serveur IA 96 – 128 Go", "boss": "mistral-small:24b", "embed": "bge-m3", "max_models": 4, "ref_gb": round(max(0.0, vram_free - 0.5), 1), "ref_kind": "VRAM GPU"}
        if vram_total >= 32.0:
            return {"id": "T8", "name": "Station Bi-GPU / 48 – 64 Go", "boss": "qwen3.5:9b-q4_K_M", "embed": "bge-m3", "max_models": 3, "ref_gb": round(max(0.0, vram_free - 0.5), 1), "ref_kind": "VRAM GPU"}
        if vram_total >= 19.5:
            return {"id": "T6", "name": "Station GPU 24 Go (L4 / RTX 4090)", "boss": "qwen3.5:9b-q4_K_M", "embed": "bge-m3", "max_models": 2, "ref_gb": round(max(0.0, vram_free - 0.5), 1), "ref_kind": "VRAM GPU"}
        if vram_total >= 14.0:
            return {"id": "T5", "name": "Workstation GPU 16 Go", "boss": "qwen3.5:4b", "embed": "bge-m3", "max_models": 2, "ref_gb": round(max(0.0, vram_free - 0.5), 1), "ref_kind": "VRAM GPU"}
        if vram_total >= 9.5:
            return {"id": "T4", "name": "PC GPU Intermédiaire (12 Go VRAM)", "boss": "qwen3.5:4b", "embed": "nomic-embed-text:latest", "max_models": 2, "ref_gb": round(max(0.0, vram_free - 0.5), 1), "ref_kind": "VRAM GPU"}
        if vram_total >= 6.5:
            return {"id": "T3", "name": "PC GPU Entrée (8 Go VRAM)", "boss": "lfm3:1.7b", "embed": "nomic-embed-text:latest", "max_models": 2, "ref_gb": round(max(0.0, vram_free - 0.5), 1), "ref_kind": "VRAM GPU"}
        return {"id": "T1", "name": "Mini / Edge", "boss": "lfm3:1.7b", "embed": "nomic-embed-text:latest", "max_models": 1, "ref_gb": round(max(0.0, vram_free - 0.5), 1), "ref_kind": "VRAM GPU"}

    usable_ram = round(max(0.0, ram_avail - reserve_os), 1)
    if is_apple_unified:
        usable_ram = round(min(ram_total * 0.78, usable_ram), 1)
    ref_kind = "mémoire unifiée" if is_apple_unified else "RAM"

    if usable_ram >= 135.0:
        return {"id": "T10", "name": "Station IA Pro", "boss": "qwen3:30b-a3b", "embed": "bge-m3", "max_models": 5, "ref_gb": usable_ram, "ref_kind": ref_kind}
    if usable_ram >= 72.0:
        return {"id": "T9", "name": "Serveur IA 96 – 128 Go", "boss": "mistral-small:24b", "embed": "bge-m3", "max_models": 4, "ref_gb": usable_ram, "ref_kind": ref_kind}
    if usable_ram >= 38.0:
        return {"id": "T8", "name": "Station 48 – 64 Go", "boss": "qwen3.5:9b-q4_K_M", "embed": "bge-m3", "max_models": 3, "ref_gb": usable_ram, "ref_kind": ref_kind}
    if usable_ram >= 22.0 and is_apple_unified:
        return {"id": "T7", "name": "Apple Silicon 32 – 36 Go unifiés", "boss": "qwen3.5:9b-q4_K_M", "embed": "bge-m3", "max_models": 2, "ref_gb": usable_ram, "ref_kind": ref_kind}
    if usable_ram >= 22.0:
        return {"id": "T6", "name": "Station RAM 32+ Go", "boss": "qwen3.5:9b-q4_K_M", "embed": "bge-m3", "max_models": 2, "ref_gb": usable_ram, "ref_kind": ref_kind}
    if usable_ram >= 14.0:
        return {"id": "T5", "name": "Workstation 16+ Go", "boss": "qwen3.5:4b", "embed": "bge-m3", "max_models": 2, "ref_gb": usable_ram, "ref_kind": ref_kind}
    if usable_ram >= 9.5:
        return {"id": "T4", "name": "Intermédiaire 12+ Go", "boss": "qwen3.5:4b", "embed": "nomic-embed-text:latest", "max_models": 2, "ref_gb": usable_ram, "ref_kind": ref_kind}
    if usable_ram >= 6.5:
        return {"id": "T2", "name": "Portable Bureautique (16 Go RAM)", "boss": "lfm3:1.7b", "embed": "nomic-embed-text:latest", "max_models": 1, "ref_gb": usable_ram, "ref_kind": ref_kind}
    return {"id": "T1", "name": "Mini / Edge (8 Go RAM)", "boss": "lfm3:1.7b", "embed": "nomic-embed-text:latest", "max_models": 1, "ref_gb": usable_ram, "ref_kind": ref_kind}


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

def ensure_backend_env(embedding_model: str = "nomic-embed-text:latest") -> Path:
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
        f"EMBEDDING_MODEL={embedding_model}",
        f"NAS_ROOT_PATH={nas_demo}",
        "",
    ])
    env_file.write_text(content, encoding="utf-8")
    print(f"[Nexus] Configuration créée : {env_file} (embeddings={embedding_model})")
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
        # Teste silencieusement si python3 -m venv + ensurepip fonctionne (évite un crash bruyant sur Ubuntu/Colab)
        try:
            subprocess.check_call(
                [sys.executable, "-m", "venv", str(VENV_DIR)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            subprocess.check_call(
                [str(vpy), "-m", "pip", "--version"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            created = True
        except Exception:
            if VENV_DIR.exists():
                shutil.rmtree(VENV_DIR, ignore_errors=True)

        if not created:
            print("[Nexus] Fallback sur virtualenv (compatible Ubuntu/Colab sans python3-venv)...")
            subprocess.check_call([sys.executable, "-m", "pip", "install", "--no-cache-dir", "-q", "virtualenv"])
            subprocess.check_call([sys.executable, "-m", "virtualenv", "-q", str(VENV_DIR)])

    req_file = BACKEND_DIR / "requirements.txt"
    req_hash = hashlib.sha256(req_file.read_bytes()).hexdigest()[:16]
    hash_marker = VENV_DIR / ".requirements_hash"
    if not hash_marker.is_file() or hash_marker.read_text(encoding="utf-8").strip() != req_hash:
        print("[Nexus] Installation des dépendances backend Python (--no-cache-dir)...")
        subprocess.check_call([str(vpy), "-m", "pip", "install", "--no-cache-dir", "-q", "-r", str(req_file)])
        hash_marker.write_text(req_hash, encoding="utf-8")

    return vpy


def ensure_frontend_build(rebuild: bool = False, keep_node_modules: bool = False) -> None:
    """Compile le frontend React dans frontend/dist si absent ou demandé, puis libère l'espace build."""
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

    tmp_npm_cache = Path(os.environ.get("TEMP", "/tmp")) / "nexus-npm-cache"
    node_modules_dir = FRONTEND_DIR / "node_modules"
    installed_now = False
    try:
        if not node_modules_dir.is_dir():
            print("[Nexus] Installation des dépendances frontend (npm, cache temporaire)...")
            install_cmd = (
                [npm_cmd, "ci", "--no-audit", "--no-fund", "--silent", "--cache", str(tmp_npm_cache)]
                if (FRONTEND_DIR / "package-lock.json").is_file()
                else [npm_cmd, "install", "--no-audit", "--no-fund", "--silent", "--cache", str(tmp_npm_cache)]
            )
            subprocess.check_call(install_cmd, cwd=str(FRONTEND_DIR))
            installed_now = True

        print("[Nexus] Compilation de l'interface web Nexus...")
        subprocess.check_call([npm_cmd, "run", "build"], cwd=str(FRONTEND_DIR))
    finally:
        if tmp_npm_cache.exists():
            shutil.rmtree(tmp_npm_cache, ignore_errors=True)
        # Supprime node_modules (~150 Mo) après compilation réussie (dist/ ne pèse que ~1,2 Mo)
        if installed_now and not keep_node_modules and dist_index.is_file() and node_modules_dir.is_dir():
            print("[Nexus] Nettoyage de frontend/node_modules après compilation (gain ~150 Mo disque)...")
            shutil.rmtree(node_modules_dir, ignore_errors=True)


def _parallel_slots_for_tier(tier_id: str) -> int:
    return {
        "T1": 1, "T2": 1,
        "T3": 2, "T4": 2,
        "T5": 4, "T6": 4, "T7": 4,
        "T8": 6, "T9": 8, "T10": 8,
    }.get(tier_id, 2)


def ensure_ollama_running(max_models: int, num_parallel: int = 2) -> bool:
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
    env.setdefault("OLLAMA_KEEP_ALIVE", "10m")
    env.setdefault("OLLAMA_MAX_LOADED_MODELS", str(max_models))
    env.setdefault("OLLAMA_NUM_PARALLEL", str(max(1, int(num_parallel))))
    env.setdefault("OLLAMA_MAX_QUEUE", "64")
    print(f"[Nexus] Démarrage d'Ollama local (MAX_LOADED={max_models}, PARALLEL={num_parallel}, KV=q8_0)...")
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
    p.add_argument("--keep-node-modules", action="store_true", help="Conserver frontend/node_modules après la compilation (dev)")
    p.add_argument("--no-ollama", action="store_true", help="Ne pas démarrer Ollama automatiquement")
    p.add_argument("--open", dest="open_browser", action="store_true", help="Ouvrir le navigateur automatiquement")
    p.add_argument("--check", action="store_true", help="Afficher le diagnostic matériel/réseau et quitter sans démarrer le serveur")
    return p.parse_args()


def main() -> int:
    args = parse_args()

    # 1. Scan dynamique de la machine (2 environnements + palier T1..T10)
    ram_total, ram_avail = detect_ram_gb()
    gpu_name, vram_total, vram_free = detect_gpu_vram_gb()
    disk_total, disk_free = detect_disk_gb()
    lan_ip = detect_lan_ip()

    tier = detect_tier_summary(ram_total, ram_avail, gpu_name, vram_total, vram_free)
    max_models = int(tier["max_models"])
    num_parallel = _parallel_slots_for_tier(str(tier["id"]))
    ref_mem_gb = float(tier["ref_gb"])
    ref_mem_kind = str(tier["ref_kind"])

    # 2. Liste ordonnée de ports (port demandé en priorité, 8000 en priorité dans Colab/Docker, 80 sur LAN)
    candidates: List[int] = []
    if args.port:
        candidates.append(args.port)
    env_port = os.environ.get("NEXUS_PORT", "").strip()
    if env_port.isdigit() and int(env_port) not in candidates:
        candidates.append(int(env_port))
    default_list = CONTAINER_PORTS if is_colab_or_container() else DEFAULT_PORTS
    parsed_list = [int(x.strip()) for x in args.ports.split(",") if x.strip().isdigit()] if args.ports else default_list
    for p in parsed_list:
        if p not in candidates:
            candidates.append(p)

    active_port = select_first_free_port(args.host, candidates)
    access_url = f"http://{lan_ip}" if active_port == 80 else f"http://{lan_ip}:{active_port}"
    local_url = f"http://127.0.0.1" if active_port == 80 else f"http://127.0.0.1:{active_port}"

    print("=" * 68)
    print("  NEXUS — Plateforme IA Locale Autonome")
    print("=" * 68)
    print(f"  Palier détecté               : {tier['id']} · {tier['name']}")
    print(f"  Boss / Embeddings calibrés   : {tier['boss']} · {tier['embed']}")
    print(f"  Env 1 · Mémoire (Modèles IA) : RAM {ram_avail}/{ram_total} Go libre | GPU {gpu_name} ({vram_free}/{vram_total} Go VRAM libre)")
    print(f"          Budget rapide ({ref_mem_kind}) : ~{ref_mem_gb} Go -> {max_models} modèle(s) chaud(s) · {num_parallel} req. simultanées (zéro swap)")
    print(f"  Env 2 · Stockage (IA/Presets): {disk_free}/{disk_total} Go libres sur le disque")
    print(f"  Réseau · IP appareil         : {lan_ip} (port sélectionné : {active_port})")
    print(f"           Accès réseau (LAN)  : {access_url}")
    print(f"           Accès local         : {local_url}")
    print("=" * 68)

    if args.check:
        return 0

    # 3. Auto-configuration & build
    ensure_backend_env(embedding_model=str(tier["embed"]))
    apply_initial_resource_policy(args)
    vpy = ensure_python_venv()
    if not args.skip_build:
        ensure_frontend_build(rebuild=args.rebuild, keep_node_modules=args.keep_node_modules)
    if not args.no_ollama:
        ollama_ok = ensure_ollama_running(max_models, num_parallel=num_parallel)
        print(f"[Nexus] Ollama local : {'en ligne (127.0.0.1:11434)' if ollama_ok else 'non détecté (installez Ollama : https://ollama.com)'}")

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
