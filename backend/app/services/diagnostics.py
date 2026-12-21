"""Moteur de diagnostic de santé et classification des pannes de chaîne."""

from datetime import datetime, timezone
from typing import Any, Dict, List
import uuid
from sqlalchemy.orm import Session

from app.models import AgentChain, Connector, Incident


def recompute_chain_health(db: Session, chain: AgentChain) -> str:
    """Recalcule le statut global de la chaîne à partir de l'état individuel des nœuds."""
    nodes = list(chain.nodes or [])
    down_count = 0
    degraded_count = 0
    latencies: List[int] = []
    tps_values: List[float] = []
    success_values: List[float] = []

    for node in nodes:
        data = node.get("data", {})
        status = data.get("status", "operational")
        metrics = data.get("metrics", {})
        if status == "down":
            down_count += 1
        elif status == "degraded":
            degraded_count += 1

        ttft = metrics.get("ttft_ms")
        if isinstance(ttft, (int, float)) and ttft > 0:
            latencies.append(int(ttft))
        tps = metrics.get("tokens_per_sec")
        if isinstance(tps, (int, float)) and tps > 0:
            tps_values.append(float(tps))
        sr = metrics.get("success_rate")
        if isinstance(sr, (int, float)):
            success_values.append(float(sr))

    if down_count > 0:
        chain.status = "down"
    elif degraded_count > 0:
        chain.status = "degraded"
    else:
        chain.status = "operational"

    chain.avg_latency_ms = int(sum(latencies) / len(latencies)) if latencies else 0
    chain.avg_tokens_per_sec = round(sum(tps_values) / len(tps_values), 1) if tps_values else 0.0
    chain.success_rate = round(min(success_values), 1) if success_values else 100.0

    # Met à jour le style des arêtes selon la santé source/cible
    node_status_map = {n["id"]: n.get("data", {}).get("status", "operational") for n in nodes}
    updated_edges = []
    for edge in chain.edges or []:
        e = dict(edge)
        src_s = node_status_map.get(e.get("source"), "operational")
        tgt_s = node_status_map.get(e.get("target"), "operational")
        if src_s == "down" or tgt_s == "down":
            e["data"] = {**(e.get("data") or {}), "status": "error"}
            e["animated"] = src_s != "down"
        elif src_s == "degraded" or tgt_s == "degraded":
            e["data"] = {**(e.get("data") or {}), "status": "warning"}
            e["animated"] = True
        else:
            e["data"] = {**(e.get("data") or {}), "status": "ok"}
            e["animated"] = True
        updated_edges.append(e)
    chain.edges = updated_edges
    chain.updated_at = datetime.now(timezone.utc)
    return chain.status


def classify_error_code(error_message: str) -> str:
    msg = (error_message or "").lower()
    if "timeout" in msg:
        return "ERR_CONN_TIMEOUT"
    if "refus" in msg or "connect" in msg:
        return "ERR_CONN_REFUSED"
    if "ram" in msg or "mémoire" in msg or "oom" in msg:
        return "ERR_OOM"
    if "nas" in msg or "dossier" in msg:
        return "ERR_NAS_UNREACHABLE"
    if "introuvable" in msg or "404" in msg or "model" in msg:
        return "ERR_MODEL_NOT_FOUND"
    return "ERR_UNKNOWN"


def record_incident(
    db: Session,
    chain: AgentChain,
    node_id: str,
    node_label: str,
    error_message: str,
    severity: str = "error",
    suggested_action: str = "failover",
    technical_detail: str = "",
) -> Incident:
    error_code = classify_error_code(error_message)
    existing = (
        db.query(Incident)
        .filter(
            Incident.chain_id == chain.id,
            Incident.node_id == node_id,
            Incident.resolved.is_(False),
        )
        .first()
    )
    if existing:
        existing.probable_cause = error_message
        existing.error_code = error_code
        existing.severity = severity
        existing.technical_detail = technical_detail or existing.technical_detail
        existing.created_at = datetime.now(timezone.utc)
        return existing

    inc = Incident(
        id=f"inc-{uuid.uuid4().hex[:10]}",
        tenant_id=chain.tenant_id,
        chain_id=chain.id,
        node_id=node_id,
        node_label=node_label,
        severity=severity,
        error_code=error_code,
        probable_cause=error_message,
        technical_detail=technical_detail or f"code={error_code} | node={node_id} | prompt_bytes=anonymized",
        suggested_action=suggested_action,
        resolved=False,
    )
    db.add(inc)
    return inc


def resolve_node_incidents(db: Session, chain_id: str, node_id: str) -> int:
    open_items = (
        db.query(Incident)
        .filter(
            Incident.chain_id == chain_id,
            Incident.node_id == node_id,
            Incident.resolved.is_(False),
        )
        .all()
    )
    now = datetime.now(timezone.utc)
    for item in open_items:
        item.resolved = True
        item.resolved_at = now
    return len(open_items)


def build_chain_diagnostic(db: Session, chain: AgentChain) -> Dict[str, Any]:
    """Synthèse complète de diagnostic exploitable par le panneau latéral et le Chef."""
    issues = []
    connectors = {
        c.id: c for c in db.query(Connector).filter(Connector.tenant_id == chain.tenant_id).all()
    }
    fallback_connectors = [
        {"id": c.id, "name": c.name, "connector_type": c.connector_type, "default_model": c.default_model}
        for c in connectors.values()
        if c.status == "online"
    ]

    for node in chain.nodes or []:
        data = node.get("data", {})
        status = data.get("status", "operational")
        if status in ("down", "degraded"):
            issues.append({
                "node_id": node["id"],
                "node_label": data.get("label", node["id"]),
                "status": status,
                "connector_id": data.get("connector_id"),
                "connector_name": data.get("connector_name"),
                "model": data.get("model"),
                "probable_cause": data.get("last_error") or (
                    "Latence supérieure au seuil recommandé (> 1 200 ms)."
                    if status == "degraded"
                    else "Service moteur inaccessible."
                ),
                "error_code": data.get("last_error_code") or ("WARN_HIGH_LATENCY" if status == "degraded" else "ERR_CONN_TIMEOUT"),
                "timestamp": data.get("last_error_at") or datetime.now(timezone.utc).isoformat(),
                "fallback_options": [
                    f for f in fallback_connectors if f["id"] != data.get("connector_id")
                ],
            })

    return {
        "chain_id": chain.id,
        "chain_name": chain.name,
        "status": chain.status,
        "issues_count": len(issues),
        "issues": issues,
        "fallback_connectors": fallback_connectors,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
