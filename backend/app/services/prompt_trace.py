"""Service de traçabilité détaillée des prompts (en cours + terminés : modèles, temps, chaînes et messages intermédiaires)."""

from __future__ import annotations

from datetime import datetime, timezone
import threading
import time
from typing import Any, Dict, List, Optional
import uuid
from sqlalchemy.orm import Session

from app.models import PromptTrace

MAX_TEXT_LEN = 6000
MAX_LIVE_AGE_SEC = 600.0
RECENT_REPLY_SEC = 25.0

_LIVE_LOCK = threading.Lock()
_LIVE_TRACES: Dict[str, Dict[str, Any]] = {}
_LAST_FINISHED: Dict[str, Dict[str, Any]] = {}


def _clip(text: Any, limit: int = MAX_TEXT_LEN) -> str:
    s = str(text or "").strip()
    if len(s) <= limit:
        return s
    return s[:limit] + "\n… [tronqué]"


def make_trace_step(
    *,
    index: int,
    label: str,
    role: str,
    model: str = "",
    latency_ms: int = 0,
    tokens_in: int = 0,
    tokens_out: int = 0,
    tokens_per_sec: float = 0.0,
    status: str = "ok",
    input_message: str = "",
    output_message: str = "",
    handoff_label: str = "",
    node_id: str = "",
    error: Optional[str] = None,
) -> Dict[str, Any]:
    step: Dict[str, Any] = {
        "index": int(index),
        "node_id": node_id or f"step-{index}",
        "label": label,
        "role": role,
        "model": (model or "").strip(),
        "latency_ms": max(0, int(latency_ms or 0)),
        "tokens_in": max(0, int(tokens_in or 0)),
        "tokens_out": max(0, int(tokens_out or 0)),
        "tokens_per_sec": round(float(tokens_per_sec or 0.0), 1),
        "status": status,  # running | ok | error
        "input_message": _clip(input_message),
        "output_message": _clip(output_message),
        "handoff_label": handoff_label,
    }
    if status == "running":
        step["_started_perf"] = time.perf_counter()
    if error:
        step["error"] = _clip(error, 500)
    return step


