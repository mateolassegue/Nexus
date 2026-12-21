"""Connecteurs Plug-and-Play (llama.cpp, Ollama, MLX, vLLM, LiteLLM, custom)."""

from datetime import datetime, timezone
from typing import List, Optional
import uuid
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import AgentChain, Connector, User
from app.schemas import ConnectorCreate, ConnectorOut, ConnectorTestResult, ConnectorUpdate
from app.security import (
    assert_tenant_access,
    encrypt_secret,
    get_current_user,
    log_audit,
    mask_secret,
    resolve_effective_tenant_id,
)
from app.services.ai_connector import CONNECTOR_PRESETS, test_connector, validate_connector_url
from app.services.diagnostics import recompute_chain_health, resolve_node_incidents, record_incident
import copy

router = APIRouter(prefix="/api/connectors", tags=["Connecteurs IA"])


def _serialize_connector(c: Connector) -> ConnectorOut:
    return ConnectorOut(
        id=c.id,
        tenant_id=c.tenant_id,
        name=c.name,
        connector_type=c.connector_type,
        base_url=c.base_url,
        has_api_key=bool(c.api_key_encrypted),
        api_key_masked=mask_secret(c.api_key_encrypted),
        default_model=c.default_model,
        available_models=c.available_models or [],
        status=c.status,
        last_latency_ms=c.last_latency_ms,
        last_error=c.last_error,
        last_checked_at=c.last_checked_at,
        is_simulated=c.is_simulated,
        simulated_error=c.simulated_error,
        updated_at=c.updated_at,
    )


@router.get("/presets", summary="Modèles de connecteurs supportés")
def list_connector_presets():
    return CONNECTOR_PRESETS


