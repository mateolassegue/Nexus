"""Agent 'Chef' (Orchestrateur) : propose des modifications structurées Avant / Après.

Fonctionne selon 2 modes :
1. Mode intelligent local (via connecteur compatible OpenAI configuré et en ligne)
2. Parseur de secours déterministe en français (garantit le fonctionnement en démo hors-ligne)
"""

import copy
import re
from typing import Any, Dict, List, Optional, Tuple
import uuid
import httpx
from sqlalchemy.orm import Session

from app.data.enterprise_library import format_catalog_menu, match_enterprise_template, resolve_template_for_tier
from app.models import AgentChain, ChefProposal, Connector
from app.services.ai_connector import chat_completion_optional


_MODEL_TAG_RE = re.compile(r"\b([a-zA-Z0-9][a-zA-Z0-9_.-]{1,36}:[a-zA-Z0-9_.-]{1,24})\b")


def _extract_model_names(text: str) -> List[str]:
    """Extrait les noms de modèles Ollama (`nom:tag`) cités dans le texte."""
    seen: List[str] = []
    for m in _MODEL_TAG_RE.findall(text or ""):
        low = m.lower()
        # Ignore les heures type 14:30 ou ports 127.0.0.1:8000
        if low.split(":", 1)[0].isdigit() or low.split(":", 1)[1].isdigit():
            continue
        if m not in seen:
            seen.append(m)
    return seen


def _find_target_node(nodes: List[Dict[str, Any]], text: str) -> Optional[Dict[str, Any]]:
    lowered = text.lower()
    keywords = [
        ("auditeur", ["audit", "auditeur", "critique", "sécurité"]),
        ("synthese", ["synthèse", "synthese", "résumé", "resume", "rag"]),
        ("codeur", ["codeur", "code", "stm32", "dev"]),
        ("verification", ["vérif", "verif", "contrôle", "controle"]),
        ("extraction", ["extraction", "tri", "json"]),
        ("odoo", ["odoo", "erp", "mail", "réponse", "reponse"]),
    ]

    # Correspondance directe par label
    for node in nodes:
        label = node.get("data", {}).get("label", "").lower()
        if label and any(tok in lowered for tok in label.split() if len(tok) >= 4):
            return node

    # Correspondance par mot-clé métier
    for _, kws in keywords:
        if any(k in lowered for k in kws):
            for node in nodes:
                lbl = (node.get("data", {}).get("label", "") + " " + node.get("data", {}).get("role", "")).lower()
                if any(k in lbl for k in kws):
                    return node

    # Fallback : premier nœud agent en panne, sinon premier nœud agent
    for node in nodes:
        if node.get("data", {}).get("status") == "down":
            return node
    for node in nodes:
        if node.get("data", {}).get("node_type") == "agent":
            return node
    return nodes[0] if nodes else None


def _pick_connector(connectors: List[Connector], text: str) -> Optional[Connector]:
    lowered = text.lower()
    for c in connectors:
        if c.name.lower() in lowered or c.connector_type.lower() in lowered:
            return c
    for ctype, aliases in [
        ("ollama", ["ollama", "qwen"]),
        ("llamacpp", ["llama.cpp", "llamacpp", "mistral"]),
        ("mlx", ["mlx", "mac"]),
        ("vllm", ["vllm", "deepseek"]),
        ("litellm", ["litellm", "passerelle"]),
    ]:
        if any(a in lowered for a in aliases):
            matches = [c for c in connectors if c.connector_type == ctype]
            if matches:
                return matches[0]
    online = [c for c in connectors if c.status == "online"]
    return online[0] if online else (connectors[0] if connectors else None)


def _node_summary(node: Dict[str, Any]) -> Dict[str, Any]:
    d = node.get("data", {})
    return {
        "id": node.get("id"),
        "label": d.get("label"),
        "connector": d.get("connector_name"),
        "model": d.get("model"),
        "temperature": d.get("temperature"),
        "status": d.get("status"),
        "system_prompt": d.get("system_prompt", "")[:180],
    }


