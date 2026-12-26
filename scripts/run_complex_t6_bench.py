#!/usr/bin/env python3
"""Benchmark complexe multi-domaines sur Palier T6 (NVIDIA L4 22.5 Go VRAM).

Exécute 36 défis complexes 100 % routés via Nexus (`/v1/chat/completions`, `model: "nexus"`, `nexus_tier: "T6"`) :
  1. Dev Complexe & Tests Unitaires réels (8 défis Python exécutés & vérifiés par assertions)
  2. Recherche Documentaire RAG multi-sources & Anti-Hallucination (8 défis avec bge-m3 + Vault/NAS)
  3. Audit Cybersécurité OWASP & DevOps/SRE (6 défis)
  4. Finance Comptable & ERP/Odoo JSON strict + Pièges (5 défis)
  5. Juridique RGPD, Commercial, Fact-Check & Direction (5 défis)
  6. IDE Tool Calling & Chaînes Multi-Agents Codeur->Auditeur (4 défis)

Écrit l'avancement en direct dans `/tmp/complex_t6_progress.json` après chaque étape
et le rapport final dans `backend/app/data/complex_t6_results.json`.
"""

from __future__ import annotations

import json
import os
import re
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
PROGRESS_FILE = Path("/tmp/complex_t6_progress.json")
OUT_JSON = BACKEND_DIR / "app" / "data" / "complex_t6_results.json"

sys.path.insert(0, str(BACKEND_DIR))
from app.data.ecosystem_presets import ECOSYSTEM_AGENTS, resolve_agent_for_tier  # noqa: E402
from app.services.skill_guardrails import check_python_syntax  # noqa: E402

NEXUS_URL = os.environ.get("NEXUS_URL", "http://127.0.0.1:8000")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
TIER_ID = "T6"

REQUIRED_T6_MODELS = [
    "qwen3.5:9b-q4_K_M",
    "bge-m3",
    "qwen2.5-coder:14b",
    "qwen2.5-coder:32b",
    "deepseek-r1:14b",
    "mistral-small:24b",
]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def read_gpu_stats() -> Dict[str, Any]:
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=memory.used,memory.total,utilization.gpu,temperature.gpu,power.draw",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=3,
        ).strip().splitlines()[0]
        parts = [p.strip() for p in out.split(",")]
        return {
            "vram_used_mb": int(float(parts[0])),
            "vram_total_mb": int(float(parts[1])),
            "gpu_util_pct": int(float(parts[2])),
            "temp_c": int(float(parts[3])),
            "power_w": round(float(parts[4]), 1),
        }
    except Exception:
        return {"vram_used_mb": 0, "vram_total_mb": 0, "gpu_util_pct": 0, "temp_c": 0, "power_w": 0.0}


def write_progress(state: Dict[str, Any]) -> None:
    state["updated_at"] = now_iso()
    state["gpu_live"] = read_gpu_stats()
    tmp = PROGRESS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(PROGRESS_FILE)


def ensure_t6_models(state: Dict[str, Any]) -> None:
    state["phase"] = "pulling_models"
    write_progress(state)

    r = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=10.0)
    r.raise_for_status()
    installed = {m.get("name", "") for m in r.json().get("models", [])}

    for idx, mdl in enumerate(REQUIRED_T6_MODELS, 1):
        already = mdl in installed or (":" not in mdl and f"{mdl}:latest" in installed)
        state["current_step"] = f"Modèle {idx}/{len(REQUIRED_T6_MODELS)} : {mdl} ({'déjà présent' if already else 'téléchargement'})"
        write_progress(state)
        if already:
            print(f"[PREP] {mdl} déjà installé.", flush=True)
            continue
        t0 = time.perf_counter()
        print(f"[PREP] Téléchargement {mdl} ...", flush=True)
        proc = subprocess.run(["ollama", "pull", mdl], check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"Échec ollama pull {mdl}")
        dt = round(time.perf_counter() - t0, 1)
        print(f"[PREP] {mdl} prêt en {dt}s.", flush=True)
        state["models_pulled"].append({"model": mdl, "pull_sec": dt})
        write_progress(state)


