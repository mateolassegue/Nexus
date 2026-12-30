"""Chat avec le 'Chef' (Orchestrateur) : cartes de validation Avant / Après."""

import copy
from datetime import datetime, timezone
import time
from typing import List, Optional
import uuid
import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import AgentChain, ChainVersion, ChefProposal, Tenant, User
from app.schemas import ChefPromptRequest, ChefProposalOut
from app.security import assert_tenant_access, get_current_user, log_audit
from app.services.chef_orchestrator import build_chef_proposal
from app.services.prompt_trace import (
    abort_live_trace,
    finish_live_trace,
    make_trace_step,
    start_live_trace,
)
from app.services.resource_manager import get_configured_orchestrator
from app.services.diagnostics import recompute_chain_health, resolve_node_incidents
from app.routers.chains import _validate_node_connectors
from app.services.ws_manager import ws_manager

router = APIRouter(prefix="/api/chains/{chain_id}/chef", tags=["Chef Orchestrateur"])

# Stockage léger en mémoire pour les propositions et l'historique quand l'espace a 0 chaîne (`workspace`)
_WORKSPACE_PROPOSALS: dict[str, dict] = {}
_WORKSPACE_HISTORY: dict[str, list[dict]] = {}


def _ollama_root() -> str:
    from app.config import get_settings
    raw = (get_settings().embedding_endpoint or "http://127.0.0.1:11434/v1").strip().rstrip("/")
    if raw.endswith("/v1"):
        raw = raw[:-3]
    return raw


async def _bg_unload_unused_models() -> None:
    """Décharge d'Ollama tous les modèles hors Orchestrateur configuré quand toutes les chaînes sont supprimées."""
    from app.services.resource_manager import get_configured_orchestrator
    ollama_base = _ollama_root()
    active_boss = (get_configured_orchestrator() or "").strip().lower()
    async with httpx.AsyncClient(timeout=15.0, verify=False, trust_env=False) as client:
        try:
            r = await client.get(f"{ollama_base}/api/ps", timeout=3.0)
            if r.status_code != 200:
                return
            for m in r.json().get("models", []):
                name = m.get("name", "")
                low = name.lower()
                if not name:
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


async def _bg_pull_models(models: list[str]) -> None:
    """Installe en arrière-plan une liste de modèles Ollama après validation web (quota disque vérifié)."""
    from app.database import SessionLocal
    from app.services.model_pulls import pull_ollama_model_tracked
    from app.services.resource_manager import check_disk_quota_for_model

    ollama_base = _ollama_root()
    async with httpx.AsyncClient(timeout=300.0, verify=False, trust_env=False) as client:
        installed_raw: list = []
        try:
            r_tags = await client.get(f"{ollama_base}/api/tags", timeout=5.0)
            if r_tags.status_code == 200:
                installed_raw = r_tags.json().get("models", [])
        except Exception:
            pass
        for model_name in models or []:
            m = (model_name or "").strip()
            if not m:
                continue
            db = SessionLocal()
            try:
                quota = check_disk_quota_for_model(db, m, installed_raw)
            finally:
                db.close()
            if not quota.get("allowed"):
                continue
            await pull_ollama_model_tracked(ollama_base, m, source="orchestrator_validated")


async def _bg_delete_models(models: list[str]) -> None:
    """Décharge puis supprime d'Ollama les modèles validés par l'utilisateur."""
    ollama_base = _ollama_root()
    async with httpx.AsyncClient(timeout=30.0, verify=False, trust_env=False) as client:
        for model_name in models or []:
            m = (model_name or "").strip()
            if not m:
                continue
            try:
                if "embed" in m.lower():
                    await client.post(f"{ollama_base}/api/embed", json={"model": m, "input": "x", "keep_alive": 0})
                else:
                    await client.post(f"{ollama_base}/api/generate", json={"model": m, "prompt": "", "keep_alive": 0})
            except Exception:
                pass
            try:
                await client.request("DELETE", f"{ollama_base}/api/delete", json={"name": m}, timeout=15.0)
            except Exception:
                pass


