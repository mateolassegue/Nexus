"""Routeur Orchestrateur (Boss) haute concurrence & coordinateur VRAM pour `/v1/chat/completions`.

Principes clés :
1. **Boss ultra-rapide & non-bloquant** :
   - Pré-routage déterministe en 0 ms pour les cas 100 % non ambigus (outils IDE, chaînes explicites).
   - Cache `/api/tags` (TTL 15 s) et cache de routage (TTL 60 s) pour éviter toute surcharge répétitive.
   - Prompt Boss compact + `num_predict: 20` + `num_ctx: 1536` (~150–350 ms à chaud).
2. **Exécution réellement concurrente adaptée au matériel** (`VramConcurrencyCoordinator`) :
   - Si `Boss + Spécialiste` tiennent ensemble en VRAM (`<= 85 %` VRAM et spécialiste `< 72 %`),
     **aucun déchargement du Boss ni du spécialiste** : plusieurs requêtes tournent **en parallèle**
     sans jamais se bloquer ni s'interrompre.
   - Uniquement quand la capacité matérielle l'impose (ex. spécialiste 32B sur GPU 24 Go),
     le coordinateur acquiert un bail VRAM exclusif propre : attend la fin des requêtes partagées en cours
     (zéro kill à la volée), regroupe les requêtes concurrentes vers le **même** modèle lourd sans
     rechargement, puis libère la VRAM dès que d'autres requêtes attendent le Boss.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager
import hashlib
import json
import re
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

import httpx

from app.data.ecosystem_presets import ECOSYSTEM_AGENTS, HARDWARE_TIERS
from app.services.resource_manager import (
    estimate_model_size_gb,
    get_configured_orchestrator,
    read_nvidia_gpus,
)
from app.services.skill_guardrails import _extract_first_json_object, strip_think_tags

VALID_AGENT_KEYS = {a["key"] for a in ECOSYSTEM_AGENTS}
VALID_TARGETS = VALID_AGENT_KEYS | {"chain", "direct"}

# Prompt système compact : routage strict uniquement (la correction orthographique est dédiée et précise)
BOSS_ROUTING_SYSTEM_PROMPT = (
    "Routeur Nexus. Réponds UNIQUEMENT par JSON strict : {\"target\":\"<id>\"}.\n"
    "RÈGLES :\n"
    "1. `[Contexte IDE : outils disponibles = ...]` présent → \"agent-coder\".\n"
    "2. Demande explicitement multi-étapes/multi-agents (ex. « enchaîne », « multi-agents ») OU combinant clairement 2 disciplines distinctes dans une même demande (ex. écrire un code PUIS faire un audit sécurité, ou analyser un contrat ET rédiger un email client) → \"chain\". Pour une tâche d'une seule discipline, choisis toujours l'agent spécialiste unique.\n"
    "3. Question sur documents internes/archives/procédures/fiches sans code à auditer → \"agent-rag-support\".\n"
    "CIBLES :\n"
    "- agent-coder : écrire/corriger/optimiser code (Python,TS,C/C++) ou outils IDE\n"
    "- agent-auditor : auditer code pour faille sécurité OWASP/SQLi\n"
    "- agent-devops : shell Linux, TCP, Docker, Dockerfile, réseau, SRE\n"
    "- agent-rag-support : support client/SAV matériel ou logiciel, recherche archives internes\n"
    "- agent-verifier : comparer Source vs Brouillon pour corriger chiffres/unités\n"
    "- agent-sales : email commercial B2B ou relance devis\n"
    "- agent-finance-json : extraire/vérifier facture (HT/TVA/TTC) en JSON comptable\n"
    "- agent-legal : analyser clause contrat (tacite reconduction, pénalité, RGPD)\n"
    "- agent-erp : brouillon JSON commande ERP/Odoo avec SKU\n"
    "- agent-analyst : synthétiser réunion/rapport en Décisions/Actions/Risques\n"
    "- agent-web-search : météo du jour, actualités récentes, recherche internet / temps réel\n"
    "- agent-reasoner : énigme logique, question piège, calcul mathématique, probabilité, déduction\n"
    "- chain : workflow explicitement multi-étapes/multi-agents\n"
    "- direct : salutation, question personnelle (mémoire) ou culture générale simple"
)

SPELLING_CORRECTION_SYSTEM_PROMPT = (
    "Tu es un correcteur orthographique et grammatical chirurgical pour l'Orchestrateur Nexus. "
    "Corrige UNIQUEMENT les fautes d'orthographe, de frappe, d'accents et d'accords dans le texte de l'utilisateur.\n"
    "RÈGLES ABSOLUES :\n"
    "1. Ne réponds JAMAIS à la demande et ne rajoute AUCUN commentaire.\n"
    "2. Choisis toujours l'homophone cohérent avec le sens technique/métier de la phrase "
    "(ex. « li le fichié » → « lis le fichier », jamais « lie » ; « fait moi » → « fais-moi »).\n"
    "3. Si un seul mot est cassé en deux par une faute de frappe (ex. « lamnce emtnd » → « lancement », "
    "« tele chargment » → « téléchargement »), recolle-le en ce seul mot sans jamais inventer un adjectif ou un mot supplémentaire.\n"
    "4. Si le texte est déjà correct, recopie-le à l'identique sans rien reformuler.\n"
    "5. Garde strictement inchangés la langue, le sens, les noms propres/produits et TOUS les marqueurs __NX_KEEP_0__, __NX_KEEP_1__, etc.\n"
    "6. Retourne UNIQUEMENT le texte corrigé, sans guillemets."
)

_PROTECT_LITERAL_RE = re.compile(
    r"```[\s\S]*?```"
    r"|`[^`\n]+`"
    r"|https?://[^\s<>\"']+"
    r"|(?<![A-Za-z0-9_])(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+"
    r"|(?<![A-Za-z0-9_])[A-Za-z0-9_-]+\.(?:py|ts|tsx|js|jsx|json|yaml|yml|md|sh|ps1|sql|env|toml|css|html|cpp|c|h|rs|go|java)(?![A-Za-z0-9_])"
    r"|(?<![A-Za-z0-9_])[a-z]+_[a-z0-9_]+(?![A-Za-z0-9_])"
    r"|(?<![A-Za-z0-9_])--[a-zA-Z0-9_-]+(?![A-Za-z0-9_])",
)

_SPELL_CACHE: "OrderedDict[str, Tuple[float, str]]" = OrderedDict()
_SPELL_CACHE_TTL_S = 180.0
_SPELL_CACHE_MAX = 96

_EN_TRANS_CACHE: "OrderedDict[str, Tuple[float, str]]" = OrderedDict()

TRANSLATE_TO_EN_SYSTEM_PROMPT = (
    "You are the Nexus Orchestrator translator. "
    "Translate the user's request into clear, accurate, concise English for downstream specialist AI agents.\n"
    "STRICT RULES:\n"
    "1. NEVER answer the request or add commentary.\n"
    "2. If the text is already in English, return it cleaned up without changing its meaning.\n"
    "3. Keep ALL placeholders __NX_KEEP_0__, __NX_KEEP_1__, etc., exact file paths, identifiers, and technical terms intact.\n"
    "4. Output ONLY the English translation, with no quotes or preamble."
)

TRANSLATE_FROM_EN_SYSTEM_PROMPT = (
    "Tu es le traducteur de l'Orchestrateur Nexus. "
    "Traduis la réponse technique suivante (en anglais) vers la langue du message utilisateur d'origine (français par défaut).\n"
    "RÈGLES ABSOLUES :\n"
    "1. Conserve intactes la structure Markdown, les listes et TOUS les marqueurs __NX_KEEP_0__, __NX_KEEP_1__, etc.\n"
    "2. Ne rajoute ni introduction ni commentaire méta (« Voici la traduction... »).\n"
    "3. Si la réponse est déjà dans la langue cible, recopie-la à l'identique."
)

_FRENCH_HINT_RE = re.compile(
    r"[éèêëàâäîïôöùûüçœæ]|\b(bonjour|salut|merci|pourquoi|comment|quel|quelle|quels|quelles|peux|pouvez|fais|faire|crée|supprime|installe|affiche|donne|explique|avec|sans|dans|pour|sur|les|des|une|mon|ma|mes|ton|ta|tes|est|sont|être|avoir)\b",
    re.IGNORECASE,
)


def protect_code_and_literals(text: str) -> Tuple[str, List[str]]:
    """Remplace blocs de code, chemins, fichiers et URLs par des marqueurs protégés avant correction."""
    slots: List[str] = []

    def _repl(m: re.Match[str]) -> str:
        idx = len(slots)
        slots.append(m.group(0))
        return f"__NX_KEEP_{idx}__"

    return _PROTECT_LITERAL_RE.sub(_repl, text or ""), slots


def restore_code_and_literals(text: str, slots: List[str]) -> str:
    out = text or ""
    for idx, val in enumerate(slots):
        out = out.replace(f"__NX_KEEP_{idx}__", val)
    return out


def _is_valid_spelling_correction(original_masked: str, candidate_masked: str, slot_count: int) -> bool:
    orig = (original_masked or "").strip()
    cand = (candidate_masked or "").strip()
    if not cand or not orig:
        return False
    # Vérifie que tous les marqueurs protégés (code, fichiers, URLs) sont strictement conservés
    for i in range(slot_count):
        if f"__NX_KEEP_{i}__" not in cand:
            return False
    # Rejette toute réponse trop courte ou verbeuse (ex. si le modèle a répondu à la demande)
    ratio = len(cand) / max(1, len(orig))
    if ratio < 0.55 or ratio > 1.65:
        return False
    low_cand = cand.lower()
    if low_cand.startswith(("voici ", "bien sûr", "bonjour", "je suis ", "désolé", "sure,", "here is")):
        if not orig.lower().startswith(low_cand[:6]):
            return False
    return True


async def clean_prompt_spelling_via_boss(
    prompt: str,
    boss_model: Optional[str] = None,
    ollama_root: str = "http://127.0.0.1:11434",
) -> str:
    """Corrige les fautes d'orthographe/frappe d'un prompt via le Boss chaud avant dispatch aux autres modèles.

    Préserve intégralement les blocs de code, chemins de fichiers, identifiants et URLs.
    """
    raw = (prompt or "").strip()
    if len(raw) < 6 or len(raw) > 1800:
        return raw

    masked, slots = protect_code_and_literals(raw)
    # Si le prompt n'est presque que du code/chemins protégés, inutile d'appeler le LLM
    prose_only = re.sub(r"__NX_KEEP_\d+__", "", masked).strip()
    if len(prose_only) < 6:
        return raw

    ckey = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    now = time.monotonic()
    cached = _SPELL_CACHE.get(ckey)
    if cached and (now - cached[0]) < _SPELL_CACHE_TTL_S:
        _SPELL_CACHE.move_to_end(ckey)
        return cached[1]

    mdl = (boss_model or get_configured_orchestrator() or "").strip()
    if not mdl:
        return raw

    try:
        async with httpx.AsyncClient(timeout=12.0, verify=False, trust_env=False) as client:
            async with vram_coordinator.acquire(mdl, mdl, ollama_root=ollama_root):
                r = await client.post(
                    f"{ollama_root}/api/chat",
                    json={
                        "model": mdl,
                        "stream": False,
                        "think": False,
                        "keep_alive": "15m",
                        "messages": [
                            {"role": "system", "content": SPELLING_CORRECTION_SYSTEM_PROMPT},
                            {"role": "user", "content": masked},
                        ],
                        "options": {
                            "temperature": 0.0,
                            "num_predict": min(512, max(64, len(masked) // 2 + 48)),
                            # Ne PAS forcer num_ctx=2048 : réutilise le slot chaud du Boss (évite 2 rechargements Ollama ~12 s/req !)
                        },
                    },
                )
            if r.status_code != 200:
                return raw
            msg = (r.json().get("message") or {})
            cand = strip_think_tags(msg.get("content") or "").strip()
            if cand.startswith('"') and cand.endswith('"') and len(cand) >= 2 and not raw.startswith('"'):
                cand = cand[1:-1].strip()
            if _is_valid_spelling_correction(masked, cand, len(slots)):
                restored = restore_code_and_literals(cand, slots)
                _SPELL_CACHE[ckey] = (time.monotonic(), restored)
                if len(_SPELL_CACHE) > _SPELL_CACHE_MAX:
                    _SPELL_CACHE.popitem(last=False)
                return restored
    except Exception:
        pass
    return raw


async def translate_prompt_to_english_via_boss(
    prompt: str,
    boss_model: Optional[str] = None,
    ollama_root: str = "http://127.0.0.1:11434",
) -> str:
    """Traduit le prompt utilisateur en anglais via l'Orchestrateur avant transmission intra-agents."""
    raw = (prompt or "").strip()
    if len(raw) < 4 or len(raw) > 2500:
        return raw

    masked, slots = protect_code_and_literals(raw)
    prose_only = re.sub(r"__NX_KEEP_\d+__", "", masked).strip()
    if len(prose_only) < 4:
        return raw

    ckey = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    now = time.monotonic()
    cached = _EN_TRANS_CACHE.get(ckey)
    if cached and (now - cached[0]) < _SPELL_CACHE_TTL_S:
        _EN_TRANS_CACHE.move_to_end(ckey)
        return cached[1]

    mdl = (boss_model or get_configured_orchestrator() or "").strip()
    if not mdl:
        return raw

    try:
        async with httpx.AsyncClient(timeout=14.0, verify=False, trust_env=False) as client:
            async with vram_coordinator.acquire(mdl, mdl, ollama_root=ollama_root):
                r = await client.post(
                    f"{ollama_root}/api/chat",
                    json={
                        "model": mdl,
                        "stream": False,
                        "think": False,
                        "keep_alive": "15m",
                        "messages": [
                            {"role": "system", "content": TRANSLATE_TO_EN_SYSTEM_PROMPT},
                            {"role": "user", "content": masked},
                        ],
                        "options": {
                            "temperature": 0.0,
                            "num_predict": min(640, max(64, len(masked) // 2 + 80)),
                        },
                    },
                )
            if r.status_code != 200:
                return raw
            msg = (r.json().get("message") or {})
            cand = strip_think_tags(msg.get("content") or "").strip()
            if cand.startswith('"') and cand.endswith('"') and len(cand) >= 2 and not raw.startswith('"'):
                cand = cand[1:-1].strip()
            if cand and all(f"__NX_KEEP_{i}__" in cand for i in range(len(slots))):
                restored = restore_code_and_literals(cand, slots)
                _EN_TRANS_CACHE[ckey] = (time.monotonic(), restored)
                if len(_EN_TRANS_CACHE) > _SPELL_CACHE_MAX:
                    _EN_TRANS_CACHE.popitem(last=False)
                return restored
    except Exception:
        pass
    return raw


async def translate_output_from_english_via_boss(
    agent_output: str,
    user_prompt: str,
    boss_model: Optional[str] = None,
    ollama_root: str = "http://127.0.0.1:11434",
) -> str:
    """Traduit la réponse finale d'un agent (en anglais) vers la langue de l'utilisateur."""
    raw = (agent_output or "").strip()
    if not raw or len(raw) > 6000:
        return agent_output
    # Si la demande utilisateur n'est pas en français (ou déjà en anglais sans marqueurs FR), ne pas sur-traduire
    if not _FRENCH_HINT_RE.search(user_prompt or ""):
        return agent_output

    masked, slots = protect_code_and_literals(raw)
    prose_only = re.sub(r"__NX_KEEP_\d+__", "", masked).strip()
    if len(prose_only) < 12:
        return agent_output
    # Si la prose est déjà majoritairement en français, inutile de retraduire
    if len(_FRENCH_HINT_RE.findall(prose_only)) >= 4:
        return agent_output

    mdl = (boss_model or get_configured_orchestrator() or "").strip()
    if not mdl:
        return agent_output

    try:
        async with httpx.AsyncClient(timeout=20.0, verify=False, trust_env=False) as client:
            async with vram_coordinator.acquire(mdl, mdl, ollama_root=ollama_root):
                r = await client.post(
                    f"{ollama_root}/api/chat",
                    json={
                        "model": mdl,
                        "stream": False,
                        "think": False,
                        "keep_alive": "15m",
                        "messages": [
                            {"role": "system", "content": TRANSLATE_FROM_EN_SYSTEM_PROMPT},
                            {"role": "user", "content": f"Message utilisateur d'origine : {user_prompt[:250]}\n\nTexte à traduire :\n{masked}"},
                        ],
                        "options": {
                            "temperature": 0.1,
                            "num_predict": min(1536, max(160, len(masked) + 120)),
                        },
                    },
                )
            if r.status_code != 200:
                return agent_output
            msg = (r.json().get("message") or {})
            cand = strip_think_tags(msg.get("content") or "").strip()
            if cand and all(f"__NX_KEEP_{i}__" in cand for i in range(len(slots))):
                return restore_code_and_literals(cand, slots)
    except Exception:
        pass
    return agent_output


async def correct_prompt_for_dispatch(
    prompt: str,
    boss_decision: Optional[Dict[str, Any]] = None,
    boss_model: Optional[str] = None,
    ollama_root: str = "http://127.0.0.1:11434",
) -> str:
    """Corrige et traduit le prompt en anglais via l'Orchestrateur avant transmission intra-agents."""
    base = (
        boss_decision["clean_prompt"].strip()
        if boss_decision and isinstance(boss_decision.get("clean_prompt"), str) and boss_decision["clean_prompt"].strip()
        else prompt
    )
    mdl = boss_model or (boss_decision.get("boss_model") if boss_decision else None)
    return await translate_prompt_to_english_via_boss(base, boss_model=mdl, ollama_root=ollama_root)

SHORT_TARGET_ALIASES = {
    "coder": "agent-coder",
    "auditor": "agent-auditor",
    "devops": "agent-devops",
    "rag-support": "agent-rag-support",
    "support": "agent-rag-support",
    "rag": "agent-rag-support",
    "verifier": "agent-verifier",
    "sales": "agent-sales",
    "finance": "agent-finance-json",
    "finance-json": "agent-finance-json",
    "legal": "agent-legal",
    "erp": "agent-erp",
    "analyst": "agent-analyst",
    "web": "agent-web-search",
    "web-search": "agent-web-search",
    "search": "agent-web-search",
    "meteo": "agent-web-search",
    "météo": "agent-web-search",
    "actualite": "agent-web-search",
    "internet": "agent-web-search",
    "reasoner": "agent-reasoner",
    "logic": "agent-reasoner",
    "logique": "agent-reasoner",
    "math": "agent-reasoner",
    "maths": "agent-reasoner",
}

_CHAIN_EXPLICIT_RE = re.compile(
    r"\b(multi[- ]?agents?|encha[îi]ne[rz]?|cha[îi]ne\s+multi)\b",
    re.IGNORECASE,
)

_WEB_REALTIME_RE = re.compile(
    r"\b(m[ée]t[ée]o|temps\s+qu['’]il\s+fait|pr[ée]visions?\s+m[ée]t[ée]o|"
    r"cherche[rz]?\s+sur\s+(?:le\s+web|internet|google)|recherche\s+(?:web|internet)|"
    r"actualit[ée]s?\s+(?:d['’]aujourd|du\s+jour|r[ée]centes?|en\s+france|ia|tech)|"
    r"derni[èe]res?\s+nouvelles?|weather|forecast)\b",
    re.IGNORECASE,
)

_LOGIC_RIDDLE_RE = re.compile(
    r"(\bcombien\b.{0,60}\b(?:si\b|reste|amput|emput|double|course|place|position|rang)\b|"
    r"\bsi\s+je\s+(?:double|d[ée]passe|perds|gagne|donne|enl[èe]ve)\b|"
    r"\b([ée]nigme|casse[- ]t[êe]te|pi[èe]ge\s+logique|probl[èe]me\s+de\s+logique|probabilit[ée]|[ée]quation)\b)",
    re.IGNORECASE,
)

# Caches légers (évitent les appels HTTP `/api/tags` redondants et les routages dupliqués)
_TAGS_CACHE: Dict[str, Tuple[float, List[str]]] = {}
_TAGS_CACHE_TTL_S = 15.0
_ROUTE_CACHE: "OrderedDict[str, Tuple[float, Dict[str, Any]]]" = OrderedDict()
_ROUTE_CACHE_TTL_S = 60.0
_ROUTE_CACHE_MAX = 64


def get_parallel_capacity_for_tier(tier_id: str) -> Dict[str, int]:
    """Retourne le parallélisme Ollama recommandé selon le palier matériel T1..T10."""
    t_up = (tier_id or "").strip().upper()
    mapping = {
        "T1": {"num_parallel": 1, "max_loaded_models": 1},
        "T2": {"num_parallel": 1, "max_loaded_models": 1},
        "T3": {"num_parallel": 2, "max_loaded_models": 2},
        "T4": {"num_parallel": 2, "max_loaded_models": 2},
        "T5": {"num_parallel": 4, "max_loaded_models": 2},
        "T6": {"num_parallel": 4, "max_loaded_models": 2},
        "T7": {"num_parallel": 4, "max_loaded_models": 2},
        "T8": {"num_parallel": 6, "max_loaded_models": 3},
        "T9": {"num_parallel": 8, "max_loaded_models": 4},
        "T10": {"num_parallel": 8, "max_loaded_models": 5},
    }
    return mapping.get(t_up, {"num_parallel": 4, "max_loaded_models": 2})


def get_tier_config(tier_id: str) -> Dict[str, Any]:
    t_up = (tier_id or "").strip().upper()
    return next((t for t in HARDWARE_TIERS if t["id"] == t_up), HARDWARE_TIERS[5])


def resolve_boss_model_for_tier(tier_id: str, installed_models: List[str]) -> str:
    """Résout le modèle Boss optimal pour `tier_id` parmi les modèles Ollama installés."""
    tier_cfg = get_tier_config(tier_id)
    preferred = [
        tier_cfg.get("boss_model") or "",
        tier_cfg.get("boss_fallback") or "",
        get_configured_orchestrator() or "",
    ]
    for cand in preferred:
        if not cand:
            continue
        if not installed_models:
            return cand
        if cand in installed_models or any(a.startswith(f"{cand}:") for a in installed_models):
            return cand
    return installed_models[0] if installed_models else (tier_cfg.get("boss_model") or "qwen3.5:4b")


async def get_installed_models_cached(
    client: httpx.AsyncClient,
    ollama_root: str = "http://127.0.0.1:11434",
    force_refresh: bool = False,
) -> List[str]:
    """Récupère les modèles non-embedding d'Ollama avec cache TTL 15 s."""
    now = time.monotonic()
    cached = _TAGS_CACHE.get(ollama_root)
    if not force_refresh and cached and (now - cached[0]) < _TAGS_CACHE_TTL_S:
        return list(cached[1])
    try:
        r_tags = await client.get(f"{ollama_root}/api/tags", timeout=3.0)
        if r_tags.status_code == 200:
            models = [
                m.get("name", "")
                for m in r_tags.json().get("models", [])
                if m.get("name") and "embed" not in m.get("name", "").lower()
            ]
            _TAGS_CACHE[ollama_root] = (now, models)
            return list(models)
    except Exception:
        pass
    return list(cached[1]) if cached else []


async def unload_ollama_model_quiet(client: httpx.AsyncClient, model_name: str, ollama_root: str = "http://127.0.0.1:11434") -> None:
    if not model_name:
        return
    try:
        await client.post(
            f"{ollama_root}/api/generate",
            json={"model": model_name, "prompt": "", "stream": False, "keep_alive": 0},
            timeout=10.0,
        )
    except Exception:
        pass


def model_fits_vram_with_context(
    model_name: str,
    num_ctx: int = 16384,
    vram_total_gb: Optional[float] = None,
) -> bool:
    """Estime si `model_name` + son cache KV `num_ctx` tiennent confortablement en VRAM GPU (sans swap CPU lent).

    Évite les latences > 60-110 s sur les gros prompts (VS Code, gros docs, webhooks) quand un modèle 32B
    déborderait sur la RAM CPU d'un GPU 16-24 Go.
    """
    if not model_name:
        return True
    if vram_total_gb is None:
        gpus = read_nvidia_gpus()
        vram_gb = sum(float(g.get("vram_total_gb") or 0.0) for g in gpus)
    else:
        vram_gb = float(vram_total_gb)
    if vram_gb <= 0:
        return True  # Mode CPU/Apple unifié : pas de bascule VRAM dédiée

    weights_gb = estimate_model_size_gb(model_name)
    # Estimation réaliste llama.cpp/Ollama : poids + buffers CUDA/graphe + cache KV q8_0/f16
    # Un 32B (19 Go sur disque) + buffers CUDA (~1.2 Go) + KV (~0.18 Go/1K tok) atteint ~21.1 Go @ 8K
    # et ~22.6 Go @ 16K (déborde un GPU 22.5 Go L4 sur RAM CPU et cause des ReadTimeout > 180 s).
    low_m = model_name.lower()
    if any(t in low_m for t in (":30b", ":32b", ":70b")):
        kv_per_k = 0.18
        cuda_overhead_gb = 1.2
    elif any(t in low_m for t in (":14b", ":24b", ":27b")):
        kv_per_k = 0.10
        cuda_overhead_gb = 0.9 if any(t in low_m for t in (":24b", ":27b")) else 0.6
    else:
        kv_per_k = 0.05
        cuda_overhead_gb = 0.6
    kv_gb = (max(4096, int(num_ctx)) / 1024.0) * kv_per_k
    total_est = weights_gb + cuda_overhead_gb + kv_gb
    # Tolère jusqu'à 96 % de la VRAM GPU réelle (au-delà, Ollama déborde sur CPU et chute à 1-4 tok/s)
    return total_est <= (vram_gb * 0.96)


def needs_exclusive_vram_relay(
    boss_model: str,
    specialist_model: str,
    vram_total_gb: Optional[float] = None,
) -> bool:
    """Retourne True uniquement si la VRAM GPU oblige à décharger le Boss pour charger `specialist_model`."""
    if not specialist_model:
        return False
    if boss_model and (
        specialist_model == boss_model
        or specialist_model.startswith(f"{boss_model}:")
        or boss_model.startswith(f"{specialist_model}:")
    ):
        return False
    if vram_total_gb is None:
        gpus = read_nvidia_gpus()
        vram_gb = sum(float(g.get("vram_total_gb") or 0.0) for g in gpus)
    else:
        vram_gb = float(vram_total_gb)
    if vram_gb <= 0:
        return False
    spec_gb = estimate_model_size_gb(specialist_model)
    boss_gb = estimate_model_size_gb(boss_model) if boss_model else 0.0
    return (boss_gb + spec_gb) > (vram_gb * 0.85) or spec_gb >= (vram_gb * 0.72)


async def maybe_unload_boss_for_specialist(
    client: httpx.AsyncClient,
    boss_model: str,
    specialist_model: str,
    ollama_root: str = "http://127.0.0.1:11434",
) -> bool:
    """Libère la VRAM (Boss + éventuels embeddings/ouvriers résiduels) si Boss + Spécialiste dépassent la VRAM GPU."""
    if not needs_exclusive_vram_relay(boss_model, specialist_model):
        return False
    unloaded_any = False
    try:
        r_ps = await client.get(f"{ollama_root}/api/ps", timeout=3.0)
        if r_ps.status_code == 200:
            for m in r_ps.json().get("models", []):
                mname = (m.get("name") or "").strip()
                if not mname or mname == specialist_model or mname.startswith(f"{specialist_model}:"):
                    continue
                if "embed" in mname.lower():
                    try:
                        await client.post(f"{ollama_root}/api/embed", json={"model": mname, "input": "x", "keep_alive": 0}, timeout=8.0)
                    except Exception:
                        pass
                else:
                    await unload_ollama_model_quiet(client, mname, ollama_root)
                unloaded_any = True
    except Exception:
        pass
    if not unloaded_any and boss_model and boss_model != specialist_model:
        await unload_ollama_model_quiet(client, boss_model, ollama_root)
        unloaded_any = True
    return unloaded_any


class VramConcurrencyCoordinator:
    """Coordinateur asynchrone partagé/exclusif pour requêtes simultanées sans thrashing VRAM.

    - Requêtes partagées (Boss + spécialistes qui cohabitent en VRAM) : s'exécutent
      **toutes en parallèle** (aucun déchargement, zéro blocage mutuel).
    - Requêtes exclusives (spécialiste lourd > capacité VRAM simultanée, ex. 32B sur 24 Go) :
      attendent proprement la fin des requêtes partagées en cours, regroupent les requêtes
      concurrentes visant le **même** modèle lourd, et ne déchargent ce modèle que si
      d'autres requêtes (Boss ou autre modèle lourd) attendent la VRAM.
    """

    def __init__(self, max_heavy_parallel: int = 2) -> None:
        self._max_heavy_parallel = max(1, int(max_heavy_parallel))
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._cond: Optional[asyncio.Condition] = None
        self._active_shared = 0
        self._waiting_shared = 0
        self._active_exclusive = 0
        self._exclusive_model: Optional[str] = None
        self._waiting_exclusive = 0
        self._heavy_prepared_model: Optional[str] = None

    def _get_cond(self) -> asyncio.Condition:
        loop = asyncio.get_running_loop()
        if self._loop is not loop or self._cond is None:
            self._loop = loop
            self._cond = asyncio.Condition()
            self._active_shared = 0
            self._waiting_shared = 0
            self._active_exclusive = 0
            self._exclusive_model = None
            self._waiting_exclusive = 0
            self._heavy_prepared_model = None
        return self._cond

    def snapshot(self) -> Dict[str, Any]:
        return {
            "active_shared": self._active_shared,
            "waiting_shared": self._waiting_shared,
            "active_exclusive": self._active_exclusive,
            "exclusive_model": self._exclusive_model,
            "waiting_exclusive": self._waiting_exclusive,
        }

    @asynccontextmanager
    async def acquire(
        self,
        model_name: str,
        boss_model: str = "",
        ollama_root: str = "http://127.0.0.1:11434",
        force_exclusive: bool = False,
        vram_total_gb: Optional[float] = None,
    ) -> AsyncIterator[bool]:
        """Acquiert un bail concurrent adapté au matériel. Yields `is_exclusive`."""
        exclusive = force_exclusive or needs_exclusive_vram_relay(
            boss_model, model_name, vram_total_gb=vram_total_gb
        )
        cond = self._get_cond()

        if not exclusive:
            heavy_to_evict: Optional[str] = None
            async with cond:
                self._waiting_shared += 1
                try:
                    await cond.wait_for(lambda: self._exclusive_model is None)
                finally:
                    self._waiting_shared -= 1
                if self._heavy_prepared_model and self._heavy_prepared_model != model_name:
                    heavy_to_evict = self._heavy_prepared_model
                    self._heavy_prepared_model = None
                self._active_shared += 1
            if heavy_to_evict:
                try:
                    async with httpx.AsyncClient(timeout=15.0, verify=False, trust_env=False) as cl:
                        await unload_ollama_model_quiet(cl, heavy_to_evict, ollama_root)
                except Exception:
                    pass
            try:
                yield False
            finally:
                async with cond:
                    self._active_shared -= 1
                    if self._active_shared == 0:
                        cond.notify_all()
            return

        # Mode exclusif (uniquement quand la VRAM matérielle impose le relais)
        need_vram_prep = False
        async with cond:
            self._waiting_exclusive += 1
            try:
                # Coalesce les requêtes simultanées vers le MÊME modèle lourd (jusqu'à max_heavy_parallel)
                await cond.wait_for(
                    lambda: (
                        self._active_shared == 0
                        and (
                            self._exclusive_model is None
                            or (
                                self._exclusive_model == model_name
                                and self._active_exclusive < self._max_heavy_parallel
                            )
                        )
                    )
                )
            finally:
                self._waiting_exclusive -= 1

            first_for_model = self._exclusive_model != model_name
            self._exclusive_model = model_name
            self._active_exclusive += 1
            need_vram_prep = first_for_model and (self._heavy_prepared_model != model_name)

        if need_vram_prep and model_name:
            try:
                async with httpx.AsyncClient(timeout=15.0, verify=False, trust_env=False) as cl:
                    await maybe_unload_boss_for_specialist(cl, boss_model, model_name, ollama_root)
                self._heavy_prepared_model = model_name
            except Exception:
                pass

        try:
            yield True
        finally:
            should_unload_heavy = False
            async with cond:
                self._active_exclusive -= 1
                if self._active_exclusive == 0:
                    # Libère la VRAM lourde uniquement si d'autres requêtes attendent (Boss/partagées ou autre lourd)
                    should_unload_heavy = bool(
                        model_name and (self._waiting_shared > 0 or self._waiting_exclusive > 0)
                    )
                    if not should_unload_heavy:
                        # Garde le modèle chaud un instant, mais rend le verrou disponible pour la suite
                        self._exclusive_model = None
                        cond.notify_all()
            if should_unload_heavy:
                try:
                    async with httpx.AsyncClient(timeout=15.0, verify=False, trust_env=False) as cl:
                        await unload_ollama_model_quiet(cl, model_name, ollama_root)
                except Exception:
                    pass
                async with cond:
                    self._heavy_prepared_model = None
                    self._exclusive_model = None
                    cond.notify_all()


vram_coordinator = VramConcurrencyCoordinator(max_heavy_parallel=2)


def fast_pre_route(
    prompt: str,
    has_tools: bool = False,
    has_chains: bool = False,
) -> Optional[Tuple[str, str]]:
    """Pré-routage déterministe en 0 ms pour les signaux 100 % non ambigus.

    Évite d'occuper le Boss LLM lorsque la cible est déjà garantie par les règles prioritaires.
    """
    if has_tools:
        return "agent-coder", "fast-path:ide-tools"
    if _CHAIN_EXPLICIT_RE.search(prompt or ""):
        return "chain", "fast-path:dynamic-multi-agent" if not has_chains else "fast-path:explicit-chain"
    if _WEB_REALTIME_RE.search(prompt or ""):
        return "agent-web-search", "fast-path:web-realtime"
    if _LOGIC_RIDDLE_RE.search(prompt or ""):
        return "agent-reasoner", "fast-path:logic-reasoning"
    return None


def _route_cache_key(prompt: str, tier_id: str, has_tools: bool, has_chains: bool) -> str:
    norm = re.sub(r"\s+", " ", (prompt or "").strip().lower())[:700]
    digest = hashlib.sha256(f"{tier_id}|{int(has_tools)}|{int(has_chains)}|{norm}".encode("utf-8")).hexdigest()[:24]
    return digest


async def route_request_via_boss(
    prompt: str,
    tier_id: str,
    has_tools: bool = False,
    tool_names: Optional[List[str]] = None,
    has_chains: bool = False,
    routine_hint: str = "",
    ollama_root: str = "http://127.0.0.1:11434",
) -> Dict[str, Any]:
    """Route la requête utilisateur le plus vite possible via le Boss du palier (parallèle-safe)."""
    t0 = time.perf_counter()
    installed: List[str] = []

    # 1) Pré-routage déterministe 0 ms (outils IDE, chaîne multi-agents explicite)
    pre = fast_pre_route(prompt, has_tools=has_tools, has_chains=has_chains)
    if pre is not None:
        boss_model = resolve_boss_model_for_tier(tier_id, installed)
        return {
            "boss_model": boss_model,
            "target": pre[0],
            "reason": pre[1],
            "routing_ms": int((time.perf_counter() - t0) * 1000),
            "valid_json": True,
        }

    # 2) Cache TTL de routage (0 ms sur requêtes répétées / retries concurrents)
    ckey = _route_cache_key(prompt, tier_id, has_tools, has_chains)
    now = time.monotonic()
    cached = _ROUTE_CACHE.get(ckey)
    if cached and (now - cached[0]) < _ROUTE_CACHE_TTL_S:
        _ROUTE_CACHE.move_to_end(ckey)
        out = dict(cached[1])
        out["routing_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    try:
        async with httpx.AsyncClient(timeout=180.0, verify=False, trust_env=False) as client:
            installed = await get_installed_models_cached(client, ollama_root)
            boss_model = resolve_boss_model_for_tier(tier_id, installed)

            user_msg = f"Demande :\n{prompt[:700]}"
            if routine_hint:
                user_msg += f"\n[{routine_hint}]"
            if has_tools:
                tlist = ", ".join(tool_names or [])
                user_msg += f"\n[Contexte IDE : outils disponibles = {tlist}]"

            # Bail partagé sur le Boss : plusieurs routages s'exécutent en parallèle !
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
                            {"role": "system", "content": BOSS_ROUTING_SYSTEM_PROMPT},
                            {"role": "user", "content": user_msg},
                        ],
                        "options": {
                            "temperature": 0.0,
                            "num_predict": 32,
                        },
                    },
                )
            routing_ms = int((time.perf_counter() - t0) * 1000)
            if r.status_code != 200:
                return {
                    "boss_model": boss_model,
                    "target": "direct",
                    "reason": f"Boss HTTP {r.status_code}",
                    "routing_ms": routing_ms,
                    "valid_json": False,
                }
            data = r.json()
            msg_obj = data.get("message") or {}
            raw_content = strip_think_tags(msg_obj.get("content") or msg_obj.get("thinking") or "")
            parsed = _extract_first_json_object(raw_content)
            if not parsed:
                m_tgt = re.search(r'"target"\s*:\s*"([^"]+)"', raw_content)
                if m_tgt:
                    parsed = {"target": m_tgt.group(1), "reason": ""}
                else:
                    return {
                        "boss_model": boss_model,
                        "target": "direct",
                        "reason": f"JSON Boss invalide: {raw_content[:80]}",
                        "routing_ms": routing_ms,
                        "valid_json": False,
                    }
            target = str(parsed.get("target") or "").strip().lower()
            reason = str(parsed.get("reason") or "").strip()[:140]
            if target in SHORT_TARGET_ALIASES:
                target = SHORT_TARGET_ALIASES[target]
            if target not in VALID_TARGETS:
                matched = next((k for k in VALID_AGENT_KEYS if k in target), None)
                if matched:
                    target = matched
                elif any(alias in target for alias in SHORT_TARGET_ALIASES):
                    target = next(v for a, v in SHORT_TARGET_ALIASES.items() if a in target)
                elif "chain" in target or "multi" in target:
                    target = "chain"
                else:
                    return {
                        "boss_model": boss_model,
                        "target": "direct",
                        "reason": f"Cible inconnue '{target}'",
                        "routing_ms": routing_ms,
                        "valid_json": False,
                    }

            res_obj = {
                "boss_model": boss_model,
                "target": target,
                "reason": reason,
                "routing_ms": routing_ms,
                "valid_json": True,
            }
            _ROUTE_CACHE[ckey] = (time.monotonic(), dict(res_obj))
            if len(_ROUTE_CACHE) > _ROUTE_CACHE_MAX:
                _ROUTE_CACHE.popitem(last=False)
            return res_obj
    except Exception as exc:
        return {
            "boss_model": resolve_boss_model_for_tier(tier_id, installed),
            "target": "direct",
            "reason": f"Erreur routage Boss: {type(exc).__name__}",
            "routing_ms": int((time.perf_counter() - t0) * 1000),
            "valid_json": False,
        }
