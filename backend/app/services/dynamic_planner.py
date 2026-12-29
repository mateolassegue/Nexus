"""Planificateur & moteur d'exécution autonome (mode tableau n8n dynamique).

Principes clés :
1. **Messages proportionnés à la demande** : format structuré ultra-compact en
   **anglais concis** (`step / task / artifact / notes`), sans double en-tête
   imbriqué ni prose superflue. La taille du message s'adapte à la complexité
   du prompt client (`compact` / `standard` / `detailed`).
2. **Outils ciblés par l'Orchestrateur + demande à la volée (`need_tool`)** :
   - L'Orchestrateur n'assigne à chaque étape que les outils réellement utiles
     (`rag_search`, `web_search`, `python_syntax_check` — ou `[]` si inutile,
     zéro injection RAG hors sujet).
   - Si l'Orchestrateur a oublié un outil, n'importe quel agent aval peut le
     demander explicitement (`need_tool: <outil>` + `query: <requête>`) :
     Nexus exécute l'outil en direct, l'affiche dans le log de graphe et
     transmet le résultat compact à l'agent (plafonné à 1 escalade par étape).
3. **Transcription finale** : le modèle chaud transcrit le livrable structuré
   anglais en réponse naturelle dans la langue exacte de l'utilisateur (`fr`, `en`).
"""

from __future__ import annotations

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
    get_installed_models_cached,
    model_fits_vram_with_context,
    resolve_boss_model_for_tier,
    vram_coordinator,
)
from app.services.local_rag import search_tenant_documents
from app.services.prompt_trace import make_trace_step, update_live_trace
from app.services.skill_guardrails import (
    _extract_first_json_object,
    apply_skill_guardrails,
    check_python_syntax,
    strip_think_tags,
)
from app.services.web_search import fetch_live_web_context

MAX_DYNAMIC_STEPS = 3
AVAILABLE_INTERNAL_TOOLS = ("rag_search", "web_search", "python_syntax_check")
VALID_INTERNAL_TOOLS = set(AVAILABLE_INTERNAL_TOOLS)

PLANNER_SYSTEM_PROMPT_EN = (
    "You are the Nexus Autonomous Planner.\n"
    "Output ONLY compact JSON in concise ENGLISH:\n"
    '{"brief_en": "<1 short sentence>", "steps": [{"agent": "<key>", "objective_en": "<short task>", "tools": []}]}\n'
    "RULES:\n"
    "1. Pick 2-3 ordered agents in `steps` (max 3, no consecutive duplicates).\n"
    "2. Valid agents: agent-coder, agent-auditor, agent-devops, agent-rag-support, agent-verifier, "
    "agent-sales, agent-finance-json, agent-legal, agent-erp, agent-analyst, agent-web-search, agent-reasoner.\n"
    "3. Valid optional `tools` per step (ONLY include if strictly needed, otherwise `[]`):\n"
    "   - `rag_search`: ONLY for company internal docs/archives/procedures/clients\n"
    "   - `web_search`: ONLY for live weather/news/internet facts\n"
    "   - `python_syntax_check`: ONLY to verify Python code syntax\n"
    "4. Keep `brief_en` and `objective_en` ultra-concise (proportional to prompt size) and in ENGLISH."
)

_FRENCH_MARKERS_RE = re.compile(
    r"[éèêëàâäîïôöùûüçœ]|\b(le|la|les|des|une|un|pour|avec|sans|puis|dans|sur|fais|écris|ecris|audite|vérifie|verifie|bonjour|merci|comment|pourquoi|fonction|fichier)\b",
    re.IGNORECASE,
)