def _assign_model_in_tenant_chains(db: Session, tid: str, agent_query: str, model_name: str) -> Optional[str]:
    """Assigne `model_name` au premier agent correspondant à `agent_query` dans les chaînes du tenant."""
    q_low = (agent_query or "").lower()
    chains = db.query(AgentChain).filter(AgentChain.tenant_id == tid).all()
    for ch in chains:
        nodes = copy.deepcopy(ch.nodes or [])
        updated = False
        for n in nodes:
            d = n.get("data", {}) if isinstance(n, dict) else {}
            if d.get("node_type") not in ("agent", "tool"):
                continue
            lbl = str(d.get("label") or "").lower()
            role = str(d.get("role") or "").lower()
            nid = str(n.get("id") or "").lower()
            if (lbl and lbl in q_low) or (nid and nid in q_low) or any(tok in lbl or tok in role for tok in q_low.split() if len(tok) >= 4):
                d["model"] = model_name
                n["data"] = d
                updated = True
                break
        if updated:
            ch.nodes = nodes
            ch.version += 1
            recompute_chain_health(db, ch)
            return ch.id
    return None


async def _apply_workspace_snapshot(
    db: Session,
    tid: str,
    snap: dict,
    user_email: str,
    background_tasks: BackgroundTasks,
) -> list[str]:
    """Applique une opération globale validée (chaînes, install/suppression de modèles, assignation)."""
    if snap.get("delete_all"):
        existing = db.query(AgentChain).filter(AgentChain.tenant_id == tid).all()
        for ch in existing:
            db.delete(ch)
        db.flush()
        background_tasks.add_task(_bg_unload_unused_models)

    created_ids: list[str] = []
    for spec in snap.get("create_chains", []):
        new_nodes = copy.deepcopy(spec.get("nodes", []))
        _validate_node_connectors(db, tid, new_nodes)
        new_chain = AgentChain(
            id=f"chain-{uuid.uuid4().hex[:8]}",
            tenant_id=tid,
            name=spec.get("name", "Nouvelle Chaîne"),
            description=spec.get("description", ""),
            category=spec.get("category", "Développement"),
            status="operational",
            version=1,
            nodes=new_nodes,
            edges=copy.deepcopy(spec.get("edges", [])),
        )
        recompute_chain_health(db, new_chain)
        db.add(new_chain)
        db.flush()
        db.add(
            ChainVersion(
                id=f"ver-{uuid.uuid4().hex[:8]}",
                chain_id=new_chain.id,
                tenant_id=tid,
                version=1,
                summary="Création validée via Orchestrateur",
                author_email=user_email,
                source="chef",
                nodes_snapshot=copy.deepcopy(new_chain.nodes),
                edges_snapshot=copy.deepcopy(new_chain.edges),
            )
        )
        created_ids.append(new_chain.id)
        background_tasks.add_task(_bg_activate_chain_models, new_nodes)

    if snap.get("install_models"):
        background_tasks.add_task(_bg_pull_models, list(snap["install_models"]))

    if snap.get("delete_models"):
        background_tasks.add_task(_bg_delete_models, list(snap["delete_models"]))

    assign = snap.get("assign_agent_model")
    if isinstance(assign, dict) and assign.get("model"):
        target_model = str(assign["model"]).strip()
        ch_id = _assign_model_in_tenant_chains(db, tid, str(assign.get("agent_query") or ""), target_model)
        if ch_id:
            created_ids.append(ch_id)
        background_tasks.add_task(_bg_pull_models, [target_model])

    return created_ids


async def create_pending_web_proposal_from_chat(
    db: Session,
    tenant_id: str,
    user_email: str,
    user_message: str,
    result: dict,
) -> ChefProposalOut:
    """Crée et diffuse sur la page web une proposition Valider/Refuser depuis /api/chat/completions ou /v1/chat/completions."""
    prop_id = f"chef-{uuid.uuid4().hex[:8]}"
    first_chain = (
        db.query(AgentChain)
        .filter(AgentChain.tenant_id == tenant_id)
        .order_by(AgentChain.created_at.asc())
        .first()
    )
    if not first_chain:
        out = ChefProposalOut(
            id=prop_id,
            chain_id="workspace",
            user_email=user_email,
            user_request=user_message.strip(),
            assistant_reply=result["assistant_reply"],
            action_type=result["action_type"],
            diff_summary=result.get("diff_summary") or [],
            before_snapshot=result.get("before_snapshot") or {},
            after_snapshot=result.get("after_snapshot"),
            mode_used=result.get("mode_used", "rules"),
            status="pending",
            created_at=datetime.now(timezone.utc),
            decided_at=None,
        )
        _WORKSPACE_PROPOSALS[prop_id] = {"tenant_id": tenant_id, "out": out}
        await ws_manager.broadcast_tenant(
            tenant_id,
            {"type": "chef_proposal", "chain_id": "workspace", "proposal_id": prop_id, "status": "pending"},
        )
        return out

    proposal = ChefProposal(
        id=prop_id,
        tenant_id=tenant_id,
        chain_id=first_chain.id,
        user_email=user_email,
        user_request=user_message.strip(),
        assistant_reply=result["assistant_reply"],
        action_type=result["action_type"],
        diff_summary=result.get("diff_summary") or [],
        before_snapshot=result.get("before_snapshot") or {},
        after_snapshot=result.get("after_snapshot"),
        mode_used=result.get("mode_used", "rules"),
        status="pending",
    )
    db.add(proposal)
    db.commit()
    db.refresh(proposal)
    await ws_manager.broadcast_tenant(
        tenant_id,
        {"type": "chef_proposal", "chain_id": first_chain.id, "proposal_id": proposal.id, "status": "pending"},
    )
    return ChefProposalOut.model_validate(proposal)


