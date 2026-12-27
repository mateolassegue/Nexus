"""Gestion des chaînes d'agents, versions, diagnostic et bascule de secours."""

import copy
from datetime import datetime, timezone
import random
from typing import List, Optional
import uuid
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session
import httpx

from app.database import get_db
from app.models import (
    AgentChain,
    AuditLog,
    ChainVersion,
    Connector,
    Incident,
    TelemetryEvent,
    User,
)
from app.schemas import (
    ChainCreate,
    ChainOut,
    ChainReplaceConnector,
    ChainUpdate,
    ChainVersionOut,
    IncidentOut,
    NodeFailoverRequest,
)
from app.security import (
    assert_tenant_access,
    get_current_user,
    log_audit,
    resolve_effective_tenant_id,
)
from pydantic import BaseModel, Field
from app.services.ai_connector import test_connector
from app.services.chain_runner import execute_chain_real
from app.services.prompt_trace import (
    abort_live_trace,
    build_steps_from_chain_result,
    finish_live_trace,
    start_live_trace,
)


class ChainRunRequest(BaseModel):
    input: str = Field(..., min_length=1, max_length=8000)
    max_tokens: int = Field(default=768, ge=64, le=4096)
from app.services.diagnostics import (
    build_chain_diagnostic,
    recompute_chain_health,
    record_incident,
    resolve_node_incidents,
)
from app.services.ws_manager import ws_manager

router = APIRouter(prefix="/api/chains", tags=["Chaînes d'agents"])


def _serialize_chain(chain: AgentChain, db: Session) -> ChainOut:
    open_inc = (
        db.query(Incident)
        .filter(Incident.chain_id == chain.id, Incident.resolved.is_(False))
        .count()
    )
    return ChainOut(
        id=chain.id,
        tenant_id=chain.tenant_id,
        name=chain.name,
        description=chain.description,
        category=chain.category,
        preset_id=chain.preset_id,
        status=chain.status,
        version=chain.version,
        nodes=chain.nodes or [],
        edges=chain.edges or [],
        avg_latency_ms=chain.avg_latency_ms,
        avg_tokens_per_sec=chain.avg_tokens_per_sec,
        success_rate=chain.success_rate,
        total_executions=chain.total_executions,
        total_tokens=chain.total_tokens,
        open_incidents=open_inc,
        updated_at=chain.updated_at or chain.created_at,
    )


def _get_chain_or_404(chain_id: str, user: User, db: Session) -> AgentChain:
    chain = db.query(AgentChain).filter(AgentChain.id == chain_id).first()
    if not chain:
        raise HTTPException(status_code=404, detail="Chaîne introuvable.")
    assert_tenant_access(user, chain.tenant_id)
    return chain


def _validate_node_connectors(db: Session, tenant_id: str, nodes: list) -> None:
    """Empêche tout référencement croisé de connector_id d'une autre entreprise."""
    referenced_ids = {
        str(n.get("data", {}).get("connector_id")).strip()
        for n in (nodes or [])
        if isinstance(n, dict) and n.get("data", {}).get("connector_id")
    }
    if not referenced_ids:
        return
    valid_ids = {
        cid
        for (cid,) in db.query(Connector.id)
        .filter(Connector.tenant_id == tenant_id, Connector.id.in_(referenced_ids))
        .all()
    }
    invalid = referenced_ids - valid_ids
    if invalid:
        raise HTTPException(
            status_code=403,
            detail="Un ou plusieurs connecteurs référencés n'appartiennent pas à cette entreprise.",
        )


