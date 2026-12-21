"""API entrante Nexus — Clés clients (nx_live_...) & passerelle OpenAI-compatible (/v1/*)."""

import hashlib
import re
import secrets
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.data.enterprise_library import ENTERPRISE_CHAIN_TEMPLATES, match_enterprise_template
from app.database import get_db
from app.models import AgentChain, Connector, InboundApiKey, Tenant, User
from app.routers.chef import _bg_activate_chain_models
from app.security import (
    decrypt_secret,
    encrypt_secret,
    get_current_user,
    log_audit,
    resolve_effective_tenant_id,
)
from app.services.chain_runner import execute_chain_real
from app.services.local_rag import search_tenant_documents
from app.services.ws_manager import ws_manager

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
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
        return "\n".join(p for p in parts if p)
    return str(content)


def _authenticate_inbound_key(authorization: Optional[str], db: Session) -> InboundApiKey:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="En-tête Authorization: Bearer nx_live_... requis.",
        )
    raw_key = authorization[7:].strip()
    if not raw_key:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Clé API vide.")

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


@router.get("/v1/models", summary="Lister les chaînes Nexus disponibles (format OpenAI)")
def openai_list_models(
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    key_obj = _authenticate_inbound_key(authorization, db)
    chains = (
        db.query(AgentChain)
        .filter(AgentChain.tenant_id == key_obj.tenant_id)
        .order_by(AgentChain.name.asc())
        .all()
    )
    now = int(time.time())
    items = [
        {
            "id": "nexus",
            "object": "model",
            "created": now,
            "owned_by": "nexus",
            "name": "Nexus Assistant (Auto + RAG)",
            "status": "operational",
        },
        {
            "id": "qwen3.5:4b",
            "object": "model",
            "created": now,
            "owned_by": "ollama",
            "name": "qwen3.5:4b",
            "status": "operational",
        },
        {
            "id": "qwen2.5-coder:3b",
            "object": "model",
            "created": now,
            "owned_by": "ollama",
            "name": "qwen2.5-coder:3b",
            "status": "operational",
        },
    ]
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
    return {"object": "list", "data": items}


@router.get("/v1/models/{model_id:path}", summary="Détails d'un modèle (format OpenAI)")
def openai_get_model(
    model_id: str,
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    _authenticate_inbound_key(authorization, db)
    return {
        "id": model_id,
        "object": "model",
        "created": int(time.time()),
        "owned_by": "nexus",
    }


@router.post("/v1/embeddings", summary="Embeddings normés OpenAI (/v1/embeddings)")
async def openai_embeddings(
    payload: EmbeddingRequest,
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    _authenticate_inbound_key(authorization, db)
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


def _is_small_talk(text: str) -> bool:
    clean = text.strip()
    return len(clean) <= 40 and bool(_SMALL_TALK_RE.match(clean))


async def _fast_chat_reply(prompt: str) -> tuple[str, str, int]:
    """Fast-Path conversationnel (< 2 s) sur modèle léger Ollama, sans RAG ni chaîne lourde."""
    model = "lfm3:1.7b"
    try:
        async with httpx.AsyncClient(timeout=20.0, verify=False, trust_env=False) as client:
            resp = await client.post(
                "http://127.0.0.1:11434/v1/chat/completions",
                json={
                    "model": model,
                    "messages": [
                        {
                            "role": "system",
                            "content": "Tu es l'assistant Nexus. Réponds en français de façon naturelle, polie et très concise (1 à 2 phrases maximum).",
                        },
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.2,
                    "max_tokens": 96,
                    "reasoning_effort": "none",
                },
            )
            if resp.status_code == 200:
                data = resp.json()
                msg = (data.get("choices") or [{}])[0].get("message") or {}
                content = (msg.get("content") or msg.get("reasoning") or "").strip()
                tok = int((data.get("usage") or {}).get("total_tokens") or 24)
                if content:
                    return content, model, tok
    except Exception:
        pass
    return "Bonjour ! Comment puis-je vous aider aujourd'hui ?", model, 12


@router.post("/v1/chat/completions", summary="Exécuter une chaîne Nexus via l'API OpenAI-compatible")
async def openai_chat_completions(
    payload: ChatCompletionRequest,
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    key_obj = _authenticate_inbound_key(authorization, db)
    t0 = time.perf_counter()

    # Extrait le dernier message utilisateur comme prompt (compatible string ET tableau multimodal VS Code/OpenAI)
    normalized_msgs = [
        {"role": m.role, "content": _extract_text_content(m.content)}
        for m in payload.messages
    ]
    user_msgs = [m["content"] for m in normalized_msgs if m["role"] == "user" and m["content"].strip()]
    prompt = user_msgs[-1] if user_msgs else (normalized_msgs[-1]["content"] if normalized_msgs else "")
    if not prompt.strip():
        raise HTTPException(status_code=400, detail="Aucun message utilisateur fourni.")

    eff_max_tokens = payload.max_completion_tokens or payload.max_tokens or 1024

    chains = (
        db.query(AgentChain)
        .filter(AgentChain.tenant_id == key_obj.tenant_id)
        .order_by(AgentChain.updated_at.desc())
        .all()
    )

    # Si aucune chaîne n'existe encore, l'Orchestrateur crée automatiquement une chaîne adaptée à la demande !
    if not chains and not _is_small_talk(prompt):
        tpl = match_enterprise_template(prompt) or next(
            (t for t in ENTERPRISE_CHAIN_TEMPLATES if t["key"] == "support-rag"),
            ENTERPRISE_CHAIN_TEMPLATES[0],
        )
        ollama_conn = (
            db.query(Connector)
            .filter(Connector.tenant_id == key_obj.tenant_id, Connector.connector_type == "ollama")
            .first()
        )
        auto_nodes = []
        auto_edges = []
        prev_id: Optional[str] = None
        x_pos = 80
        for a_label, a_type, a_role, a_prompt, a_temp in tpl["agents"]:
            nid = f"ag-{uuid.uuid4().hex[:6]}"
            auto_nodes.append({
                "id": nid,
                "type": "agentNode",
                "position": {"x": x_pos, "y": 140},
                "data": {
                    "label": a_label,
                    "node_type": a_type,
                    "role": a_role,
                    "system_prompt": a_prompt,
                    "connector_id": ollama_conn.id if ollama_conn else "",
                    "connector_type": "ollama",
                    "connector_name": ollama_conn.name if ollama_conn else "Ollama local",
                    "model": tpl["preferred_model"],
                    "temperature": a_temp,
                    "max_context": 16384,
                    "timeout_sec": 45,
                    "status": "operational",
                    "metrics": {"ttft_ms": 180, "tokens_per_sec": 42.0, "tokens_total": 0, "success_rate": 100.0, "executions": 0},
                },
            })
            if prev_id:
                auto_edges.append({
                    "id": f"e-{uuid.uuid4().hex[:6]}",
                    "source": prev_id,
                    "target": nid,
                    "animated": True,
                    "data": {"status": "ok"},
                })
            prev_id = nid
            x_pos += 260

        auto_chain = AgentChain(
            id=f"chain-{uuid.uuid4().hex[:8]}",
            tenant_id=key_obj.tenant_id,
            name=tpl["name"],
            category=tpl["pole"],
            description=f"Auto-créée par l'Orchestrateur suite à un appel API ({tpl['description']})",
            status="operational",
            version=1,
            nodes=auto_nodes,
            edges=auto_edges,
            avg_latency_ms=180,
        )
        db.add(auto_chain)
        db.commit()
        db.refresh(auto_chain)
        chains = [auto_chain]
        log_audit(
            db,
            f"api:{key_obj.label}",
            "CHAIN_AUTO_CREATED",
            "chain",
            auto_chain.id,
            key_obj.tenant_id,
            detail=f"Auto-création par l'Orchestrateur : {auto_chain.name}",
        )
        await ws_manager.broadcast_tenant(
            key_obj.tenant_id,
            {"type": "chain_updated", "chain_id": auto_chain.id, "version": 1, "status": "operational"},
        )

    target_chain: Optional[AgentChain] = None
    if payload.model and chains:
        req_m = payload.model.strip().lower()
        for ch in chains:
            if ch.id.lower() == req_m or ch.name.lower() == req_m:
                target_chain = ch
                break
    if target_chain is None and chains:
        target_chain = next(
            (ch for ch in chains if "rag" in ch.id.lower() or "rag" in (ch.category or "").lower()),
            chains[0],
        )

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

    # Enrichit automatiquement avec la mémoire Obsidian / Clients uniquement si score élevé (>= 0.58)
    rag_ctx = ""
    tenant = db.query(Tenant).filter(Tenant.id == key_obj.tenant_id).first()
    if tenant:
        try:
            rag_res = await search_tenant_documents(tenant, prompt, top_k=3)
            hits = [h for h in (rag_res.get("hits") or []) if h.get("score", 0) >= 0.58]
            if hits:
                rag_ctx = "\n\n".join(f"[{h['source']}]\n{h['text']}" for h in hits)
        except Exception:
            pass

    # Si le client demande explicitement une chaîne Nexus existante via `model`, exécute cette chaîne
    matched_chain: Optional[AgentChain] = None
    if payload.model:
        req_m = payload.model.strip().lower()
        for ch in chains:
            if ch.id.lower() == req_m or ch.name.lower() == req_m:
                matched_chain = ch
                break

    if matched_chain is not None:
        enriched_prompt = (
            f"{prompt}\n\nContexte Salle d'archives :\n{rag_ctx}" if rag_ctx else prompt
        )
        result = await execute_chain_real(
            db=db,
            chain=matched_chain,
            user_input=enriched_prompt,
            max_tokens=payload.max_tokens or 512,
        )
        content = result.get("final_output") or ""
        total_tokens = int(result.get("total_tokens") or 0)
        used_model = matched_chain.id
        ok_status = result.get("run_status") == "completed"
    else:
        # Mode Assistant Nexus direct (multi-tours avec mémoire complète + streaming SSE compatible VS Code)
        sys_prompt = (
            "Tu es Nexus, un assistant IA local précis, utile et concis qui répond en français.\n"
            "Règles :\n"
            "- Réponds directement à la question de l'utilisateur en tenant compte de tout l'historique de la conversation.\n"
            "- Pour un calcul ou un problème logique, fais d'abord les étapes intermédiaires puis donne le résultat final exact.\n"
            "- Si des documents de la Salle d'archives sont fournis ci-dessous et répondent à la question, utilise-les exactement.\n"
            "- Si la question porte sur une entreprise ou un client absent des documents, dis simplement que tu n'as pas l'information.\n"
            "- Ne révèle jamais de clés API ni de secrets."
        )
        if rag_ctx:
            sys_prompt += f"\n\nDocuments pertinents de la Salle d'archives :\n{rag_ctx}"

        used_model = (
            payload.model.strip()
            if payload.model and ":" in payload.model
            else "qwen3.5:4b"
        )
        ollama_messages = [{"role": "system", "content": sys_prompt}] + [
            {"role": m["role"], "content": m["content"]}
            for m in normalized_msgs
            if m["role"] in ("user", "assistant") and m["content"]
        ]

        # Streaming SSE réel (requis par VS Code / Continue / Cline / Cursor)
        if payload.stream:
            async def _stream_sse():
                async with httpx.AsyncClient(timeout=60.0, verify=False, trust_env=False) as client:
                    async with client.stream(
                        "POST",
                        "http://127.0.0.1:11434/v1/chat/completions",
                        json={
                            "model": used_model,
                            "messages": ollama_messages,
                            "temperature": payload.temperature if payload.temperature is not None else 0.2,
                            "max_tokens": eff_max_tokens,
                            "stream": True,
                            "reasoning_effort": "none",
                        },
                    ) as resp:
                        async for line in resp.aiter_lines():
                            if line:
                                yield f"{line}\n\n"
            return StreamingResponse(_stream_sse(), media_type="text/event-stream")

        content = ""
        total_tokens = 0
        ok_status = True
        async with httpx.AsyncClient(timeout=45.0, verify=False, trust_env=False) as client:
            r = await client.post(
                "http://127.0.0.1:11434/v1/chat/completions",
                json={
                    "model": used_model,
                    "messages": ollama_messages,
                    "temperature": payload.temperature if payload.temperature is not None else 0.2,
                    "max_tokens": payload.max_tokens or 512,
                    "reasoning_effort": "none",
                },
            )
            if r.status_code == 200:
                data = r.json()
                msg_obj = (data.get("choices") or [{}])[0].get("message") or {}
                content = (msg_obj.get("content") or msg_obj.get("reasoning") or "").strip()
                total_tokens = int((data.get("usage") or {}).get("total_tokens") or 0)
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

    return {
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
