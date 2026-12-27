"""Gestionnaire dynamique des 2 environnements de ressources Nexus.

Environnement 1 — Mémoire vive (RAM) & VRAM GPU :
  Dédié à l'exécution des modèles IA locaux (Ollama / llama.cpp / MLX / vLLM).
  Scanne en temps réel la mémoire occupée par les autres programmes de la machine
  pour calculer un plafond dynamique sûr (`auto`) ou appliquer un plafond utilisateur (`manual`).

Environnement 2 — Stockage disque :
  Dédié à la mémoire des IA (RAG, Coffre-fort / Vaults, archives NAS), aux presets
  d'agents & chaînes d'agents, ainsi qu'aux poids des modèles locaux.
  Scanne l'espace disque disponible et applique le mode `auto` (dynamique) ou `manual` (quota Go).
"""

from __future__ import annotations

import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import threading
from typing import Any, Dict, List, Literal, Optional
from sqlalchemy.orm import Session

from app.config import get_settings
from app.data.ecosystem_presets import detect_hardware_tier
from app.data.enterprise_library import ENTERPRISE_CHAIN_TEMPLATES, MODEL_LIBRARY
from app.models import AgentChain, Preset
from app.services.vault_service import count_all_vault_files

DEFAULT_PORT_CANDIDATES: List[int] = [80, 8000, 8080, 8088, 8888, 3000, 5000, 9000, 8001, 8002]

_POLICY_LOCK = threading.Lock()


def _policy_path() -> Path:
    settings = get_settings()
    return Path(settings.resource_policy_path)


def _default_policy() -> Dict[str, Any]:
    return {
        "memory": {
            "mode": "auto",  # "auto" (dynamique max) | "manual" (plafond Go)
            "manual_limit_gb": None,
            "reserve_os_gb": None,  # None => calcul adaptatif
        },
        "storage": {
            "mode": "auto",  # "auto" (dynamique max) | "manual" (quota Go)
            "manual_limit_gb": None,
            "reserve_os_gb": None,  # None => calcul adaptatif
        },
        "orchestrator": {
            "mode": "auto",  # "auto" (Boss Élastique) | "manual" (Modèle figé)
            "model": None,
            "nominal_model": None,
            "configured_at": None,
            "last_scaled_at": None,
            "scale_reason": None,
        },
        "updated_at": None,
    }


def load_resource_policy() -> Dict[str, Any]:
    """Charge la politique persistée (ou renvoie les valeurs auto par défaut)."""
    path = _policy_path()
    with _POLICY_LOCK:
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                base = _default_policy()
                for section in ("memory", "storage", "orchestrator"):
                    if isinstance(raw.get(section), dict):
                        base[section].update(raw[section])
                base["updated_at"] = raw.get("updated_at")
                return base
            except Exception:
                pass
    return _default_policy()


def get_orchestrator_config() -> Dict[str, Any]:
    """Retourne la configuration complète de l'Orchestrateur (mode, modèle actif, nominal, hystérésis)."""
    policy = load_resource_policy()
    orch = dict(policy.get("orchestrator") or {})
    return {
        "mode": orch.get("mode") if orch.get("mode") in ("auto", "manual") else "auto",
        "model": str(orch["model"]).strip() if orch.get("model") else None,
        "nominal_model": str(orch["nominal_model"]).strip() if orch.get("nominal_model") else None,
        "configured_at": orch.get("configured_at"),
        "last_scaled_at": orch.get("last_scaled_at"),
        "scale_reason": orch.get("scale_reason"),
    }


def get_configured_orchestrator() -> Optional[str]:
    """Retourne le modèle IA actif choisi pour l'Orchestrateur, ou None si pas encore configuré."""
    return get_orchestrator_config()["model"]


