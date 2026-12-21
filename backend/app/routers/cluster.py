"""API de supervision matérielle locale (GPU + Ollama) pour l'interface Nœud-Alpha.

Expose en temps réel :
- `GET /api/cluster/status` : VRAM réelle (`nvidia-smi`), charge GPU, température,
  puissance, modèles actifs en VRAM (`/api/ps`) et modèles installés (`/api/tags`).
- `POST /api/cluster/models/load` : charge un modèle dans la VRAM Ollama (`keep_alive=30m`).
- `POST /api/cluster/models/unload` : décharge un modèle de la VRAM Ollama (`keep_alive=0`).
"""

import ctypes
import os
import shutil
import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional
import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import AgentChain, TelemetryEvent, User
from app.security import get_current_user, log_audit
from app.services.vault_service import count_all_vault_files

router = APIRouter(prefix="/api/cluster", tags=["Cluster GPU & Ollama"])
settings = get_settings()


class ModelActionRequest(BaseModel):
    model: str = Field(..., min_length=1, max_length=160)


def _ollama_root_url() -> str:
    raw = (settings.embedding_endpoint or "http://127.0.0.1:11434/v1").strip().rstrip("/")
    if raw.endswith("/v1"):
        raw = raw[:-3]
    return raw


def _read_system_ram() -> Dict[str, float]:
    """Lit la RAM système réelle (Windows GlobalMemoryStatusEx / /proc/meminfo)."""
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
    try:
        meminfo = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                k, v = line.split(":", 1)
                meminfo[k.strip()] = int(v.strip().split()[0])
        total_gb = round(meminfo.get("MemTotal", 0) / (1024 ** 2), 2)
        avail_gb = round(meminfo.get("MemAvailable", 0) / (1024 ** 2), 2)
        return {"total_gb": total_gb, "used_gb": round(max(0.0, total_gb - avail_gb), 2), "free_gb": avail_gb}
    except Exception:
        return {"total_gb": 16.0, "used_gb": 0.0, "free_gb": 16.0}


def _read_nvidia_smi() -> List[Dict[str, Any]]:
    """Lit les métriques réelles GPU via nvidia-smi (fallback propre si absent)."""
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


def _office_zone_and_role(name: str, capabilities: List[str], is_chef: bool) -> Dict[str, Any]:
    low = name.lower()
    if is_chef:
        return {
            "office_zone": "Bureau Orchestrateur",
            "role": "Orchestrateur • Routage & Chaînes",
            "desc": "Modèle permanent léger chargé d'orchestrer les chaînes d'agents et d'appeler les modèles spécialisés à la demande.",
            "avatar": {"skin": "#F5C6A5", "hair": "#1E293B", "suit": "#0037B0", "accent": "#D4AF37", "accessory": "glasses"},
        }
    if "embed" in capabilities or "embed" in low or "bge" in low or "nomic" in low:
        return {
            "office_zone": "Archives RAG",
            "role": "Ouvrier • Vectorisation RAG",
            "desc": "Encodeur d'embeddings sémantiques pour l'indexation et la recherche documentaire privée.",
            "avatar": {"skin": "#E5B89B", "hair": "#1F2937", "suit": "#065F46", "accent": "#A7F3D0", "accessory": "none"},
        }
    if "coder" in low or "code" in low or "deepseek" in low:
        return {
            "office_zone": "Pôle Ingénierie",
            "role": "Ouvrier • Raisonnement & Code",
            "desc": "Spécialisé dans la génération, l'audit de code et la vérification logique.",
            "avatar": {"skin": "#F7D3B5", "hair": "#2D3134", "suit": "#1D4ED8", "accent": "#CAD3FF", "accessory": "headset"},
        }
    if "vision" in capabilities or "vision" in low:
        return {
            "office_zone": "Pôle Vision",
            "role": "Ouvrier • Multimodal & Analyse",
            "desc": "Lecture et analyse de captures, schémas et documents techniques.",
            "avatar": {"skin": "#C98A63", "hair": "#111827", "suit": "#1E40AF", "accent": "#BFDBFE", "accessory": "glasses"},
        }
    return {
        "office_zone": "Studio Synthèse",
        "role": "Ouvrier • Traitement & Rédaction",
        "desc": "Modèle polyvalent local dédié à la synthèse, l'extraction JSON et la vérification technique.",
        "avatar": {"skin": "#E8B490", "hair": "#7F2500", "suit": "#006A61", "accent": "#86F2E4", "accessory": "stylus"},
    }


