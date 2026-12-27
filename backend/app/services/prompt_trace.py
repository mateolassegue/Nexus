"""Service de traçabilité détaillée des prompts (modèles, temps, chaînes et messages intermédiaires)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional
import uuid
from sqlalchemy.orm import Session

from app.models import PromptTrace

MAX_TEXT_LEN = 6000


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
        "status": status,
        "input_message": _clip(input_message),
        "output_message": _clip(output_message),
        "handoff_label": handoff_label,
    }
    if error:
        step["error"] = _clip(error, 500)
    return step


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
) -> Optional[PromptTrace]:
    """Enregistre une trace complète d'exécution de prompt sans jamais bloquer la requête."""
    try:
        if models_used is None:
            seen: List[str] = []
            for st in steps:
                m = (st.get("model") or "").strip()
                if m and m not in seen:
                    seen.append(m)
            models_used = seen

        if total_latency_ms <= 0 and steps:
            total_latency_ms = sum(int(st.get("latency_ms") or 0) for st in steps)
        if total_tokens <= 0 and steps:
            total_tokens = sum(
                int(st.get("tokens_in") or 0) + int(st.get("tokens_out") or 0)
                for st in steps
            )

        trace = PromptTrace(
            id=f"tr-{uuid.uuid4().hex[:10]}",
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
            steps=steps,
        )
        db.add(trace)
        db.commit()
        db.refresh(trace)
        return trace
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        return None
