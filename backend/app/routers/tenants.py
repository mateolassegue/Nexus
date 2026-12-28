"""Gestion des entreprises (multi-tenant), tableau de bord et configuration NAS."""

from datetime import datetime, timedelta, timezone
from typing import List, Optional
import uuid
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import (
    AgentChain,
    AuditLog,
    Connector,
    Incident,
    PromptTrace,
    TelemetryEvent,
    Tenant,
    User,
)
from app.schemas import (
    NasConfigUpdate,
    TenantCreate,
    TenantOut,
    TenantUpdate,
    TenantUserCreate,
    TenantUserOut,
    TenantUserUpdate,
)
import re
from app.security import (
    get_current_user,
    hash_password,
    log_audit,
    require_platform_admin,
    resolve_effective_tenant_id,
)
from app.services.rag_service import check_nas_mount, check_qdrant_status

router = APIRouter(prefix="/api/tenants", tags=["Entreprises & NAS"])


def _serialize_tenant(t: Tenant, db: Session) -> TenantOut:
    return TenantOut(
        id=t.id,
        name=t.name,
        slug=t.slug,
        industry=t.industry,
        accent_color=t.accent_color,
        contact_email=t.contact_email,
        nas_host=t.nas_host,
        nas_mount_path=t.nas_mount_path,
        nas_protocol=t.nas_protocol,
        nas_status=t.nas_status,
        nas_used_gb=t.nas_used_gb,
        nas_total_gb=t.nas_total_gb,
        nas_last_check=t.nas_last_check,
        qdrant_collection=t.qdrant_collection,
        embedding_model=t.embedding_model,
        indexed_documents=t.indexed_documents,
        is_active=t.is_active,
        created_at=t.created_at,
        user_count=db.query(User).filter(User.tenant_id == t.id).count(),
        chain_count=db.query(AgentChain).filter(AgentChain.tenant_id == t.id).count(),
        connector_count=db.query(Connector).filter(Connector.tenant_id == t.id).count(),
    )


@router.get("", response_model=List[TenantOut], summary="Liste des entreprises (admin plateforme uniquement)")
def list_tenants(
    _admin: User = Depends(require_platform_admin),
    db: Session = Depends(get_db),
):
    tenants = db.query(Tenant).order_by(Tenant.created_at.asc()).all()
    return [_serialize_tenant(t, db) for t in tenants]


@router.post("", response_model=TenantOut, status_code=status.HTTP_201_CREATED, summary="Créer une nouvelle entreprise isolée")
def create_tenant(
    payload: TenantCreate,
    admin: User = Depends(require_platform_admin),
    db: Session = Depends(get_db),
):
    slug = payload.slug.strip().lower().replace(" ", "-")
    if db.query(Tenant).filter(Tenant.slug == slug).first():
        raise HTTPException(status_code=409, detail="Ce slug d'entreprise existe déjà.")

    tenant_id = f"tenant-{slug[:24]}-{uuid.uuid4().hex[:4]}"
    tenant = Tenant(
        id=tenant_id,
        name=payload.name.strip(),
        slug=slug,
        industry=payload.industry,
        accent_color=payload.accent_color,
        contact_email=payload.contact_email,
        nas_host=payload.nas_host,
        nas_mount_path=payload.nas_mount_path,
        nas_protocol=payload.nas_protocol,
        nas_status="connected",
        nas_used_gb=0.0,
        nas_total_gb=payload.nas_total_gb,
        qdrant_collection=f"{slug.replace('-', '_')}_bge_m3",
        embedding_model=payload.embedding_model or "BAAI/bge-m3",
        indexed_documents=0,
    )
    db.add(tenant)
    db.flush()

    if payload.admin_email and payload.admin_password:
        email = payload.admin_email.strip().lower()
        if db.query(User).filter(User.email == email).first():
            raise HTTPException(status_code=409, detail="Cet email utilisateur est déjà utilisé.")
        db.add(
            User(
                id=f"user-{uuid.uuid4().hex[:8]}",
                email=email,
                full_name=payload.admin_full_name or f"Opérateur {payload.name}",
                password_hash=hash_password(payload.admin_password),
                role="entreprise_user",
                tenant_id=tenant.id,
            )
        )

    db.commit()
    db.refresh(tenant)
    log_audit(
        db,
        actor_email=admin.email,
        action="TENANT_CREATED",
        resource_type="tenant",
        resource_id=tenant.id,
        tenant_id=tenant.id,
        detail=f"Création entreprise {tenant.name}",
    )
    return _serialize_tenant(tenant, db)