def _strip_internal_step_fields(steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    now_perf = time.perf_counter()
    clean_steps: List[Dict[str, Any]] = []
    for st in steps:
        c = {k: v for k, v in st.items() if not k.startswith("_")}
        if st.get("status") == "running" and "_started_perf" in st:
            c["latency_ms"] = max(0, int((now_perf - float(st["_started_perf"])) * 1000))
        clean_steps.append(c)
    return clean_steps


def _extract_models(steps: List[Dict[str, Any]]) -> List[str]:
    seen: List[str] = []
    for st in steps:
        m = (st.get("model") or "").strip()
        if m and m not in seen:
            seen.append(m)
    return seen


def start_live_trace(
    *,
    tenant_id: Optional[str],
    actor_email: str,
    source: str,
    prompt_text: str,
    chain_id: Optional[str] = None,
    chain_name: Optional[str] = None,
    route_type: str = "boss_direct",
    tier_id: Optional[str] = None,
    initial_steps: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Enregistre immédiatement une trace « en cours » visible en direct dans le pop-up Log."""
    trace_id = f"tr-{uuid.uuid4().hex[:10]}"
    now_perf = time.perf_counter()
    entry: Dict[str, Any] = {
        "id": trace_id,
        "tenant_id": tenant_id,
        "actor_email": actor_email or "system",
        "source": source,
        "prompt_text": _clip(prompt_text, 4000),
        "final_output": "",
        "chain_id": chain_id,
        "chain_name": chain_name,
        "route_type": route_type,
        "tier_id": tier_id,
        "status": "running",
        "total_tokens": 0,
        "steps": list(initial_steps or []),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "_started_perf": now_perf,
    }
    with _LIVE_LOCK:
        _LIVE_TRACES[trace_id] = entry
    return trace_id


def update_live_trace(
    trace_id: Optional[str],
    *,
    chain_id: Optional[str] = None,
    chain_name: Optional[str] = None,
    route_type: Optional[str] = None,
    steps: Optional[List[Dict[str, Any]]] = None,
    upsert_step: Optional[Dict[str, Any]] = None,
    final_output: Optional[str] = None,
    total_tokens: Optional[int] = None,
) -> None:
    """Met à jour en direct les étapes d'un prompt en cours d'exécution."""
    if not trace_id:
        return
    with _LIVE_LOCK:
        entry = _LIVE_TRACES.get(trace_id)
        if not entry:
            return
        if chain_id is not None:
            entry["chain_id"] = chain_id
        if chain_name is not None:
            entry["chain_name"] = chain_name
        if route_type is not None:
            entry["route_type"] = route_type
        if final_output is not None:
            entry["final_output"] = _clip(final_output, MAX_TEXT_LEN)
        if total_tokens is not None:
            entry["total_tokens"] = max(0, int(total_tokens))
        if steps is not None:
            entry["steps"] = list(steps)
        if upsert_step is not None:
            cur_steps: List[Dict[str, Any]] = entry["steps"]
            target_nid = upsert_step.get("node_id")
            replaced = False
            for i, existing in enumerate(cur_steps):
                if target_nid and existing.get("node_id") == target_nid and existing.get("index") == upsert_step.get("index"):
                    cur_steps[i] = upsert_step
                    replaced = True
                    break
            if not replaced:
                for i, existing in enumerate(cur_steps):
                    if target_nid and existing.get("node_id") == target_nid:
                        cur_steps[i] = upsert_step
                        replaced = True
                        break
            if not replaced:
                upsert_step["index"] = len(cur_steps)
                cur_steps.append(upsert_step)


def list_live_traces(tenant_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Retourne les traces actuellement en cours d'exécution (isolées par tenant)."""
    now_perf = time.perf_counter()
    out: List[Dict[str, Any]] = []
    with _LIVE_LOCK:
        stale_ids = [
            tid
            for tid, entry in _LIVE_TRACES.items()
            if (now_perf - float(entry.get("_started_perf") or now_perf)) > MAX_LIVE_AGE_SEC
        ]
        for tid in stale_ids:
            _LIVE_TRACES.pop(tid, None)

        for entry in _LIVE_TRACES.values():
            if tenant_id is not None and entry.get("tenant_id") != tenant_id:
                continue
            clean_steps = _strip_internal_step_fields(entry.get("steps") or [])
            elapsed_ms = max(0, int((now_perf - float(entry.get("_started_perf") or now_perf)) * 1000))
            out.append({
                "id": entry["id"],
                "tenant_id": entry.get("tenant_id"),
                "actor_email": entry.get("actor_email") or "system",
                "source": entry.get("source") or "inbound_api",
                "prompt_text": entry.get("prompt_text") or "",
                "final_output": entry.get("final_output") or "",
                "chain_id": entry.get("chain_id"),
                "chain_name": entry.get("chain_name"),
                "route_type": entry.get("route_type") or "boss_direct",
                "tier_id": entry.get("tier_id"),
                "status": "running",
                "total_latency_ms": elapsed_ms,
                "total_tokens": int(entry.get("total_tokens") or 0),
                "models_used": _extract_models(clean_steps),
                "steps": clean_steps,
                "created_at": entry.get("created_at"),
            })
    out.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    return out


def get_nexus_activity_summary(
    tenant_id: Optional[str] = None,
    *,
    ollama_online: bool = True,
) -> Dict[str, Any]:
    """Retourne l'état en direct de Nexus pour la barre supérieure : offline | active | replied | error | idle."""
    if not ollama_online:
        return {
            "state": "offline",
            "label": "Hors ligne",
            "detail": "Ollama non détecté",
            "active_count": 0,
            "elapsed_ms": 0,
        }

    live = list_live_traces(tenant_id=tenant_id)
    if live:
        top = live[0]
        steps = top.get("steps") or []
        cur_step = next((s for s in reversed(steps) if s.get("status") == "running"), steps[-1] if steps else None)
        step_lbl = (cur_step.get("label") if cur_step else None) or top.get("chain_name") or "Traitement"
        step_mdl = (cur_step.get("model") if cur_step else "") or ""
        detail = f"{step_lbl} ({step_mdl})" if step_mdl else str(step_lbl)
        return {
            "state": "active",
            "label": "Actif",
            "detail": detail,
            "active_count": len(live),
            "elapsed_ms": int(top.get("total_latency_ms") or 0),
        }

    now = time.time()
    key = tenant_id or "*"
    with _LIVE_LOCK:
        last = _LAST_FINISHED.get(key) or (_LAST_FINISHED.get("*") if tenant_id is None else None)
    if last and (now - float(last.get("finished_at") or 0)) <= RECENT_REPLY_SEC:
        is_err = last.get("status") != "completed"
        return {
            "state": "error" if is_err else "replied",
            "label": "Erreur" if is_err else "Répondu",
            "detail": last.get("chain_name") or "",
            "active_count": 0,
            "elapsed_ms": int(last.get("total_latency_ms") or 0),
        }

    return {
        "state": "idle",
        "label": "Inactif",
        "detail": "Prêt à recevoir un prompt",
        "active_count": 0,
        "elapsed_ms": 0,
    }


def abort_live_trace(trace_id: Optional[str]) -> None:
    if not trace_id:
        return
    with _LIVE_LOCK:
        _LIVE_TRACES.pop(trace_id, None)


def finish_live_trace(
    db: Session,
    trace_id: Optional[str],
    *,
    final_output: str,
    steps: Optional[List[Dict[str, Any]]] = None,
    chain_id: Optional[str] = None,
    chain_name: Optional[str] = None,
    route_type: Optional[str] = None,
    status: str = "completed",
    total_latency_ms: Optional[int] = None,
    total_tokens: int = 0,
) -> Optional[PromptTrace]:
    """Finalise une trace en cours et la persiste dans SQLite avec le même identifiant."""
    if not trace_id:
        return None
    with _LIVE_LOCK:
        entry = _LIVE_TRACES.pop(trace_id, None)
    if not entry:
        return None

    now_perf = time.perf_counter()
    final_steps = _strip_internal_step_fields(steps if steps is not None else (entry.get("steps") or []))
    for st in final_steps:
        if st.get("status") == "running":
            st["status"] = "ok" if status == "completed" else "error"

    computed_ms = (
        int(total_latency_ms)
        if total_latency_ms is not None
        else max(0, int((now_perf - float(entry.get("_started_perf") or now_perf)) * 1000))
    )
    return record_prompt_trace(
        db,
        trace_id=trace_id,
        tenant_id=entry.get("tenant_id"),
        actor_email=entry.get("actor_email") or "system",
        source=entry.get("source") or "inbound_api",
        prompt_text=entry.get("prompt_text") or "",
        final_output=final_output,
        steps=final_steps,
        chain_id=chain_id if chain_id is not None else entry.get("chain_id"),
        chain_name=chain_name if chain_name is not None else entry.get("chain_name"),
        route_type=route_type if route_type is not None else (entry.get("route_type") or "boss_direct"),
        tier_id=entry.get("tier_id"),
        status=status,
        total_latency_ms=computed_ms,
        total_tokens=total_tokens or int(entry.get("total_tokens") or 0),
    )


def build_steps_from_chain_result(
    *,
    user_input: str,
    chain_result: Dict[str, Any],
    boss_decision: Optional[Dict[str, Any]] = None,
    chain_name: str = "",
) -> List[Dict[str, Any]]:
    """Construit la séquence ordonnée des étapes et messages inter-modèles depuis `execute_chain_real`."""
    steps: List[Dict[str, Any]] = []
    idx = 0

    if boss_decision:
        boss_model = str(boss_decision.get("boss_model") or "orchestrateur").strip()
        target = str(boss_decision.get("target") or "chain")
        reason = str(boss_decision.get("reason") or "").strip()
        decision_summary = f"Route choisie : {chain_name or target}"
        if reason:
            decision_summary += f"\nMotif : {reason}"
        steps.append(
            make_trace_step(
                index=idx,
                node_id="boss-router",
                label="Boss Orchestrateur",
                role="boss",
                model=boss_model,
                latency_ms=int(boss_decision.get("routing_ms") or 0),
                status="ok",
                input_message=user_input,
                output_message=decision_summary,
                handoff_label=f"Routage → {chain_name or target}",
            )
        )
        idx += 1

    raw_steps = chain_result.get("steps") or []
    prev_out = user_input
    for raw in raw_steps:
        ntype = str(raw.get("node_type") or "agent")
        if ntype in ("input_nas", "output"):
            continue
        label = str(raw.get("label") or raw.get("node_id") or f"Étape {idx + 1}")
        model_name = str(raw.get("model") or "")
        role = "rag" if ntype == "rag" else ("tool" if ntype == "tool" else "agent")
        in_msg = str(raw.get("input_message") or prev_out or user_input)
        out_msg = str(
            raw.get("output")
            or raw.get("output_message")
            or raw.get("preview")
            or raw.get("error")
            or ""
        )
        if ntype == "rag":
            hits_cnt = int(raw.get("hits_count") or 0)
            handoff = f"{hits_cnt} extrait(s) RAG" if hits_cnt else "Aucun extrait RAG"
        elif raw.get("status") == "error":
            handoff = "Erreur d'exécution"
        else:
            handoff = f"Sortie de {label}"

        steps.append(
            make_trace_step(
                index=idx,
                node_id=str(raw.get("node_id") or f"node-{idx}"),
                label=label,
                role=role,
                model=model_name,
                latency_ms=int(raw.get("latency_ms") or 0),
                tokens_in=int(raw.get("tokens_in") or 0),
                tokens_out=int(raw.get("tokens_out") or 0),
                tokens_per_sec=float(raw.get("tokens_per_sec") or 0.0),
                status=str(raw.get("status") or "ok"),
                input_message=in_msg,
                output_message=out_msg,
                handoff_label=handoff,
                error=raw.get("error"),
            )
        )
        if out_msg:
            prev_out = out_msg
        idx += 1

    return steps


def record_prompt_trace(
    db: Session,
    *,
    tenant_id: Optional[str],
    actor_email: str,
    source: str,
    prompt_text: str,
    final_output: str,
    steps: List[Dict[str, Any]],
    chain_id: Optional[str] = None,
    chain_name: Optional[str] = None,
    route_type: str = "boss_direct",
    tier_id: Optional[str] = None,
    status: str = "completed",
    total_latency_ms: int = 0,
    total_tokens: int = 0,
    models_used: Optional[List[str]] = None,
    trace_id: Optional[str] = None,
) -> Optional[PromptTrace]:
    """Enregistre une trace complète d'exécution de prompt sans jamais bloquer la requête."""
    try:
        clean_steps = _strip_internal_step_fields(steps)
        if models_used is None:
            models_used = _extract_models(clean_steps)

        if total_latency_ms <= 0 and clean_steps:
            total_latency_ms = sum(int(st.get("latency_ms") or 0) for st in clean_steps)
        if total_tokens <= 0 and clean_steps:
            total_tokens = sum(
                int(st.get("tokens_in") or 0) + int(st.get("tokens_out") or 0)
                for st in clean_steps
            )

        trace = PromptTrace(
            id=trace_id or f"tr-{uuid.uuid4().hex[:10]}",
            tenant_id=tenant_id,
            actor_email=actor_email or "system",
            source=source,
            prompt_text=_clip(prompt_text, 4000),
            final_output=_clip(final_output, MAX_TEXT_LEN),
            chain_id=chain_id,
            chain_name=chain_name,
            route_type=route_type,
            tier_id=tier_id,
            status=status,
            total_latency_ms=max(0, int(total_latency_ms)),
            total_tokens=max(0, int(total_tokens)),
            models_used=models_used,
            steps=clean_steps,
        )
        db.add(trace)
        db.commit()
        db.refresh(trace)
        snap = {
            "status": status,
            "chain_name": chain_name or route_type,
            "total_latency_ms": max(0, int(total_latency_ms)),
            "finished_at": time.time(),
        }
        with _LIVE_LOCK:
            if tenant_id:
                _LAST_FINISHED[tenant_id] = snap
            _LAST_FINISHED["*"] = snap
        return trace
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        return None