CHEF_PREFERRED_PREFIX = "lfm3"


def _resolve_chef_model_name(installed_raw: List[Dict[str, Any]]) -> Optional[str]:
    """Désigne toujours le même modèle Chef fixe (ne change pas selon l'ordre de chargement)."""
    names = [m.get("name") for m in installed_raw if m.get("name")]
    if not names:
        return None
    preferred = next((n for n in names if CHEF_PREFERRED_PREFIX in n.lower()), None)
    return preferred or sorted(names)[0]


@router.get("/status", summary="Télémétrie GPU réelle & inventaire des modèles Ollama")
async def cluster_status(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    gpus = _read_nvidia_smi()
    ram = _read_system_ram()
    ollama_base = _ollama_root_url()
    ollama_online = False
    installed_raw: List[Dict[str, Any]] = []
    running_raw: List[Dict[str, Any]] = []

    try:
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
            r_tags = await client.get(f"{ollama_base}/api/tags")
            r_ps = await client.get(f"{ollama_base}/api/ps")
            if r_tags.status_code == 200:
                ollama_online = True
                installed_raw = r_tags.json().get("models", [])
            if r_ps.status_code == 200:
                running_raw = r_ps.json().get("models", [])
    except Exception:
        ollama_online = False

    running_map = {m.get("name"): m for m in running_raw if m.get("name")}

    # Calcul unifié GPU + CPU/RAM
    gpu_total_gb = round(sum(g["vram_total_gb"] for g in gpus), 2) if gpus else 0.0
    gpu_used_gb = round(sum(g["vram_used_gb"] for g in gpus), 2) if gpus else 0.0
    vram_total_gb = round(gpu_total_gb + ram["total_gb"], 2)
    vram_used_gb = round(gpu_used_gb + ram["used_gb"], 2)

    if gpus:
        avg_util = int(sum(g["utilization_pct"] for g in gpus) / len(gpus))
        avg_temp = int(sum(g["temperature_c"] for g in gpus) / len(gpus))
        total_power = round(sum(g["power_w"] or 0.0 for g in gpus), 1)
        limit_power = round(sum(g["power_limit_w"] or 0.0 for g in gpus), 1) or None
        cluster_label = f"{vram_total_gb:.0f} Go unifiés (GPU + CPU)"
    else:
        avg_util = 0
        avg_temp = 0
        total_power = None
        limit_power = None
        cluster_label = f"{vram_total_gb:.0f} Go unifiés"

    # Stats de débit & tâches depuis TelemetryEvent / AgentChain du tenant
    t_query = db.query(TelemetryEvent)
    c_query = db.query(AgentChain)
    if user.role != "admin_plateforme" and user.tenant_id:
        t_query = t_query.filter(TelemetryEvent.tenant_id == user.tenant_id)
        c_query = c_query.filter(AgentChain.tenant_id == user.tenant_id)

    recent_events = t_query.order_by(TelemetryEvent.timestamp.desc()).limit(40).all()
    tps_vals = [e.tokens_per_sec for e in recent_events if e.tokens_per_sec and e.tokens_per_sec > 0]
    global_tps = round(sum(tps_vals) / len(tps_vals), 1) if tps_vals else 0.0
    tenant_chains = c_query.all()
    total_tasks = sum(c.total_executions for c in tenant_chains)

    # Les chaînes d'agents définissent la fiche de poste des modèles
    assigned_models: set[str] = set()
    for ch in tenant_chains:
        for n in (ch.nodes or []):
            d = n.get("data", {}) if isinstance(n, dict) else {}
            if d.get("node_type") in ("agent", "rag", "tool"):
                mdl = (d.get("model") or "").strip()
                if mdl:
                    assigned_models.add(mdl)

    installed_names = {m.get("name") for m in installed_raw if m.get("name")}
    missing_models = sorted(m for m in assigned_models if m not in installed_names)

    # Le Chef est toujours le même modèle fixe (ne change jamais)
    chef_name: Optional[str] = _resolve_chef_model_name(installed_raw)

    # Auto-hygiène VRAM :
    # 1) Garde l'Orchestrateur (lfm3:1.7b) réellement chargé dans Ollama (cohérence 100 % PC <-> Atelier)
    # 2) Décharge automatiquement tout modèle qui n'appartient à aucune chaîne active
    if ollama_online:
        orphans = [
            rname
            for rname in running_map.keys()
            if rname != chef_name and "lfm3" not in rname.lower() and rname not in assigned_models
        ]
        chef_missing = bool(chef_name and chef_name not in running_map)
        if orphans or chef_missing:
            try:
                async with httpx.AsyncClient(timeout=8.0, verify=False, trust_env=False) as client:
                    if chef_missing:
                        try:
                            await client.post(
                                f"{ollama_base}/api/generate",
                                json={"model": chef_name, "prompt": "", "keep_alive": -1},
                            )
                        except Exception:
                            pass
                    for oname in orphans:
                        try:
                            if "embed" in oname.lower():
                                await client.post(f"{ollama_base}/api/embed", json={"model": oname, "input": "x", "keep_alive": 0})
                            else:
                                await client.post(f"{ollama_base}/api/generate", json={"model": oname, "prompt": "", "keep_alive": 0})
                        except Exception:
                            pass
            except Exception:
                pass

    models_out: List[Dict[str, Any]] = []
    for m in installed_raw:
        name = m.get("name") or ""
        if not name:
            continue
        details = m.get("details") or {}
        caps = m.get("capabilities") or []
        run_info = running_map.get(name)
        is_chef = name == chef_name
        is_assigned = is_chef or (name in assigned_models)
        # Seul l'Orchestrateur + les modèles appartenant à une chaîne active apparaissent dans l'Atelier
        is_active = is_chef or (is_assigned and (run_info is not None))
        size_bytes = (run_info.get("size_vram") or run_info.get("size") if run_info else m.get("size")) or 0
        vram_gb = round(size_bytes / (1024 ** 3), 2)
        ctx_len = (run_info.get("context_length") if run_info else details.get("context_length")) or 0
        meta = _office_zone_and_role(name, caps, is_chef)

        models_out.append({
            "id": name,
            "name": name,
            "office_zone": meta["office_zone"],
            "role": meta["role"],
            "is_chef": is_chef,
            "assigned": is_assigned,
            "active": is_active,
            "vram_gb": vram_gb,
            "param_size": details.get("parameter_size") or "—",
            "quant": details.get("quantization_level") or "GGUF",
            "ctx": f"{ctx_len:,} tokens".replace(",", " ") if ctx_len else "—",
            "runner": (run_info.get("runner") if run_info else details.get("runner")) or "ollama",
            "gpu_label": "Actif (GPU + CPU)" if is_active else "En veille",
            "capabilities": caps,
            "tps": f"{global_tps:.1f} tok/s" if (is_active and global_tps > 0) else ("Prêt" if is_active else "—"),
            "latency": f"TTFT ~{recent_events[0].ttft_ms} ms" if (is_active and recent_events) else "—",
            "tasks": total_tasks if is_chef else 0,
            "desc": meta["desc"],
            "avatar": meta["avatar"],
        })

    # Trie : Chef en premier, puis actifs, puis par taille croissante
    models_out.sort(key=lambda x: (0 if x["is_chef"] else 1, 0 if x["active"] else 1, x["vram_gb"]))

    # Détection Apple Silicon (Mac M1..M6 mémoire unifiée Metal / MLX) si pas de GPU NVIDIA
    if not gpus and platform.system() == "Darwin":
        try:
            chip = subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"], text=True, timeout=2
            ).strip()
            mem_bytes = int(
                subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=2).strip()
            )
            mac_total_gb = round(mem_bytes / (1024 ** 3), 1)
            # Plafond strict 75-80 % RAM unifiée (zéro swap SSD sur Mac 32 Go)
            vram_total_gb = round(mac_total_gb * (settings.ram_ceiling_pct / 100.0), 1)
            cluster_label = f"{chip} ({mac_total_gb:.0f} Go unifiée · Metal/MLX)"
            gpus = [{
                "index": 0,
                "name": chip,
                "vram_total_gb": vram_total_gb,
                "vram_used_gb": vram_used_gb,
                "vram_free_gb": round(max(0.0, vram_total_gb - vram_used_gb), 2),
                "utilization_pct": 0,
                "temperature_c": 0,
                "power_w": None,
                "power_limit_w": None,
            }]
        except Exception:
            pass

    # Profil matériel adaptatif (Windows GPU, Linux, ou Apple Silicon M6 32 Go)
    if platform.system() == "Darwin" and vram_total_gb >= 20:
        hw_profile = "Apple Silicon 32 Go (Metal / MLX · KV 8-bit)"
        recommended_max_models = 2
    elif vram_total_gb >= 48:
        hw_profile = "Cluster / Station Pro"
        recommended_max_models = 5
    elif vram_total_gb >= 20:
        hw_profile = "Standard (32 Go · 1-2 modèles chauds)"
        recommended_max_models = 2
    elif vram_total_gb >= 12:
        hw_profile = "Compact"
        recommended_max_models = 2
    else:
        hw_profile = "Minimal"
        recommended_max_models = 1

    # Stockage disque (modèles + archives NAS/RAG)
    storage_total_gb = 0.0
    storage_used_gb = 0.0
    storage_free_gb = 0.0
    storage_pct = 0
    try:
        du = shutil.disk_usage(os.getcwd())
        storage_total_gb = round(du.total / (1024 ** 3), 1)
        storage_used_gb = round(du.used / (1024 ** 3), 1)
        storage_free_gb = round(du.free / (1024 ** 3), 1)
        storage_pct = round((du.used / max(1, du.total)) * 100)
    except Exception:
        pass

    models_disk_gb = round(
        sum((m.get("size") or 0) for m in installed_raw) / (1024 ** 3),
        2,
    )

    archive_files_count = count_all_vault_files()
    try:
        nas_path = Path(settings.NAS_ROOT_PATH)
        if nas_path.exists() and nas_path.is_dir():
            archive_files_count += sum(1 for p in nas_path.rglob("*") if p.is_file())
    except Exception:
        pass

    return {
        "ollama_online": ollama_online,
        "ollama_url": f"{ollama_base}/v1",
        "cluster_label": cluster_label,
        "hardware_profile": hw_profile,
        "recommended_max_models": recommended_max_models,
        "vram_total_gb": vram_total_gb,
        "vram_used_gb": vram_used_gb,
        "vram_free_gb": round(max(0.0, vram_total_gb - vram_used_gb), 2),
        "vram_pct": round((vram_used_gb / max(0.1, vram_total_gb)) * 100),
        "storage_total_gb": storage_total_gb,
        "storage_used_gb": storage_used_gb,
        "storage_free_gb": storage_free_gb,
        "storage_pct": storage_pct,
        "models_disk_gb": models_disk_gb,
        "archive_files_count": archive_files_count,
        "gpu_util_pct": avg_util,
        "gpu_temp_c": avg_temp,
        "power_w": total_power,
        "power_limit_w": limit_power,
        "global_tps": global_tps,
        "total_tasks": total_tasks,
        "active_count": sum(1 for m in models_out if m["active"]),
        "inactive_count": sum(1 for m in models_out if not m["active"]),
        "assigned_models": sorted(assigned_models),
        "missing_models": missing_models,
        "gpus": gpus,
        "models": models_out,
    }