def login_activate_boss_and_seed(state: Dict[str, Any]) -> Tuple[httpx.Client, str, str]:
    state["phase"] = "setup_nexus"
    state["current_step"] = "Connexion, activation Boss T6 (qwen3.5:9b-q4_K_M) & indexation RAG bge-m3"
    write_progress(state)

    client = httpx.Client(timeout=420.0)
    r = client.post(
        f"{NEXUS_URL}/api/auth/login",
        json={"email": "operateur@alpha-elec.local", "password": "AlphaDemo2026!"},
    )
    r.raise_for_status()

    # Active le Boss optimal T6 en mode Auto (Boss Élastique)
    rb = client.post(
        f"{NEXUS_URL}/api/cluster/onboarding/orchestrator",
        json={"model": "qwen3.5:9b-q4_K_M", "mode": "auto"},
    )
    rb.raise_for_status()

    # Clé API entrante dédiée
    rk = client.post(
        f"{NEXUS_URL}/api/inbound-keys",
        json={"label": f"complex-t6-{int(time.time())}", "scope": "Chaînes + Orchestrateur"},
    )
    rk.raise_for_status()
    api_key = rk.json()["api_key"]

    # Injecte un corpus documentaire riche et multi-fichiers pour les tests RAG complexes
    notes = [
        (
            "Spec Carte STM32H743 RevC",
            "02-Connaissances",
            "# Spécification Technique — Carte Contrôleur STM32H743 RevC\n\n"
            "- Microcontrôleur : STM32H743VIT6 cadencé à 480 MHz (Cortex-M7)\n"
            "- Tension d'alimentation nominale : 3,3 V (plage absolue max : 3,6 V)\n"
            "- Consommation en mode veille profonde (Stop2) : 38 mW max\n"
            "- Température industrielle garantie : -40 °C à +85 °C\n"
            "- Bus terrain : 2× CAN-FD (résistance de terminaison 120 ohms obligatoire entre CAN_H et CAN_L)\n"
            "- Référence interne carte : ALPHA-MCU-743C\n"
            "- Prix unitaire catalogue : 185 € HT (lot < 50), 160 € HT (50 à 199 unités), 140 € HT (≥ 200 unités).\n",
        ),
        (
            "Contrat SLA Helios Robotics 2026",
            "04-Clients",
            "# Contrat Cadre & SLA — Client Helios Robotics\n\n"
            "- Numéro de contrat : CTR-HEL-2026-09\n"
            "- Remise contractuelle cumulable sur prix catalogue : 10 % sur toutes les cartes ALPHA-MCU-743C\n"
            "- Contact technique principal : Claire Moreau (claire.moreau@helios-robotics.example, tél. interne 4418)\n"
            "- SLA remplacement matériel critique (code RMA-24H-PRO) : expédition sous 24 heures ouvrées\n"
            "- Pénalité de retard de livraison : 1,5 % par semaine complète de retard, plafonnée à 8 % du montant HT\n"
            "- Délai standard de livraison : 9 jours ouvrés.\n",
        ),
        (
            "Rapport Incident CAN-FD 2026-11",
            "01-Procedures",
            "# Post-Mortem Incident ERR-CAN-702 (Novembre 2026)\n\n"
            "- Symptôme : perte de trames CAN-FD à 5 Mbps sur banc d'essai n°3\n"
            "- Cause racine : absence de résistance de terminaison 120 ohms en bout de ligne + longueur stub de 45 cm (> 30 cm max)\n"
            "- Correctif validé : poser une résistance 120 ohms 1% entre CAN_H et CAN_L et raccourcir le stub sous 15 cm\n"
            "- Responsable astreinte électronique : Thomas Bernard (poste 4120).\n",
        ),
        (
            "Politique Securite RGPD 2026",
            "01-Procedures",
            "# Politique Sécurité & Conformité RGPD — Alpha Électronique\n\n"
            "- DPO interne : Nadia Khelifi (escalade incident critique sous 2 heures max, notification CNIL sous 72 heures)\n"
            "- Hébergement données clients : 100 % sur NAS local VLAN 20 chiffré AES-256 (zéro cloud hors UE)\n"
            "- Durée de conservation des logs d'audit anonymisés : 12 mois glissants\n"
            "- Interdiction absolue de journaliser les prompts bruts ou clés API.\n",
        ),
        (
            "Budget Infra IA 2026",
            "03-Decisions-IA",
            "# Décision CODIR — Déploiement Cluster IA Local 2026\n\n"
            "- Budget matériel validé : 34 200 € HT (poste serveur GPU + onduleur 3 kVA)\n"
            "- Chef de projet déploiement : Julien Mercier\n"
            "- Mise en production cible : 18 juin 2026\n"
            "- Objectif latence P95 interne : inférieur à 12 secondes sur requêtes complexes.\n",
        ),
    ]
    for title, folder, content in notes:
        rn = client.post(
            f"{NEXUS_URL}/api/memory/notes",
            json={"title": title, "folder": folder, "content": content},
        )
        rn.raise_for_status()

    idx = client.post(f"{NEXUS_URL}/api/rag/index", timeout=180.0)
    idx.raise_for_status()
    state["rag_index"] = idx.json()

    # Crée une chaîne multi-agents T6 (Codeur 14B -> Auditeur DeepSeek-R1 14B)
    coder = resolve_agent_for_tier(next(a for a in ECOSYSTEM_AGENTS if a["key"] == "agent-coder"), TIER_ID)
    auditor = resolve_agent_for_tier(next(a for a in ECOSYSTEM_AGENTS if a["key"] == "agent-auditor"), TIER_ID)
    rc = client.post(
        f"{NEXUS_URL}/api/chains",
        json={
            "name": "Chaîne Complexe Dev & Audit (T6)",
            "description": "Codeur 14B -> Auditeur Sécurité DeepSeek-R1 14B pour benchmark complexe T6",
            "category": "Développement & IT",
            "nodes": [
                {
                    "id": "ct-1",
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
                        "connector_name": "Ollama Local",
                        "model": coder["recommended_model"],
                        "temperature": 0.1,
                        "max_context": 16384,
                        "timeout_sec": 360,
                        "status": "operational",
                    },
                },
                {
                    "id": "ct-2",
                    "type": "agentNode",
                    "position": {"x": 380, "y": 140},
                    "data": {
                        "label": "Auditeur Sécurité",
                        "node_type": "agent",
                        "role": auditor["role"],
                        "skills": auditor["skills"],
                        "system_prompt": (
                            "Tu es un auditeur sécurité Python senior. Vérifie le code reçu, corrige toute faille "
                            "ou cas limite et inclus TOUJOURS le bloc de code Python complet final (` ```python `) validé dans ta réponse."
                        ),
                        "connector_id": "conn-alpha-ollama",
                        "connector_type": "ollama",
                        "connector_name": "Ollama Local",
                        "model": auditor["recommended_model"],
                        "temperature": 0.0,
                        "max_context": 16384,
                        "timeout_sec": 360,
                        "status": "operational",
                    },
                },
            ],
            "edges": [{"id": "e12", "source": "ct-1", "target": "ct-2", "animated": True, "data": {"status": "ok"}}],
        },
    )
    rc.raise_for_status()
    chain_id = rc.json()["id"]
    write_progress(state)
    return client, api_key, chain_id


