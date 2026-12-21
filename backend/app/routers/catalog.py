"""Catalogue global de presets de chaînes d'agents et déploiement par entreprise."""

import copy
from typing import List, Optional
import uuid
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.data.enterprise_library import ENTERPRISE_CHAIN_TEMPLATES
from app.database import get_db
from app.models import AgentChain, ChainVersion, Connector, Preset, Tenant, User
from app.routers.chef import _bg_activate_chain_models
from app.services.ws_manager import ws_manager
from app.schemas import ChainOut, DeployPresetRequest, PresetCreate, PresetOut, PresetUpdate
from app.security import (
    get_current_user,
    log_audit,
    require_platform_admin,
    resolve_effective_tenant_id,
)
from app.services.diagnostics import recompute_chain_health

router = APIRouter(prefix="/api/catalog", tags=["Catalogue de presets"])


@router.get("/enterprise-templates", summary="Lister toute la bibliothèque de chaînes d'agents d'entreprise")
def list_enterprise_templates(_user: User = Depends(get_current_user)):
    return [
        {
            "key": t["key"],
            "pole": t["pole"],
            "name": t["name"],
            "description": t["description"],
            "preferred_model": t["preferred_model"],
            "use_rag": bool(t.get("use_rag")),
            "agents_count": len(t["agents"]) + (1 if t.get("use_rag") else 0),
        }
        for t in ENTERPRISE_CHAIN_TEMPLATES
    ]