def set_configured_orchestrator(
    model: Optional[str],
    mode: Optional[Literal["auto", "manual"]] = None,
    nominal_model: Optional[str] = None,
    scale_reason: Optional[str] = None,
    scaled: bool = False,
) -> Dict[str, Any]:
    """Persiste (ou réinitialise) la configuration de l'Orchestrateur (mode élastique ou manuel)."""
    policy = load_resource_policy()
    cur = dict(policy.get("orchestrator") or {})
    clean = model.strip() if model else None
    now_iso = datetime.now(timezone.utc).isoformat()

    if clean is None:
        policy["orchestrator"] = {
            "mode": mode or cur.get("mode") or "auto",
            "model": None,
            "nominal_model": None,
            "configured_at": None,
            "last_scaled_at": None,
            "scale_reason": None,
        }
    else:
        eff_mode = mode or cur.get("mode") or "auto"
        eff_nominal = (
            nominal_model.strip()
            if nominal_model
            else (cur.get("nominal_model") if scaled and cur.get("nominal_model") else clean)
        )
        policy["orchestrator"] = {
            "mode": eff_mode,
            "model": clean,
            "nominal_model": eff_nominal,
            "configured_at": cur.get("configured_at") or now_iso,
            "last_scaled_at": now_iso if scaled else cur.get("last_scaled_at"),
            "scale_reason": scale_reason if scaled else None,
        }

    policy["updated_at"] = now_iso
    path = _policy_path()
    with _POLICY_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(policy, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    return policy


def save_resource_policy(
    memory_mode: Optional[Literal["auto", "manual"]] = None,
    memory_manual_limit_gb: Optional[float] = None,
    memory_reserve_os_gb: Optional[float] = None,
    storage_mode: Optional[Literal["auto", "manual"]] = None,
    storage_manual_limit_gb: Optional[float] = None,
    storage_reserve_os_gb: Optional[float] = None,
) -> Dict[str, Any]:
    """Met à jour et persiste la politique des 2 environnements."""
    policy = load_resource_policy()

    if memory_mode is not None:
        policy["memory"]["mode"] = memory_mode
    if memory_manual_limit_gb is not None:
        policy["memory"]["manual_limit_gb"] = round(max(1.0, float(memory_manual_limit_gb)), 2)
    elif memory_mode == "auto":
        policy["memory"]["manual_limit_gb"] = None
    if memory_reserve_os_gb is not None:
        policy["memory"]["reserve_os_gb"] = round(max(0.5, float(memory_reserve_os_gb)), 2)

    if storage_mode is not None:
        policy["storage"]["mode"] = storage_mode
    if storage_manual_limit_gb is not None:
        policy["storage"]["manual_limit_gb"] = round(max(1.0, float(storage_manual_limit_gb)), 2)
    elif storage_mode == "auto":
        policy["storage"]["manual_limit_gb"] = None
    if storage_reserve_os_gb is not None:
        policy["storage"]["reserve_os_gb"] = round(max(1.0, float(storage_reserve_os_gb)), 2)

    policy["updated_at"] = datetime.now(timezone.utc).isoformat()

    path = _policy_path()
    with _POLICY_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(policy, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    return policy


def read_system_ram() -> Dict[str, float]:
    """Lit la RAM système réelle (Windows / macOS / Linux)."""
    system = platform.system()
    if os.name == "nt":
        try:
            class _MEMORYSTATUSEX(ctypes.Structure):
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

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                total_gb = round(stat.ullTotalPhys / (1024 ** 3), 2)
                avail_gb = round(stat.ullAvailPhys / (1024 ** 3), 2)
                return {
                    "total_gb": total_gb,
                    "used_gb": round(max(0.0, total_gb - avail_gb), 2),
                    "free_gb": avail_gb,
                }
        except Exception:
            pass

    if system == "Darwin":
        try:
            total_bytes = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=2).strip())
            total_gb = round(total_bytes / (1024 ** 3), 2)
            vm_out = subprocess.check_output(["vm_stat"], text=True, timeout=2)
            page_size = 16384
            free_pages = 0
            for line in vm_out.splitlines():
                if "page size of" in line:
                    for tok in line.split():
                        if tok.isdigit():
                            page_size = int(tok)
                            break
                elif line.startswith(("Pages free:", "Pages inactive:", "Pages speculative:")):
                    val = line.split(":", 1)[1].strip().rstrip(".")
                    if val.isdigit():
                        free_pages += int(val)
            avail_gb = round(min(total_gb, (free_pages * page_size) / (1024 ** 3)), 2)
            return {
                "total_gb": total_gb,
                "used_gb": round(max(0.0, total_gb - avail_gb), 2),
                "free_gb": avail_gb,
            }
        except Exception:
            pass

    try:
        meminfo: Dict[str, int] = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                parts = v.strip().split()
                if parts and parts[0].isdigit():
                    meminfo[k.strip()] = int(parts[0])
        total_gb = round(meminfo.get("MemTotal", 0) / (1024 ** 2), 2)
        avail_kb = meminfo.get("MemAvailable", meminfo.get("MemFree", 0))
        avail_gb = round(avail_kb / (1024 ** 2), 2)
        return {
            "total_gb": total_gb,
            "used_gb": round(max(0.0, total_gb - avail_gb), 2),
            "free_gb": avail_gb,
        }
    except Exception:
        return {"total_gb": 16.0, "used_gb": 4.0, "free_gb": 12.0}


def read_nvidia_gpus() -> List[Dict[str, Any]]:
    """Lit les métriques réelles GPU NVIDIA via nvidia-smi."""
    if not shutil.which("nvidia-smi"):
        return []
    cmd = [
        "nvidia-smi",
        "--query-gpu=index,name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,power.draw,power.limit",
        "--format=csv,noheader,nounits",
    ]
    try:
        out = subprocess.check_output(cmd, text=True, timeout=3.0, stderr=subprocess.DEVNULL)
    except Exception:
        return []

    gpus: List[Dict[str, Any]] = []
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 7:
            continue
        try:
            total_mib = float(parts[2])
            used_mib = float(parts[3])
            free_mib = float(parts[4])
            power_draw = float(parts[7]) if len(parts) > 7 and parts[7] not in ("[N/A]", "N/A", "") else None
            power_limit = float(parts[8]) if len(parts) > 8 and parts[8] not in ("[N/A]", "N/A", "") else None
            gpus.append({
                "index": int(parts[0]),
                "name": parts[1],
                "vram_total_gb": round(total_mib / 1024.0, 2),
                "vram_used_gb": round(used_mib / 1024.0, 2),
                "vram_free_gb": round(free_mib / 1024.0, 2),
                "utilization_pct": int(float(parts[5])),
                "temperature_c": int(float(parts[6])),
                "power_w": round(power_draw, 1) if power_draw is not None else None,
                "power_limit_w": round(power_limit, 1) if power_limit is not None else None,
            })
        except ValueError:
            continue
    return gpus


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    try:
        for entry in path.rglob("*"):
            if entry.is_file():
                try:
                    total += entry.stat().st_size
                except OSError:
                    continue
    except OSError:
        pass
    return total


