"""API de supervision matérielle locale (GPU + Ollama) pour l'interface Nœud-Alpha.

Expose en temps réel :
- `GET /api/cluster/status` : VRAM réelle (`nvidia-smi`), charge GPU, température,
  puissance, modèles actifs en VRAM (`/api/ps`) et modèles installés (`/api/tags`).
- `POST /api/cluster/models/load` : charge un modèle dans la VRAM Ollama (`keep_alive=30m`).
- `POST /api/cluster/models/unload` : décharge un modèle de la VRAM Ollama (`keep_alive=0`).
"""

import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import AgentChain, Connector, PromptTrace, TelemetryEvent, User
from app.security import get_current_user, log_audit
from app.services.resource_manager import (
    build_onboarding_plan,
    check_disk_quota_for_model,
    estimate_model_size_gb,
    evaluate_elastic_boss_action,
    evaluate_resources,
    get_configured_orchestrator,
    get_orchestrator_config,
    read_nvidia_gpus,
    read_system_ram,
    save_resource_policy,
    set_configured_orchestrator,
)
from app.services.vault_service import count_all_vault_files
from app.services.model_pulls import list_model_pulls, pull_ollama_model_tracked
from app.services.prompt_trace import get_nexus_activity_summary
from app.services.public_tunnel import (
    get_public_tunnel_status,
    start_public_tunnel,
    stop_public_tunnel,
)

router = APIRouter(prefix="/api/cluster", tags=["Cluster GPU & Ollama"])
settings = get_settings()


class ModelActionRequest(BaseModel):
    model: str = Field(..., min_length=1, max_length=160)


class OrchestratorActivateRequest(BaseModel):
    model: Optional[str] = Field(default=None, max_length=160)
    mode: Literal["auto", "manual"] = "auto"


class ResourcePolicyUpdate(BaseModel):
    memory_mode: Optional[Literal["auto", "manual"]] = None
    memory_manual_limit_gb: Optional[float] = Field(default=None, ge=1.0, le=2048.0)
    memory_reserve_os_gb: Optional[float] = Field(default=None, ge=0.5, le=128.0)
    storage_mode: Optional[Literal["auto", "manual"]] = None
    storage_manual_limit_gb: Optional[float] = Field(default=None, ge=1.0, le=100000.0)
    storage_reserve_os_gb: Optional[float] = Field(default=None, ge=0.5, le=1000.0)


def _ollama_root_url() -> str:
    raw = (settings.embedding_endpoint or "http://127.0.0.1:11434/v1").strip().rstrip("/")
    if raw.endswith("/v1"):
        raw = raw[:-3]
    return raw


def _read_system_ram() -> Dict[str, float]:
    return read_system_ram()


