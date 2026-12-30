"""API entrante Nexus — Clés clients (nx_live_...) & passerelle OpenAI-compatible (/v1/*)."""

import asyncio
import hashlib
import json
import re
import secrets
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.data.ecosystem_presets import ECOSYSTEM_AGENTS, get_ecosystem_agent, resolve_agent_for_tier
from app.data.enterprise_library import ENTERPRISE_CHAIN_TEMPLATES, match_enterprise_template
from app.database import SessionLocal, get_db
from app.models import AgentChain, Connector, InboundApiKey, LearnedRoutine, TelemetryEvent, Tenant, User
from app.routers.chef import _bg_activate_chain_models, create_pending_web_proposal_from_chat
from app.security import (
    decrypt_secret,
    encrypt_secret,
    get_current_user,
    log_audit,
    resolve_effective_tenant_id,
)
from app.services.boss_router import (
    correct_prompt_for_dispatch,
    get_installed_models_cached,
    maybe_unload_boss_for_specialist,
    model_fits_vram_with_context,
    needs_exclusive_vram_relay,
    route_request_via_boss,
    translate_output_from_english_via_boss,
    unload_ollama_model_quiet,
    vram_coordinator,
)
from app.services.chain_runner import execute_chain_real
from app.services.chef_orchestrator import build_chef_proposal
from app.services.dynamic_planner import build_dynamic_agent_plan, execute_dynamic_plan
from app.services.local_rag import search_tenant_documents
from app.services.routine_memory import (
    format_routine_hint,
    is_static_cache_eligible,
    lookup_learned_routine,
    record_learned_routine,
    touch_routine_hit,
)
from app.services.prompt_trace import (
    abort_live_trace,
    build_steps_from_chain_result,
    finish_live_trace,
    make_trace_step,
    record_prompt_trace,
    start_live_trace,
    update_live_trace,
)
from app.services.resource_manager import (
    evaluate_resources,
    get_configured_orchestrator,
    read_nvidia_gpus,
    read_system_ram,
)
from app.services.skill_guardrails import (
    apply_skill_guardrails,
    check_python_syntax,
    extract_openai_tool_calls,
    is_phantom_tool_json_leak,
    is_promise_without_tool_call,
    normalize_ollama_messages_for_tools,
    replace_user_prose_preserving_wrappers,
    sanitize_tools_for_ollama,
    sanitize_user_message_for_model,
    strip_ide_wrapper_tags,
    strip_think_tags,
)
from app.services.user_memory import (
    extract_and_update_memory,
    format_memory_prompt_block,
    get_remembered_city,
    sync_memory_from_messages,
)
from app.services.web_search import fetch_live_web_context, is_weather_query
from app.services.ws_manager import ws_manager


def _compute_ollama_num_ctx(
    messages: List[Dict[str, Any]],
    tools: Optional[List[Dict[str, Any]]] = None,
    model: str = "",
) -> int:
    """Calcule une fenêtre `num_ctx` suffisante pour VS Code / clients OpenAI (évite HTTP 400 > 4096 tokens)."""
    try:
        raw_chars = len(json.dumps(messages, ensure_ascii=False))
        if tools:
            raw_chars += len(json.dumps(tools, ensure_ascii=False))
    except Exception:
        raw_chars = sum(len(str(m.get("content") or "")) for m in messages)
    est_tokens = (raw_chars // 3) + 2048
    low_m = (model or "").lower()
    is_heavy = any(tag in low_m for tag in (":24b", ":27b", ":30b", ":32b", ":70b"))
    if not is_heavy:
        # Paliers stables 32K -> 64K pour éviter qu'Ollama ne réalloue et ne recalcule
        # tout le cache KV à chaque palier intermédiaire (40K, 48K, 56K) en conversation longue.
        return 32768 if est_tokens <= 28672 else 65536
    base_ctx = 8192
    max_ctx = 32768
    if est_tokens <= base_ctx:
        return base_ctx
    needed = ((est_tokens + 4095) // 4096) * 4096
    return min(max_ctx, max(base_ctx, needed))


_SYS_NOTIF_RE = re.compile(r"^\s*<system_notification>\s*([\s\S]*?)\s*</system_notification>\s*$", re.IGNORECASE)


def _format_trace_prompt_display(prompt: str) -> str:
    """Formate proprement les notifications techniques IDE (ex. <system_notification>) dans les traces UI."""
    raw = (prompt or "").strip()
    m = _SYS_NOTIF_RE.match(raw)
    if m:
        inner = re.sub(r"\s+", " ", m.group(1)).strip()
        return f"🔔 Notification IDE : {inner}" if inner else "🔔 Notification IDE"
    return raw


def _replace_last_user_message_text(msgs: List[Dict[str, Any]], corrected_text: str) -> List[Dict[str, Any]]:
    """Remplace uniquement la prose du dernier message `role: user` en préservant fichiers/contexte IDE."""
    clean = (corrected_text or "").strip()
    if not clean or not msgs:
        return msgs
    out = [dict(m) for m in msgs]
    for idx in range(len(out) - 1, -1, -1):
        if out[idx].get("role") == "user" and str(out[idx].get("content") or "").strip():
            out[idx]["content"] = replace_user_prose_preserving_wrappers(
                str(out[idx].get("content") or ""),
                clean,
            )
            break
    return out


def _extract_client_system_context(normalized_msgs: List[Dict[str, str]]) -> str:
    """Conserve le contexte `role: system` / `developer` envoyé par Open WebUI, OpenCode ou VS Code.

    Préserve toujours la tête ET la fin (où OpenCode / Claude Code / Cline placent `<env>` et `Working directory`).
    """
    parts = [
        m["content"].strip()
        for m in normalized_msgs
        if m.get("role") in ("system", "developer") and (m.get("content") or "").strip()
    ]
    if not parts:
        return ""
    joined = "\n\n".join(parts)
    if len(joined) > 8000:
        joined = f"{joined[:3500]}\n\n[...]\n\n{joined[-4500:]}"
    return f"\n\nContexte système transmis par le client :\n{joined}"


_SHORT_FOLLOWUP_RE = re.compile(
    r"^\s*(?:et\s+pour|et\s+[àa]|et\s+a|et\s+sur|et\s+en|et\s+demain|et\b|pour\b|[àa]\b|sinon\b|plut[ôo]t\b)",
    re.IGNORECASE,
)


def _resolve_effective_query(prompt: str, normalized_msgs: List[Dict[str, str]]) -> str:
    """Résout les relances courtes (ex. « et pour londre ? » après une question météo)."""
    clean = (prompt or "").strip()
    if len(clean) > 48 or not _SHORT_FOLLOWUP_RE.match(clean):
        return clean
    prev_users = [
        (m.get("content") or "").strip()
        for m in normalized_msgs
        if m.get("role") == "user" and (m.get("content") or "").strip()
    ]
    if len(prev_users) >= 2:
        prev_q = prev_users[-2]
        if is_weather_query(prev_q):
            return f"météo {clean}"
    return clean


_UI_TARGET_KEYWORDS: Dict[str, List[str]] = {
    "agent-coder": ["code", "codeur", "dev", "développ", "debug", "script", "python", "typescript", "coder", "programme"],
    "agent-auditor": ["audit", "relect", "qualit", "sécurit", "securit", "bug", "faille", "vérif", "verif", "review"],
    "agent-devops": ["devops", "docker", "linux", "shell", "serveur", "réseau", "reseau", "sre", "infra", "déploi"],
    "agent-rag-support": ["support", "sav", "rag", "archive", "document", "procédure", "procedure", "client"],
    "agent-verifier": ["vérif", "verif", "relect", "qualit", "contrôle", "controle", "source"],
    "agent-reasoner": ["raison", "logique", "math", "relect", "archit", "analyse", "deepseek"],
    "agent-sales": ["commercial", "vente", "devis", "prospection", "mail", "email", "b2b"],
    "agent-finance-json": ["finance", "facture", "compta", "tva", "trésor", "tresor"],
    "agent-legal": ["jurid", "contrat", "rgpd", "clause", "légal", "legal"],
    "agent-erp": ["erp", "odoo", "commande", "stock", "sku", "achat"],
    "agent-analyst": ["synth", "rapport", "réunion", "reunion", "analyst", "décision", "decision"],
}


def _match_created_ui_agent(
    chains: List[AgentChain],
    prompt: str,
    boss_target: str = "",
) -> Optional[Tuple[AgentChain, Dict[str, Any]]]:
    """Sélectionne uniquement un VRAI agent/nœud créé par l'utilisateur dans les chaînes de l'interface.

    Ne crée ni n'invente jamais d'agent fantôme absent de l'interface.
    """
    if not chains:
        return None
    low_prompt = (prompt or "").lower()
    target_kws = _UI_TARGET_KEYWORDS.get(boss_target or "", [])
    prompt_tokens = [tok for tok in re.findall(r"[a-zàâäéèêëïîôöùûüç0-9]+", low_prompt) if len(tok) >= 4]

    best_pair: Optional[Tuple[AgentChain, Dict[str, Any]]] = None
    best_score = 0

    for ch in chains:
        chain_ctx = f"{ch.name or ''} {ch.category or ''} {ch.description or ''}".lower()
        for nd in (ch.nodes or []):
            if not isinstance(nd, dict):
                continue
            nd_data = nd.get("data") if isinstance(nd.get("data"), dict) else {}
            if nd_data.get("node_type") not in ("agent", "tool", "rag"):
                continue
            mdl = str(nd_data.get("model") or "").strip()
            lbl = str(nd_data.get("label") or "").strip()
            if not mdl and not lbl:
                continue

            node_hay = f"{lbl} {nd_data.get('role', '')} {nd_data.get('system_prompt', '')} {mdl}".lower()
            score = 0

            # Correspondance avec la cible sémantique du Boss
            for kw in target_kws:
                if kw in node_hay:
                    score += 6
                elif kw in chain_ctx:
                    score += 2

            # Correspondance directe avec les mots du prompt utilisateur
            for tok in prompt_tokens:
                if tok in node_hay:
                    score += 3
                elif tok in chain_ctx:
                    score += 1

            # Bonus léger si le prompt demande explicitement un outil/fichier/code et le nœud est un agent de code
            if boss_target == "chain" and score == 0:
                score = 1

            if score > best_score:
                best_score = score
                best_pair = (ch, nd)

    return best_pair


def _select_best_chain_for_prompt(chains: List[AgentChain], prompt: str) -> Optional[AgentChain]:
    """Route automatiquement la demande vers la chaîne multi-agents la plus pertinente."""
    if not chains:
        return None
    if len(chains) == 1:
        return chains[0]

    low = prompt.lower()
    matched_tpl = match_enterprise_template(prompt)
    best_chain = chains[0]
    best_score = -1

    for ch in chains:
        score = 0
        haystack = " ".join([
            ch.name or "",
            ch.category or "",
            ch.description or "",
            " ".join(
                f"{(n.get('data') or {}).get('label', '')} {(n.get('data') or {}).get('role', '')}"
                for n in (ch.nodes or [])
                if isinstance(n, dict)
            ),
        ]).lower()

        # Correspondance directe avec le template métier détecté
        if matched_tpl:
            if (matched_tpl.get("name") or "").lower() in haystack:
                score += 10
            if (matched_tpl.get("pole") or "").lower() in haystack:
                score += 6
            for kw in matched_tpl.get("keywords", []):
                if kw.lower() in haystack:
                    score += 2

        # Correspondance par mots significatifs du prompt (>= 4 lettres)
        for tok in re.findall(r"[a-zàâäéèêëïîôöùûüç0-9]+", low):
            if len(tok) >= 4 and tok in haystack:
                score += 2

        if ch.status == "operational":
            score += 1

        if score > best_score:
            best_score = score
            best_chain = ch

    return best_chain

router = APIRouter(tags=["API Entrante & Passerelle OpenAI"])


def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _mask_prefix(prefix: str) -> str:
    return f"{prefix}••••••••••••••••"


class InboundKeyCreate(BaseModel):
    label: str = Field(..., min_length=1, max_length=160)
    scope: str = Field(default="Chaînes + Orchestrateur", max_length=80)


class InboundKeyOut(BaseModel):
    id: str
    tenant_id: str
    label: str
    key_masked: str
    scope: str
    is_active: bool
    created_by_email: str
    last_used_at: Optional[datetime] = None
    created_at: datetime
    api_key: Optional[str] = None  # retournée en clair uniquement à la création


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="allow")
    role: str
    content: Union[str, List[Any], None] = ""


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    model: Optional[str] = None
    messages: List[ChatMessage]
    temperature: Optional[float] = 0.2
    max_tokens: Optional[int] = None
    max_completion_tokens: Optional[int] = None
    stream: Optional[bool] = False
    tools: Optional[List[Dict[str, Any]]] = None
    tool_choice: Optional[Any] = None
    response_format: Optional[Dict[str, Any]] = None
    nexus_tier: Optional[str] = None
    nexus_model_override: Optional[str] = None
    nexus_chain_id: Optional[str] = None
    nexus_routed_agent: Optional[str] = None


class TextCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    model: Optional[str] = None
    prompt: Union[str, List[str]] = ""
    suffix: Optional[str] = None
    max_tokens: Optional[int] = 128
    temperature: Optional[float] = 0.0
    stream: Optional[bool] = False
    stop: Optional[Union[str, List[str]]] = None


class EmbeddingRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    model: Optional[str] = None
    input: Union[str, List[str]]


def _extract_text_content(content: Union[str, List[Any], None]) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") in ("text", "input_text", "output_text"):
                parts.append(str(item.get("text") or ""))
        return "\n".join(p for p in parts if p)
    return str(content)


def _authenticate_inbound_key(
    authorization: Optional[str],
    db: Session,
    x_api_key: Optional[str] = None,
    api_key: Optional[str] = None,
) -> InboundApiKey:
    raw_key = ""
    if authorization and authorization.lower().startswith("bearer "):
        raw_key = authorization[7:].strip()
    elif x_api_key and x_api_key.strip():
        raw_key = x_api_key.strip()
    elif api_key and api_key.strip():
        raw_key = api_key.strip()
    if not raw_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="En-tête Authorization: Bearer nx_live_... (ou x-api-key) requis.",
        )

    key_hash = _hash_key(raw_key)
    key_obj = (
        db.query(InboundApiKey)
        .filter(InboundApiKey.key_hash == key_hash, InboundApiKey.is_active.is_(True))
        .first()
    )
    if not key_obj:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Clé API Nexus invalide ou révoquée.",
        )
    key_obj.last_used_at = datetime.now(timezone.utc)
    db.commit()
    return key_obj


