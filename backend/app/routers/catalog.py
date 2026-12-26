"""Catalogue global de presets de chaînes d'agents et déploiement par entreprise."""

import copy
import json
import re
import time
from typing import Any, Dict, List, Optional
import uuid
import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.data.ecosystem_presets import (
    AVAILABLE_SKILLS,
    ECOSYSTEM_AGENTS,
    HARDWARE_TIERS,
    get_ecosystem_agent,
    resolve_agent_for_tier,
)
from app.data.enterprise_library import ENTERPRISE_CHAIN_TEMPLATES, resolve_template_for_tier
from app.database import get_db
from app.models import AgentChain, ChainVersion, Connector, Preset, Tenant, User
from app.routers.chef import _bg_activate_chain_models
from app.services.resource_manager import (
    evaluate_resources,
    get_configured_orchestrator,
    read_nvidia_gpus,
    read_system_ram,
)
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


@router.get("/ecosystem", summary="Bibliothèque complète : 10 paliers mémoire (T1..T10) & 10 agents spécialisés")
def get_ecosystem_library(
    tier: Optional[str] = Query(default=None, description="Simuler un palier précis T1..T10"),
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    gpus = read_nvidia_gpus()
    ram = read_system_ram()
    res = evaluate_resources(db, gpus, ram, [], [])
    detected_tier = res["hardware_tier"]

    active_tier = detected_tier
    if tier:
        t_up = tier.strip().upper()
        matched = next((t for t in HARDWARE_TIERS if t["id"] == t_up), None)
        if not matched:
            raise HTTPException(status_code=400, detail="Palier invalide. Valeurs attendues : T1 à T10.")
        active_tier = matched

    resolved_agents = [resolve_agent_for_tier(a, active_tier["id"]) for a in ECOSYSTEM_AGENTS]
    return {
        "detected_tier": detected_tier,
        "active_tier": active_tier,
        "hardware_tiers": HARDWARE_TIERS,
        "available_skills": AVAILABLE_SKILLS,
        "agents_count": len(resolved_agents),
        "agents": resolved_agents,
    }


@router.post("/ecosystem/agents/{agent_key}/deploy", status_code=201, summary="Déployer 1-clic un des 10 agents spécialisés adapté au palier mémoire")
async def deploy_ecosystem_agent(
    agent_key: str,
    background_tasks: BackgroundTasks,
    tier: Optional[str] = Query(default=None),
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    raw_agent = get_ecosystem_agent(agent_key)
    if not raw_agent:
        raise HTTPException(status_code=404, detail="Agent introuvable dans la bibliothèque.")

    eff_tid = resolve_effective_tenant_id(user, tenant_id)
    if not eff_tid:
        first_t = db.query(Tenant).order_by(Tenant.created_at.asc()).first()
        if not first_t:
            raise HTTPException(status_code=400, detail="Aucune entreprise configurée.")
        eff_tid = first_t.id

    gpus = read_nvidia_gpus()
    ram = read_system_ram()
    res = evaluate_resources(db, gpus, ram, [], [])
    active_tier_id = (tier.strip().upper() if tier else res["hardware_tier"]["id"])
    resolved = resolve_agent_for_tier(raw_agent, active_tier_id)

    ollama_conn = (
        db.query(Connector)
        .filter(Connector.tenant_id == eff_tid, Connector.connector_type == "ollama")
        .first()
    )
    base_conn_id = ollama_conn.id if ollama_conn else ""
    base_conn_name = ollama_conn.name if ollama_conn else "Ollama local"

    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []
    prev_id: Optional[str] = None
    x_pos = 80

    if resolved["use_rag"]:
        rag_id = f"rag-{uuid.uuid4().hex[:6]}"
        nodes.append({
            "id": rag_id,
            "type": "agentNode",
            "position": {"x": x_pos, "y": 140},
            "data": {
                "label": "Salle d'archives RAG",
                "node_type": "rag",
                "role": "Recherche vectorielle NAS & Vault Obsidian.",
                "model": res["hardware_tier"].get("embedding_model", "nomic-embed-text:latest"),
                "status": "operational",
                "metrics": {"ttft_ms": 45, "tokens_per_sec": 0, "tokens_total": 0, "success_rate": 100.0, "executions": 0},
            },
        })
        prev_id = rag_id
        x_pos += 260

    ag_id = f"ag-{uuid.uuid4().hex[:6]}"
    nodes.append({
        "id": ag_id,
        "type": "agentNode",
        "position": {"x": x_pos, "y": 140},
        "data": {
            "label": resolved["name"],
            "node_type": resolved["node_type"],
            "role": resolved["role"],
            "skills": resolved["skills"],
            "system_prompt": resolved["system_prompt"],
            "connector_id": base_conn_id,
            "connector_type": "ollama",
            "connector_name": base_conn_name,
            "model": resolved["recommended_model"],
            "temperature": resolved["temperature"],
            "max_context": 16384,
            "timeout_sec": 60,
            "status": "operational",
            "metrics": {"ttft_ms": 180, "tokens_per_sec": 0.0, "tokens_total": 0, "success_rate": 100.0, "executions": 0},
        },
    })
    if prev_id:
        edges.append({
            "id": f"e-{uuid.uuid4().hex[:6]}",
            "source": prev_id,
            "target": ag_id,
            "animated": True,
            "data": {"status": "ok"},
        })

    new_chain = AgentChain(
        id=f"chain-{uuid.uuid4().hex[:8]}",
        tenant_id=eff_tid,
        name=f"{resolved['name']} ({active_tier_id})",
        category=resolved["pole"],
        description=f"{resolved['role']} | Skills: {', '.join(resolved['skills'])}",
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
    log_audit(db, user.email, "ECOSYSTEM_AGENT_DEPLOYED", "chain", new_chain.id, eff_tid, detail=f"{agent_key}@{active_tier_id}:{resolved['recommended_model']}")
    await ws_manager.broadcast_tenant(
        eff_tid,
        {"type": "chain_updated", "chain_id": new_chain.id, "version": 1, "status": "operational"},
    )
    return {
        "id": new_chain.id,
        "name": new_chain.name,
        "agent_key": agent_key,
        "tier": active_tier_id,
        "model": resolved["recommended_model"],
        "skills": resolved["skills"],
        "status": "operational",
    }


@router.post("/ecosystem/agents/{agent_key}/benchmark", summary="Tester en direct un agent spécialisé sur Ollama (qualité, latence, tok/s)")
async def benchmark_ecosystem_agent(
    agent_key: str,
    model_override: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    raw_agent = get_ecosystem_agent(agent_key)
    if not raw_agent:
        raise HTTPException(status_code=404, detail="Agent introuvable.")

    gpus = read_nvidia_gpus()
    ram = read_system_ram()
    res = evaluate_resources(db, gpus, ram, [], [])
    tier_id = res["hardware_tier"]["id"]
    resolved = resolve_agent_for_tier(raw_agent, tier_id)

    target_model = (model_override or resolved["recommended_model"]).strip()
    used_model = target_model
    t0 = time.perf_counter()

    try:
        async with httpx.AsyncClient(timeout=90.0, trust_env=False) as client:
            r_tags = await client.get("http://127.0.0.1:11434/api/tags", timeout=3.0)
            installed = [
                m.get("name", "")
                for m in (r_tags.json().get("models", []) if r_tags.status_code == 200 else [])
                if m.get("name") and "embed" not in m.get("name", "").lower()
            ]
            if not installed:
                raise HTTPException(status_code=503, detail="Aucun modèle Ollama installé pour exécuter le test.")

            if used_model not in installed and not any(n.startswith(f"{used_model}:") for n in installed):
                boss = get_configured_orchestrator()
                used_model = boss if (boss and boss in installed) else installed[0]

            chat_payload: Dict[str, Any] = {
                "model": used_model,
                "stream": False,
                "think": False,
                "messages": [
                    {"role": "system", "content": resolved["system_prompt"]},
                    {"role": "user", "content": resolved["benchmark_prompt"]},
                ],
                "options": {
                    "temperature": resolved["temperature"],
                    "num_predict": 320,
                },
            }
            if raw_agent.get("expect_json"):
                chat_payload["format"] = "json"
            resp = await client.post("http://127.0.0.1:11434/api/chat", json=chat_payload)
            if resp.status_code != 200:
                raise HTTPException(status_code=502, detail=f"Ollama HTTP {resp.status_code}")
            data = resp.json()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Ollama inaccessible : {type(exc).__name__}")

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    msg = data.get("message") or {}
    reply = (msg.get("content") or msg.get("thinking") or "").strip()
    tok_out = int(data.get("eval_count") or max(1, len(reply) // 4))
    eval_ns = int(data.get("eval_duration") or 0)
    tps = round(tok_out / (eval_ns / 1e9), 1) if eval_ns > 0 else round(tok_out / max(0.05, elapsed_ms / 1000.0), 1)

    # Validation automatique des critères de l'agent (JSON strict + mots-clés attendus)
    json_ok = True
    if raw_agent.get("expect_json"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", reply, flags=re.IGNORECASE | re.DOTALL).strip()
        try:
            json.loads(cleaned)
        except Exception:
            json_ok = False

    kw_hits = [kw for kw in raw_agent.get("expected_keywords", []) if kw.lower() in reply.lower()]
    kw_ok = len(kw_hits) == len(raw_agent.get("expected_keywords", []))
    passed = bool(reply) and json_ok and kw_ok

    log_audit(db, user.email, "AGENT_BENCHMARKED", "ecosystem", agent_key, user.tenant_id, latency_ms=elapsed_ms, detail=f"model={used_model}, passed={passed}, tps={tps}")
    return {
        "agent_key": agent_key,
        "agent_name": resolved["name"],
        "tier": tier_id,
        "recommended_model": target_model,
        "tested_model": used_model,
        "passed": passed,
        "json_ok": json_ok,
        "keywords_ok": kw_ok,
        "latency_ms": elapsed_ms,
        "tokens_out": tok_out,
        "tokens_per_sec": tps,
        "preview": reply[:260],
    }


@router.get("/enterprise-templates", summary="Lister toute la bibliothèque de chaînes d'agents d'entreprise (calibrées sur le palier matériel)")
def list_enterprise_templates(
    tier: Optional[str] = Query(default=None, description="Forcer un palier T1..T10"),
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    gpus = read_nvidia_gpus()
    ram = read_system_ram()
    res = evaluate_resources(db, gpus, ram, [], [])
    active_tier_id = (tier.strip().upper() if tier else res["hardware_tier"]["id"])

    out = []
    for t in ENTERPRISE_CHAIN_TEMPLATES:
        rt = resolve_template_for_tier(t, active_tier_id)
        out.append({
            "key": rt["key"],
            "pole": rt["pole"],
            "name": rt["name"],
            "description": rt["description"],
            "preferred_model": rt["preferred_model"],
            "embedding_model": rt["embedding_model"],
            "tier_id": rt["tier_id"],
            "tier_name": rt["tier_name"],
            "unique_models": rt["unique_models"],
            "use_rag": bool(rt.get("use_rag")),
            "agents_count": len(rt["resolved_agents"]) + (1 if rt.get("use_rag") else 0),
        })
    return out


@router.post("/enterprise-templates/{key}/deploy", status_code=201, summary="Déployer 1-clic une chaîne d'entreprise adaptée au palier matériel")
async def deploy_enterprise_template(
    key: str,
    background_tasks: BackgroundTasks,
    tier: Optional[str] = Query(default=None),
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

    gpus = read_nvidia_gpus()
    ram = read_system_ram()
    res = evaluate_resources(db, gpus, ram, [], [])
    active_tier_id = (tier.strip().upper() if tier else res["hardware_tier"]["id"])
    resolved_tpl = resolve_template_for_tier(tpl, active_tier_id)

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
    if resolved_tpl.get("use_rag"):
        rag_id = f"rag-{uuid.uuid4().hex[:6]}"
        nodes.append({
            "id": rag_id,
            "type": "agentNode",
            "position": {"x": x_pos, "y": 140},
            "data": {
                "label": "Salle d'archives RAG",
                "node_type": "rag",
                "role": "Recherche vectorielle dans Obsidian & Base Clients.",
                "model": resolved_tpl["embedding_model"],
                "status": "operational",
                "metrics": {"ttft_ms": 45, "tokens_per_sec": 0, "tokens_total": 0, "success_rate": 100.0, "executions": 0},
            },
        })
        prev_id = rag_id
        x_pos += 260

    r_agents = resolved_tpl["resolved_agents"]
    if resolved_tpl.get("parallel") and len(r_agents) >= 3:
        # Topologie parallèle : les agents 0..N-2 travaillent simultanément puis convergent vers le dernier agent
        branch_ids = []
        for idx, ag in enumerate(r_agents[:-1]):
            nid = f"ag-{uuid.uuid4().hex[:6]}"
            branch_ids.append(nid)
            nodes.append({
                "id": nid,
                "type": "agentNode",
                "position": {"x": x_pos, "y": 80 + idx * 140},
                "data": {
                    "label": ag["label"],
                    "node_type": ag["node_type"],
                    "role": ag["role"],
                    "skills": ag["skills"],
                    "system_prompt": ag["system_prompt"],
                    "connector_id": base_conn_id,
                    "connector_type": "ollama",
                    "connector_name": base_conn_name,
                    "model": ag["model"],
                    "temperature": ag["temperature"],
                    "max_context": 16384,
                    "timeout_sec": 60,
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
        last_ag = r_agents[-1]
        synth_id = f"ag-{uuid.uuid4().hex[:6]}"
        nodes.append({
            "id": synth_id,
            "type": "agentNode",
            "position": {"x": x_pos + 280, "y": 140},
            "data": {
                "label": last_ag["label"],
                "node_type": last_ag["node_type"],
                "role": last_ag["role"],
                "skills": last_ag["skills"],
                "system_prompt": last_ag["system_prompt"],
                "connector_id": base_conn_id,
                "connector_type": "ollama",
                "connector_name": base_conn_name,
                "model": last_ag["model"],
                "temperature": last_ag["temperature"],
                "max_context": 16384,
                "timeout_sec": 60,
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
        for ag in r_agents:
            nid = f"ag-{uuid.uuid4().hex[:6]}"
            nodes.append({
                "id": nid,
                "type": "agentNode",
                "position": {"x": x_pos, "y": 140},
                "data": {
                    "label": ag["label"],
                    "node_type": ag["node_type"],
                    "role": ag["role"],
                    "skills": ag["skills"],
                    "system_prompt": ag["system_prompt"],
                    "connector_id": base_conn_id,
                    "connector_type": "ollama",
                    "connector_name": base_conn_name,
                    "model": ag["model"],
                    "temperature": ag["temperature"],
                    "max_context": 16384,
                    "timeout_sec": 60,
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
        name=f"{resolved_tpl['name']} ({active_tier_id})",
        category=resolved_tpl["pole"],
        description=f"{resolved_tpl['description']} [Calibré {active_tier_id}]",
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
    log_audit(db, user.email, "CHAIN_CREATED", "chain", new_chain.id, eff_tid, detail=f"Déploiement : {new_chain.name} ({active_tier_id})")
    await ws_manager.broadcast_tenant(
        eff_tid,
        {"type": "chain_updated", "chain_id": new_chain.id, "version": 1, "status": "operational"},
    )
    return {"id": new_chain.id, "name": new_chain.name, "tier": active_tier_id, "models": resolved_tpl["unique_models"], "status": "operational"}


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
