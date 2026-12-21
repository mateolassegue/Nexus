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
from typing import Any, Dict, List
import httpx
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AgentChain, Connector, TelemetryEvent, Tenant
from app.security import decrypt_secret
from app.services.ai_connector import validate_connector_url
from app.services.diagnostics import recompute_chain_health, record_incident, resolve_node_incidents
from app.services.local_rag import search_tenant_documents
from app.services.ws_manager import ws_manager

_settings = get_settings()
ORCHESTRATOR_PREFIX = "lfm3"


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
    if ollama_root.endswith("/v1"):
        ollama_root = ollama_root[:-3]
    initially_loaded = await _ollama_loaded_models(ollama_root)
    invoked_ollama_models: set[str] = set()

    for n in ordered_nodes:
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
                    "preview": f"{len(hits)} passage(s) trouvé(s) via {rag_res.get('model')} ({dur} ms).",
                })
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
        # Si c'est un nœud vérificateur RAG (`tool`) et qu'aucun document RAG pertinent n'a été trouvé, on passe directement la réponse
        if ntype == "tool" and not rag_context_text:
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
        timeout_sec = max(float(d.get("timeout_sec", 45) or 45), 60.0)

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
        if conn.connector_type == "ollama" or "11434" in url:
            body["reasoning_effort"] = "none"
            invoked_ollama_models.add(model_name)

        try:
            await ws_manager.broadcast_tenant(
                chain.tenant_id,
                {"type": "model_busy", "model": model_name, "chain_id": chain.id, "label": label},
            )
            async with httpx.AsyncClient(timeout=timeout_sec, verify=False, trust_env=False) as client:
                resp = await client.post(url, headers=headers, json=body)
                # Si le modèle configuré n'est pas installé dans Ollama, bascule automatiquement sur un vrai modèle local installé
                if resp.status_code == 404 and "11434" in url:
                    tags_r = await client.get("http://127.0.0.1:11434/api/tags", timeout=5.0)
                    if tags_r.status_code == 200:
                        avail = [
                            m.get("name", "")
                            for m in tags_r.json().get("models", [])
                            if m.get("name") and "embed" not in m.get("name", "").lower()
                        ]
                        is_code_node = "code" in label.lower() or "coder" in model_name.lower()
                        preferred = (
                            ("qwen2.5-coder:3b", "qwen3.5:4b", "lfm3:1.7b")
                            if is_code_node
                            else ("qwen3.5:4b", "qwen3:4b", "lfm3:1.7b", "qwen2.5-coder:3b")
                        )
                        fallback_model = next(
                            (p for p in preferred if p in avail),
                            avail[0] if avail else None,
                        )
                        if fallback_model:
                            model_name = fallback_model
                            body["model"] = model_name
                            invoked_ollama_models.add(model_name)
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
                    "error": err_msg,
                })
                break

            res_json = resp.json()
            msg_obj = res_json.get("choices", [{}])[0].get("message", {}) or {}
            reply_text = (msg_obj.get("content") or "").strip()
            if not reply_text and msg_obj.get("reasoning"):
                reply_text = str(msg_obj.get("reasoning")).strip()
            usage = res_json.get("usage") or {}
            tok_in = int(usage.get("prompt_tokens") or max(1, len(context_text) // 4))
            tok_out = int(usage.get("completion_tokens") or max(1, len(reply_text) // 4))
            tps = round(tok_out / max(0.05, dur / 1000.0), 1)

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
                "output": reply_text,
            })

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

    # Mode « Atelier léger » : renvoie en Salle de repos les modèles ouvriers chargés à la volée
    # (ne touche jamais à l'Orchestrateur permanent ni aux modèles déjà actifs avant le run)
    auto_rested: List[str] = []
    for mdl in invoked_ollama_models:
        if mdl not in initially_loaded and ORCHESTRATOR_PREFIX not in mdl.lower():
            await _ollama_unload_quiet(ollama_root, mdl)
            auto_rested.append(mdl)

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
        "chain_status": chain.status,
    }