@router.post("/models/load", summary="Charger réellement un modèle Ollama dans la VRAM GPU")
async def load_ollama_model(
    payload: ModelActionRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ollama_base = _ollama_root_url()
    try:
        async with httpx.AsyncClient(timeout=90.0, trust_env=False) as client:
            resp = await client.post(
                f"{ollama_base}/api/generate",
                json={"model": payload.model, "prompt": "", "stream": False, "keep_alive": "30m"},
            )
            if resp.status_code != 200 and "embed" in (resp.text or "").lower() or "does not support generate" in (resp.text or "").lower():
                resp = await client.post(
                    f"{ollama_base}/api/embed",
                    json={"model": payload.model, "input": "warmup", "keep_alive": "30m"},
                )
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail=f"Ollama HTTP {resp.status_code} lors du chargement de {payload.model}.")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Ollama inaccessible : {type(exc).__name__}")

    log_audit(db, user.email, "MODEL_LOADED_VRAM", "cluster", payload.model, user.tenant_id, detail=f"Chargement VRAM {payload.model}")
    return {"ok": True, "model": payload.model, "message": f"Modèle {payload.model} chargé en VRAM."}


@router.post("/models/unload", summary="Décharger un modèle Ollama de la VRAM GPU")
async def unload_ollama_model(
    payload: ModelActionRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ollama_base = _ollama_root_url()
    # Empêche le modèle Chef de quitter l'atelier
    try:
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
            r_tags = await client.get(f"{ollama_base}/api/tags")
            if r_tags.status_code == 200:
                chef_name = _resolve_chef_model_name(r_tags.json().get("models", []))
                if chef_name and payload.model == chef_name:
                    raise HTTPException(
                        status_code=400,
                        detail="L'Orchestrateur est permanent et ne peut pas quitter l'atelier.",
                    )
    except HTTPException:
        raise
    except Exception:
        pass
    try:
        async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
            resp = await client.post(
                f"{ollama_base}/api/generate",
                json={"model": payload.model, "prompt": "", "stream": False, "keep_alive": 0},
            )
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail=f"Ollama HTTP {resp.status_code} lors du déchargement de {payload.model}.")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Ollama inaccessible : {type(exc).__name__}")

    log_audit(db, user.email, "MODEL_UNLOADED_VRAM", "cluster", payload.model, user.tenant_id, detail=f"Mise en veille VRAM {payload.model}")
    return {"ok": True, "model": payload.model, "message": f"Modèle {payload.model} déchargé de la VRAM."}