def _read_nvidia_smi() -> List[Dict[str, Any]]:
    return read_nvidia_gpus()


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
    """Désigne le modèle Orchestrateur choisi par l'utilisateur (None en clean_start tant que non choisi)."""
    configured = get_configured_orchestrator()
    if configured:
        return configured
    if settings.clean_start:
        return None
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

    # Calcul mémoire : sur GPU dédié NVIDIA, la barre principale reflète la VRAM GPU réelle
    # (sinon RAM système / mémoire unifiée Apple Silicon).
    gpu_total_gb = round(sum(g["vram_total_gb"] for g in gpus), 2) if gpus else 0.0
    gpu_used_gb = round(sum(g["vram_used_gb"] for g in gpus), 2) if gpus else 0.0

    if gpus:
        vram_total_gb = gpu_total_gb
        vram_used_gb = gpu_used_gb
        avg_util = int(sum(g["utilization_pct"] for g in gpus) / len(gpus))
        avg_temp = int(sum(g["temperature_c"] for g in gpus) / len(gpus))
        total_power = round(sum(g["power_w"] or 0.0 for g in gpus), 1)
        limit_power = round(sum(g["power_limit_w"] or 0.0 for g in gpus), 1) or None
        gpu_title = gpus[0]["name"] if len(gpus) == 1 else f"{len(gpus)}× {gpus[0]['name']}"
        cluster_label = f"{gpu_title} ({gpu_total_gb:.1f} Go VRAM + {ram['total_gb']:.0f} Go RAM)"
    else:
        vram_total_gb = ram["total_gb"]
        vram_used_gb = ram["used_gb"]
        avg_util = 0
        avg_temp = 0
        total_power = None
        limit_power = None
        cluster_label = f"{vram_total_gb:.0f} Go RAM"

    # Stats de débit & tâches depuis TelemetryEvent + PromptTrace + AgentChain du tenant
    t_query = db.query(TelemetryEvent)
    c_query = db.query(AgentChain)
    p_query = db.query(PromptTrace)
    if user.role != "admin_plateforme" and user.tenant_id:
        t_query = t_query.filter(TelemetryEvent.tenant_id == user.tenant_id)
        c_query = c_query.filter(AgentChain.tenant_id == user.tenant_id)
        p_query = p_query.filter(PromptTrace.tenant_id == user.tenant_id)

    recent_events = t_query.order_by(TelemetryEvent.timestamp.desc()).limit(40).all()
    recent_traces = p_query.order_by(PromptTrace.created_at.desc()).limit(60).all()
    total_traces_count = p_query.count()

    per_model_stats: Dict[str, Dict[str, Any]] = {}
    trace_tps_vals: List[float] = []
    for tr in recent_traces:
        tr_steps = tr.steps if isinstance(tr.steps, list) else []
        for st in tr_steps:
            if not isinstance(st, dict):
                continue
            mdl_name = str(st.get("model") or "").strip()
            if not mdl_name or mdl_name.lower() in ("vs code / openai tool", "outil ide / openai", "modèle interne", "nexus"):
                continue
            bucket = per_model_stats.setdefault(mdl_name, {"tasks": 0, "tps": [], "lat": []})
            bucket["tasks"] += 1
            st_lat = int(st.get("latency_ms") or 0)
            st_tps = float(st.get("tokens_per_sec") or 0.0)
            st_out = int(st.get("tokens_out") or 0)
            if st_tps <= 0.0 and st_out >= 6 and st_lat >= 100:
                st_tps = round(st_out / (st_lat / 1000.0), 1)
            if st_tps > 0.0:
                bucket["tps"].append(st_tps)
                trace_tps_vals.append(st_tps)
            if st_lat > 0:
                bucket["lat"].append(st_lat)

    tps_vals = [e.tokens_per_sec for e in recent_events if e.tokens_per_sec and e.tokens_per_sec > 0]
    if not tps_vals:
        tps_vals = trace_tps_vals
    elif trace_tps_vals:
        tps_vals = tps_vals[:20] + trace_tps_vals[:20]
    global_tps = round(sum(tps_vals) / len(tps_vals), 1) if tps_vals else 0.0
    tenant_chains = c_query.all()
    total_tasks = max(sum(c.total_executions for c in tenant_chains), total_traces_count)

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

    def _is_model_present(model_name: str) -> bool:
        if model_name in installed_names:
            return True
        if ":" not in model_name and f"{model_name}:latest" in installed_names:
            return True
        if model_name.endswith(":latest") and model_name[:-7] in installed_names:
            return True
        return False

    missing_models = sorted(m for m in assigned_models if not _is_model_present(m))

    # Le Chef est l'Orchestrateur configuré (ou None en clean_start)
    chef_name: Optional[str] = _resolve_chef_model_name(installed_raw)

    # Note : GET /api/cluster/status reste strictement lecture seule (ne jamais tuer un spécialiste
    # en cours d'inférence API /v1 ni forcer le rechargement du Boss pendant un relais VRAM 24B/32B).

    models_out: List[Dict[str, Any]] = []
    for m in installed_raw:
        name = m.get("name") or ""
        if not name:
            continue
        details = m.get("details") or {}
        caps = m.get("capabilities") or []
        run_info = running_map.get(name)
        is_chef = name == chef_name
        is_loaded = run_info is not None
        base_no_latest = name[:-7] if name.endswith(":latest") else name
        is_assigned = is_chef or (name in assigned_models) or (base_no_latest in assigned_models) or is_loaded
        # Tout modèle réellement chargé en VRAM (y compris les spécialistes appelés par le Boss via /v1)
        # apparaît en direct dans l'Atelier, ainsi que le Boss configuré.
        is_active = is_chef or is_loaded
        size_bytes = (run_info.get("size_vram") or run_info.get("size") if run_info else m.get("size")) or 0
        vram_gb = round(size_bytes / (1024 ** 3), 2)
        ctx_len = (run_info.get("context_length") if run_info else details.get("context_length")) or 0
        meta = _office_zone_and_role(name, caps, is_chef)

        if is_loaded:
            gpu_lbl = "Actif (VRAM GPU)" if (run_info.get("size_vram") or 0) > 0 else "Actif (RAM)"
        elif is_chef:
            gpu_lbl = "Relais VRAM (en veille)"
        else:
            gpu_lbl = "En veille (disque)"

        m_stat = per_model_stats.get(name) or per_model_stats.get(base_no_latest)
        m_tps_val = (
            round(sum(m_stat["tps"]) / len(m_stat["tps"]), 1)
            if (m_stat and m_stat["tps"])
            else (global_tps if (is_loaded and global_tps > 0) else 0.0)
        )
        m_lat_val = (
            int(sum(m_stat["lat"]) / len(m_stat["lat"]))
            if (m_stat and m_stat["lat"])
            else (recent_events[0].ttft_ms if (is_loaded and recent_events) else 0)
        )
        m_tasks_val = m_stat["tasks"] if m_stat else (total_tasks if is_chef else 0)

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
            "gpu_label": gpu_lbl,
            "capabilities": caps,
            "tps": f"{m_tps_val:.1f} tok/s" if m_tps_val > 0 else ("Prêt" if is_active else "—"),
            "latency": f"~{m_lat_val} ms" if m_lat_val > 0 else "—",
            "tasks": m_tasks_val,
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
        nas_path = Path(settings.nas_root_path)
        if nas_path.exists() and nas_path.is_dir():
            archive_files_count += sum(1 for p in nas_path.rglob("*") if p.is_file())
    except Exception:
        pass

    resources_eval = evaluate_resources(db, gpus, ram, installed_raw, running_raw)
    onboarding_plan = build_onboarding_plan(
        db,
        resources_eval,
        ollama_online,
        installed_raw,
        running_raw,
        tenant_id=user.tenant_id if user.role != "admin_plateforme" else None,
    )
    hw_tier = resources_eval["hardware_tier"]
    hw_profile = f"{hw_tier['id']} · {hw_tier['name']}"
    recommended_max_models = resources_eval["memory_env"]["recommended_max_models"]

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
        "model_pulls": list_model_pulls(),
        "nexus_activity": get_nexus_activity_summary(
            tenant_id=user.tenant_id if user.role != "admin_plateforme" else None,
            ollama_online=ollama_online,
        ),
        "network": resources_eval["network"],
        "resources": resources_eval,
        "onboarding": onboarding_plan,
    }


