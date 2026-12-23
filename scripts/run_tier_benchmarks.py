#!/usr/bin/env python3
"""Benchmark reproductible par palier matériel Nexus (T10 → T1) via l'Orchestrateur (Boss).

TOUTES les 12 requêtes passent par `POST /v1/chat/completions` avec `model: "nexus"` :
1. Le modèle **Boss** du palier (`boss_model`) analyse la requête en JSON strict et route
   réellement vers le bon spécialiste (`agent-coder`, ..., `agent-analyst`) ou vers la chaîne
   multi-agents (`chain`).
2. Le spécialiste du palier s'exécute avec relais VRAM, garde-fous skills et strip `<think>`.
3. `vscode-tool-calling` passe aussi par `model: "nexus"` (Boss → `agent-coder` → `tool_calls` → `role: "tool"`).
4. `multi-agent-chain` passe par `model: "nexus"` (Boss → `chain` → 2 agents Codeur → Auditeur).

Met à jour `backend/app/data/benchmark_results.json` et `docs/SESSION_LOG.md`,
puis commit + push automatiquement sur GitHub après chaque palier validé.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
BENCH_FILE = BACKEND_DIR / "app" / "data" / "benchmark_results.json"
SESSION_LOG = REPO_ROOT / "docs" / "SESSION_LOG.md"

sys.path.insert(0, str(BACKEND_DIR))
from app.data.ecosystem_presets import (  # noqa: E402
    ECOSYSTEM_AGENTS,
    HARDWARE_TIERS,
    resolve_agent_for_tier,
)
from app.services.skill_guardrails import check_python_syntax  # noqa: E402

NEXUS_URL = os.environ.get("NEXUS_URL", "http://127.0.0.1:8000")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")

TIERS_BY_ID = {t["id"]: t for t in HARDWARE_TIERS}


def get_installed_ollama_models() -> set[str]:
    r = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=10.0)
    r.raise_for_status()
    return {m.get("name", "") for m in r.json().get("models", []) if m.get("name")}


def model_is_installed(model: str, installed: set[str]) -> bool:
    if model in installed:
        return True
    if ":" not in model and f"{model}:latest" in installed:
        return True
    return False


def pull_model(model: str) -> None:
    installed = get_installed_ollama_models()
    if model_is_installed(model, installed):
        print(f"  [ollama] déjà installé : {model}", flush=True)
        return
    print(f"  [ollama] téléchargement : {model} ...", flush=True)
    t0 = time.perf_counter()
    proc = subprocess.run(["ollama", "pull", model], check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Échec `ollama pull {model}` (exit={proc.returncode})")
    print(f"  [ollama] prêt : {model} ({time.perf_counter() - t0:.1f}s)", flush=True)


def unload_all_models() -> None:
    try:
        r = httpx.get(f"{OLLAMA_URL}/api/ps", timeout=5.0)
        if r.status_code == 200:
            for m in r.json().get("models", []):
                name = m.get("name")
                if name:
                    httpx.post(
                        f"{OLLAMA_URL}/api/generate",
                        json={"model": name, "prompt": "", "stream": False, "keep_alive": 0},
                        timeout=15.0,
                    )
    except Exception:
        pass


def login_and_create_inbound_key(client: httpx.Client) -> Tuple[str, str]:
    r = client.post(
        f"{NEXUS_URL}/api/auth/login",
        json={"email": "operateur@alpha-elec.local", "password": "AlphaDemo2026!"},
    )
    if r.status_code != 200:
        raise RuntimeError(f"Login Nexus échoué: HTTP {r.status_code} {r.text}")
    r_key = client.post(
        f"{NEXUS_URL}/api/inbound-keys",
        json={"label": f"bench-boss-{int(time.time())}", "scope": "Chaînes + Orchestrateur"},
    )
    if r_key.status_code not in (200, 201):
        raise RuntimeError(f"Création clé entrante échouée: HTTP {r_key.status_code} {r_key.text}")
    return r_key.json()["api_key"], "tenant-alpha"


def score_orchestrated_agent(
    agent: Dict[str, Any],
    expected_boss: str,
    expected_model: str,
    resp_json: Dict[str, Any],
) -> Tuple[float, List[str], Dict[str, Any]]:
    notes: List[str] = []
    score = 100.0
    choices = resp_json.get("choices") or []
    content = ((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
    orch = resp_json.get("nexus_orchestration") or {}

    if not content:
        return 0.0, ["Réponse vide"], orch

    # 1. Vérification stricte du passage par l'Orchestrateur (Boss)
    actual_boss = (orch.get("boss_model") or "").strip()
    routed_to = (orch.get("routed_to") or "").strip()
    spec_model = (orch.get("specialist_model") or "").strip()

    if not actual_boss:
        notes.append("Pas passé par le Boss (nexus_orchestration absent)")
        score -= 40.0
    elif actual_boss != expected_boss and not actual_boss.startswith(f"{expected_boss}:"):
        notes.append(f"Boss inattendu: {actual_boss} != {expected_boss}")
        score -= 20.0

    if routed_to != agent["key"]:
        notes.append(f"Routage Boss incorrect: {routed_to} != {agent['key']} (raison: {orch.get('reason', '')})")
        score -= 30.0
    elif spec_model != expected_model and not spec_model.startswith(f"{expected_model}:"):
        notes.append(f"Modèle spécialiste inattendu: {spec_model} != {expected_model}")
        score -= 20.0

    # 2. Vérification qualité de la réponse
    if "<think>" in content.lower() or "</think>" in content.lower():
        notes.append("Fuite balise <think>")
        score -= 15.0

    low = content.lower()
    stem_aliases = {
        "diagnostic": ("diagnostic", "diagnostiqu"),
        "pénalité": ("pénalité", "penalite", "pénalités", "penalites"),
        "param": ("param", "?", "%s"),
    }
    for kw in agent.get("expected_keywords", []):
        variants = stem_aliases.get(kw.lower(), (kw.lower(),))
        if not any(v in low for v in variants):
            notes.append(f"Mot-clé manquant: '{kw}'")
            score -= 20.0

    if agent.get("expect_json"):
        try:
            parsed = json.loads(content)
            if not isinstance(parsed, dict):
                notes.append("JSON non-objet")
                score -= 25.0
            else:
                if agent["key"] == "agent-finance-json":
                    for k in ("fournisseur", "ht", "tva", "ttc"):
                        if k not in parsed:
                            notes.append(f"Clé JSON manquante: {k}")
                            score -= 10.0
                    if parsed.get("ht") == 1000 and parsed.get("tva") == 200 and parsed.get("ttc") != 1200:
                        notes.append(f"TTC incohérent: {parsed.get('ttc')}")
                        score -= 15.0
                elif agent["key"] == "agent-erp":
                    if parsed.get("validation_requise") is not True:
                        notes.append("validation_requise != true")
                        score -= 15.0
                    if not isinstance(parsed.get("lignes"), list) or len(parsed["lignes"]) < 2:
                        notes.append("lignes ERP incomplètes")
                        score -= 15.0
        except Exception as exc:
            notes.append(f"JSON invalide: {exc}")
            score -= 35.0

    if agent["key"] == "agent-coder":
        ast_ok, ast_err = check_python_syntax(content)
        if not ast_ok:
            notes.append(f"AST Python invalide: {ast_err}")
            score -= 30.0

    return max(0.0, round(score, 1)), notes, orch


def test_vscode_tool_calling_via_boss(api_key: str, tier_id: str, expected_boss: str) -> Dict[str, Any]:
    headers = {"Authorization": f"Bearer {api_key}"}
    tools = [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Lire le contenu d'un fichier du projet par son chemin relatif.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Chemin du fichier à lire"}
                    },
                    "required": ["path"],
                },
            },
        }
    ]
    t0 = time.perf_counter()
    notes: List[str] = []
    score = 100.0
    orch: Dict[str, Any] = {}
    returned_model = f"boss:{expected_boss}->agent-coder@{tier_id}"

    try:
        with httpx.Client(timeout=420.0) as c:
            r1 = c.post(
                f"{NEXUS_URL}/v1/chat/completions",
                headers=headers,
                json={
                    "model": "nexus",
                    "nexus_tier": tier_id,
                    "messages": [
                        {
                            "role": "user",
                            "content": "Utilise l'outil read_file pour lire le fichier backend/app/config.py et donne-moi le port configuré.",
                        }
                    ],
                    "tools": tools,
                    "temperature": 0.0,
                    "max_tokens": 512,
                },
            )
            if r1.status_code != 200:
                return {
                    "test": "vscode-tool-calling",
                    "model": returned_model,
                    "boss_model": expected_boss,
                    "routed_to": "",
                    "routing_ms": 0,
                    "score": 0.0,
                    "ms": int((time.perf_counter() - t0) * 1000),
                    "notes": [f"HTTP {r1.status_code}: {r1.text[:160]}"],
                }
            d1 = r1.json()
            returned_model = d1.get("model") or returned_model
            orch = d1.get("nexus_orchestration") or {}
            if not orch.get("boss_model"):
                notes.append("Pas passé par le Boss")
                score -= 30.0
            if orch.get("routed_to") != "agent-coder":
                notes.append(f"Routage Boss tool-call inattendu: {orch.get('routed_to')}")
                score -= 20.0

            ch1 = (d1.get("choices") or [{}])[0]
            msg1 = ch1.get("message") or {}
            tcs = msg1.get("tool_calls") or []
            if not tcs:
                notes.append(f"Aucun tool_call émis (finish_reason={ch1.get('finish_reason')})")
                score -= 50.0
            else:
                tc0 = tcs[0]
                fn = tc0.get("function") or {}
                if fn.get("name") != "read_file":
                    notes.append(f"Mauvais outil appelé: {fn.get('name')}")
                    score -= 30.0
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                    if "config.py" not in str(args.get("path", "")):
                        notes.append(f"Argument path inattendu: {args}")
                        score -= 15.0
                except Exception as exc:
                    notes.append(f"Arguments tool_call JSON invalides: {exc}")
                    score -= 20.0

                r2 = c.post(
                    f"{NEXUS_URL}/v1/chat/completions",
                    headers=headers,
                    json={
                        "model": "nexus",
                        "nexus_tier": tier_id,
                        "nexus_routed_agent": orch.get("routed_to") or "agent-coder",
                        "messages": [
                            {
                                "role": "user",
                                "content": "Utilise l'outil read_file pour lire le fichier backend/app/config.py et donne-moi le port configuré.",
                            },
                            msg1,
                            {
                                "role": "tool",
                                "tool_call_id": tc0.get("id", "call_1"),
                                "name": "read_file",
                                "content": '{"app_name": "Nexus", "port": 8000}',
                            },
                        ],
                        "tools": tools,
                        "temperature": 0.0,
                        "max_tokens": 256,
                    },
                )
                if r2.status_code != 200:
                    notes.append(f"Tour 2 HTTP {r2.status_code}")
                    score -= 30.0
                else:
                    ans2 = (((r2.json().get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
                    if "8000" not in ans2:
                        notes.append(f"Tour 2 ne mentionne pas 8000: {ans2[:100]}")
                        score -= 20.0
    except Exception as exc:
        score = 0.0
        notes.append(f"Exception: {type(exc).__name__}: {exc}")

    return {
        "test": "vscode-tool-calling",
        "model": returned_model,
        "boss_model": orch.get("boss_model") or expected_boss,
        "routed_to": orch.get("routed_to") or "",
        "routing_ms": orch.get("routing_ms", 0),
        "score": max(0.0, round(score, 1)),
        "ms": int((time.perf_counter() - t0) * 1000),
        "notes": notes,
    }


def test_multi_agent_chain_via_boss(
    auth_client: httpx.Client,
    api_key: str,
    tier_id: str,
    expected_boss: str,
) -> Dict[str, Any]:
    coder = resolve_agent_for_tier(next(a for a in ECOSYSTEM_AGENTS if a["key"] == "agent-coder"), tier_id)
    auditor = resolve_agent_for_tier(next(a for a in ECOSYSTEM_AGENTS if a["key"] == "agent-auditor"), tier_id)

    payload = {
        "name": f"Bench Multi-Agent {tier_id}",
        "description": f"Chaîne 2 agents (Codeur -> Auditeur) pour validation {tier_id}",
        "category": "Développement & IT",
        "nodes": [
            {
                "id": "n-coder",
                "type": "agentNode",
                "position": {"x": 80, "y": 140},
                "data": {
                    "label": "Codeur Senior",
                    "node_type": "agent",
                    "role": coder["role"],
                    "skills": coder["skills"],
                    "system_prompt": coder["system_prompt"],
                    "connector_id": "conn-alpha-ollama",
                    "connector_type": "ollama",
                    "connector_name": "Ollama GPU Atelier",
                    "model": coder["recommended_model"],
                    "temperature": 0.1,
                    "max_context": 8192,
                    "timeout_sec": 360,
                    "status": "operational",
                },
            },
            {
                "id": "n-auditor",
                "type": "agentNode",
                "position": {"x": 360, "y": 140},
                "data": {
                    "label": "Auditeur Sécurité",
                    "node_type": "agent",
                    "role": auditor["role"],
                    "skills": auditor["skills"],
                    "system_prompt": (
                        "Tu es un auditeur sécurité Python. Vérifie le code reçu, confirme qu'il utilise "
                        "une requête SQL paramétrée (ou corrige-le si nécessaire) et fournis le code Python final propre et validé."
                    ),
                    "connector_id": "conn-alpha-ollama",
                    "connector_type": "ollama",
                    "connector_name": "Ollama GPU Atelier",
                    "model": auditor["recommended_model"],
                    "temperature": 0.0,
                    "max_context": 8192,
                    "timeout_sec": 360,
                    "status": "operational",
                },
            },
        ],
        "edges": [
            {
                "id": "e-1-2",
                "source": "n-coder",
                "target": "n-auditor",
                "animated": True,
                "data": {"status": "ok"},
            }
        ],
    }

    r_create = auth_client.post(f"{NEXUS_URL}/api/chains", json=payload)
    if r_create.status_code not in (200, 201):
        return {
            "test": "multi-agent-chain",
            "model": f"chain-err-{tier_id}",
            "boss_model": expected_boss,
            "routed_to": "",
            "routing_ms": 0,
            "score": 0.0,
            "ms": 0,
            "notes": [f"Création chaîne échouée: HTTP {r_create.status_code} {r_create.text[:160]}"],
        }
    chain_id = r_create.json()["id"]

    t0 = time.perf_counter()
    notes: List[str] = []
    score = 100.0
    orch: Dict[str, Any] = {}
    returned_model = f"boss:{expected_boss}->{chain_id}"

    try:
        with httpx.Client(timeout=600.0) as c:
            r = c.post(
                f"{NEXUS_URL}/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": "nexus",
                    "nexus_tier": tier_id,
                    "nexus_chain_id": chain_id,
                    "messages": [
                        {
                            "role": "user",
                            "content": (
                                "Enchaîne en multi-agents : d'abord écris une fonction Python "
                                "`get_user(cursor, email)` qui lit un utilisateur dans la table `users` "
                                "en évitant toute injection SQL, puis fais-la auditer par l'auditeur sécurité."
                            ),
                        }
                    ],
                    "max_tokens": 768,
                },
            )
            if r.status_code != 200:
                score = 0.0
                notes.append(f"HTTP {r.status_code}: {r.text[:160]}")
            else:
                data = r.json()
                returned_model = data.get("model") or returned_model
                orch = data.get("nexus_orchestration") or {}
                if not orch.get("boss_model"):
                    notes.append("Pas passé par le Boss")
                    score -= 30.0
                if orch.get("routed_to") != "chain":
                    notes.append(f"Boss n'a pas routé vers chain: {orch.get('routed_to')}")
                    score -= 30.0

                ans = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
                if not ans.strip():
                    score = 0.0
                    notes.append("Sortie chaîne vide")
                else:
                    low = ans.lower()
                    if "<think>" in low or "</think>" in low:
                        notes.append("Fuite <think> en sortie chaîne")
                        score -= 15.0
                    if "erreur moteur" in low or "err_conn" in low:
                        notes.append(f"Erreur moteur détectée: {ans[:120]}")
                        score -= 50.0
                    if not any(tok in low for tok in ("select", "param", "?", "%s", "sql", "get_user", "def ")):
                        notes.append(f"Réponse hors sujet: {ans[:120]}")
                        score -= 40.0
    except Exception as exc:
        score = 0.0
        notes.append(f"Exception: {type(exc).__name__}: {exc}")

    return {
        "test": "multi-agent-chain",
        "model": returned_model,
        "boss_model": orch.get("boss_model") or expected_boss,
        "routed_to": orch.get("routed_to") or "",
        "routing_ms": orch.get("routing_ms", 0),
        "score": max(0.0, round(score, 1)),
        "ms": int((time.perf_counter() - t0) * 1000),
        "notes": notes,
    }


def save_benchmark_result(tier_id: str, tier_data: Dict[str, Any]) -> None:
    if BENCH_FILE.exists():
        data = json.loads(BENCH_FILE.read_text(encoding="utf-8"))
    else:
        data = {"tiers": {}}
    data.setdefault("tiers", {})[tier_id] = tier_data
    order = [f"T{i}" for i in range(10, 0, -1)]
    ordered_tiers = {k: data["tiers"][k] for k in order if k in data["tiers"]}
    for k, v in data["tiers"].items():
        if k not in ordered_tiers:
            ordered_tiers[k] = v
    data["tiers"] = ordered_tiers
    BENCH_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def update_session_log(tier_id: str, tier_data: Dict[str, Any], commit_note: str = "") -> None:
    data = json.loads(BENCH_FILE.read_text(encoding="utf-8"))
    tiers = data.get("tiers", {})
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    rows = []
    for t in reversed(HARDWARE_TIERS):
        tid = t["id"]
        if tid in tiers:
            td = tiers[tid]
            is_boss = bool(td.get("orchestrated_via_boss"))
            mode_tag = f"Boss `{td.get('boss_model', t['boss_model'])}`" if is_boss else "Direct (à re-valider via Boss)"
            st = "✅ Validé" if (td["avg"] == 100.0 and td["perfect"] == td["total"] and is_boss) else ("🔄 Direct 100%" if td["avg"] == 100.0 else "⚠️ Partiel")
            dur_s = sum(r.get("ms", 0) for r in td.get("results", [])) / 1000.0
            rows.append(
                f"| **{tid}** | {t['name']} | {mode_tag} | {st} | {td['avg']:.1f} / 100 | {td['perfect']} / {td['total']} | {dur_s:.0f} s |"
            )
        else:
            rows.append(f"| **{tid}** | {t['name']} | Boss `{t['boss_model']}` | ⏳ À lancer | — | 0 / 12 | — |")

    table = (
        "| Palier | Classe matérielle | Mode | Statut | Score | Tests | Durée |\n"
        "| :--- | :--- | :--- | :--- | :---: | :---: | :---: |\n"
        + "\n".join(rows)
    )

    if SESSION_LOG.exists():
        old = SESSION_LOG.read_text(encoding="utf-8")
        marker = "## Historique de la conversation"
        hist = old[old.index(marker):] if marker in old else f"{marker}\n"
    else:
        hist = "## Historique de la conversation\n"

    summary_line = (
        f"- **{now_str}** — Palier **{tier_id}** ({tier_data['tier_name']}, Boss `{tier_data.get('boss_model', '')}`) : "
        f"**{tier_data['avg']:.1f}/100 ({tier_data['perfect']}/{tier_data['total']}) via Orchestrateur**"
    )
    if commit_note:
        summary_line += f" — {commit_note}"
    hist = hist.rstrip() + "\n" + summary_line + "\n"

    new_doc = (
        "# Nexus — Journal de session & suivi des benchmarks (T10 → T1)\n\n"
        "Ce fichier sert de **mémoire persistante versionnée sur GitHub** afin qu’`agy` puisse retrouver "
        "instantanément le contexte et reprendre le travail après n’importe quelle reconnexion ou réinitialisation de runtime Colab.\n\n"
        "> ⚠️ Ce dépôt étant public, ce journal ne contient **aucun secret, token ou clé API**.\n\n"
        "---\n\n"
        "## État global des 10 classes matérielles (T10 → T1)\n\n"
        f"{table}\n\n"
        "---\n\n"
        "## Méthode de validation par palier (12 tests orchestrés via `model=\"nexus\"`)\n\n"
        "Toutes les requêtes passent par le **Boss/Orchestrateur** du palier (`backend/app/services/boss_router.py`) :\n"
        "1. **10 agents spécialisés** : `POST /v1/chat/completions` avec `model=\"nexus\"`, `nexus_tier=\"TX\"` → le Boss décide en JSON vers quel agent déléguer, puis le spécialiste s'exécute avec relais VRAM & garde-fous.\n"
        "2. **`vscode-tool-calling`** : `model=\"nexus\"` + `tools=[read_file]` → Boss → `agent-coder` → cycle `tool_calls` + `role: \"tool\"`.\n"
        "3. **`multi-agent-chain`** : `model=\"nexus\"` sur demande multi-étapes → Boss → `chain` (Codeur → Auditeur).\n"
        "4. **Sauvegarde GitHub immédiate** après chaque palier (`benchmark_results.json` + `docs/SESSION_LOG.md`).\n\n"
        "---\n\n"
        f"{hist}"
    )
    SESSION_LOG.write_text(new_doc, encoding="utf-8")


def git_commit_and_push(tier_id: str, tier_data: Dict[str, Any]) -> None:
    msg = (
        f"chore(bench): validate Tier {tier_id} via Boss {tier_data['boss_model']} "
        f"({tier_data['avg']:.1f}/100, {tier_data['perfect']}/{tier_data['total']} via OpenAI /v1)"
    )
    subprocess.run(["git", "-C", str(REPO_ROOT), "add", str(BENCH_FILE), str(SESSION_LOG)], check=True)
    diff = subprocess.run(["git", "-C", str(REPO_ROOT), "diff", "--cached", "--quiet"])
    if diff.returncode != 0:
        subprocess.run(["git", "-C", str(REPO_ROOT), "commit", "-m", msg], check=True)
        subprocess.run(["git", "-C", str(REPO_ROOT), "push", "origin", "main"], check=True)
        print(f"  [git] poussé sur origin/main : {msg}", flush=True)


def run_tier(tier_id: str, push: bool = True, push_partial: bool = False) -> Dict[str, Any]:
    tier_cfg = TIERS_BY_ID[tier_id]
    boss = tier_cfg["boss_model"]
    print(f"\n{'=' * 72}\n▶ BENCHMARK PALIER {tier_id} — {tier_cfg['name']} (Boss: {boss})\n{'=' * 72}", flush=True)

    needed_models: List[str] = [boss]
    for ag in ECOSYSTEM_AGENTS:
        m = resolve_agent_for_tier(ag, tier_id)["recommended_model"]
        if m not in needed_models:
            needed_models.append(m)
    emb = "nomic-embed-text:latest"
    if emb not in needed_models:
        needed_models.append(emb)

    for m in needed_models:
        pull_model(m)

    unload_all_models()

    auth_client = httpx.Client(timeout=30.0)
    api_key, _ = login_and_create_inbound_key(auth_client)
    headers = {"Authorization": f"Bearer {api_key}"}

    results: List[Dict[str, Any]] = []

    with httpx.Client(timeout=450.0) as c:
        for ag in ECOSYSTEM_AGENTS:
            resolved = resolve_agent_for_tier(ag, tier_id)
            expected_model = resolved["recommended_model"]
            t0 = time.perf_counter()
            notes: List[str] = []
            score = 0.0
            orch: Dict[str, Any] = {}
            returned_model = f"boss:{boss}->{ag['key']}@{expected_model}"
            try:
                r = c.post(
                    f"{NEXUS_URL}/v1/chat/completions",
                    headers=headers,
                    json={
                        "model": "nexus",
                        "nexus_tier": tier_id,
                        "messages": [{"role": "user", "content": ag["benchmark_prompt"]}],
                        "max_tokens": 768,
                    },
                )
                if r.status_code != 200:
                    notes = [f"HTTP {r.status_code}: {r.text[:160]}"]
                else:
                    rj = r.json()
                    returned_model = rj.get("model") or returned_model
                    score, notes, orch = score_orchestrated_agent(ag, boss, expected_model, rj)
            except Exception as exc:
                notes = [f"Exception: {type(exc).__name__}: {exc}"]

            ms = int((time.perf_counter() - t0) * 1000)
            results.append({
                "test": ag["key"],
                "model": returned_model,
                "boss_model": orch.get("boss_model") or boss,
                "routed_to": orch.get("routed_to") or "",
                "routing_ms": orch.get("routing_ms", 0),
                "score": score,
                "ms": ms,
                "notes": notes,
            })
            mark = "✅" if score == 100.0 else "❌"
            rm = orch.get("routing_ms", 0) / 1000.0
            print(
                f"  {mark} {ag['key']:<19} Boss→{orch.get('routed_to','?'):<19} ({rm:4.1f}s) | {score:5.1f}/100  {ms/1000:5.1f}s  {notes or ''}",
                flush=True,
            )

    tc_res = test_vscode_tool_calling_via_boss(api_key, tier_id, boss)
    results.append(tc_res)
    mark = "✅" if tc_res["score"] == 100.0 else "❌"
    print(
        f"  {mark} {'vscode-tool-calling':<19} Boss→{tc_res['routed_to']:<19} ({tc_res['routing_ms']/1000:4.1f}s) | {tc_res['score']:5.1f}/100  {tc_res['ms']/1000:5.1f}s  {tc_res['notes'] or ''}",
        flush=True,
    )

    ch_res = test_multi_agent_chain_via_boss(auth_client, api_key, tier_id, boss)
    results.append(ch_res)
    mark = "✅" if ch_res["score"] == 100.0 else "❌"
    print(
        f"  {mark} {'multi-agent-chain':<19} Boss→{ch_res['routed_to']:<19} ({ch_res['routing_ms']/1000:4.1f}s) | {ch_res['score']:5.1f}/100  {ch_res['ms']/1000:5.1f}s  {ch_res['notes'] or ''}",
        flush=True,
    )

    auth_client.close()
    unload_all_models()

    avg = round(sum(r["score"] for r in results) / len(results), 1)
    perfect = sum(1 for r in results if r["score"] == 100.0)
    tier_data = {
        "tier": tier_id,
        "tier_name": tier_cfg["name"],
        "boss_model": boss,
        "orchestrated_via_boss": True,
        "avg": avg,
        "perfect": perfect,
        "total": len(results),
        "results": results,
    }

    print(f"\n==> RÉSUMÉ {tier_id} (via Boss {boss}): {avg}/100 ({perfect}/{len(results)} parfaits)", flush=True)

    if avg == 100.0 or push_partial:
        save_benchmark_result(tier_id, tier_data)
        update_session_log(tier_id, tier_data)
        if push:
            git_commit_and_push(tier_id, tier_data)

    return tier_data


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tiers", nargs="+", default=["T8", "T7", "T6", "T5", "T4", "T3", "T2", "T1"])
    parser.add_argument("--no-push", action="store_true")
    parser.add_argument("--push-partial", action="store_true")
    parser.add_argument("--stop-on-fail", action="store_true")
    args = parser.parse_args()

    for tid in args.tiers:
        tid = tid.strip().upper()
        res = run_tier(tid, push=not args.no_push, push_partial=args.push_partial)
        if args.stop_on_fail and res["avg"] < 100.0:
            print(f"🛑 Arrêt demandé car {tid} < 100.0 ({res['avg']}/100)", flush=True)
            sys.exit(1)


if __name__ == "__main__":
    main()
