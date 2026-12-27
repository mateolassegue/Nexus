"""Endpoints RAG (Qdrant + BGE-M3) et journaux techniques anonymisés."""

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import AuditLog, PromptTrace, Tenant, User
from app.schemas import RagEmbeddingTestRequest
from app.security import get_current_user, log_audit, resolve_effective_tenant_id
from app.services.ai_connector import test_embedding_endpoint
from pydantic import BaseModel, Field
from app.services.local_rag import get_local_index_stats, index_tenant_documents, search_tenant_documents
from app.services.prompt_trace import list_live_traces
from app.services.rag_service import DEFAULT_EMBEDDING_INFO, check_qdrant_status


class RagSearchRequest(BaseModel):
    query: str = Field(..., min_length=2, max_length=2000)
    top_k: int = Field(default=4, ge=1, le=10)

router = APIRouter(prefix="/api/rag", tags=["RAG, Qdrant & Logs"])
settings = get_settings()


@router.get("/status", summary="Statut du connecteur vectoriel Qdrant et du modèle BGE-M3")
async def rag_status(
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tid = resolve_effective_tenant_id(user, tenant_id)
    tenant = db.query(Tenant).filter(Tenant.id == eff_tid).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Entreprise introuvable.")
    return {
        "qdrant": await check_qdrant_status(tenant),
        "local_index": get_local_index_stats(tenant),
        "default_embedding": DEFAULT_EMBEDDING_INFO,
        "litellm_gateway": {
            "url": settings.litellm_url,
            "ide_compatible": ["VS Code", "Continue", "Cline"],
            "openai_endpoint": "/litellm/v1",
        },
    }


@router.post("/index", summary="Indexer réellement les documents du dossier NAS de l'entreprise")
async def rag_index(
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tid = resolve_effective_tenant_id(user, tenant_id)
    tenant = db.query(Tenant).filter(Tenant.id == eff_tid).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Entreprise introuvable.")
    try:
        result = await index_tenant_documents(tenant)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Indexation impossible : {exc}")
    db.commit()
    log_audit(
        db,
        user.email,
        "RAG_INDEX_BUILT",
        "rag",
        tenant.qdrant_collection,
        eff_tid,
        detail=f"files={result['files_indexed']}, chunks={result['chunks_indexed']}, model={result['model']}",
    )
    return result


@router.post("/search", summary="Recherche sémantique RAG réelle dans l'espace isolé de l'entreprise")
async def rag_search(
    payload: RagSearchRequest,
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tid = resolve_effective_tenant_id(user, tenant_id)
    tenant = db.query(Tenant).filter(Tenant.id == eff_tid).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Entreprise introuvable.")
    try:
        result = await search_tenant_documents(tenant, payload.query, top_k=payload.top_k)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Recherche RAG impossible : {exc}")
    db.commit()
    # Confidentialité : ne jamais journaliser `payload.query`
    log_audit(
        db,
        user.email,
        "RAG_SEARCH_EXECUTED",
        "rag",
        tenant.qdrant_collection,
        eff_tid,
        detail=f"hits={len(result['hits'])}, model={result['model']} (requête non journalisée)",
    )
    return result


@router.post("/test-embedding", summary="Tester le modèle d'embeddings par défaut (BAAI/bge-m3)")
async def rag_test_embedding(
    payload: RagEmbeddingTestRequest,
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tid = resolve_effective_tenant_id(user, tenant_id)
    tenant = db.query(Tenant).filter(Tenant.id == eff_tid).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Entreprise introuvable.")

    result = await test_embedding_endpoint(
        endpoint_url=settings.embedding_endpoint,
        model_name=tenant.embedding_model or settings.embedding_model,
        sample_text=payload.sample_text,
        default_dim=settings.embedding_dimension,
        demo_mode=settings.demo_mode,
    )
    # Confidentialité : ne jamais journaliser `sample_text`
    log_audit(
        db,
        user.email,
        "RAG_EMBEDDING_TESTED",
        "rag",
        tenant.qdrant_collection,
        eff_tid,
        status_code=200 if result["ok"] else 503,
        latency_ms=result.get("latency_ms"),
        detail=f"model={result['model']}, mode={result['mode']}, dim={result['dimension']}",
    )
    return result


@router.get("/audit-logs", summary="Journaux d'audit techniques anonymisés (sans contenu de prompt)")
def get_audit_logs(
    tenant_id: Optional[str] = Query(default=None),
    limit: int = Query(default=30, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    query = db.query(AuditLog)
    if user.role == "admin_plateforme" and not tenant_id:
        logs = query.order_by(AuditLog.created_at.desc()).limit(limit).all()
    else:
        eff_tid = resolve_effective_tenant_id(user, tenant_id)
        logs = query.filter(AuditLog.tenant_id == eff_tid).order_by(AuditLog.created_at.desc()).limit(limit).all()

    return [
        {
            "id": l.id,
            "tenant_id": l.tenant_id,
            "actor_email": l.actor_email,
            "action": l.action,
            "resource_type": l.resource_type,
            "resource_id": l.resource_id,
            "status_code": l.status_code,
            "latency_ms": l.latency_ms,
            "detail": l.detail,
            "created_at": l.created_at.isoformat() if l.created_at else None,
        }
        for l in logs
    ]


@router.get("/prompt-traces", summary="Traces graphiques d'exécution par prompt (en cours + terminés)")
def get_prompt_traces(
    tenant_id: Optional[str] = Query(default=None),
    limit: int = Query(default=40, ge=1, le=120),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    query = db.query(PromptTrace)
    if user.role == "admin_plateforme" and not tenant_id:
        live = list_live_traces(tenant_id=None)
        traces = query.order_by(PromptTrace.created_at.desc()).limit(limit).all()
    else:
        eff_tid = resolve_effective_tenant_id(user, tenant_id)
        live = list_live_traces(tenant_id=eff_tid)
        traces = (
            query.filter(PromptTrace.tenant_id == eff_tid)
            .order_by(PromptTrace.created_at.desc())
            .limit(limit)
            .all()
        )

    live_ids = {t["id"] for t in live}
    persisted = [
        {
            "id": t.id,
            "tenant_id": t.tenant_id,
            "actor_email": t.actor_email,
            "source": t.source,
            "prompt_text": t.prompt_text,
            "final_output": t.final_output,
            "chain_id": t.chain_id,
            "chain_name": t.chain_name,
            "route_type": t.route_type,
            "tier_id": t.tier_id,
            "status": t.status,
            "total_latency_ms": t.total_latency_ms,
            "total_tokens": t.total_tokens,
            "models_used": t.models_used or [],
            "steps": t.steps or [],
            "created_at": t.created_at.isoformat() if t.created_at else None,
        }
        for t in traces
        if t.id not in live_ids
    ]
    return (live + persisted)[:limit]
