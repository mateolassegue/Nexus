"""Suivi temps réel des installations (téléchargements) de modèles Ollama."""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional, Tuple
import httpx

# Clé = nom du modèle Ollama -> état courant du téléchargement
_MODEL_PULLS: Dict[str, Dict[str, Any]] = {}
RECENT_KEEP_SECONDS = 25.0


def _translate_stage(raw_status: str) -> str:
    low = (raw_status or "").strip().lower()
    if not low:
        return "Téléchargement..."
    if "pulling manifest" in low:
        return "Récupération du manifeste..."
    if low.startswith("pulling "):
        return "Téléchargement des poids..."
    if "verifying" in low:
        return "Vérification SHA-256..."
    if "writing manifest" in low:
        return "Écriture du manifeste..."
    if "removing" in low:
        return "Nettoyage des couches..."
    if low == "success":
        return "Installé"
    return raw_status[:64]


def _prune_old_pulls() -> None:
    now = time.time()
    stale = [
        k
        for k, v in _MODEL_PULLS.items()
        if v.get("status") in ("completed", "error")
        and v.get("finished_at")
        and (now - float(v["finished_at"])) > RECENT_KEEP_SECONDS
    ]
    for k in stale:
        _MODEL_PULLS.pop(k, None)


def list_model_pulls() -> List[Dict[str, Any]]:
    """Retourne les installations actives et récemment terminées (< 25 s)."""
    _prune_old_pulls()
    items: List[Dict[str, Any]] = []
    now = time.time()
    for entry in _MODEL_PULLS.values():
        elapsed = max(0.1, (entry.get("finished_at") or now) - float(entry.get("started_at") or now))
        completed_b = int(entry.get("completed_bytes") or 0)
        total_b = int(entry.get("total_bytes") or 0)
        speed_mb_s = round((completed_b / (1024 ** 2)) / elapsed, 1) if completed_b > 0 and entry.get("status") == "downloading" else 0.0
        items.append({
            "model": entry["model"],
            "status": entry["status"],  # starting | downloading | completed | error
            "stage": entry.get("stage") or "",
            "percent": int(entry.get("percent") or 0),
            "completed_gb": round(completed_b / (1024 ** 3), 2),
            "total_gb": round(total_b / (1024 ** 3), 2),
            "speed_mb_s": speed_mb_s,
            "source": entry.get("source") or "manual",
            "error": entry.get("error"),
            "started_at": entry.get("started_at"),
            "updated_at": entry.get("updated_at"),
            "finished_at": entry.get("finished_at"),
        })

    order_map = {"downloading": 0, "starting": 1, "error": 2, "completed": 3}
    items.sort(key=lambda x: (order_map.get(x["status"], 9), -(x.get("updated_at") or 0)))
    return items


def register_pull_state_for_test(model: str, **fields: Any) -> None:
    """Utilitaire interne (tests) pour injecter ou nettoyer un état de téléchargement."""
    now = time.time()
    if fields.get("remove"):
        _MODEL_PULLS.pop(model, None)
        return
    base = {
        "model": model,
        "status": "downloading",
        "stage": "Téléchargement des poids...",
        "percent": 0,
        "completed_bytes": 0,
        "total_bytes": 0,
        "source": "manual",
        "error": None,
        "started_at": now,
        "updated_at": now,
        "finished_at": None,
    }
    base.update(fields)
    _MODEL_PULLS[model] = base


async def pull_ollama_model_tracked(
    ollama_base: str,
    model_name: str,
    *,
    source: str = "manual",
    timeout: float = 900.0,
) -> Tuple[bool, str]:
    """Télécharge un modèle via Ollama `/api/pull` (stream NDJSON) en publiant la progression en temps réel."""
    clean = (model_name or "").strip()
    if not clean:
        return False, "Nom de modèle vide."

    now = time.time()
    entry: Dict[str, Any] = {
        "model": clean,
        "status": "starting",
        "stage": "Connexion à Ollama...",
        "percent": 0,
        "completed_bytes": 0,
        "total_bytes": 0,
        "source": source,
        "error": None,
        "started_at": now,
        "updated_at": now,
        "finished_at": None,
    }
    _MODEL_PULLS[clean] = entry

    # Suivi cumulatif par digest pour calculer une progression fiable sur plusieurs couches
    layer_totals: Dict[str, int] = {}
    layer_done: Dict[str, int] = {}
    saw_error: Optional[str] = None

    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            async with client.stream(
                "POST",
                f"{ollama_base.rstrip('/')}/api/pull",
                json={"name": clean, "stream": True},
            ) as resp:
                if resp.status_code != 200:
                    err_msg = f"Ollama HTTP {resp.status_code} lors de l'installation de {clean}."
                    entry["status"] = "error"
                    entry["stage"] = "Échec"
                    entry["error"] = err_msg
                    entry["finished_at"] = time.time()
                    entry["updated_at"] = entry["finished_at"]
                    return False, err_msg

                entry["status"] = "downloading"
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except Exception:
                        continue
                    if ev.get("error"):
                        saw_error = str(ev["error"])[:240]
                        break
                    raw_status = str(ev.get("status") or "")
                    entry["stage"] = _translate_stage(raw_status)
                    entry["updated_at"] = time.time()

                    digest = str(ev.get("digest") or "")
                    total = int(ev.get("total") or 0)
                    completed = int(ev.get("completed") or 0)
                    if total > 0:
                        key = digest or "_default"
                        layer_totals[key] = max(layer_totals.get(key, 0), total)
                        layer_done[key] = max(layer_done.get(key, 0), completed)
                        sum_tot = sum(layer_totals.values())
                        sum_done = sum(layer_done.values())
                        entry["total_bytes"] = sum_tot
                        entry["completed_bytes"] = min(sum_done, sum_tot)
                        entry["percent"] = min(99, max(0, int((sum_done / max(1, sum_tot)) * 100)))
                    elif "verifying" in raw_status.lower() or "writing manifest" in raw_status.lower():
                        entry["percent"] = max(int(entry.get("percent") or 0), 99)
                    elif raw_status.lower() == "success":
                        entry["percent"] = 100

        if saw_error:
            entry["status"] = "error"
            entry["stage"] = "Erreur"
            entry["error"] = saw_error
            entry["finished_at"] = time.time()
            entry["updated_at"] = entry["finished_at"]
            return False, saw_error

        entry["status"] = "completed"
        entry["stage"] = "Installé"
        entry["percent"] = 100
        if entry["total_bytes"] > 0:
            entry["completed_bytes"] = entry["total_bytes"]
        entry["finished_at"] = time.time()
        entry["updated_at"] = entry["finished_at"]
        return True, f"Modèle {clean} installé dans Ollama."

    except Exception as exc:
        err_msg = f"Installation impossible : {type(exc).__name__}"
        entry["status"] = "error"
        entry["stage"] = "Erreur"
        entry["error"] = err_msg
        entry["finished_at"] = time.time()
        entry["updated_at"] = entry["finished_at"]
        return False, err_msg