async def _fetch_ollama_inventory() -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    ollama_base = _ollama_root_url()
    installed_raw: List[Dict[str, Any]] = []
    running_raw: List[Dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
            r_tags = await client.get(f"{ollama_base}/api/tags")
            r_ps = await client.get(f"{ollama_base}/api/ps")
            if r_tags.status_code == 200:
                installed_raw = r_tags.json().get("models", [])
            if r_ps.status_code == 200:
                running_raw = r_ps.json().get("models", [])
    except Exception:
        pass
    return installed_raw, running_raw


@router.get("/resources", summary="Scan dynamique des 2 environnements (Mémoire RAM/VRAM & Stockage IA/Presets)")
async def get_cluster_resources(
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    gpus = _read_nvidia_smi()
    ram = _read_system_ram()
    installed_raw, running_raw = await _fetch_ollama_inventory()
    return evaluate_resources(db, gpus, ram, installed_raw, running_raw)


@router.put("/resources", summary="Configurer les plafonds auto (dynamique) ou manuels des 2 environnements")
async def update_cluster_resources(
    payload: ResourcePolicyUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if payload.memory_mode == "manual" and payload.memory_manual_limit_gb is None:
        raise HTTPException(status_code=400, detail="Veuillez indiquer un plafond manuel (en Go) pour la mémoire.")
    if payload.storage_mode == "manual" and payload.storage_manual_limit_gb is None:
        raise HTTPException(status_code=400, detail="Veuillez indiquer un quota manuel (en Go) pour le stockage.")

    save_resource_policy(
        memory_mode=payload.memory_mode,
        memory_manual_limit_gb=payload.memory_manual_limit_gb,
        memory_reserve_os_gb=payload.memory_reserve_os_gb,
        storage_mode=payload.storage_mode,
        storage_manual_limit_gb=payload.storage_manual_limit_gb,
        storage_reserve_os_gb=payload.storage_reserve_os_gb,
    )
    log_audit(
        db,
        user.email,
        "RESOURCE_POLICY_UPDATED",
        "cluster",
        "resources",
        user.tenant_id,
        detail=f"mem={payload.memory_mode or 'keep'}({payload.memory_manual_limit_gb}), disk={payload.storage_mode or 'keep'}({payload.storage_manual_limit_gb})",
    )
    gpus = _read_nvidia_smi()
    ram = _read_system_ram()
    installed_raw, running_raw = await _fetch_ollama_inventory()
    return evaluate_resources(db, gpus, ram, installed_raw, running_raw)


@router.get("/onboarding", summary="Analyse matérielle complète & proposition d'IA Orchestrateur")
async def get_onboarding_status(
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
        pass
    resources_eval = evaluate_resources(db, gpus, ram, installed_raw, running_raw)
    return build_onboarding_plan(
        db,
        resources_eval,
        ollama_online,
        installed_raw,
        running_raw,
        tenant_id=user.tenant_id if user.role != "admin_plateforme" else None,
    )


async def ensure_elastic_boss_fit(
    db: Session,
    required_worker_gb: float = 0.0,
    force_upgrade: bool = False,
    actor_email: str = "system",
    tenant_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Applique la bascule élastique du Boss (rétrogradation immédiate ou remontée après hystérésis)."""
    gpus = _read_nvidia_smi()
    ram = _read_system_ram()
    installed_raw, running_raw = await _fetch_ollama_inventory()
    resources_eval = evaluate_resources(db, gpus, ram, installed_raw, running_raw)
    decision = evaluate_elastic_boss_action(
        resources_eval,
        installed_raw,
        running_raw,
        required_worker_gb=required_worker_gb,
        force_upgrade=force_upgrade,
    )
    if decision.get("action") not in ("downgrade", "upgrade"):
        return decision

    from_model = decision["from_model"]
    to_model = decision["to_model"]
    reason = decision["reason"]
    ollama_base = _ollama_root_url()

    try:
        async with httpx.AsyncClient(timeout=300.0, trust_env=False) as client:
            # 1. Décharge l'ancien Boss pour libérer la VRAM immédiatement
            try:
                await client.post(
                    f"{ollama_base}/api/generate",
                    json={"model": from_model, "prompt": "", "stream": False, "keep_alive": 0},
                    timeout=15.0,
                )
            except Exception:
                pass
            # 2. Télécharge le nouveau palier Boss si absent (suivi temps réel dans la barre supérieure)
            installed_names = {m.get("name") for m in installed_raw if m.get("name")}
            if to_model not in installed_names and not any(n.startswith(f"{to_model}:") for n in installed_names):
                ok_pull, _ = await pull_ollama_model_tracked(ollama_base, to_model, source="elastic_boss")
                if not ok_pull:
                    return {"action": "none", "reason": f"pull_failed:{to_model}"}
            # 3. Charge le nouveau Boss en mémoire permanente
            r_load = await client.post(
                f"{ollama_base}/api/generate",
                json={"model": to_model, "prompt": "", "stream": False, "keep_alive": -1},
                timeout=90.0,
            )
            if r_load.status_code != 200:
                return {"action": "none", "reason": f"load_failed:{to_model}"}
    except Exception:
        return {"action": "none", "reason": "ollama_offline"}

    cfg = get_orchestrator_config()
    set_configured_orchestrator(
        to_model,
        mode="auto",
        nominal_model=cfg.get("nominal_model") or from_model,
        scale_reason=reason if decision["action"] == "downgrade" else None,
        scaled=True,
    )
    log_audit(
        db,
        actor_email,
        "ELASTIC_BOSS_SCALED",
        "cluster",
        to_model,
        tenant_id,
        detail=reason,
    )
    return decision


@router.post("/onboarding/orchestrator", summary="Valider, installer si besoin et activer l'IA Orchestrateur (Auto Élastique ou Manuel)")
async def activate_orchestrator(
    payload: OrchestratorActivateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    gpus = _read_nvidia_smi()
    ram = _read_system_ram()
    ollama_base = _ollama_root_url()
    ollama_online = False
    installed_raw: List[Dict[str, Any]] = []
    running_raw: List[Dict[str, Any]] = []
    pulled = False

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

    resources_eval = evaluate_resources(db, gpus, ram, installed_raw, running_raw)
    pre_plan = build_onboarding_plan(
        db,
        resources_eval,
        ollama_online,
        installed_raw,
        running_raw,
        tenant_id=user.tenant_id if user.role != "admin_plateforme" else None,
    )

    model_name = (payload.model or "").strip() or pre_plan["recommended_orchestrator"]["id"]
    prev_orch = get_configured_orchestrator()

    if ollama_online:
        try:
            async with httpx.AsyncClient(timeout=300.0, trust_env=False) as client:
                installed_names = {m.get("name") for m in installed_raw if m.get("name")}
                already_installed = model_name in installed_names or any(
                    n.startswith(f"{model_name}:") for n in installed_names
                )
                if not already_installed:
                    quota = check_disk_quota_for_model(db, model_name, installed_raw, running_raw)
                    if not quota["allowed"]:
                        raise HTTPException(status_code=507, detail=quota["reason"])
                    ok_pull, err_pull = await pull_ollama_model_tracked(ollama_base, model_name, source="onboarding")
                    if not ok_pull:
                        raise HTTPException(
                            status_code=502,
                            detail=f"Impossible de télécharger {model_name} via Ollama ({err_pull}).",
                        )
                    pulled = True

                # Décharge l'ancien Orchestrateur si on change de modèle Boss
                if prev_orch and prev_orch != model_name:
                    try:
                        await client.post(
                            f"{ollama_base}/api/generate",
                            json={"model": prev_orch, "prompt": "", "stream": False, "keep_alive": 0},
                            timeout=10.0,
                        )
                    except Exception:
                        pass

                # Charge l'Orchestrateur choisi en mémoire permanente
                r_load = await client.post(
                    f"{ollama_base}/api/generate",
                    json={"model": model_name, "prompt": "", "stream": False, "keep_alive": -1},
                    timeout=90.0,
                )
                if r_load.status_code != 200:
                    raise HTTPException(
                        status_code=502,
                        detail=f"Impossible de charger {model_name} en mémoire (HTTP {r_load.status_code}).",
                    )

                r_tags2 = await client.get(f"{ollama_base}/api/tags", timeout=3.0)
                r_ps2 = await client.get(f"{ollama_base}/api/ps", timeout=3.0)
                if r_tags2.status_code == 200:
                    installed_raw = r_tags2.json().get("models", [])
                if r_ps2.status_code == 200:
                    running_raw = r_ps2.json().get("models", [])
        except HTTPException:
            raise
        except Exception:
            ollama_online = False

    # Persiste l'Orchestrateur choisi (mode auto élastique ou manuel) & synchronise le connecteur Ollama
    set_configured_orchestrator(model_name, mode=payload.mode, nominal_model=model_name)
    avail = [m.get("name") for m in installed_raw if m.get("name")] or [model_name]
    conn_q = db.query(Connector).filter(Connector.connector_type == "ollama")
    if user.role != "admin_plateforme" and user.tenant_id:
        conn_q = conn_q.filter(Connector.tenant_id == user.tenant_id)
    for conn in conn_q.all():
        conn.default_model = model_name
        conn.available_models = avail
        if ollama_online:
            conn.status = "online"
            conn.last_error = None
    db.commit()

    log_audit(
        db,
        user.email,
        "ORCHESTRATOR_ACTIVATED",
        "cluster",
        model_name,
        user.tenant_id,
        detail=f"model={model_name}, mode={payload.mode}, pulled={pulled}, ollama_online={ollama_online}",
    )

    gpus = _read_nvidia_smi()
    ram = _read_system_ram()
    resources_eval = evaluate_resources(db, gpus, ram, installed_raw, running_raw)
    plan = build_onboarding_plan(
        db,
        resources_eval,
        ollama_online,
        installed_raw,
        running_raw,
        tenant_id=user.tenant_id if user.role != "admin_plateforme" else None,
    )
    mode_label = "Boss Élastique (Auto)" if payload.mode == "auto" else "Manuel"
    return {
        "ok": True,
        "model": model_name,
        "mode": payload.mode,
        "pulled": pulled,
        "message": f"Orchestrateur {model_name} activé ({mode_label}).",
        "onboarding": plan,
    }


@router.post("/onboarding/rebalance", summary="Réévaluer et rééquilibrer le Boss Élastique selon les modèles actifs")
async def rebalance_elastic_boss(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    decision = await ensure_elastic_boss_fit(
        db,
        required_worker_gb=0.0,
        force_upgrade=True,
        actor_email=user.email,
        tenant_id=user.tenant_id,
    )
    return {"ok": True, "decision": decision}


@router.delete("/onboarding/orchestrator", summary="Réinitialiser le choix de l'IA Orchestrateur")
async def reset_orchestrator(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    prev = get_configured_orchestrator()
    if prev:
        ollama_base = _ollama_root_url()
        try:
            async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
                await client.post(
                    f"{ollama_base}/api/generate",
                    json={"model": prev, "prompt": "", "stream": False, "keep_alive": 0},
                )
        except Exception:
            pass
    set_configured_orchestrator(None)
    log_audit(db, user.email, "ORCHESTRATOR_RESET", "cluster", prev or "none", user.tenant_id, detail="reset")
    return {"ok": True, "message": "Orchestrateur réinitialisé."}


@router.post("/models/load", summary="Charger réellement un modèle Ollama dans la VRAM GPU")
async def load_ollama_model(
    payload: ModelActionRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ollama_base = _ollama_root_url()
    # Boss Élastique : libère automatiquement de la VRAM en rétrogradant le Boss si cet ouvrier est trop lourd
    worker_gb = estimate_model_size_gb(payload.model)
    elastic_note = await ensure_elastic_boss_fit(
        db,
        required_worker_gb=worker_gb,
        force_upgrade=False,
        actor_email=user.email,
        tenant_id=user.tenant_id,
    )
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
    return {
        "ok": True,
        "model": payload.model,
        "elastic_boss": elastic_note,
        "message": (
            f"Modèle {payload.model} chargé en VRAM ({elastic_note['reason']})."
            if elastic_note.get("action") == "downgrade"
            else f"Modèle {payload.model} chargé en VRAM."
        ),
    }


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
@router.post("/unload-idle", include_in_schema=False)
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


@router.get("/models/pulls", summary="Progression temps réel des installations de modèles Ollama")
def get_model_pulls(user: User = Depends(get_current_user)):
    return {"pulls": list_model_pulls()}


@router.get("/tunnel", summary="Statut du tunnel HTTPS public (accès distant / Google Colab / hors LAN)")
def get_tunnel_status(user: User = Depends(get_current_user)):
    return get_public_tunnel_status()


@router.post("/tunnel/start", summary="Activer un tunnel HTTPS public (Cloudflare) vers Nexus")
def activate_tunnel(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    port = int(os.environ.get("NEXUS_ACTIVE_PORT") or settings.active_port or 8000)
    res = start_public_tunnel(port=port)
    if not res.get("active"):
        raise HTTPException(status_code=503, detail=res.get("error") or "Impossible de démarrer le tunnel HTTPS.")
    log_audit(
        db,
        user.email,
        "PUBLIC_TUNNEL_STARTED",
        "cluster",
        "tunnel",
        user.tenant_id,
        detail=f"Tunnel HTTPS actif : {res.get('public_url')}",
    )
    return res


@router.post("/tunnel/stop", summary="Arrêter le tunnel HTTPS public géré par Nexus")
def deactivate_tunnel(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    res = stop_public_tunnel()
    log_audit(
        db,
        user.email,
        "PUBLIC_TUNNEL_STOPPED",
        "cluster",
        "tunnel",
        user.tenant_id,
        detail="Tunnel HTTPS arrêté",
    )
    return res


@router.post("/models/pull", summary="Installer un modèle manquant dans Ollama (avec contrôle du quota disque)")
async def pull_ollama_model(
    payload: ModelActionRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ollama_base = _ollama_root_url()
    installed_raw, running_raw = await _fetch_ollama_inventory()
    quota = check_disk_quota_for_model(db, payload.model, installed_raw, running_raw)
    if not quota["allowed"]:
        raise HTTPException(status_code=507, detail=quota["reason"])

    ok_pull, msg = await pull_ollama_model_tracked(ollama_base, payload.model, source="manual")
    if not ok_pull:
        status_code = 502 if "HTTP" in msg else 503
        raise HTTPException(status_code=status_code, detail=msg)

    log_audit(db, user.email, "MODEL_INSTALLED", "cluster", payload.model, user.tenant_id, detail=f"Installation {payload.model}")
    return {"ok": True, "model": payload.model, "message": msg}


@router.delete("/models/{model_name:path}", summary="Supprimer un modèle Ollama du disque pour libérer de l'espace")
async def delete_ollama_model(
    model_name: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    clean = model_name.strip()
    if not clean:
        raise HTTPException(status_code=400, detail="Nom de modèle invalide.")
    configured = get_configured_orchestrator()
    if configured and clean == configured:
        raise HTTPException(
            status_code=400,
            detail="Impossible de supprimer l'Orchestrateur actif : changez ou désactivez d'abord le Boss.",
        )
    ollama_base = _ollama_root_url()
    try:
        async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
            resp = await client.request(
                "DELETE",
                f"{ollama_base}/api/delete",
                json={"name": clean},
            )
        if resp.status_code not in (200, 204):
            raise HTTPException(
                status_code=502,
                detail=f"Ollama HTTP {resp.status_code} lors de la suppression de {clean}.",
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Suppression impossible : {type(exc).__name__}")

    log_audit(db, user.email, "MODEL_DELETED_DISK", "cluster", clean, user.tenant_id, detail=f"Suppression disque {clean}")
    return {"ok": True, "model": clean, "message": f"Modèle {clean} supprimé du disque."}
