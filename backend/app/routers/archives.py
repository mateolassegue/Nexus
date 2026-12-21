"""Salle d'archives Nexus — Mémoire IA (coffre Markdown Obsidian) & Base Clients SQLite."""

import json
import uuid
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import SessionLocal, get_db
from app.models import ClientRecord, Tenant, User
from app.security import get_current_user, log_audit, resolve_effective_tenant_id
from app.services.local_rag import index_tenant_documents
from app.services.vault_service import (
    VAULT_SUBFOLDERS,
    delete_vault_note,
    get_tenant_vault_dir,
    list_vault_notes,
    read_vault_note,
    remove_client_from_vault,
    sync_client_to_vault,
    write_vault_note,
)

router = APIRouter(tags=["Salle d'archives — Mémoire Obsidian & Base Clients"])


async def _bg_reindex_tenant(tenant_id: str) -> None:
    """Réindexation RAG automatique en arrière-plan après modif Obsidian / Clients."""
    db = SessionLocal()
    try:
        tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
        if not tenant:
            return
        await index_tenant_documents(tenant)
        db.commit()
    except Exception:
        pass
    finally:
        db.close()


def _resolve_tenant_and_slug(
    db: Session, user: User, tenant_id: Optional[str]
) -> tuple[str, str]:
    eff_tid = resolve_effective_tenant_id(user, tenant_id)
    if not eff_tid:
        first_t = db.query(Tenant).order_by(Tenant.created_at.asc()).first()
        if not first_t:
            raise HTTPException(status_code=400, detail="Aucune entreprise configurée.")
        return first_t.id, first_t.slug
    t = db.query(Tenant).filter(Tenant.id == eff_tid).first()
    if not t:
        raise HTTPException(status_code=404, detail="Entreprise introuvable.")
    return t.id, t.slug


# --- MÉMOIRE IA (COFFRE OBSIDIAN MARKDOWN) ---


class NoteWriteRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=160)
    content: str = Field(default="")
    folder: str = Field(default="02-Connaissances", max_length=64)
    path: Optional[str] = None