async def build_chef_proposal(
    db: Session,
    chain: AgentChain,
    user_message: str,
    use_llm: bool = True,
) -> Dict[str, Any]:
    """Analyse la demande en langage naturel et renvoie une proposition structurée."""
    lowered = user_message.lower().strip()
    nodes = copy.deepcopy(chain.nodes or [])
    edges = copy.deepcopy(chain.edges or [])
    connectors = db.query(Connector).filter(Connector.tenant_id == chain.tenant_id).all()

    before_snapshot = {"nodes": copy.deepcopy(chain.nodes or []), "edges": copy.deepcopy(chain.edges or [])}
    mode_used = "rules"

    # Tente une réponse enrichie via l'Orchestrateur local réel (`lfm3:1.7b` prioritaire)
    llm_note = None
    if use_llm:
        online_real = next((c for c in connectors if not c.is_simulated and c.status == "online"), None)
        if online_real:
            all_chains = db.query(AgentChain).filter(AgentChain.tenant_id == chain.tenant_id).all()
            chains_summary = "; ".join(
                f"{c.name} ({c.status}, {len(c.nodes or [])} blocs, {c.avg_latency_ms}ms)"
                for c in all_chains
            )
            models_list = ", ".join((online_real.available_models or [online_real.default_model])[:8])
            from app.services.resource_manager import get_configured_orchestrator
            configured_orch = get_configured_orchestrator()
            orch_model = configured_orch or next(
                (m for m in (online_real.available_models or []) if "lfm3" in m.lower()),
                online_real.default_model,
            )
            sys_p = (
                "Tu es l'Orchestrateur de Nexus, une plateforme locale d'agents IA. "
                "Réponds toujours en français naturel, clair et concis (3 phrases maximum). "
                "Aide l'utilisateur à comprendre, organiser et optimiser ses chaînes d'agents et ses modèles locaux. "
                "Ne t'invente jamais de panne inexistante : base-toi uniquement sur l'état fourni."
            )
            context_prompt = (
                f"État actuel du cluster — Chaînes de l'entreprise : {chains_summary}. "
                f"Chaîne sélectionnée : {chain.name} (statut={chain.status}, latence={chain.avg_latency_ms}ms). "
                f"Modèles disponibles : {models_list}.\n\n"
                f"Message de l'utilisateur : {user_message}"
            )
            llm_note = await chat_completion_optional(
                online_real,
                sys_p,
                context_prompt,
                model_override=orch_model,
            )
            if llm_note:
                mode_used = "llm"
        else:
            # Appel direct à l'Orchestrateur local Ollama (lfm3:1.7b) même si les connecteurs seedés sont marqués démo
            all_t_chains = db.query(AgentChain).filter(AgentChain.tenant_id == chain.tenant_id).all()
            chains_summary = ", ".join(f"{c.name} ({c.status})" for c in all_t_chains) or "Aucune chaîne"
            # Récupère la vraie liste des modèles installés dans Ollama pour que l'Orchestrateur les connaisse tous
            installed_models_desc = "aucun modèle détecté"
            try:
                async with httpx.AsyncClient(timeout=5.0, verify=False, trust_env=False) as client:
                    tr = await client.get("http://127.0.0.1:11434/api/tags")
                    if tr.status_code == 200:
                        items = []
                        for m in tr.json().get("models", []):
                            mname = m.get("name", "")
                            sz = round((m.get("size") or 0) / (1024 ** 3), 1)
                            if mname:
                                items.append(f"{mname} ({sz} Go)")
                        if items:
                            installed_models_desc = ", ".join(items)
            except Exception:
                pass

            sys_p = (
                "Tu es Nexus, un assistant IA simple, humain et efficace.\n"
                "Règles absolues :\n"
                "- Parle comme un humain normal en français clair et direct (1 à 2 phrases maximum).\n"
                "- N'écris JAMAIS de noms techniques de modèles (jamais 'qwen', 'lfm3', 'nomic-embed-text', 'RAG', 'GGUF') sauf si l'utilisateur te le demande explicitement.\n"
                "- Si l'utilisateur dit simplement bonjour ou pose une question simple, réponds directement sans parler des chaînes d'agents.\n"
                "- Si l'utilisateur demande ce que tu sais faire ou comment organiser son entreprise, explique simplement en 2 phrases que tu peux gérer ses mails, factures, support client, code ou documents en créant des assistants dédiés."
            )
            # Récupère les 4 derniers échanges (DB + mémoire workspace si 0 chaîne)
            recent_history = (
                db.query(ChefProposal)
                .filter(ChefProposal.tenant_id == chain.tenant_id)
                .order_by(ChefProposal.created_at.desc())
                .limit(4)
                .all()
            )
            orch_messages = [{"role": "system", "content": sys_p}]
            if recent_history:
                for h in reversed(recent_history):
                    if h.user_request:
                        orch_messages.append({"role": "user", "content": h.user_request})
                    if h.assistant_reply:
                        orch_messages.append({"role": "assistant", "content": h.assistant_reply[:300]})
            else:
                from app.routers.chef import _WORKSPACE_HISTORY
                for h in _WORKSPACE_HISTORY.get(chain.tenant_id, [])[-4:]:
                    orch_messages.append({"role": "user", "content": h["user"]})
                    orch_messages.append({"role": "assistant", "content": h["assistant"][:300]})
            orch_messages.append({"role": "user", "content": user_message})

            try:
                from app.services.resource_manager import get_configured_orchestrator
                primary_orch = get_configured_orchestrator() or "qwen3.5:4b"
                async with httpx.AsyncClient(timeout=30.0, verify=False, trust_env=False) as client:
                    r = await client.post(
                        "http://127.0.0.1:11434/api/chat",
                        json={
                            "model": primary_orch,
                            "stream": False,
                            "think": False,
                            "messages": orch_messages,
                            "options": {"temperature": 0.25, "num_predict": 220},
                        },
                    )
                    if r.status_code == 404 and primary_orch != "lfm3:1.7b":
                        r = await client.post(
                            "http://127.0.0.1:11434/api/chat",
                            json={
                                "model": "lfm3:1.7b",
                                "stream": False,
                                "think": False,
                                "messages": [
                                    {"role": "system", "content": sys_p},
                                    {"role": "user", "content": user_message},
                                ],
                                "options": {"temperature": 0.25, "num_predict": 180},
                            },
                        )
                    if r.status_code == 200:
                        msg_obj = r.json().get("message") or {}
                        txt = (msg_obj.get("content") or msg_obj.get("thinking") or "").strip()
                        if txt:
                            llm_note = txt
                            mode_used = "llm"
            except Exception:
                pass

    # 0.A Gestion des modèles Ollama (installation / suppression / assignation à un agent) avec validation web
    explicit_models = _extract_model_names(user_message)
    mentions_model_word = any(k in lowered for k in ["modèle", "modele", "model", "ollama", "gguf"])
    mentions_chain_word = any(k in lowered for k in ["chaîn", "chain", "pipelin"])
    has_install_verb = any(v in lowered for v in ["install", "télécharg", "telecharg", "pull", "ajout", "rajout", "mets", "met "])
    has_uninstall_verb = any(v in lowered for v in ["suppr", "suprim", "désinstall", "desinstall", "effac", "retir", "enlev", "enlèv", "delet"])
    has_assign_verb = any(v in lowered for v in ["assign", "affect", "attribu", "assoc", "branche", "relie"])

    if explicit_models and has_assign_verb and "agent" in lowered:
        chosen_model = explicit_models[0]
        return {
            "assistant_reply": (
                f"Je propose d'assigner le modèle **{chosen_model}** à l'agent ciblé (avec installation automatique s'il est absent). "
                "Clique sur **Valider** sur la page web pour appliquer."
            ),
            "action_type": "modify",
            "mode_used": mode_used,
            "diff_summary": [{"action": "assign_model", "node": "Agent", "detail": f"Assigner le modèle {chosen_model} à l'agent correspondant"}],
            "before_snapshot": before_snapshot,
            "after_snapshot": {
                "workspace_op": True,
                "assign_agent_model": {"agent_query": user_message, "model": chosen_model},
            },
        }

    if explicit_models and (mentions_model_word or not mentions_chain_word):
        if has_uninstall_verb and not has_install_verb:
            return {
                "assistant_reply": (
                    f"Je suis prêt à désinstaller le(s) modèle(s) **{', '.join(explicit_models)}** d'Ollama pour libérer de l'espace disque. "
                    "Clique sur **Valider** sur la page web pour confirmer la suppression."
                ),
                "action_type": "modify",
                "mode_used": mode_used,
                "diff_summary": [{"action": "delete_model", "node": m, "detail": f"Supprimer le modèle Ollama : {m}"} for m in explicit_models],
                "before_snapshot": before_snapshot,
                "after_snapshot": {
                    "workspace_op": True,
                    "delete_models": explicit_models,
                },
            }
        if has_install_verb:
            return {
                "assistant_reply": (
                    f"Je suis prêt à installer le(s) modèle(s) **{', '.join(explicit_models)}** dans Ollama (contrôle quota disque inclus). "
                    "Clique sur **Valider** sur la page web pour lancer le téléchargement."
                ),
                "action_type": "modify",
                "mode_used": mode_used,
                "diff_summary": [{"action": "install_model", "node": m, "detail": f"Installer le modèle Ollama : {m}"} for m in explicit_models],
                "before_snapshot": before_snapshot,
                "after_snapshot": {
                    "workspace_op": True,
                    "install_models": explicit_models,
                },
            }

    # 0. Gestion globale des chaînes — comprend aussi le langage naturel d'un utilisateur non technique
    has_delete_verb = any(
        v in lowered for v in ["suppr", "suprim", "effac", "vid", "delet", "retir", "enlev", "enlèv"]
    )
    has_create_verb = any(
        v in lowered
        for v in [
            "crée", "cree", "créer", "creer", "install", "ajout", "déploi", "deploi",
            "nouvell", "mets", "met ", "je veux", "j'ai besoin", "fais moi", "fais-moi",
            "fait moi", "fait-moi", "automatis", "gérer", "gerer", "trier", "un truc pour", "une ia pour",
        ]
    )
    has_chain_noun = any(
        n in lowered
        for n in ["chaîn", "chain", "chai", "cahi", "agent", "pipelin", "toutes", "tout", "ia", "truc", "assistant", "outil", "système", "systeme"]
    )
    matched_tpl = match_enterprise_template(user_message)
    wants_delete_all = has_delete_verb and has_chain_noun and not any(
        w in lowered for w in ["bloc", "nœud", "noeud", "étape", "etape"]
    )
    wants_create_chain = (
        (has_create_verb and (has_chain_noun or matched_tpl is not None))
        or (matched_tpl is not None and len(lowered.split()) <= 6)
    ) and not any(w in lowered for w in ["bloc", "nœud", "noeud", "étape", "etape"])

    # Si demande d'organisation générale d'entreprise ("organiser mon entreprise", "qu'est-ce que tu sais faire")
    if any(p in lowered for p in ["organiser mon entreprise", "organiser l'entreprise", "automatiser mon entreprise", "quoi faire", "que sais-tu faire", "que sais tu faire", "qu'est-ce que tu sais faire", "qu est ce que tu sais faire"]):
        return {
            "assistant_reply": format_catalog_menu(),
            "action_type": "diagnostic",
            "mode_used": "catalog",
            "diff_summary": [],
            "before_snapshot": before_snapshot,
            "after_snapshot": None,
        }

    if wants_delete_all or wants_create_chain:
        all_chains = db.query(AgentChain).filter(AgentChain.tenant_id == chain.tenant_id).all()
        if wants_delete_all and not wants_create_chain and len(all_chains) == 0:
            return {
                "assistant_reply": "Il n'y a aucune chaîne active à supprimer pour le moment.",
                "action_type": "diagnostic",
                "mode_used": "rules",
                "diff_summary": [],
                "before_snapshot": before_snapshot,
                "after_snapshot": None,
            }
        old_names = ", ".join(c.name for c in all_chains) or "Aucune"
        ollama_conn = next((c for c in connectors if c.connector_type == "ollama" and c.status == "online"), None) or _pick_connector(connectors, user_message)

        new_chains_spec: List[Dict[str, Any]] = []
        if wants_create_chain:
            tpl = match_enterprise_template(user_message)
            # Si l'utilisateur n'a pas précisé la fonction métier (et ne demande pas de tout supprimer),
            # l'Orchestrateur affiche la liste catégorisée des chaînes disponibles !
            if tpl is None and not wants_delete_all:
                return {
                    "assistant_reply": format_catalog_menu(),
                    "action_type": "diagnostic",
                    "mode_used": "catalog",
                    "diff_summary": [],
                    "before_snapshot": before_snapshot,
                    "after_snapshot": None,
                }

            if tpl is not None:
                from app.services.resource_manager import evaluate_resources, read_nvidia_gpus, read_system_ram
                res_hw = evaluate_resources(db, read_nvidia_gpus(), read_system_ram(), [], [])
                tier_id = res_hw["hardware_tier"]["id"]
                resolved_tpl = resolve_template_for_tier(tpl, tier_id)

                base_conn_id = ollama_conn.id if ollama_conn else ""
                base_conn_type = ollama_conn.connector_type if ollama_conn else "ollama"
                base_conn_name = ollama_conn.name if ollama_conn else "Ollama local"
                chosen_model = resolved_tpl["preferred_model"]
                embed_model = resolved_tpl["embedding_model"]
                chain_nodes = []
                chain_edges = []
                prev_id: Optional[str] = None
                x_pos = 80
                if resolved_tpl.get("use_rag"):
                    rag_id = f"rag-{uuid.uuid4().hex[:6]}"
                    chain_nodes.append({
                        "id": rag_id,
                        "type": "agentNode",
                        "position": {"x": x_pos, "y": 140},
                        "data": {
                            "label": "Salle d'archives RAG",
                            "node_type": "rag",
                            "role": "Recherche vectorielle dans Obsidian & Base Clients.",
                            "model": embed_model,
                            "status": "operational",
                            "metrics": {"ttft_ms": 45, "tokens_per_sec": 0, "tokens_total": 0, "success_rate": 100.0, "executions": 0},
                        },
                    })
                    prev_id = rag_id
                    x_pos += 260
                for ag in resolved_tpl["resolved_agents"]:
                    nid = f"ag-{uuid.uuid4().hex[:6]}"
                    chain_nodes.append({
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
                            "connector_type": base_conn_type,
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
                        chain_edges.append({
                            "id": f"e-{uuid.uuid4().hex[:6]}",
                            "source": prev_id,
                            "target": nid,
                            "animated": True,
                            "data": {"status": "ok"},
                        })
                    prev_id = nid
                    x_pos += 260

                models_summary = ", ".join(resolved_tpl["unique_models"])
                new_chains_spec.append({
                    "name": f"{resolved_tpl['name']} ({tier_id})",
                    "category": resolved_tpl["pole"],
                    "description": f"{resolved_tpl['description']} [Calibré {tier_id} : {models_summary}]",
                    "nodes": chain_nodes,
                    "edges": chain_edges,
                    "model_label": f"{chosen_model} ({tier_id} · {len(resolved_tpl['resolved_agents'])} agent(s))",
                })
            elif False:
                # 1 seul gros modèle MoE / principal chaud partagé entre 3 agents spécialisés (Prefix Caching)
                avail_m = (ollama_conn.available_models or []) if ollama_conn else []
                moe_model = next(
                    (m for m in avail_m if any(k in m.lower() for k in ("moe", "30b", "24b", "9b", "pro", "8b"))),
                    "qwen3.5:9b-q4_K_M",
                )
                n1_id = f"arch-{uuid.uuid4().hex[:6]}"
                n2_id = f"exec-{uuid.uuid4().hex[:6]}"
                n3_id = f"verif-{uuid.uuid4().hex[:6]}"
                base_conn_id = ollama_conn.id if ollama_conn else ""
                base_conn_type = ollama_conn.connector_type if ollama_conn else "ollama"
                base_conn_name = ollama_conn.name if ollama_conn else "Ollama local"

                def _shared_agent(nid: str, x: int, label: str, ntype: str, role: str, prompt: str, temp: float):
                    return {
                        "id": nid,
                        "type": "agentNode",
                        "position": {"x": x, "y": 140},
                        "data": {
                            "label": label,
                            "node_type": ntype,
                            "role": role,
                            "system_prompt": prompt,
                            "connector_id": base_conn_id,
                            "connector_type": base_conn_type,
                            "connector_name": base_conn_name,
                            "model": moe_model,
                            "temperature": temp,
                            "max_context": 16384,
                            "timeout_sec": 45,
                            "status": "operational",
                            "metrics": {"ttft_ms": 220, "tokens_per_sec": 42.0, "tokens_total": 0, "success_rate": 100.0, "executions": 0},
                        },
                    }

                chain_nodes = [
                    _shared_agent(
                        n1_id, 80, "Analyste & Plan", "agent",
                        "Décompose la demande en étapes précises (modèle MoE partagé).",
                        "Tu es un architecte senior. Analyse la demande et établis un plan clair et concis en français.",
                        0.2,
                    ),
                    _shared_agent(
                        n2_id, 360, "Exécuteur Expert", "agent",
                        "Produit la réponse ou le livrable technique (même modèle MoE chaud).",
                        "Tu es un expert technique. Produis la réponse complète, précise et directement exploitable en français.",
                        0.2,
                    ),
                    _shared_agent(
                        n3_id, 640, "Contrôle Qualité", "tool",
                        "Vérifie la cohérence et synthétise la réponse finale (Prefix Caching).",
                        "Tu es un contrôleur qualité. Corrige toute imprécision et livre uniquement la réponse finale propre et concise.",
                        0.1,
                    ),
                ]
                chain_edges = [
                    {"id": f"e-{uuid.uuid4().hex[:6]}", "source": n1_id, "target": n2_id, "animated": True, "data": {"status": "ok"}},
                    {"id": f"e-{uuid.uuid4().hex[:6]}", "source": n2_id, "target": n3_id, "animated": True, "data": {"status": "ok"}},
                ]
                new_chains_spec.append({
                    "name": "Chaîne Multi-Agents MoE",
                    "category": "Multi-Agents MoE",
                    "description": f"3 agents spécialisés partageant 1 seul modèle chaud ({moe_model}) pour économiser la RAM.",
                    "nodes": chain_nodes,
                    "edges": chain_edges,
                    "model_label": f"{moe_model} (3 agents partagés)",
                })
            elif is_code:
                coder_model = next(
                    (m for m in (ollama_conn.available_models or []) if "coder" in m.lower()),
                    ollama_conn.default_model if ollama_conn else "qwen2.5-coder:3b",
                )
                chain_name = "Chaîne Code Local"
                chain_cat = "Développement"
                chain_nodes = [
                    {
                        "id": f"code-{uuid.uuid4().hex[:6]}",
                        "type": "agentNode",
                        "position": {"x": 120, "y": 140},
                        "data": {
                            "label": "Codeur Local",
                            "node_type": "agent",
                            "role": "Génère, corrige et explique du code propre en local.",
                            "system_prompt": "Tu es un ingénieur logiciel senior. Produis du code clair, fiable et bien structuré en français.",
                            "connector_id": ollama_conn.id if ollama_conn else "",
                            "connector_type": ollama_conn.connector_type if ollama_conn else "ollama",
                            "connector_name": ollama_conn.name if ollama_conn else "Ollama local",
                            "model": coder_model,
                            "temperature": 0.15,
                            "max_context": 16384,
                            "timeout_sec": 30,
                            "status": "operational",
                            "metrics": {"ttft_ms": 180, "tokens_per_sec": 45.0, "tokens_total": 0, "success_rate": 100.0, "executions": 0},
                        },
                    }
                ]
                new_chains_spec.append({
                    "name": chain_name,
                    "description": "Chaîne dédiée au développement local (1 modèle spécialisé code).",
                    "category": chain_cat,
                    "nodes": chain_nodes,
                    "edges": [],
                })
            else:
                gen_model = next(
                    (m for m in (ollama_conn.available_models or []) if "lfm3" in m.lower()),
                    ollama_conn.default_model if ollama_conn else "lfm3:1.7b",
                )
                new_chains_spec.append({
                    "name": "Nouvelle Chaîne IA",
                    "description": "Chaîne créée par l'Orchestrateur.",
                    "category": "Ingénierie",
                    "nodes": [
                        {
                            "id": f"ag-{uuid.uuid4().hex[:6]}",
                            "type": "agentNode",
                            "position": {"x": 120, "y": 140},
                            "data": {
                                "label": "Agent Principal",
                                "node_type": "agent",
                                "role": "Traite les requêtes locales.",
                                "system_prompt": "Réponds clairement et de façon concise en français.",
                                "connector_id": ollama_conn.id if ollama_conn else "",
                                "connector_type": ollama_conn.connector_type if ollama_conn else "ollama",
                                "connector_name": ollama_conn.name if ollama_conn else "Ollama local",
                                "model": gen_model,
                                "temperature": 0.2,
                                "max_context": 8192,
                                "timeout_sec": 25,
                                "status": "operational",
                                "metrics": {"ttft_ms": 160, "tokens_per_sec": 48.0, "tokens_total": 0, "success_rate": 100.0, "executions": 0},
                            },
                        }
                    ],
                    "edges": [],
                })

        after_desc = (
            ", ".join(f"{c['name']} ({len(c['nodes'])} bloc(s))" for c in new_chains_spec)
            if new_chains_spec
            else "Aucune chaîne"
        )
        reply_text = (
            f"Je peux supprimer les {len(all_chains)} chaîne(s) existante(s) et créer **{after_desc}**. Validez ci-dessous pour appliquer."
            if (wants_delete_all and new_chains_spec)
            else f"Je peux créer la nouvelle chaîne **{after_desc}**. Validez ci-dessous pour appliquer."
            if new_chains_spec
            else f"Je peux supprimer les {len(all_chains)} chaîne(s) existante(s). Validez ci-dessous pour confirmer."
        )
        return {
            "assistant_reply": reply_text,
            "action_type": "modify",
            "mode_used": mode_used,
            "diff_summary": [
                {
                    "field": "Chaînes de l'espace",
                    "before": f"{len(all_chains)} chaîne(s) : {old_names}",
                    "after": after_desc,
                }
            ],
            "before_snapshot": before_snapshot,
            "after_snapshot": {
                "workspace_op": True,
                "delete_all": wants_delete_all,
                "create_chains": new_chains_spec,
            },
        }

    # 1. Diagnostic / lenteur / panne
    if any(w in lowered for w in ["pourquoi", "lent", "lente", "panne", "erreur", "diagnostic", "santé", "sante", "marche pas"]):
        down_nodes = [n for n in nodes if n.get("data", {}).get("status") == "down"]
        degraded_nodes = [n for n in nodes if n.get("data", {}).get("status") == "degraded"]
        if down_nodes:
            target = down_nodes[0]
            td = target.get("data", {})
            online_alt = next((c for c in connectors if c.status == "online"), None)
            reply = llm_note or (
                f"La chaîne est actuellement **EN PANNE** à cause du bloc **{td.get('label')}** "
                f"({td.get('last_error') or 'Timeout / connexion refusée'})."
            )
            if online_alt:
                reply += (
                    f"\n\nJe peux basculer immédiatement ce bloc vers le connecteur sain "
                    f"**{online_alt.name}** (`{online_alt.default_model}`)."
                )
                after_nodes = copy.deepcopy(nodes)
                for n in after_nodes:
                    if n["id"] == target["id"]:
                        n["data"]["connector_id"] = online_alt.id
                        n["data"]["connector_name"] = online_alt.name
                        n["data"]["connector_type"] = online_alt.connector_type
                        n["data"]["model"] = online_alt.default_model
                        n["data"]["status"] = "operational"
                        n["data"]["last_error"] = None
                        n["data"]["last_error_code"] = None
                        n["data"]["metrics"]["ttft_ms"] = online_alt.last_latency_ms or 220
                return {
                    "assistant_reply": reply,
                    "action_type": "modify",
                    "mode_used": mode_used,
                    "diff_summary": [
                        {
                            "field": f"Connecteur ({td.get('label')})",
                            "before": f"{td.get('connector_name')} · {td.get('model')} (EN PANNE)",
                            "after": f"{online_alt.name} · {online_alt.default_model} (OPÉRATIONNEL)",
                        },
                        {
                            "field": "Latence estimée",
                            "before": f"{td.get('metrics', {}).get('ttft_ms', 0)} ms",
                            "after": f"{online_alt.last_latency_ms or 220} ms",
                        },
                    ],
                    "before_snapshot": before_snapshot,
                    "after_snapshot": {"nodes": after_nodes, "edges": edges},
                }

            return {
                "assistant_reply": reply,
                "action_type": "diagnostic",
                "mode_used": mode_used,
                "diff_summary": [
                    {
                        "field": f"Bloc en panne : {td.get('label')}",
                        "before": td.get("last_error") or "Connexion refusée",
                        "after": "Aucun connecteur de secours disponible",
                    }
                ],
                "before_snapshot": before_snapshot,
                "after_snapshot": None,
            }

        if degraded_nodes:
            names = ", ".join(n.get("data", {}).get("label", n["id"]) for n in degraded_nodes)
            reply = llm_note or f"La chaîne est **DÉGRADÉE** : latence élevée détectée sur {names}. Essayez de réduire `max_context` ou de basculer vers un modèle quantifié plus rapide."
        else:
            slowest = max(nodes, key=lambda x: x.get("data", {}).get("metrics", {}).get("ttft_ms", 0)) if nodes else None
            slow_info = (
                f" Le bloc le plus lent reste **{slowest['data']['label']}** ({slowest['data']['metrics'].get('ttft_ms', 0)} ms)."
                if slowest else ""
            )
            reply = llm_note or f"Tous les nœuds de **{chain.name}** sont actuellement **OPÉRATIONNELS** (latence moyenne : {chain.avg_latency_ms} ms, taux de succès : {chain.success_rate} %).{slow_info}"

        return {
            "assistant_reply": reply,
            "action_type": "diagnostic",
            "mode_used": mode_used,
            "diff_summary": [],
            "before_snapshot": before_snapshot,
            "after_snapshot": None,
        }

    # 2. Ajouter une étape (ex. "Ajoute une étape de relecture avant la sortie")
    if any(w in lowered for w in ["ajoute", "ajouter", "insère", "insere", "nouvelle étape", "nouveau bloc"]):
        new_label = "Relecture Qualité"
        new_role = "Relit et valide la cohérence technique, le ton et la conformité avant l'envoi final."
        new_prompt = "Relis la sortie précédente. Corrige toute ambiguïté, faute ou valeur incohérente sans altérer le sens."
        if "sécurité" in lowered or "securite" in lowered:
            new_label = "Contrôle Sécurité"
            new_role = "Vérifie l'absence de fuite de données sensibles et d'instructions non conformes."
            new_prompt = "Contrôle la sortie pour garantir l'absence de secrets, clés ou données personnelles non autorisées."
        elif "traduction" in lowered:
            new_label = "Traduction FR/EN"
            new_role = "Traduit et normalise la terminologie technique."
            new_prompt = "Traduis le texte en conservant rigoureusement les termes techniques et références."

        chosen_conn = _pick_connector(connectors, user_message)
        out_node = next((n for n in nodes if n.get("data", {}).get("node_type") == "output"), None)
        new_id = f"chef-{uuid.uuid4().hex[:6]}"

        if out_node:
            incoming_edges = [e for e in edges if e["target"] == out_node["id"]]
            pos_x = out_node["position"]["x"]
            pos_y = out_node["position"]["y"]
            out_node["position"]["x"] = pos_x + 265
            new_node = {
                "id": new_id,
                "type": "agentNode",
                "position": {"x": pos_x, "y": pos_y},
                "data": {
                    "label": new_label,
                    "node_type": "tool",
                    "role": new_role,
                    "system_prompt": new_prompt,
                    "connector_id": chosen_conn.id if chosen_conn else "",
                    "connector_type": chosen_conn.connector_type if chosen_conn else "llamacpp",
                    "connector_name": chosen_conn.name if chosen_conn else "Moteur local",
                    "model": chosen_conn.default_model if chosen_conn else "mistral-small-24b-instruct-q4",
                    "temperature": 0.1,
                    "max_context": 8192,
                    "timeout_sec": 15,
                    "status": "operational",
                    "metrics": {
                        "ttft_ms": chosen_conn.last_latency_ms if chosen_conn and chosen_conn.last_latency_ms else 210,
                        "tokens_per_sec": 38.0,
                        "tokens_total": 0,
                        "success_rate": 100.0,
                        "executions": 0,
                    },
                    "last_error": None,
                    "last_error_code": None,
                    "last_error_at": None,
                },
            }
            nodes.append(new_node)
            new_edges = [e for e in edges if e["target"] != out_node["id"]]
            for inc_e in incoming_edges:
                new_edges.append({
                    "id": f"e-{uuid.uuid4().hex[:6]}",
                    "source": inc_e["source"],
                    "target": new_id,
                    "animated": True,
                    "data": {"status": "ok"},
                })
            new_edges.append({
                "id": f"e-{uuid.uuid4().hex[:6]}",
                "source": new_id,
                "target": out_node["id"],
                "animated": True,
                "data": {"status": "ok"},
            })
            edges = new_edges
            prev_desc = ", ".join(e["source"] for e in incoming_edges) + f" → {out_node['data']['label']}"
            after_desc = f"... → {new_label} → {out_node['data']['label']}"
        else:
            last_node = nodes[-1] if nodes else None
            pos_x = (last_node["position"]["x"] + 265) if last_node else 100
            pos_y = last_node["position"]["y"] if last_node else 140
            new_node = {
                "id": new_id,
                "type": "agentNode",
                "position": {"x": pos_x, "y": pos_y},
                "data": {
                    "label": new_label,
                    "node_type": "tool",
                    "role": new_role,
                    "system_prompt": new_prompt,
                    "connector_id": chosen_conn.id if chosen_conn else "",
                    "connector_type": chosen_conn.connector_type if chosen_conn else "llamacpp",
                    "connector_name": chosen_conn.name if chosen_conn else "Moteur local",
                    "model": chosen_conn.default_model if chosen_conn else "mistral-small-24b-instruct-q4",
                    "temperature": 0.1,
                    "max_context": 8192,
                    "timeout_sec": 15,
                    "status": "operational",
                    "metrics": {"ttft_ms": 210, "tokens_per_sec": 38.0, "tokens_total": 0, "success_rate": 100.0, "executions": 0},
                },
            }
            nodes.append(new_node)
            if last_node:
                edges.append({"id": f"e-{uuid.uuid4().hex[:6]}", "source": last_node["id"], "target": new_id, "animated": True, "data": {"status": "ok"}})
            prev_desc = f"{len(chain.nodes or [])} nœuds"
            after_desc = f"{len(nodes)} nœuds (+ {new_label})"

        return {
            "assistant_reply": llm_note or f"J'ai préparé l'ajout du bloc **{new_label}** juste avant la sortie, branché sur **{chosen_conn.name if chosen_conn else 'Moteur local'}**.",
            "action_type": "modify",
            "mode_used": mode_used,
            "diff_summary": [
                {"field": "Nouveau bloc", "before": "Absent", "after": f"{new_label} ({new_node['data']['model']})"},
                {"field": "Topologie", "before": prev_desc, "after": after_desc},
            ],
            "before_snapshot": before_snapshot,
            "after_snapshot": {"nodes": nodes, "edges": edges},
        }

    # 3. Remplacer le modèle / connecteur d'un nœud (uniquement sur verbe d'action explicite)
    if any(w in lowered for w in ["remplace", "remplacer", "change", "changer", "bascule", "basculer", "utilise", "utiliser", "passe sur", "mets ", "mettre "]):
        target = _find_target_node(nodes, user_message)
        conn = _pick_connector(connectors, user_message)
        if target and conn:
            td = target["data"]
            old_desc = f"{td.get('connector_name') or 'Non branché'} · {td.get('model') or '—'}"
            # Détermine le modèle précis si cité (match exact d'abord, puis préfixe avant ':')
            chosen_model = None
            for candidate in (conn.available_models or []):
                if candidate.lower() in lowered:
                    chosen_model = candidate
                    break
            if not chosen_model:
                for candidate in (conn.available_models or []):
                    prefix = candidate.lower().split(":")[0]
                    if len(prefix) >= 4 and prefix in lowered:
                        chosen_model = candidate
                        break
            if not chosen_model and "qwen" in lowered:
                chosen_model = next((m for m in (conn.available_models or []) if "qwen" in m.lower()), None)
            if not chosen_model:
                chosen_model = conn.default_model
            new_desc = f"{conn.name} · {chosen_model}"

            td["connector_id"] = conn.id
            td["connector_type"] = conn.connector_type
            td["connector_name"] = conn.name
            td["model"] = chosen_model
            if conn.status == "online":
                td["status"] = "operational"
                td["last_error"] = None
                td["last_error_code"] = None
                td["metrics"]["ttft_ms"] = conn.last_latency_ms or td["metrics"].get("ttft_ms", 240)

            return {
                "assistant_reply": llm_note or f"Je propose de rebrancher le bloc **{td.get('label')}** sur **{conn.name}** (`{chosen_model}`).",
                "action_type": "modify",
                "mode_used": mode_used,
                "diff_summary": [
                    {"field": f"Moteur ({td.get('label')})", "before": old_desc, "after": new_desc},
                    {"field": "Statut cible", "before": _node_summary(next(n for n in chain.nodes if n["id"] == target["id"]))["status"], "after": td["status"]},
                ],
                "before_snapshot": before_snapshot,
                "after_snapshot": {"nodes": nodes, "edges": edges},
            }

    # 4. Modifier le System Prompt ("concis", "français", "strict", etc.)
    if any(w in lowered for w in ["prompt", "concis", "bref", "détaillé", "detaille", "rigoureux", "ton"]):
        target = _find_target_node(nodes, user_message)
        if target:
            td = target["data"]
            old_prompt = td.get("system_prompt", "") or "(vide)"
            if "concis" in lowered or "bref" in lowered or "court" in lowered:
                new_prompt = (
                    (old_prompt if old_prompt != "(vide)" else "")
                    + " Sois extrêmement concis : 5 puces maximum, va droit au résultat technique sans introduction."
                ).strip()
            elif "détaillé" in lowered or "detaille" in lowered:
                new_prompt = (
                    (old_prompt if old_prompt != "(vide)" else "")
                    + " Détaille les hypothèses, les justifications techniques et les sources vérifiées."
                ).strip()
            else:
                new_prompt = (
                    (old_prompt if old_prompt != "(vide)" else "")
                    + f" Consigne complémentaire : {user_message.strip()}."
                ).strip()
            td["system_prompt"] = new_prompt
            return {
                "assistant_reply": llm_note or f"J'ai affiné le *System Prompt* du bloc **{td.get('label')}**. Vérifiez le diff ci-dessous avant d'appliquer.",
                "action_type": "modify",
                "mode_used": mode_used,
                "diff_summary": [
                    {
                        "field": f"System Prompt ({td.get('label')})",
                        "before": old_prompt,
                        "after": new_prompt,
                    }
                ],
                "before_snapshot": before_snapshot,
                "after_snapshot": {"nodes": nodes, "edges": edges},
            }

    # 5. Supprimer un bloc intermédiaire (reconnecte automatiquement amont -> aval)
    if any(w in lowered for w in ["supprime", "supprimer", "retire", "retirer", "enlève", "enleve"]):
        target = _find_target_node(nodes, user_message)
        if target and len(nodes) > 2:
            t_id = target["id"]
            t_label = target.get("data", {}).get("label", t_id)
            t_type = target.get("data", {}).get("node_type")
            if t_type not in ("input_nas", "output"):
                incoming = [e for e in edges if e["target"] == t_id]
                outgoing = [e for e in edges if e["source"] == t_id]
                remaining_nodes = [n for n in nodes if n["id"] != t_id]
                remaining_edges = [e for e in edges if e["source"] != t_id and e["target"] != t_id]
                for inc_e in incoming:
                    for out_e in outgoing:
                        remaining_edges.append({
                            "id": f"e-{uuid.uuid4().hex[:6]}",
                            "source": inc_e["source"],
                            "target": out_e["target"],
                            "animated": True,
                            "data": {"status": "ok"},
                        })
                return {
                    "assistant_reply": llm_note or f"Je propose de retirer le bloc **{t_label}** et de reconnecter directement l'amont à l'aval.",
                    "action_type": "modify",
                    "mode_used": mode_used,
                    "diff_summary": [
                        {"field": "Bloc supprimé", "before": t_label, "after": "Retiré du graphe"},
                        {"field": "Topologie", "before": f"{len(nodes)} nœuds", "after": f"{len(remaining_nodes)} nœuds (liens reconnectés)"},
                    ],
                    "before_snapshot": before_snapshot,
                    "after_snapshot": {"nodes": remaining_nodes, "edges": remaining_edges},
                }

    # 6. Température
    temp_match = re.search(r"temp[eé]rature\s*(?:à|a|=|:)?\s*(\d+(?:[.,]\d+)?)", lowered)
    if temp_match:
        new_temp = max(0.0, min(1.5, float(temp_match.group(1).replace(",", "."))))
        target = _find_target_node(nodes, user_message)
        if target:
            old_temp = target["data"].get("temperature", 0.2)
            target["data"]["temperature"] = new_temp
            return {
                "assistant_reply": llm_note or f"Ajustement de la température du bloc **{target['data']['label']}** à `{new_temp}`.",
                "action_type": "modify",
                "mode_used": mode_used,
                "diff_summary": [
                    {"field": f"Température ({target['data']['label']})", "before": str(old_temp), "after": str(new_temp)}
                ],
                "before_snapshot": before_snapshot,
                "after_snapshot": {"nodes": nodes, "edges": edges},
            }

    # 7. Questions d'état / inventaire sur les chaînes actives du tenant
    if any(
        w in lowered
        for w in ["état", "etat", "statut", "quelles chaînes", "quelles chaines", "mes chaînes", "mes chaines", "combien", "liste", "résumé", "resume"]
    ):
        all_chains = (
            db.query(AgentChain)
            .filter(AgentChain.tenant_id == chain.tenant_id)
            .order_by(AgentChain.updated_at.desc())
            .all()
        )
        lines = [f"Voici l'état en direct de vos **{len(all_chains)} chaîne(s)** :"]
        for ch in all_chains:
            ch_models = [
                n.get("data", {}).get("model")
                for n in (ch.nodes or [])
                if isinstance(n, dict) and n.get("data", {}).get("model")
            ]
            mdl_str = ", ".join(f"`{m}`" for m in dict.fromkeys(ch_models)) or "aucun modèle"
            lines.append(
                f"- **{ch.name}** (`{ch.status}`) — {len(ch.nodes or [])} blocs · {mdl_str} · `{ch.avg_latency_ms} ms` · {ch.total_executions} exéc."
            )
        return {
            "assistant_reply": "\n".join(lines),
            "action_type": "diagnostic",
            "mode_used": "live_db",
            "diff_summary": [],
            "before_snapshot": before_snapshot,
            "after_snapshot": None,
        }

    # Fallback explicite & utile
    return {
        "assistant_reply": llm_note or (
            "Je suis le **Chef** de cette chaîne. Voici ce que je peux analyser ou modifier pour vous :\n"
            "- *« Pourquoi cette chaîne est lente ? »*\n"
            "- *« Remplace le modèle d'audit par Ollama Qwen »*\n"
            "- *« Rends le prompt de synthèse plus concis »*\n"
            "- *« Ajoute une étape de relecture avant la sortie »*\n"
            "- *« Passe la température à 0.1 »*"
        ),
        "action_type": "diagnostic",
        "mode_used": mode_used,
        "diff_summary": [],
        "before_snapshot": before_snapshot,
        "after_snapshot": None,
    }