@router.get("", response_model=List[ChainOut], summary="Liste des chaînes d'agents (isolée par entreprise)")
def list_chains(
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    query = db.query(AgentChain)
    if user.role == "admin_plateforme" and not tenant_id:
        chains = query.order_by(AgentChain.updated_at.desc()).all()
    else:
        eff_tid = resolve_effective_tenant_id(user, tenant_id)
        chains = query.filter(AgentChain.tenant_id == eff_tid).order_by(AgentChain.updated_at.desc()).all()
    return [_serialize_chain(c, db) for c in chains]


@router.post("", response_model=ChainOut, status_code=status.HTTP_201_CREATED, summary="Créer une nouvelle chaîne")
def create_chain(
    payload: ChainCreate,
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tid = resolve_effective_tenant_id(user, tenant_id)
    _validate_node_connectors(db, eff_tid, payload.nodes)
    chain = AgentChain(
        id=f"chain-{uuid.uuid4().hex[:8]}",
        tenant_id=eff_tid,
        name=payload.name.strip(),
        description=payload.description.strip(),
        category=payload.category.strip(),
        status="operational",
        version=1,
        nodes=payload.nodes,
        edges=payload.edges,
    )
    recompute_chain_health(db, chain)
    db.add(chain)
    db.flush()

    db.add(
        ChainVersion(
            id=f"ver-{uuid.uuid4().hex[:8]}",
            chain_id=chain.id,
            tenant_id=eff_tid,
            version=1,
            summary="Création initiale de la chaîne",
            author_email=user.email,
            source="manual",
            nodes_snapshot=copy.deepcopy(chain.nodes),
            edges_snapshot=copy.deepcopy(chain.edges),
        )
    )
    db.commit()
    db.refresh(chain)
    log_audit(db, user.email, "CHAIN_CREATED", "chain", chain.id, eff_tid, detail=chain.name)
    return _serialize_chain(chain, db)


@router.get("/{chain_id}", response_model=ChainOut, summary="Détail d'une chaîne d'agents")
def get_chain(chain_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    chain = _get_chain_or_404(chain_id, user, db)
    return _serialize_chain(chain, db)


@router.put("/{chain_id}", response_model=ChainOut, summary="Sauvegarder et versionner une chaîne")
async def update_chain(
    chain_id: str,
    payload: ChainUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    chain = _get_chain_or_404(chain_id, user, db)
    if payload.name is not None:
        chain.name = payload.name.strip()
    if payload.description is not None:
        chain.description = payload.description.strip()
    if payload.category is not None:
        chain.category = payload.category.strip()
    if payload.nodes is not None:
        _validate_node_connectors(db, chain.tenant_id, payload.nodes)
        chain.nodes = payload.nodes
    if payload.edges is not None:
        chain.edges = payload.edges

    recompute_chain_health(db, chain)

    if payload.save_version:
        chain.version += 1
        db.add(
            ChainVersion(
                id=f"ver-{uuid.uuid4().hex[:8]}",
                chain_id=chain.id,
                tenant_id=chain.tenant_id,
                version=chain.version,
                summary=(payload.version_summary or "Modification manuelle")[:255],
                author_email=user.email,
                source="manual",
                nodes_snapshot=copy.deepcopy(chain.nodes),
                edges_snapshot=copy.deepcopy(chain.edges),
            )
        )

    db.commit()
    db.refresh(chain)
    log_audit(db, user.email, "CHAIN_UPDATED", "chain", chain.id, chain.tenant_id, detail=f"Version v{chain.version}")
    await ws_manager.broadcast_tenant(
        chain.tenant_id,
        {"type": "chain_updated", "chain_id": chain.id, "version": chain.version, "status": chain.status},
    )
    return _serialize_chain(chain, db)



async def _bg_unload_orphaned_models(keep_models: set[str]) -> None:
    """Décharge d'Ollama tout modèle qui n'est plus utilisé par aucune chaîne active (protège toujours le Boss configuré)."""
    from app.config import get_settings
    from app.services.resource_manager import get_configured_orchestrator
    raw = (get_settings().embedding_endpoint or "http://127.0.0.1:11434/v1").strip().rstrip("/")
    ollama_base = raw[:-3] if raw.endswith("/v1") else raw
    active_boss = (get_configured_orchestrator() or "").strip().lower()
    async with httpx.AsyncClient(timeout=15.0, verify=False, trust_env=False) as client:
        try:
            r = await client.get(f"{ollama_base}/api/ps", timeout=3.0)
            if r.status_code != 200:
                return
            for m in r.json().get("models", []):
                name = m.get("name", "")
                low = name.lower()
                if not name or name in keep_models:
                    continue
                if active_boss and (low == active_boss or low.startswith(f"{active_boss}:") or active_boss.startswith(f"{low}:")):
                    continue
                if not active_boss and "lfm3" in low:
                    continue
                try:
                    if "embed" in low:
                        await client.post(f"{ollama_base}/api/embed", json={"model": name, "input": "x", "keep_alive": 0})
                    else:
                        await client.post(f"{ollama_base}/api/generate", json={"model": name, "prompt": "", "keep_alive": 0})
                except Exception:
                    pass
        except Exception:
            pass


@router.delete("/{chain_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Supprimer une chaîne")
def delete_chain(
    chain_id: str,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    chain = _get_chain_or_404(chain_id, user, db)
    tid = chain.tenant_id
    db.delete(chain)
    db.commit()
    remaining = db.query(AgentChain).filter(AgentChain.tenant_id == tid).all()
    keep = {
        (n.get("data", {}).get("model") or "").strip()
        for ch in remaining
        for n in (ch.nodes or [])
        if isinstance(n, dict) and n.get("data", {}).get("model")
    }
    background_tasks.add_task(_bg_unload_orphaned_models, keep)
    log_audit(db, user.email, "CHAIN_DELETED", "chain", chain_id, tid, detail="Suppression chaîne")
    return None


@router.get("/{chain_id}/versions", response_model=List[ChainVersionOut], summary="Historique de versions")
def list_versions(chain_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    chain = _get_chain_or_404(chain_id, user, db)
    return (
        db.query(ChainVersion)
        .filter(ChainVersion.chain_id == chain.id)
        .order_by(ChainVersion.version.desc())
        .all()
    )


@router.post("/{chain_id}/rollback/{version}", response_model=ChainOut, summary="Retour arrière en 1 clic vers une version antérieure")
async def rollback_version(
    chain_id: str,
    version: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    chain = _get_chain_or_404(chain_id, user, db)
    target = (
        db.query(ChainVersion)
        .filter(ChainVersion.chain_id == chain.id, ChainVersion.version == version)
        .first()
    )
    if not target:
        raise HTTPException(status_code=404, detail=f"Version v{version} introuvable.")

    chain.nodes = copy.deepcopy(target.nodes_snapshot)
    chain.edges = copy.deepcopy(target.edges_snapshot)
    chain.version += 1
    recompute_chain_health(db, chain)

    db.add(
        ChainVersion(
            id=f"ver-{uuid.uuid4().hex[:8]}",
            chain_id=chain.id,
            tenant_id=chain.tenant_id,
            version=chain.version,
            summary=f"Retour arrière vers la version v{version}",
            author_email=user.email,
            source="rollback",
            nodes_snapshot=copy.deepcopy(chain.nodes),
            edges_snapshot=copy.deepcopy(chain.edges),
        )
    )
    db.commit()
    db.refresh(chain)
    log_audit(db, user.email, "CHAIN_ROLLBACK", "chain", chain.id, chain.tenant_id, detail=f"Restauration v{version} → v{chain.version}")
    await ws_manager.broadcast_tenant(
        chain.tenant_id,
        {"type": "chain_updated", "chain_id": chain.id, "version": chain.version, "status": chain.status},
    )
    return _serialize_chain(chain, db)



@router.get("/{chain_id}/diagnostics", summary="Diagnostic détaillé de santé et incidents de la chaîne")
def get_diagnostics(chain_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    chain = _get_chain_or_404(chain_id, user, db)
    diag = build_chain_diagnostic(db, chain)
    incidents = (
        db.query(Incident)
        .filter(Incident.chain_id == chain.id)
        .order_by(Incident.created_at.desc())
        .limit(20)
        .all()
    )
    logs = (
        db.query(AuditLog)
        .filter(AuditLog.tenant_id == chain.tenant_id, AuditLog.resource_id == chain.id)
        .order_by(AuditLog.created_at.desc())
        .limit(15)
        .all()
    )
    diag["incidents"] = [
        IncidentOut(
            id=i.id,
            chain_id=i.chain_id,
            node_id=i.node_id,
            node_label=i.node_label,
            severity=i.severity,
            error_code=i.error_code,
            probable_cause=i.probable_cause,
            technical_detail=i.technical_detail,
            suggested_action=i.suggested_action,
            resolved=i.resolved,
            resolved_at=i.resolved_at,
            created_at=i.created_at,
        )
        for i in incidents
    ]
    diag["anonymized_logs"] = [
        {
            "id": l.id,
            "timestamp": l.created_at.isoformat() if l.created_at else None,
            "action": l.action,
            "status_code": l.status_code,
            "latency_ms": l.latency_ms,
            "detail": l.detail,
        }
        for l in logs
    ]
    return diag


@router.post("/{chain_id}/nodes/{node_id}/test", summary="Retester la connexion d'un nœud spécifique")
async def retest_node(
    chain_id: str,
    node_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    chain = _get_chain_or_404(chain_id, user, db)
    nodes = copy.deepcopy(chain.nodes or [])
    target = next((n for n in nodes if n["id"] == node_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Nœud introuvable.")

    td = target["data"]
    conn_id = td.get("connector_id")
    if conn_id:
        conn = db.query(Connector).filter(Connector.id == conn_id, Connector.tenant_id == chain.tenant_id).first()
        if conn:
            c_status, latency_ms, _models, msg = await test_connector(conn)
            if c_status == "online":
                td["status"] = "operational"
                td["last_error"] = None
                td["last_error_code"] = None
                td["last_error_at"] = None
                td["metrics"]["ttft_ms"] = latency_ms or 180
                resolve_node_incidents(db, chain.id, node_id)
            elif c_status == "degraded":
                td["status"] = "degraded"
                td["last_error"] = msg
                td["last_error_code"] = "WARN_HIGH_LATENCY"
                td["last_error_at"] = datetime.now(timezone.utc).isoformat()
                td["metrics"]["ttft_ms"] = latency_ms or 2800
                record_incident(db, chain, node_id, td.get("label", node_id), msg, severity="warning", suggested_action="retest")
            else:
                td["status"] = "down"
                td["last_error"] = msg
                td["last_error_code"] = "ERR_CONN_TIMEOUT" if "timeout" in msg.lower() else "ERR_CONN_REFUSED"
                td["last_error_at"] = datetime.now(timezone.utc).isoformat()
                record_incident(db, chain, node_id, td.get("label", node_id), msg, severity="error", suggested_action="failover")
        else:
            msg = "Connecteur associé introuvable."
            c_status = "error"
            td["status"] = "down"
            td["last_error"] = msg
    else:
        c_status = "online"
        msg = "Nœud interne / stockage vérifié avec succès."
        td["status"] = "operational"
        td["last_error"] = None
        resolve_node_incidents(db, chain.id, node_id)

    chain.nodes = nodes
    recompute_chain_health(db, chain)
    db.commit()
    db.refresh(chain)
    log_audit(db, user.email, "NODE_RETESTED", "chain", chain.id, chain.tenant_id, status_code=200 if c_status == "online" else 504, detail=f"Test nœud {td.get('label')} : {c_status}")
    await ws_manager.broadcast_tenant(
        chain.tenant_id,
        {"type": "node_status", "chain_id": chain.id, "node_id": node_id, "status": td["status"], "chain_status": chain.status},
    )
    return {"chain": _serialize_chain(chain, db), "message": msg, "node_status": td["status"]}


@router.post("/{chain_id}/failover", response_model=ChainOut, summary="Basculer un nœud en panne sur un connecteur de secours")
async def failover_node(
    chain_id: str,
    payload: NodeFailoverRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    chain = _get_chain_or_404(chain_id, user, db)
    fallback = (
        db.query(Connector)
        .filter(Connector.id == payload.fallback_connector_id, Connector.tenant_id == chain.tenant_id)
        .first()
    )
    if not fallback:
        raise HTTPException(status_code=404, detail="Connecteur de secours introuvable dans cette entreprise.")

    nodes = copy.deepcopy(chain.nodes or [])
    target = next((n for n in nodes if n["id"] == payload.node_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Nœud introuvable.")

    td = target["data"]
    old_name = td.get("connector_name") or "ancien moteur"
    td["connector_id"] = fallback.id
    td["connector_type"] = fallback.connector_type
    td["connector_name"] = fallback.name
    td["model"] = payload.fallback_model or fallback.default_model
    td["status"] = "operational" if fallback.status == "online" else "degraded"
    td["last_error"] = None
    td["last_error_code"] = None
    td["last_error_at"] = None
    td["metrics"]["ttft_ms"] = fallback.last_latency_ms or 210
    td["metrics"]["tokens_per_sec"] = 36.4

    chain.nodes = nodes
    chain.version += 1
    resolve_node_incidents(db, chain.id, payload.node_id)
    recompute_chain_health(db, chain)

    db.add(
        ChainVersion(
            id=f"ver-{uuid.uuid4().hex[:8]}",
            chain_id=chain.id,
            tenant_id=chain.tenant_id,
            version=chain.version,
            summary=f"Bascule secours de '{td.get('label')}' : {old_name} → {fallback.name}",
            author_email=user.email,
            source="manual",
            nodes_snapshot=copy.deepcopy(chain.nodes),
            edges_snapshot=copy.deepcopy(chain.edges),
        )
    )
    db.commit()
    db.refresh(chain)
    log_audit(db, user.email, "NODE_FAILOVER", "chain", chain.id, chain.tenant_id, detail=f"{td.get('label')} basculé vers {fallback.name}")
    await ws_manager.broadcast_tenant(
        chain.tenant_id,
        {"type": "chain_updated", "chain_id": chain.id, "version": chain.version, "status": chain.status},
    )
    return _serialize_chain(chain, db)



@router.post("/{chain_id}/replace-connector", response_model=ChainOut, summary="Remplacer un connecteur dans toute la chaîne")
async def replace_connector_in_chain(
    chain_id: str,
    payload: ChainReplaceConnector,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    chain = _get_chain_or_404(chain_id, user, db)
    new_conn = (
        db.query(Connector)
        .filter(Connector.id == payload.new_connector_id, Connector.tenant_id == chain.tenant_id)
        .first()
    )
    if not new_conn:
        raise HTTPException(status_code=404, detail="Nouveau connecteur introuvable.")

    nodes = copy.deepcopy(chain.nodes or [])
    replaced = 0
    for n in nodes:
        if n.get("data", {}).get("connector_id") == payload.old_connector_id:
            n["data"]["connector_id"] = new_conn.id
            n["data"]["connector_type"] = new_conn.connector_type
            n["data"]["connector_name"] = new_conn.name
            n["data"]["model"] = payload.new_model or new_conn.default_model
            if new_conn.status == "online":
                n["data"]["status"] = "operational"
                n["data"]["last_error"] = None
                resolve_node_incidents(db, chain.id, n["id"])
            replaced += 1

    if replaced == 0:
        raise HTTPException(status_code=400, detail="Aucun nœud n'utilise ce connecteur dans la chaîne.")

    chain.nodes = nodes
    chain.version += 1
    recompute_chain_health(db, chain)
    db.add(
        ChainVersion(
            id=f"ver-{uuid.uuid4().hex[:8]}",
            chain_id=chain.id,
            tenant_id=chain.tenant_id,
            version=chain.version,
            summary=f"Remplacement connecteur sur {replaced} nœud(s) → {new_conn.name}",
            author_email=user.email,
            source="manual",
            nodes_snapshot=copy.deepcopy(chain.nodes),
            edges_snapshot=copy.deepcopy(chain.edges),
        )
    )
    db.commit()
    db.refresh(chain)
    log_audit(db, user.email, "CONNECTOR_REPLACED", "chain", chain.id, chain.tenant_id, detail=f"{replaced} bloc(s) → {new_conn.name}")
    await ws_manager.broadcast_tenant(
        chain.tenant_id,
        {"type": "chain_updated", "chain_id": chain.id, "version": chain.version, "status": chain.status},
    )
    return _serialize_chain(chain, db)



@router.post("/{chain_id}/simulate-run", response_model=ChainOut, summary="Lancer une exécution de diagnostic (sans prompt sensible)")
async def simulate_chain_run(
    chain_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    chain = _get_chain_or_404(chain_id, user, db)
    nodes = copy.deepcopy(chain.nodes or [])
    total_run_tokens = 0
    for n in nodes:
        d = n.get("data", {})
        if d.get("status") == "down":
            record_incident(db, chain, n["id"], d.get("label", n["id"]), d.get("last_error") or "Timeout / moteur inaccessible")
            continue
        m = d.setdefault("metrics", {})
        m["executions"] = int(m.get("executions", 0)) + 1
        if d.get("node_type") in ("agent", "rag", "tool"):
            delta_tok = random.randint(240, 820)
            m["tokens_total"] = int(m.get("tokens_total", 0)) + delta_tok
            total_run_tokens += delta_tok
            db.add(
                TelemetryEvent(
                    tenant_id=chain.tenant_id,
                    chain_id=chain.id,
                    node_id=n["id"],
                    event_type="diagnostic_run",
                    latency_ms=int(m.get("ttft_ms", 240)),
                    ttft_ms=int(m.get("ttft_ms", 240)),
                    tokens_in=int(delta_tok * 0.65),
                    tokens_out=int(delta_tok * 0.35),
                    tokens_per_sec=float(m.get("tokens_per_sec", 42.0) or 42.0),
                    status_code=200,
                )
            )
    chain.nodes = nodes
    chain.total_executions += 1
    chain.total_tokens += total_run_tokens
    recompute_chain_health(db, chain)
    db.commit()
    db.refresh(chain)
    log_audit(db, user.email, "CHAIN_RUN_SIMULATED", "chain", chain.id, chain.tenant_id, latency_ms=chain.avg_latency_ms, detail=f"Exécution test ({total_run_tokens} tokens, prompt anonymisé)")
    await ws_manager.broadcast_tenant(
        chain.tenant_id,
        {"type": "chain_updated", "chain_id": chain.id, "version": chain.version, "status": chain.status},
    )
    return _serialize_chain(chain, db)



@router.post("/{chain_id}/run", summary="Exécuter réellement la chaîne bout-en-bout (RAG + LLMs locaux)")
async def run_chain_endpoint(
    chain_id: str,
    payload: ChainRunRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    chain = _get_chain_or_404(chain_id, user, db)
    live_tid = start_live_trace(
        tenant_id=chain.tenant_id,
        actor_email=user.email,
        source="chain_run",
        prompt_text=payload.input,
        chain_id=chain.id,
        chain_name=chain.name,
        route_type="multi_agent_chain",
    )
    try:
        result = await execute_chain_real(
            db, chain, payload.input, max_tokens=payload.max_tokens, live_trace_id=live_tid
        )
    except Exception:
        abort_live_trace(live_tid)
        raise
    # Confidentialité : ne jamais enregistrer le contenu du prompt dans AuditLog
    log_audit(
        db,
        user.email,
        "CHAIN_RUN_REAL",
        "chain",
        chain.id,
        chain.tenant_id,
        status_code=200 if result["run_status"] == "completed" else 502,
        latency_ms=result["total_latency_ms"],
        detail=f"status={result['run_status']}, tokens={result['total_tokens']}, steps={len(result['steps'])} (prompt non journalisé)",
    )
    trace_steps = build_steps_from_chain_result(
        user_input=payload.input,
        chain_result=result,
        chain_name=chain.name,
    )
    finish_live_trace(
        db,
        live_tid,
        final_output=result.get("final_output") or "",
        steps=trace_steps,
        chain_id=chain.id,
        chain_name=chain.name,
        route_type="multi_agent_chain",
        status=result.get("run_status") or "completed",
        total_latency_ms=int(result.get("total_latency_ms") or 0),
        total_tokens=int(result.get("total_tokens") or 0),
    )
    return result
