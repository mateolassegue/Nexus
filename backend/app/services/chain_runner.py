"""Moteur d'exécution réel bout-en-bout d'une chaîne d'agents IA (DAG).

Exécute les nœuds dans l'ordre topologique :
- `input_nas` : injecte la requête utilisateur (non journalisée).
- `rag` : recherche sémantique réelle (embeddings locaux / Qdrant) sur les docs NAS du tenant.
- `agent` / `tool` : appel HTTP réel `/v1/chat/completions` sur le connecteur branché (Ollama, llama.cpp, vLLM, LiteLLM).
- `output` : agrège le résultat final.

Confidentialité : aucun contenu brut de prompt/réponse n'est écrit dans TelemetryEvent ni AuditLog.
"""

from collections import deque
import copy
from datetime import datetime, timezone
import time
from typing import Any, Dict, List, Optional
import httpx
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AgentChain, Connector, TelemetryEvent, Tenant
from app.security import decrypt_secret
from app.services.ai_connector import validate_connector_url
from app.services.diagnostics import recompute_chain_health, record_incident, resolve_node_incidents
from app.services.local_rag import search_tenant_documents
from app.services.prompt_trace import make_trace_step, update_live_trace
from app.services.resource_manager import estimate_model_size_gb, get_configured_orchestrator
from app.services.skill_guardrails import apply_skill_guardrails, check_python_syntax, strip_think_tags
from app.services.ws_manager import ws_manager

_settings = get_settings()


def _is_active_boss(model_name: str) -> bool:
    """Retourne True si `model_name` correspond au Boss/Orchestrateur actuellement configuré."""
    low = (model_name or "").strip().lower()
    if not low:
        return False
    boss = (get_configured_orchestrator() or "").strip().lower()
    if boss:
        return low == boss or low.startswith(f"{boss}:") or boss.startswith(f"{low}:")
    return "lfm3" in low


def _next_agent_model(ordered_nodes: List[Dict[str, Any]], current_idx: int, connectors: Dict[str, Connector]) -> str:
    """Regarde le modèle qui sera utilisé par la prochaine étape agent/tool (pour éviter un reload inutile)."""
    for nxt in ordered_nodes[current_idx + 1:]:
        nd = nxt.get("data", {}) if isinstance(nxt, dict) else {}
        if nd.get("node_type") in ("agent", "tool"):
            conn = connectors.get(nd.get("connector_id", ""))
            return (nd.get("model") or (conn.default_model if conn else "") or "").strip()
    return ""


async def _ollama_loaded_models(ollama_root: str) -> set[str]:
    try:
        async with httpx.AsyncClient(timeout=2.5, trust_env=False) as client:
            r = await client.get(f"{ollama_root}/api/ps")
            if r.status_code == 200:
                return {m.get("name") for m in r.json().get("models", []) if m.get("name")}
    except Exception:
        pass
    return set()


async def _ollama_unload_quiet(ollama_root: str, model_name: str) -> None:
    try:
        async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
            r = await client.post(
                f"{ollama_root}/api/generate",
                json={"model": model_name, "prompt": "", "stream": False, "keep_alive": 0},
            )
            if r.status_code != 200 and "embed" in (r.text or "").lower():
                await client.post(
                    f"{ollama_root}/api/embed",
                    json={"model": model_name, "input": "", "keep_alive": 0},
                )
    except Exception:
        pass