@router.get("/api/memory/notes", summary="Lister les notes Markdown du coffre Obsidian")
def api_list_memory_notes(
    folder: Optional[str] = Query(default=None),
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _, slug = _resolve_tenant_and_slug(db, user, tenant_id)
    vault_path = str(get_tenant_vault_dir(slug))
    notes = list_vault_notes(slug, folder=folder)
    return {
        "vault_path": vault_path,
        "folders": list(VAULT_SUBFOLDERS),
        "notes": notes,
    }


@router.get("/api/memory/note", summary="Lire une note Markdown du coffre Obsidian")
def api_read_memory_note(
    path: str = Query(..., min_length=1),
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _, slug = _resolve_tenant_and_slug(db, user, tenant_id)
    note = read_vault_note(slug, path)
    if not note:
        raise HTTPException(status_code=404, detail="Note introuvable.")
    return note


@router.post("/api/memory/notes", status_code=201, summary="Créer ou mettre à jour une note Markdown")
def api_write_memory_note(
    payload: NoteWriteRequest,
    background_tasks: BackgroundTasks,
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tid, slug = _resolve_tenant_and_slug(db, user, tenant_id)
    try:
        saved = write_vault_note(
            slug,
            title=payload.title,
            content=payload.content,
            folder=payload.folder,
            rel_path=payload.path,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    log_audit(
        db,
        user.email,
        "MEMORY_NOTE_SAVED",
        "memory",
        saved["path"],
        eff_tid,
        detail=f"Note Obsidian : {saved['path']}",
    )
    background_tasks.add_task(_bg_reindex_tenant, eff_tid)
    return saved


@router.delete("/api/memory/note", status_code=204, summary="Supprimer une note Markdown")
def api_delete_memory_note(
    path: str = Query(..., min_length=1),
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tid, slug = _resolve_tenant_and_slug(db, user, tenant_id)
    if not delete_vault_note(slug, path):
        raise HTTPException(status_code=404, detail="Note introuvable.")
    log_audit(db, user.email, "MEMORY_NOTE_DELETED", "memory", path, eff_tid, detail=f"Suppression : {path}")
    return None


# --- BASE DE DONNÉES CLIENTS (SQLITE + SYNCHRO OBSIDIAN) ---


class ClientCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    company: str = Field(default="", max_length=160)
    email: str = Field(default="", max_length=160)
    phone: str = Field(default="", max_length=64)
    status: str = Field(default="actif", max_length=32)
    tags: List[str] = Field(default_factory=list)
    notes: str = Field(default="")


class ClientUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=160)
    company: Optional[str] = Field(default=None, max_length=160)
    email: Optional[str] = Field(default=None, max_length=160)
    phone: Optional[str] = Field(default=None, max_length=64)
    status: Optional[str] = Field(default=None, max_length=32)
    tags: Optional[List[str]] = None
    notes: Optional[str] = None


class ClientOut(BaseModel):
    id: str
    tenant_id: str
    name: str
    company: str
    email: str
    phone: str
    status: str
    tags: List[str]
    notes: str
    created_at: datetime
    updated_at: datetime


def _serialize_client(c: ClientRecord) -> ClientOut:
    try:
        tags = json.loads(c.tags_json or "[]")
    except Exception:
        tags = []
    return ClientOut(
        id=c.id,
        tenant_id=c.tenant_id,
        name=c.name,
        company=c.company,
        email=c.email,
        phone=c.phone,
        status=c.status,
        tags=tags if isinstance(tags, list) else [],
        notes=c.notes,
        created_at=c.created_at,
        updated_at=c.updated_at,
    )


@router.get("/api/clients", response_model=List[ClientOut], summary="Lister les clients")
def api_list_clients(
    q: Optional[str] = Query(default=None),
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tid, _ = _resolve_tenant_and_slug(db, user, tenant_id)
    query = db.query(ClientRecord).filter(ClientRecord.tenant_id == eff_tid)
    rows = query.order_by(ClientRecord.updated_at.desc()).all()
    out = [_serialize_client(r) for r in rows]
    if q and q.strip():
        needle = q.strip().lower()
        out = [
            c
            for c in out
            if needle in c.name.lower()
            or needle in c.company.lower()
            or needle in c.email.lower()
            or needle in c.notes.lower()
        ]
    return out


@router.post("/api/clients", response_model=ClientOut, status_code=201, summary="Créer une fiche client")
def api_create_client(
    payload: ClientCreate,
    background_tasks: BackgroundTasks,
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tid, slug = _resolve_tenant_and_slug(db, user, tenant_id)
    row = ClientRecord(
        id=f"cli-{uuid.uuid4().hex[:10]}",
        tenant_id=eff_tid,
        name=payload.name.strip(),
        company=payload.company.strip(),
        email=payload.email.strip(),
        phone=payload.phone.strip(),
        status=payload.status.strip() or "actif",
        tags_json=json.dumps([t.strip() for t in payload.tags if t.strip()], ensure_ascii=False),
        notes=payload.notes.strip(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    vault_file = sync_client_to_vault(slug, row)
    log_audit(
        db,
        user.email,
        "CLIENT_CREATED",
        "client",
        row.id,
        eff_tid,
        detail=f"{row.name} ({row.company or '—'}) → {vault_file}",
    )
    background_tasks.add_task(_bg_reindex_tenant, eff_tid)
    return _serialize_client(row)


@router.put("/api/clients/{client_id}", response_model=ClientOut, summary="Mettre à jour une fiche client")
def api_update_client(
    client_id: str,
    payload: ClientUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = db.query(ClientRecord).filter(ClientRecord.id == client_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Client introuvable.")
    if user.role != "admin_plateforme" and row.tenant_id != user.tenant_id:
        raise HTTPException(status_code=403, detail="Accès refusé.")

    if payload.name is not None:
        row.name = payload.name.strip()
    if payload.company is not None:
        row.company = payload.company.strip()
    if payload.email is not None:
        row.email = payload.email.strip()
    if payload.phone is not None:
        row.phone = payload.phone.strip()
    if payload.status is not None:
        row.status = payload.status.strip()
    if payload.tags is not None:
        row.tags_json = json.dumps([t.strip() for t in payload.tags if t.strip()], ensure_ascii=False)
    if payload.notes is not None:
        row.notes = payload.notes.strip()

    db.commit()
    db.refresh(row)

    t = db.query(Tenant).filter(Tenant.id == row.tenant_id).first()
    if t:
        sync_client_to_vault(t.slug, row)
    log_audit(db, user.email, "CLIENT_UPDATED", "client", row.id, row.tenant_id, detail=row.name)
    return _serialize_client(row)


@router.delete("/api/clients/{client_id}", status_code=204, summary="Supprimer une fiche client")
def api_delete_client(
    client_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = db.query(ClientRecord).filter(ClientRecord.id == client_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Client introuvable.")
    if user.role != "admin_plateforme" and row.tenant_id != user.tenant_id:
        raise HTTPException(status_code=403, detail="Accès refusé.")

    t = db.query(Tenant).filter(Tenant.id == row.tenant_id).first()
    name = row.name
    tid = row.tenant_id
    db.delete(row)
    db.commit()
    if t:
        remove_client_from_vault(t.slug, client_id)
    log_audit(db, user.email, "CLIENT_DELETED", "client", client_id, tid, detail=f"Suppression : {name}")
    return None