@router.get("/api/inbound-keys", response_model=List[InboundKeyOut], summary="Lister les clés API entrantes")
def list_inbound_keys(
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tid = resolve_effective_tenant_id(user, tenant_id)
    q = db.query(InboundApiKey).filter(InboundApiKey.is_active.is_(True))
    if eff_tid:
        q = q.filter(InboundApiKey.tenant_id == eff_tid)
    rows = q.order_by(InboundApiKey.created_at.desc()).all()
    return [
        InboundKeyOut(
            id=r.id,
            tenant_id=r.tenant_id,
            label=r.label,
            key_masked=_mask_prefix(r.key_prefix),
            scope=r.scope,
            is_active=r.is_active,
            created_by_email=r.created_by_email,
            last_used_at=r.last_used_at,
            created_at=r.created_at,
            api_key=decrypt_secret(r.key_encrypted) if r.key_encrypted else None,
        )
        for r in rows
    ]


@router.post("/api/inbound-keys", response_model=InboundKeyOut, status_code=201, summary="Créer une clé API entrante")
def create_inbound_key(
    payload: InboundKeyCreate,
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tid = resolve_effective_tenant_id(user, tenant_id)
    if not eff_tid:
        first_t = db.query(Tenant).order_by(Tenant.created_at.asc()).first()
        if not first_t:
            raise HTTPException(status_code=400, detail="Aucune entreprise configurée.")
        eff_tid = first_t.id

    raw_key = f"nx_live_{secrets.token_hex(16)}"
    key_id = f"ink-{uuid.uuid4().hex[:10]}"
    row = InboundApiKey(
        id=key_id,
        tenant_id=eff_tid,
        label=payload.label.strip(),
        key_prefix=raw_key[:12],
        key_hash=_hash_key(raw_key),
        key_encrypted=encrypt_secret(raw_key),
        scope=payload.scope.strip() or "Chaînes + Orchestrateur",
        is_active=True,
        created_by_email=user.email,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    log_audit(
        db,
        user.email,
        "INBOUND_KEY_CREATED",
        "inbound_key",
        row.id,
        eff_tid,
        detail=f"Clé API entrante créée : {row.label}",
    )

    return InboundKeyOut(
        id=row.id,
        tenant_id=row.tenant_id,
        label=row.label,
        key_masked=_mask_prefix(row.key_prefix),
        scope=row.scope,
        is_active=row.is_active,
        created_by_email=row.created_by_email,
        last_used_at=row.last_used_at,
        created_at=row.created_at,
        api_key=raw_key,
    )


@router.delete("/api/inbound-keys/{key_id}", status_code=204, summary="Révoquer une clé API entrante")
def revoke_inbound_key(
    key_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = db.query(InboundApiKey).filter(InboundApiKey.id == key_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Clé API introuvable.")
    if user.role != "admin_plateforme" and row.tenant_id != user.tenant_id:
        raise HTTPException(status_code=403, detail="Accès refusé.")

    label = row.label
    tid = row.tenant_id
    db.delete(row)
    db.commit()
    log_audit(db, user.email, "INBOUND_KEY_REVOKED", "inbound_key", key_id, tid, detail=f"Révocation : {label}")
    return None


# --- Passerelle OpenAI-compatible pour les applications clientes ---


@router.get("/api/routines", summary="Lister les routines apprises en mémoire procédurale")
def list_learned_routines(
    tenant_id: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tid = resolve_effective_tenant_id(user, tenant_id)
    q = db.query(LearnedRoutine)
    if eff_tid:
        q = q.filter(LearnedRoutine.tenant_id == eff_tid)
    rows = q.order_by(LearnedRoutine.last_used_at.desc()).limit(limit).all()
    return [
        {
            "id": r.id,
            "tenant_id": r.tenant_id,
            "prompt_raw": r.prompt_raw,
            "kind": r.kind,
            "routed_to": r.routed_to,
            "plan_steps": r.plan_steps or [],
            "tools_used": r.tools_used or [],
            "has_cached_reply": bool(r.cached_reply),
            "hit_count": r.hit_count,
            "success_count": r.success_count,
            "last_used_at": r.last_used_at.isoformat() if r.last_used_at else None,
        }
        for r in rows
    ]


@router.get("/v1/models", summary="Lister les chaînes Nexus disponibles (format OpenAI)")
def openai_list_models(
    authorization: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None, alias="x-api-key"),
    api_key: Optional[str] = Header(default=None, alias="api-key"),
    db: Session = Depends(get_db),
):
    key_obj = _authenticate_inbound_key(authorization, db, x_api_key=x_api_key, api_key=api_key)
    chains = (
        db.query(AgentChain)
        .filter(AgentChain.tenant_id == key_obj.tenant_id)
        .order_by(AgentChain.name.asc())
        .all()
    )
    res_eval = evaluate_resources(db, read_nvidia_gpus(), read_system_ram(), [], [])
    hw_tier = res_eval["hardware_tier"]
    tier_id = hw_tier["id"]
    boss_id = get_configured_orchestrator() or hw_tier.get("boss_model") or "qwen3.5:4b"
    coder_ag = get_ecosystem_agent("agent-coder")
    coder_id = resolve_agent_for_tier(coder_ag, tier_id)["recommended_model"] if coder_ag else "qwen2.5-coder:7b"

    now = int(time.time())
    items = [
        {
            "id": "nexus",
            "object": "model",
            "created": now,
            "owned_by": "nexus",
            "name": f"Nexus Assistant (Auto {tier_id} + RAG + VS Code Tools)",
            "context_length": 32768,
            "max_output_tokens": 4096,
            "capabilities": {"tool_calling": True, "streaming": True, "fim": True},
            "status": "operational",
        },
        {
            "id": boss_id,
            "object": "model",
            "created": now,
            "owned_by": "ollama",
            "name": f"{boss_id} (Boss {tier_id})",
            "context_length": 32768,
            "capabilities": {"tool_calling": True, "streaming": True},
            "status": "operational",
        },
    ]
    if coder_id != boss_id:
        items.append(
            {
                "id": coder_id,
                "object": "model",
                "created": now,
                "owned_by": "ollama",
                "name": f"{coder_id} (Coder {tier_id})",
                "status": "operational",
            }
        )
    for ch in chains:
        items.append(
            {
                "id": ch.id,
                "object": "model",
                "created": now,
                "owned_by": "nexus",
                "name": ch.name,
                "status": ch.status,
            }
        )
    for ag in ECOSYSTEM_AGENTS:
        items.append(
            {
                "id": ag["key"],
                "object": "model",
                "created": now,
                "owned_by": "nexus-ecosystem",
                "name": ag["name"],
                "pole": ag["pole"],
                "skills": ag["skills"],
                "status": "operational",
            }
        )
    return {"object": "list", "data": items}


@router.get("/v1/models/{model_id:path}", summary="Détails d'un modèle (format OpenAI)")
def openai_get_model(
    model_id: str,
    authorization: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None, alias="x-api-key"),
    api_key: Optional[str] = Header(default=None, alias="api-key"),
    db: Session = Depends(get_db),
):
    _authenticate_inbound_key(authorization, db, x_api_key=x_api_key, api_key=api_key)
    return {
        "id": model_id,
        "object": "model",
        "created": int(time.time()),
        "owned_by": "nexus",
        "context_length": 32768,
        "capabilities": {"tool_calling": True, "streaming": True},
    }


@router.post("/v1/completions", summary="Complétion de code / FIM OpenAI (Continue.dev / VS Code Tab Autocomplete)")
async def openai_text_completions(
    payload: TextCompletionRequest,
    authorization: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None, alias="x-api-key"),
    api_key: Optional[str] = Header(default=None, alias="api-key"),
    db: Session = Depends(get_db),
):
    _authenticate_inbound_key(authorization, db, x_api_key=x_api_key, api_key=api_key)
    prompt_str = "\n".join(payload.prompt) if isinstance(payload.prompt, list) else str(payload.prompt or "")
    res_eval = evaluate_resources(db, read_nvidia_gpus(), read_system_ram(), [], [])
    tier_id = res_eval["hardware_tier"]["id"]
    coder_ag = get_ecosystem_agent("agent-coder")
    default_coder = (
        resolve_agent_for_tier(coder_ag, tier_id)["recommended_model"]
        if coder_ag
        else (get_configured_orchestrator() or "qwen2.5-coder:7b")
    )
    req_m = (payload.model or "").strip()
    used_model = req_m if (req_m and ":" in req_m) else default_coder

    async with httpx.AsyncClient(timeout=60.0, verify=False, trust_env=False) as client:
        avail = await get_installed_models_cached(client)
        if avail and used_model not in avail and not any(a.startswith(f"{used_model}:") for a in avail):
            boss = get_configured_orchestrator()
            used_model = boss if (boss and boss in avail) else avail[0]

        gen_req: Dict[str, Any] = {
            "model": used_model,
            "prompt": prompt_str,
            "stream": False,
            "options": {
                "temperature": payload.temperature if payload.temperature is not None else 0.0,
                "num_predict": min(int(payload.max_tokens or 128), 512),
            },
        }
        if payload.suffix:
            # FIM natif Ollama (<|fim_prefix|> / <|fim_suffix|> / <|fim_middle|>)
            gen_req["suffix"] = payload.suffix
        else:
            # Continuation brute de code (évite le template chat instruct qui répond en prose)
            gen_req["raw"] = True
        if payload.stop:
            gen_req["options"]["stop"] = [payload.stop] if isinstance(payload.stop, str) else list(payload.stop)

        boss_ref = (get_configured_orchestrator() or "").strip()
        async with vram_coordinator.acquire(used_model, boss_ref):
            r = await client.post("http://127.0.0.1:11434/api/generate", json=gen_req)
        if r.status_code != 200:
            raise HTTPException(status_code=502, detail=f"Ollama completion HTTP {r.status_code}")
        data = r.json()

    text = str(data.get("response") or "")
    tok_in = int(data.get("prompt_eval_count") or max(1, len(prompt_str) // 4))
    tok_out = int(data.get("eval_count") or max(1, len(text) // 4))
    cid = f"cmpl-{uuid.uuid4().hex[:16]}"
    created = int(time.time())

    if payload.stream:
        async def _cmpl_sse():
            chunk = {
                "id": cid,
                "object": "text_completion",
                "created": created,
                "model": used_model,
                "choices": [{"index": 0, "text": text, "logprobs": None, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(
            _cmpl_sse(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return {
        "id": cid,
        "object": "text_completion",
        "created": created,
        "model": used_model,
        "choices": [{"index": 0, "text": text, "logprobs": None, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": tok_in, "completion_tokens": tok_out, "total_tokens": tok_in + tok_out},
    }


@router.post("/v1/embeddings", summary="Embeddings normés OpenAI (/v1/embeddings)")
async def openai_embeddings(
    payload: EmbeddingRequest,
    authorization: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None, alias="x-api-key"),
    api_key: Optional[str] = Header(default=None, alias="api-key"),
    db: Session = Depends(get_db),
):
    _authenticate_inbound_key(authorization, db, x_api_key=x_api_key, api_key=api_key)
    mdl = payload.model or "nomic-embed-text:latest"
    async with httpx.AsyncClient(timeout=45.0, verify=False, trust_env=False) as client:
        r = await client.post(
            "http://127.0.0.1:11434/v1/embeddings",
            json={"model": mdl, "input": payload.input},
        )
        if r.status_code == 404 and mdl != "nomic-embed-text:latest":
            r = await client.post(
                "http://127.0.0.1:11434/v1/embeddings",
                json={"model": "nomic-embed-text:latest", "input": payload.input},
            )
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Erreur embeddings Ollama (HTTP {r.status_code}).")
    return r.json()


_SMALL_TALK_RE = re.compile(
    r"^(salut|bonjour|bonsoir|hello|hi|hey|coucou|yo|merci|merci beaucoup|ok|d'accord|super|parfait|ça va|ca va|au revoir|bye)[\s!?.]*$",
    re.IGNORECASE,
)


def _sse_single_response(
    content: str,
    model_id: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
) -> StreamingResponse:
    """Émet une réponse OpenAI SSE (`text/event-stream`) 100 % compatible Open WebUI / VS Code / Cline."""
    cid = f"chatcmpl-{uuid.uuid4().hex[:16]}"
    created = int(time.time())

    async def _gen():
        # Découpe propre en morceaux pour un rendu fluide dans Open WebUI tout en gardant les guardrails intacts
        chunk_size = 48
        first = True
        text = content or ""
        if not text:
            ev = {
                "id": cid,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model_id,
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}],
            }
            yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        else:
            for i in range(0, len(text), chunk_size):
                piece = text[i:i + chunk_size]
                delta: Dict[str, Any] = {"content": piece}
                if first:
                    delta["role"] = "assistant"
                    first = False
                ev = {
                    "id": cid,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model_id,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                }
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        fin = {
            "id": cid,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model_id,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        }
        yield f"data: {json.dumps(fin, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _is_webui_meta_task(text: str) -> bool:
    """Détecte les tâches internes Open WebUI (titre de conversation, tags, suggestions de suivi)."""
    low = (text or "").strip().lower()
    return (
        low.startswith("### task:")
        or "generate a concise" in low
        or "suggest 3-5 relevant follow-up" in low
        or "broad tags categorizing the main themes" in low
    )


_WEBUI_BUILTIN_TOOL_NAMES = {
    "search_notes",
    "manage_note",
    "search_canvases",
    "manage_canvas",
    "search_artifacts",
    "manage_artifact",
    "search_memories",
    "list_memories",
    "list_memory_paths",
    "read_memory_path",
    "update_memory",
    "search_chats",
    "view_chat",
    "search_channels",
    "search_channel_messages",
    "search_knowledge_bases",
    "search_knowledge_files",
    "delegate_task",
    "get_current_timestamp",
    "list_chat_files",
    "grep_chat_files",
    "query_chat_files",
    "display_file",
}


def _is_webui_builtin_tools(tools: Optional[List[Dict[str, Any]]]) -> bool:
    """Détecte le pack d'outils natifs injecté automatiquement par Open WebUI v0.14+ sur chaque message.

    Ce pack (~30 outils / ~9 500 tokens) sature le contexte des modèles locaux et empêche le routage
    Boss sur les messages normaux (« salut », code, RAG, finance). Les vrais outils IDE/MCP
    (VS Code, Cline, Continue, n8n) restent 100 % routés en MODE 1.
    """
    if not tools or len(tools) < 4:
        return False
    names = {
        str((t.get("function") or {}).get("name") or "").strip()
        for t in tools
        if isinstance(t, dict)
    }
    return len(names & _WEBUI_BUILTIN_TOOL_NAMES) >= 3


def _is_small_talk(text: str) -> bool:
    clean = text.strip()
    return len(clean) <= 40 and bool(_SMALL_TALK_RE.match(clean))


def _record_inbound_telemetry(
    db: Session,
    tenant_id: str,
    node_id: str,
    event_type: str,
    latency_ms: int,
    tokens_in: int,
    tokens_out: int,
    tokens_per_sec: float,
    chain_id: Optional[str] = None,
    status_code: int = 200,
) -> None:
    """Enregistre un événement de télémétrie /v1 sans jamais pouvoir faire échouer la requête."""
    try:
        cid = chain_id
        if not cid:
            row = db.query(AgentChain.id).filter(AgentChain.tenant_id == tenant_id).first()
            cid = row[0] if row else None
        if not cid:
            return
        db.add(
            TelemetryEvent(
                tenant_id=tenant_id,
                chain_id=cid,
                node_id=node_id,
                event_type=event_type,
                latency_ms=max(0, int(latency_ms)),
                ttft_ms=max(0, int(latency_ms)),
                tokens_in=max(0, int(tokens_in)),
                tokens_out=max(0, int(tokens_out)),
                tokens_per_sec=round(max(0.0, float(tokens_per_sec)), 1),
                status_code=status_code,
            )
        )
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass


async def _fast_chat_reply(prompt: str) -> tuple[str, str, int]:
    """Fast-Path conversationnel (< 2 s) sur l'Orchestrateur (Boss) déjà chaud en VRAM."""
    model = get_configured_orchestrator() or "lfm3:1.7b"
    try:
        async with httpx.AsyncClient(timeout=20.0, verify=False, trust_env=False) as client:
            resp = await client.post(
                "http://127.0.0.1:11434/api/chat",
                json={
                    "model": model,
                    "stream": False,
                    "think": False,
                    "messages": [
                        {
                            "role": "system",
                            "content": "Tu es l'assistant Nexus. Réponds en français de façon naturelle, polie et très concise (1 à 2 phrases maximum).",
                        },
                        {"role": "user", "content": prompt},
                    ],
                    "options": {"temperature": 0.2, "num_predict": 96},
                },
            )
            if resp.status_code == 200:
                data = resp.json()
                msg = data.get("message") or {}
                content = (msg.get("content") or msg.get("thinking") or "").strip()
                tok = int(data.get("eval_count") or 24)
                if content:
                    return content, model, tok
    except Exception:
        pass
    return "Bonjour ! Comment puis-je vous aider aujourd'hui ?", model, 12


def _sse_chunk(
    cid: str,
    created: int,
    model_id: str,
    *,
    content: Optional[str] = None,
    reasoning: Optional[str] = None,
    role: Optional[str] = None,
    finish_reason: Optional[str] = None,
    usage: Optional[Dict[str, int]] = None,
) -> str:
    """Formate un événement SSE OpenAI compatible Open WebUI (`delta.reasoning_content` + `delta.content`)."""
    delta: Dict[str, Any] = {}
    if role:
        delta["role"] = role
    if reasoning:
        delta["reasoning_content"] = reasoning
    if content:
        delta["content"] = content
    obj: Dict[str, Any] = {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model_id,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    if usage is not None:
        obj["usage"] = usage
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


def _live_orchestrated_sse_response(
    *,
    tenant_id: str,
    key_label: str,
    prompt: str,
    normalized_msgs: List[Dict[str, str]],
    req_model_raw: str,
    active_tier_id: str,
    eff_max_tokens: int,
    payload_temperature: Optional[float],
    payload_model_override: Optional[str],
    payload_chain_id: Optional[str],
    payload_expect_json: bool,
    t0: float,
) -> StreamingResponse:
    """Streaming SSE temps réel avec suivi live de l'Orchestrateur dans `delta.reasoning_content`.

    Dès t = 0 ms, l'utilisateur dans Open WebUI voit en direct ce que fait Nexus :
    analyse Boss, recherche RAG, mode parallèle vs relais VRAM, chargement GPU (heartbeat 3,5 s),
    puis génération mot-à-mot en direct sans jamais bloquer sur un écran vide.
    """
    cid = f"chatcmpl-{uuid.uuid4().hex[:16]}"
    created = int(time.time())
    req_model_low = req_model_raw.lower()

    async def _gen():
        cur_model = req_model_raw or "nexus"
        first_role_sent = False

        def emit_status(msg: str, model_label: Optional[str] = None) -> str:
            nonlocal first_role_sent
            r_val = "assistant" if not first_role_sent else None
            first_role_sent = True
            return _sse_chunk(cid, created, model_label or cur_model, reasoning=msg, role=r_val)

        def emit_content(txt: str, model_label: Optional[str] = None) -> str:
            nonlocal first_role_sent
            r_val = "assistant" if not first_role_sent else None
            first_role_sent = True
            return _sse_chunk(cid, created, model_label or cur_model, content=txt, role=r_val)

        live_tid = start_live_trace(
            tenant_id=tenant_id,
            actor_email=f"api:{key_label}",
            source="inbound_api",
            prompt_text=prompt,
            chain_name="Orchestrateur Nexus (en cours…)",
            route_type="boss_direct",
            tier_id=active_tier_id,
            initial_steps=[
                make_trace_step(
                    index=0,
                    node_id="boss-router",
                    label="Boss Orchestrateur",
                    role="boss",
                    model=(get_configured_orchestrator() or req_model_raw or "nexus"),
                    status="running",
                    input_message=prompt,
                    output_message="Analyse et routage de la demande en cours...",
                    handoff_label="Routage...",
                )
            ],
        )
        live_finished = False
        try:
            # 1. Accusé immédiat à t = 0 ms + synchronisation mémoire utilisateur sur tout l'historique
            yield emit_status("🧭 **Orchestrateur Nexus** — Analyse de votre demande...\n")
            effective_prompt = _resolve_effective_query(prompt, normalized_msgs)
            mem_updates = sync_memory_from_messages(tenant_id, normalized_msgs)
            mem_block, mem_count = format_memory_prompt_block(tenant_id)
            client_sys_ctx = _extract_client_system_context(normalized_msgs)
            if mem_updates:
                yield emit_status(f"🧠 **Mémoire mise à jour** — {', '.join(mem_updates)}\n")
            elif mem_count > 0:
                yield emit_status(f"🧠 **Mémoire active** — {mem_count} information(s) utilisateur chargée(s)\n")

            # Lecture légère des chaînes disponibles du tenant
            with SessionLocal() as sdb:
                chains_meta = [
                    {"id": c.id, "name": c.name, "category": c.category, "description": c.description, "status": c.status, "nodes": c.nodes}
                    for c in sdb.query(AgentChain).filter(AgentChain.tenant_id == tenant_id).all()
                ]
                has_any_chains = bool(chains_meta)

            # 2. Routage Boss (si model est "nexus" / "auto" / "boss" / vide)
            boss_decision: Optional[Dict[str, Any]] = None
            if req_model_low in ("", "nexus", "nexus-auto", "auto", "boss"):
                rt_t0 = time.perf_counter()
                rt_task = asyncio.create_task(
                    route_request_via_boss(
                        prompt=effective_prompt,
                        tier_id=active_tier_id,
                        has_tools=False,
                        tool_names=[],
                        has_chains=has_any_chains,
                    )
                )
                try:
                    while not rt_task.done():
                        done_s, _ = await asyncio.wait({rt_task}, timeout=3.5)
                        if not done_s:
                            yield emit_status(f"⏳ **Orchestrateur** — Routage en attente de la VRAM GPU ({int(time.perf_counter() - rt_t0)} s)...\n")
                    boss_decision = rt_task.result()
                except BaseException:
                    rt_task.cancel()
                    raise

            # 3. Résolution de la cible : agent écosystème vs chaîne vs Boss direct
            boss_routed_key = (
                boss_decision["target"]
                if (boss_decision and boss_decision.get("target") not in ("chain", "direct"))
                else ""
            )
            eco_agent = (
                get_ecosystem_agent(boss_routed_key)
                if boss_routed_key
                else (get_ecosystem_agent(req_model_raw) if req_model_raw else None)
            )

            # --- BRANCHE A : AGENT SPÉCIALISÉ ÉCOSYSTÈME ---
            if eco_agent is not None:
                resolved_ag = resolve_agent_for_tier(eco_agent, active_tier_id)
                used_model = (payload_model_override or resolved_ag["recommended_model"]).strip()
                boss_now = (
                    (boss_decision.get("boss_model") if boss_decision else None)
                    or (get_configured_orchestrator() or "").strip()
                )

                async with httpx.AsyncClient(timeout=420.0, verify=False, trust_env=False) as client:
                    avail = await get_installed_models_cached(client)
                    if avail and used_model not in avail and not any(a.startswith(f"{used_model}:") for a in avail):
                        used_model = boss_now if (boss_now and boss_now in avail) else avail[0]

                    model_label_out = (
                        f"boss:{boss_decision['boss_model']}->{eco_agent['key']}@{used_model}"
                        if boss_decision
                        else f"{eco_agent['key']}@{used_model}"
                    )
                    cur_model = model_label_out

                    if boss_decision:
                        yield emit_status(
                            f"🎯 **Décision Boss** (`{boss_decision['boss_model']}` · {boss_decision['routing_ms']} ms) "
                            f"→ **{resolved_ag['name']}** (`{used_model}`)\n",
                            model_label_out,
                        )
                        update_live_trace(
                            live_tid,
                            chain_id=eco_agent["key"],
                            chain_name=f"Boss → {resolved_ag['name']}",
                            route_type="boss_to_agent",
                            upsert_step=make_trace_step(
                                index=0,
                                node_id="boss-router",
                                label="Boss Orchestrateur",
                                role="boss",
                                model=str(boss_decision.get("boss_model") or ""),
                                latency_ms=int(boss_decision.get("routing_ms") or 0),
                                status="ok",
                                input_message=prompt,
                                output_message=f"Délégation vers {resolved_ag['name']} ({used_model})\nMotif : {boss_decision.get('reason') or 'routage sémantique'}",
                                handoff_label=f"→ {resolved_ag['name']}",
                            ),
                        )
                    else:
                        yield emit_status(f"🎯 **Agent sélectionné** — **{resolved_ag['name']}** (`{used_model}`)\n", model_label_out)
                        update_live_trace(
                            live_tid,
                            chain_id=eco_agent["key"],
                            chain_name=resolved_ag["name"],
                            route_type="agent_direct",
                            steps=[],
                        )

                    # Recherche Web temps réel si l'agent est `agent-web-search`
                    web_ctx = ""
                    web_ms = 0
                    web_summary = ""
                    if eco_agent["key"] == "agent-web-search":
                        yield emit_status("🌐 **Recherche Web temps réel** — Interrogation des sources en direct...\n", model_label_out)
                        update_live_trace(
                            live_tid,
                            upsert_step=make_trace_step(
                                index=1,
                                node_id="web-search",
                                label="Recherche Web temps réel",
                                role="web_search",
                                model="web-live",
                                status="running",
                                input_message=effective_prompt,
                                output_message="Interrogation des sources web en cours...",
                                handoff_label="Web en cours",
                            ),
                        )
                        web_t0 = time.perf_counter()
                        try:
                            mem_city = get_remembered_city(tenant_id) or "Paris"
                            web_res = await fetch_live_web_context(effective_prompt, default_city=mem_city)
                            web_ctx = web_res.get("context_text") or ""
                            web_summary = str(web_res.get("summary_label") or "Sources web récupérées")
                            yield emit_status(f"   ✓ {web_summary}\n", model_label_out)
                        except Exception:
                            yield emit_status("   • Recherche web indisponible (repli hors-ligne)\n", model_label_out)
                        web_ms = int((time.perf_counter() - web_t0) * 1000)
                        update_live_trace(
                            live_tid,
                            upsert_step=make_trace_step(
                                index=1,
                                node_id="web-search",
                                label="Recherche Web temps réel",
                                role="web_search",
                                model="web-live",
                                latency_ms=web_ms,
                                status="ok",
                                input_message=effective_prompt,
                                output_message=web_ctx or "Aucune donnée web récupérée.",
                                handoff_label=web_summary or "Contexte web transmis",
                            ),
                        )

                    # RAG documentaire réel si activé
                    rag_ctx = ""
                    rag_ms = 0
                    rag_hits_count = 0
                    rag_model_used = "bge-m3"
                    if resolved_ag["use_rag"] and "source :" not in prompt.lower() and "sources officielles" not in prompt.lower():
                        yield emit_status("📚 **Salle d'archives (`bge-m3`)** — Recherche dans les documents internes...\n", model_label_out)
                        update_live_trace(
                            live_tid,
                            upsert_step=make_trace_step(
                                index=2,
                                node_id="rag-search",
                                label="Salle d'archives (RAG)",
                                role="rag",
                                model="bge-m3",
                                status="running",
                                input_message=prompt,
                                output_message="Recherche vectorielle en cours...",
                                handoff_label="RAG en cours",
                            ),
                        )
                        rag_t0 = time.perf_counter()
                        try:
                            with SessionLocal() as sdb:
                                tenant_obj = sdb.query(Tenant).filter(Tenant.id == tenant_id).first()
                                if tenant_obj:
                                    rag_res = await search_tenant_documents(tenant_obj, prompt, top_k=4)
                                    rag_model_used = str(rag_res.get("model") or "bge-m3")
                                    hits = [h for h in (rag_res.get("hits") or []) if h.get("score", 0) >= 0.42]
                                    rag_hits_count = len(hits)
                                    if hits:
                                        rag_ctx = "\n\n".join(f"[Source : {h['source']}]\n{h['text']}" for h in hits)
                                        yield emit_status(f"   ✓ {len(hits)} extrait(s) pertinent(s) trouvé(s)\n", model_label_out)
                                    else:
                                        yield emit_status("   • Aucun document spécifique trouvé — réponse prudente sans invention\n", model_label_out)
                        except Exception:
                            pass
                        rag_ms = int((time.perf_counter() - rag_t0) * 1000)
                        update_live_trace(
                            live_tid,
                            upsert_step=make_trace_step(
                                index=2,
                                node_id="rag-search",
                                label="Salle d'archives (RAG)",
                                role="rag",
                                model=rag_model_used,
                                latency_ms=rag_ms,
                                status="ok",
                                input_message=prompt,
                                output_message=rag_ctx or "Aucun extrait pertinent trouvé.",
                                handoff_label=f"{rag_hits_count} extrait(s) RAG",
                            ),
                        )

                    sys_p = resolved_ag["system_prompt"] + mem_block + client_sys_ctx
                    if web_ctx:
                        sys_p += f"\n\nDonnées temps réel récupérées sur le web :\n{web_ctx}"
                    if rag_ctx:
                        sys_p += f"\n\nExtraits sources internes :\n{rag_ctx}"
                    elif eco_agent["key"] == "agent-rag-support" and "source" not in prompt.lower() and "extrait" not in prompt.lower():
                        sys_p = (
                            "Tu es un conseiller support client rigoureux et professionnel. "
                            "Aucun document interne spécifique n'est joint à ce ticket : "
                            "rédige une réponse support claire, polie et concise qui reprend explicitement le sujet du client "
                            "(ex. diagnostic matériel/logiciel, vérifications alimentation/connexions/logs) "
                            "sans jamais inventer de référence de manuel, d'IP, de prix ou de délai."
                        ) + mem_block + client_sys_ctx

                    dispatched_prompt_sse = await correct_prompt_for_dispatch(
                        prompt,
                        boss_decision=boss_decision,
                        boss_model=boss_now,
                    )
                    if dispatched_prompt_sse != prompt:
                        yield emit_status(f"✍️ **Prompt corrigé** — « {dispatched_prompt_sse[:160]} »\n", model_label_out)

                    ollama_msgs = [{"role": "system", "content": sys_p}] + [
                        {"role": m["role"], "content": m["content"]}
                        for m in normalized_msgs
                        if m["role"] in ("user", "assistant") and m["content"]
                    ]
                    ollama_msgs = _replace_last_user_message_text(ollama_msgs, dispatched_prompt_sse)

                    # Garde-fou VRAM+contexte : si le modèle lourd déborde la VRAM GPU avec ce contexte, relais 100 % GPU Boss
                    eff_ctx_a = _compute_ollama_num_ctx(ollama_msgs, model=used_model)
                    if (
                        not payload_model_override
                        and used_model != boss_now
                        and boss_now
                        and (not avail or boss_now in avail)
                        and not model_fits_vram_with_context(used_model, eff_ctx_a)
                        and model_fits_vram_with_context(boss_now, eff_ctx_a)
                    ):
                        yield emit_status(
                            f"⚡ **Protection VRAM GPU** — Contexte {eff_ctx_a} tok > VRAM pour `{used_model}` → relais rapide 100 % GPU (`{boss_now}`)\n",
                            model_label_out,
                        )
                        used_model = boss_now
                        eff_ctx_a = _compute_ollama_num_ctx(ollama_msgs, model=used_model)

                    # Information claire sur la stratégie GPU (parallèle vs relais exclusif)
                    is_heavy = needs_exclusive_vram_relay(boss_now, used_model)
                    if is_heavy:
                        yield emit_status(
                            f"🔄 **Relais VRAM GPU** — Libération du Boss et chargement de `{used_model}` à 100 % GPU...\n",
                            model_label_out,
                        )
                    elif used_model != boss_now:
                        yield emit_status(
                            f"⚡ **Mode parallèle GPU** — `{used_model}` cohabite avec le Boss en VRAM\n",
                            model_label_out,
                        )

                    need_json = bool(resolved_ag["expect_json"] or payload_expect_json)
                    use_deep_think = eco_agent["key"] == "agent-reasoner" and "deepseek-r1" in used_model.lower()
                    chat_req: Dict[str, Any] = {
                        "model": used_model,
                        "stream": not need_json,
                        "think": use_deep_think,
                        "messages": ollama_msgs,
                        "options": {
                            "temperature": resolved_ag["temperature"],
                            "num_predict": max(eff_max_tokens, 2048) if use_deep_think else eff_max_tokens,
                            "num_ctx": eff_ctx_a,
                        },
                    }
                    if need_json:
                        chat_req["format"] = "json"

                    tok_in = 0
                    tok_out = 0
                    eval_ns = 0
                    full_content = ""

                    # Acquisition du bail VRAM avec heartbeat live si une autre requête lourde occupe le GPU
                    agent_live_in = prompt
                    if web_ctx:
                        agent_live_in += f"\n\n[Contexte Web transmis]\n{web_ctx[:1500]}"
                    if rag_ctx:
                        agent_live_in += f"\n\n[Extraits RAG transmis]\n{rag_ctx[:1500]}"
                    update_live_trace(
                        live_tid,
                        upsert_step=make_trace_step(
                            index=3,
                            node_id=eco_agent["key"],
                            label=resolved_ag["name"],
                            role="agent",
                            model=used_model,
                            status="running",
                            input_message=agent_live_in,
                            output_message=f"Génération en direct par {used_model}...",
                            handoff_label="Génération...",
                        ),
                    )
                    lease_ctx = vram_coordinator.acquire(used_model, boss_now)
                    lease_t0 = time.perf_counter()
                    enter_task = asyncio.create_task(lease_ctx.__aenter__())
                    try:
                        while not enter_task.done():
                            done_s, _ = await asyncio.wait({enter_task}, timeout=3.5)
                            if not done_s:
                                yield emit_status(
                                    f"⏳ **File GPU** — Préparation VRAM pour `{used_model}` ({int(time.perf_counter() - lease_t0)} s)...\n",
                                    model_label_out,
                                )
                        await enter_task
                    except BaseException:
                        enter_task.cancel()
                        raise

                    try:
                        if need_json:
                            # Agents JSON stricts (Finance/ERP) : génération + garde-fous déterministes TVA/SKU avec heartbeat
                            gen_t0 = time.perf_counter()
                            yield emit_status(f"⚙️ **{resolved_ag['name']}** — Extraction & vérification JSON en cours...\n", model_label_out)
                            post_task = asyncio.create_task(client.post("http://127.0.0.1:11434/api/chat", json=chat_req))
                            try:
                                while not post_task.done():
                                    done_s, _ = await asyncio.wait({post_task}, timeout=3.5)
                                    if not done_s:
                                        yield emit_status(
                                            f"⏳ **GPU** — Inférence `{used_model}` en cours ({int(time.perf_counter() - gen_t0)} s)...\n",
                                            model_label_out,
                                        )
                                r = post_task.result()
                            except BaseException:
                                post_task.cancel()
                                raise
                            if r.status_code != 200:
                                yield emit_content(f"Erreur moteur local (Ollama HTTP {r.status_code}).", model_label_out)
                            else:
                                data = r.json()
                                msg_obj = data.get("message") or {}
                                raw_txt = strip_think_tags(msg_obj.get("content") or msg_obj.get("thinking") or "")
                                full_content = apply_skill_guardrails(raw_txt, resolved_ag["skills"], user_input=prompt, label=resolved_ag["name"])
                                tok_in = int(data.get("prompt_eval_count") or 0)
                                tok_out = int(data.get("eval_count") or max(1, len(full_content) // 4))
                                eval_ns = int(data.get("eval_duration") or 0)
                                yield emit_status("✅ **Validation terminée** — Envoi de la réponse structurée.\n", model_label_out)
                                yield emit_content(full_content, model_label_out)
                        else:
                            # Streaming LIVE token-par-token depuis Ollama !
                            gen_t0 = time.perf_counter()
                            stream_ctx = client.stream("POST", "http://127.0.0.1:11434/api/chat", json=chat_req)
                            s_enter = asyncio.create_task(stream_ctx.__aenter__())
                            try:
                                while not s_enter.done():
                                    done_s, _ = await asyncio.wait({s_enter}, timeout=3.5)
                                    if not done_s:
                                        yield emit_status(
                                            f"⏳ **GPU** — Chargement de `{used_model}` en VRAM ({int(time.perf_counter() - gen_t0)} s)...\n",
                                            model_label_out,
                                        )
                                resp = s_enter.result()
                            except BaseException:
                                s_enter.cancel()
                                raise

                            try:
                                if resp.status_code != 200:
                                    yield emit_content(f"Erreur moteur local (Ollama HTTP {resp.status_code}).", model_label_out)
                                else:
                                    line_iter = resp.aiter_lines().__aiter__()
                                    got_first_token = False
                                    in_think_tag = False
                                    buf_chunks: List[str] = []
                                    while True:
                                        nxt = asyncio.create_task(line_iter.__anext__())
                                        try:
                                            while not nxt.done():
                                                done_s, _ = await asyncio.wait({nxt}, timeout=3.5)
                                                if not done_s and not got_first_token:
                                                    yield emit_status(
                                                        f"⏳ **GPU** — Chargement / pré-calcul `{used_model}` ({int(time.perf_counter() - gen_t0)} s)...\n",
                                                        model_label_out,
                                                    )
                                            line = nxt.result()
                                        except StopAsyncIteration:
                                            break
                                        except BaseException:
                                            nxt.cancel()
                                            raise

                                        if not line:
                                            continue
                                        try:
                                            ev = json.loads(line)
                                        except Exception:
                                            continue
                                        msg_ev = ev.get("message") or {}
                                        tok_txt = msg_ev.get("content") or ""
                                        think_txt = msg_ev.get("thinking") or ""
                                        if think_txt:
                                            yield emit_status(think_txt, model_label_out)
                                        if tok_txt:
                                            if not got_first_token:
                                                got_first_token = True
                                                yield emit_status(
                                                    f"✍️ **{resolved_ag['name']}** (`{used_model}`) — Rédaction en direct...\n",
                                                    model_label_out,
                                                )
                                            # Route d'éventuelles balises <think>...</think> (ex. deepseek-r1) vers reasoning_content
                                            seg = tok_txt
                                            if "<think>" in seg:
                                                in_think_tag = True
                                                seg = seg.replace("<think>", "")
                                            if "</think>" in seg:
                                                before_end, after_end = seg.split("</think>", 1)
                                                if before_end:
                                                    yield emit_status(before_end, model_label_out)
                                                in_think_tag = False
                                                seg = after_end
                                            if seg:
                                                if in_think_tag:
                                                    yield emit_status(seg, model_label_out)
                                                else:
                                                    buf_chunks.append(seg)
                                                    yield emit_content(seg, model_label_out)
                                        if ev.get("done"):
                                            tok_in = int(ev.get("prompt_eval_count") or 0)
                                            tok_out = int(ev.get("eval_count") or max(1, sum(len(c) for c in buf_chunks) // 4))
                                            eval_ns = int(ev.get("eval_duration") or 0)
                                            break
                                    full_content = "".join(buf_chunks)
                            finally:
                                await stream_ctx.__aexit__(None, None, None)
                    finally:
                        await lease_ctx.__aexit__(None, None, None)

                    latency_ms = int((time.perf_counter() - t0) * 1000)
                    agent_ms = max(0, int((time.perf_counter() - gen_t0) * 1000))
                    tps = round(tok_out / (eval_ns / 1e9), 1) if eval_ns > 0 else round(tok_out / max(0.05, latency_ms / 1000.0), 1)
                    trace_steps_a: List[Dict[str, Any]] = []
                    step_i = 0
                    if boss_decision:
                        trace_steps_a.append(
                            make_trace_step(
                                index=step_i,
                                node_id="boss-router",
                                label="Boss Orchestrateur",
                                role="boss",
                                model=str(boss_decision.get("boss_model") or ""),
                                latency_ms=int(boss_decision.get("routing_ms") or 0),
                                input_message=prompt,
                                output_message=f"Délégation vers {resolved_ag['name']} ({used_model})\nMotif : {boss_decision.get('reason') or 'routage sémantique'}",
                                handoff_label=f"→ {resolved_ag['name']}",
                            )
                        )
                        step_i += 1
                    if web_ctx:
                        trace_steps_a.append(
                            make_trace_step(
                                index=step_i,
                                node_id="web-search",
                                label="Recherche Web temps réel",
                                role="web_search",
                                model="web-live",
                                latency_ms=web_ms,
                                input_message=effective_prompt,
                                output_message=web_ctx,
                                handoff_label=web_summary or "Contexte web transmis",
                            )
                        )
                        step_i += 1
                    if rag_ctx:
                        trace_steps_a.append(
                            make_trace_step(
                                index=step_i,
                                node_id="rag-search",
                                label="Salle d'archives (RAG)",
                                role="rag",
                                model=rag_model_used,
                                latency_ms=rag_ms,
                                input_message=prompt,
                                output_message=rag_ctx,
                                handoff_label=f"{rag_hits_count} extrait(s) RAG",
                            )
                        )
                        step_i += 1
                    agent_in_preview = prompt
                    if web_ctx:
                        agent_in_preview += f"\n\n[Contexte Web transmis]\n{web_ctx[:1500]}"
                    if rag_ctx:
                        agent_in_preview += f"\n\n[Extraits RAG transmis]\n{rag_ctx[:1500]}"
                    trace_steps_a.append(
                        make_trace_step(
                            index=step_i,
                            node_id=eco_agent["key"],
                            label=resolved_ag["name"],
                            role="agent",
                            model=used_model,
                            latency_ms=agent_ms,
                            tokens_in=tok_in,
                            tokens_out=tok_out,
                            tokens_per_sec=tps,
                            input_message=agent_in_preview,
                            output_message=full_content,
                            handoff_label="Réponse finale",
                        )
                    )
                    with SessionLocal() as sdb:
                        _record_inbound_telemetry(
                            db=sdb,
                            tenant_id=tenant_id,
                            node_id=eco_agent["key"],
                            event_type="inbound_agent",
                            latency_ms=latency_ms,
                            tokens_in=tok_in,
                            tokens_out=tok_out,
                            tokens_per_sec=tps,
                        )
                        log_audit(
                            sdb,
                            f"api:{key_label}",
                            "INBOUND_AGENT_CALL",
                            "ecosystem_agent",
                            eco_agent["key"],
                            tenant_id,
                            status_code=200,
                            latency_ms=latency_ms,
                            detail=f"agent={eco_agent['key']}, model={used_model}, tier={active_tier_id}, stream=live",
                        )
                        finish_live_trace(
                            sdb,
                            live_tid,
                            final_output=full_content,
                            steps=trace_steps_a,
                            chain_id=eco_agent["key"],
                            chain_name=f"Boss → {resolved_ag['name']}" if boss_decision else resolved_ag["name"],
                            route_type="boss_to_agent" if boss_decision else "agent_direct",
                            status="completed",
                            total_latency_ms=latency_ms,
                            total_tokens=tok_in + tok_out,
                        )
                        live_finished = True

                    yield _sse_chunk(
                        cid,
                        created,
                        model_label_out,
                        finish_reason="stop",
                        usage={"prompt_tokens": tok_in, "completion_tokens": tok_out, "total_tokens": tok_in + tok_out},
                    )
                    yield "data: [DONE]\n\n"
                    return

            # --- BRANCHE B : CHAÎNE MULTI-AGENTS ---
            matched_chain_id: Optional[str] = None
            matched_chain_name = ""
            if payload_chain_id:
                for cm in chains_meta:
                    if cm["id"] == payload_chain_id:
                        matched_chain_id, matched_chain_name = cm["id"], cm["name"]
                        break
            elif boss_decision and boss_decision.get("target") == "chain" and chains_meta:
                with SessionLocal() as sdb:
                    ch_objs = sdb.query(AgentChain).filter(AgentChain.tenant_id == tenant_id).all()
                    best_ch = _select_best_chain_for_prompt(ch_objs, prompt)
                    if best_ch:
                        matched_chain_id, matched_chain_name = best_ch.id, best_ch.name
            elif req_model_raw:
                for cm in chains_meta:
                    if cm["id"].lower() == req_model_low or (cm["name"] or "").lower() == req_model_low:
                        matched_chain_id, matched_chain_name = cm["id"], cm["name"]
                        break

            if matched_chain_id is not None:
                chain_label = (
                    f"boss:{boss_decision['boss_model']}->{matched_chain_id}"
                    if boss_decision
                    else matched_chain_id
                )
                cur_model = chain_label
                yield emit_status(
                    f"🔗 **Chaîne multi-agents** « {matched_chain_name or matched_chain_id} » — Lancement des étapes...\n",
                    chain_label,
                )
                if boss_decision:
                    update_live_trace(
                        live_tid,
                        chain_id=matched_chain_id,
                        chain_name=matched_chain_name or matched_chain_id,
                        route_type="multi_agent_chain",
                        upsert_step=make_trace_step(
                            index=0,
                            node_id="boss-router",
                            label="Boss Orchestrateur",
                            role="boss",
                            model=str(boss_decision.get("boss_model") or ""),
                            latency_ms=int(boss_decision.get("routing_ms") or 0),
                            status="ok",
                            input_message=prompt,
                            output_message=f"Route choisie : {matched_chain_name or matched_chain_id}\nMotif : {boss_decision.get('reason') or 'chaîne multi-agents'}",
                            handoff_label=f"→ {matched_chain_name or matched_chain_id}",
                        ),
                    )
                else:
                    update_live_trace(
                        live_tid,
                        chain_id=matched_chain_id,
                        chain_name=matched_chain_name or matched_chain_id,
                        route_type="multi_agent_chain",
                        steps=[],
                    )
                boss_ref = (boss_decision.get("boss_model") if boss_decision else None) or (get_configured_orchestrator() or "").strip()
                dispatched_sse_prompt = await correct_prompt_for_dispatch(
                    prompt,
                    boss_decision=boss_decision,
                    boss_model=boss_ref,
                )

                async def _run_chain_bg() -> Dict[str, Any]:
                    with SessionLocal() as sdb:
                        ch_obj = sdb.query(AgentChain).filter(AgentChain.id == matched_chain_id).first()
                        if not ch_obj:
                            return {"final_output": "Chaîne introuvable.", "total_tokens": 0}
                        async with vram_coordinator.acquire(ch_obj.id, boss_ref, force_exclusive=True):
                            return await execute_chain_real(
                                db=sdb,
                                chain=ch_obj,
                                user_input=dispatched_sse_prompt,
                                max_tokens=eff_max_tokens,
                                live_trace_id=live_tid,
                            )

                ch_t0 = time.perf_counter()
                ch_task = asyncio.create_task(_run_chain_bg())
                try:
                    while not ch_task.done():
                        done_s, _ = await asyncio.wait({ch_task}, timeout=4.0)
                        if not done_s:
                            yield emit_status(
                                f"⏳ **Chaîne multi-agents** — Exécution en cours ({int(time.perf_counter() - ch_t0)} s)...\n",
                                chain_label,
                            )
                    res_ch = ch_task.result()
                except BaseException:
                    ch_task.cancel()
                    raise

                raw_out_txt = res_ch.get("final_output") or ""
                out_txt = await translate_output_from_english_via_boss(
                    raw_out_txt,
                    prompt,
                    boss_model=boss_ref,
                )
                tot_tok = int(res_ch.get("total_tokens") or 0)
                ch_latency_ms = int((time.perf_counter() - t0) * 1000)
                with SessionLocal() as sdb:
                    ch_steps = build_steps_from_chain_result(
                        user_input=prompt,
                        chain_result=res_ch,
                        boss_decision=boss_decision,
                        chain_name=matched_chain_name or matched_chain_id,
                    )
                    finish_live_trace(
                        sdb,
                        live_tid,
                        final_output=out_txt,
                        steps=ch_steps,
                        chain_id=matched_chain_id,
                        chain_name=matched_chain_name or matched_chain_id,
                        route_type="multi_agent_chain",
                        status=str(res_ch.get("run_status") or "completed"),
                        total_latency_ms=ch_latency_ms,
                        total_tokens=tot_tok,
                    )
                    live_finished = True
                yield emit_status(f"✅ **Chaîne terminée** ({tot_tok} tokens)\n", chain_label)
                yield emit_content(out_txt, chain_label)
                yield _sse_chunk(
                    cid,
                    created,
                    chain_label,
                    finish_reason="stop",
                    usage={"prompt_tokens": max(1, tot_tok // 3), "completion_tokens": max(1, tot_tok - tot_tok // 3), "total_tokens": tot_tok},
                )
                yield "data: [DONE]\n\n"
                return

            if matched_chain_id is None and boss_decision and boss_decision.get("target") == "chain":
                dyn_label = f"boss:{boss_decision['boss_model']}->dynamic-plan"
                cur_model = dyn_label
                yield emit_status(
                    f"🧭 **Tableau Autonome Nexus** — Planification des agents selon le matériel ({active_tier_id})...\n",
                    dyn_label,
                )
                dyn_plan = await build_dynamic_agent_plan(
                    prompt=prompt,
                    tier_id=active_tier_id,
                    boss_decision=boss_decision,
                )
                plan_steps_lbl = " → ".join(
                    f"{st['label']} (`{st['model']}`)" for st in (dyn_plan.get("steps") or [])
                )
                yield emit_status(
                    f"📋 **Plan autonome ({len(dyn_plan.get('steps') or [])} étapes)** : {plan_steps_lbl}\n",
                    dyn_label,
                )
                dyn_t0 = time.perf_counter()
                with SessionLocal() as sdb:
                    dyn_tenant = sdb.query(Tenant).filter(Tenant.id == tenant_id).first()
                    if dyn_tenant is not None:
                        sdb.expunge(dyn_tenant)
                dyn_task = asyncio.create_task(
                    execute_dynamic_plan(
                        plan=dyn_plan,
                        user_input=prompt,
                        tenant=dyn_tenant,
                        client_sys_ctx=client_sys_ctx,
                        max_tokens=eff_max_tokens,
                        live_trace_id=live_tid,
                    )
                )
                try:
                    while not dyn_task.done():
                        done_d, _ = await asyncio.wait({dyn_task}, timeout=4.0)
                        if not done_d:
                            yield emit_status(
                                f"⏳ **Plan autonome** — Relais inter-agents en cours ({int(time.perf_counter() - dyn_t0)} s)...\n",
                                dyn_label,
                            )
                    res_dyn = dyn_task.result()
                except BaseException:
                    dyn_task.cancel()
                    raise

                out_txt = res_dyn.get("final_output") or ""
                tot_tok = int(res_dyn.get("total_tokens") or 0)
                dyn_latency_ms = int((time.perf_counter() - t0) * 1000)
                with SessionLocal() as sdb:
                    finish_live_trace(
                        sdb,
                        live_tid,
                        final_output=out_txt,
                        steps=res_dyn.get("steps") or [],
                        chain_id="dynamic-plan",
                        chain_name=f"Autonome : {res_dyn.get('plan_title') or 'Plan'}",
                        route_type="dynamic_plan",
                        status=str(res_dyn.get("run_status") or "completed"),
                        total_latency_ms=dyn_latency_ms,
                        total_tokens=tot_tok,
                    )
                    live_finished = True
                yield emit_status(f"✅ **Plan autonome terminé** ({tot_tok} tokens)\n", dyn_label)
                yield emit_content(out_txt, dyn_label)
                yield _sse_chunk(
                    cid,
                    created,
                    dyn_label,
                    finish_reason="stop",
                    usage={"prompt_tokens": max(1, tot_tok // 3), "completion_tokens": max(1, tot_tok - tot_tok // 3), "total_tokens": tot_tok},
                )
                yield "data: [DONE]\n\n"
                return

            # --- BRANCHE C : RÉPONSE DIRECTE PAR LE BOSS (STREAMING LIVE) ---
            used_model = (
                req_model_raw
                if (req_model_raw and ":" in req_model_raw)
                else (
                    (boss_decision.get("boss_model") if boss_decision else None)
                    or get_configured_orchestrator()
                    or "qwen3.5:9b-q4_K_M"
                )
            )
            cur_model = used_model
            if boss_decision:
                yield emit_status(
                    f"🎯 **Décision Boss** (`{used_model}` · {boss_decision['routing_ms']} ms) — Réponse directe en cours...\n",
                    used_model,
                )
                update_live_trace(
                    live_tid,
                    chain_id="direct",
                    chain_name=f"Boss Direct ({used_model})",
                    route_type="boss_direct",
                    upsert_step=make_trace_step(
                        index=0,
                        node_id="boss-router",
                        label="Boss Orchestrateur",
                        role="boss",
                        model=str(boss_decision.get("boss_model") or used_model),
                        latency_ms=int(boss_decision.get("routing_ms") or 0),
                        status="ok",
                        input_message=prompt,
                        output_message=f"Traitement direct par le Boss ({used_model})\nMotif : {boss_decision.get('reason') or 'réponse directe'}",
                        handoff_label="Traitement direct",
                    ),
                )
            else:
                yield emit_status(f"⚡ **Modèle `{used_model}`** — Génération en direct...\n", used_model)
                update_live_trace(
                    live_tid,
                    chain_id="direct",
                    chain_name=f"Boss Direct ({used_model})",
                    route_type="boss_direct",
                    steps=[],
                )

            # RAG léger si pertinent
            rag_ctx = ""
            rag_ms_c = 0
            rag_hits_c = 0
            rag_model_c = "bge-m3"
            try:
                rag_t0_c = time.perf_counter()
                with SessionLocal() as sdb:
                    tenant_obj = sdb.query(Tenant).filter(Tenant.id == tenant_id).first()
                    if tenant_obj:
                        rag_res = await search_tenant_documents(tenant_obj, prompt, top_k=3)
                        rag_model_c = str(rag_res.get("model") or "bge-m3")
                        hits = [h for h in (rag_res.get("hits") or []) if h.get("score", 0) >= 0.45]
                        rag_hits_c = len(hits)
                        if hits:
                            rag_ctx = "\n\n".join(f"[{h['source']}]\n{h['text']}" for h in hits)
                            yield emit_status(f"📚 **Salle d'archives (`bge-m3`)** — {len(hits)} extrait(s) injecté(s)\n", used_model)
                rag_ms_c = int((time.perf_counter() - rag_t0_c) * 1000)
            except Exception:
                pass

            sys_prompt = (
                "Tu es Nexus, un assistant IA local précis, utile et concis qui répond en français.\n"
                "Règles :\n"
                "- Réponds directement à la question de l'utilisateur en tenant compte de tout l'historique de la conversation et de sa mémoire persistante ci-dessous.\n"
                "- Si des documents de la Salle d'archives sont fournis ci-dessous et répondent à la question, utilise-les exactement.\n"
                "- Si la question porte sur une entreprise ou un client absent des documents, dis simplement que tu n'as pas l'information.\n"
                "- Ne révèle jamais de clés API ni de secrets."
            ) + mem_block + client_sys_ctx
            if rag_ctx:
                sys_prompt += f"\n\nDocuments pertinents de la Salle d'archives :\n{rag_ctx}"

            ollama_messages = [{"role": "system", "content": sys_prompt}] + [
                {"role": m["role"], "content": m["content"]}
                for m in normalized_msgs
                if m["role"] in ("user", "assistant") and m["content"]
            ]
            boss_ref = (boss_decision.get("boss_model") if boss_decision else None) or (get_configured_orchestrator() or "").strip()

            direct_chunks: List[str] = []
            direct_tok_in = 0
            direct_tok_out = 0
            direct_eval_ns = 0
            direct_t0 = time.perf_counter()
            update_live_trace(
                live_tid,
                upsert_step=make_trace_step(
                    index=2,
                    node_id="boss-direct",
                    label="Réponse Directe Nexus",
                    role="agent",
                    model=used_model,
                    status="running",
                    input_message=f"{prompt}\n\n[Extraits RAG]\n{rag_ctx[:1500]}" if rag_ctx else prompt,
                    output_message=f"Génération en direct par {used_model}...",
                    handoff_label="Génération...",
                ),
            )
            async with vram_coordinator.acquire(used_model, boss_ref):
                async with httpx.AsyncClient(timeout=180.0, verify=False, trust_env=False) as client:
                    async with client.stream(
                        "POST",
                        "http://127.0.0.1:11434/api/chat",
                        json={
                            "model": used_model,
                            "messages": ollama_messages,
                            "stream": True,
                            "think": False,
                            "options": {
                                "temperature": payload_temperature if payload_temperature is not None else 0.2,
                                "num_predict": eff_max_tokens,
                                "num_ctx": _compute_ollama_num_ctx(ollama_messages, model=used_model),
                            },
                        },
                    ) as resp:
                        async for line in resp.aiter_lines():
                            if not line:
                                continue
                            try:
                                ev = json.loads(line)
                            except Exception:
                                continue
                            tok_txt = (ev.get("message") or {}).get("content") or ""
                            if tok_txt:
                                direct_chunks.append(tok_txt)
                                yield emit_content(tok_txt, used_model)
                            if ev.get("done"):
                                direct_tok_in = int(ev.get("prompt_eval_count") or 0)
                                direct_tok_out = int(ev.get("eval_count") or 0)
                                direct_eval_ns = int(ev.get("eval_duration") or 0)
                                break

            direct_full = "".join(direct_chunks)
            direct_gen_ms = int((time.perf_counter() - direct_t0) * 1000)
            direct_total_ms = int((time.perf_counter() - t0) * 1000)
            direct_tps = round(direct_tok_out / (direct_eval_ns / 1e9), 1) if direct_eval_ns > 0 else 0.0
            steps_c: List[Dict[str, Any]] = []
            si = 0
            # Toujours placer l'Orchestrateur en étape 0 (avant RAG et modèle) pour un graphe cohérent
            steps_c.append(
                make_trace_step(
                    index=si,
                    node_id="boss-router",
                    label="Boss Orchestrateur",
                    role="boss",
                    model=str((boss_decision.get("boss_model") if boss_decision else None) or used_model),
                    latency_ms=int(boss_decision.get("routing_ms") or 0) if boss_decision else 0,
                    input_message=prompt,
                    output_message=(
                        f"route: direct | model: {used_model} | reason: {boss_decision.get('reason') or 'direct'}"
                        if boss_decision
                        else f"route: direct | model: {used_model} | reason: explicit_model"
                    ),
                    handoff_label="→ Salle d'archives (RAG)" if rag_ctx else "Direct",
                )
            )
            si += 1
            if rag_ctx:
                steps_c.append(
                    make_trace_step(
                        index=si,
                        node_id="rag-search",
                        label="Salle d'archives (RAG)",
                        role="rag",
                        model=rag_model_c,
                        latency_ms=rag_ms_c,
                        input_message=prompt,
                        output_message=rag_ctx,
                        handoff_label=f"{rag_hits_c} extrait(s) RAG",
                    )
                )
                si += 1
            steps_c.append(
                make_trace_step(
                    index=si,
                    node_id="boss-direct",
                    label="Réponse Directe Nexus",
                    role="agent",
                    model=used_model,
                    latency_ms=direct_gen_ms,
                    tokens_in=direct_tok_in,
                    tokens_out=direct_tok_out,
                    tokens_per_sec=direct_tps,
                    input_message=f"{prompt}\n\n[Extraits RAG]\n{rag_ctx[:1500]}" if rag_ctx else prompt,
                    output_message=direct_full,
                    handoff_label="Réponse finale",
                )
            )
            with SessionLocal() as sdb:
                finish_live_trace(
                    sdb,
                    live_tid,
                    final_output=direct_full,
                    steps=steps_c,
                    chain_id="direct",
                    chain_name=f"Boss Direct ({used_model})",
                    route_type="boss_direct",
                    status="completed",
                    total_latency_ms=direct_total_ms,
                    total_tokens=direct_tok_in + direct_tok_out,
                )
                live_finished = True

            yield _sse_chunk(cid, created, used_model, finish_reason="stop")
            yield "data: [DONE]\n\n"
        except Exception as exc:
            with SessionLocal() as sdb:
                finish_live_trace(
                    sdb,
                    live_tid,
                    final_output=f"Erreur : {type(exc).__name__}",
                    status="failed",
                )
                live_finished = True
            yield emit_status(f"⚠️ Erreur orchestrateur : {type(exc).__name__}\n")
            yield emit_content(f"Une erreur est survenue lors du traitement ({type(exc).__name__}).")
            yield _sse_chunk(cid, created, cur_model, finish_reason="stop")
            yield "data: [DONE]\n\n"
        finally:
            if not live_finished:
                abort_live_trace(live_tid)

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class _SessionKeyContext:
    """Contexte léger compatible avec InboundApiKey pour le chat cockpit authentifié par session."""

    def __init__(self, tenant_id: str, label: str) -> None:
        self.tenant_id = tenant_id
        self.label = label


@router.post("/api/chat/completions", summary="Parler à l'Orchestrateur depuis le Cockpit (même moteur que /v1/chat/completions)")
async def cockpit_chat_completions(
    payload: ChatCompletionRequest,
    tenant_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    eff_tid = resolve_effective_tenant_id(user, tenant_id) or user.tenant_id
    if not eff_tid:
        first_t = db.query(Tenant).order_by(Tenant.created_at.asc()).first()
        eff_tid = first_t.id if first_t else "tenant-alpha"
    key_ctx = _SessionKeyContext(tenant_id=eff_tid, label=f"cockpit:{user.email}")
    return await _handle_chat_completions(payload, key_ctx, db)


@router.post("/v1/chat/completions", summary="Exécuter une chaîne Nexus via l'API OpenAI-compatible")
async def openai_chat_completions(
    payload: ChatCompletionRequest,
    authorization: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None, alias="x-api-key"),
    api_key: Optional[str] = Header(default=None, alias="api-key"),
    db: Session = Depends(get_db),
):
    key_obj = _authenticate_inbound_key(authorization, db, x_api_key=x_api_key, api_key=api_key)
    return await _handle_chat_completions(payload, key_obj, db)


async def _handle_chat_completions(
    payload: ChatCompletionRequest,
    key_obj: Any,
    db: Session,
) -> Any:
    t0 = time.perf_counter()

    # Extrait les messages complets (y compris `tool_calls` et `role: "tool"` pour VS Code / Cline / n8n)
    raw_messages = [m.model_dump(exclude_none=True) for m in payload.messages]
    sanitized_tools, sanitized_tool_names = sanitize_tools_for_ollama(payload.tools)
    normalized_msgs = [
        {
            "role": "system" if m.role == "developer" else m.role,
            "content": (
                sanitize_user_message_for_model(
                    _extract_text_content(m.content),
                    allowed_tool_names=sanitized_tool_names if sanitized_tools else set(),
                    strip_all_reminders=not bool(sanitized_tools),
                )
                if m.role == "user"
                else _extract_text_content(m.content)
            ),
        }
        for m in payload.messages
    ]
    user_msgs = [m["content"] for m in normalized_msgs if m["role"] == "user" and m["content"].strip()]
    raw_prompt = user_msgs[-1] if user_msgs else (normalized_msgs[-1]["content"] if normalized_msgs else "")
    prompt = strip_ide_wrapper_tags(raw_prompt)
    if not prompt.strip() and not any(m.get("role") == "tool" for m in raw_messages):
        raise HTTPException(status_code=400, detail="Aucun message utilisateur fourni.")

    eff_max_tokens = payload.max_completion_tokens or payload.max_tokens or 4096
    has_tool_results = any(m.get("role") == "tool" for m in raw_messages)
    raw_has_tools = bool(sanitized_tools)
    # Ignore le pack d'outils natifs passifs injecté par Open WebUI v0.14+ (et le small-talk pur)
    # pour laisser l'Orchestrateur Boss répondre immédiatement sans saturer le contexte GPU ni se faire distraire.
    if raw_has_tools and not has_tool_results and payload.tool_choice != "required" and not isinstance(payload.tool_choice, dict) and (
        _is_webui_builtin_tools(sanitized_tools) or _is_small_talk(prompt)
    ):
        has_tools = False
    else:
        has_tools = raw_has_tools

    # --- ROUTAGE RÉEL PAR L'ORCHESTRATEUR (BOSS) QUAND `model` EST "nexus" / "auto" / "boss" / VIDE ---
    req_model_raw = (payload.model or "").strip()
    req_model_low = req_model_raw.lower()
    active_tier_id = (payload.nexus_tier or "").strip().upper()
    if not active_tier_id:
        res_eval = evaluate_resources(db, read_nvidia_gpus(), read_system_ram(), [], [])
        active_tier_id = res_eval["hardware_tier"]["id"]

    boss_decision: Optional[Dict[str, Any]] = None
    is_meta_task = _is_webui_meta_task(prompt) or _is_webui_meta_task(raw_prompt)
    if is_meta_task:
        eff_max_tokens = min(eff_max_tokens, 160)

    # --- ORCHESTRATEUR UNIFIÉ : gestion modèles (install/delete/assign) & chaînes avec validation web ---
    low_p = prompt.lower().strip()
    is_admin_action_req = (
        not is_meta_task
        and not has_tool_results
        and not has_tools
        and (
            (
                any(k in low_p for k in ["modèle", "modele", "model", "ollama", "chaîn", "chain", "agent"])
                and any(v in low_p for v in ["install", "télécharg", "telecharg", "pull", "suppr", "suprim", "désinstall", "desinstall", "crée", "cree", "créer", "creer", "assign", "affect", "attribu"])
            )
            or any(p in low_p for p in ["organiser mon entreprise", "automatiser mon entreprise", "que sais-tu faire", "qu'est-ce que tu sais faire"])
        )
    )
    if is_admin_action_req:
        first_ch = (
            db.query(AgentChain)
            .filter(AgentChain.tenant_id == key_obj.tenant_id)
            .order_by(AgentChain.created_at.asc())
            .first()
        )
        target_ch_for_prop = first_ch or AgentChain(
            id="workspace",
            tenant_id=key_obj.tenant_id,
            name="Espace de travail (0 chaîne)",
            category="Général",
            status="operational",
            nodes=[],
            edges=[],
            version=1,
            avg_latency_ms=0,
        )
        prop_res = await build_chef_proposal(db, target_ch_for_prop, prompt, use_llm=False)
        if prop_res.get("action_type") == "modify" and prop_res.get("after_snapshot"):
            created_prop = await create_pending_web_proposal_from_chat(
                db,
                key_obj.tenant_id,
                key_obj.label,
                prompt,
                prop_res,
            )
            reply_txt = f"{created_prop.assistant_reply}\n\n_(ID proposition : `{created_prop.id}` — en attente de validation sur la page web Nexus)_"
            if payload.stream:
                return _sse_single_response(
                    content=reply_txt,
                    model_id=get_configured_orchestrator() or "nexus-orchestrator",
                    prompt_tokens=max(1, len(prompt) // 4),
                    completion_tokens=max(1, len(reply_txt) // 4),
                )
            return {
                "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": get_configured_orchestrator() or "nexus-orchestrator",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": reply_txt}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": max(1, len(prompt) // 4),
                    "completion_tokens": max(1, len(reply_txt) // 4),
                    "total_tokens": max(2, (len(prompt) + len(reply_txt)) // 4),
                },
            }

    # --- MODE STREAMING LIVE ORCHESTRÉ (Open WebUI / clients SSE) ---
    # Retourne immédiatement un flux SSE (< 20 ms) qui informe l'utilisateur en direct dans
    # `delta.reasoning_content` (décision Boss, RAG, relais VRAM, chargement GPU) puis streame
    # la réponse mot-à-mot en direct.
    if payload.stream and not has_tools and not is_meta_task and not _is_small_talk(prompt):
        return _live_orchestrated_sse_response(
            tenant_id=key_obj.tenant_id,
            key_label=key_obj.label,
            prompt=prompt,
            normalized_msgs=normalized_msgs,
            req_model_raw=req_model_raw,
            active_tier_id=active_tier_id,
            eff_max_tokens=eff_max_tokens,
            payload_temperature=payload.temperature,
            payload_model_override=payload.nexus_model_override,
            payload_chain_id=payload.nexus_chain_id,
            payload_expect_json=bool(
                payload.response_format and payload.response_format.get("type") == "json_object"
            ),
            t0=t0,
        )

    # Trace « en cours » pour les appels non-streaming (API test chat, curl, VS Code, n8n...)
    sync_live_tid: Optional[str] = None
    if not is_meta_task:
        sync_live_tid = start_live_trace(
            tenant_id=key_obj.tenant_id,
            actor_email=f"api:{key_obj.label}",
            source="inbound_api",
            prompt_text=_format_trace_prompt_display(prompt),
            chain_name="Orchestrateur Nexus (en cours…)",
            route_type="boss_direct",
            tier_id=active_tier_id,
            initial_steps=[
                make_trace_step(
                    index=0,
                    node_id="boss-router",
                    label="Boss Orchestrateur",
                    role="boss",
                    model=(get_configured_orchestrator() or req_model_raw or "nexus"),
                    status="running",
                    input_message=prompt,
                    output_message="Analyse de la demande en cours...",
                    handoff_label="Routage...",
                )
            ],
        )

    routine_match: Optional[Dict[str, Any]] = None
    routine_hint_str = ""
    if not has_tool_results and not is_meta_task and not _is_small_talk(prompt):
        routine_match = await lookup_learned_routine(
            db,
            tenant_id=key_obj.tenant_id,
            prompt=prompt,
            has_tools=has_tools,
        )
        if routine_match.get("match_tier") == "hint":
            routine_hint_str = format_routine_hint(routine_match)

    # Fast-Replay immédiat pour une question statique pure déjà validée (≥ 94 %, ~15-25 ms, zéro appel LLM)
    if (
        routine_match
        and routine_match.get("match_tier") == "fast_replay"
        and not has_tools
        and not payload.stream
        and req_model_low in ("", "nexus", "nexus-auto", "auto", "boss")
        and isinstance(routine_match.get("routine"), dict)
        and routine_match["routine"].get("kind") == "static_qa"
        and routine_match["routine"].get("cached_reply")
    ):
        rtn_hit = routine_match["routine"]
        touch_routine_hit(db, rtn_hit["id"])
        cached_txt = str(rtn_hit["cached_reply"])
        lookup_ms = int(routine_match.get("lookup_ms") or 0)
        total_ms = int((time.perf_counter() - t0) * 1000)
        pct_sim = int(round(float(routine_match.get("similarity") or 1.0) * 100))
        boss_cfg_cache = get_configured_orchestrator() or "qwen3.5:4b"
        tok_est = max(1, len(cached_txt) // 4)
        finish_live_trace(
            db,
            sync_live_tid,
            final_output=cached_txt,
            steps=[
                make_trace_step(
                    index=0,
                    node_id="routine-memory",
                    label=f"Mémoire Routine ({pct_sim}%)",
                    role="boss",
                    model="bge-m3+lexical",
                    latency_ms=lookup_ms,
                    tokens_out=tok_est,
                    status="ok",
                    input_message=prompt,
                    output_message=f"🧠 Fast-Replay ({pct_sim}% · {lookup_ms} ms) — question statique reconnue :\n« {rtn_hit['prompt_raw'][:180]} »\n\n{cached_txt}",
                    handoff_label="Réponse mémorisée",
                )
            ],
            chain_id=rtn_hit["id"],
            chain_name=f"Mémoire Routine ({pct_sim}% · {lookup_ms} ms)",
            route_type="fast_path",
            status="completed",
            total_latency_ms=total_ms,
            total_tokens=tok_est,
        )
        return {
            "id": f"chatcmpl-{uuid.uuid4().hex[:16]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": f"routine-memory:{boss_cfg_cache}",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": cached_txt},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": max(1, len(prompt) // 4), "completion_tokens": tok_est, "total_tokens": max(1, len(prompt) // 4) + tok_est},
            "nexus_orchestration": {
                "boss_model": boss_cfg_cache,
                "routed_to": "direct",
                "routing_ms": lookup_ms,
                "reason": f"routine_memory:static_qa ({pct_sim}%)",
                "tier": active_tier_id,
                "routine_memory": {
                    "match_tier": "fast_replay",
                    "similarity": routine_match.get("similarity"),
                    "routine_id": rtn_hit["id"],
                    "kind": "static_qa",
                    "lookup_ms": lookup_ms,
                    "hit_count": int(rtn_hit.get("hit_count") or 1) + 1,
                },
            },
        }

    if req_model_low in ("", "nexus", "nexus-auto", "auto", "boss") and not has_tool_results:
        if is_meta_task:
            boss_decision = None  # Réponse rapide directe sur le Boss chaud (titre/tags Open WebUI)
        elif _is_small_talk(prompt) and not has_tools:
            boss_decision = None  # Réponse directe rapide sur le Boss (streaming ou Fast-Path)
        elif (
            routine_match
            and routine_match.get("match_tier") == "fast_replay"
            and not has_tools
            and isinstance(routine_match.get("routine"), dict)
            and routine_match["routine"].get("kind") in ("dynamic_plan", "specialist")
        ):
            # Fast-Replay du routage depuis la Mémoire des Routines : 0 appel LLM de routage (~15 ms) !
            rtn_hit = routine_match["routine"]
            touch_routine_hit(db, rtn_hit["id"])
            pct_sim = int(round(float(routine_match.get("similarity") or 1.0) * 100))
            boss_cfg_r = get_configured_orchestrator() or "qwen3.5:4b"
            boss_decision = {
                "boss_model": boss_cfg_r,
                "target": rtn_hit.get("routed_to") or ("chain" if rtn_hit.get("kind") == "dynamic_plan" else "direct"),
                "reason": f"routine_memory:fast_replay ({pct_sim}% · {routine_match.get('lookup_ms', 0)} ms)",
                "routing_ms": int(routine_match.get("lookup_ms") or 0),
                "valid_json": True,
                "routine_memory": {
                    "match_tier": "fast_replay",
                    "similarity": routine_match.get("similarity"),
                    "routine_id": rtn_hit["id"],
                    "kind": rtn_hit.get("kind"),
                    "lookup_ms": int(routine_match.get("lookup_ms") or 0),
                    "hit_count": int(rtn_hit.get("hit_count") or 1) + 1,
                },
            }
        else:
            t_names_for_boss = sorted(sanitized_tool_names)
            has_any_chains = (
                db.query(AgentChain.id)
                .filter(AgentChain.tenant_id == key_obj.tenant_id)
                .first()
                is not None
            )
            # Pour les requêtes avec outils (VS Code / OpenAI API), laisse l'Orchestrateur analyser
            # la VRAIE intention métier (code, audit, devops, rag, raisonnement, direct...)
            # afin de dispatcher vers le bon agent ou la bonne chaîne au lieu de tout renvoyer en direct.
            boss_decision = await route_request_via_boss(
                prompt=prompt,
                tier_id=active_tier_id,
                has_tools=False if has_tools else False,
                tool_names=t_names_for_boss,
                has_chains=has_any_chains,
                routine_hint=routine_hint_str,
            )
            if routine_match and routine_match.get("match_tier") == "hint" and routine_match.get("routine"):
                boss_decision["routine_memory"] = {
                    "match_tier": "hint",
                    "similarity": routine_match.get("similarity"),
                    "routine_id": routine_match["routine"]["id"],
                    "kind": routine_match["routine"].get("kind"),
                    "lookup_ms": int(routine_match.get("lookup_ms") or 0),
                }

    # --- MODE 1 : APPEL D'OUTILS OPENAI (VS Code / Continue / Cline / Cursor / n8n / Agents Outils) ---
    if has_tools:
        tool_names = set(sanitized_tool_names)

        # Résout le modèle cible UNIQUEMENT parmi les vrais agents créés dans l'interface (+ l'Orchestrateur) :
        # 1) Override ou modèle `name:tag` explicite -> utilisé directement
        # 2) Agent explicitement demandé dans `model` -> utilisé si demandé
        # 3) Sinon : sélectionne un VRAI nœud créé dans les chaînes de l'interface via `_match_created_ui_agent`
        #    (jamais d'agent fantôme « Agent Outils » ni d'agent catalogue non créé dans l'interface).
        # 4) Si aucun agent créé dans l'interface ne correspond -> traité directement par l'Orchestrateur.
        req_m = req_model_raw
        boss_configured = get_configured_orchestrator() or (boss_decision.get("boss_model") if boss_decision else None) or "qwen3.5:9b-q4_K_M"
        boss_target = (boss_decision.get("target") if boss_decision else None) or ""
        explicit_agent = get_ecosystem_agent(req_m) if req_m else None
        explicit_routed_agent = (payload.nexus_routed_agent or "").strip()

        if has_tool_results and not boss_target and req_model_low in ("", "nexus", "nexus-auto", "auto", "boss"):
            boss_target = "agent-coder"

        tenant_chains_m1 = (
            db.query(AgentChain)
            .filter(AgentChain.tenant_id == key_obj.tenant_id)
            .all()
        )
        matched_ui = (
            _match_created_ui_agent(tenant_chains_m1, prompt, boss_target)
            if (tenant_chains_m1 and boss_target != "direct")
            else None
        )
        dispatched_chain: Optional[AgentChain] = matched_ui[0] if matched_ui else None
        dispatched_node: Optional[Dict[str, Any]] = matched_ui[1] if matched_ui else None
        dispatched_node_data: Dict[str, Any] = (
            (dispatched_node.get("data") or {})
            if isinstance(dispatched_node, dict)
            else {}
        )

        dispatched_node_id = "boss-orchestrator"
        dispatched_agent_label = "Orchestrateur"
        dispatched_step_role = "boss"
        routed_agent_key = ""
        fallback_note = ""

        if payload.nexus_model_override:
            used_model = payload.nexus_model_override.strip()
            dispatched_node_id = "model-override"
            dispatched_agent_label = used_model
            dispatched_step_role = "agent"
        elif req_m and ":" in req_m:
            used_model = req_m
            dispatched_node_id = req_m
            dispatched_agent_label = req_m
            dispatched_step_role = "agent"
        elif explicit_routed_agent or explicit_agent:
            ag_obj = get_ecosystem_agent(explicit_routed_agent) if explicit_routed_agent else explicit_agent
            if ag_obj:
                resolved_eco = resolve_agent_for_tier(ag_obj, active_tier_id)
                used_model = resolved_eco["recommended_model"]
                dispatched_node_id = ag_obj["key"]
                dispatched_agent_label = resolved_eco["name"]
                dispatched_step_role = "agent"
                routed_agent_key = ag_obj["key"]
            else:
                used_model = boss_configured
        elif dispatched_chain and dispatched_node and str(dispatched_node_data.get("model") or "").strip():
            used_model = str(dispatched_node_data["model"]).strip()
            dispatched_node_id = str(dispatched_node.get("id") or "ui-agent")
            dispatched_agent_label = str(dispatched_node_data.get("label") or dispatched_chain.name)
            dispatched_step_role = "agent"
            routed_agent_key = dispatched_node_id
        else:
            used_model = boss_configured
            dispatched_node_id = "boss-orchestrator"
            dispatched_agent_label = "Orchestrateur"
            dispatched_step_role = "boss"
            routed_agent_key = "boss-orchestrator"

        ollama_msgs = normalize_ollama_messages_for_tools(
            raw_messages,
            allowed_tool_names=tool_names,
            strip_all_reminders=False,
        )
        # Corrige les fautes d'orthographe/frappe via l'Orchestrateur avant de transmettre à un agent dispatché
        dispatched_prompt = prompt
        if dispatched_node_id != "boss-orchestrator" and not has_tool_results:
            dispatched_prompt = await correct_prompt_for_dispatch(
                prompt,
                boss_decision=boss_decision,
                boss_model=boss_configured,
            )
            if dispatched_prompt != prompt:
                ollama_msgs = _replace_last_user_message_text(ollama_msgs, dispatched_prompt)
        # Directive universelle de langue + rôle réel de l'agent UI (compatible VS Code, Open WebUI, n8n, CLI, SDK)
        agent_role_parts: List[str] = []
        if dispatched_node_id != "boss-orchestrator" and dispatched_node_data:
            ag_lbl = str(dispatched_node_data.get("label") or dispatched_agent_label).strip()
            ag_role = str(dispatched_node_data.get("role") or "").strip()
            ag_sys = str(dispatched_node_data.get("system_prompt") or "").strip()
            if ag_lbl or ag_role or ag_sys:
                agent_role_parts.append(f"Rôle actif Nexus ({ag_lbl}) : {ag_sys or ag_role}")
        agent_role_parts.append(
            "RÈGLE DE LANGUE : réponds toujours dans la même langue que le dernier message utilisateur "
            "(ex. en français si l'utilisateur écrit en français), même si les instructions techniques ou schémas d'outils sont en anglais."
        )
        if tool_names and payload.tool_choice != "none":
            agent_role_parts.append(
                "DISCIPLINE OUTILS : quand l'utilisateur demande de créer, modifier, corriger ou tester du code "
                "(et sauf s'il demande explicitement de ne rien modifier), appelle immédiatement les outils disponibles "
                "au lieu d'annoncer « je vais faire... » ou de coller le code corrigé uniquement dans le chat. "
                "Lis les fichiers liés avant d'appeler une méthode d'un autre module. "
                "Pour tout chemin de fichier relatif, résous-le strictement depuis le répertoire de travail (Working directory) indiqué dans le contexte système."
            )
            if (
                routine_match
                and routine_match.get("match_tier") in ("fast_replay", "hint")
                and isinstance(routine_match.get("routine"), dict)
                and routine_match["routine"].get("tools_used")
            ):
                pct_t = int(round(float(routine_match.get("similarity") or 0.0) * 100))
                prev_t = ", ".join(routine_match["routine"]["tools_used"])
                agent_role_parts.append(
                    f"MÉMOIRE ROUTINE ({pct_t}%) : sur une demande similaire déjà réussie, les outils efficaces utilisés étaient [{prev_t}]. Ré-exécute l'action en t'en inspirant."
                )
        universal_directive = "\n".join(agent_role_parts)

        if not any(m.get("role") == "system" for m in ollama_msgs):
            tool_sys = (
                "Tu es Nexus, un assistant orchestrateur IA local compatible VS Code, OpenAI API et outils externes. "
                "RÈGLE IMPÉRATIVE : quand un outil fourni dans `tools` permet d'agir (lire, chercher, créer, modifier, exécuter ou tester), "
                "appelle cet outil avec des arguments JSON réels extraits de la demande AVANT de répondre "
                "(ne recopie JAMAIS le schéma JSON comme {\"type\":\"string\"} ; n'invente JAMAIS un outil absent de `tools`). "
                "Si aucun outil n'est nécessaire ou dès que tu disposes des résultats (`role: tool`), réponds directement de manière claire et naturelle.\n"
                + universal_directive
            )
            ollama_msgs = [{"role": "system", "content": tool_sys}] + ollama_msgs
        else:
            for m in ollama_msgs:
                if m.get("role") == "system":
                    m["content"] = f"{m.get('content', '').rstrip()}\n\n{universal_directive}"
                    break

        # Gestion standard de `tool_choice` OpenAI ("none", "auto", "required", ou {"type":"function","function":{"name":...}})
        tool_turns = sum(1 for m in raw_messages if m.get("role") == "tool")
        req_tools_for_ollama: Optional[List[Dict[str, Any]]] = None
        if tool_turns < 24 and payload.tool_choice != "none":
            if isinstance(payload.tool_choice, dict):
                forced_name = str(
                    (payload.tool_choice.get("function") or {}).get("name")
                    or payload.tool_choice.get("name")
                    or ""
                ).strip()
                if forced_name:
                    filtered = [t for t in sanitized_tools if (t.get("function") or {}).get("name") == forced_name]
                    req_tools_for_ollama = filtered if filtered else sanitized_tools
                    tool_names = {str((t.get("function") or {}).get("name") or "") for t in req_tools_for_ollama}
                else:
                    req_tools_for_ollama = sanitized_tools
            else:
                req_tools_for_ollama = sanitized_tools

        # Fallback automatique si le modèle spécialiste dispatché n'est pas installé OU déborde la VRAM GPU avec ce contexte
        boss_ref_m1 = boss_configured.strip()
        is_explicit_model_req = bool(payload.nexus_model_override or (req_m and ":" in req_m))
        eff_num_ctx = _compute_ollama_num_ctx(ollama_msgs, tools=req_tools_for_ollama, model=used_model)
        async with httpx.AsyncClient(timeout=180.0, verify=False, trust_env=False) as client:
            avail = await get_installed_models_cached(client)
            if avail and used_model not in avail and not any(a.startswith(f"{used_model}:") for a in avail):
                wanted_model = used_model
                used_model = boss_ref_m1 if (boss_ref_m1 and boss_ref_m1 in avail) else avail[0]
                fallback_note = f" (modèle {wanted_model} non installé → relais Orchestrateur {used_model})"
                dispatched_chain = None
                dispatched_node_id = "boss-orchestrator"
                dispatched_agent_label = "Orchestrateur"
                dispatched_step_role = "boss"
                eff_num_ctx = _compute_ollama_num_ctx(ollama_msgs, tools=req_tools_for_ollama, model=used_model)
            elif (
                not is_explicit_model_req
                and used_model != boss_ref_m1
                and boss_ref_m1
                and (not avail or boss_ref_m1 in avail)
                and not model_fits_vram_with_context(used_model, eff_num_ctx)
                and model_fits_vram_with_context(boss_ref_m1, eff_num_ctx)
            ):
                wanted_model = used_model
                used_model = boss_ref_m1
                fallback_note = f" (contexte {eff_num_ctx} tok > VRAM GPU pour {wanted_model} → relais rapide 100 % GPU {used_model})"
                dispatched_chain = None
                dispatched_node_id = "boss-orchestrator"
                dispatched_agent_label = "Orchestrateur"
                dispatched_step_role = "boss"
                eff_num_ctx = _compute_ollama_num_ctx(ollama_msgs, tools=req_tools_for_ollama, model=used_model)

        ollama_req: Dict[str, Any] = {
            "model": used_model,
            "messages": ollama_msgs,
            "stream": False,
            "think": False,
            "options": {
                "temperature": payload.temperature if payload.temperature is not None else 0.1,
                "num_predict": eff_max_tokens,
                "num_ctx": eff_num_ctx,
            },
        }
        if req_tools_for_ollama:
            ollama_req["tools"] = req_tools_for_ollama

        # Construit l'aperçu des outils entrants (résultats role: "tool" renvoyés par le client)
        incoming_tool_steps: List[Dict[str, Any]] = []
        if has_tool_results:
            for m_norm in reversed(ollama_msgs):
                if m_norm.get("role") == "tool":
                    t_nm = str(m_norm.get("tool_name") or "outil")
                    t_cid = str(m_norm.get("tool_call_id") or "")
                    t_res = str(m_norm.get("content") or "")
                    incoming_tool_steps.append(
                        make_trace_step(
                            index=0,
                            node_id=f"tool-result-{t_nm}",
                            label=f"Résultat : {t_nm}",
                            role="tool",
                            model="Outil IDE / OpenAI",
                            status="ok",
                            input_message=f"call_id: {t_cid}" if t_cid else t_nm,
                            output_message=t_res[:2000] if t_res else "(vide)",
                            handoff_label=f"Résultat {t_nm}",
                        )
                    )
                elif m_norm.get("role") == "assistant":
                    break
            incoming_tool_steps.reverse()

        if sync_live_tid:
            m1_live: List[Dict[str, Any]] = []
            is_delegated_to_ui_agent = dispatched_node_id != "boss-orchestrator"
            # Toujours placer l'Orchestrateur en index 0 (avant les résultats d'outils entrants et l'agent)
            if is_delegated_to_ui_agent or incoming_tool_steps:
                m1_live.append(
                    make_trace_step(
                        index=len(m1_live),
                        node_id="boss-router",
                        label="Orchestrateur",
                        role="boss",
                        model=boss_ref_m1,
                        latency_ms=int(boss_decision.get("routing_ms") or 0) if boss_decision else 0,
                        status="ok",
                        input_message=prompt,
                        output_message=(
                            f"Dispatch → {dispatched_agent_label} ({used_model}){fallback_note}\n"
                            f"Chaîne : {dispatched_chain.name if dispatched_chain else 'Direct'}\n"
                            f"Outils disponibles ({len(tool_names)}) : {', '.join(sorted(tool_names)[:15])}"
                        ),
                        handoff_label=(
                            f"Relais résultat outil → {dispatched_agent_label}"
                            if incoming_tool_steps
                            else f"→ {dispatched_agent_label}"
                        ),
                    )
                )
            for inc in incoming_tool_steps:
                inc["index"] = len(m1_live)
                m1_live.append(inc)
            m1_live.append(
                make_trace_step(
                    index=len(m1_live),
                    node_id=dispatched_node_id,
                    label=dispatched_agent_label,
                    role=dispatched_step_role,
                    model=used_model,
                    status="running",
                    input_message=dispatched_prompt,
                    output_message=f"Traitement par {dispatched_agent_label} ({used_model})...",
                    handoff_label="En cours...",
                )
            )
            update_live_trace(
                sync_live_tid,
                chain_id=(dispatched_chain.id if dispatched_chain else dispatched_node_id),
                chain_name=(f"{dispatched_chain.name} → {dispatched_agent_label}" if dispatched_chain else dispatched_agent_label),
                route_type="tool_calling",
                steps=m1_live,
            )

        async def _execute_m1_ollama_call(target_db: Session) -> Dict[str, Any]:
            nonlocal used_model, dispatched_chain, dispatched_node_id, dispatched_agent_label, dispatched_step_role, fallback_note
            async with httpx.AsyncClient(timeout=180.0, verify=False, trust_env=False) as client:
                try:
                    async with vram_coordinator.acquire(used_model, boss_ref_m1):
                        r = await client.post("http://127.0.0.1:11434/api/chat", json=ollama_req)
                        if r.status_code == 400 and "context length" in r.text.lower():
                            retry_ctx = min(131072, max(eff_num_ctx * 2, 32768))
                            switched_for_ctx = False
                            if (
                                not is_explicit_model_req
                                and boss_ref_m1
                                and used_model != boss_ref_m1
                                and (not avail or boss_ref_m1 in avail)
                                and not model_fits_vram_with_context(used_model, retry_ctx)
                                and model_fits_vram_with_context(boss_ref_m1, retry_ctx)
                            ):
                                fallback_note = f" (contexte réel > {eff_num_ctx} tok → relais 100 % GPU {boss_ref_m1})"
                                used_model = boss_ref_m1
                                dispatched_chain = None
                                dispatched_node_id = "boss-orchestrator"
                                dispatched_agent_label = "Orchestrateur"
                                dispatched_step_role = "boss"
                                ollama_req["model"] = used_model
                                switched_for_ctx = True
                            if retry_ctx > eff_num_ctx or switched_for_ctx:
                                ollama_req["options"]["num_ctx"] = retry_ctx
                                r = await client.post("http://127.0.0.1:11434/api/chat", json=ollama_req)
                        if r.status_code == 400 and "does not support tools" in r.text.lower():
                            if boss_ref_m1 and boss_ref_m1 != used_model and (not avail or boss_ref_m1 in avail):
                                fallback_note = f" ({dispatched_agent_label}/{used_model} sans outils natifs → relais Orchestrateur {boss_ref_m1})"
                                used_model = boss_ref_m1
                                dispatched_chain = None
                                dispatched_node_id = "boss-orchestrator"
                                dispatched_agent_label = "Orchestrateur"
                                dispatched_step_role = "boss"
                                ollama_req["model"] = used_model
                                r = await client.post("http://127.0.0.1:11434/api/chat", json=ollama_req)
                            if r.status_code == 400 and "does not support tools" in r.text.lower():
                                ollama_req.pop("tools", None)
                                r = await client.post("http://127.0.0.1:11434/api/chat", json=ollama_req)
                except Exception as exc:
                    err_msg = f"Erreur Ollama ({type(exc).__name__})."
                    log_audit(target_db, f"api:{key_obj.label}", "INBOUND_AGENT_CALL", "agent", used_model, key_obj.tenant_id, status_code=503, detail=f"{dispatched_agent_label}: {err_msg}")
                    finish_live_trace(target_db, sync_live_tid, final_output=err_msg, steps=[make_trace_step(index=0, node_id=dispatched_node_id, label=dispatched_agent_label, role=dispatched_step_role, model=used_model, status="error", input_message=prompt, output_message=err_msg)], chain_id=(dispatched_chain.id if dispatched_chain else dispatched_node_id), chain_name=dispatched_agent_label, route_type="tool_calling", status="failed", total_latency_ms=int((time.perf_counter() - t0) * 1000), total_tokens=0)
                    raise HTTPException(status_code=503, detail=err_msg)
                if r.status_code != 200:
                    err_msg = f"Ollama HTTP {r.status_code}: {r.text[:240]}"
                    log_audit(target_db, f"api:{key_obj.label}", "INBOUND_AGENT_CALL", "agent", used_model, key_obj.tenant_id, status_code=502, detail=f"{dispatched_agent_label}: {err_msg}")
                    finish_live_trace(target_db, sync_live_tid, final_output=err_msg, steps=[make_trace_step(index=0, node_id=dispatched_node_id, label=dispatched_agent_label, role=dispatched_step_role, model=used_model, status="error", input_message=prompt, output_message=err_msg)], chain_id=(dispatched_chain.id if dispatched_chain else dispatched_node_id), chain_name=dispatched_agent_label, route_type="tool_calling", status="failed", total_latency_ms=int((time.perf_counter() - t0) * 1000), total_tokens=0)
                    raise HTTPException(status_code=502, detail=err_msg)
                data = r.json()

                msg_obj = data.get("message") or {}
                tcs = extract_openai_tool_calls(msg_obj, tool_names)
                r_txt = strip_think_tags(msg_obj.get("content") or msg_obj.get("thinking") or "").strip()

                if not tcs and is_phantom_tool_json_leak(r_txt, tool_names):
                    clean_retry_msgs = normalize_ollama_messages_for_tools(
                        raw_messages,
                        allowed_tool_names=tool_names,
                        strip_all_reminders=True,
                    )
                    retry_req = dict(ollama_req)
                    retry_req["messages"] = clean_retry_msgs
                    async with vram_coordinator.acquire(used_model, boss_ref_m1):
                        r2 = await client.post("http://127.0.0.1:11434/api/chat", json=retry_req)
                    if r2.status_code == 200:
                        data = r2.json()
                        msg_obj = data.get("message") or {}
                        tcs = extract_openai_tool_calls(msg_obj, tool_names)
                        r_txt = strip_think_tags(msg_obj.get("content") or msg_obj.get("thinking") or "").strip()

                # Reprise automatique si un modèle local émet un EOS vide (0 caractères, 0 outil) après un retour d'outil
                # (cas fréquent sur qwen2.5-coder après write_file/edit, qui couperait la boucle agentique IDE).
                if not tcs and not r_txt:
                    nudge = (
                        "Continue l'étape suivante demandée par l'utilisateur (exécute les tests ou modifie le fichier suivant si nécessaire, sinon résume clairement le résultat final dans la langue de l'utilisateur)."
                        if has_tool_results
                        else "Réponds clairement à la demande de l'utilisateur."
                    )
                    retry_empty = dict(ollama_req)
                    retry_empty["messages"] = list(ollama_msgs) + [{"role": "user", "content": nudge}]
                    retry_opts = dict(ollama_req.get("options") or {})
                    retry_opts["temperature"] = max(0.25, float(retry_opts.get("temperature") or 0.1))
                    retry_empty["options"] = retry_opts
                    async with vram_coordinator.acquire(used_model, boss_ref_m1):
                        r_emp = await client.post("http://127.0.0.1:11434/api/chat", json=retry_empty)
                    if r_emp.status_code == 200:
                        data = r_emp.json()
                        msg_obj = data.get("message") or {}
                        tcs = extract_openai_tool_calls(msg_obj, tool_names)
                        r_txt = strip_think_tags(msg_obj.get("content") or msg_obj.get("thinking") or "").strip()

                # Reprise automatique si le modèle promet d'agir (« D'accord, je vais ajouter... ») ou colle
                # un bloc de code corrigé en chat au lieu d'invoquer directement l'outil d'écriture/exécution.
                if (
                    not tcs
                    and r_txt
                    and req_tools_for_ollama
                    and is_promise_without_tool_call(r_txt, prompt, tool_names, has_tool_results=has_tool_results)
                ):
                    act_nudge = (
                        "N'annonce pas l'action et ne colle pas uniquement le code dans le chat : "
                        "appelle immédiatement l'outil approprié parmi "
                        f"[{', '.join(sorted(tool_names)[:12])}] pour appliquer la modification ou exécuter les tests maintenant."
                    )
                    retry_act = dict(ollama_req)
                    retry_act["messages"] = list(ollama_msgs) + [
                        {"role": "assistant", "content": r_txt},
                        {"role": "user", "content": act_nudge},
                    ]
                    async with vram_coordinator.acquire(used_model, boss_ref_m1):
                        r_act = await client.post("http://127.0.0.1:11434/api/chat", json=retry_act)
                    if r_act.status_code == 200:
                        data_act = r_act.json()
                        msg_act = data_act.get("message") or {}
                        tcs_act = extract_openai_tool_calls(msg_act, tool_names)
                        txt_act = strip_think_tags(msg_act.get("content") or msg_act.get("thinking") or "").strip()
                        if tcs_act or txt_act:
                            data = data_act
                            msg_obj = msg_act
                            tcs = tcs_act
                            r_txt = txt_act

            t_in = int(data.get("prompt_eval_count") or 0)
            t_out = int(data.get("eval_count") or max(1, len(r_txt) // 4))
            ev_ns = int(data.get("eval_duration") or 0)
            r_tps = round(t_out / (ev_ns / 1e9), 1) if ev_ns > 0 and t_out > 0 else 0.0
            lat_ms = int((time.perf_counter() - t0) * 1000)

            _record_inbound_telemetry(
                target_db,
                tenant_id=key_obj.tenant_id,
                node_id=dispatched_node_id,
                event_type="agent_dispatch",
                latency_ms=lat_ms,
                tokens_in=t_in,
                tokens_out=t_out,
                tokens_per_sec=r_tps,
                chain_id=dispatched_chain.id if dispatched_chain else None,
                status_code=200,
            )
            if dispatched_chain:
                try:
                    ch_row = target_db.query(AgentChain).filter(AgentChain.id == dispatched_chain.id).first()
                    if ch_row:
                        ch_row.total_executions = int(ch_row.total_executions or 0) + 1
                        ch_row.total_tokens = int(ch_row.total_tokens or 0) + t_in + t_out
                        prev_n = max(1, ch_row.total_executions - 1)
                        ch_row.avg_latency_ms = int(
                            ((int(ch_row.avg_latency_ms or lat_ms) * prev_n) + lat_ms) / ch_row.total_executions
                        )
                        if r_tps > 0:
                            ch_row.avg_tokens_per_sec = round(r_tps, 1)
                        target_db.commit()
                except Exception:
                    target_db.rollback()

            log_audit(
                target_db,
                f"api:{key_obj.label}",
                "INBOUND_AGENT_CALL",
                "agent",
                dispatched_node_id,
                key_obj.tenant_id,
                status_code=200,
                latency_ms=lat_ms,
                detail=f"agent={dispatched_agent_label}, model={used_model}, tools_called={len(tcs)}, tps={r_tps}",
            )

            t_steps: List[Dict[str, Any]] = []
            boss_ms = int(boss_decision.get("routing_ms") or 0) if boss_decision else 0
            is_del_final = dispatched_node_id != "boss-orchestrator"
            # Toujours placer l'Orchestrateur en index 0 (avant les résultats d'outils entrants et l'agent)
            if is_del_final or incoming_tool_steps:
                spell_line = (
                    f"\nPrompt corrigé transmis : {dispatched_prompt}"
                    if dispatched_prompt != prompt
                    else ""
                )
                t_steps.append(
                    make_trace_step(
                        index=len(t_steps),
                        node_id="boss-router",
                        label="Orchestrateur",
                        role="boss",
                        model=boss_ref_m1,
                        latency_ms=boss_ms,
                        input_message=prompt,
                        output_message=(
                            f"Dispatch → {dispatched_agent_label} ({used_model}){fallback_note}{spell_line}\n"
                            f"Chaîne : {dispatched_chain.name if dispatched_chain else 'Direct'}\n"
                            f"Outils disponibles ({len(tool_names)}) : {', '.join(sorted(tool_names))}"
                        ),
                        handoff_label=(
                            f"Relais résultat outil → {dispatched_agent_label}"
                            if incoming_tool_steps
                            else f"→ {dispatched_agent_label}"
                        ),
                    )
                )
            for inc in incoming_tool_steps:
                inc["index"] = len(t_steps)
                t_steps.append(inc)

            c_names = [str((tc.get("function") or {}).get("name") or "outil") for tc in tcs]
            ag_out = (
                "Outil(s) invoqué(s) : " + ", ".join(f"{n}()" for n in c_names)
                if tcs
                else r_txt
            )
            t_steps.append(
                make_trace_step(
                    index=len(t_steps),
                    node_id=dispatched_node_id,
                    label=dispatched_agent_label,
                    role=dispatched_step_role,
                    model=used_model,
                    latency_ms=max(0, lat_ms - (boss_ms if is_del_final else 0)),
                    tokens_in=t_in,
                    tokens_out=t_out,
                    tokens_per_sec=r_tps,
                    input_message=dispatched_prompt,
                    output_message=ag_out,
                    handoff_label=(f"→ {c_names[0]}()" if len(c_names) == 1 else f"→ {len(c_names)} outils") if tcs else "Réponse finale",
                )
            )

            fmt_lines: List[str] = []
            for tc in tcs:
                fn = tc.get("function") or {}
                fn_name = str(fn.get("name") or "outil")
                fn_args = fn.get("arguments") or "{}"
                try:
                    pretty_args = json.dumps(json.loads(fn_args), ensure_ascii=False, indent=2) if isinstance(fn_args, str) else json.dumps(fn_args, ensure_ascii=False, indent=2)
                except Exception:
                    pretty_args = str(fn_args)
                fmt_lines.append(f"🔧 {fn_name}({pretty_args})")
                t_steps.append(
                    make_trace_step(
                        index=len(t_steps),
                        node_id=f"tool-call-{fn_name}",
                        label=f"Outil : {fn_name}",
                        role="tool",
                        model="Outil IDE / OpenAI",
                        latency_ms=0,
                        status="ok",
                        input_message=pretty_args,
                        output_message=f"Appel outil demandé ({tc.get('id')})\nArguments :\n{pretty_args}",
                        handoff_label=f"{fn_name}()",
                    )
                )

            t_out_txt = "\n\n".join(fmt_lines) if fmt_lines else r_txt
            tr_title = (
                f"{dispatched_chain.name} → {dispatched_agent_label}"
                if dispatched_chain
                else dispatched_agent_label
            )
            finish_live_trace(
                target_db,
                sync_live_tid,
                final_output=t_out_txt,
                steps=t_steps,
                chain_id=(dispatched_chain.id if dispatched_chain else dispatched_node_id),
                chain_name=tr_title,
                route_type="boss_to_agent" if is_del_final else "boss_direct",
                status="completed",
                total_latency_ms=lat_ms,
                total_tokens=t_in + t_out,
            )
            if tcs and not has_tool_results:
                await record_learned_routine(
                    target_db,
                    tenant_id=key_obj.tenant_id,
                    prompt=prompt,
                    kind="tool_routine",
                    routed_to=routed_agent_key or "agent-coder",
                    tools_used=c_names,
                    precomputed_embedding=(routine_match.get("query_embedding") if routine_match else None),
                )
            return {
                "tool_calls": tcs,
                "reply_txt": r_txt,
                "tok_in": t_in,
                "tok_out": t_out,
                "latency_ms": lat_ms,
                "used_model": used_model,
            }

        if payload.stream:
            # Streaming SSE non-bloquant avec keepalive (anti-timeout Cloudflare 100 s + format OpenAI incrémental strict)
            cid = f"chatcmpl-{uuid.uuid4().hex[:16]}"
            created = int(time.time())

            async def _tool_sse():
                async def _runner():
                    with SessionLocal() as sdb:
                        return await _execute_m1_ollama_call(sdb)

                task = asyncio.create_task(_runner())
                try:
                    while not task.done():
                        done_s, _ = await asyncio.wait({task}, timeout=4.5)
                        if not done_s:
                            yield ": keepalive\n\n"
                    res_m1 = task.result()
                except HTTPException as he:
                    err_chunk = {
                        "id": cid,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": used_model,
                        "choices": [{"index": 0, "delta": {"role": "assistant", "content": f"Erreur Nexus : {he.detail}"}, "finish_reason": "stop"}],
                    }
                    yield f"data: {json.dumps(err_chunk, ensure_ascii=False)}\n\n"
                    yield "data: [DONE]\n\n"
                    return
                except BaseException:
                    task.cancel()
                    raise

                tcs = res_m1["tool_calls"]
                r_txt = res_m1["reply_txt"]
                mdl_out = res_m1["used_model"]
                usage_obj = {
                    "prompt_tokens": res_m1["tok_in"],
                    "completion_tokens": res_m1["tok_out"],
                    "total_tokens": res_m1["tok_in"] + res_m1["tok_out"],
                }

                if tcs:
                    # Format SSE OpenAI incrémental strict : chunk 1 (id + name), chunk 2 (arguments)
                    init_tcs = [
                        {
                            "index": i,
                            "id": tc["id"],
                            "type": "function",
                            "function": {"name": tc["function"]["name"], "arguments": ""},
                        }
                        for i, tc in enumerate(tcs)
                    ]
                    c1 = {
                        "id": cid,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": mdl_out,
                        "choices": [{"index": 0, "delta": {"role": "assistant", "content": None, "tool_calls": init_tcs}, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(c1, ensure_ascii=False)}\n\n"

                    arg_tcs = [
                        {
                            "index": i,
                            "function": {"arguments": tc["function"]["arguments"]},
                        }
                        for i, tc in enumerate(tcs)
                    ]
                    c2 = {
                        "id": cid,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": mdl_out,
                        "choices": [{"index": 0, "delta": {"tool_calls": arg_tcs}, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(c2, ensure_ascii=False)}\n\n"

                    fin = {
                        "id": cid,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": mdl_out,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                        "usage": usage_obj,
                    }
                    yield f"data: {json.dumps(fin, ensure_ascii=False)}\n\n"
                else:
                    first_c = True
                    chunk_sz = 64
                    if not r_txt:
                        c0 = {
                            "id": cid,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": mdl_out,
                            "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}],
                        }
                        yield f"data: {json.dumps(c0, ensure_ascii=False)}\n\n"
                    else:
                        for pos in range(0, len(r_txt), chunk_sz):
                            delta_obj: Dict[str, Any] = {"content": r_txt[pos:pos + chunk_sz]}
                            if first_c:
                                delta_obj["role"] = "assistant"
                                first_c = False
                            cc = {
                                "id": cid,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": mdl_out,
                                "choices": [{"index": 0, "delta": delta_obj, "finish_reason": None}],
                            }
                            yield f"data: {json.dumps(cc, ensure_ascii=False)}\n\n"
                    fin = {
                        "id": cid,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": mdl_out,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                        "usage": usage_obj,
                    }
                    yield f"data: {json.dumps(fin, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"

            return StreamingResponse(
                _tool_sse(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        res_sync = await _execute_m1_ollama_call(db)
        tool_calls = res_sync["tool_calls"]
        reply_txt = res_sync["reply_txt"]
        tok_in = res_sync["tok_in"]
        tok_out = res_sync["tok_out"]
        used_model = res_sync["used_model"]
        out_msg: Dict[str, Any] = {"role": "assistant", "content": None if tool_calls else reply_txt}
        if tool_calls:
            out_msg["tool_calls"] = tool_calls
        resp_tool_obj: Dict[str, Any] = {
            "id": f"chatcmpl-{uuid.uuid4().hex[:16]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": (
                f"boss:{boss_decision['boss_model']}->{routed_agent_key or 'direct'}@{used_model}"
                if boss_decision
                else used_model
            ),
            "choices": [
                {
                    "index": 0,
                    "message": out_msg,
                    "finish_reason": "tool_calls" if tool_calls else "stop",
                }
            ],
            "usage": {
                "prompt_tokens": tok_in,
                "completion_tokens": tok_out,
                "total_tokens": tok_in + tok_out,
            },
        }
        if boss_decision:
            resp_tool_obj["nexus_orchestration"] = {
                "boss_model": boss_decision["boss_model"],
                "routed_to": routed_agent_key or "direct",
                "specialist_model": used_model,
                "routing_ms": boss_decision["routing_ms"],
                "reason": boss_decision.get("reason", ""),
                "tier": active_tier_id,
            }
        return resp_tool_obj

    # --- MODE 2 : AGENT SPÉCIALISÉ DE LA BIBLIOTHÈQUE ÉCOSYSTÈME (`model: "agent-..."` OU ROUTÉ PAR LE BOSS) ---
    req_model_clean = req_model_raw
    boss_routed_key = boss_decision["target"] if (boss_decision and boss_decision.get("target") not in ("chain", "direct")) else ""
    eco_agent_direct = (
        get_ecosystem_agent(boss_routed_key)
        if boss_routed_key
        else (get_ecosystem_agent(req_model_clean) if req_model_clean else None)
    )
    if eco_agent_direct is not None:
        tier_id = active_tier_id
        resolved_ag = resolve_agent_for_tier(eco_agent_direct, tier_id)
        used_model = (payload.nexus_model_override or resolved_ag["recommended_model"]).strip()

        # Recherche Web temps réel si l'agent est `agent-web-search`
        effective_prompt_m2 = _resolve_effective_query(prompt, normalized_msgs)
        web_ctx = ""
        if eco_agent_direct["key"] == "agent-web-search":
            try:
                mem_city = get_remembered_city(key_obj.tenant_id) or "Paris"
                web_res = await fetch_live_web_context(effective_prompt_m2, default_city=mem_city)
                web_ctx = web_res.get("context_text") or ""
            except Exception:
                pass

        # Enrichit automatiquement via RAG réel si l'agent utilise `use_rag` et qu'aucun extrait n'est déjà injecté
        rag_ctx = ""
        tenant = db.query(Tenant).filter(Tenant.id == key_obj.tenant_id).first()
        if resolved_ag["use_rag"] and tenant and "source :" not in prompt.lower() and "sources officielles" not in prompt.lower():
            try:
                rag_res = await search_tenant_documents(tenant, prompt, top_k=4)
                hits = [h for h in (rag_res.get("hits") or []) if h.get("score", 0) >= 0.42]
                if hits:
                    rag_ctx = "\n\n".join(f"[Source : {h['source']}]\n{h['text']}" for h in hits)
            except Exception:
                pass

        sync_memory_from_messages(key_obj.tenant_id, normalized_msgs)
        mem_block_m2, _ = format_memory_prompt_block(key_obj.tenant_id)
        client_sys_m2 = _extract_client_system_context(normalized_msgs)
        sys_p = resolved_ag["system_prompt"] + mem_block_m2 + client_sys_m2
        if web_ctx:
            sys_p += f"\n\nDonnées temps réel récupérées sur le web :\n{web_ctx}"
        if rag_ctx:
            sys_p += f"\n\nExtraits sources internes :\n{rag_ctx}"
        elif eco_agent_direct["key"] == "agent-rag-support" and "source" not in prompt.lower() and "extrait" not in prompt.lower():
            sys_p = (
                "Tu es un conseiller support client rigoureux et professionnel. "
                "Aucun document interne spécifique n'est joint à ce ticket : "
                "rédige une réponse support claire, polie et concise qui reprend explicitement le sujet du client "
                "(ex. diagnostic matériel/logiciel, vérifications alimentation/connexions/logs) "
                "sans jamais inventer de référence de manuel, d'IP, de prix ou de délai."
            ) + mem_block_m2 + client_sys_m2

        boss_now = (boss_decision.get("boss_model") if boss_decision else None) or (get_configured_orchestrator() or "").strip()
        dispatched_prompt_m2 = await correct_prompt_for_dispatch(
            prompt,
            boss_decision=boss_decision,
            boss_model=boss_now,
        )
        ollama_msgs = [{"role": "system", "content": sys_p}] + [
            {"role": m["role"], "content": m["content"]}
            for m in normalized_msgs
            if m["role"] in ("user", "assistant") and m["content"]
        ]
        ollama_msgs = _replace_last_user_message_text(ollama_msgs, dispatched_prompt_m2)
        try:
            async with httpx.AsyncClient(timeout=420.0, verify=False, trust_env=False) as client:
                avail = await get_installed_models_cached(client)
                if avail and used_model not in avail and not any(a.startswith(f"{used_model}:") for a in avail):
                    boss = get_configured_orchestrator()
                    used_model = boss if (boss and boss in avail) else avail[0]

                use_deep_think_m2 = eco_agent_direct["key"] == "agent-reasoner" and "deepseek-r1" in used_model.lower()
                chat_req: Dict[str, Any] = {
                    "model": used_model,
                    "stream": False,
                    "think": use_deep_think_m2,
                    "messages": ollama_msgs,
                    "options": {
                        "temperature": resolved_ag["temperature"],
                        "num_predict": max(eff_max_tokens, 2048) if use_deep_think_m2 else eff_max_tokens,
                        "num_ctx": _compute_ollama_num_ctx(ollama_msgs, model=used_model),
                    },
                }
                if resolved_ag["expect_json"] or (payload.response_format and payload.response_format.get("type") == "json_object"):
                    chat_req["format"] = "json"

                # Concurrence adaptée au matériel : partagée si Boss + spécialiste tiennent en VRAM,
                # relais exclusif propre uniquement si la VRAM GPU l'impose (ex. 32B sur 24 Go).
                if sync_live_tid:
                    m2_live_steps: List[Dict[str, Any]] = []
                    if boss_decision:
                        m2_live_steps.append(
                            make_trace_step(
                                index=0,
                                node_id="boss-router",
                                label="Boss Orchestrateur",
                                role="boss",
                                model=str(boss_decision.get("boss_model") or ""),
                                latency_ms=int(boss_decision.get("routing_ms") or 0),
                                status="ok",
                                input_message=prompt,
                                output_message=f"Délégation → {resolved_ag['name']} ({used_model})",
                                handoff_label=f"→ {resolved_ag['name']}",
                            )
                        )
                    m2_live_steps.append(
                        make_trace_step(
                            index=len(m2_live_steps),
                            node_id=eco_agent_direct["key"],
                            label=resolved_ag["name"],
                            role="agent",
                            model=used_model,
                            status="running",
                            input_message=prompt,
                            output_message=f"Génération en cours par {used_model}...",
                            handoff_label="Génération...",
                        )
                    )
                    update_live_trace(
                        sync_live_tid,
                        chain_id=eco_agent_direct["key"],
                        chain_name=f"Boss → {resolved_ag['name']}" if boss_decision else resolved_ag["name"],
                        route_type="boss_to_agent" if boss_decision else "agent_direct",
                        steps=m2_live_steps,
                    )
                async with vram_coordinator.acquire(used_model, boss_now):
                    r = await client.post("http://127.0.0.1:11434/api/chat", json=chat_req)
                    if r.status_code != 200:
                        raise HTTPException(status_code=502, detail=f"Ollama HTTP {r.status_code}")
                    data = r.json()
                    msg_obj = data.get("message") or {}
                    content = strip_think_tags(msg_obj.get("content") or msg_obj.get("thinking") or "")

                    # Auto-réparation AST Python 1-coup pour agent code (dans le même bail VRAM = zéro reload)
                    if "code_gen" in resolved_ag["skills"] and "agent-coder" == eco_agent_direct["key"]:
                        ast_ok, ast_err = check_python_syntax(content)
                        if not ast_ok and ast_err:
                            rep = await client.post(
                                "http://127.0.0.1:11434/api/chat",
                                json={
                                    "model": used_model,
                                    "stream": False,
                                    "think": False,
                                    "messages": ollama_msgs + [
                                        {"role": "assistant", "content": content},
                                        {"role": "user", "content": f"Erreur de syntaxe ({ast_err}). Corrige et renvoie UNIQUEMENT un bloc ```python``` complet et valide."},
                                    ],
                                    "options": {"temperature": 0.0, "num_predict": eff_max_tokens},
                                },
                            )
                            if rep.status_code == 200:
                                fixed = strip_think_tags((rep.json().get("message") or {}).get("content") or "")
                                if fixed and check_python_syntax(fixed)[0]:
                                    content = fixed
        except HTTPException:
            abort_live_trace(sync_live_tid)
            raise
        except httpx.TimeoutException:
            abort_live_trace(sync_live_tid)
            raise HTTPException(status_code=504, detail=f"Timeout Ollama sur {used_model} (>420s).")
        except Exception as exc:
            abort_live_trace(sync_live_tid)
            raise HTTPException(status_code=503, detail=f"Erreur moteur local ({type(exc).__name__}).")

        # Garde-fous déterministes des skills (TVA finance, SKU ERP, JSON strict)
        content = apply_skill_guardrails(content, resolved_ag["skills"], user_input=prompt, label=resolved_ag["name"])
        tok_in = int(data.get("prompt_eval_count") or 0)
        tok_out = int(data.get("eval_count") or max(1, len(content) // 4))
        eval_ns = int(data.get("eval_duration") or 0)
        latency_ms = int((time.perf_counter() - t0) * 1000)
        tps = round(tok_out / (eval_ns / 1e9), 1) if eval_ns > 0 else round(tok_out / max(0.05, latency_ms / 1000.0), 1)

        _record_inbound_telemetry(
            db=db,
            tenant_id=key_obj.tenant_id,
            node_id=eco_agent_direct["key"],
            event_type="inbound_agent",
            latency_ms=latency_ms,
            tokens_in=tok_in,
            tokens_out=tok_out,
            tokens_per_sec=tps,
        )

        log_audit(
            db,
            f"api:{key_obj.label}",
            "INBOUND_AGENT_CALL",
            "ecosystem_agent",
            eco_agent_direct["key"],
            key_obj.tenant_id,
            status_code=200,
            latency_ms=latency_ms,
            detail=f"agent={eco_agent_direct['key']}, model={used_model}, tier={tier_id}",
        )
        m2_steps: List[Dict[str, Any]] = []
        m2i = 0
        # Toujours placer l'Orchestrateur en étape 0 (avant Web/RAG et l'agent spécialiste)
        m2_steps.append(
            make_trace_step(
                index=m2i,
                node_id="boss-router",
                label="Boss Orchestrateur",
                role="boss",
                model=str((boss_decision.get("boss_model") if boss_decision else None) or get_configured_orchestrator() or used_model),
                latency_ms=int(boss_decision.get("routing_ms") or 0) if boss_decision else 0,
                input_message=prompt,
                output_message=(
                    f"step: 1/1 | boss -> {eco_agent_direct['key']} [{used_model}] | reason: {boss_decision.get('reason') or 'semantic_route'}"
                    if boss_decision
                    else f"step: 1/1 | boss -> {eco_agent_direct['key']} [{used_model}] | reason: explicit_agent"
                ),
                handoff_label=(
                    "→ Web" if web_ctx else ("→ RAG" if rag_ctx else f"→ {resolved_ag['name']}")
                ),
            )
        )
        m2i += 1
        if web_ctx:
            m2_steps.append(
                make_trace_step(
                    index=m2i,
                    node_id="web-search",
                    label="Recherche Web temps réel",
                    role="web_search",
                    model="web-live",
                    latency_ms=0,
                    input_message=effective_prompt_m2,
                    output_message=web_ctx,
                    handoff_label="Contexte web transmis",
                )
            )
            m2i += 1
        if rag_ctx:
            m2_steps.append(
                make_trace_step(
                    index=m2i,
                    node_id="rag-search",
                    label="Salle d'archives (RAG)",
                    role="rag",
                    model="bge-m3",
                    latency_ms=0,
                    input_message=prompt,
                    output_message=rag_ctx,
                    handoff_label="Extraits RAG transmis",
                )
            )
            m2i += 1
        m2_agent_ms = max(0, latency_ms - (int(boss_decision.get("routing_ms") or 0) if boss_decision else 0))
        m2_steps.append(
            make_trace_step(
                index=m2i,
                node_id=eco_agent_direct["key"],
                label=resolved_ag["name"],
                role="agent",
                model=used_model,
                latency_ms=m2_agent_ms,
                tokens_in=tok_in,
                tokens_out=tok_out,
                tokens_per_sec=tps,
                input_message=f"{prompt}\n\n[Contexte injecté]\n{(web_ctx or rag_ctx)[:1500]}" if (web_ctx or rag_ctx) else prompt,
                output_message=content,
                handoff_label="Réponse finale",
            )
        )
        finish_live_trace(
            db,
            sync_live_tid,
            final_output=content,
            steps=m2_steps,
            chain_id=eco_agent_direct["key"],
            chain_name=f"Boss → {resolved_ag['name']}" if boss_decision else resolved_ag["name"],
            route_type="boss_to_agent" if boss_decision else "agent_direct",
            status="completed",
            total_latency_ms=latency_ms,
            total_tokens=tok_in + tok_out,
        )
        if not is_meta_task:
            await record_learned_routine(
                db,
                tenant_id=key_obj.tenant_id,
                prompt=prompt,
                kind="specialist",
                routed_to=eco_agent_direct["key"],
                precomputed_embedding=(routine_match.get("query_embedding") if routine_match else None),
            )
        model_label_out = (
            f"boss:{boss_decision['boss_model']}->{eco_agent_direct['key']}@{used_model}"
            if boss_decision
            else f"{eco_agent_direct['key']}@{used_model}"
        )
        if payload.stream:
            return _sse_single_response(
                content=content,
                model_id=model_label_out,
                prompt_tokens=tok_in,
                completion_tokens=tok_out,
            )

        resp_agent_obj: Dict[str, Any] = {
            "id": f"chatcmpl-{uuid.uuid4().hex[:16]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model_label_out,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": tok_in,
                "completion_tokens": tok_out,
                "total_tokens": tok_in + tok_out,
            },
        }
        if boss_decision:
            resp_agent_obj["nexus_orchestration"] = {
                "boss_model": boss_decision["boss_model"],
                "routed_to": eco_agent_direct["key"],
                "specialist_model": used_model,
                "routing_ms": boss_decision["routing_ms"],
                "reason": boss_decision.get("reason", ""),
                "tier": tier_id,
                **(
                    {"routine_memory": boss_decision["routine_memory"]}
                    if boss_decision.get("routine_memory")
                    else {}
                ),
            }
        return resp_agent_obj

    chains = (
        db.query(AgentChain)
        .filter(AgentChain.tenant_id == key_obj.tenant_id)
        .order_by(AgentChain.updated_at.desc())
        .all()
    )

    target_chain: Optional[AgentChain] = None
    if payload.model and chains:
        req_m = payload.model.strip().lower()
        for ch in chains:
            if ch.id.lower() == req_m or ch.name.lower() == req_m:
                target_chain = ch
                break
    if target_chain is None and chains:
        target_chain = _select_best_chain_for_prompt(chains, prompt)

    # Fast-Path : salutations / messages courts -> réponse directe en < 2 s sans RAG (sauf si stream=True)
    if _is_small_talk(prompt) and not payload.stream:
        reply_text, fast_model, tok = await _fast_chat_reply(prompt)
        latency_ms = int((time.perf_counter() - t0) * 1000)
        log_audit(
            db,
            f"api:{key_obj.label}",
            "INBOUND_API_CALL",
            "chain",
            "fast-path",
            key_obj.tenant_id,
            status_code=200,
            latency_ms=latency_ms,
            detail=f"Fast-Path /v1/chat/completions ({tok} tokens)",
        )
        finish_live_trace(
            db,
            sync_live_tid,
            final_output=reply_text,
            steps=[
                make_trace_step(
                    index=0,
                    node_id="fast-path",
                    label="Réponse Rapide (Fast-Path)",
                    role="boss",
                    model=fast_model,
                    latency_ms=latency_ms,
                    tokens_out=tok,
                    input_message=prompt,
                    output_message=reply_text,
                    handoff_label="Réponse directe",
                )
            ],
            chain_id="fast-path",
            chain_name=f"Fast-Path ({fast_model})",
            route_type="fast_path",
            status="completed",
            total_latency_ms=latency_ms,
            total_tokens=tok,
        )
        return {
            "id": f"chatcmpl-{uuid.uuid4().hex[:16]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": fast_model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": reply_text},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": max(1, tok // 3),
                "completion_tokens": max(1, tok - (tok // 3)),
                "total_tokens": max(1, tok),
            },
        }

    # Enrichit automatiquement avec la mémoire Obsidian / Clients (sauf tâches internes Open WebUI titre/tags)
    rag_ctx = ""
    tenant = db.query(Tenant).filter(Tenant.id == key_obj.tenant_id).first()
    if tenant and not is_meta_task:
        try:
            rag_res = await search_tenant_documents(tenant, prompt, top_k=4)
            hits = [h for h in (rag_res.get("hits") or []) if h.get("score", 0) >= 0.62]
            if hits:
                rag_ctx = "\n\n".join(f"[{h['source']}]\n{h['text']}" for h in hits)
        except Exception:
            pass

    # Si le client demande explicitement une chaîne Nexus OU le Boss a décidé `target == "chain"`
    matched_chain: Optional[AgentChain] = None
    if payload.nexus_chain_id and chains:
        for ch in chains:
            if ch.id == payload.nexus_chain_id:
                matched_chain = ch
                break
    if matched_chain is None and boss_decision is not None:
        if boss_decision.get("target") == "chain" and target_chain is not None:
            matched_chain = target_chain
        # Si le Boss a décidé "direct", on laisse matched_chain = None pour réponse directe par le Boss !
    elif matched_chain is None and is_meta_task:
        matched_chain = None
    elif matched_chain is None and payload.model:
        req_m = payload.model.strip().lower()
        for ch in chains:
            if ch.id.lower() == req_m or ch.name.lower() == req_m:
                matched_chain = ch
                break
        if matched_chain is None and req_m in ("nexus", "nexus-auto", "auto") and target_chain is not None and not payload.stream:
            matched_chain = target_chain
    elif matched_chain is None and target_chain is not None and not payload.stream:
        matched_chain = target_chain

    dynamic_res: Optional[Dict[str, Any]] = None
    if matched_chain is not None:
        boss_ref_ch = (boss_decision.get("boss_model") if boss_decision else None) or (get_configured_orchestrator() or "").strip()
        dispatched_chain_prompt = await correct_prompt_for_dispatch(
            prompt,
            boss_decision=boss_decision,
            boss_model=boss_ref_ch,
        )
        enriched_prompt = (
            f"{dispatched_chain_prompt}\n\nContexte Salle d'archives :\n{rag_ctx}" if rag_ctx else dispatched_chain_prompt
        )
        if sync_live_tid:
            update_live_trace(
                sync_live_tid,
                chain_id=matched_chain.id,
                chain_name=matched_chain.name,
                route_type="multi_agent_chain",
                steps=(
                    [
                        make_trace_step(
                            index=0,
                            node_id="boss-router",
                            label="Boss Orchestrateur",
                            role="boss",
                            model=str(boss_decision.get("boss_model") or ""),
                            latency_ms=int(boss_decision.get("routing_ms") or 0),
                            status="ok",
                            input_message=prompt,
                            output_message=f"Route choisie : {matched_chain.name}",
                            handoff_label=f"→ {matched_chain.name}",
                        )
                    ]
                    if boss_decision
                    else []
                ),
            )
        async with vram_coordinator.acquire(matched_chain.id, boss_ref_ch, force_exclusive=True):
            result = await execute_chain_real(
                db=db,
                chain=matched_chain,
                user_input=enriched_prompt,
                max_tokens=eff_max_tokens,
                live_trace_id=sync_live_tid,
            )
        raw_chain_out = result.get("final_output") or ""
        content = await translate_output_from_english_via_boss(
            raw_chain_out,
            prompt,
            boss_model=boss_ref_ch,
        )
        total_tokens = int(result.get("total_tokens") or 0)
        used_model = (
            f"boss:{boss_decision['boss_model']}->{matched_chain.id}"
            if boss_decision
            else matched_chain.id
        )
        ok_status = result.get("run_status") == "completed"
        if payload.stream:
            return _sse_single_response(
                content=content,
                model_id=used_model,
                prompt_tokens=max(1, total_tokens // 3),
                completion_tokens=max(1, total_tokens - (total_tokens // 3)),
            )
    elif boss_decision is not None and boss_decision.get("target") == "chain":
        # Mode tableau n8n autonome : l'Orchestrateur génère dynamiquement la colonne d'agents + outils ciblés
        client_sys_dyn = _extract_client_system_context(normalized_msgs) if not is_meta_task else ""
        boss_ref_dyn = (boss_decision.get("boss_model") if boss_decision else None) or (get_configured_orchestrator() or "").strip()
        dispatched_dyn_prompt = await correct_prompt_for_dispatch(
            prompt,
            boss_decision=boss_decision,
            boss_model=boss_ref_dyn,
        )
        dyn_plan = await build_dynamic_agent_plan(
            prompt=dispatched_dyn_prompt,
            tier_id=active_tier_id,
            boss_decision=boss_decision,
            routine_match=routine_match,
        )
        dynamic_res = await execute_dynamic_plan(
            plan=dyn_plan,
            user_input=dispatched_dyn_prompt,
            tenant=tenant,
            client_sys_ctx=client_sys_dyn,
            max_tokens=eff_max_tokens,
            live_trace_id=sync_live_tid,
        )
        raw_dyn_out = dynamic_res.get("final_output") or ""
        content = await translate_output_from_english_via_boss(
            raw_dyn_out,
            prompt,
            boss_model=boss_ref_dyn,
        )
        total_tokens = int(dynamic_res.get("total_tokens") or 0)
        used_model = f"boss:{boss_decision['boss_model']}->dynamic-plan"
        ok_status = dynamic_res.get("run_status") == "completed"
        if payload.stream:
            return _sse_single_response(
                content=content,
                model_id=used_model,
                prompt_tokens=max(1, total_tokens // 3),
                completion_tokens=max(1, total_tokens - (total_tokens // 3)),
            )
    else:
        # Mode Assistant Nexus direct (multi-tours avec mémoire complète + streaming SSE compatible VS Code)
        if not is_meta_task:
            sync_memory_from_messages(key_obj.tenant_id, normalized_msgs)
        mem_block_m3, _ = format_memory_prompt_block(key_obj.tenant_id) if not is_meta_task else ("", 0)
        client_sys_m3 = _extract_client_system_context(normalized_msgs) if not is_meta_task else ""
        sys_prompt = (
            "Tu es Nexus, un assistant IA local précis, utile et concis qui répond en français.\n"
            "Règles :\n"
            "- Réponds directement à la question de l'utilisateur en tenant compte de tout l'historique de la conversation et de sa mémoire persistante ci-dessous.\n"
            "- Pour un calcul ou un problème logique, fais d'abord les étapes intermédiaires puis donne le résultat final exact.\n"
            "- Si des documents de la Salle d'archives sont fournis ci-dessous et répondent à la question, utilise-les exactement.\n"
            "- Si la question porte sur une entreprise ou un client absent des documents, dis simplement que tu n'as pas l'information.\n"
            "- Ne révèle jamais de clés API ni de secrets."
        ) + mem_block_m3 + client_sys_m3
        if rag_ctx:
            sys_prompt += f"\n\nDocuments pertinents de la Salle d'archives :\n{rag_ctx}"

        used_model = (
            payload.model.strip()
            if payload.model and ":" in payload.model
            else (
                (boss_decision.get("boss_model") if boss_decision else None)
                or get_configured_orchestrator()
                or "qwen3.5:4b"
            )
        )
        ollama_messages = [{"role": "system", "content": sys_prompt}] + [
            {"role": m["role"], "content": m["content"]}
            for m in normalized_msgs
            if m["role"] in ("user", "assistant") and m["content"]
        ]

        boss_ref_m3 = (boss_decision.get("boss_model") if boss_decision else None) or (get_configured_orchestrator() or "").strip()

        # Streaming SSE réel compatible OpenAI (requis par Open WebUI / VS Code / Continue / Cline / Cursor)
        if payload.stream:
            cid = f"chatcmpl-{uuid.uuid4().hex[:16]}"
            created = int(time.time())

            async def _stream_sse():
                collected: List[str] = []
                s_tok_in = 0
                s_tok_out = 0
                finished_ok = False
                try:
                    async with vram_coordinator.acquire(used_model, boss_ref_m3):
                        async with httpx.AsyncClient(timeout=120.0, verify=False, trust_env=False) as client:
                            async with client.stream(
                                "POST",
                                "http://127.0.0.1:11434/api/chat",
                                json={
                                    "model": used_model,
                                    "messages": ollama_messages,
                                    "stream": True,
                                    "think": False,
                                    "options": {
                                        "temperature": payload.temperature if payload.temperature is not None else 0.2,
                                        "num_predict": eff_max_tokens,
                                        "num_ctx": _compute_ollama_num_ctx(ollama_messages, model=used_model),
                                    },
                                },
                            ) as resp:
                                async for line in resp.aiter_lines():
                                    if not line:
                                        continue
                                    try:
                                        ev = json.loads(line)
                                    except Exception:
                                        continue
                                    tok_txt = (ev.get("message") or {}).get("content") or ""
                                    done = bool(ev.get("done"))
                                    if tok_txt:
                                        collected.append(tok_txt)
                                        chunk = {
                                            "id": cid,
                                            "object": "chat.completion.chunk",
                                            "created": created,
                                            "model": used_model,
                                            "choices": [{"index": 0, "delta": {"content": tok_txt}, "finish_reason": None}],
                                        }
                                        yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
                                    if done:
                                        s_tok_in = int(ev.get("prompt_eval_count") or 0)
                                        s_tok_out = int(ev.get("eval_count") or 0)
                                        fin = {
                                            "id": cid,
                                            "object": "chat.completion.chunk",
                                            "created": created,
                                            "model": used_model,
                                            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                                            "usage": {
                                                "prompt_tokens": s_tok_in,
                                                "completion_tokens": s_tok_out,
                                                "total_tokens": s_tok_in + s_tok_out,
                                            },
                                        }
                                        yield f"data: {json.dumps(fin, ensure_ascii=False)}\n\n"
                                        yield "data: [DONE]\n\n"
                                        finished_ok = True
                    if sync_live_tid and not is_meta_task:
                        full_s = "".join(collected)
                        s_ms = int((time.perf_counter() - t0) * 1000)
                        with SessionLocal() as sdb:
                            finish_live_trace(
                                sdb,
                                sync_live_tid,
                                final_output=full_s,
                                steps=[
                                    make_trace_step(
                                        index=0,
                                        node_id="boss-direct",
                                        label="Réponse Directe Nexus",
                                        role="agent",
                                        model=used_model,
                                        latency_ms=s_ms,
                                        tokens_in=s_tok_in,
                                        tokens_out=s_tok_out,
                                        input_message=prompt,
                                        output_message=full_s,
                                        handoff_label="Réponse finale",
                                    )
                                ],
                                chain_id="direct",
                                chain_name=f"Boss Direct ({used_model})",
                                route_type="boss_direct",
                                status="completed" if finished_ok else "failed",
                                total_latency_ms=s_ms,
                                total_tokens=s_tok_in + s_tok_out,
                            )
                finally:
                    if sync_live_tid and not finished_ok:
                        abort_live_trace(sync_live_tid)

            return StreamingResponse(
                _stream_sse(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        content = ""
        total_tokens = 0
        ok_status = True
        async with vram_coordinator.acquire(used_model, boss_ref_m3):
            async with httpx.AsyncClient(timeout=90.0, verify=False, trust_env=False) as client:
                r = await client.post(
                    "http://127.0.0.1:11434/api/chat",
                    json={
                        "model": used_model,
                        "messages": ollama_messages,
                        "stream": False,
                        "think": False,
                        "options": {
                            "temperature": payload.temperature if payload.temperature is not None else 0.2,
                            "num_predict": eff_max_tokens,
                            "num_ctx": _compute_ollama_num_ctx(ollama_messages, model=used_model),
                        },
                    },
                )
                if r.status_code == 200:
                    data = r.json()
                    msg_obj = data.get("message") or {}
                    content = (msg_obj.get("content") or msg_obj.get("thinking") or "").strip()
                    total_tokens = int(data.get("prompt_eval_count") or 0) + int(data.get("eval_count") or 0)
                else:
                    ok_status = False
                    content = f"Erreur modèle local (HTTP {r.status_code})."

    latency_ms = int((time.perf_counter() - t0) * 1000)

    log_audit(
        db,
        f"api:{key_obj.label}",
        "INBOUND_API_CALL",
        "chain",
        used_model,
        key_obj.tenant_id,
        status_code=200 if ok_status else 502,
        latency_ms=latency_ms,
        detail=f"Appel /v1/chat/completions → {used_model} ({total_tokens} tokens)",
    )
    if dynamic_res is not None:
        finish_live_trace(
            db,
            sync_live_tid,
            final_output=content,
            steps=dynamic_res.get("steps") or [],
            chain_id="dynamic-plan",
            chain_name=f"Autonome : {dynamic_res.get('plan_title') or 'Plan'}",
            route_type="dynamic_plan",
            status="completed" if ok_status else "failed",
            total_latency_ms=latency_ms,
            total_tokens=total_tokens,
        )
        if ok_status:
            plan_obj = dynamic_res.get("plan") or {}
            used_t = [
                t
                for s in (plan_obj.get("steps") or [])
                for t in list(s.get("tools") or []) + list(s.get("requested_tools") or [])
            ]
            await record_learned_routine(
                db,
                tenant_id=key_obj.tenant_id,
                prompt=prompt,
                kind="dynamic_plan",
                routed_to="chain",
                plan_steps=plan_obj.get("steps") or [],
                tools_used=used_t,
                precomputed_embedding=(routine_match.get("query_embedding") if routine_match else None),
            )
    elif matched_chain is not None:
        m3_steps = build_steps_from_chain_result(
            user_input=prompt,
            chain_result=result,
            boss_decision=boss_decision,
            chain_name=matched_chain.name,
        )
        finish_live_trace(
            db,
            sync_live_tid,
            final_output=content,
            steps=m3_steps,
            chain_id=matched_chain.id,
            chain_name=matched_chain.name,
            route_type="multi_agent_chain",
            status="completed" if ok_status else "failed",
            total_latency_ms=latency_ms,
            total_tokens=total_tokens,
        )
    elif not is_meta_task:
        m3_direct_steps: List[Dict[str, Any]] = []
        d_i = 0
        # Toujours placer l'Orchestrateur en étape 0 (avant RAG et modèle) pour un graphe cohérent
        m3_direct_steps.append(
            make_trace_step(
                index=d_i,
                node_id="boss-router",
                label="Boss Orchestrateur",
                role="boss",
                model=str((boss_decision.get("boss_model") if boss_decision else None) or used_model),
                latency_ms=int(boss_decision.get("routing_ms") or 0) if boss_decision else 0,
                input_message=prompt,
                output_message=(
                    f"route: direct | model: {used_model} | reason: {boss_decision.get('reason') or 'direct'}"
                    if boss_decision
                    else f"route: direct | model: {used_model} | reason: explicit_model"
                ),
                handoff_label="→ RAG" if rag_ctx else "→ Direct",
            )
        )
        d_i += 1
        if rag_ctx:
            m3_direct_steps.append(
                make_trace_step(
                    index=d_i,
                    node_id="rag-search",
                    label="Salle d'archives (RAG)",
                    role="rag",
                    model="bge-m3",
                    latency_ms=0,
                    input_message=prompt,
                    output_message=rag_ctx,
                    handoff_label="Extraits RAG transmis",
                )
            )
            d_i += 1
        m3_direct_steps.append(
            make_trace_step(
                index=d_i,
                node_id="boss-direct",
                label="Réponse Directe Nexus",
                role="agent",
                model=used_model,
                latency_ms=max(0, latency_ms - (int(boss_decision.get("routing_ms") or 0) if boss_decision else 0)),
                tokens_out=total_tokens,
                status="ok" if ok_status else "error",
                input_message=f"{prompt}\n\n[Extraits RAG]\n{rag_ctx[:1500]}" if rag_ctx else prompt,
                output_message=content,
                handoff_label="Réponse finale",
            )
        )
        finish_live_trace(
            db,
            sync_live_tid,
            final_output=content,
            steps=m3_direct_steps,
            chain_id="direct",
            chain_name=f"Boss Direct ({used_model})",
            route_type="boss_direct",
            status="completed" if ok_status else "failed",
            total_latency_ms=latency_ms,
            total_tokens=total_tokens,
        )
        if ok_status and content and is_static_cache_eligible(prompt, has_tools=False):
            await record_learned_routine(
                db,
                tenant_id=key_obj.tenant_id,
                prompt=prompt,
                kind="static_qa",
                routed_to="direct",
                cached_reply=content,
                precomputed_embedding=(routine_match.get("query_embedding") if routine_match else None),
            )
    else:
        abort_live_trace(sync_live_tid)

    resp_final: Dict[str, Any] = {
        "id": f"chatcmpl-{uuid.uuid4().hex[:16]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": used_model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": max(1, total_tokens // 3),
            "completion_tokens": max(1, total_tokens - (total_tokens // 3)),
            "total_tokens": max(1, total_tokens),
        },
    }
    if boss_decision:
        orch_payload: Dict[str, Any] = {
            "boss_model": boss_decision["boss_model"],
            "routed_to": "chain" if (matched_chain is not None or dynamic_res is not None) else "direct",
            "chain_id": (
                matched_chain.id
                if matched_chain is not None
                else ("dynamic-plan" if dynamic_res is not None else None)
            ),
            "routing_ms": boss_decision["routing_ms"],
            "reason": boss_decision.get("reason", ""),
            "tier": active_tier_id,
        }
        if dynamic_res is not None:
            orch_payload["plan"] = {
                "brief": (dynamic_res.get("plan") or {}).get("brief"),
                "steps": [
                    {
                        "agent_key": s.get("agent_key"),
                        "label": s.get("label"),
                        "model": s.get("model"),
                        "objective": s.get("objective"),
                        "next_agent": s.get("next_agent"),
                        "status": s.get("status"),
                    }
                    for s in ((dynamic_res.get("plan") or {}).get("steps") or [])
                ],
            }
        if boss_decision.get("routine_memory"):
            orch_payload["routine_memory"] = boss_decision["routine_memory"]
        resp_final["nexus_orchestration"] = orch_payload
    return resp_final


class OpenAIResponsesRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    model: Optional[str] = "nexus"
    input: Union[str, List[Any], None] = ""
    instructions: Optional[str] = None
    tools: Optional[List[Dict[str, Any]]] = None
    tool_choice: Optional[Any] = None
    temperature: Optional[float] = 0.2
    max_output_tokens: Optional[int] = None
    stream: Optional[bool] = False


def _convert_responses_input_to_messages(
    inp: Union[str, List[Any], None],
    instructions: Optional[str] = None,
) -> List[ChatMessage]:
    msgs: List[ChatMessage] = []
    if instructions and instructions.strip():
        msgs.append(ChatMessage(role="system", content=instructions.strip()))
    if isinstance(inp, str):
        if inp.strip():
            msgs.append(ChatMessage(role="user", content=inp))
        return msgs
    if isinstance(inp, list):
        for item in inp:
            if isinstance(item, str):
                msgs.append(ChatMessage(role="user", content=item))
                continue
            if not isinstance(item, dict):
                continue
            itype = item.get("type")
            if itype == "function_call":
                call_id = str(item.get("call_id") or item.get("id") or f"call_{uuid.uuid4().hex[:12]}")
                msgs.append(ChatMessage(
                    role="assistant",
                    content="",
                    tool_calls=[{
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": str(item.get("name") or ""),
                            "arguments": item.get("arguments") if isinstance(item.get("arguments"), str) else json.dumps(item.get("arguments") or {}, ensure_ascii=False),
                        },
                    }],
                ))
            elif itype == "function_call_output":
                msgs.append(ChatMessage(
                    role="tool",
                    content=str(item.get("output") or ""),
                    tool_call_id=str(item.get("call_id") or ""),
                ))
            else:
                role = str(item.get("role") or "user")
                msgs.append(ChatMessage(role=role, content=item.get("content", "")))
    return msgs


def _convert_responses_tools(tools: Optional[List[Dict[str, Any]]]) -> Optional[List[Dict[str, Any]]]:
    if not tools:
        return None
    out: List[Dict[str, Any]] = []
    for t in tools:
        if not isinstance(t, dict):
            continue
        if t.get("type") == "function" and "function" in t:
            out.append(t)
        elif t.get("type") == "function" and t.get("name"):
            out.append({
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description") or "",
                    "parameters": t.get("parameters") or {"type": "object", "properties": {}},
                },
            })
    return out or None


@router.post("/v1/responses", summary="Passerelle OpenAI Responses API (/v1/responses — Codex / VS Code / SDK OpenAI)")
async def openai_responses_api(
    payload: OpenAIResponsesRequest,
    authorization: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None, alias="x-api-key"),
    api_key: Optional[str] = Header(default=None, alias="api-key"),
    db: Session = Depends(get_db),
):
    msgs = _convert_responses_input_to_messages(payload.input, payload.instructions)
    if not msgs:
        msgs = [ChatMessage(role="user", content="")]
    chat_payload = ChatCompletionRequest(
        model=payload.model or "nexus",
        messages=msgs,
        temperature=payload.temperature,
        max_tokens=payload.max_output_tokens,
        stream=False,
        tools=_convert_responses_tools(payload.tools),
        tool_choice=payload.tool_choice,
    )
    chat_res = await openai_chat_completions(
        payload=chat_payload,
        authorization=authorization,
        x_api_key=x_api_key,
        api_key=api_key,
        db=db,
    )
    # Normalise en objet OpenAI Responses API
    resp_id = f"resp_{uuid.uuid4().hex[:20]}"
    created = int(time.time())
    model_used = str(chat_res.get("model") or payload.model or "nexus")
    choice = (chat_res.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    text_out = str(msg.get("content") or "")
    tool_calls = msg.get("tool_calls") or []
    usage_in = chat_res.get("usage") or {}
    usage_out = {
        "input_tokens": int(usage_in.get("prompt_tokens") or 0),
        "output_tokens": int(usage_in.get("completion_tokens") or 0),
        "total_tokens": int(usage_in.get("total_tokens") or 0),
    }

    output_items: List[Dict[str, Any]] = []
    if text_out or not tool_calls:
        output_items.append({
            "id": f"msg_{uuid.uuid4().hex[:16]}",
            "type": "message",
            "status": "completed",
            "role": "assistant",
            "content": [{"type": "output_text", "text": text_out, "annotations": []}],
        })
    for tc in tool_calls:
        fn = tc.get("function") or {}
        output_items.append({
            "id": f"fc_{uuid.uuid4().hex[:16]}",
            "type": "function_call",
            "status": "completed",
            "call_id": tc.get("id") or f"call_{uuid.uuid4().hex[:12]}",
            "name": fn.get("name") or "",
            "arguments": fn.get("arguments") if isinstance(fn.get("arguments"), str) else json.dumps(fn.get("arguments") or {}, ensure_ascii=False),
        })

    response_obj: Dict[str, Any] = {
        "id": resp_id,
        "object": "response",
        "created_at": created,
        "status": "completed",
        "model": model_used,
        "output": output_items,
        "output_text": text_out,
        "usage": usage_out,
    }

    if payload.stream:
        async def _resp_sse():
            in_prog = {**response_obj, "status": "in_progress", "output": []}
            yield f"event: response.created\ndata: {json.dumps({'type': 'response.created', 'response': in_prog}, ensure_ascii=False)}\n\n"
            for idx, item in enumerate(output_items):
                if item["type"] == "message":
                    yield f"event: response.output_item.added\ndata: {json.dumps({'type': 'response.output_item.added', 'output_index': idx, 'item': item}, ensure_ascii=False)}\n\n"
                    if text_out:
                        yield f"event: response.output_text.delta\ndata: {json.dumps({'type': 'response.output_text.delta', 'item_id': item['id'], 'output_index': idx, 'content_index': 0, 'delta': text_out}, ensure_ascii=False)}\n\n"
                    yield f"event: response.output_text.done\ndata: {json.dumps({'type': 'response.output_text.done', 'item_id': item['id'], 'output_index': idx, 'content_index': 0, 'text': text_out}, ensure_ascii=False)}\n\n"
                    yield f"event: response.output_item.done\ndata: {json.dumps({'type': 'response.output_item.done', 'output_index': idx, 'item': item}, ensure_ascii=False)}\n\n"
                else:
                    yield f"event: response.output_item.added\ndata: {json.dumps({'type': 'response.output_item.added', 'output_index': idx, 'item': item}, ensure_ascii=False)}\n\n"
                    yield f"event: response.output_item.done\ndata: {json.dumps({'type': 'response.output_item.done', 'output_index': idx, 'item': item}, ensure_ascii=False)}\n\n"
            yield f"event: response.completed\ndata: {json.dumps({'type': 'response.completed', 'response': response_obj}, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            _resp_sse(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return response_obj