def _detect_ollama_models_dir_bytes() -> int:
    """Scanne la taille réelle des poids Ollama sur disque (utile même quand Ollama est hors ligne)."""
    candidates: List[Path] = []
    env_dir = os.environ.get("OLLAMA_MODELS", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.extend([
        Path.home() / ".ollama" / "models",
        Path("/usr/share/ollama/.ollama/models"),
        Path("/root/.ollama/models"),
    ])
    seen: set[str] = set()
    for p in candidates:
        try:
            key = str(p.resolve())
        except OSError:
            continue
        if key in seen or not p.exists() or not p.is_dir():
            continue
        seen.add(key)
        sz = _dir_size_bytes(p)
        if sz > 0:
            return sz
    return 0


def _detect_nexus_app_bytes() -> int:
    """Mesure l'empreinte réelle du runtime Nexus (.venv, frontend/dist, node_modules, backend)."""
    repo_root = Path(__file__).resolve().parents[3]
    total = 0
    for rel in (".venv", "frontend/dist", "frontend/node_modules"):
        total += _dir_size_bytes(repo_root / rel)
    return total


def check_disk_quota_for_model(
    db: Session,
    model_name: str,
    installed_raw: Optional[List[Dict[str, Any]]] = None,
    running_raw: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Vérifie si un modèle à télécharger respecte le quota disque configuré (Env 2)."""
    installed = installed_raw or []
    installed_names = {m.get("name") for m in installed if m.get("name")}
    if model_name in installed_names or any(n.startswith(f"{model_name}:") for n in installed_names):
        return {"allowed": True, "already_installed": True, "required_gb": 0.0, "remaining_gb": 0.0}

    gpus = read_nvidia_gpus()
    ram = read_system_ram()
    res = evaluate_resources(db, gpus, ram, installed, running_raw or [])
    st = res["storage_env"]
    req_gb = estimate_model_size_gb(model_name, installed)
    rem_gb = float(st["remaining_gb"])
    allowed = req_gb <= rem_gb
    return {
        "allowed": allowed,
        "already_installed": False,
        "required_gb": req_gb,
        "remaining_gb": rem_gb,
        "effective_budget_gb": float(st["effective_budget_gb"]),
        "disk_free_gb": float(st["disk_free_gb"]),
        "reason": (
            None
            if allowed
            else (
                f"Quota stockage insuffisant pour {model_name} (~{req_gb:.1f} Go requis, "
                f"{rem_gb:.1f} Go restants dans le budget de {st['effective_budget_gb']:.1f} Go). "
                "Supprimez un modèle inutilisé ou augmentez le quota dans Paramètres → Place & Stockage."
            )
        ),
    }


def detect_lan_ip() -> str:
    """Détecte l'adresse IP LAN principale de l'appareil sans trafic réseau."""
    env_ip = os.environ.get("NEXUS_LAN_IP", "").strip()
    if env_ip:
        return env_ip
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip:
            return ip
    except Exception:
        pass
    return "127.0.0.1"


def get_network_info() -> Dict[str, Any]:
    """Retourne les informations d'accès réseau auto-détectées (IP LAN + port libre)."""
    settings = get_settings()
    lan_ip = detect_lan_ip()
    active_port = settings.active_port
    env_port = os.environ.get("NEXUS_ACTIVE_PORT", "").strip()
    if env_port.isdigit():
        active_port = int(env_port)

    env_candidates = os.environ.get("NEXUS_PORT_CANDIDATES", "").strip()
    if env_candidates:
        candidates = [int(p.strip()) for p in env_candidates.split(",") if p.strip().isdigit()]
    else:
        candidates = list(DEFAULT_PORT_CANDIDATES)

    def _fmt_url(host: str, port: int) -> str:
        return f"http://{host}" if port == 80 else f"http://{host}:{port}"

    from app.services.public_tunnel import get_public_tunnel_status

    tunnel = get_public_tunnel_status()
    access_url = _fmt_url(lan_ip, active_port)
    local_url = _fmt_url("127.0.0.1", active_port)
    public_url = tunnel.get("public_url")

    return {
        "hostname": socket.gethostname(),
        "lan_ip": lan_ip,
        "active_port": active_port,
        "access_url": access_url,
        "local_url": local_url,
        "public_url": public_url,
        "public_tunnel_active": bool(tunnel.get("active")),
        "public_tunnel_managed": bool(tunnel.get("managed")),
        "api_url_lan": f"{access_url}/v1",
        "api_url_local": f"{local_url}/v1",
        "api_url_public": f"{public_url}/v1" if public_url else None,
        "port_candidates": candidates,
        "port_fallback_used": active_port != candidates[0] if candidates else False,
    }


def evaluate_resources(
    db: Session,
    gpus: List[Dict[str, Any]],
    ram: Dict[str, float],
    installed_raw: List[Dict[str, Any]],
    running_raw: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Calcule l'état dynamique complet des 2 environnements Nexus + compatibilité modèles."""
    settings = get_settings()
    policy = load_resource_policy()
    is_apple_unified = (platform.system() == "Darwin" and len(gpus) == 0)

    # --- ENVIRONNEMENT 1 : MÉMOIRE VIVE (RAM) & VRAM GPU (Modèles IA) ---
    gpu_total_gb = round(sum(g["vram_total_gb"] for g in gpus), 2) if gpus else 0.0
    gpu_used_gb = round(sum(g["vram_used_gb"] for g in gpus), 2) if gpus else 0.0
    gpu_free_gb = round(sum(g["vram_free_gb"] for g in gpus), 2) if gpus else 0.0

    # Mémoire actuellement occupée par nos modèles Ollama chargés
    models_vram_gb = round(sum((m.get("size_vram") or 0) for m in running_raw) / (1024 ** 3), 2)
    models_total_loaded_gb = round(sum((m.get("size") or m.get("size_vram") or 0) for m in running_raw) / (1024 ** 3), 2)
    models_ram_gb = round(max(0.0, models_total_loaded_gb - models_vram_gb), 2)

    other_ram_apps_gb = round(max(0.0, ram["used_gb"] - models_ram_gb), 2)
    other_gpu_apps_gb = round(max(0.0, gpu_used_gb - models_vram_gb), 2)
    other_programs_gb = round(other_ram_apps_gb + other_gpu_apps_gb, 2)

    # Marge de sécurité OS/apps en mode dynamique
    default_mem_reserve = round(min(8.0, max(2.0, ram["total_gb"] * 0.18)), 1)
    mem_reserve_gb = (
        float(policy["memory"]["reserve_os_gb"])
        if policy["memory"].get("reserve_os_gb") is not None
        else default_mem_reserve
    )

    if is_apple_unified:
        # Sur Apple Silicon, RAM et GPU partagent la même mémoire unifiée (pas d'addition)
        physical_total_gb = ram["total_gb"]
        usable_ram_for_ai = max(0.0, ram["free_gb"] + models_total_loaded_gb - mem_reserve_gb)
        dynamic_max_mem_gb = round(min(ram["total_gb"] * (settings.ram_ceiling_pct / 100.0), usable_ram_for_ai), 2)
        gpu_headroom_gb = dynamic_max_mem_gb
    else:
        physical_total_gb = round(gpu_total_gb + ram["total_gb"], 2)
        usable_gpu_for_ai = max(0.0, gpu_free_gb + models_vram_gb - (0.5 if gpu_total_gb > 0 else 0.0))
        usable_ram_for_ai = max(0.0, ram["free_gb"] + models_ram_gb - mem_reserve_gb)
        dynamic_max_mem_gb = round(usable_gpu_for_ai + usable_ram_for_ai, 2)
        gpu_headroom_gb = round(max(0.0, usable_gpu_for_ai - models_vram_gb), 2)

    mem_mode = policy["memory"].get("mode", "auto")
    mem_manual = policy["memory"].get("manual_limit_gb")
    if mem_mode == "manual" and mem_manual is not None:
        effective_mem_budget_gb = round(min(float(mem_manual), dynamic_max_mem_gb), 2)
        mem_capped_by_live_load = float(mem_manual) > dynamic_max_mem_gb
    else:
        mem_mode = "auto"
        effective_mem_budget_gb = dynamic_max_mem_gb
        mem_capped_by_live_load = False

    mem_headroom_gb = round(max(0.0, effective_mem_budget_gb - models_total_loaded_gb), 2)
    mem_budget_used_pct = round(
        min(100.0, (models_total_loaded_gb / max(0.1, effective_mem_budget_gb)) * 100.0),
        1,
    ) if effective_mem_budget_gb > 0 else 100.0

    # Nombre recommandé de modèles chauds selon le budget dynamique temps réel
    if effective_mem_budget_gb >= 48:
        rec_max_models = 5
    elif effective_mem_budget_gb >= 24:
        rec_max_models = 3
    elif effective_mem_budget_gb >= 12:
        rec_max_models = 2
    else:
        rec_max_models = 1

    # --- ENVIRONNEMENT 2 : STOCKAGE DISQUE (Mémoire IA + Presets & Chaînes + Modèles) ---
    disk_total_gb = 0.0
    disk_used_gb = 0.0
    disk_free_gb = 0.0
    try:
        du = shutil.disk_usage(os.getcwd())
        disk_total_gb = round(du.total / (1024 ** 3), 2)
        disk_used_gb = round(du.used / (1024 ** 3), 2)
        disk_free_gb = round(du.free / (1024 ** 3), 2)
    except Exception:
        pass

    # Mesure précise des sous-espaces Nexus (modèles, mémoire IA, presets/DB et empreinte runtime)
    rag_bytes = _dir_size_bytes(Path("./data/rag_index"))
    vault_bytes = _dir_size_bytes(Path("./data/vaults")) + _dir_size_bytes(Path("../data/vaults"))
    nas_path = Path(settings.nas_root_path)
    nas_bytes = _dir_size_bytes(nas_path) if nas_path.exists() else 0
    ai_memory_bytes = rag_bytes + vault_bytes + nas_bytes

    db_bytes = _dir_size_bytes(Path("./data/tekhnica.db"))
    presets_lib_bytes = _dir_size_bytes(Path(__file__).resolve().parents[1] / "data" / "enterprise_library.py")
    presets_chains_bytes = db_bytes + presets_lib_bytes

    models_disk_bytes = sum(int(m.get("size") or 0) for m in installed_raw)
    if models_disk_bytes == 0:
        models_disk_bytes = _detect_ollama_models_dir_bytes()
    app_runtime_bytes = _detect_nexus_app_bytes()

    ai_memory_gb = round(ai_memory_bytes / (1024 ** 3), 4)
    presets_chains_gb = round(presets_chains_bytes / (1024 ** 3), 4)
    app_runtime_gb = round(app_runtime_bytes / (1024 ** 3), 3)
    models_disk_gb = round(models_disk_bytes / (1024 ** 3), 2)
    nexus_disk_total_gb = round((ai_memory_bytes + presets_chains_bytes + models_disk_bytes + app_runtime_bytes) / (1024 ** 3), 3)
    other_disk_used_gb = round(max(0.0, disk_used_gb - nexus_disk_total_gb), 2)

    default_disk_reserve = round(min(20.0, max(4.0, disk_total_gb * 0.10)), 1)
    disk_reserve_gb = (
        float(policy["storage"]["reserve_os_gb"])
        if policy["storage"].get("reserve_os_gb") is not None
        else default_disk_reserve
    )

    dynamic_max_disk_gb = round(max(0.0, disk_free_gb + nexus_disk_total_gb - disk_reserve_gb), 2)
    disk_mode = policy["storage"].get("mode", "auto")
    disk_manual = policy["storage"].get("manual_limit_gb")
    if disk_mode == "manual" and disk_manual is not None:
        effective_disk_budget_gb = round(min(float(disk_manual), dynamic_max_disk_gb), 2)
        disk_capped_by_free_space = float(disk_manual) > dynamic_max_disk_gb
    else:
        disk_mode = "auto"
        effective_disk_budget_gb = dynamic_max_disk_gb
        disk_capped_by_free_space = False

    disk_remaining_gb = round(max(0.0, effective_disk_budget_gb - nexus_disk_total_gb), 2)
    disk_budget_used_pct = round(
        min(100.0, (nexus_disk_total_gb / max(0.1, effective_disk_budget_gb)) * 100.0),
        1,
    ) if effective_disk_budget_gb > 0 else 100.0

    # Inventaire mémoire IA & presets
    presets_count = db.query(Preset).count()
    chains_count = db.query(AgentChain).count()
    templates_count = len(ENTERPRISE_CHAIN_TEMPLATES)
    vault_files_count = count_all_vault_files()
    nas_files_count = 0
    if nas_path.exists() and nas_path.is_dir():
        try:
            nas_files_count = sum(1 for p in nas_path.rglob("*") if p.is_file())
        except OSError:
            nas_files_count = 0

    # --- COMPATIBILITÉ DYNAMIQUE DES MODÈLES (MODEL_LIBRARY) ---
    installed_names = {m.get("name") for m in installed_raw if m.get("name")}
    running_names = {m.get("name") for m in running_raw if m.get("name")}

    model_compatibility: List[Dict[str, Any]] = []
    for entry in MODEL_LIBRARY:
        mid = entry["id"]
        req_gb = float(entry.get("vram_gb") or 1.0)
        is_inst = mid in installed_names or any(n.startswith(f"{mid}:") for n in installed_names)
        is_loaded = mid in running_names or any(n.startswith(f"{mid}:") for n in running_names)

        fits_budget = req_gb <= effective_mem_budget_gb
        fits_headroom = is_loaded or (req_gb <= mem_headroom_gb)
        fits_disk = is_inst or (req_gb <= disk_remaining_gb)

        if not fits_budget:
            tier = "too_large"
        elif gpu_total_gb > 0 and req_gb <= (gpu_headroom_gb + (req_gb if is_loaded else 0.0)):
            tier = "gpu_optimal"
        elif is_apple_unified and fits_budget:
            tier = "gpu_optimal"
        else:
            tier = "ram_offload"

        model_compatibility.append({
            "id": mid,
            "role": entry.get("role", ""),
            "specialty": entry.get("specialty", ""),
            "required_gb": req_gb,
            "installed": is_inst,
            "loaded": is_loaded,
            "fits_memory_budget": fits_budget,
            "fits_now": fits_headroom,
            "fits_storage": fits_disk,
            "tier": tier,
        })

    hw_tier = detect_hardware_tier(
        effective_budget_gb=effective_mem_budget_gb,
        gpu_total_gb=gpu_total_gb,
        is_unified_memory=is_apple_unified,
    )

    # Sur GPU dédié NVIDIA/AMD, on cale le nombre de modèles chauds sur la VRAM GPU (palier)
    # pour éviter de charger 5 modèles simultanés et déclencher du swap CPU/RAM lent.
    if gpu_total_gb > 0 and not is_apple_unified:
        rec_max_models = int(hw_tier.get("recommended_max_models") or rec_max_models)
        if mem_mode == "manual" and mem_manual is not None and float(mem_manual) < 12.0:
            rec_max_models = 1

    return {
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "policy": policy,
        "network": get_network_info(),
        "hardware_tier": hw_tier,
        "memory_env": {
            "label": "Mémoire vive (RAM) & VRAM — Modèles IA",
            "mode": mem_mode,
            "manual_limit_gb": mem_manual,
            "reserve_os_gb": mem_reserve_gb,
            "physical_total_gb": physical_total_gb,
            "ram_total_gb": ram["total_gb"],
            "ram_used_gb": ram["used_gb"],
            "ram_free_gb": ram["free_gb"],
            "gpu_total_gb": gpu_total_gb,
            "gpu_used_gb": gpu_used_gb,
            "gpu_free_gb": gpu_free_gb,
            "is_unified_memory": is_apple_unified,
            "other_programs_gb": other_programs_gb,
            "models_loaded_gb": models_total_loaded_gb,
            "models_vram_gb": models_vram_gb,
            "models_ram_gb": models_ram_gb,
            "dynamic_max_gb": dynamic_max_mem_gb,
            "effective_budget_gb": effective_mem_budget_gb,
            "headroom_now_gb": mem_headroom_gb,
            "budget_used_pct": mem_budget_used_pct,
            "capped_by_live_load": mem_capped_by_live_load,
            "recommended_max_models": rec_max_models,
        },
        "storage_env": {
            "label": "Stockage — Mémoire IA, Presets & Modèles",
            "mode": disk_mode,
            "manual_limit_gb": disk_manual,
            "reserve_os_gb": disk_reserve_gb,
            "disk_total_gb": disk_total_gb,
            "disk_used_gb": disk_used_gb,
            "disk_free_gb": disk_free_gb,
            "other_disk_used_gb": other_disk_used_gb,
            "nexus_total_gb": nexus_disk_total_gb,
            "breakdown": {
                "models_disk_gb": models_disk_gb,
                "ai_memory_gb": ai_memory_gb,
                "presets_and_chains_gb": presets_chains_gb,
                "app_runtime_gb": app_runtime_gb,
                "ai_memory_mb": round(ai_memory_bytes / (1024 ** 2), 2),
                "presets_and_chains_mb": round(presets_chains_bytes / (1024 ** 2), 2),
                "app_runtime_mb": round(app_runtime_bytes / (1024 ** 2), 1),
            },
            "counts": {
                "models_installed": len(installed_raw),
                "vault_files": vault_files_count,
                "nas_files": nas_files_count,
                "presets": presets_count,
                "enterprise_templates": templates_count,
                "active_chains": chains_count,
            },
            "dynamic_max_gb": dynamic_max_disk_gb,
            "effective_budget_gb": effective_disk_budget_gb,
            "remaining_gb": disk_remaining_gb,
            "budget_used_pct": disk_budget_used_pct,
            "capped_by_free_space": disk_capped_by_free_space,
        },
        "model_compatibility": model_compatibility,
    }


ORCHESTRATOR_PROFILES: List[Dict[str, Any]] = [
    {
        "id": "lfm3:1.7b",
        "tier": "S",
        "perf_score": 66,
        "title": "LFM3 1.7B — Palier S (Ultra-léger)",
        "required_gb": 1.3,
        "summary": "Empreinte minimale (1,3 Go) : idéal sur petite mémoire ou en repli élastique lorsqu'un gros modèle ouvrier occupe le GPU.",
        "strengths": ["Ultra-rapide", "1,3 Go", "Max place ouvriers"],
    },
    {
        "id": "qwen3.5:4b",
        "tier": "M",
        "perf_score": 82,
        "title": "Qwen 3.5 4B — Palier M (Équilibré)",
        "required_gb": 3.3,
        "summary": "Français fluide et routage fiable (3,3 Go) tout en préservant l'essentiel de la VRAM pour vos agents spécialisés.",
        "strengths": ["Français fluide", "3,3 Go", "Très bon ratio perf/VRAM"],
    },
    {
        "id": "qwen3.5:9b-q4_K_M",
        "tier": "L",
        "perf_score": 92,
        "title": "Qwen 3.5 9B — Palier L (Performance)",
        "required_gb": 6.6,
        "summary": "Raisonnement & planification multi-agents avancée (6,6 Go) sur GPU 20+ Go ou Mac 32 Go+.",
        "strengths": ["Planification riche", "6,6 Go", "Idéal GPU 20+ Go"],
    },
    {
        "id": "mistral-small:24b",
        "tier": "XL",
        "perf_score": 97,
        "title": "Mistral Small 24B — Palier XL (Station Pro)",
        "required_gb": 15.0,
        "summary": "Orchestration de très haut niveau en français (15 Go), réservé aux stations ≥ 48 Go de mémoire/VRAM.",
        "strengths": ["Très haute précision FR", "15 Go", "Cluster / 48+ Go"],
    },
]

ELASTIC_UPGRADE_HYSTERESIS_SEC = 120.0


def estimate_model_size_gb(model_name: str, installed_raw: Optional[List[Dict[str, Any]]] = None) -> float:
    """Estime la taille mémoire (Go) d'un modèle depuis Ollama, ORCHESTRATOR_PROFILES ou MODEL_LIBRARY."""
    low = (model_name or "").strip().lower()
    if not low:
        return 0.0
    for m in installed_raw or []:
        n = (m.get("name") or "").lower()
        if n == low or n.startswith(f"{low}:"):
            sz = (m.get("size_vram") or m.get("size") or 0) / (1024 ** 3)
            if sz > 0:
                return round(sz, 2)
    for prof in ORCHESTRATOR_PROFILES:
        if prof["id"].lower() == low:
            return float(prof["required_gb"])
    for entry in MODEL_LIBRARY:
        if entry["id"].lower() == low or low.startswith(f"{entry['id'].lower()}:"):
            return float(entry.get("vram_gb") or 3.0)
    # Heuristique propre par nombre de paramètres dans le nom (ex. ":14b", ":7b", ":32b")
    import re
    m_param = re.search(r"(\d+(?:\.\d+)?)b\b", low)
    if m_param:
        return round(max(0.8, float(m_param.group(1)) * 0.65), 2)
    return 3.5


def _max_worker_label(remaining_gb: float) -> str:
    if remaining_gb >= 18.5:
        return "jusqu'à 30B MoE"
    if remaining_gb >= 14.5:
        return "jusqu'à 24B"
    if remaining_gb >= 9.5:
        return "jusqu'à 14B"
    if remaining_gb >= 6.5:
        return "jusqu'à 9B"
    if remaining_gb >= 3.3:
        return "jusqu'à 4B"
    if remaining_gb >= 1.5:
        return "modèles 1B–3B"
    return "marge serrée"


def score_orchestrator_candidates(
    memory_env: Dict[str, Any],
    storage_env: Dict[str, Any],
    installed_names: set[str],
    running_names: set[str],
    active_workers_gb: float = 0.0,
) -> List[Dict[str, Any]]:
    """Classe les candidats Boss 100 % sur la perf / mémoire disponible (jamais biaisé par l'état installé).

    Règle d'or :
    - Privilégie la VRAM GPU si un GPU dédié est présent (latence minimale).
    - Réserve ~68-80 % de la mémoire aux modèles ouvriers (plafond Boss idéal <= 32 % du budget).
    - Tient compte dynamiquement de la place déjà prise par les modèles ouvriers actifs (`active_workers_gb`).
    """
    eff_budget_gb = float(memory_env["effective_budget_gb"])
    gpu_total_gb = float(memory_env["gpu_total_gb"])
    is_unified = bool(memory_env.get("is_unified_memory"))
    disk_rem_gb = float(storage_env["remaining_gb"])

    if gpu_total_gb > 0 and not is_unified:
        # Budget de référence GPU (VRAM libre + VRAM déjà utilisée par nos modèles - 0.5 Go marge)
        gpu_ref_gb = max(
            0.0,
            float(memory_env["gpu_free_gb"]) + float(memory_env["models_vram_gb"]) - 0.5,
        )
        ref_budget_gb = round(min(eff_budget_gb, gpu_ref_gb), 2)
        ref_kind = "VRAM GPU"
    else:
        ref_budget_gb = round(eff_budget_gb, 2)
        ref_kind = "mémoire unifiée" if is_unified else "RAM"

    scored: List[Dict[str, Any]] = []
    for prof in ORCHESTRATOR_PROFILES:
        mid = prof["id"]
        req = float(prof["required_gb"])
        perf = int(prof["perf_score"])

        is_inst = mid in installed_names or any(n.startswith(f"{mid}:") for n in installed_names)
        is_loaded = mid in running_names or any(n.startswith(f"{mid}:") for n in running_names)

        fits_mem = req <= eff_budget_gb
        fits_gpu_fast = (gpu_total_gb == 0 or is_unified) or (req <= ref_budget_gb)
        fits_disk = is_inst or (req <= disk_rem_gb)

        remaining_for_workers = round(max(0.0, ref_budget_gb - req), 2)
        remaining_after_workers = round(max(0.0, ref_budget_gb - req - active_workers_gb), 2)
        boss_share_pct = round((req / max(0.1, ref_budget_gb)) * 100.0, 1) if ref_budget_gb > 0 else 100.0

        # Calcul du score 100 % perf / mémoire (totalement indépendant de `is_inst`)
        if not fits_mem or not fits_disk:
            rec_score = 0
        else:
            rec_score = float(perf)
            # Pénalité si ne tient pas 100 % en VRAM GPU dédiée
            if not fits_gpu_fast:
                rec_score -= 35.0
            # Pénalité progressive si le Boss prend trop de place par rapport aux ouvriers (> 32 %)
            if boss_share_pct > 32.0:
                rec_score -= (boss_share_pct - 32.0) * 1.15
            # Forte pénalité si les ouvriers actifs ne rentrent plus en parallèle
            if active_workers_gb > 0 and (req + active_workers_gb) > ref_budget_gb:
                rec_score -= 40.0
            # Léger bonus si dans la zone optimale (10% - 32% du budget GPU/mémoire)
            if fits_gpu_fast and 8.0 <= boss_share_pct <= 32.0 and (req + active_workers_gb) <= ref_budget_gb:
                rec_score += 6.0
            rec_score = max(1.0, min(100.0, round(rec_score, 1)))

        scored.append({
            "id": mid,
            "tier": prof["tier"],
            "perf_score": perf,
            "recommendation_score": rec_score,
            "title": prof["title"],
            "required_gb": req,
            "summary": prof["summary"],
            "strengths": prof["strengths"],
            "installed": is_inst,
            "loaded": is_loaded,
            "fits_memory": fits_mem,
            "fits_gpu_fast": fits_gpu_fast,
            "fits_storage": fits_disk,
            "boss_share_pct": boss_share_pct,
            "remaining_for_workers_gb": remaining_for_workers,
            "remaining_after_workers_gb": remaining_after_workers,
            "max_worker_label": _max_worker_label(remaining_for_workers),
            "ref_kind": ref_kind,
            "recommended": False,
        })

    # Désigne le meilleur candidat selon le score pur perf/mémoire
    eligible = [c for c in scored if c["fits_memory"] and c["fits_storage"]]
    best = max(eligible, key=lambda x: (x["recommendation_score"], x["perf_score"])) if eligible else scored[0]
    best["recommended"] = True
    return scored


def evaluate_elastic_boss_action(
    resources_eval: Dict[str, Any],
    installed_raw: List[Dict[str, Any]],
    running_raw: List[Dict[str, Any]],
    required_worker_gb: float = 0.0,
    force_upgrade: bool = False,
) -> Dict[str, Any]:
    """Décide si le Boss Élastique doit rétrograder (immédiat) ou remonter (hystérésis 120s)."""
    cfg = get_orchestrator_config()
    if cfg["mode"] != "auto" or not cfg["model"]:
        return {"action": "none", "reason": "mode_manual_or_unconfigured"}

    current_model = cfg["model"]
    mem = resources_eval["memory_env"]
    st = resources_eval["storage_env"]
    installed_names = {m.get("name") for m in installed_raw if m.get("name")}
    running_names = {m.get("name") for m in running_raw if m.get("name")}

    # Mémoire actuellement occupée par des ouvriers déjà chargés en VRAM (hors Boss)
    loaded_workers_gb = 0.0
    for m in running_raw:
        mname = m.get("name") or ""
        if mname and mname != current_model:
            loaded_workers_gb += float(m.get("size_vram") or m.get("size") or 0) / (1024 ** 3)
    workers_need_gb = round(max(loaded_workers_gb, float(required_worker_gb)), 2)

    gpu_total_gb = float(mem["gpu_total_gb"])
    is_unified = bool(mem.get("is_unified_memory"))
    if gpu_total_gb > 0 and not is_unified:
        ref_budget_gb = min(
            float(mem["effective_budget_gb"]),
            max(0.0, float(mem["gpu_free_gb"]) + float(mem["models_vram_gb"]) - 0.5),
        )
    else:
        ref_budget_gb = float(mem["effective_budget_gb"])

    current_boss_gb = estimate_model_size_gb(current_model, installed_raw)

    # 1. RÉTROGRADATION IMMÉDIATE si Boss + ouvriers dépassent le budget de référence
    if workers_need_gb > 0 and (current_boss_gb + workers_need_gb) > ref_budget_gb:
        candidates = score_orchestrator_candidates(mem, st, installed_names, running_names, active_workers_gb=workers_need_gb)
        lighter = [
            c for c in candidates
            if c["required_gb"] < current_boss_gb and c["fits_memory"] and c["fits_storage"]
        ]
        # Cherche le plus performant qui laisse la place aux ouvriers, sinon le plus léger disponible
        fitting = [c for c in lighter if (c["required_gb"] + workers_need_gb) <= ref_budget_gb]
        target = (
            max(fitting, key=lambda x: x["perf_score"])
            if fitting
            else (min(lighter, key=lambda x: x["required_gb"]) if lighter else None)
        )
        if target and target["id"] != current_model:
            freed = round(current_boss_gb - target["required_gb"], 2)
            return {
                "action": "downgrade",
                "from_model": current_model,
                "to_model": target["id"],
                "freed_gb": freed,
                "workers_need_gb": workers_need_gb,
                "reason": (
                    f"Rétrogradation élastique {current_model} → {target['id']} "
                    f"(+{freed:.1f} Go libérés pour ouvrier de {workers_need_gb:.1f} Go)"
                ),
            }

    # 2. REMONTÉE DIFFÉRÉE (HYSTÉRÉSIS 120s) vers le Boss nominal quand la VRAM est libérée
    nominal = cfg["nominal_model"]
    if not nominal:
        # Calcule le nominal optimal au repos
        cands_idle = score_orchestrator_candidates(mem, st, installed_names, running_names, active_workers_gb=0.0)
        nominal = next((c["id"] for c in cands_idle if c["recommended"]), current_model)

    if nominal and nominal != current_model:
        nominal_gb = estimate_model_size_gb(nominal, installed_raw)
        if (nominal_gb + workers_need_gb) <= ref_budget_gb:
            elapsed_ok = force_upgrade
            if not elapsed_ok:
                last_s = cfg.get("last_scaled_at")
                if not last_s:
                    elapsed_ok = True
                else:
                    try:
                        dt = datetime.fromisoformat(last_s)
                        elapsed_ok = (datetime.now(timezone.utc) - dt).total_seconds() >= ELASTIC_UPGRADE_HYSTERESIS_SEC
                    except Exception:
                        elapsed_ok = True
            if elapsed_ok:
                return {
                    "action": "upgrade",
                    "from_model": current_model,
                    "to_model": nominal,
                    "freed_gb": 0.0,
                    "workers_need_gb": workers_need_gb,
                    "reason": f"Remontée élastique vers le Boss optimal {nominal} (mémoire disponible)",
                }

    return {"action": "none", "reason": "optimal"}


STARTER_INTENTS: List[Dict[str, str]] = [
    {
        "label": "Développement & audit de code",
        "prompt": "Je veux une chaîne pour développer, corriger et auditer du code",
        "pole": "Développement & IT",
    },
    {
        "label": "Support client sur mes documents (RAG)",
        "prompt": "Je veux un support client basé sur mes documents internes",
        "pole": "Support Client & SAV",
    },
    {
        "label": "Rédaction d'emails & devis commerciaux",
        "prompt": "Je veux automatiser mes mails commerciaux et relances devis",
        "pole": "Commercial & Marketing",
    },
    {
        "label": "Analyse de contrats & factures",
        "prompt": "Je veux analyser des contrats et vérifier des factures",
        "pole": "Finance, Juridique & Admin",
    },
    {
        "label": "Automatisation ERP / Odoo",
        "prompt": "Je veux automatiser mon ERP Odoo et le tri des commandes",
        "pole": "Industrie, CAO & ERP",
    },
    {
        "label": "Voir toutes les chaînes possibles",
        "prompt": "Qu'est-ce que tu sais faire pour organiser mon entreprise ?",
        "pole": "Catalogue complet",
    },
]


def build_onboarding_plan(
    db: Session,
    resources_eval: Dict[str, Any],
    ollama_online: bool,
    installed_raw: List[Dict[str, Any]],
    running_raw: List[Dict[str, Any]],
    tenant_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Construit le parcours guidé : 1) Analyse perf/mémoire -> Boss optimal (Élastique) -> 2) Chaînes."""
    settings = get_settings()
    mem = resources_eval["memory_env"]
    st = resources_eval["storage_env"]
    budget_gb = float(mem["effective_budget_gb"])
    disk_rem_gb = float(st["remaining_gb"])

    installed_names = {m.get("name") for m in installed_raw if m.get("name")}
    running_names = {m.get("name") for m in running_raw if m.get("name")}

    orch_cfg = get_orchestrator_config()
    configured = orch_cfg["model"]
    effective_orch = configured
    if not effective_orch and not settings.clean_start:
        effective_orch = next((n for n in installed_names if "lfm3" in n.lower()), None)

    c_query = db.query(AgentChain)
    if tenant_id:
        c_query = c_query.filter(AgentChain.tenant_id == tenant_id)
    chains_list = c_query.all()
    chains_count = len(chains_list)

    # Estime la place mémoire nécessaire au plus gros modèle ouvrier assigné (hors Boss)
    worker_sizes: List[float] = []
    for ch in chains_list:
        for n in (ch.nodes or []):
            d = n.get("data", {}) if isinstance(n, dict) else {}
            if d.get("node_type") in ("agent", "tool"):
                mdl = (d.get("model") or "").strip()
                if mdl and mdl != effective_orch:
                    worker_sizes.append(estimate_model_size_gb(mdl, installed_raw))
    active_workers_gb = round(max(worker_sizes), 2) if worker_sizes else 0.0

    candidates = score_orchestrator_candidates(
        mem,
        st,
        installed_names,
        running_names,
        active_workers_gb=active_workers_gb,
    )
    recommended_obj = next((c for c in candidates if c["recommended"]), candidates[0])
    orchestrator_active = bool(effective_orch)

    if not orchestrator_active:
        state = "needs_orchestrator"
    elif chains_count == 0:
        state = "needs_chains"
    else:
        state = "ready"

    return {
        "state": state,
        "clean_start": settings.clean_start,
        "ollama_online": ollama_online,
        "orchestrator_mode": orch_cfg["mode"],
        "elastic_active": orch_cfg["mode"] == "auto" and orchestrator_active,
        "configured_orchestrator": effective_orch,
        "nominal_orchestrator": orch_cfg["nominal_model"] or recommended_obj["id"],
        "scale_reason": orch_cfg["scale_reason"],
        "orchestrator_installed": bool(
            effective_orch and (effective_orch in installed_names or any(n.startswith(f"{effective_orch}:") for n in installed_names))
        ),
        "orchestrator_loaded": bool(
            effective_orch and (effective_orch in running_names or any(n.startswith(f"{effective_orch}:") for n in running_names))
        ),
        "chains_count": chains_count,
        "active_workers_gb": active_workers_gb,
        "analysis_summary": {
            "memory_budget_gb": budget_gb,
            "gpu_total_gb": mem["gpu_total_gb"],
            "ram_free_gb": mem["ram_free_gb"],
            "ram_total_gb": mem["ram_total_gb"],
            "storage_remaining_gb": disk_rem_gb,
            "storage_free_gb": st["disk_free_gb"],
            "recommended_max_models": mem["recommended_max_models"],
        },
        "recommended_orchestrator": recommended_obj,
        "orchestrator_candidates": candidates,
        "starter_intents": STARTER_INTENTS,
    }