async def _bg_activate_chain_models(nodes: list) -> None:
    """Vérifie/installe (si quota disque OK) puis préchauffe uniquement le 1er agent de la chaîne (économie VRAM)."""
    from app.database import SessionLocal
    from app.services.resource_manager import check_disk_quota_for_model

    ollama_base = _ollama_root()
    first_model = None
    for n in nodes or []:
        d = n.get("data", {}) if isinstance(n, dict) else {}
        if d.get("node_type") in ("agent", "tool"):
            m = (d.get("model") or "").strip()
            if m:
                first_model = m
                break
    if not first_model:
        return
    async with httpx.AsyncClient(timeout=300.0, verify=False, trust_env=False) as client:
        try:
            r_tags = await client.get(f"{ollama_base}/api/tags", timeout=3.0)
            if r_tags.status_code != 200:
                return
            installed_raw = r_tags.json().get("models", [])
            installed_names = {m.get("name") for m in installed_raw if m.get("name")}
            is_installed = first_model in installed_names or any(n.startswith(f"{first_model}:") for n in installed_names)
            if not is_installed:
                db = SessionLocal()
                try:
                    quota = check_disk_quota_for_model(db, first_model, installed_raw)
                finally:
                    db.close()
                if not quota.get("allowed"):
                    return
                from app.services.model_pulls import pull_ollama_model_tracked
                ok_pull, _ = await pull_ollama_model_tracked(ollama_base, first_model, source="chain_auto")
                if not ok_pull:
                    return
            await client.post(
                f"{ollama_base}/api/generate",
                json={"model": first_model, "prompt": "", "keep_alive": "10m"},
                timeout=60.0,
            )
        except Exception:
            pass


def _get_chain(chain_id: str, user: User, db: Session) -> AgentChain:
    if chain_id == "workspace":
        tid = user.tenant_id
        if not tid:
            first_t = db.query(Tenant).order_by(Tenant.created_at.asc()).first()
            tid = first_t.id if first_t else "tenant-alpha"
        return AgentChain(
            id="workspace",
            tenant_id=tid,
            name="Espace de travail (0 chaîne)",
            category="Général",
            status="operational",
            nodes=[],
            edges=[],
            version=1,
            avg_latency_ms=0,
        )
    chain = db.query(AgentChain).filter(AgentChain.id == chain_id).first()
    if not chain:
        raise HTTPException(status_code=404, detail="Chaîne introuvable.")
    assert_tenant_access(user, chain.tenant_id)
    return chain