_NEED_TOOL_RE = re.compile(
    r"^\s*need_tool\s*:\s*([a-zA-Z0-9_-]+)\s*(?:\|\s*query\s*:\s*(.+))?$",
    re.IGNORECASE | re.MULTILINE,
)
_QUERY_LINE_RE = re.compile(r"^\s*query\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE)

_KEYWORD_AGENT_RULES: List[Tuple[re.Pattern[str], str, str, List[str]]] = [
    (
        re.compile(r"\b(code|python|typescript|javascript|fonction|function|script|api|sql|c\+\+|rust|algorithme|bug|corrig|optimis)\b", re.IGNORECASE),
        "agent-coder",
        "Write clean, secure code",
        [],
    ),
    (
        re.compile(r"\b(audit|s[eé]curit[eé]|security|owasp|sqli|injection|faille|vuln[eé]rabilit[eé]|revue|review)\b", re.IGNORECASE),
        "agent-auditor",
        "Audit OWASP security and return validated code",
        ["python_syntax_check"],
    ),
    (
        re.compile(r"\b(docker|dockerfile|linux|bash|shell|tcp|r[eé]seau|network|systemd|nginx|ci/cd|d[eé]ploi|devops)\b", re.IGNORECASE),
        "agent-devops",
        "Provide hardened DevOps config",
        [],
    ),
    (
        re.compile(r"\b(facture|invoice|tva|vat|ttc|ht|comptab|bilan|budget)\b", re.IGNORECASE),
        "agent-finance-json",
        "Extract/verify HT/VAT/TTC as JSON",
        [],
    ),
    (
        re.compile(r"\b(contrat|contract|clause|juridique|legal|rgpd|gdpr|p[eé]nalit[eé]|reconduction)\b", re.IGNORECASE),
        "agent-legal",
        "Analyze legal clauses and risks",
        [],
    ),
    (
        re.compile(r"\b(erp|odoo|sku|commande|order|stock|inventory)\b", re.IGNORECASE),
        "agent-erp",
        "Build validated ERP order JSON",
        [],
    ),
    (
        re.compile(r"\b(email|mail|devis|quote|client|relance|commercial|prospect)\b", re.IGNORECASE),
        "agent-sales",
        "Draft concise B2B commercial email",
        [],
    ),
    (
        re.compile(r"\b(archive|document|proc[eé]dure|rag|base\s+interne|fiche|sav|support|misra|alpha\s+[eé]lectronique)\b", re.IGNORECASE),
        "agent-rag-support",
        "Extract relevant facts from internal archives",
        ["rag_search"],
    ),
    (
        re.compile(r"\b(m[eé]t[eé]o|actualit[eé]|news|internet|web\s+live|aujourd'hui)\b", re.IGNORECASE),
        "agent-web-search",
        "Fetch live web information",
        ["web_search"],
    ),
    (
        re.compile(r"\b(v[eé]rifi|verify|contr[oô]l|compar|coh[eé]rence|chiffre)\b", re.IGNORECASE),
        "agent-verifier",
        "Verify factual/numeric accuracy",
        [],
    ),
    (
        re.compile(r"\b(synth[eè]se|summary|r[eé]sum[eé]|rapport|report|r[eé]union|meeting|d[eé]cision)\b", re.IGNORECASE),
        "agent-analyst",
        "Synthesize Decisions/Actions/Risks",
        [],
    ),
]


def detect_user_language(text: str) -> str:
    """Détecte la langue principale du prompt utilisateur ('fr' ou 'en')."""
    s = (text or "").strip()
    if not s:
        return "fr"
    if _FRENCH_MARKERS_RE.search(s):
        return "fr"
    return "en"


def compute_size_profile(prompt: str) -> Dict[str, Any]:
    """Dimensionne la compacité et le budget tokens selon la taille de la demande."""
    n = len((prompt or "").strip())
    if n <= 260:
        return {
            "mode": "compact",
            "step_max_tokens": 260,
            "transcribe_max_tokens": 360,
            "style_rule": "COMPACT MODE (short request): minimal clean deliverable (no verbose docstrings/examples), max 2 short notes.",
        }
    if n <= 900:
        return {
            "mode": "standard",
            "step_max_tokens": 512,
            "transcribe_max_tokens": 640,
            "style_rule": "STANDARD MODE: concise complete deliverable, max 4 short bullet notes.",
        }
    return {
        "mode": "detailed",
        "step_max_tokens": 1024,
        "transcribe_max_tokens": 1024,
        "style_rule": "DETAILED MODE (complex request): full structured deliverable and crisp technical notes.",
    }


def extract_structured_body(text: str) -> str:
    """Retire l'en-tête métadonnées (`step: ...` ou `--- ... ---`) pour éviter toute double enveloppe imbriquée."""
    s = (text or "").strip()
    if not s:
        return ""
    if s.startswith("---"):
        m = re.match(r"^---\s*\n[\s\S]*?\n---\s*\n?", s)
        if m:
            s = s[m.end():].strip()
    else:
        # En-tête compact 1-2 lignes (`step: ...` / `status: ...`)
        lines = s.splitlines()
        while lines and re.match(r"^(?:step|from|to|next|status|tools|nexus_protocol|format)\s*:", lines[0].strip(), re.IGNORECASE):
            lines.pop(0)
        s = "\n".join(lines).strip()
    return s


def parse_need_tool_request(text: str) -> Optional[Tuple[str, str]]:
    """Détecte si un agent demande un outil oublié par l'Orchestrateur (`need_tool: <name>`)."""
    s = (text or "").strip()
    if not s or "need_tool" not in s.lower():
        return None
    m = _NEED_TOOL_RE.search(s)
    if not m:
        return None
    tool_name = m.group(1).strip().lower()
    if tool_name not in VALID_INTERNAL_TOOLS:
        return None
    query = (m.group(2) or "").strip()
    if not query:
        qm = _QUERY_LINE_RE.search(s)
        if qm:
            query = qm.group(1).strip()
    return tool_name, query


def build_structured_handoff_file(
    *,
    step_num: int,
    total_steps: int,
    from_id: str,
    to_id: str,
    next_id: str,
    task_en: str,
    tools: Optional[List[str]] = None,
    upstream_body: str = "",
    tool_outputs: Optional[Dict[str, str]] = None,
) -> str:
    """Construit un message structuré plat et proportionné à la demande (zéro répétition ni double header)."""
    t_list = ", ".join(tools) if tools else "none"
    lines = [
        f"step: {step_num}/{total_steps} | {from_id} -> {to_id} | next: {next_id} | tools: [{t_list}]",
        f"task: {task_en.strip()}",
    ]
    if upstream_body:
        clean_up = extract_structured_body(upstream_body)
        if clean_up:
            lines.append("upstream:")
            lines.append(clean_up)
    if tool_outputs:
        for tname, tout in tool_outputs.items():
            if tout:
                lines.append(f"tool[{tname}]:")
                lines.append(tout.strip())
    return "\n".join(lines).strip()


def ensure_structured_agent_output(
    raw_output: str,
    *,
    from_id: str,
    to_id: str,
    step_num: int,
    total_steps: int,
    status: str = "ok",
) -> str:
    """Garantit une sortie inter-IA structurée, plate et compacte."""
    body = extract_structured_body(raw_output)
    if not body:
        body = (raw_output or "").strip()
    return f"step: {step_num}/{total_steps} | {from_id} -> {to_id} | status: {status}\n{body}".strip()


async def _run_internal_tool(
    tool_name: str,
    query: str,
    *,
    tenant: Any = None,
    artifact_text: str = "",
) -> Tuple[str, str]:
    """Exécute un outil interne Nexus (`rag_search`, `web_search`, `python_syntax_check`).

    Retourne `(compact_output, short_summary)`.
    """
    t = (tool_name or "").strip().lower()
    if t == "python_syntax_check":
        target_code = artifact_text or query
        ok, err = check_python_syntax(target_code)
        if ok:
            return "syntax_ok: true", "AST Python valide"
        return f"syntax_ok: false | error: {err}", f"Erreur syntaxe: {err}"

    if t == "rag_search":
        if tenant is None:
            return "rag_hits: 0 (no tenant archives)", "0 extrait (pas d'archives)"
        try:
            res = await search_tenant_documents(tenant, query, top_k=3)
            hits = [h for h in (res.get("hits") or []) if float(h.get("score") or 0) >= 0.45]
            if not hits:
                return "rag_hits: 0", "0 extrait pertinent"
            compact_hits = "\n".join(
                f"- [{h.get('source', 'doc')}] {str(h.get('text') or '').strip()[:360]}"
                for h in hits[:3]
            )
            return compact_hits, f"{len(hits)} extrait(s) RAG"
        except Exception as exc:
            return f"rag_error: {type(exc).__name__}", "Erreur RAG"

    if t == "web_search":
        try:
            res = await fetch_live_web_context(query)
            ctx = (res.get("context_text") or "").strip()[:900]
            if not ctx:
                return "web_hits: 0", "0 résultat web"
            return ctx, str(res.get("summary_label") or "Résultats web")
        except Exception as exc:
            return f"web_error: {type(exc).__name__}", "Erreur web"

    return f"unknown_tool: {t}", f"Outil inconnu: {t}"


def _model_is_installed(model: str, installed: List[str]) -> Optional[str]:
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
    ag = get_ecosystem_agent(agent_key)
    if not ag:
        return boss_model, "Boss fallback"

    resolved = resolve_agent_for_tier(ag, tier_id)
    preferred = str(resolved.get("recommended_model") or "").strip()

    if not installed_models:
        return preferred or boss_model, f"tier {tier_id}"

    exact = _model_is_installed(preferred, installed_models)
    if exact and model_fits_vram_with_context(exact, 8192):
        return exact, f"tier {tier_id} installed specialist"

    if agent_key in ("agent-coder", "agent-auditor", "agent-devops"):
        for cand in installed_models:
            low = cand.lower()
            if "coder" in low and "embed" not in low and model_fits_vram_with_context(cand, 8192):
                return cand, "local installed coder model"

    boss_exact = _model_is_installed(boss_model, installed_models)
    if boss_exact:
        return boss_exact, f"hardware-adapted (warm Boss {boss_exact})"

    non_embed = [m for m in installed_models if "embed" not in m.lower() and "bge-" not in m.lower()]
    if non_embed:
        return non_embed[0], f"local installed model ({non_embed[0]})"
    return preferred or boss_model, "default model"


def _heuristic_steps_from_prompt(prompt: str) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for pat, akey, obj_en, tools in _KEYWORD_AGENT_RULES:
        if pat.search(prompt or "") and akey not in seen:
            seen.add(akey)
            found.append({"agent": akey, "objective": obj_en, "tools": list(tools)})
            if len(found) >= MAX_DYNAMIC_STEPS:
                break

    if len(found) >= 2:
        return found
    if len(found) == 1:
        primary = found[0]["agent"]
        if primary == "agent-coder":
            found.append({"agent": "agent-auditor", "objective": "Audit OWASP security and return validated code", "tools": ["python_syntax_check"]})
        else:
            found.append({"agent": "agent-verifier", "objective": "Verify accuracy and prepare final artifact", "tools": []})
        return found

    return [
        {"agent": "agent-coder", "objective": "Implement primary technical solution", "tools": []},
        {"agent": "agent-auditor", "objective": "Audit security/logic and return validated artifact", "tools": []},
    ]


def format_plan_board_summary(plan: Dict[str, Any]) -> str:
    """Formate le tableau autonome compact (proportionné à la demande) pour le log de graphe."""
    steps = plan.get("steps") or []
    mem_tag = ""
    if plan.get("planner_source") == "routine_memory":
        pct = int(round(float(plan.get("routine_similarity") or 1.0) * 100))
        mem_tag = f" | 🧠 routine_memory ({pct}%)"
    lines = [
        f"plan: {plan.get('tier', 'T5')} | mode: {plan.get('size_mode', 'compact')} | lang: {plan.get('user_lang', 'fr')}->en | {len(steps)} steps{mem_tag}",
        f"brief: {str(plan.get('brief') or '').strip()}",
    ]
    for st in steps:
        nxt = st.get("next_agent") or "transcriber"
        t_str = ",".join(st.get("tools") or []) or "none"
        lines.append(
            f"{int(st.get('index', 0)) + 1}. {st.get('agent_key')} [{st.get('model')}] tools=[{t_str}] -> {nxt}"
        )
    return "\n".join(lines)


async def build_dynamic_agent_plan(
    *,
    prompt: str,
    tier_id: str,
    boss_decision: Optional[Dict[str, Any]] = None,
    installed_models: Optional[List[str]] = None,
    routine_match: Optional[Dict[str, Any]] = None,
    ollama_root: str = "http://127.0.0.1:11434",
) -> Dict[str, Any]:
    """Construit dynamiquement le tableau d'agents compact en anglais + sélection des outils utiles."""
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
    user_lang = detect_user_language(prompt)
    size_prof = compute_size_profile(prompt)

    raw_steps: List[Dict[str, Any]] = []
    brief_en = prompt.strip()
    planner_source = "heuristic"
    routine_sim = 0.0

    # Fast-Replay depuis la Mémoire des Routines : 0 appel LLM de planification (~15 ms) !
    if (
        isinstance(routine_match, dict)
        and routine_match.get("match_tier") == "fast_replay"
        and isinstance(routine_match.get("routine"), dict)
        and routine_match["routine"].get("kind") == "dynamic_plan"
        and routine_match["routine"].get("plan_steps")
    ):
        rtn = routine_match["routine"]
        routine_sim = float(routine_match.get("similarity") or 1.0)
        for item in rtn["plan_steps"][:MAX_DYNAMIC_STEPS]:
            akey = str(item.get("agent_key") or "").strip().lower()
            if akey in VALID_AGENT_KEYS:
                raw_steps.append({
                    "agent": akey,
                    "objective": str(item.get("objective") or "Execute task")[:160],
                    "tools": [t for t in (item.get("tools") or []) if t in VALID_INTERNAL_TOOLS],
                })
        if raw_steps:
            planner_source = "routine_memory"

    if not raw_steps:
        hint_line = ""
        if isinstance(routine_match, dict) and routine_match.get("match_tier") == "hint" and routine_match.get("routine"):
            from app.services.routine_memory import format_routine_hint
            hint_line = f"\n{format_routine_hint(routine_match)}"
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
                                {"role": "system", "content": PLANNER_SYSTEM_PROMPT_EN},
                                {"role": "user", "content": f"User request (lang={user_lang}, mode={size_prof['mode']}):\n{prompt[:900]}{hint_line}"},
                            ],
                            "options": {"temperature": 0.0, "num_predict": 200},
                        },
                    )
                if r.status_code == 200:
                    msg_obj = r.json().get("message") or {}
                    txt = strip_think_tags(msg_obj.get("content") or msg_obj.get("thinking") or "")
                    parsed = _extract_first_json_object(txt)
                    if isinstance(parsed, dict):
                        cand_brief = str(parsed.get("brief_en") or parsed.get("brief") or "").strip()
                        if cand_brief and len(cand_brief) >= 6:
                            brief_en = cand_brief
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
                                obj = str(item.get("objective_en") or item.get("objective") or "").strip() or "Execute task"
                                req_tools = [
                                    str(tn).strip().lower()
                                    for tn in (item.get("tools") or [])
                                    if str(tn).strip().lower() in VALID_INTERNAL_TOOLS
                                ]
                                raw_steps.append({"agent": akey, "objective": obj[:160], "tools": req_tools})
                                if len(raw_steps) >= MAX_DYNAMIC_STEPS:
                                    break
                            if raw_steps:
                                planner_source = "boss_llm"
        except Exception:
            pass

    if not raw_steps:
        raw_steps = _heuristic_steps_from_prompt(prompt)
        planner_source = "heuristic"

    resolved_steps: List[Dict[str, Any]] = []
    for idx, st in enumerate(raw_steps):
        akey = st["agent"]
        ag_obj = get_ecosystem_agent(akey) or ECOSYSTEM_AGENTS[0]
        resolved_ag = resolve_agent_for_tier(ag_obj, tier_id)
        runnable_model, sel_note = _pick_runnable_model_for_agent(akey, tier_id, avail, boss_model)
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
            "tools": list(st.get("tools") or []),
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
        "brief": brief_en,
        "user_lang": user_lang,
        "internal_lang": "en",
        "size_mode": size_prof["mode"],
        "size_profile": size_prof,
        "tier": tier_id,
        "boss_model": boss_model,
        "planner_source": planner_source,
        "routine_similarity": routine_sim,
        "planning_ms": (
            int(routine_match.get("lookup_ms") or 0)
            if (planner_source == "routine_memory" and isinstance(routine_match, dict))
            else int((time.perf_counter() - t0) * 1000)
        ),
        "installed_models_count": len(avail),
        "vram_aware": True,
        "steps": resolved_steps,
    }
    plan["summary"] = format_plan_board_summary(plan)
    return plan