@router.put("/{tenant_id}", response_model=TenantOut, summary="Modifier une entreprise (admin plateforme)")
def update_tenant(
    tenant_id: str,
    payload: TenantUpdate,
    admin: User = Depends(require_platform_admin),
    db: Session = Depends(get_db),
):
    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Entreprise introuvable.")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(tenant, field, value)
    db.commit()
    db.refresh(tenant)
    log_audit(db, admin.email, "TENANT_UPDATED", "tenant", tenant.id, tenant.id, detail="Mise à jour profil")
    return _serialize_tenant(tenant, db)


@router.delete("/{tenant_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Supprimer une entreprise (admin plateforme)")
def delete_tenant(
    tenant_id: str,
    admin: User = Depends(require_platform_admin),
    db: Session = Depends(get_db),
):
    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Entreprise introuvable.")
    t_name = tenant.name
    db.delete(tenant)
    db.commit()
    log_audit(db, admin.email, "TENANT_DELETED", "tenant", tenant_id, detail=f"Suppression {t_name}")
    return None


@router.get("/{tenant_id}/users", response_model=List[TenantUserOut], summary="Lister les utilisateurs d'une entreprise (admin)")
def list_tenant_users(
    tenant_id: str,
    _admin: User = Depends(require_platform_admin),
    db: Session = Depends(get_db),
):
    if not db.query(Tenant).filter(Tenant.id == tenant_id).first():
        raise HTTPException(status_code=404, detail="Entreprise introuvable.")
    return (
        db.query(User)
        .filter(User.tenant_id == tenant_id)
        .order_by(User.created_at.asc())
        .all()
    )