@router.get("/history", response_model=List[ChefProposalOut], summary="Historique du chat avec le Chef")
def chef_history(chain_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    chain = _get_chain(chain_id, user, db)
    q = db.query(ChefProposal).filter(ChefProposal.tenant_id == chain.tenant_id)
    if chain.id != "workspace":
        q = q.filter((ChefProposal.chain_id == chain.id) | (ChefProposal.chain_id.is_(None)))
        return q.order_by(ChefProposal.created_at.asc()).limit(40).all()
    db_items = [ChefProposalOut.model_validate(p) for p in q.order_by(ChefProposal.created_at.asc()).limit(30).all()]
    ws_items = [
        entry["out"]
        for entry in _WORKSPACE_PROPOSALS.values()
        if entry.get("tenant_id") == chain.tenant_id
    ]
    return db_items + ws_items


@router.post("/propose", response_model=ChefProposalOut, summary="Envoyer une instruction au Chef (génère une carte Avant/Après)")
async def chef_propose(
    chain_id: str,
    payload: ChefPromptRequest,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    chain = _get_chain(chain_id, user, db)
    t0 = time.perf_counter()
    pending_model = (get_configured_orchestrator() or "orchestrateur-local") if payload.use_llm else "chef-regles-deterministes"
    live_tid = start_live_trace(
        tenant_id=chain.tenant_id,
        actor_email=user.email,
        source="chef_chat",
        prompt_text=payload.message.strip(),
        chain_id=chain.id,
        chain_name="Chef Orchestrateur (Espace de travail)" if chain.id == "workspace" else f"Chef → {chain.name}",
        route_type="chef_orchestrator",
        initial_steps=[
            make_trace_step(
                index=0,
                node_id="chef-orchestrator",
                label="Chef Orchestrateur",
                role="chef",
                model=pending_model,
                status="running",
                input_message=payload.message.strip(),
                output_message="Analyse de la demande en cours...",
                handoff_label="En cours...",
            )
        ],
    )
    try:
        result = await build_chef_proposal(db, chain, payload.message, use_llm=payload.use_llm)
    except Exception:
        abort_live_trace(live_tid)
        raise
    chef_ms = int((time.perf_counter() - t0) * 1000)

    status_value = "pending" if result["action_type"] == "modify" and result["after_snapshot"] else "info"
    prop_id = f"chef-{uuid.uuid4().hex[:8]}"
    chef_model = (
        get_configured_orchestrator() or "orchestrateur-local"
        if result.get("mode_used") == "llm"
        else "chef-regles-deterministes"
    )
    chef_steps = [
        make_trace_step(
            index=0,
            node_id="chef-orchestrator",
            label="Chef Orchestrateur",
            role="chef",
            model=chef_model,
            latency_ms=chef_ms,
            status="ok",
            input_message=payload.message.strip(),
            output_message=result["assistant_reply"],
            handoff_label=f"Action : {result['action_type']} ({result['mode_used']})",
        )
    ]

    # Si aucune chaîne n'existe encore (`workspace`), on mémorise la proposition + l'historique pour que Valider/Refuser et la mémoire fonctionnent
    if chain.id == "workspace":
        out = ChefProposalOut(
            id=prop_id,
            chain_id="workspace",
            user_email=user.email,
            user_request=payload.message.strip(),
            assistant_reply=result["assistant_reply"],
            action_type=result["action_type"],
            diff_summary=result["diff_summary"],
            before_snapshot=result["before_snapshot"],
            after_snapshot=result["after_snapshot"],
            mode_used=result["mode_used"],
            status=status_value,
            created_at=datetime.now(timezone.utc),
            decided_at=None,
        )
        _WORKSPACE_PROPOSALS[prop_id] = {"tenant_id": chain.tenant_id, "out": out}
        hist = _WORKSPACE_HISTORY.setdefault(chain.tenant_id, [])
        hist.append({"user": payload.message.strip(), "assistant": result["assistant_reply"]})
        if len(hist) > 12:
            del hist[:-12]
        finish_live_trace(
            db,
            live_tid,
            final_output=result["assistant_reply"],
            steps=chef_steps,
            chain_id="workspace",
            chain_name="Chef Orchestrateur (Espace de travail)",
            route_type="chef_orchestrator",
            status="completed",
            total_latency_ms=chef_ms,
        )
        return out

    proposal = ChefProposal(
        id=prop_id,
        tenant_id=chain.tenant_id,
        chain_id=chain.id,
        user_email=user.email,
        user_request=payload.message.strip(),
        assistant_reply=result["assistant_reply"],
        action_type=result["action_type"],
        diff_summary=result["diff_summary"],
        before_snapshot=result["before_snapshot"],
        after_snapshot=result["after_snapshot"],
        mode_used=result["mode_used"],
        status=status_value,
    )
    db.add(proposal)
    db.commit()
    db.refresh(proposal)

    # Journal technique anonymisé (ne jamais enregistrer le texte brut du prompt sensible)
    log_audit(
        db,
        user.email,
        "CHEF_PROPOSAL_CREATED",
        "chain",
        chain.id,
        chain.tenant_id,
        detail=f"Action={proposal.action_type}, mode={proposal.mode_used} (requête non journalisée)",
    )
    finish_live_trace(
        db,
        live_tid,
        final_output=result["assistant_reply"],
        steps=chef_steps,
        chain_id=chain.id,
        chain_name=f"Chef → {chain.name}",
        route_type="chef_orchestrator",
        status="completed",
        total_latency_ms=chef_ms,
    )
    await ws_manager.broadcast_tenant(
        chain.tenant_id,
        {"type": "chef_proposal", "chain_id": chain.id, "proposal_id": proposal.id, "status": proposal.status},
    )
    return proposal


@router.post("/{proposal_id}/apply", response_model=ChefProposalOut, summary="Valider et appliquer la proposition du Chef")
async def chef_apply(
    chain_id: str,
    proposal_id: str,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if chain_id == "workspace" and proposal_id in _WORKSPACE_PROPOSALS:
        entry = _WORKSPACE_PROPOSALS.pop(proposal_id)
        out: ChefProposalOut = entry["out"]
        tid = entry["tenant_id"]
        snap = out.after_snapshot or {}
        created_ids = await _apply_workspace_snapshot(db, tid, snap, user.email, background_tasks)
        db.commit()
        if created_ids:
            await ws_manager.broadcast_tenant(
                tid,
                {"type": "chain_updated", "chain_id": created_ids[0], "version": 1, "status": "operational"},
            )
        return out.model_copy(update={"status": "applied", "decided_at": datetime.now(timezone.utc)})

    chain = _get_chain(chain_id, user, db)
    proposal = (
        db.query(ChefProposal)
        .filter(ChefProposal.id == proposal_id, ChefProposal.chain_id == chain.id)
        .first()
    )
    if not proposal:
        raise HTTPException(status_code=404, detail="Proposition introuvable.")
    if proposal.status != "pending" or not proposal.after_snapshot:
        raise HTTPException(status_code=400, detail="Cette proposition ne peut plus être appliquée.")

    snap = proposal.after_snapshot or {}
    if snap.get("workspace_op"):
        tid = chain.tenant_id
        # Sérialise la proposition avant la suppression en cascade éventuelle de `chain`
        proposal.status = "applied"
        proposal.decided_at = datetime.now(timezone.utc)
        db.flush()
        proposal_out = ChefProposalOut.model_validate(proposal)

        created_ids = await _apply_workspace_snapshot(db, tid, snap, user.email, background_tasks)
        db.commit()
        log_audit(db, user.email, "ORCHESTRATOR_WORKSPACE_APPLIED", "chain", created_ids[0] if created_ids else None, tid, detail=f"delete_all={snap.get('delete_all')}, created={len(created_ids)}")
        await ws_manager.broadcast_tenant(tid, {"type": "chain_updated", "chain_id": created_ids[0] if created_ids else "", "version": 1, "status": "operational"})
        return proposal_out

    new_nodes = copy.deepcopy(snap.get("nodes", []))
    _validate_node_connectors(db, chain.tenant_id, new_nodes)
    chain.nodes = new_nodes
    chain.edges = copy.deepcopy(proposal.after_snapshot.get("edges", []))
    for n in chain.nodes:
        if n.get("data", {}).get("status") == "operational":
            resolve_node_incidents(db, chain.id, n["id"])

    chain.version += 1
    recompute_chain_health(db, chain)

    db.add(
        ChainVersion(
            id=f"ver-{uuid.uuid4().hex[:8]}",
            chain_id=chain.id,
            tenant_id=chain.tenant_id,
            version=chain.version,
            summary=f"Modification validée via Chef ({len(proposal.diff_summary or [])} changement(s))",
            author_email=user.email,
            source="chef",
            nodes_snapshot=copy.deepcopy(chain.nodes),
            edges_snapshot=copy.deepcopy(chain.edges),
        )
    )

    proposal.status = "applied"
    proposal.decided_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(proposal)

    log_audit(db, user.email, "CHEF_PROPOSAL_APPLIED", "chain", chain.id, chain.tenant_id, detail=f"Version v{chain.version}")
    await ws_manager.broadcast_tenant(
        chain.tenant_id,
        {"type": "chain_updated", "chain_id": chain.id, "version": chain.version, "status": chain.status},
    )
    return proposal


@router.post("/{proposal_id}/reject", response_model=ChefProposalOut, summary="Refuser la proposition du Chef")
def chef_reject(
    chain_id: str,
    proposal_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if chain_id == "workspace" and proposal_id in _WORKSPACE_PROPOSALS:
        entry = _WORKSPACE_PROPOSALS.pop(proposal_id)
        out: ChefProposalOut = entry["out"]
        return out.model_copy(update={"status": "rejected", "decided_at": datetime.now(timezone.utc)})

    chain = _get_chain(chain_id, user, db)
    proposal = (
        db.query(ChefProposal)
        .filter(ChefProposal.id == proposal_id, ChefProposal.chain_id == chain.id)
        .first()
    )
    if not proposal:
        raise HTTPException(status_code=404, detail="Proposition introuvable.")
    if proposal.status != "pending":
        raise HTTPException(status_code=400, detail="Cette proposition est déjà traitée.")

    proposal.status = "rejected"
    proposal.decided_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(proposal)
    log_audit(db, user.email, "CHEF_PROPOSAL_REJECTED", "chain", chain.id, chain.tenant_id, detail=f"Proposition {proposal.id}")
    return proposal
