"""Planificateur & moteur d'exécution autonome (mode tableau n8n dynamique).

Remplace le besoin de chaînes d'agents statiques pré-câblées :
1. L'Orchestrateur (Boss) analyse la demande entrante, nettoie/enrichit le brief
   et construit dynamiquement la colonne des agents à mobiliser (1 à 3 étapes)
   en fonction du besoin ET des modèles réellement exécutables sur ce PC (RAM/VRAM/disque).
2. Le moteur exécute la colonne séquentiellement : chaque agent reçoit le brief
   modifié par l'Orchestrateur, son objectif précis, le résultat de l'agent précédent
   et l'identité du prochain agent destinataire du relais.
3. Chaque étape met à jour la trace graphique live (`PromptTrace`) pour un suivi
   visuel en temps réel dans le Cockpit Nexus.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.data.ecosystem_presets import (
    ECOSYSTEM_AGENTS,
    get_ecosystem_agent,
    resolve_agent_for_tier,
)
from app.services.boss_router import (
    VALID_AGENT_KEYS,
    correct_prompt_for_dispatch,
    get_installed_models_cached,
    model_fits_vram_with_context,
    resolve_boss_model_for_tier,
    vram_coordinator,
)
from app.services.prompt_trace import make_trace_step, update_live_trace
from app.services.skill_guardrails import (
    _extract_first_json_object,
    apply_skill_guardrails,
    strip_think_tags,
)

MAX_DYNAMIC_STEPS = 3

PLANNER_SYSTEM_PROMPT = (
    "Tu es le Planificateur Autonome Nexus (mode tableau n8n).\n"
    "À partir de la demande utilisateur, produis UNIQUEMENT un JSON strict :\n"
    '{"brief": "<demande clarifiée en 1-2 phrases>", "steps": [{"agent": "<agent-key>", "objective": "<tâche précise>"}]}\n'
    "RÈGLES :\n"
    "1. Choisis 2 à 3 agents ordonnés dans `steps` pour les tâches multi-étapes (max 3, pas de doublons consécutifs).\n"
    "2. Agents valides : agent-coder, agent-auditor, agent-devops, agent-rag-support, agent-verifier, "
    "agent-sales, agent-finance-json, agent-legal, agent-erp, agent-analyst, agent-web-search, agent-reasoner.\n"
    "3. Exemple code + audit sécurité : [{\"agent\":\"agent-coder\",\"objective\":\"Écrire le code propre et sécurisé\"}, "
    "{\"agent\":\"agent-auditor\",\"objective\":\"Auditer la sécurité OWASP et fournir le code final validé\"}].\n"
    "4. Garde la langue de l'utilisateur dans `brief` et `objective`."
)

_KEYWORD_AGENT_RULES: List[Tuple[re.Pattern[str], str, str]] = [
    (
        re.compile(r"\b(code|python|typescript|javascript|fonction|script|api|sql|c\+\+|rust|algorithme|bug|corrig|optimis)\b", re.IGNORECASE),
        "agent-coder",
        "Concevoir et implémenter le code demandé",
    ),
    (
        re.compile(r"\b(audit|s[eé]curit[eé]|owasp|sqli|injection|faille|vuln[eé]rabilit[eé]|revue)\b", re.IGNORECASE),
        "agent-auditor",
        "Auditer la sécurité, détecter les failles et valider la version finale",
    ),
    (
        re.compile(r"\b(docker|dockerfile|linux|bash|shell|tcp|r[eé]seau|systemd|nginx|ci/cd|d[eé]ploi|devops)\b", re.IGNORECASE),
        "agent-devops",
        "Fournir la configuration infrastructure/DevOps sécurisée",
    ),
    (
        re.compile(r"\b(facture|tva|ttc|ht|comptab|bilan|budget)\b", re.IGNORECASE),
        "agent-finance-json",
        "Extraire et vérifier les montants financiers (HT/TVA/TTC)",
    ),
    (
        re.compile(r"\b(contrat|clause|juridique|rgpd|p[eé]nalit[eé]|reconduction|l[eé]gal)\b", re.IGNORECASE),
        "agent-legal",
        "Analyser les clauses et risques juridiques",
    ),
    (
        re.compile(r"\b(erp|odoo|sku|commande|stock|approvisionnement)\b", re.IGNORECASE),
        "agent-erp",
        "Structurer les données ERP/commandes avec validation",
    ),
    (
        re.compile(r"\b(email|mail|devis|client|relance|commercial|prospect)\b", re.IGNORECASE),
        "agent-sales",
        "Rédiger la communication commerciale claire et professionnelle",
    ),
    (
        re.compile(r"\b(archive|document|proc[eé]dure|rag|base\s+interne|fiche|sav|support)\b", re.IGNORECASE),
        "agent-rag-support",
        "Exploiter la documentation interne et synthétiser les faits",
    ),
    (
        re.compile(r"\b(v[eé]rifi|contr[oô]l|compar|coherence|coh[eé]rence|chiffre)\b", re.IGNORECASE),
        "agent-verifier",
        "Vérifier la cohérence finale, les chiffres et l'absence d'erreurs",
    ),
    (
        re.compile(r"\b(synth[eè]se|r[eé]sum[eé]|rapport|r[eé]union|d[eé]cision|plan\s+d'action)\b", re.IGNORECASE),
        "agent-analyst",
        "Produire une synthèse structurée (Décisions, Actions, Risques)",
    ),
]


def _model_is_installed(model: str, installed: List[str]) -> Optional[str]:
    """Retourne le nom exact installé dans Ollama si `model` est présent, sinon None."""
    m = (model or "").strip()
    if not m or not installed:
        return None
    if m in installed:
        return m
    if ":" not in m and f"{m}:latest" in installed:
        return f"{m}:latest"
    base = m.split(":")[0]
    for cand in installed:
        if cand == m or cand.startswith(f"{m}:") or cand.split(":")[0] == base:
            return cand
    return None


def _pick_runnable_model_for_agent(
    agent_key: str,
    tier_id: str,
    installed_models: List[str],
    boss_model: str,
) -> Tuple[str, str]:
    """Choisit le meilleur modèle réellement exécutable sur ce PC pour `agent_key`.

    Retourne `(model_name, selection_note)`.
    - Priorité 1 : modèle recommandé du palier s'il est installé et tient en VRAM.
    - Priorité 2 : modèle coder installé pour les agents code/audit/devops.
    - Priorité 3 : Boss chaud déjà installé (zéro crash si un modèle spécialiste manque).
    """
    ag = get_ecosystem_agent(agent_key)
    if not ag:
        return boss_model, "repli Boss (agent générique)"

    resolved = resolve_agent_for_tier(ag, tier_id)
    preferred = str(resolved.get("recommended_model") or "").strip()

    # Si Ollama n'a retourné aucune liste (ex. mock/tests), on respecte le palier
    if not installed_models:
        return preferred or boss_model, f"palier {tier_id}"

    exact = _model_is_installed(preferred, installed_models)
    if exact and model_fits_vram_with_context(exact, 8192):
        return exact, f"spécialiste {tier_id} installé"

    # Pour code/audit/devops : préfère un modèle coder installé si disponible et compatible VRAM
    if agent_key in ("agent-coder", "agent-auditor", "agent-devops"):
        for cand in installed_models:
            low = cand.lower()
            if "coder" in low and "embed" not in low and model_fits_vram_with_context(cand, 8192):
                return cand, "modèle codeur local disponible"

    # Sinon repli propre sur le Boss chaud (zéro téléchargement bloquant, zéro OOM)
    boss_exact = _model_is_installed(boss_model, installed_models)
    if boss_exact:
        return boss_exact, f"adapté au PC (Boss chaud {boss_exact})"

    non_embed = [m for m in installed_models if "embed" not in m.lower() and "bge-" not in m.lower()]
    if non_embed:
        return non_embed[0], f"modèle local disponible ({non_embed[0]})"
    return preferred or boss_model, "modèle par défaut"


def _heuristic_steps_from_prompt(prompt: str) -> List[Dict[str, str]]:
    """Construit une séquence déterministe de 2 agents si le LLM planificateur ne renvoie pas un JSON valide."""
    found: List[Dict[str, str]] = []
    seen: set[str] = set()
    for pat, akey, obj in _KEYWORD_AGENT_RULES:
        if pat.search(prompt or "") and akey not in seen:
            seen.add(akey)
            found.append({"agent": akey, "objective": obj})
            if len(found) >= MAX_DYNAMIC_STEPS:
                break

    if len(found) >= 2:
        return found
    if len(found) == 1:
        primary = found[0]["agent"]
        if primary == "agent-coder":
            found.append({"agent": "agent-auditor", "objective": "Auditer la sécurité et valider le code final"})
        else:
            found.append({"agent": "agent-verifier", "objective": "Vérifier l'exactitude et synthétiser la réponse finale"})
        return found

    return [
        {"agent": "agent-coder", "objective": "Traiter la demande technique principale"},
        {"agent": "agent-auditor", "objective": "Vérifier la qualité, la sécurité et livrer la réponse finale"},
    ]


def format_plan_board_summary(plan: Dict[str, Any]) -> str:
    """Formate le tableau d'exécution autonome pour l'affichage dans le log de graphe Nexus."""
    lines: List[str] = []
    orig = (plan.get("original_prompt") or "").strip()
    brief = (plan.get("brief") or "").strip()
    if brief and brief != orig:
        lines.append(f"Brief modifié par l'Orchestrateur : {brief}")
    elif brief:
        lines.append(f"Brief Orchestrateur : {brief}")

    steps = plan.get("steps") or []
    if steps:
        lines.append(f"Tableau autonome ({len(steps)} agent(s) · palier {plan.get('tier', 'T5')}) :")
        for st in steps:
            nxt = st.get("next_label") or "Réponse finale"
            lines.append(
                f"  {int(st.get('index', 0)) + 1}. {st.get('label')} [{st.get('model')}] "
                f"— {st.get('objective')}  →  {nxt}"
            )
    return "\n".join(lines)


async def build_dynamic_agent_plan(
    *,
    prompt: str,
    tier_id: str,
    boss_decision: Optional[Dict[str, Any]] = None,
    installed_models: Optional[List[str]] = None,
    ollama_root: str = "http://127.0.0.1:11434",
) -> Dict[str, Any]:
    """Construit dynamiquement le tableau d'agents (brief + colonne ordonnée adaptée au matériel)."""
    t0 = time.perf_counter()
    avail: List[str] = list(installed_models or [])
    if not avail:
        try:
            async with httpx.AsyncClient(timeout=5.0, verify=False, trust_env=False) as client:
                avail = await get_installed_models_cached(client, ollama_root)
        except Exception:
            avail = []

    boss_model = (
        (boss_decision.get("boss_model") if boss_decision else None)
        or resolve_boss_model_for_tier(tier_id, avail)
    )

    # 1. Correction orthographique / nettoyage du brief par l'Orchestrateur
    cleaned_prompt = await correct_prompt_for_dispatch(
        prompt,
        boss_decision=boss_decision,
        boss_model=boss_model,
        ollama_root=ollama_root,
    )

    # 2. Planification dynamique via le Boss (JSON compact) avec filet de sécurité déterministe
    raw_steps: List[Dict[str, str]] = []
    brief = cleaned_prompt
    planner_source = "heuristic"

    try:
        async with httpx.AsyncClient(timeout=45.0, verify=False, trust_env=False) as client:
            async with vram_coordinator.acquire(boss_model, boss_model, ollama_root=ollama_root):
                r = await client.post(
                    f"{ollama_root}/api/chat",
                    json={
                        "model": boss_model,
                        "stream": False,
                        "think": False,
                        "format": "json",
                        "keep_alive": "15m",
                        "messages": [
                            {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
                            {"role": "user", "content": f"Demande utilisateur :\n{cleaned_prompt[:900]}"},
                        ],
                        "options": {"temperature": 0.0, "num_predict": 220},
                    },
                )
            if r.status_code == 200:
                msg_obj = (r.json().get("message") or {})
                txt = strip_think_tags(msg_obj.get("content") or msg_obj.get("thinking") or "")
                parsed = _extract_first_json_object(txt)
                if isinstance(parsed, dict):
                    cand_brief = str(parsed.get("brief") or "").strip()
                    if cand_brief and len(cand_brief) >= 6:
                        brief = cand_brief
                    cand_steps = parsed.get("steps")
                    if isinstance(cand_steps, list):
                        for item in cand_steps:
                            if not isinstance(item, dict):
                                continue
                            akey = str(item.get("agent") or "").strip().lower()
                            if akey not in VALID_AGENT_KEYS:
                                continue
                            if raw_steps and raw_steps[-1]["agent"] == akey:
                                continue
                            obj = str(item.get("objective") or "").strip() or "Exécuter sa spécialité"
                            raw_steps.append({"agent": akey, "objective": obj[:200]})
                            if len(raw_steps) >= MAX_DYNAMIC_STEPS:
                                break
                        if raw_steps:
                            planner_source = "boss_llm"
    except Exception:
        pass

    if not raw_steps:
        raw_steps = _heuristic_steps_from_prompt(cleaned_prompt)
        planner_source = "heuristic"

    # 3. Résolution matérielle (modèle réellement exécutable pour chaque agent) + chaînage des relais
    resolved_steps: List[Dict[str, Any]] = []
    for idx, st in enumerate(raw_steps):
        akey = st["agent"]
        ag_obj = get_ecosystem_agent(akey) or ECOSYSTEM_AGENTS[0]
        resolved_ag = resolve_agent_for_tier(ag_obj, tier_id)
        runnable_model, sel_note = _pick_runnable_model_for_agent(
            akey, tier_id, avail, boss_model
        )
        resolved_steps.append({
            "index": idx,
            "agent_key": akey,
            "label": resolved_ag["name"],
            "role": resolved_ag.get("role") or "",
            "skills": list(resolved_ag.get("skills") or []),
            "system_prompt": resolved_ag.get("system_prompt") or "",
            "model": runnable_model,
            "model_note": sel_note,
            "objective": st["objective"],
            "next_agent": None,
            "next_label": None,
            "status": "planned",
        })

    for idx in range(len(resolved_steps)):
        if idx + 1 < len(resolved_steps):
            resolved_steps[idx]["next_agent"] = resolved_steps[idx + 1]["agent_key"]
            resolved_steps[idx]["next_label"] = resolved_steps[idx + 1]["label"]

    plan = {
        "original_prompt": prompt,
        "brief": brief,
        "tier": tier_id,
        "boss_model": boss_model,
        "planner_source": planner_source,
        "planning_ms": int((time.perf_counter() - t0) * 1000),
        "installed_models_count": len(avail),
        "vram_aware": True,
        "steps": resolved_steps,
    }
    plan["summary"] = format_plan_board_summary(plan)
    return plan


async def execute_dynamic_plan(
    *,
    plan: Dict[str, Any],
    user_input: str,
    rag_ctx: str = "",
    client_sys_ctx: str = "",
    max_tokens: int = 1024,
    live_trace_id: Optional[str] = None,
    ollama_root: str = "http://127.0.0.1:11434",
) -> Dict[str, Any]:
    """Exécute séquentiellement la colonne d'agents planifiée en transmettant chaque relais au suivant."""
    t_total = time.perf_counter()
    steps_cfg: List[Dict[str, Any]] = list(plan.get("steps") or [])
    boss_model = str(plan.get("boss_model") or "")
    brief = str(plan.get("brief") or user_input).strip()
    total_steps = len(steps_cfg)
    plan_title = " → ".join(st["label"] for st in steps_cfg) if steps_cfg else "Plan Autonome"

    trace_steps: List[Dict[str, Any]] = [
        make_trace_step(
            index=0,
            node_id="boss-planner",
            label="Orchestrateur (Tableau Autonome)",
            role="boss",
            model=boss_model,
            latency_ms=int(plan.get("planning_ms") or 0),
            status="ok",
            input_message=user_input,
            output_message=plan.get("summary") or brief,
            handoff_label=(
                f"Plan {total_steps} étape(s) → {steps_cfg[0]['label']}"
                if steps_cfg
                else "Direct"
            ),
        )
    ]

    if live_trace_id:
        update_live_trace(
            live_trace_id,
            chain_id="dynamic-plan",
            chain_name=f"Autonome : {plan_title}",
            route_type="dynamic_plan",
            steps=list(trace_steps),
        )

    previous_output = ""
    total_tokens = 0
    models_used: List[str] = [boss_model] if boss_model else []
    run_status = "completed"

    # Tableau lisible transmis à chaque agent pour qu'il sache exactement qui passe après lui
    board_overview = "\n".join(
        f"- Étape {i + 1}/{total_steps} : {st['label']} ({st['model']}) — {st['objective']}"
        + (f" → transmet à {st['next_label']}" if st.get("next_label") else " → réponse finale utilisateur")
        for i, st in enumerate(steps_cfg)
    )

    async with httpx.AsyncClient(timeout=300.0, verify=False, trust_env=False) as client:
        for i, st in enumerate(steps_cfg):
            step_idx = i + 1
            agent_key = st["agent_key"]
            label = st["label"]
            model = st["model"]
            next_label = st.get("next_label")
            handoff_lbl = f"Relais ({step_idx}/{total_steps}) → {next_label}" if next_label else "Réponse finale"

            if model and model not in models_used:
                models_used.append(model)

            step_user_parts = [
                f"=== TABLEAU D'ORCHESTRATION NEXUS (Étape {step_idx}/{total_steps}) ===",
                board_overview,
                "",
                f"Votre rôle : {label}",
                f"Votre objectif précis : {st['objective']}",
                f"Destinataire suivant : {next_label or 'Utilisateur final (produisez la réponse finale complète et propre)'}",
                "",
                f"Brief de l'Orchestrateur :\n{brief}",
            ]
            if rag_ctx:
                step_user_parts.append(f"\nContexte Salle d'archives (RAG) :\n{rag_ctx[:2000]}")
            if previous_output:
                step_user_parts.append(
                    f"\nTravail reçu de l'agent précédent ({steps_cfg[i - 1]['label']}) :\n{previous_output}"
                )
            step_user_msg = "\n".join(step_user_parts)

            if next_label:
                sys_prompt = (
                    (st.get("system_prompt") or f"Tu es {label}, spécialiste Nexus.")
                    + "\nRespecte strictement la langue de l'utilisateur. "
                    + f"Produis une sortie claire, complète et exploitable que l'agent suivant ({next_label}) pourra reprendre directement."
                    + (client_sys_ctx if client_sys_ctx else "")
                )
            else:
                # Étape finale : ne pas laisser un prompt d'audit/vérification écraser le livrable précédent
                base_final_sys = (
                    f"Tu es {label}, étape finale du tableau autonome Nexus."
                    if (previous_output and agent_key in ("agent-auditor", "agent-verifier"))
                    else (st.get("system_prompt") or f"Tu es {label}, spécialiste Nexus.")
                )
                sys_prompt = (
                    base_final_sys
                    + "\nRÈGLES STRICTES POUR L'ÉTAPE FINALE :\n"
                    + "1. Respecte strictement la langue de l'utilisateur.\n"
                    + "2. Si un agent précédent a produit du code, un JSON, un email ou un document, INCLUS TOUJOURS la version finale validée ou corrigée complète dans ta réponse.\n"
                    + "3. Pour un audit ou une vérification : ne signale QUE les anomalies réelles (ne liste JAMAIS de faux positifs « inutile / non applicable » et ne te répète jamais). Si le livrable est conforme, valide-le en 2–3 lignes concises puis fournis la version finale complète."
                    + (client_sys_ctx if client_sys_ctx else "")
                )

            running_step = make_trace_step(
                index=step_idx,
                node_id=f"dyn-{step_idx}-{agent_key}",
                label=label,
                role="agent",
                model=model,
                status="running",
                input_message=step_user_msg,
                output_message=f"Exécution sur {model}...",
                handoff_label=handoff_lbl,
            )
            trace_steps.append(running_step)
            if live_trace_id:
                update_live_trace(live_trace_id, upsert_step=running_step)

            st_t0 = time.perf_counter()
            step_out = ""
            tok_in = 0
            tok_out = 0
            err_msg: Optional[str] = None
            try:
                async with vram_coordinator.acquire(model, boss_model, ollama_root=ollama_root):
                    r = await client.post(
                        f"{ollama_root}/api/chat",
                        json={
                            "model": model,
                            "stream": False,
                            "think": False,
                            "keep_alive": "10m",
                            "messages": [
                                {"role": "system", "content": sys_prompt},
                                {"role": "user", "content": step_user_msg},
                            ],
                            "options": {
                                "temperature": 0.15 if agent_key in ("agent-coder", "agent-auditor", "agent-verifier") else 0.25,
                                "repeat_penalty": 1.12,
                                "num_predict": max(256, int(max_tokens or 1024)),
                            },
                        },
                    )
                if r.status_code != 200:
                    err_msg = f"Ollama HTTP {r.status_code}: {r.text[:200]}"
                    run_status = "error"
                else:
                    data = r.json()
                    msg_obj = data.get("message") or {}
                    raw_out = strip_think_tags(msg_obj.get("content") or msg_obj.get("thinking") or "").strip()
                    step_out = apply_skill_guardrails(
                        raw_out,
                        list(st.get("skills") or []),
                        user_input=brief,
                        label=label,
                    )
                    tok_in = int(data.get("prompt_eval_count") or 0)
                    tok_out = int(data.get("eval_count") or max(1, len(step_out) // 4))
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                run_status = "error"

            st_ms = int((time.perf_counter() - st_t0) * 1000)
            tps = round((tok_out / (st_ms / 1000.0)), 1) if st_ms > 0 and tok_out > 0 else 0.0
            total_tokens += tok_in + tok_out

            done_step = make_trace_step(
                index=step_idx,
                node_id=f"dyn-{step_idx}-{agent_key}",
                label=label,
                role="agent",
                model=model,
                latency_ms=st_ms,
                tokens_in=tok_in,
                tokens_out=tok_out,
                tokens_per_sec=tps,
                status="error" if err_msg else "ok",
                input_message=step_user_msg,
                output_message=step_out if step_out else (err_msg or ""),
                handoff_label=handoff_lbl,
                error=err_msg,
            )
            trace_steps[-1] = done_step
            st["status"] = "error" if err_msg else "completed"
            st["latency_ms"] = st_ms
            st["tokens_out"] = tok_out
            if live_trace_id:
                update_live_trace(live_trace_id, upsert_step=done_step)

            if err_msg:
                if not previous_output:
                    previous_output = f"Erreur lors de l'étape {label} ({model}) : {err_msg}"
                break
            previous_output = step_out

    return {
        "final_output": previous_output,
        "steps": trace_steps,
        "total_tokens": total_tokens,
        "total_latency_ms": int((time.perf_counter() - t_total) * 1000),
        "models_used": models_used,
        "plan": plan,
        "plan_title": plan_title,
        "run_status": run_status,
    }