@router.get("", response_model=List[ConnectorOut], summary="Liste des connecteurs de l'entreprise")
def list_connectors(
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    query = db.query(Connector)
    if user.role == "admin_plateforme" and not tenant_id:
        items = query.order_by(Connector.created_at.asc()).all()
    else:
        eff_tid = resolve_effective_tenant_id(user, tenant_id)
        items = query.filter(Connector.tenant_id == eff_tid).order_by(Connector.created_at.asc()).all()
    return [_serialize_connector(c) for c in items]


@router.post("", response_model=ConnectorOut, status_code=status.HTTP_201_CREATED, summary="Déclarer un moteur IA externe")
def create_connector(
    payload: ConnectorCreate,
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tid = resolve_effective_tenant_id(user, tenant_id)
    try:
        clean_url = validate_connector_url(payload.base_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    conn = Connector(
        id=f"conn-{uuid.uuid4().hex[:8]}",
        tenant_id=eff_tid,
        name=payload.name.strip(),
        connector_type=payload.connector_type.strip(),
        base_url=clean_url,
        api_key_encrypted=encrypt_secret(payload.api_key) if payload.api_key else None,
        default_model=payload.default_model.strip(),
        available_models=[payload.default_model.strip()],
        status="unknown",
        is_simulated=payload.is_simulated,
        simulated_error=(payload.simulated_error or None),
    )
    db.add(conn)
    db.commit()
    db.refresh(conn)
    log_audit(db, user.email, "CONNECTOR_CREATED", "connector", conn.id, eff_tid, detail=f"{conn.connector_type} · {conn.name}")
    return _serialize_connector(conn)


@router.put("/{connector_id}", response_model=ConnectorOut, summary="Modifier un connecteur")
def update_connector(
    connector_id: str,
    payload: ConnectorUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    conn = db.query(Connector).filter(Connector.id == connector_id).first()
    if not conn:
        raise HTTPException(status_code=404, detail="Connecteur introuvable.")
    assert_tenant_access(user, conn.tenant_id)

    data = payload.model_dump(exclude_unset=True)
    if "base_url" in data and data["base_url"] is not None:
        try:
            data["base_url"] = validate_connector_url(data["base_url"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    if "simulated_error" in data:
        data["simulated_error"] = data["simulated_error"] or None
    if "api_key" in data:
        new_key = data.pop("api_key")
        if new_key is not None and new_key.strip() != "":
            conn.api_key_encrypted = encrypt_secret(new_key.strip())
    for field, value in data.items():
        setattr(conn, field, value)
    db.commit()
    db.refresh(conn)
    log_audit(db, user.email, "CONNECTOR_UPDATED", "connector", conn.id, conn.tenant_id, detail=conn.name)
    return _serialize_connector(conn)


@router.delete("/{connector_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Supprimer un connecteur")
def delete_connector(
    connector_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    conn = db.query(Connector).filter(Connector.id == connector_id).first()
    if not conn:
        raise HTTPException(status_code=404, detail="Connecteur introuvable.")
    assert_tenant_access(user, conn.tenant_id)
    tid = conn.tenant_id
    # Détache proprement les références dans les chaînes de l'entreprise
    chains = db.query(AgentChain).filter(AgentChain.tenant_id == tid).all()
    for ch in chains:
        nodes = copy.deepcopy(ch.nodes or [])
        changed = False
        for n in nodes:
            if n.get("data", {}).get("connector_id") == connector_id:
                n["data"]["connector_id"] = ""
                n["data"]["connector_name"] = "Connecteur supprimé"
                n["data"]["status"] = "down"
                n["data"]["last_error"] = "Connecteur supprimé — veuillez rebrancher ce bloc."
                n["data"]["last_error_code"] = "ERR_CONN_MISSING"
                changed = True
        if changed:
            ch.nodes = nodes
            recompute_chain_health(db, ch)
    db.delete(conn)
    db.commit()
    log_audit(db, user.email, "CONNECTOR_DELETED", "connector", connector_id, tid, detail="Suppression connecteur")
    return None


@router.post("/{connector_id}/test", response_model=ConnectorTestResult, summary="Tester la disponibilité réelle (/v1/models)")
async def run_connector_test(
    connector_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    conn = db.query(Connector).filter(Connector.id == connector_id).first()
    if not conn:
        raise HTTPException(status_code=404, detail="Connecteur introuvable.")
    assert_tenant_access(user, conn.tenant_id)

    c_status, latency_ms, models, message = await test_connector(conn)

    # Synchronise la santé des nœuds impactés dans les chaînes de l'entreprise
    impacted_chain_ids: List[str] = []
    chains = db.query(AgentChain).filter(AgentChain.tenant_id == conn.tenant_id).all()
    for ch in chains:
        nodes = copy.deepcopy(ch.nodes or [])
        changed = False
        for n in nodes:
            d = n.get("data", {})
            if d.get("connector_id") == conn.id:
                changed = True
                if c_status == "online":
                    d["status"] = "operational"
                    d["last_error"] = None
                    d["last_error_code"] = None
                    d["last_error_at"] = None
                    if latency_ms:
                        d.setdefault("metrics", {})["ttft_ms"] = latency_ms
                    resolve_node_incidents(db, ch.id, n["id"])
                elif c_status == "degraded":
                    d["status"] = "degraded"
                    d["last_error"] = message
                    d["last_error_code"] = "WARN_HIGH_LATENCY"
                    d["last_error_at"] = datetime.now(timezone.utc).isoformat()
                    record_incident(db, ch, n["id"], d.get("label", n["id"]), message, severity="warning", suggested_action="retest")
                else:
                    d["status"] = "down"
                    d["last_error"] = message
                    d["last_error_code"] = "ERR_CONN_TIMEOUT" if "timeout" in message.lower() else "ERR_CONN_REFUSED"
                    d["last_error_at"] = datetime.now(timezone.utc).isoformat()
                    record_incident(db, ch, n["id"], d.get("label", n["id"]), message, severity="error", suggested_action="failover")
        if changed:
            ch.nodes = nodes
            recompute_chain_health(db, ch)
            impacted_chain_ids.append(ch.id)

    db.commit()
    log_audit(
        db,
        user.email,
        "CONNECTOR_TESTED",
        "connector",
        conn.id,
        conn.tenant_id,
        status_code=200 if c_status == "online" else 504,
        latency_ms=latency_ms,
        detail=message[:200],
    )
    return ConnectorTestResult(
        connector_id=conn.id,
        status=c_status,
        latency_ms=latency_ms,
        models=models,
        impacted_chain_ids=impacted_chain_ids,
        message=message,
        checked_at=conn.last_checked_at or datetime.now(timezone.utc),
    )