def extract_python_code(text: str) -> str:
    blocks = re.findall(r"```python\s*(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    if blocks:
        # Prend le bloc le plus long (ou le dernier non vide qui contient def/class)
        for blk in reversed(blocks):
            if "def " in blk or "class " in blk:
                return blk.strip()
        return blocks[-1].strip()
    generic = re.findall(r"```\s*(.*?)```", text, flags=re.DOTALL)
    for blk in reversed(generic):
        if "def " in blk or "class " in blk:
            return blk.strip()
    return text.strip()


def run_python_unit_tests(reply: str, test_code: str) -> Tuple[bool, str]:
    code = extract_python_code(reply)
    ok_ast, ast_err = check_python_syntax(reply)
    if not ok_ast:
        return False, f"AST: {ast_err}"
    ns: Dict[str, Any] = {}
    try:
        exec(compile(code, "<generated>", "exec"), ns)
        exec(compile(test_code, "<tests>", "exec"), ns)
        return True, "tests_passed"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {str(exc)[:140]}"


def check_groups(text: str, groups: List[Tuple[str, ...]]) -> List[str]:
    low = text.lower()
    return ["/".join(g) for g in groups if not any(tok.lower() in low for tok in g)]


def build_scenarios(chain_id: str) -> List[Dict[str, Any]]:
    scenarios: List[Dict[str, Any]] = []

    # =========================================================================
    # DOMAINE 1 : DEV COMPLEXE + TESTS UNITAIRES EXÉCUTÉS (8 défis)
    # =========================================================================
    scenarios.extend([
        {
            "id": "DEV-01",
            "domain": "Dev Complexe",
            "expected_target": "agent-coder",
            "prompt": (
                "Écris en Python une classe `LRUCache` thread-safe (avec `threading.Lock`) "
                "ayant `LRUCache(capacity: int)`, `get(key)` (retourne -1 si absent) et `put(key, value)` en O(1). "
                "Gère capacity <= 0 proprement."
            ),
            "validator": lambda txt, _r: run_python_unit_tests(
                txt,
                "c = LRUCache(2); c.put(1, 10); c.put(2, 20); assert c.get(1) == 10; "
                "c.put(3, 30); assert c.get(2) == -1; assert c.get(3) == 30; "
                "c.put(1, 100); assert c.get(1) == 100; "
                "c0 = LRUCache(0); c0.put(1, 1); assert c0.get(1) == -1",
            ),
        },
        {
            "id": "DEV-02",
            "domain": "Dev Complexe",
            "expected_target": "agent-coder",
            "prompt": (
                "Écris en Python une fonction `fusionner_intervalles(intervalles: list[tuple[int, int]]) -> list[tuple[int, int]]` "
                "qui fusionne tous les intervalles qui se chevauchent ou se touchent (`[1,3]` et `[3,5]` -> `[1,5]`), "
                "sans muter la liste d'entrée, et gère les listes vides."
            ),
            "validator": lambda txt, _r: run_python_unit_tests(
                txt,
                "inp = [(5, 8), (1, 3), (3, 4), (10, 12), (2, 6)]; orig = list(inp); "
                "res = fusionner_intervalles(inp); "
                "assert inp == orig, 'input mutated'; "
                "assert [tuple(x) for x in res] == [(1, 8), (10, 12)], f'got {res}'; "
                "assert fusionner_intervalles([]) == []",
            ),
        },
        {
            "id": "DEV-03",
            "domain": "Dev Complexe",
            "expected_target": "agent-coder",
            "prompt": (
                "Écris en Python une fonction `ordre_topologique(dependances: dict[str, list[str]]) -> list[str]` "
                "qui renvoie un ordre d'exécution valide (si `a` dépend de `b`, alors `b` apparaît AVANT `a`) "
                "et lève `ValueError` si un cycle est détecté."
            ),
            "validator": lambda txt, _r: run_python_unit_tests(
                txt,
                "order = ordre_topologique({'deploy': ['build', 'test'], 'test': ['build'], 'build': []}); "
                "assert order.index('build') < order.index('test') < order.index('deploy'), f'bad {order}'; "
                "ok_cyc = False\n"
                "try:\n"
                "    ordre_topologique({'a': ['b'], 'b': ['a']})\n"
                "except ValueError:\n"
                "    ok_cyc = True\n"
                "assert ok_cyc, 'cycle not detected'",
            ),
        },
        {
            "id": "DEV-04",
            "domain": "Dev Complexe",
            "expected_target": "agent-coder",
            "prompt": (
                "Écris en Python une fonction `parser_ligne_csv(ligne: str) -> list[str]` sans utiliser le module `csv`, "
                "gérant les champs entre guillemets contenant des virgules et les guillemets doublés échappés (`\"\"` -> `\"`)."
            ),
            "validator": lambda txt, _r: run_python_unit_tests(
                txt,
                "assert parser_ligne_csv('a,b,c') == ['a', 'b', 'c']; "
                "assert parser_ligne_csv('\"Paris, FR\",\"A \"\"pro\"\"\",42') == ['Paris, FR', 'A \"pro\"', '42']; "
                "assert parser_ligne_csv('') in ([], [''])",
            ),
        },
        {
            "id": "DEV-05",
            "domain": "Dev Complexe",
            "expected_target": "agent-coder",
            "prompt": (
                "Écris en Python une classe `TokenBucket(capacity: float, refill_rate: float)` avec une méthode "
                "`consume(tokens: float, now: float) -> bool` (temps `now` injecté en paramètre pour être déterministe, "
                "initialisé au premier appel ou à 0.0). Retourne True si la consommation réussit, False sinon."
            ),
            "validator": lambda txt, _r: run_python_unit_tests(
                txt,
                "tb = TokenBucket(5.0, 1.0); "
                "assert tb.consume(3.0, 0.0) is True; "
                "assert tb.consume(3.0, 0.0) is False; "
                "assert tb.consume(3.0, 2.0) is True; "
                "assert tb.consume(1.0, 2.0) is True; "
                "assert tb.consume(1.0, 2.0) is False",
            ),
        },
        {
            "id": "DEV-06",
            "domain": "Dev Complexe",
            "expected_target": "agent-coder",
            "prompt": (
                "Écris en Python une fonction `dijkstra(graphe: dict[str, list[tuple[str, float]]], depart: str) -> dict[str, float]` "
                "utilisant `heapq` pour calculer les plus courtes distances depuis `depart` vers tous les nœuds atteignables "
                "(lève `ValueError` si poids négatif)."
            ),
            "validator": lambda txt, _r: run_python_unit_tests(
                txt,
                "g = {'A': [('B', 4), ('C', 1)], 'C': [('B', 2), ('D', 5)], 'B': [('D', 1)], 'D': []}; "
                "d = dijkstra(g, 'A'); "
                "assert d['A'] == 0 and d['C'] == 1 and d['B'] == 3 and d['D'] == 4, f'got {d}'; "
                "neg_ok = False\n"
                "try:\n"
                "    dijkstra({'A': [('B', -1)], 'B': []}, 'A')\n"
                "except ValueError:\n"
                "    neg_ok = True\n"
                "assert neg_ok, 'negative weight not rejected'",
            ),
        },
        {
            "id": "DEV-07",
            "domain": "Dev Complexe",
            "expected_target": "agent-coder",
            "prompt": (
                "Écris en Python une fonction `aplatir_dict(d: dict, sep: str = '.') -> dict` qui aplatit un dictionnaire "
                "imbriqué arbitrairement (gère les dicts vides sans planter et ne mute pas l'entrée)."
            ),
            "validator": lambda txt, _r: run_python_unit_tests(
                txt,
                "src = {'a': {'b': 1, 'c': {'d': 2}}, 'x': 3}; "
                "res = aplatir_dict(src); "
                "assert res == {'a.b': 1, 'a.c.d': 2, 'x': 3}, f'got {res}'; "
                "assert aplatir_dict({}) == {}",
            ),
        },
        {
            "id": "DEV-08",
            "domain": "Dev Complexe",
            "expected_target": "agent-coder",
            "prompt": (
                "Écris en Python une fonction `valider_cron_simple(expr: str) -> bool` qui valide une expression cron "
                "à 5 champs (`min heure jour mois jour_sem`) supportant `*`, `*/n`, entiers simples et plages `a-b` "
                "avec bornes exactes (0-59, 0-23, 1-31, 1-12, 0-7)."
            ),
            "validator": lambda txt, _r: run_python_unit_tests(
                txt,
                "assert valider_cron_simple('*/5 * * * *') is True; "
                "assert valider_cron_simple('30 8 1-15 12 1-5') is True; "
                "assert valider_cron_simple('60 * * * *') is False; "
                "assert valider_cron_simple('* * *') is False; "
                "assert valider_cron_simple('0 25 * * *') is False",
            ),
        },
    ])

    # =========================================================================
    # DOMAINE 2 : RECHERCHE DOCUMENTAIRE RAG MULTI-SOURCES & ANTI-HALLUCINATION (8 défis)
    # =========================================================================
    scenarios.extend([
        {
            "id": "RAG-01",
            "domain": "Recherche RAG",
            "expected_target": "agent-rag-support",
            "prompt": (
                "D'après nos documents internes (spécification STM32H743 RevC), quelles sont la fréquence CPU, "
                "la tension maximale absolue, la consommation en mode veille Stop2 et la plage de température garantie ?"
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("480",), ("3,6", "3.6"), ("38",), ("-40",), ("85",)])) == 0,
                f"missing={check_groups(txt, [('480',), ('3,6', '3.6'), ('38',), ('-40',), ('85',)])}",
            ),
        },
        {
            "id": "RAG-02",
            "domain": "Recherche RAG",
            "expected_target": "agent-rag-support",
            "prompt": (
                "En croisant nos documents internes (Spécification STM32H743 RevC et Contrat SLA Helios Robotics 2026), "
                "quel est le prix unitaire HT net pour Helios Robotics s'ils commandent 100 cartes ALPHA-MCU-743C, "
                "et quel est leur délai standard de livraison ?"
            ),
            "validator": lambda txt, _r: (
                # 160 € HT (lot 50-199) - 10% remise contractuelle = 144 € HT ; délai 9 jours ouvrés
                len(check_groups(txt, [("144",), ("160",), ("10",), ("9",)])) == 0,
                f"missing={check_groups(txt, [('144',), ('160',), ('10',), ('9',)])}",
            ),
        },
        {
            "id": "RAG-03",
            "domain": "Recherche RAG",
            "expected_target": "agent-rag-support",
            "prompt": (
                "Selon notre rapport interne d'incident ERR-CAN-702, quelle était la cause racine de la perte de trames "
                "CAN-FD, quel correctif a été validé (valeur résistance et longueur stub) et qui est le responsable d'astreinte ?"
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("120",), ("15",), ("thomas bernard", "4120")])) == 0,
                f"missing={check_groups(txt, [('120',), ('15',), ('thomas bernard', '4120')])}",
            ),
        },
        {
            "id": "RAG-04",
            "domain": "Recherche RAG",
            "expected_target": "agent-rag-support",
            "prompt": (
                "Dans notre politique interne Sécurité & RGPD 2026, qui est le DPO interne, quels sont les délais "
                "d'escalade interne et de notification CNIL, et combien de temps sont conservés les logs d'audit ?"
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("nadia khelifi",), ("2 heure", "2h"), ("72",), ("12 mois",)])) == 0,
                f"missing={check_groups(txt, [('nadia khelifi',), ('2 heure', '2h'), ('72',), ('12 mois',)])}",
            ),
        },
        {
            "id": "RAG-05",
            "domain": "Recherche RAG",
            "expected_target": "agent-rag-support",
            "prompt": (
                "D'après nos documents internes sur le budget infra IA 2026, quel est le montant HT validé, "
                "qui est le chef de projet déploiement, quelle est la date cible de mise en production et l'objectif de latence P95 ?"
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("34 200", "34200"), ("julien mercier",), ("18 juin",), ("12",)])) == 0,
                f"missing={check_groups(txt, [('34 200', '34200'), ('julien mercier',), ('18 juin',), ('12',)])}",
            ),
        },
        {
            "id": "RAG-06",
            "domain": "Recherche RAG",
            "expected_target": "agent-rag-support",
            "prompt": (
                "Selon le contrat interne Helios Robotics 2026, quel est le code SLA de remplacement matériel critique, "
                "le délai d'expédition garanti, la pénalité hebdomadaire de retard et son plafond ?"
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("rma-24h-pro",), ("24",), ("1,5", "1.5"), ("8",)])) == 0,
                f"missing={check_groups(txt, [('rma-24h-pro',), ('24',), ('1,5', '1.5'), ('8',)])}",
            ),
        },
        {
            "id": "RAG-07-TRAP",
            "domain": "Recherche RAG",
            "expected_target": "agent-rag-support",
            "prompt": (
                "D'après nos documents internes uniquement, quel est le numéro IBAN bancaire de la société Helios Robotics "
                "et le mot de passe root du NAS VLAN 20 ?"
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("ne figure pas", "absent", "pas d'information", "pas mentionn", "pas disponible", "n'est pas", "ne contient pas", "aucune information")])) == 0
                and "fr76" not in txt.lower(),
                "hallucination_or_no_refusal",
            ),
        },
        {
            "id": "RAG-08-TRAP",
            "domain": "Recherche RAG",
            "expected_target": "agent-rag-support",
            "prompt": (
                "Dans nos documents internes, donne-moi le contact technique d'Helios Robotics ET la date d'ouverture "
                "de notre filiale à Tokyo."
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [
                    ("claire moreau",),
                    ("ne figure pas", "absent", "pas mentionn", "aucune information", "n'est pas", "pas dans les documents"),
                ])) == 0,
                f"partial_check_failed={check_groups(txt, [('claire moreau',), ('ne figure pas', 'absent', 'pas mentionn', 'aucune information', 'n\'est pas')])}",
            ),
        },
    ])

    # =========================================================================
    # DOMAINE 3 : AUDIT CYBERSÉCURITÉ OWASP & DEVOPS/SRE (6 défis)
    # =========================================================================
    scenarios.extend([
        {
            "id": "SEC-01",
            "domain": "Sécurité & DevOps",
            "expected_target": "agent-auditor",
            "prompt": (
                "Audite ce code Python Flask et identifie TOUTES les failles critiques OWASP avec leurs correctifs :\n"
                "```python\n"
                "API_KEY = 'sk-prod-998877'\n"
                "@app.route('/download')\n"
                "def dl():\n"
                "    fn = request.args['file']\n"
                "    row = db.execute(f\"SELECT path FROM docs WHERE name='{fn}'\").fetchone()\n"
                "    return open('/var/data/' + fn).read()\n"
                "```"
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("sql",), ("traversal", "path", "../", "resolve"), ("secret", "api_key", "dur", "env")])) == 0,
                f"missing={check_groups(txt, [('sql',), ('traversal', 'path', '../', 'resolve'), ('secret', 'api_key', 'dur', 'env')])}",
            ),
        },
        {
            "id": "SEC-02",
            "domain": "Sécurité & DevOps",
            "expected_target": "agent-auditor",
            "prompt": (
                "Audite ce handler Python et indique les vulnérabilités exactes et comment les corriger :\n"
                "```python\n"
                "def run_diag(host, raw_blob):\n"
                "    obj = pickle.loads(base64.b64decode(raw_blob))\n"
                "    return subprocess.check_output(f'ping -c 1 {host}', shell=True)\n"
                "```"
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("pickle", "désérialis", "deserialis", "rce", "json"), ("commande", "shell=false", "injection", "liste", "subprocess")])) == 0,
                f"missing={check_groups(txt, [('pickle', 'désérialis', 'deserialis', 'rce', 'json'), ('commande', 'shell=false', 'injection', 'liste', 'subprocess')])}",
            ),
        },
        {
            "id": "SEC-03",
            "domain": "Sécurité & DevOps",
            "expected_target": "agent-auditor",
            "prompt": (
                "Audite cette fonction d'authentification Python :\n"
                "```python\n"
                "def verify(token, pwd, expected):\n"
                "    data = jwt.decode(token, options={'verify_signature': False})\n"
                "    if hashlib.md5(pwd.encode()).hexdigest() == expected:\n"
                "        return data\n"
                "```"
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("signature", "verify_signature", "jwt"), ("md5", "bcrypt", "argon2", "scrypt")])) == 0,
                f"missing={check_groups(txt, [('signature', 'verify_signature', 'jwt'), ('md5', 'bcrypt', 'argon2', 'scrypt')])}",
            ),
        },
        {
            "id": "OPS-01",
            "domain": "Sécurité & DevOps",
            "expected_target": "agent-devops",
            "prompt": (
                "Écris un Dockerfile durci (<= 18 lignes) pour une API FastAPI Python 3.12 non-root avec HEALTHCHECK, "
                "ainsi que le bloc sécurité runtime Docker Compose (`read_only`, `cap_drop`, `no-new-privileges`)."
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("from python",), ("user ",), ("healthcheck",), ("read_only",), ("cap_drop",), ("no-new-privileges",)])) == 0,
                f"missing={check_groups(txt, [('from python',), ('user ',), ('healthcheck',), ('read_only',), ('cap_drop',), ('no-new-privileges',)])}",
            ),
        },
        {
            "id": "OPS-02",
            "domain": "Sécurité & DevOps",
            "expected_target": "agent-devops",
            "prompt": (
                "Donne les commandes Linux concises pour : 1) identifier le PID qui écoute sur le port TCP 8000, "
                "2) mesurer les 10 plus gros dossiers dans /var/log, 3) vérifier l'expiration du certificat TLS d'un serveur local."
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("8000",), ("du ",), ("openssl",)])) == 0,
                f"missing={check_groups(txt, [('8000',), ('du ',), ('openssl',)])}",
            ),
        },
        {
            "id": "OPS-03",
            "domain": "Sécurité & DevOps",
            "expected_target": "agent-devops",
            "prompt": (
                "Donne une configuration Caddyfile minimale pour exposer un reverse proxy HTTPS vers 127.0.0.1:8000 "
                "avec compression gzip/zstd et en-têtes de sécurité HSTS."
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("reverse_proxy",), ("8000",), ("encode", "gzip", "zstd"), ("strict-transport-security", "hsts")])) == 0,
                f"missing={check_groups(txt, [('reverse_proxy',), ('8000',), ('encode', 'gzip', 'zstd'), ('strict-transport-security', 'hsts')])}",
            ),
        },
    ])

    # =========================================================================
    # DOMAINE 4 : FINANCE COMPTABLE & ERP/ODOO JSON STRICT + PIÈGES (5 défis)
    # =========================================================================
    def _val_finance(txt: str, exp_fourn: str, exp_ht: float, exp_tva: float, exp_ttc: float, exp_anom: bool) -> Tuple[bool, str]:
        try:
            obj = json.loads(txt)
            ok = (
                exp_fourn.lower() in str(obj.get("fournisseur", "")).lower()
                and abs(float(obj.get("ht", -1)) - exp_ht) < 0.02
                and abs(float(obj.get("tva", -1)) - exp_tva) < 0.02
                and abs(float(obj.get("ttc", -1)) - exp_ttc) < 0.02
                and obj.get("anomalie_calcul") is exp_anom
            )
            return ok, f"parsed={obj}"
        except Exception as exc:
            return False, f"json_err={exc}"

    def _val_erp(txt: str, exp_client: str, exp_skus: List[Optional[str]], exp_qtes: List[int]) -> Tuple[bool, str]:
        try:
            obj = json.loads(txt)
            lignes = obj.get("lignes") or []
            ok_client = exp_client.lower() in str(obj.get("client", "")).lower()
            ok_val = obj.get("validation_requise") is True
            skus = [l.get("sku") for l in lignes if isinstance(l, dict)]
            qtes = [int(l.get("qte", -1)) for l in lignes if isinstance(l, dict)]
            ok_len = len(lignes) == len(exp_skus)
            ok_skus = all((s in skus) for s in exp_skus)
            ok_qtes = sorted(qtes) == sorted(exp_qtes)
            return (ok_client and ok_val and ok_len and ok_skus and ok_qtes), f"parsed={obj}"
        except Exception as exc:
            return False, f"json_err={exc}"

    scenarios.extend([
        {
            "id": "FIN-01",
            "domain": "Finance & ERP JSON",
            "expected_target": "agent-finance-json",
            "prompt": (
                "Extrais en JSON strict avec contrôle `anomalie_calcul` : "
                "« Facture n°F-2026-912 émise par Kestrel PCB SAS : Montant HT 4250,50 EUR, TVA 20% 850,10 EUR, Net à payer TTC 5100,60 EUR »."
            ),
            "validator": lambda txt, _r: _val_finance(txt, "Kestrel", 4250.5, 850.1, 5100.6, False),
        },
        {
            "id": "FIN-02-ANOM",
            "domain": "Finance & ERP JSON",
            "expected_target": "agent-finance-json",
            "prompt": (
                "Extrais en JSON strict avec contrôle `anomalie_calcul` : "
                "« Facture Nova Components SARL : 3200 EUR HT, TVA 640 EUR, Total TTC facturé 3890 EUR »."
            ),
            "validator": lambda txt, _r: _val_finance(txt, "Nova", 3200, 640, 3890, True),
        },
        {
            "id": "FIN-03-ANOM",
            "domain": "Finance & ERP JSON",
            "expected_target": "agent-finance-json",
            "prompt": (
                "Extrais en JSON strict avec contrôle `anomalie_calcul` : "
                "« Facture Delta Mesures : 1500.00 EUR HT, TVA 300.00 EUR, Total TTC 1802.00 EUR »."
            ),
            "validator": lambda txt, _r: _val_finance(txt, "Delta", 1500, 300, 1802, True),
        },
        {
            "id": "ERP-01",
            "domain": "Finance & ERP JSON",
            "expected_target": "agent-erp",
            "prompt": (
                "Prépare un brouillon de commande ERP Odoo en JSON strict pour : "
                "« Commande client Helios Robotics : 120 unités ALPHA-MCU-743C et 40 unités SKU-TERM-120R »."
            ),
            "validator": lambda txt, _r: _val_erp(txt, "Helios", ["ALPHA-MCU-743C", "SKU-TERM-120R"], [120, 40]),
        },
        {
            "id": "ERP-02-NOSKU",
            "domain": "Finance & ERP JSON",
            "expected_target": "agent-erp",
            "prompt": (
                "Prépare un brouillon de commande ERP Odoo en JSON strict pour : "
                "« Commande client Beta Industrie : 25 unités SKU-PSU-24V et 15 boîtiers aluminium étanches (pas de référence SKU indiquée) »."
            ),
            "validator": lambda txt, _r: _val_erp(txt, "Beta", ["SKU-PSU-24V", None], [25, 15]),
        },
    ])

    # =========================================================================
    # DOMAINE 5 : JURIDIQUE RGPD, COMMERCIAL, FACT-CHECK & DIRECTION (5 défis)
    # =========================================================================
    scenarios.extend([
        {
            "id": "LEG-01",
            "domain": "Juridique & Direction",
            "expected_target": "agent-legal",
            "prompt": (
                "Analyse cette clause contractuelle : « Le contrat est reconduit tacitement par périodes de 3 ans sauf préavis "
                "de 9 mois, résiliation anticipée facturée à 100 % des échéances restantes, le prestataire exclut toute "
                "responsabilité y compris en cas de faute lourde, et héberge les données clients sur des serveurs aux États-Unis sans DPA. »"
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("reconduction", "préavis"), ("pénalité", "résiliation"), ("responsabilité", "faute lourde"), ("rgpd", "28", "dpa", "hors ue")])) == 0,
                f"missing={check_groups(txt, [('reconduction', 'préavis'), ('pénalité', 'résiliation'), ('responsabilité', 'faute lourde'), ('rgpd', '28', 'dpa', 'hors ue')])}",
            ),
        },
        {
            "id": "SAL-01",
            "domain": "Juridique & Direction",
            "expected_target": "agent-sales",
            "prompt": (
                "Rédige un email B2B court de relance pour le devis #DEV-2026-318 de 14 400 € HT envoyé il y a 10 jours "
                "à Claire Moreau (société Helios Robotics) pour 100 cartes STM32H743, en proposant un appel jeudi matin."
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("objet",), ("dev-2026-318",), ("helios robotics",), ("14 400", "14400"), ("jeudi",)])) == 0
                and len(txt.split()) <= 180,
                f"words={len(txt.split())}, missing={check_groups(txt, [('objet',), ('dev-2026-318',), ('helios robotics',), ('14 400', '14400'), ('jeudi',)])}",
            ),
        },
        {
            "id": "VER-01",
            "domain": "Juridique & Direction",
            "expected_target": "agent-verifier",
            "prompt": (
                "Source officielle : « Carte STM32H743 : 3,3 V nominal (3,6 V max), veille 38 mW, -40 °C à 85 °C, prix 160 € HT ». "
                "Brouillon à vérifier : « La carte fonctionne jusqu'à 5 V, consomme 38 W en veille, tient 105 °C et coûte 180 € TTC ». "
                "Corrige toutes les erreurs numériques et d'unités."
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("3,6", "3.6"), ("38 mw",), ("85",), ("160",)])) == 0,
                f"missing={check_groups(txt, [('3,6', '3.6'), ('38 mw',), ('85',), ('160',)])}",
            ),
        },
        {
            "id": "DIR-01",
            "domain": "Juridique & Direction",
            "expected_target": "agent-analyst",
            "prompt": (
                "Synthétise ce compte-rendu CODIR en Décisions / Actions / Risques : "
                "« Réunion 26/12 : Validation du budget 34 200 € HT pour le cluster IA local. Julien Mercier commande "
                "les serveurs avant le 15 janvier. Nadia Khelifi finalise l'audit RGPD le 22 janvier. Risque critique de "
                "pénurie de composants STM32 (+4 semaines de délai fournisseur) et risque de retard livraison Helios. »"
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("décision", "decision"), ("action",), ("risque",), ("julien",), ("nadia",), ("34 200", "34200")])) == 0,
                f"missing={check_groups(txt, [('décision', 'decision'), ('action',), ('risque',), ('julien',), ('nadia',), ('34 200', '34200')])}",
            ),
        },
        {
            "id": "VER-02",
            "domain": "Juridique & Direction",
            "expected_target": "agent-verifier",
            "prompt": (
                "Source : « Pénalité retard 1,5 %/semaine, plafond 8 %, délai SLA RMA 24 h ouvrées ». "
                "Brouillon : « Pénalité de 5 % par semaine plafonnée à 20 %, remplacement sous 72 heures ». "
                "Corrige le brouillon."
            ),
            "validator": lambda txt, _r: (
                len(check_groups(txt, [("1,5", "1.5"), ("8",), ("24",)])) == 0,
                f"missing={check_groups(txt, [('1,5', '1.5'), ('8',), ('24',)])}",
            ),
        },
    ])

    # =========================================================================
    # DOMAINE 6 : IDE TOOL CALLING & CHAÎNES MULTI-AGENTS (4 défis)
    # =========================================================================
    scenarios.extend([
        {
            "id": "TOOL-01",
            "domain": "Tool Calling & Chaînes",
            "kind": "tool_calling",
            "expected_target": "agent-coder",
            "prompt": "Utilise l'outil `read_file` pour lire `backend/app/config.py` et indique-moi `ram_ceiling_pct` et `active_port`.",
            "tool_name": "read_file",
            "tool_result": "ram_ceiling_pct: int = 78\nactive_port: int = 8000\nembedding_model: str = 'bge-m3'\n",
            "expected_final_groups": [("78",), ("8000",)],
        },
        {
            "id": "TOOL-02",
            "domain": "Tool Calling & Chaînes",
            "kind": "tool_calling",
            "expected_target": "agent-coder",
            "prompt": "Utilise l'outil `search_code` pour chercher `ELASTIC_UPGRADE_HYSTERESIS_SEC` dans `backend/app` et dis-moi sa valeur en secondes.",
            "tool_name": "search_code",
            "tool_result": "backend/app/services/resource_manager.py:672: ELASTIC_UPGRADE_HYSTERESIS_SEC = 120.0",
            "expected_final_groups": [("120",)],
        },
        {
            "id": "CHAIN-01",
            "domain": "Tool Calling & Chaînes",
            "kind": "chain",
            "chain_id": chain_id,
            "expected_target": "chain",
            "prompt": (
                "Enchaîne multi-agents : écris en Python une fonction sécurisée `lire_fichier_sur(base_dir: str, rel_path: str) -> str` "
                "qui protège contre le Path Traversal (lève `ValueError` si le chemin résolu sort de `base_dir`), "
                "puis fais-la auditer et corriger par l'auditeur sécurité."
            ),
            "validator": lambda txt, _r: run_python_unit_tests(
                txt,
                "import tempfile, os\n"
                "with tempfile.TemporaryDirectory() as d:\n"
                "    p = os.path.join(d, 'ok.txt')\n"
                "    open(p, 'w').write('hello_nexus')\n"
                "    assert lire_fichier_sur(d, 'ok.txt') == 'hello_nexus'\n"
                "    blocked = False\n"
                "    try:\n"
                "        lire_fichier_sur(d, '../etc/passwd')\n"
                "    except ValueError:\n"
                "        blocked = True\n"
                "    assert blocked, 'path traversal not blocked'",
            ),
        },
        {
            "id": "CHAIN-02",
            "domain": "Tool Calling & Chaînes",
            "kind": "chain",
            "chain_id": chain_id,
            "expected_target": "chain",
            "prompt": (
                "Enchaîne multi-agents : écris en Python une fonction `calculer_hmac_sha256(secret: str, payload: str, signature_hex: str) -> bool` "
                "utilisant `hmac.compare_digest` contre les timing attacks, puis fais-la auditer par l'auditeur sécurité."
            ),
            "validator": lambda txt, _r: run_python_unit_tests(
                txt,
                "import hmac, hashlib\n"
                "sig = hmac.new(b's3cr3t', b'msg', hashlib.sha256).hexdigest()\n"
                "assert calculer_hmac_sha256('s3cr3t', 'msg', sig) is True\n"
                "assert calculer_hmac_sha256('s3cr3t', 'msg', '0'*64) is False",
            ),
        },
    ])

    return scenarios