async def _pick_transcriber_model(
    client: httpx.AsyncClient,
    boss_model: str,
    last_specialist_model: str,
    ollama_root: str,
) -> Tuple[str, str]:
    """Choisit le modèle de transcription finale sans provoquer de swap VRAM inutile."""
    if not last_specialist_model or last_specialist_model == boss_model:
        return boss_model, "Orchestrateur (Transcription)"
    try:
        r = await client.get(f"{ollama_root}/api/ps", timeout=2.5)
        if r.status_code == 200:
            loaded = {m.get("name", "") for m in r.json().get("models", [])}
            if boss_model in loaded or any(m.startswith(f"{boss_model}:") for m in loaded):
                return boss_model, "Orchestrateur (Transcription)"
    except Exception:
        pass
    return last_specialist_model, "Transcription Utilisateur"


async def execute_dynamic_plan(
    *,
    plan: Dict[str, Any],
    user_input: str,
    tenant: Any = None,
    rag_ctx: str = "",
    client_sys_ctx: str = "",
    max_tokens: int = 1024,
    live_trace_id: Optional[str] = None,
    ollama_root: str = "http://127.0.0.1:11434",
) -> Dict[str, Any]:
    """Exécute la colonne d'agents en format compact anglais + outils ciblés + escalade `need_tool` + transcription."""
    t_total = time.perf_counter()
    steps_cfg: List[Dict[str, Any]] = list(plan.get("steps") or [])
    boss_model = str(plan.get("boss_model") or "")
    brief_en = str(plan.get("brief") or user_input).strip()
    user_lang = str(plan.get("user_lang") or detect_user_language(user_input))
    size_prof = plan.get("size_profile") or compute_size_profile(user_input)
    eff_step_tokens = min(max(220, int(max_tokens or 1024)), int(size_prof["step_max_tokens"]))
    eff_tr_tokens = min(max(256, int(max_tokens or 1024)), int(size_prof["transcribe_max_tokens"]))
    total_steps = len(steps_cfg)
    plan_title = " → ".join(st["label"] for st in steps_cfg) if steps_cfg else "Plan Autonome"

    trace_steps: List[Dict[str, Any]] = [
        make_trace_step(
            index=0,
            node_id="boss-planner",
            label="Orchestrateur (Plan EN)",
            role="boss",
            model=boss_model,
            latency_ms=int(plan.get("planning_ms") or 0),
            status="ok",
            input_message=user_input,
            output_message=plan.get("summary") or brief_en,
            handoff_label=f"Plan → {steps_cfg[0]['label']}" if steps_cfg else "Direct",
        )
    ]

    if live_trace_id:
        update_live_trace(
            live_trace_id,
            chain_id="dynamic-plan",
            chain_name=f"Autonome : {plan_title} → Transcription",
            route_type="dynamic_plan",
            steps=list(trace_steps),
        )

    previous_structured = ""
    last_specialist_model = boss_model
    total_tokens = 0
    models_used: List[str] = [boss_model] if boss_model else []
    run_status = "completed"

    async with httpx.AsyncClient(timeout=300.0, verify=False, trust_env=False) as client:
        for i, st in enumerate(steps_cfg):
            step_num = i + 1
            agent_key = st["agent_key"]
            label = st["label"]
            model = st["model"]
            assigned_tools: List[str] = list(st.get("tools") or [])
            last_specialist_model = model
            from_id = "orchestrator" if i == 0 else steps_cfg[i - 1]["agent_key"]
            next_id = st.get("next_agent") or "transcriber"
            next_label = st.get("next_label") or "Transcription"
            handoff_lbl = f"Relais ({step_num}/{total_steps}) → {next_label}"

            if model and model not in models_used:
                models_used.append(model)

            # 1. Exécute UNIQUEMENT les outils assignés par l'Orchestrateur pour cette étape
            tool_outputs: Dict[str, str] = {}
            for tname in assigned_tools:
                tt0 = time.perf_counter()
                if tname == "rag_search" and rag_ctx:
                    tout, tsum = rag_ctx[:900], "Extraits RAG préchargés"
                else:
                    tout, tsum = await _run_internal_tool(
                        tname,
                        user_input if tname in ("rag_search", "web_search") else previous_structured,
                        tenant=tenant,
                        artifact_text=previous_structured,
                    )
                t_ms = int((time.perf_counter() - tt0) * 1000)
                tool_outputs[tname] = tout
                t_step = make_trace_step(
                    index=len(trace_steps),
                    node_id=f"tool-{step_num}-{tname}",
                    label=f"Outil : {tname}",
                    role="rag" if tname == "rag_search" else ("web_search" if tname == "web_search" else "tool"),
                    model=tname,
                    latency_ms=t_ms,
                    status="ok",
                    input_message=f"tool: {tname}\nquery: {brief_en}",
                    output_message=tout,
                    handoff_label=f"{tsum} → {label}",
                )
                trace_steps.append(t_step)
                if live_trace_id:
                    update_live_trace(live_trace_id, upsert_step=t_step)

            structured_in = build_structured_handoff_file(
                step_num=step_num,
                total_steps=total_steps,
                from_id=from_id,
                to_id=agent_key,
                next_id=next_id,
                task_en=st["objective"],
                tools=assigned_tools,
                upstream_body=previous_structured,
                tool_outputs=tool_outputs,
            )

            missing_tools = [t for t in AVAILABLE_INTERNAL_TOOLS if t not in assigned_tools]
            on_demand_hint = (
                f"4. ON-DEMAND TOOLS: If you strictly need a missing tool ({', '.join(missing_tools)}), "
                "output ONLY `need_tool: <name> | query: <short query>` and nothing else.\n"
                if missing_tools
                else ""
            )

            sys_prompt_en = (
                f"You are `{agent_key}` in Nexus AI-to-AI pipeline.\n"
                "RULES:\n"
                "1. Reply in concise technical ENGLISH only (no greetings, no filler, no repeating headers).\n"
                f"2. {size_prof['style_rule']}\n"
                "3. Format ONLY as:\n"
                "[ARTIFACT]\n<raw deliverable: final validated code/JSON/data>\n"
                "[NOTES]\n- <only real actionable technical points, never N/A or repetition>\n"
                + on_demand_hint
                + (client_sys_ctx if client_sys_ctx else "")
            )

            ag_trace_idx = len(trace_steps)
            running_step = make_trace_step(
                index=ag_trace_idx,
                node_id=f"dyn-{step_num}-{agent_key}",
                label=label,
                role="agent",
                model=model,
                status="running",
                input_message=structured_in,
                output_message=f"Processing on {model}...",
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
                                {"role": "system", "content": sys_prompt_en},
                                {"role": "user", "content": structured_in},
                            ],
                            "options": {
                                "temperature": 0.15 if agent_key in ("agent-coder", "agent-auditor", "agent-verifier") else 0.2,
                                "repeat_penalty": 1.12,
                                "num_predict": eff_step_tokens,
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
                    tok_in += int(data.get("prompt_eval_count") or 0)
                    tok_out += int(data.get("eval_count") or max(1, len(raw_out) // 4))

                    # 2. Escalade d'outil à la demande si l'agent réclame un outil oublié par l'Orchestrateur
                    req_tool = parse_need_tool_request(raw_out)
                    if req_tool is not None:
                        req_tname, req_tquery = req_tool
                        et0 = time.perf_counter()
                        et_out, et_sum = await _run_internal_tool(
                            req_tname,
                            req_tquery or user_input,
                            tenant=tenant,
                            artifact_text=previous_structured,
                        )
                        et_ms = int((time.perf_counter() - et0) * 1000)
                        st.setdefault("requested_tools", []).append(req_tname)

                        # Enregistre l'outil demandé à la volée dans la trace graphique
                        on_demand_step = make_trace_step(
                            index=len(trace_steps),
                            node_id=f"tool-ondemand-{step_num}-{req_tname}",
                            label=f"Outil demandé : {req_tname}",
                            role="rag" if req_tname == "rag_search" else ("web_search" if req_tname == "web_search" else "tool"),
                            model=req_tname,
                            latency_ms=et_ms,
                            status="ok",
                            input_message=f"requested_by: {agent_key}\nneed_tool: {req_tname}\nquery: {req_tquery or user_input}",
                            output_message=et_out,
                            handoff_label=f"{et_sum} → {label}",
                        )
                        trace_steps.append(on_demand_step)
                        if live_trace_id:
                            update_live_trace(live_trace_id, upsert_step=on_demand_step)

                        followup_in = f"{structured_in}\ntool[{req_tname}]:\n{et_out}"
                        async with vram_coordinator.acquire(model, boss_model, ollama_root=ollama_root):
                            r2 = await client.post(
                                f"{ollama_root}/api/chat",
                                json={
                                    "model": model,
                                    "stream": False,
                                    "think": False,
                                    "keep_alive": "10m",
                                    "messages": [
                                        {"role": "system", "content": sys_prompt_en},
                                        {"role": "user", "content": followup_in},
                                    ],
                                    "options": {
                                        "temperature": 0.15,
                                        "repeat_penalty": 1.12,
                                        "num_predict": eff_step_tokens,
                                    },
                                },
                            )
                        if r2.status_code == 200:
                            d2 = r2.json()
                            m2 = d2.get("message") or {}
                            raw_out = strip_think_tags(m2.get("content") or m2.get("thinking") or "").strip()
                            tok_in += int(d2.get("prompt_eval_count") or 0)
                            tok_out += int(d2.get("eval_count") or max(1, len(raw_out) // 4))
                            structured_in = followup_in

                    raw_out = apply_skill_guardrails(
                        raw_out,
                        list(st.get("skills") or []),
                        user_input=brief_en,
                        label=label,
                    )
                    step_out = ensure_structured_agent_output(
                        raw_out,
                        from_id=agent_key,
                        to_id=next_id,
                        step_num=step_num,
                        total_steps=total_steps,
                        status="ok",
                    )
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                run_status = "error"

            st_ms = int((time.perf_counter() - st_t0) * 1000)
            tps = round((tok_out / (st_ms / 1000.0)), 1) if st_ms > 0 and tok_out > 0 else 0.0
            total_tokens += tok_in + tok_out

            done_step = make_trace_step(
                index=ag_trace_idx,
                node_id=f"dyn-{step_num}-{agent_key}",
                label=label,
                role="agent",
                model=model,
                latency_ms=st_ms,
                tokens_in=tok_in,
                tokens_out=tok_out,
                tokens_per_sec=tps,
                status="error" if err_msg else "ok",
                input_message=structured_in,
                output_message=step_out if step_out else (err_msg or ""),
                handoff_label=handoff_lbl,
                error=err_msg,
            )
            trace_steps[ag_trace_idx] = done_step
            st["status"] = "error" if err_msg else "completed"
            st["latency_ms"] = st_ms
            st["tokens_out"] = tok_out
            if live_trace_id:
                update_live_trace(live_trace_id, upsert_step=done_step)

            if err_msg:
                if not previous_structured:
                    previous_structured = f"Error at step {label} ({model}): {err_msg}"
                break
            previous_structured = step_out

        # --- ÉTAPE FINALE : TRANSCRIPTION DU FICHIER STRUCTURÉ EN RÉPONSE UTILISATEUR ---
        final_user_reply = previous_structured
        if run_status == "completed" and previous_structured:
            tr_model, tr_label = await _pick_transcriber_model(
                client, boss_model, last_specialist_model, ollama_root
            )
            if tr_model and tr_model not in models_used:
                models_used.append(tr_model)

            tr_idx = len(trace_steps)
            lang_name = "FRENCH" if user_lang == "fr" else "ENGLISH"
            clean_final_handoff = extract_structured_body(previous_structured) or previous_structured
            transcribe_in = f"step: final | to: user ({user_lang})\n{clean_final_handoff}"
            transcribe_sys = (
                f"Transcribe the internal structured output into a concise, complete {lang_name} reply for the user.\n"
                "RULES:\n"
                "1. Hide internal `step:` / `[ARTIFACT]` / `[NOTES]` markers.\n"
                "2. Keep validated code/JSON blocks verbatim.\n"
                f"3. Match the length of the user's request ({size_prof['mode']}): clear, direct, zero filler."
            )
            transcribe_user = f"User prompt:\n{user_input}\n\nStructured result:\n{clean_final_handoff}"

            tr_running = make_trace_step(
                index=tr_idx,
                node_id="boss-transcriber",
                label=tr_label,
                role="boss",
                model=tr_model,
                status="running",
                input_message=transcribe_in,
                output_message=f"Transcription ({user_lang.upper()}) sur {tr_model}...",
                handoff_label="Réponse finale",
            )
            trace_steps.append(tr_running)
            if live_trace_id:
                update_live_trace(live_trace_id, upsert_step=tr_running)

            tr_t0 = time.perf_counter()
            tr_tok_in = 0
            tr_tok_out = 0
            tr_err: Optional[str] = None
            try:
                async with vram_coordinator.acquire(tr_model, boss_model, ollama_root=ollama_root):
                    r_tr = await client.post(
                        f"{ollama_root}/api/chat",
                        json={
                            "model": tr_model,
                            "stream": False,
                            "think": False,
                            "keep_alive": "10m",
                            "messages": [
                                {"role": "system", "content": transcribe_sys},
                                {"role": "user", "content": transcribe_user},
                            ],
                            "options": {
                                "temperature": 0.2,
                                "repeat_penalty": 1.1,
                                "num_predict": eff_tr_tokens,
                            },
                        },
                    )
                if r_tr.status_code == 200:
                    d_tr = r_tr.json()
                    m_tr = d_tr.get("message") or {}
                    txt_tr = strip_think_tags(m_tr.get("content") or m_tr.get("thinking") or "").strip()
                    if txt_tr:
                        final_user_reply = txt_tr
                    tr_tok_in = int(d_tr.get("prompt_eval_count") or 0)
                    tr_tok_out = int(d_tr.get("eval_count") or max(1, len(final_user_reply) // 4))
                else:
                    tr_err = f"Transcriber HTTP {r_tr.status_code}"
            except Exception as exc:
                tr_err = f"{type(exc).__name__}: {exc}"

            tr_ms = int((time.perf_counter() - tr_t0) * 1000)
            tr_tps = round((tr_tok_out / (tr_ms / 1000.0)), 1) if tr_ms > 0 and tr_tok_out > 0 else 0.0
            total_tokens += tr_tok_in + tr_tok_out

            tr_done = make_trace_step(
                index=tr_idx,
                node_id="boss-transcriber",
                label=tr_label,
                role="boss",
                model=tr_model,
                latency_ms=tr_ms,
                tokens_in=tr_tok_in,
                tokens_out=tr_tok_out,
                tokens_per_sec=tr_tps,
                status="error" if tr_err else "ok",
                input_message=transcribe_in,
                output_message=final_user_reply,
                handoff_label="Réponse finale",
                error=tr_err,
            )
            trace_steps[tr_idx] = tr_done
            if live_trace_id:
                update_live_trace(live_trace_id, upsert_step=tr_done)

    # Réindexation propre dans l'ordre exact d'exécution (y compris outils à la demande)
    for idx_clean, st_obj in enumerate(trace_steps):
        st_obj["index"] = idx_clean

    return {
        "final_output": final_user_reply,
        "steps": trace_steps,
        "total_tokens": total_tokens,
        "total_latency_ms": int((time.perf_counter() - t_total) * 1000),
        "models_used": models_used,
        "plan": plan,
        "plan_title": plan_title,
        "run_status": run_status,
    }