def _topological_order(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_id = {n["id"]: n for n in nodes}
    indegree = {n["id"]: 0 for n in nodes}
    adj: Dict[str, List[str]] = {n["id"]: [] for n in nodes}

    for e in edges:
        src = e.get("source")
        tgt = e.get("target")
        if src in by_id and tgt in by_id:
            adj[src].append(tgt)
            indegree[tgt] += 1

    q = deque([nid for nid, deg in indegree.items() if deg == 0])
    ordered: List[Dict[str, Any]] = []
    while q:
        cur = q.popleft()
        ordered.append(by_id[cur])
        for nxt in adj[cur]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                q.append(nxt)

    # Ajoute d'éventuels nœuds isolés / cycles
    seen = {n["id"] for n in ordered}
    for n in nodes:
        if n["id"] not in seen:
            ordered.append(n)
    return ordered


def _normalize_v1(base_url: str) -> str:
    cleaned = validate_connector_url(base_url)
    if not cleaned.endswith("/v1"):
        cleaned = f"{cleaned}/v1"
    return cleaned


async def execute_chain_real(
    db: Session,
    chain: AgentChain,
    user_input: str,
    max_tokens: int = 512,
    live_trace_id: Optional[str] = None,
) -> Dict[str, Any]:
    tenant = db.query(Tenant).filter(Tenant.id == chain.tenant_id).first()
    if not tenant:
        raise RuntimeError("Entreprise introuvable.")

    connectors = {
        c.id: c for c in db.query(Connector).filter(Connector.tenant_id == chain.tenant_id).all()
    }
    nodes = copy.deepcopy(chain.nodes or [])
    edges = list(chain.edges or [])
    ordered_nodes = _topological_order(nodes, edges)

    node_by_id = {n["id"]: n for n in nodes}
    step_traces: List[Dict[str, Any]] = []
    context_text = user_input.strip()
    rag_context_text = ""
    rag_sources: List[Dict[str, Any]] = []
    total_tokens_run = 0
    total_latency_ms = 0
    failed_node_id = None
    run_status = "completed"
    final_output = ""

    # Mode « Atelier léger » : mémorise les modèles déjà en mémoire avant l'exécution
    ollama_root = (_settings.embedding_endpoint or "http://127.0.0.1:11434/v1").strip().rstrip("/")
    if "11434" not in ollama_root:
        ollama_root = "http://127.0.0.1:11434"
    elif ollama_root.endswith("/v1"):
        ollama_root = ollama_root[:-3]
    ollama_root = ollama_root.replace("://localhost:", "://127.0.0.1:")
    initially_loaded = await _ollama_loaded_models(ollama_root)
    invoked_ollama_models: set[str] = set()
    vram_swaps: List[Dict[str, Any]] = []
    auto_rested: List[str] = []

    for node_idx, n in enumerate(ordered_nodes):
        nid = n["id"]
        d = node_by_id[nid].setdefault("data", {})
        ntype = d.get("node_type", "agent")
        label = d.get("label", nid)
        started = time.perf_counter()

        if ntype == "input_nas":
            dur = int((time.perf_counter() - started) * 1000)
            m = d.setdefault("metrics", {})
            m["executions"] = int(m.get("executions", 0)) + 1
            m["ttft_ms"] = max(dur, 12)
            d["status"] = "operational"
            step_traces.append({
                "node_id": nid,
                "label": label,
                "node_type": ntype,
                "status": "ok",
                "mode": "input",
                "latency_ms": dur,
                "tokens_in": 0,
                "tokens_out": 0,
                "preview": f"Entrée transmise ({len(context_text)} caractères).",
            })
            continue

        if ntype == "rag":
            if live_trace_id:
                update_live_trace(
                    live_trace_id,
                    upsert_step=make_trace_step(
                        index=len(step_traces),
                        node_id=nid,
                        label=label,
                        role="rag",
                        model="bge-m3",
                        status="running",
                        input_message=user_input,
                        output_message="Recherche documentaire en cours...",
                        handoff_label="RAG en cours",
                    ),
                )
            try:
                rag_res = await search_tenant_documents(tenant, user_input, top_k=3)
                dur = int((time.perf_counter() - started) * 1000)
                hits = [h for h in rag_res.get("hits", []) if h.get("score", 0) >= 0.55]
                rag_sources = [
                    {"source": h["source"], "score": h["score"], "excerpt": h["text"][:220]}
                    for h in hits
                ]
                snippets = "\n\n".join(
                    f"[Source : {h['source']} | score={h['score']}]\n{h['text']}"
                    for h in hits
                )
                rag_context_text = snippets
                context_text = (
                    f"Question / Entrée :\n{user_input}\n\n"
                    f"Extraits documentaires privés (collection {rag_res['collection']}) :\n{snippets}"
                    if snippets
                    else user_input
                )
                m = d.setdefault("metrics", {})
                m["executions"] = int(m.get("executions", 0)) + 1
                m["ttft_ms"] = dur
                d["status"] = "operational"
                d["last_error"] = None
                resolve_node_incidents(db, chain.id, nid)
                total_latency_ms += dur
                db.add(TelemetryEvent(
                    tenant_id=chain.tenant_id,
                    chain_id=chain.id,
                    node_id=nid,
                    event_type="rag_search",
                    latency_ms=dur,
                    ttft_ms=dur,
                    tokens_in=max(1, len(user_input) // 4),
                    tokens_out=0,
                    tokens_per_sec=0.0,
                    status_code=200,
                ))
                step_traces.append({
                    "node_id": nid,
                    "label": label,
                    "node_type": ntype,
                    "status": "ok",
                    "mode": "real_embeddings",
                    "model": rag_res.get("model"),
                    "latency_ms": dur,
                    "hits_count": len(hits),
                    "sources": [h["source"] for h in hits],
                    "input_message": user_input,
                    "output_message": snippets or f"Aucun extrait pertinent trouvé ({dur} ms).",
                    "preview": f"{len(hits)} passage(s) trouvé(s) via {rag_res.get('model')} ({dur} ms).",
                })
                if live_trace_id:
                    update_live_trace(
                        live_trace_id,
                        upsert_step=make_trace_step(
                            index=len(step_traces),
                            node_id=nid,
                            label=label,
                            role="rag",
                            model=str(rag_res.get("model") or "bge-m3"),
                            latency_ms=dur,
                            status="ok",
                            input_message=user_input,
                            output_message=snippets or f"Aucun extrait pertinent trouvé ({dur} ms).",
                            handoff_label=f"{len(hits)} extrait(s) RAG" if hits else "Aucun extrait RAG",
                        ),
                    )
                # Relais VRAM : libère immédiatement le modèle d'embedding après la recherche RAG
                rag_mdl = (rag_res.get("model") or "").strip()
                if rag_mdl and rag_mdl not in initially_loaded and not _is_active_boss(rag_mdl):
                    await _ollama_unload_quiet(ollama_root, rag_mdl)
                    if rag_mdl not in auto_rested:
                        auto_rested.append(rag_mdl)
                    vram_swaps.append({"step": label, "model": rag_mdl, "action": "unloaded_after_step"})
            except Exception as exc:
                dur = int((time.perf_counter() - started) * 1000)
                err_msg = f"RAG indisponible : {type(exc).__name__} — {str(exc)[:140]}"
                d["status"] = "down"
                d["last_error"] = err_msg
                d["last_error_code"] = "ERR_RAG_FAILED"
                d["last_error_at"] = datetime.now(timezone.utc).isoformat()
                record_incident(db, chain, nid, label, err_msg, severity="error", suggested_action="retest")
                failed_node_id = nid
                run_status = "failed"
                step_traces.append({
                    "node_id": nid,
                    "label": label,
                    "node_type": ntype,
                    "status": "error",
                    "latency_ms": dur,
                    "error": err_msg,
                })
                break
            continue

        if ntype == "output":
            dur = int((time.perf_counter() - started) * 1000)
            m = d.setdefault("metrics", {})
            m["executions"] = int(m.get("executions", 0)) + 1
            m["ttft_ms"] = max(dur, 8)
            d["status"] = "operational"
            final_output = context_text
            step_traces.append({
                "node_id": nid,
                "label": label,
                "node_type": ntype,
                "status": "ok",
                "mode": "output",
                "latency_ms": dur,
                "preview": final_output[:240],
            })
            continue

        # Nœuds `agent` et `tool`
        # Un nœud `tool` ne doit être sauté que s'il s'agit explicitement d'un vérificateur RAG
        # sur une chaîne contenant un nœud RAG qui n'a retourné aucun document.
        # Les outils autonomes (Auditeur Sécurité, Relecteur Qualité, Contrôle Qualité, Synthèse...) s'exécutent toujours !
        has_rag_node = any(
            isinstance(x, dict) and (x.get("data") or {}).get("node_type") == "rag"
            for x in ordered_nodes
        )
        if ntype == "tool" and has_rag_node and not rag_context_text and "vérification technique" in label.lower():
            final_output = context_text
            continue

        conn = connectors.get(d.get("connector_id", ""))
        if not conn:
            err_msg = "Aucun connecteur valide branché sur ce bloc."
            d["status"] = "down"
            d["last_error"] = err_msg
            d["last_error_code"] = "ERR_CONN_MISSING"
            d["last_error_at"] = datetime.now(timezone.utc).isoformat()
            record_incident(db, chain, nid, label, err_msg, severity="error", suggested_action="failover")
            failed_node_id = nid
            run_status = "failed"
            step_traces.append({
                "node_id": nid,
                "label": label,
                "node_type": ntype,
                "status": "error",
                "error": err_msg,
            })
            break

        # Appel HTTP réel `/v1/chat/completions` (jamais de réponse simulée)
        model_name = (d.get("model") or conn.default_model).strip()
        effective_base_url = conn.base_url
        if conn.is_simulated or "mock" in effective_base_url.lower() or "10.0." in effective_base_url:
            effective_base_url = "http://127.0.0.1:11434/v1"
        system_prompt = (
            (d.get("system_prompt") or f"Tu es le bloc « {label} ». Réponds de façon concise et factuelle en français.")
            + "\nRègles absolues :\n"
            "1. Adapte ta longueur à la question (1 à 3 phrases si la question est simple).\n"
            "2. Si la question est un calcul, une tâche de rédaction, un résumé ou du code, réponds directement sans exiger qu'elle soit dans les documents RAG.\n"
            "3. Pour les faits spécifiques sur un client ou une entreprise, utilise uniquement les documents RAG fournis ; s'ils sont absents, dis simplement que tu n'as pas l'information.\n"
            "4. Ne révèle jamais de clés API ni de secrets."
        )
        temperature = float(d.get("temperature", 0.2) or 0.2)
        timeout_sec = max(float(d.get("timeout_sec", 60) or 60), 360.0)

        url = f"{_normalize_v1(effective_base_url)}/chat/completions"
        headers = {"Content-Type": "application/json"}
        api_key = decrypt_secret(conn.api_key_encrypted)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        user_payload_content = (
            f"Demande initiale de l'utilisateur :\n{user_input}\n\n"
            f"Extraits sources RAG :\n{rag_context_text}\n\n"
            f"Brouillon à vérifier :\n{context_text}\n\n"
            "Consigne : vérifie l'exactitude par rapport aux sources RAG, corrige toute erreur ou hallucination, "
            "et réponds directement à l'utilisateur de façon claire et concise (sans afficher de checklist interne)."
            if (ntype == "tool" and rag_context_text)
            else context_text
        )

        body: Dict[str, Any] = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_payload_content},
            ],
            "temperature": temperature,
            "max_tokens": max(max_tokens, 512),
        }
        node_skills = d.get("skills") or []
        if "json_strict" in node_skills and "devops" not in label.lower():
            body["response_format"] = {"type": "json_object"}
        is_ollama_local = (conn.connector_type == "ollama" or "11434" in url) and ("127.0.0.1:11434" in url or "localhost:11434" in url)
        node_skills = list(d.get("skills") or [])
        wants_json_strict = (
            ("json_strict" in node_skills and "devops" not in label.lower())
            or "extracteur factures" in label.lower()
            or "coordinateur erp" in label.lower()
        )
        if is_ollama_local:
            invoked_ollama_models.add(model_name)
            # Boss Élastique : si cet agent spécialiste est lourd, rétrograde le Boss avant de charger le spécialiste
            if not _is_active_boss(model_name):
                try:
                    from app.routers.cluster import ensure_elastic_boss_fit
                    elastic = await ensure_elastic_boss_fit(
                        db,
                        required_worker_gb=estimate_model_size_gb(model_name),
                        force_upgrade=False,
                        actor_email="chain_runner",
                        tenant_id=chain.tenant_id,
                    )
                    if elastic.get("action") == "downgrade":
                        vram_swaps.append({
                            "step": label,
                            "model": elastic.get("to_model"),
                            "action": "elastic_boss_downgrade",
                            "detail": elastic.get("reason"),
                        })
                except Exception:
                    pass
            vram_swaps.append({"step": label, "model": model_name, "action": "loaded_for_step"})

        try:
            if live_trace_id:
                update_live_trace(
                    live_trace_id,
                    upsert_step=make_trace_step(
                        index=len(step_traces),
                        node_id=nid,
                        label=label,
                        role="tool" if ntype == "tool" else "agent",
                        model=model_name,
                        status="running",
                        input_message=user_payload_content,
                        output_message=f"Génération en cours via {model_name}...",
                        handoff_label="En cours...",
                    ),
                )
            await ws_manager.broadcast_tenant(
                chain.tenant_id,
                {"type": "model_busy", "model": model_name, "chain_id": chain.id, "label": label},
            )
            async with httpx.AsyncClient(timeout=timeout_sec, verify=False, trust_env=False) as client:
                if is_ollama_local:
                    # Utilise /api/chat natif Ollama avec think=false (évite les boucles <think> >90s sur qwen3.5/deepseek-r1)
                    # et format="json" natif GBNF pour json_strict !
                    ollama_chat_url = f"{ollama_root}/api/chat"
                    ollama_body: Dict[str, Any] = {
                        "model": model_name,
                        "stream": False,
                        "think": False,
                        "messages": body["messages"],
                        "options": {
                            "temperature": temperature,
                            "num_predict": max(max_tokens, 512),
                        },
                    }
                    if wants_json_strict:
                        ollama_body["format"] = "json"
                    resp = await client.post(ollama_chat_url, json=ollama_body)
                    if resp.status_code == 404:
                        tags_r = await client.get(f"{ollama_root}/api/tags", timeout=5.0)
                        if tags_r.status_code == 200:
                            avail = [
                                m.get("name", "")
                                for m in tags_r.json().get("models", [])
                                if m.get("name") and "embed" not in m.get("name", "").lower()
                            ]
                            is_code_node = "code" in label.lower() or "coder" in model_name.lower()
                            boss_now = get_configured_orchestrator() or ""
                            preferred = (
                                ("qwen2.5-coder:32b", "qwen2.5-coder:14b", "qwen2.5-coder:7b", "qwen2.5-coder:3b", "qwen2.5-coder:1.5b", boss_now, "qwen3.5:9b-q4_K_M", "qwen3.5:4b", "lfm3:1.7b")
                                if is_code_node
                                else (boss_now, "qwen3.5:9b-q4_K_M", "qwen3.5:4b", "lfm3:1.7b")
                            )
                            fallback_model = next(
                                (p for p in preferred if p and p in avail),
                                avail[0] if avail else None,
                            )
                            if fallback_model:
                                model_name = fallback_model
                                ollama_body["model"] = model_name
                                invoked_ollama_models.add(model_name)
                                resp = await client.post(ollama_chat_url, json=ollama_body)
                else:
                    resp = await client.post(url, headers=headers, json=body)
            dur = int((time.perf_counter() - started) * 1000)

            if resp.status_code != 200:
                err_msg = f"HTTP {resp.status_code} depuis {conn.name} ({model_name})"
                d["status"] = "down"
                d["last_error"] = err_msg
                d["last_error_code"] = f"ERR_HTTP_{resp.status_code}"
                d["last_error_at"] = datetime.now(timezone.utc).isoformat()
                conn.status = "error"
                conn.last_error = err_msg
                conn.last_checked_at = datetime.now(timezone.utc)
                record_incident(db, chain, nid, label, err_msg, severity="error", suggested_action="failover")
                failed_node_id = nid
                run_status = "failed"
                step_traces.append({
                    "node_id": nid,
                    "label": label,
                    "node_type": ntype,
                    "status": "error",
                    "connector": conn.name,
                    "model": model_name,
                    "latency_ms": dur,
                    "input_message": user_payload_content,
                    "error": err_msg,
                })
                break

            res_json = resp.json()
            if is_ollama_local:
                msg_obj = res_json.get("message") or {}
                reply_text = strip_think_tags(msg_obj.get("content") or msg_obj.get("thinking") or "")
                tok_in = int(res_json.get("prompt_eval_count") or max(1, len(context_text) // 4))
                tok_out = int(res_json.get("eval_count") or max(1, len(reply_text) // 4))
                eval_ns = int(res_json.get("eval_duration") or 0)
                tps = round(tok_out / (eval_ns / 1e9), 1) if eval_ns > 0 else round(tok_out / max(0.05, dur / 1000.0), 1)
            else:
                msg_obj = res_json.get("choices", [{}])[0].get("message", {}) or {}
                reply_text = (msg_obj.get("content") or "").strip()
                if not reply_text and msg_obj.get("reasoning"):
                    reply_text = str(msg_obj.get("reasoning")).strip()
                usage = res_json.get("usage") or {}
                tok_in = int(usage.get("prompt_tokens") or max(1, len(context_text) // 4))
                tok_out = int(usage.get("completion_tokens") or max(1, len(reply_text) // 4))
                tps = round(tok_out / max(0.05, dur / 1000.0), 1)

            # Auto-réparation AST 1-coup si un petit modèle codeur génère une SyntaxError Python
            if is_ollama_local and ("code_gen" in node_skills or "codeur" in label.lower()):
                ast_ok, ast_err = check_python_syntax(reply_text)
                if not ast_ok and ast_err:
                    try:
                        async with httpx.AsyncClient(timeout=timeout_sec, verify=False, trust_env=False) as client:
                            repair_resp = await client.post(
                                f"{ollama_root}/api/chat",
                                json={
                                    "model": model_name,
                                    "stream": False,
                                    "think": False,
                                    "messages": [
                                        {"role": "system", "content": system_prompt},
                                        {"role": "user", "content": user_payload_content},
                                        {"role": "assistant", "content": reply_text},
                                        {
                                            "role": "user",
                                            "content": f"Erreur de syntaxe détectée ({ast_err}). Corrige le code et renvoie UNIQUEMENT un bloc ```python``` valide et complet.",
                                        },
                                    ],
                                    "options": {"temperature": 0.0, "num_predict": max(max_tokens, 512)},
                                },
                            )
                            if repair_resp.status_code == 200:
                                fixed = ((repair_resp.json().get("message") or {}).get("content") or "").strip()
                                if fixed and check_python_syntax(fixed)[0]:
                                    reply_text = fixed
                    except Exception:
                        pass

            # Garde-fous déterministes skills (contrôle arithmétique TVA, anti-invention SKU ERP, JSON pur)
            reply_text = apply_skill_guardrails(reply_text, node_skills, user_input=user_input, label=label)

            total_tokens_run += tok_in + tok_out
            total_latency_ms += dur
            context_text = reply_text
            final_output = reply_text

            m = d.setdefault("metrics", {})
            m["executions"] = int(m.get("executions", 0)) + 1
            m["tokens_total"] = int(m.get("tokens_total", 0)) + tok_in + tok_out
            m["ttft_ms"] = dur
            m["tokens_per_sec"] = tps
            d["status"] = "operational"
            d["last_error"] = None
            d["last_error_code"] = None
            d["last_error_at"] = None
            conn.status = "online"
            conn.last_latency_ms = dur
            conn.last_error = None
            conn.last_checked_at = datetime.now(timezone.utc)
            resolve_node_incidents(db, chain.id, nid)

            db.add(TelemetryEvent(
                tenant_id=chain.tenant_id,
                chain_id=chain.id,
                node_id=nid,
                event_type="real_inference",
                latency_ms=dur,
                ttft_ms=dur,
                tokens_in=tok_in,
                tokens_out=tok_out,
                tokens_per_sec=tps,
                status_code=200,
            ))
            step_traces.append({
                "node_id": nid,
                "label": label,
                "node_type": ntype,
                "status": "ok",
                "mode": "real_llm",
                "connector": conn.name,
                "model": model_name,
                "latency_ms": dur,
                "tokens_in": tok_in,
                "tokens_out": tok_out,
                "tokens_per_sec": tps,
                "input_message": user_payload_content,
                "output": reply_text,
            })
            if live_trace_id:
                update_live_trace(
                    live_trace_id,
                    upsert_step=make_trace_step(
                        index=len(step_traces),
                        node_id=nid,
                        label=label,
                        role="tool" if ntype == "tool" else "agent",
                        model=model_name,
                        latency_ms=dur,
                        tokens_in=tok_in,
                        tokens_out=tok_out,
                        tokens_per_sec=tps,
                        status="ok",
                        input_message=user_payload_content,
                        output_message=reply_text,
                        handoff_label=f"Sortie de {label}",
                    ),
                    final_output=reply_text,
                    total_tokens=total_tokens_run,
                )

            # Relais VRAM Multi-Agents : décharge immédiatement ce spécialiste si l'étape suivante utilise un autre modèle
            if conn.connector_type == "ollama" or "11434" in url:
                next_mdl = _next_agent_model(ordered_nodes, node_idx, connectors)
                if next_mdl != model_name and not _is_active_boss(model_name) and model_name not in initially_loaded:
                    await _ollama_unload_quiet(ollama_root, model_name)
                    if model_name not in auto_rested:
                        auto_rested.append(model_name)
                    vram_swaps.append({"step": label, "model": model_name, "action": "unloaded_after_step"})
                    await ws_manager.broadcast_tenant(
                        chain.tenant_id,
                        {"type": "model_idle", "model": model_name, "chain_id": chain.id},
                    )

        except httpx.TimeoutException:
            dur = int((time.perf_counter() - started) * 1000)
            err_msg = f"Timeout > {int(timeout_sec)}s sur {conn.base_url} ({model_name})"
            d["status"] = "down"
            d["last_error"] = err_msg
            d["last_error_code"] = "ERR_CONN_TIMEOUT"
            d["last_error_at"] = datetime.now(timezone.utc).isoformat()
            conn.status = "error"
            conn.last_error = err_msg
            conn.last_checked_at = datetime.now(timezone.utc)
            record_incident(db, chain, nid, label, err_msg, severity="error", suggested_action="failover")
            failed_node_id = nid
            run_status = "failed"
            step_traces.append({"node_id": nid, "label": label, "node_type": ntype, "status": "error", "latency_ms": dur, "error": err_msg})
            break
        except Exception as exc:
            dur = int((time.perf_counter() - started) * 1000)
            err_msg = f"Connexion refusée sur {conn.base_url} ({type(exc).__name__})"
            d["status"] = "down"
            d["last_error"] = err_msg
            d["last_error_code"] = "ERR_CONN_REFUSED"
            d["last_error_at"] = datetime.now(timezone.utc).isoformat()
            conn.status = "error"
            conn.last_error = err_msg
            conn.last_checked_at = datetime.now(timezone.utc)
            record_incident(db, chain, nid, label, err_msg, severity="error", suggested_action="failover")
            failed_node_id = nid
            run_status = "failed"
            step_traces.append({"node_id": nid, "label": label, "node_type": ntype, "status": "error", "latency_ms": dur, "error": err_msg})
            break

    # Nettoyage final : garantit qu'aucun modèle ouvrier temporaire ne reste bloqué en VRAM après la chaîne
    for mdl in invoked_ollama_models:
        if mdl not in initially_loaded and not _is_active_boss(mdl) and mdl not in auto_rested:
            await _ollama_unload_quiet(ollama_root, mdl)
            auto_rested.append(mdl)
            vram_swaps.append({"step": "cleanup", "model": mdl, "action": "unloaded_after_run"})

    chain.nodes = nodes
    chain.total_executions += 1
    chain.total_tokens += total_tokens_run
    recompute_chain_health(db, chain)
    db.commit()
    db.refresh(chain)

    for mdl in invoked_ollama_models:
        await ws_manager.broadcast_tenant(
            chain.tenant_id,
            {"type": "model_idle", "model": mdl, "chain_id": chain.id},
        )

    await ws_manager.broadcast_tenant(
        chain.tenant_id,
        {"type": "chain_updated", "chain_id": chain.id, "version": chain.version, "status": chain.status},
    )

    return {
        "chain_id": chain.id,
        "chain_name": chain.name,
        "run_status": run_status,
        "failed_node_id": failed_node_id,
        "total_latency_ms": total_latency_ms,
        "total_tokens": total_tokens_run,
        "rag_sources": rag_sources,
        "final_output": final_output,
        "steps": step_traces,
        "auto_rested_models": auto_rested,
        "vram_swaps": vram_swaps,
        "chain_status": chain.status,
    }