@router.post("/models/unload-idle", summary="Vider tous les modèles actifs sauf l'Orchestrateur permanent")
async def unload_idle_models(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ollama_base = _ollama_root_url()
    unloaded: List[str] = []
    try:
        async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
            r_tags = await client.get(f"{ollama_base}/api/tags")
            r_ps = await client.get(f"{ollama_base}/api/ps")
            installed = r_tags.json().get("models", []) if r_tags.status_code == 200 else []
            running = r_ps.json().get("models", []) if r_ps.status_code == 200 else []
            chef_name = _resolve_chef_model_name(installed)

            for m in running:
                m_name = m.get("name")
                if not m_name or m_name == chef_name:
                    continue
                r = await client.post(
                    f"{ollama_base}/api/generate",
                    json={"model": m_name, "prompt": "", "stream": False, "keep_alive": 0},
                )
                if r.status_code != 200 and "embed" in (r.text or "").lower():
                    await client.post(
                        f"{ollama_base}/api/embed",
                        json={"model": m_name, "input": "", "keep_alive": 0},
                    )
                unloaded.append(m_name)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Ollama inaccessible : {type(exc).__name__}")

    log_audit(
        db,
        user.email,
        "CLUSTER_IDLE_PURGED",
        "cluster",
        "atelier",
        user.tenant_id,
        detail=f"unloaded={len(unloaded)}",
    )
    return {
        "ok": True,
        "unloaded": unloaded,
        "count": len(unloaded),
        "message": (
            f"{len(unloaded)} modèle(s) renvoyé(s) en salle de repos."
            if unloaded
            else "Atelier déjà minimal (Orchestrateur seul)."
        ),
    }


@router.post("/models/pull", summary="Installer un modèle manquant dans Ollama")
async def pull_ollama_model(
    payload: ModelActionRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ollama_base = _ollama_root_url()
    try:
        async with httpx.AsyncClient(timeout=300.0, trust_env=False) as client:
            resp = await client.post(
                f"{ollama_base}/api/pull",
                json={"name": payload.model, "stream": False},
            )
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail=f"Ollama HTTP {resp.status_code} lors de l'installation de {payload.model}.")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Installation impossible : {type(exc).__name__}")

    log_audit(db, user.email, "MODEL_INSTALLED", "cluster", payload.model, user.tenant_id, detail=f"Installation {payload.model}")
    return {"ok": True, "model": payload.model, "message": f"Modèle {payload.model} installé dans Ollama."}