@router.post("/enterprise-templates/{key}/deploy", status_code=201, summary="Déployer 1-clic une chaîne d'entreprise")
async def deploy_enterprise_template(
    key: str,
    background_tasks: BackgroundTasks,
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    tpl = next((t for t in ENTERPRISE_CHAIN_TEMPLATES if t["key"] == key), None)
    if not tpl:
        raise HTTPException(status_code=404, detail="Modèle de chaîne introuvable.")

    eff_tid = resolve_effective_tenant_id(user, tenant_id)
    if not eff_tid:
        first_t = db.query(Tenant).order_by(Tenant.created_at.asc()).first()
        if not first_t:
            raise HTTPException(status_code=400, detail="Aucune entreprise configurée.")
        eff_tid = first_t.id

    ollama_conn = (
        db.query(Connector)
        .filter(Connector.tenant_id == eff_tid, Connector.connector_type == "ollama")
        .first()
    )
    base_conn_id = ollama_conn.id if ollama_conn else ""
    base_conn_name = ollama_conn.name if ollama_conn else "Ollama local"

    nodes = []
    edges = []
    prev_id: Optional[str] = None
    x_pos = 80
    if tpl.get("use_rag"):
        rag_id = f"rag-{uuid.uuid4().hex[:6]}"
        nodes.append({
            "id": rag_id,
            "type": "agentNode",
            "position": {"x": x_pos, "y": 140},
            "data": {
                "label": "Salle d'archives RAG",
                "node_type": "rag",
                "role": "Recherche vectorielle dans Obsidian & Base Clients.",
                "model": "nomic-embed-text:latest",
                "status": "operational",
                "metrics": {"ttft_ms": 45, "tokens_per_sec": 0, "tokens_total": 0, "success_rate": 100.0, "executions": 0},
            },
        })
        prev_id = rag_id
        x_pos += 260

    if tpl.get("parallel") and len(tpl["agents"]) >= 3:
        # Topologie parallèle : les agents 0..N-2 travaillent simultanément puis convergent vers le dernier agent
        branch_ids = []
        for idx, (a_label, a_type, a_role, a_prompt, a_temp) in enumerate(tpl["agents"][:-1]):
            nid = f"ag-{uuid.uuid4().hex[:6]}"
            branch_ids.append(nid)
            nodes.append({
                "id": nid,
                "type": "agentNode",
                "position": {"x": x_pos, "y": 80 + idx * 140},
                "data": {
                    "label": a_label,
                    "node_type": a_type,
                    "role": a_role,
                    "system_prompt": a_prompt,
                    "connector_id": base_conn_id,
                    "connector_type": "ollama",
                    "connector_name": base_conn_name,
                    "model": tpl["preferred_model"],
                    "temperature": a_temp,
                    "max_context": 16384,
                    "timeout_sec": 45,
                    "status": "operational",
                    "metrics": {"ttft_ms": 180, "tokens_per_sec": 42.0, "tokens_total": 0, "success_rate": 100.0, "executions": 0},
                },
            })
        a_label, a_type, a_role, a_prompt, a_temp = tpl["agents"][-1]
        synth_id = f"ag-{uuid.uuid4().hex[:6]}"
        nodes.append({
            "id": synth_id,
            "type": "agentNode",
            "position": {"x": x_pos + 280, "y": 140},
            "data": {
                "label": a_label,
                "node_type": a_type,
                "role": a_role,
                "system_prompt": a_prompt,
                "connector_id": base_conn_id,
                "connector_type": "ollama",
                "connector_name": base_conn_name,
                "model": tpl["preferred_model"],
                "temperature": a_temp,
                "max_context": 16384,
                "timeout_sec": 45,
                "status": "operational",
                "metrics": {"ttft_ms": 180, "tokens_per_sec": 42.0, "tokens_total": 0, "success_rate": 100.0, "executions": 0},
            },
        })
        for bid in branch_ids:
            edges.append({
                "id": f"e-{uuid.uuid4().hex[:6]}",
                "source": bid,
                "target": synth_id,
                "animated": True,
                "data": {"status": "ok"},
            })
    else:
        for a_label, a_type, a_role, a_prompt, a_temp in tpl["agents"]:
            nid = f"ag-{uuid.uuid4().hex[:6]}"
            nodes.append({
                "id": nid,
                "type": "agentNode",
                "position": {"x": x_pos, "y": 140},
                "data": {
                    "label": a_label,
                    "node_type": a_type,
                    "role": a_role,
                    "system_prompt": a_prompt,
                    "connector_id": base_conn_id,
                    "connector_type": "ollama",
                    "connector_name": base_conn_name,
                    "model": tpl["preferred_model"],
                    "temperature": a_temp,
                    "max_context": 16384,
                    "timeout_sec": 45,
                    "status": "operational",
                    "metrics": {"ttft_ms": 180, "tokens_per_sec": 42.0, "tokens_total": 0, "success_rate": 100.0, "executions": 0},
                },
            })
            if prev_id:
                edges.append({
                    "id": f"e-{uuid.uuid4().hex[:6]}",
                    "source": prev_id,
                    "target": nid,
                    "animated": True,
                    "data": {"status": "ok"},
                })
            prev_id = nid
            x_pos += 260

    new_chain = AgentChain(
        id=f"chain-{uuid.uuid4().hex[:8]}",
        tenant_id=eff_tid,
        name=tpl["name"],
        category=tpl["pole"],
        description=tpl["description"],
        status="operational",
        version=1,
        nodes=nodes,
        edges=edges,
        avg_latency_ms=180,
    )
    db.add(new_chain)
    db.commit()
    db.refresh(new_chain)

    background_tasks.add_task(_bg_activate_chain_models, nodes)
    log_audit(db, user.email, "CHAIN_CREATED", "chain", new_chain.id, eff_tid, detail=f"Déploiement : {new_chain.name}")
    await ws_manager.broadcast_tenant(
        eff_tid,
        {"type": "chain_updated", "chain_id": new_chain.id, "version": 1, "status": "operational"},
    )
    return {"id": new_chain.id, "name": new_chain.name, "status": "operational"}


@router.get("", response_model=List[PresetOut], summary="Lister les presets globaux filtrables par métier")
def list_presets(
    category: Optional[str] = Query(default=None),
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    query = db.query(Preset)
    if category and category != "Toutes":
        query = query.filter(Preset.category == category)
    return query.order_by(Preset.created_at.asc()).all()


@router.post("", response_model=PresetOut, status_code=status.HTTP_201_CREATED, summary="Ajouter un preset global (admin plateforme)")
def create_preset(
    payload: PresetCreate,
    admin: User = Depends(require_platform_admin),
    db: Session = Depends(get_db),
):
    preset = Preset(
        id=f"preset-{uuid.uuid4().hex[:8]}",
        **payload.model_dump(),
    )
    db.add(preset)
    db.commit()
    db.refresh(preset)
    log_audit(db, admin.email, "PRESET_CREATED", "preset", preset.id, detail=preset.name)
    return preset


@router.put("/{preset_id}", response_model=PresetOut, summary="Modifier un preset global (admin plateforme)")
def update_preset(
    preset_id: str,
    payload: PresetUpdate,
    admin: User = Depends(require_platform_admin),
    db: Session = Depends(get_db),
):
    preset = db.query(Preset).filter(Preset.id == preset_id).first()
    if not preset:
        raise HTTPException(status_code=404, detail="Preset introuvable.")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(preset, field, value)
    db.commit()
    db.refresh(preset)
    log_audit(db, admin.email, "PRESET_UPDATED", "preset", preset.id, detail=preset.name)
    return preset


@router.delete("/{preset_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Supprimer un preset global (admin plateforme)")
def delete_preset(
    preset_id: str,
    admin: User = Depends(require_platform_admin),
    db: Session = Depends(get_db),
):
    preset = db.query(Preset).filter(Preset.id == preset_id).first()
    if not preset:
        raise HTTPException(status_code=404, detail="Preset introuvable.")
    name = preset.name
    db.delete(preset)
    db.commit()
    log_audit(db, admin.email, "PRESET_DELETED", "preset", preset_id, detail=name)
    return None


@router.post("/{preset_id}/deploy", response_model=ChainOut, status_code=status.HTTP_201_CREATED, summary="Cloner un preset dans l'espace privé de l'entreprise")
def deploy_preset(
    preset_id: str,
    payload: DeployPresetRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    preset = db.query(Preset).filter(Preset.id == preset_id).first()
    if not preset:
        raise HTTPException(status_code=404, detail="Preset introuvable.")

    eff_tid = resolve_effective_tenant_id(user, payload.tenant_id)
    tenant_connectors = db.query(Connector).filter(Connector.tenant_id == eff_tid).all()
    online_conn = next((c for c in tenant_connectors if c.status == "online"), tenant_connectors[0] if tenant_connectors else None)

    nodes = copy.deepcopy(preset.nodes or [])
    edges = copy.deepcopy(preset.edges or [])

    # Branche automatiquement sur les connecteurs disponibles de l'entreprise
    for node in nodes:
        data = node.get("data", {})
        if data.get("node_type") in ("agent", "tool"):
            desired_type = data.get("connector_type")
            match = next((c for c in tenant_connectors if c.connector_type == desired_type and c.status == "online"), None)
            chosen = match or online_conn
            if chosen:
                data["connector_id"] = chosen.id
                data["connector_name"] = chosen.name
                data["connector_type"] = chosen.connector_type
                if not data.get("model"):
                    data["model"] = chosen.default_model
            data["status"] = "operational"

    chain = AgentChain(
        id=f"chain-{uuid.uuid4().hex[:8]}",
        tenant_id=eff_tid,
        name=(payload.name or preset.name).strip(),
        description=preset.short_description,
        category=preset.category,
        preset_id=preset.id,
        status="operational",
        version=1,
        nodes=nodes,
        edges=edges,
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
            summary=f"Déployé depuis le preset global « {preset.name} »",
            author_email=user.email,
            source="catalog",
            nodes_snapshot=copy.deepcopy(chain.nodes),
            edges_snapshot=copy.deepcopy(chain.edges),
        )
    )
    db.commit()
    db.refresh(chain)
    log_audit(db, user.email, "PRESET_DEPLOYED", "chain", chain.id, eff_tid, detail=f"Depuis {preset.id}")
    return ChainOut(
        id=chain.id,
        tenant_id=chain.tenant_id,
        name=chain.name,
        description=chain.description,
        category=chain.category,
        preset_id=chain.preset_id,
        status=chain.status,
        version=chain.version,
        nodes=chain.nodes,
        edges=chain.edges,
        avg_latency_ms=chain.avg_latency_ms,
        avg_tokens_per_sec=chain.avg_tokens_per_sec,
        success_rate=chain.success_rate,
        total_executions=chain.total_executions,
        total_tokens=chain.total_tokens,
        open_incidents=0,
        updated_at=chain.updated_at or chain.created_at,
    )