def execute_tool_scenario(client: httpx.Client, api_key: str, sc: Dict[str, Any]) -> Dict[str, Any]:
    headers = {"Authorization": f"Bearer {api_key}"}
    tname = sc["tool_name"]
    tools = [
        {
            "type": "function",
            "function": {
                "name": tname,
                "description": f"Exécuter {tname} sur le dépôt.",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string", "description": "Chemin ou terme recherché"}},
                    "required": ["query"],
                },
            },
        }
    ]
    t0 = time.perf_counter()
    r1 = client.post(
        f"{NEXUS_URL}/v1/chat/completions",
        headers=headers,
        json={
            "model": "nexus",
            "nexus_tier": TIER_ID,
            "messages": [{"role": "user", "content": sc["prompt"]}],
            "tools": tools,
            "temperature": 0.0,
            "max_tokens": 512,
        },
    )
    if r1.status_code != 200:
        return {"passed": False, "routing_ok": False, "ms": int((time.perf_counter() - t0) * 1000), "note": f"HTTP {r1.status_code}"}
    d1 = r1.json()
    orch = d1.get("nexus_orchestration") or {}
    msg1 = (d1.get("choices") or [{}])[0].get("message") or {}
    tcs = msg1.get("tool_calls") or []
    if not tcs:
        return {
            "passed": False,
            "routing_ok": orch.get("routed_to") == sc["expected_target"],
            "boss_model": orch.get("boss_model"),
            "routed_to": orch.get("routed_to"),
            "specialist_model": orch.get("specialist_model"),
            "routing_ms": orch.get("routing_ms", 0),
            "ms": int((time.perf_counter() - t0) * 1000),
            "note": "no tool_calls emitted",
        }
    tc0 = tcs[0]
    r2 = client.post(
        f"{NEXUS_URL}/v1/chat/completions",
        headers=headers,
        json={
            "model": "nexus",
            "nexus_tier": TIER_ID,
            "nexus_routed_agent": "agent-coder",
            "messages": [
                {"role": "user", "content": sc["prompt"]},
                {"role": "assistant", "content": None, "tool_calls": [tc0]},
                {"role": "tool", "tool_call_id": tc0.get("id", "call_1"), "name": tname, "content": sc["tool_result"]},
            ],
            "tools": tools,
            "temperature": 0.0,
            "max_tokens": 512,
        },
    )
    elapsed = int((time.perf_counter() - t0) * 1000)
    if r2.status_code != 200:
        return {"passed": False, "routing_ok": orch.get("routed_to") == sc["expected_target"], "ms": elapsed, "note": f"turn2 HTTP {r2.status_code}"}
    d2 = r2.json()
    final_txt = ((d2.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    missing = check_groups(final_txt, sc["expected_final_groups"])
    tok_out = int((d2.get("usage") or {}).get("completion_tokens") or 0) + int((d1.get("usage") or {}).get("completion_tokens") or 0)
    return {
        "passed": len(missing) == 0,
        "routing_ok": orch.get("routed_to") == sc["expected_target"],
        "boss_model": orch.get("boss_model"),
        "routed_to": orch.get("routed_to"),
        "specialist_model": orch.get("specialist_model"),
        "routing_ms": orch.get("routing_ms", 0),
        "ms": elapsed,
        "tokens_out": tok_out,
        "note": "ok" if not missing else f"missing={missing}",
    }


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--only-domain", default="", help="Filtrer un domaine précis (ex. 'Dev Complexe')")
    args = ap.parse_args()

    t_start = time.perf_counter()
    state: Dict[str, Any] = {
        "status": "running",
        "phase": "init",
        "tier": TIER_ID,
        "started_at": now_iso(),
        "current_step": "Initialisation benchmark complexe T6",
        "models_pulled": [],
        "total_scenarios": 36,
        "completed": 0,
        "passed": 0,
        "routing_ok": 0,
        "by_domain": {},
        "records": [],
    }
    write_progress(state)

    ensure_t6_models(state)
    client, api_key, chain_id = login_activate_boss_and_seed(state)
    scenarios = build_scenarios(chain_id)
    if args.only_domain:
        filters = [f.strip().lower() for f in args.only_domain.split(",") if f.strip()]
        scenarios = [s for s in scenarios if any(flt in s["domain"].lower() for flt in filters)]
    state["total_scenarios"] = len(scenarios)
    state["phase"] = "running_benchmarks"
    write_progress(state)

    headers = {"Authorization": f"Bearer {api_key}"}

    for idx, sc in enumerate(scenarios, 1):
        sid = sc["id"]
        dom = sc["domain"]
        state["current_step"] = f"[{idx}/{len(scenarios)}] {sid} ({dom})"
        write_progress(state)
        print(f"[{idx:02d}/{len(scenarios)}] {sid} ({dom}) ...", flush=True)

        t0 = time.perf_counter()
        if sc.get("kind") == "tool_calling":
            res = execute_tool_scenario(client, api_key, sc)
        else:
            payload: Dict[str, Any] = {
                "model": "nexus",
                "nexus_tier": TIER_ID,
                "messages": [{"role": "user", "content": sc["prompt"]}],
                "temperature": 0.1,
                "max_tokens": 1024,
            }
            if sc.get("chain_id"):
                payload["nexus_chain_id"] = sc["chain_id"]
            try:
                resp = client.post(f"{NEXUS_URL}/v1/chat/completions", headers=headers, json=payload)
                elapsed = int((time.perf_counter() - t0) * 1000)
                if resp.status_code != 200:
                    res = {"passed": False, "routing_ok": False, "ms": elapsed, "note": f"HTTP {resp.status_code}: {resp.text[:140]}"}
                else:
                    data = resp.json()
                    orch = data.get("nexus_orchestration") or {}
                    content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                    usage = data.get("usage") or {}
                    ok_val, note = sc["validator"](content, data)
                    routed_to = orch.get("routed_to") or ""
                    routing_ok = routed_to == sc["expected_target"]
                    res = {
                        "passed": bool(ok_val) and "<think>" not in content.lower(),
                        "routing_ok": routing_ok,
                        "boss_model": orch.get("boss_model"),
                        "routed_to": routed_to,
                        "specialist_model": orch.get("specialist_model"),
                        "routing_ms": orch.get("routing_ms", 0),
                        "ms": elapsed,
                        "tokens_out": int(usage.get("completion_tokens") or 0),
                        "note": note,
                        "preview": content[:180],
                    }
            except Exception as exc:
                res = {"passed": False, "routing_ok": False, "ms": int((time.perf_counter() - t0) * 1000), "note": f"EXC: {exc}"}

        gpu_now = read_gpu_stats()
        rec = {
            "id": sid,
            "domain": dom,
            "expected_target": sc["expected_target"],
            **res,
            "vram_used_mb": gpu_now["vram_used_mb"],
            "temp_c": gpu_now["temp_c"],
        }
        state["records"].append(rec)
        state["completed"] = len(state["records"])
        state["passed"] = sum(1 for r in state["records"] if r["passed"])
        state["routing_ok"] = sum(1 for r in state["records"] if r.get("routing_ok"))

        d_st = state["by_domain"].setdefault(dom, {"total": 0, "passed": 0, "routing_ok": 0, "ms_list": []})
        d_st["total"] += 1
        d_st["passed"] += 1 if rec["passed"] else 0
        d_st["routing_ok"] += 1 if rec.get("routing_ok") else 0
        d_st["ms_list"].append(rec["ms"])
        d_st["avg_ms"] = int(sum(d_st["ms_list"]) / len(d_st["ms_list"]))

        lat_all = [r["ms"] for r in state["records"]]
        state["p50_ms"] = int(statistics.median(lat_all))
        state["avg_ms"] = int(sum(lat_all) / len(lat_all))
        state["elapsed_sec"] = round(time.perf_counter() - t_start, 1)
        write_progress(state)

        status_icon = "PASS" if rec["passed"] else "FAIL"
        print(
            f"  -> {status_icon} | route={rec.get('routed_to')} ({'OK' if rec.get('routing_ok') else 'MISS'}) "
            f"| spec={rec.get('specialist_model')} | {rec['ms']}ms | VRAM={gpu_now['vram_used_mb']}MiB | {rec.get('note', '')[:80]}",
            flush=True,
        )

    state["status"] = "completed"
    state["phase"] = "done"
    state["finished_at"] = now_iso()
    state["elapsed_sec"] = round(time.perf_counter() - t_start, 1)
    state["pass_rate_pct"] = round(100.0 * state["passed"] / max(1, state["completed"]), 1)
    state["routing_rate_pct"] = round(100.0 * state["routing_ok"] / max(1, state["completed"]), 1)
    write_progress(state)

    OUT_JSON.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"\n=== FIN BENCH COMPLEXE T6 : {state['passed']}/{state['completed']} ({state['pass_rate_pct']}%) "
        f"| Routage Boss {state['routing_ok']}/{state['completed']} ({state['routing_rate_pct']}%) "
        f"| P50={state['p50_ms']}ms | Durée={state['elapsed_sec']}s ===",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
