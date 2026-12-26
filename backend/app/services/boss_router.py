"""Routeur Orchestrateur (Boss) réel pour la passerelle OpenAI `/v1/chat/completions`.

Chaque requête envoyée avec `model: "nexus"` (ou `"auto"` / `"boss"`) passe d'abord par
le modèle **Boss** du palier matériel actif (T1..T10) qui décide en JSON strict :
- vers quel des 10 agents spécialisés déléguer (`agent-coder`, `agent-auditor`, ...),
- s'il faut exécuter une chaîne multi-agents (`chain`),
- ou s'il répond directement (`direct`).

Gère aussi le relais VRAM : si `boss + spécialiste` dépasse le budget VRAM du GPU local,
décharge temporairement le Boss avant de charger le spécialiste lourd.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List, Optional

import httpx

from app.data.ecosystem_presets import ECOSYSTEM_AGENTS, HARDWARE_TIERS, get_ecosystem_agent
from app.services.resource_manager import (
    estimate_model_size_gb,
    get_configured_orchestrator,
    read_nvidia_gpus,
)
from app.services.skill_guardrails import _extract_first_json_object, strip_think_tags

VALID_AGENT_KEYS = {a["key"] for a in ECOSYSTEM_AGENTS}
VALID_TARGETS = VALID_AGENT_KEYS | {"chain", "direct"}

BOSS_ROUTING_SYSTEM_PROMPT = (
    "Tu es l'Orchestrateur (Boss) de Nexus. Analyse la demande utilisateur et choisis UNE seule cible "
    "en répondant UNIQUEMENT par cet objet JSON compact : {\"target\": \"<id>\"}.\n\n"
    "PRIORITÉ ABSOLUE :\n"
    "1. Si `[Contexte IDE : outils disponibles = ...]` est présent dans le message → choisis TOUJOURS \"agent-coder\".\n"
    "2. Choisis \"chain\" UNIQUEMENT si le texte utilisateur contient explicitement « multi-agents » ou « enchaîne » (ne choisis JAMAIS \"chain\" pour un simple audit de code ou une question unique à un spécialiste).\n"
    "3. Si la demande interroge nos documents internes, archives, procédures, fiches techniques ou contacts sans fournir de code à auditer → choisis \"agent-rag-support\".\n\n"
    "Cibles autorisées (utilise l'identifiant exact) :\n"
    "- \"agent-coder\" : écrire, corriger ou optimiser une fonction ou du code (Python, TS, C/C++, etc.) ou appels d'outils IDE\n"
    "- \"agent-auditor\" : auditer une ligne/extrait de code pour trouver une faille sécurité OWASP / injection SQL\n"
    "- \"agent-devops\" : commande shell Linux, port TCP, Docker, Dockerfile, réseau, SRE (sans outil IDE)\n"
    "- \"agent-rag-support\" : répondre à un ticket support client / SAV matériel ou logiciel (ex. carte STM32, diagnostic)\n"
    "- \"agent-verifier\" : comparer une Source et un Brouillon pour corriger des chiffres/unités erronés\n"
    "- \"agent-sales\" : rédiger un email commercial B2B ou une relance de devis client\n"
    "- \"agent-finance-json\" : extraire une facture (fournisseur, HT, TVA, TTC) en JSON comptable\n"
    "- \"agent-legal\" : analyser une clause de contrat (tacite reconduction, pénalité, RGPD)\n"
    "- \"agent-erp\" : préparer un brouillon JSON de commande ERP / Odoo avec références SKU\n"
    "- \"agent-analyst\" : synthétiser une réunion ou un rapport en Décisions / Actions / Risques\n"
    "- \"chain\" : demande explicitement multi-étapes (ex. écrire du code PUIS le faire auditer, ou mention de chaîne multi-agents)\n"
    "- \"direct\" : salutation simple ou question conversationnelle générale sans besoin d'agent spécialisé\n\n"
    "Réponds UNIQUEMENT par {\"target\": \"<id>\"} sans aucun autre champ ni texte."
)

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
}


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


async def maybe_unload_boss_for_specialist(
    client: httpx.AsyncClient,
    boss_model: str,
    specialist_model: str,
    ollama_root: str = "http://127.0.0.1:11434",
) -> bool:
    """Libère la VRAM (Boss + éventuels embeddings/ouvriers résiduels) si Boss + Spécialiste dépassent la VRAM GPU."""
    if not specialist_model:
        return False
    gpus = read_nvidia_gpus()
    vram_gb = sum(float(g.get("vram_total_gb") or 0.0) for g in gpus)
    if vram_gb <= 0:
        return False
    spec_gb = estimate_model_size_gb(specialist_model)
    boss_gb = estimate_model_size_gb(boss_model) if (boss_model and boss_model != specialist_model) else 0.0
    if (boss_gb + spec_gb) > vram_gb * 0.85 or spec_gb >= vram_gb * 0.72:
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
    return False


async def route_request_via_boss(
    prompt: str,
    tier_id: str,
    has_tools: bool = False,
    tool_names: Optional[List[str]] = None,
    has_chains: bool = False,
    ollama_root: str = "http://127.0.0.1:11434",
) -> Dict[str, Any]:
    """Interroge réellement le modèle Boss du palier pour router la requête utilisateur."""
    t0 = time.perf_counter()
    installed: List[str] = []
    try:
        async with httpx.AsyncClient(timeout=180.0, verify=False, trust_env=False) as client:
            r_tags = await client.get(f"{ollama_root}/api/tags", timeout=4.0)
            if r_tags.status_code == 200:
                installed = [
                    m.get("name", "")
                    for m in r_tags.json().get("models", [])
                    if m.get("name") and "embed" not in m.get("name", "").lower()
                ]
            boss_model = resolve_boss_model_for_tier(tier_id, installed)

            user_msg = f"Demande utilisateur :\n{prompt[:1200]}"
            if has_tools:
                tlist = ", ".join(tool_names or [])
                user_msg += f"\n\n[Contexte IDE : outils disponibles = {tlist}]"

            r = await client.post(
                f"{ollama_root}/api/chat",
                json={
                    "model": boss_model,
                    "stream": False,
                    "think": False,
                    "format": "json",
                    "messages": [
                        {"role": "system", "content": BOSS_ROUTING_SYSTEM_PROMPT},
                        {"role": "user", "content": user_msg},
                    ],
                    "options": {
                        "temperature": 0.0,
                        "num_predict": 96,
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

            return {
                "boss_model": boss_model,
                "target": target,
                "reason": reason,
                "routing_ms": routing_ms,
                "valid_json": True,
            }
    except Exception as exc:
        return {
            "boss_model": resolve_boss_model_for_tier(tier_id, installed),
            "target": "direct",
            "reason": f"Erreur routage Boss: {type(exc).__name__}",
            "routing_ms": int((time.perf_counter() - t0) * 1000),
            "valid_json": False,
        }