@router.post("/{tenant_id}/users", response_model=TenantUserOut, status_code=status.HTTP_201_CREATED, summary="Créer un compte utilisateur pour une entreprise")
def create_tenant_user(
    tenant_id: str,
    payload: TenantUserCreate,
    admin: User = Depends(require_platform_admin),
    db: Session = Depends(get_db),
):
    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Entreprise introuvable.")
    email = payload.email.strip().lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail="Cet email est déjà utilisé.")
    new_user = User(
        id=f"user-{uuid.uuid4().hex[:8]}",
        email=email,
        full_name=payload.full_name.strip(),
        password_hash=hash_password(payload.password),
        role="entreprise_user",
        tenant_id=tenant.id,
        is_active=True,
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    log_audit(db, admin.email, "USER_CREATED", "user", new_user.id, tenant.id, detail=f"Création compte {new_user.email}")
    return new_user


@router.patch("/{tenant_id}/users/{user_id}", response_model=TenantUserOut, summary="Modifier / activer / désactiver un utilisateur")
def update_tenant_user(
    tenant_id: str,
    user_id: str,
    payload: TenantUserUpdate,
    admin: User = Depends(require_platform_admin),
    db: Session = Depends(get_db),
):
    target = db.query(User).filter(User.id == user_id, User.tenant_id == tenant_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable dans cette entreprise.")
    if payload.full_name is not None:
        target.full_name = payload.full_name.strip()
    if payload.is_active is not None:
        target.is_active = payload.is_active
    if payload.password is not None:
        target.password_hash = hash_password(payload.password)
    db.commit()
    db.refresh(target)
    log_audit(db, admin.email, "USER_UPDATED", "user", target.id, tenant_id, detail=f"Màj compte actif={target.is_active}")
    return target


@router.delete("/{tenant_id}/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Supprimer un utilisateur d'une entreprise")
def delete_tenant_user(
    tenant_id: str,
    user_id: str,
    admin: User = Depends(require_platform_admin),
    db: Session = Depends(get_db),
):
    target = db.query(User).filter(User.id == user_id, User.tenant_id == tenant_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable dans cette entreprise.")
    email = target.email
    db.delete(target)
    db.commit()
    log_audit(db, admin.email, "USER_DELETED", "user", user_id, tenant_id, detail=f"Suppression {email}")
    return None


@router.get("/current/dashboard", summary="Tableau de bord synthétique de l'entreprise active")
def get_dashboard(
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # Admin sans tenant_id sélectionné : vue globale multi-entreprises
    if user.role == "admin_plateforme" and not tenant_id:
        tenants = db.query(Tenant).all()
        chains = db.query(AgentChain).all()
        connectors = db.query(Connector).all()
        open_incidents = db.query(Incident).filter(Incident.resolved.is_(False)).all()
        events = (
            db.query(TelemetryEvent)
            .filter(TelemetryEvent.timestamp >= datetime.now(timezone.utc) - timedelta(hours=24))
            .order_by(TelemetryEvent.timestamp.asc())
            .all()
        )
        traces_24h = (
            db.query(PromptTrace)
            .filter(PromptTrace.created_at >= datetime.now(timezone.utc) - timedelta(hours=24))
            .order_by(PromptTrace.created_at.asc())
            .all()
        )
        all_traces = db.query(PromptTrace).all()
        return _build_dashboard_payload(
            scope="platform",
            tenant=None,
            tenants=[_serialize_tenant(t, db).model_dump() for t in tenants],
            chains=chains,
            connectors=connectors,
            open_incidents=open_incidents,
            events=events,
            db=db,
            traces_24h=traces_24h,
            all_traces=all_traces,
        )

    eff_tenant_id = resolve_effective_tenant_id(user, tenant_id)
    tenant = db.query(Tenant).filter(Tenant.id == eff_tenant_id).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Entreprise introuvable.")

    chains = db.query(AgentChain).filter(AgentChain.tenant_id == eff_tenant_id).all()
    connectors = db.query(Connector).filter(Connector.tenant_id == eff_tenant_id).all()
    open_incidents = (
        db.query(Incident)
        .filter(Incident.tenant_id == eff_tenant_id, Incident.resolved.is_(False))
        .order_by(Incident.created_at.desc())
        .all()
    )
    events = (
        db.query(TelemetryEvent)
        .filter(
            TelemetryEvent.tenant_id == eff_tenant_id,
            TelemetryEvent.timestamp >= datetime.now(timezone.utc) - timedelta(hours=24),
        )
        .order_by(TelemetryEvent.timestamp.asc())
        .all()
    )
    traces_24h = (
        db.query(PromptTrace)
        .filter(
            PromptTrace.tenant_id == eff_tenant_id,
            PromptTrace.created_at >= datetime.now(timezone.utc) - timedelta(hours=24),
        )
        .order_by(PromptTrace.created_at.asc())
        .all()
    )
    all_traces = db.query(PromptTrace).filter(PromptTrace.tenant_id == eff_tenant_id).all()
    return _build_dashboard_payload(
        scope="tenant",
        tenant=_serialize_tenant(tenant, db).model_dump(),
        tenants=[],
        chains=chains,
        connectors=connectors,
        open_incidents=open_incidents,
        events=events,
        db=db,
        traces_24h=traces_24h,
        all_traces=all_traces,
    )


def _build_dashboard_payload(
    scope,
    tenant,
    tenants,
    chains,
    connectors,
    open_incidents,
    events,
    db: Session,
    traces_24h=None,
    all_traces=None,
):
    traces_24h = traces_24h or []
    all_traces = all_traces or []

    if any(c.status == "down" for c in chains):
        global_status = "down"
    elif any(c.status == "degraded" for c in chains):
        global_status = "degraded"
    else:
        global_status = "operational"

    chain_tokens = sum(c.total_tokens for c in chains)
    chain_executions = sum(c.total_executions for c in chains)
    trace_tokens = sum(max(0, int(t.total_tokens or 0)) for t in all_traces)
    trace_executions = len(all_traces)

    total_tokens = max(chain_tokens, trace_tokens)
    total_executions = max(chain_executions, trace_executions)

    finished_traces = [t for t in all_traces if t.status in ("completed", "failed", "error")]
    trace_latencies = [int(t.total_latency_ms or 0) for t in finished_traces if (t.total_latency_ms or 0) > 0]
    if trace_latencies:
        avg_latency = int(sum(trace_latencies) / len(trace_latencies))
    else:
        avg_latency = int(sum(c.avg_latency_ms for c in chains) / len(chains)) if chains else 0

    if finished_traces:
        ok_traces = sum(1 for t in finished_traces if t.status == "completed")
        avg_success = round((ok_traces / len(finished_traces)) * 100.0, 1)
    else:
        avg_success = round(sum(c.success_rate for c in chains) / len(chains), 1) if chains else 100.0

    online_connectors = sum(1 for c in connectors if c.status == "online")

    # Agrégation horaire pour Recharts (TelemetryEvent + repli/complément PromptTrace)
    buckets = {}
    if events:
        for ev in events:
            hour_key = ev.timestamp.strftime("%Hh")
            b = buckets.setdefault(hour_key, {"hour": hour_key, "latencies": [], "tokens": 0, "errors": 0, "calls": 0})
            b["latencies"].append(min(ev.latency_ms, 60000))
            b["tokens"] += ev.tokens_in + ev.tokens_out
            b["calls"] += 1
            if ev.status_code >= 400:
                b["errors"] += 1
    else:
        for tr in traces_24h:
            if not tr.created_at:
                continue
            hour_key = tr.created_at.strftime("%Hh")
            b = buckets.setdefault(hour_key, {"hour": hour_key, "latencies": [], "tokens": 0, "errors": 0, "calls": 0})
            b["latencies"].append(min(int(tr.total_latency_ms or 0), 60000))
            b["tokens"] += max(0, int(tr.total_tokens or 0))
            b["calls"] += 1
            if tr.status not in ("completed", "running"):
                b["errors"] += 1

    chart_series = [
        {
            "hour": b["hour"],
            "latency_ms": int(sum(b["latencies"]) / len(b["latencies"])) if b["latencies"] else 0,
            "tokens": b["tokens"],
            "errors": b["errors"],
            "calls": b["calls"],
        }
        for b in list(buckets.values())[-12:]
    ]

    logs_query = db.query(AuditLog)
    if scope == "tenant" and tenant:
        logs_query = logs_query.filter(AuditLog.tenant_id == tenant["id"])
    recent_logs = logs_query.order_by(AuditLog.created_at.desc()).limit(10).all()

    return {
        "scope": scope,
        "global_status": global_status,
        "tenant": tenant,
        "tenants": tenants,
        "kpis": {
            "active_chains": len(chains),
            "operational_chains": sum(1 for c in chains if c.status == "operational"),
            "down_chains": sum(1 for c in chains if c.status == "down"),
            "degraded_chains": sum(1 for c in chains if c.status == "degraded"),
            "connectors_total": len(connectors),
            "connectors_online": online_connectors,
            "open_incidents": len(open_incidents),
            "avg_latency_ms": avg_latency,
            "avg_success_rate": avg_success,
            "total_executions": total_executions,
            "total_tokens": total_tokens,
        },
        "chains": [
            {
                "id": c.id,
                "tenant_id": c.tenant_id,
                "name": c.name,
                "category": c.category,
                "status": c.status,
                "version": c.version,
                "node_count": len(c.nodes or []),
                "avg_latency_ms": c.avg_latency_ms,
                "avg_tokens_per_sec": c.avg_tokens_per_sec,
                "success_rate": c.success_rate,
                "total_executions": c.total_executions,
                "open_incidents": sum(1 for i in open_incidents if i.chain_id == c.id),
                "updated_at": c.updated_at.isoformat() if c.updated_at else None,
            }
            for c in chains
        ],
        "incidents": [
            {
                "id": i.id,
                "chain_id": i.chain_id,
                "node_id": i.node_id,
                "node_label": i.node_label,
                "severity": i.severity,
                "error_code": i.error_code,
                "probable_cause": i.probable_cause,
                "suggested_action": i.suggested_action,
                "created_at": i.created_at.isoformat() if i.created_at else None,
            }
            for i in open_incidents[:6]
        ],
        "telemetry_series": chart_series,
        "recent_logs": [
            {
                "id": l.id,
                "actor_email": l.actor_email,
                "action": l.action,
                "resource_type": l.resource_type,
                "status_code": l.status_code,
                "latency_ms": l.latency_ms,
                "detail": l.detail,
                "created_at": l.created_at.isoformat() if l.created_at else None,
            }
            for l in recent_logs
        ],
    }


@router.get("/current/nas", summary="Fiche NAS, Qdrant et BGE-M3 de l'entreprise")
async def get_current_nas(
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tenant_id = resolve_effective_tenant_id(user, tenant_id)
    tenant = db.query(Tenant).filter(Tenant.id == eff_tenant_id).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Entreprise introuvable.")

    mount_info = check_nas_mount(tenant)
    qdrant_info = await check_qdrant_status(tenant)
    db.commit()
    return {
        "tenant": _serialize_tenant(tenant, db),
        "mount_check": mount_info,
        "qdrant": qdrant_info,
    }


@router.put("/current/nas", response_model=TenantOut, summary="Mettre à jour la configuration NAS / Embeddings")
def update_current_nas(
    payload: NasConfigUpdate,
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tenant_id = resolve_effective_tenant_id(user, tenant_id)
    tenant = db.query(Tenant).filter(Tenant.id == eff_tenant_id).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Entreprise introuvable.")
    if ".." in payload.nas_mount_path or "\x00" in payload.nas_mount_path or "\\" in payload.nas_mount_path:
        raise HTTPException(status_code=400, detail="Chemin NAS invalide (traversée de répertoire interdite).")
    if payload.qdrant_collection and not re.match(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,100}$", payload.qdrant_collection.strip()):
        raise HTTPException(status_code=400, detail="Nom de collection Qdrant invalide (alphanumérique, '-' et '_' uniquement).")

    tenant.nas_host = payload.nas_host.strip()
    tenant.nas_mount_path = payload.nas_mount_path.strip()
    tenant.nas_protocol = payload.nas_protocol.strip()
    tenant.embedding_model = payload.embedding_model.strip() or "BAAI/bge-m3"
    if payload.qdrant_collection:
        tenant.qdrant_collection = payload.qdrant_collection.strip()
    check_nas_mount(tenant)
    db.commit()
    db.refresh(tenant)
    log_audit(db, user.email, "NAS_CONFIG_UPDATED", "nas", tenant.id, tenant.id, detail="Mise à jour point de montage NAS")
    return _serialize_tenant(tenant, db)


@router.post("/current/nas/test", summary="Tester la connectivité NAS et Qdrant")
async def test_current_nas(
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tenant_id = resolve_effective_tenant_id(user, tenant_id)
    tenant = db.query(Tenant).filter(Tenant.id == eff_tenant_id).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Entreprise introuvable.")

    mount_info = check_nas_mount(tenant)
    qdrant_info = await check_qdrant_status(tenant)
    db.commit()
    log_audit(
        db,
        user.email,
        "NAS_HEALTH_TESTED",
        "nas",
        tenant.id,
        tenant.id,
        status_code=200 if mount_info["reachable"] else 503,
        detail=mount_info["message"],
    )
    return {"mount_check": mount_info, "qdrant": qdrant_info}
