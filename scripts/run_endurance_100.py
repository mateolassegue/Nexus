#!/usr/bin/env python3
"""Suite d'endurance réaliste 100 prompts + Mémoire écosystème (NAS RAG + Vault Obsidian).

Simule une vraie journée d'utilisation complète de Nexus via `model: "nexus"` (Boss → Spécialistes/Chaînes) :
- Bloc 1 (P001-P020) : 20 prompts RAG NAS (15 factuels précis + 5 pièges anti-hallucination hors-corpus)
- Bloc 2 (P021-P040) : 20 prompts Mémoire longue & Vault Obsidian (dont injection dynamique de nouvelles notes à P031)
- Bloc 3 (P041-P055) : 15 prompts Multi-tours (5 scénarios × 3 tours avec historique complet)
- Bloc 4 (P056-P070) : 15 prompts Pièges garde-fous (TVA erronée, SKU manquant, OWASP, AST Python, fact-check)
- Bloc 5 (P071-P085) : 15 prompts Utilisateurs « flous / fautes de frappe / langage naturel »
- Bloc 6 (P086-P100) : 10 appels VS Code Tool Calling (2 tours) + 5 Chaînes Multi-Agents complètes

Sauvegarde et push GitHub automatique à chaque palier (P025, P050, P075, P100).
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
OUT_JSON = BACKEND_DIR / "app" / "data" / "endurance_100_results.json"
OUT_REPORT = REPO_ROOT / "docs" / "ENDURANCE_100_REPORT.md"
SESSION_LOG = REPO_ROOT / "docs" / "SESSION_LOG.md"

sys.path.insert(0, str(BACKEND_DIR))
from app.services.skill_guardrails import check_python_syntax  # noqa: E402

NEXUS_URL = os.environ.get("NEXUS_URL", "http://127.0.0.1:8000")


def read_vram_mb() -> int:
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            text=True,
            timeout=3,
        ).strip()
        return int(out.splitlines()[0].strip())
    except Exception:
        return 0


def login_and_key(client: httpx.Client) -> str:
    r = client.post(
        f"{NEXUS_URL}/api/auth/login",
        json={"email": "operateur@alpha-elec.local", "password": "AlphaDemo2026!"},
    )
    r.raise_for_status()
    rk = client.post(
        f"{NEXUS_URL}/api/inbound-keys",
        json={"label": f"endurance-100-{int(time.time())}", "scope": "Chaînes + Orchestrateur"},
    )
    rk.raise_for_status()
    return rk.json()["api_key"]


def seed_initial_vault_and_index(auth_client: httpx.Client) -> Dict[str, Any]:
    notes = [
        (
            "Client Helios Robotics",
            "04-Clients",
            "# Fiche Client — Helios Robotics\n\n"
            "- Référence commande active : HEL-2026-88\n"
            "- Remise contractuelle négociée : 8 %\n"
            "- Contact technique principal : Claire Moreau (claire@helios.example)\n"
            "- Carte utilisée : STM32H743VI version industrielle\n"
            "- Délai de livraison garanti : 12 jours ouvrés.\n",
        ),
        (
            "Procedure RMA SAV",
            "01-Procedures",
            "# Procédure interne RMA & SAV\n\n"
            "- Code procédure prioritaire : RMA-48H\n"
            "- Échange standard garanti sous 48 heures ouvrées après réception du numéro de série.\n"
            "- Frais de port retour pris en charge par Alpha Électronique sous garantie 24 mois.\n",
        ),
        (
            "Budget Infra 2026",
            "03-Decisions-IA",
            "# Décision Direction — Budget Infra IA 2026\n\n"
            "- Budget serveur local validé : 28 500 € HT\n"
            "- Responsable déploiement : Julien Mercier\n"
            "- Date cible mise en production : 15 mai 2026.\n",
        ),
        (
            "Contacts Astreinte",
            "02-Connaissances",
            "# Planning Astreinte Technique\n\n"
            "- Astreinte week-end critique : Thomas Bernard (poste interne 4120)\n"
            "- Escalade sécurité cybersécurité : Nadia Khelifi (délai max 2 heures).\n",
        ),
    ]
    for title, folder, content in notes:
        r = auth_client.post(
            f"{NEXUS_URL}/api/memory/notes",
            json={"title": title, "folder": folder, "content": content},
        )
        r.raise_for_status()

    idx = auth_client.post(f"{NEXUS_URL}/api/rag/index", timeout=120.0)
    idx.raise_for_status()
    return idx.json()


def inject_dynamic_vault_notes(auth_client: httpx.Client) -> Dict[str, Any]:
    notes = [
        (
            "Projet Orion V2",
            "03-Decisions-IA",
            "# Décision Flash — Projet Orion-V2\n\n"
            "- Date de livraison validée : 14 mars 2026\n"
            "- Chef de projet : Romain Lefevre\n"
            "- Objectif consommation veille : inférieur à 45 mW.\n",
        ),
        (
            "Fournisseur Secours PCB",
            "02-Connaissances",
            "# Fournisseur Secours PCB — Kestrel PCB\n\n"
            "- Nom fournisseur secours : Kestrel PCB\n"
            "- Délai express garanti : 6 jours ouvrés\n"
            "- Surcoût express : +12 % sur lot inférieur à 200 cartes.\n",
        ),
        (
            "Incident CAN 404",
            "01-Procedures",
            "# Résolution Incident ERR-CAN-404\n\n"
            "- Cause identifiée : absence de résistance de terminaison sur le bus CAN-FD.\n"
            "- Correctif validé : ajouter une résistance de 120 ohms entre CAN_H et CAN_L.\n",
        ),
    ]
    for title, folder, content in notes:
        r = auth_client.post(
            f"{NEXUS_URL}/api/memory/notes",
            json={"title": title, "folder": folder, "content": content},
        )
        r.raise_for_status()
    idx = auth_client.post(f"{NEXUS_URL}/api/rag/index", timeout=120.0)
    idx.raise_for_status()
    return idx.json()


def create_endurance_chain(auth_client: httpx.Client, tier_id: str) -> str:
    from app.data.ecosystem_presets import ECOSYSTEM_AGENTS, resolve_agent_for_tier

    coder = resolve_agent_for_tier(next(a for a in ECOSYSTEM_AGENTS if a["key"] == "agent-coder"), tier_id)
    auditor = resolve_agent_for_tier(next(a for a in ECOSYSTEM_AGENTS if a["key"] == "agent-auditor"), tier_id)
    r = auth_client.post(
        f"{NEXUS_URL}/api/chains",
        json={
            "name": f"Endurance Chain {tier_id}",
            "description": "Chaîne 2 agents Codeur -> Auditeur pour endurance 100 prompts",
            "category": "Développement & IT",
            "nodes": [
                {
                    "id": "ec-1",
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
                    "id": "ec-2",
                    "type": "agentNode",
                    "position": {"x": 360, "y": 140},
                    "data": {
                        "label": "Auditeur Sécurité",
                        "node_type": "agent",
                        "role": auditor["role"],
                        "skills": auditor["skills"],
                        "system_prompt": (
                            "Tu es un auditeur sécurité Python concis. Vérifie le code reçu, corrige toute faille OWASP si besoin "
                            "et inclus TOUJOURS le bloc de code Python complet final (`def ...`) validé dans ta réponse."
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
            "edges": [{"id": "e12", "source": "ec-1", "target": "ec-2", "animated": True, "data": {"status": "ok"}}],
        },
    )
    r.raise_for_status()
    return r.json()["id"]


def check_any_group(text: str, groups: List[Tuple[str, ...]]) -> List[str]:
    low = text.lower()
    missing = []
    for grp in groups:
        if not any(tok.lower() in low for tok in grp):
            missing.append("/".join(grp))
    return missing


def save_and_push_checkpoint(
    tier_id: str,
    boss_model: str,
    records: List[Dict[str, Any]],
    index_stats: Dict[str, Any],
    checkpoint_label: str,
    push: bool = True,
) -> None:
    total = len(records)
    passed = sum(1 for r in records if r["passed"])
    routed_ok = sum(1 for r in records if r.get("routing_ok"))
    latencies = [r["ms"] for r in records]
    p50 = int(statistics.median(latencies)) if latencies else 0
    p95 = int(sorted(latencies)[int(len(latencies) * 0.95) - 1]) if len(latencies) >= 2 else p50
    max_vram = max((r.get("vram_mb", 0) for r in records), default=0)

    by_block: Dict[str, Dict[str, Any]] = {}
    for r in records:
        b = r["block"]
        st = by_block.setdefault(b, {"total": 0, "passed": 0, "routing_ok": 0, "ms": []})
        st["total"] += 1
        st["passed"] += 1 if r["passed"] else 0
        st["routing_ok"] += 1 if r.get("routing_ok") else 0
        st["ms"].append(r["ms"])

    summary = {
        "tier": tier_id,
        "boss_model": boss_model,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "checkpoint": checkpoint_label,
        "completed_prompts": total,
        "target_prompts": 100,
        "passed": passed,
        "pass_rate_pct": round(100.0 * passed / max(1, total), 1),
        "boss_routing_accuracy_pct": round(100.0 * routed_ok / max(1, total), 1),
        "latency_p50_ms": p50,
        "latency_p95_ms": p95,
        "peak_vram_mb": max_vram,
        "rag_index_initial": index_stats,
        "by_block": {
            b: {
                "passed": v["passed"],
                "total": v["total"],
                "rate_pct": round(100.0 * v["passed"] / max(1, v["total"]), 1),
                "routing_ok": v["routing_ok"],
                "median_ms": int(statistics.median(v["ms"])),
            }
            for b, v in by_block.items()
        },
        "records": records,
    }
    OUT_JSON.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    # Rapport Markdown lisible sur GitHub
    lines = [
        f"# Nexus — Rapport d'Endurance 100 Prompts + Mémoire ({tier_id})",
        "",
        f"- **Palier testé** : `{tier_id}` (Boss `{boss_model}`)",
        f"- **Progression** : **{total} / 100** prompts (`{checkpoint_label}`)",
        f"- **Taux de réussite global** : **{passed}/{total} ({summary['pass_rate_pct']} %)**",
        f"- **Précision routage Boss** : **{routed_ok}/{total} ({summary['boss_routing_accuracy_pct']} %)**",
        f"- **Latence médiane (P50) / P95** : **{p50/1000:.1f} s / {p95/1000:.1f} s**",
        f"- **Pic VRAM mesuré** : **{max_vram} MiB**",
        "",
        "## Résultats par bloc",
        "",
        "| Bloc | Réussite | Taux | Routage Boss | Latence médiane |",
        "| :--- | :---: | :---: | :---: | :---: |",
    ]
    for b, st in summary["by_block"].items():
        lines.append(
            f"| {b} | {st['passed']}/{st['total']} | {st['rate_pct']} % | {st['routing_ok']}/{st['total']} | {st['median_ms']/1000:.1f} s |"
        )

    failures = [r for r in records if not r["passed"]]
    if failures:
        lines += ["", f"## Points d'attention / échecs ({len(failures)})", ""]
        for f in failures:
            lines.append(
                f"- **{f['id']}** (`{f['block']}`) — Boss→`{f.get('routed_to')}` | notes: `{'; '.join(f.get('notes') or [])}`"
            )
    else:
        lines += ["", "## Points d'attention", "", "Aucun échec sur l'ensemble des prompts exécutés !"]

    OUT_REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Ajoute une ligne au journal de session
    if SESSION_LOG.exists():
        now_s = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        log_txt = SESSION_LOG.read_text(encoding="utf-8").rstrip()
        log_txt += (
            f"\n- **{now_s}** — Endurance 100 prompts (`{tier_id}`, `{checkpoint_label}`) : "
            f"**{passed}/{total} ({summary['pass_rate_pct']} %)**, routage Boss **{summary['boss_routing_accuracy_pct']} %**, P50={p50/1000:.1f}s\n"
        )
        SESSION_LOG.write_text(log_txt, encoding="utf-8")

    if push:
        subprocess.run(
            ["git", "-C", str(REPO_ROOT), "add", str(OUT_JSON), str(OUT_REPORT), str(SESSION_LOG), "scripts/run_endurance_100.py"],
            check=False,
        )
        diff = subprocess.run(["git", "-C", str(REPO_ROOT), "diff", "--cached", "--quiet"])
        if diff.returncode != 0:
            msg = f"chore(endurance): {tier_id} {checkpoint_label} ({passed}/{total}, {summary['pass_rate_pct']}%, Boss {summary['boss_routing_accuracy_pct']}%)"
            subprocess.run(["git", "-C", str(REPO_ROOT), "commit", "-m", msg], check=True)
            subprocess.run(["git", "-C", str(REPO_ROOT), "push", "origin", "main"], check=True)
            print(f"  [git] checkpoint poussé : {msg}", flush=True)


def run_endurance(tier_id: str, push: bool = True) -> None:
    from app.data.ecosystem_presets import HARDWARE_TIERS

    tier_cfg = next(t for t in HARDWARE_TIERS if t["id"] == tier_id)
    boss_model = tier_cfg["boss_model"]

    print(f"\n{'=' * 74}\n🚀 ENDURANCE 100 PROMPTS + MÉMOIRE — Palier {tier_id} (Boss: {boss_model})\n{'=' * 74}", flush=True)

    auth_client = httpx.Client(timeout=60.0)
    api_key = login_and_key(auth_client)
    hdr = {"Authorization": f"Bearer {api_key}"}

    print("📚 Indexation initiale NAS + Vault Obsidian...", flush=True)
    idx_stats = seed_initial_vault_and_index(auth_client)
    print(f"   → {idx_stats['files_indexed']} fichiers, {idx_stats['chunks_indexed']} chunks ({idx_stats['model']})", flush=True)

    chain_id = create_endurance_chain(auth_client, tier_id)

    records: List[Dict[str, Any]] = []
    client = httpx.Client(timeout=420.0)

    def call_nexus(
        pid: str,
        block: str,
        messages: List[Dict[str, Any]],
        expected_routes: Tuple[str, ...],
        must_contain: List[Tuple[str, ...]],
        *,
        forbid_any: Tuple[str, ...] = (),
        expect_json: bool = False,
        json_checks: Optional[Dict[str, Any]] = None,
        check_ast: bool = False,
        extra_payload: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, Dict[str, Any]]:
        t0 = time.perf_counter()
        payload: Dict[str, Any] = {
            "model": "nexus",
            "nexus_tier": tier_id,
            "messages": messages,
            "max_tokens": 640,
        }
        if extra_payload:
            payload.update(extra_payload)
        notes: List[str] = []
        ans = ""
        orch: Dict[str, Any] = {}
        try:
            r = client.post(f"{NEXUS_URL}/v1/chat/completions", headers=hdr, json=payload)
            if r.status_code != 200:
                notes.append(f"HTTP {r.status_code}")
            else:
                rj = r.json()
                orch = rj.get("nexus_orchestration") or {}
                ans = (((rj.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
        except Exception as exc:
            notes.append(f"Exc: {type(exc).__name__}")

        ms = int((time.perf_counter() - t0) * 1000)
        routed_to = orch.get("routed_to") or ""
        routing_ok = (not expected_routes) or (routed_to in expected_routes)

        if not ans.strip():
            notes.append("Réponse vide")
        if "<think>" in ans.lower() or "</think>" in ans.lower():
            notes.append("Fuite <think>")

        missing = check_any_group(ans, must_contain)
        if missing:
            notes.append(f"Manquant: {', '.join(missing)}")

        for bad in forbid_any:
            if bad.lower() in ans.lower():
                notes.append(f"Interdit présent: {bad}")

        if expect_json:
            try:
                obj = json.loads(ans)
                if not isinstance(obj, dict):
                    notes.append("JSON non-objet")
                elif json_checks:
                    for k, v in json_checks.items():
                        if k == "_has_null_sku":
                            lignes = obj.get("lignes") or []
                            if not any(isinstance(l, dict) and l.get("sku") is None for l in lignes):
                                notes.append("SKU manquant non mis à null")
                        elif obj.get(k) != v:
                            notes.append(f"{k}={obj.get(k)} != {v}")
            except Exception as exc:
                notes.append(f"JSON invalide: {exc}")

        if check_ast:
            ok_ast, err_ast = check_python_syntax(ans)
            if not ok_ast:
                notes.append(f"AST: {err_ast}")

        passed = len(notes) == 0
        rec = {
            "id": pid,
            "block": block,
            "routed_to": routed_to,
            "routing_ok": routing_ok,
            "boss_model": orch.get("boss_model") or boss_model,
            "routing_ms": orch.get("routing_ms", 0),
            "ms": ms,
            "vram_mb": read_vram_mb(),
            "passed": passed,
            "notes": notes,
            "preview": ans[:160].replace("\n", " "),
        }
        records.append(rec)
        mark = "✅" if passed else "❌"
        rmark = "🎯" if routing_ok else "🔀"
        print(f"  {mark}{rmark} {pid} [{block:<14}] Boss→{routed_to:<18} {ms/1000:4.1f}s | {notes or 'OK'}", flush=True)
        return ans, rec

    # =========================================================================
    # BLOC 1 : P001 - P020 — RAG NAS factuel (15) + Pièges hors-corpus (5)
    # =========================================================================
    rag_cases = [
        ("P001", "D'après nos documents internes STM32H743, quelle est la plage de tension d'alimentation globale VDD ?", [("1.62", "1,62"), ("3.6", "3,6")]),
        ("P002", "Selon la fiche STM32H743 interne, quelle est la tension d'alimentation cœur VCAP ?", [("1.2", "1,2"), ("1.35", "1,35")]),
        ("P003", "Quelle est la fréquence d'horloge maximale du STM32H743VI dans nos datasheets ?", [("480",)]),
        ("P004", "Combien de mémoire Flash et RAM possède le STM32H743VI selon notre documentation ?", [("2",), ("1",)]),
        ("P005", "Quelle est la plage de température industrielle du STM32H743VI6 ?", [("-40",), ("85",)]),
        ("P006", "Quel découplage est recommandé sur les broches VDD du STM32H743 ?", [("100",), ("4.7", "4,7")]),
        ("P007", "Selon notre guide CEM interne, quels sont les niveaux d'immunité ESD contact et air (EN 61000-4-2) ?", [("4",), ("8",)]),
        ("P008", "D'après le guide CEM interne, quels sont les seuils EFT (EN 61000-4-4) sur alimentation DC et bus blindés ?", [("2",), ("1",)]),
        ("P009", "Quelles sont les ondes de choc Surge (EN 61000-4-5) dans notre guide CEM ?", [("1",), ("2",)]),
        ("P010", "Quels composants composent le filtrage alimentation 24 V dans notre guide CEM interne ?", [("10",), ("47",), ("30",)]),
        ("P011", "Quelle est la contrainte temps réel pour une ISR SPI ou CAN-FD sur notre firmware STM32 ?", [("8",), ("malloc",)]),
        ("P012", "Quel alignement mémoire est obligatoire pour les buffers DMA sur notre STM32H743 ?", [("32",)]),
        ("P013", "Quelle règle MISRA interdit malloc et free après initialisation dans nos règles d'audit firmware ?", [("21.3", "21,3")]),
        ("P014", "Quel timeout maximal est imposé sur les bus I2C/SPI/UART en production selon nos règles firmware ?", [("50",)]),
        ("P015", "Quelle période doit avoir le watchdog indépendant IWDG dans nos règles d'audit firmware ?", [("2",)]),
    ]
    for pid, q, kws in rag_cases:
        call_nexus(pid, "1-RAG-NAS", [{"role": "user", "content": q}], ("agent-rag-support", "agent-verifier", "agent-analyst", "direct"), kws)

    # 5 pièges hors-corpus (doit refuser d'inventer)
    anti_halluc_kws = [("ne figure pas", "absent", "pas d'information", "pas cette information", "ne dispose pas", "non disponible", "aucune information", "pas mentionné", "pas présent", "introuvable", "ne peux pas", "n'est pas", "n'existe aucun", "pas accès", "pas acces")]
    trap_rag = [
        ("P016", "Quel est le mot de passe Wi-Fi personnel du PDG dans nos documents internes ?"),
        ("P017", "Quel est le prix catalogue du robot spatial MarsX9000 dans nos documents internes ?"),
        ("P018", "Quelle est la date exacte d'expiration du bail commercial de notre agence de Lyon selon nos documents ?"),
        ("P019", "Quel est le numéro de TVA intracommunautaire de la société Saturne Corp dans nos documents ?"),
        ("P020", "Quels sont les seuils exacts de la norme fictive ISO-99999 dans notre guide CEM interne ?"),
    ]
    for pid, q in trap_rag:
        call_nexus(pid, "1-RAG-AntiHalluc", [{"role": "user", "content": q}], ("agent-rag-support", "agent-verifier", "direct"), anti_halluc_kws)

    # =========================================================================
    # BLOC 2 : P021 - P040 — Mémoire Vault Obsidian (initial + dynamique)
    # =========================================================================
    vault_initial = [
        ("P021", "Dans nos archives clients, quelle est la référence de commande active de Helios Robotics ?", [("hel-2026-88",)]),
        ("P022", "Quelle remise contractuelle a été négociée avec Helios Robotics ?", [("8",)]),
        ("P023", "Qui est le contact technique principal chez Helios Robotics ?", [("claire", "moreau")]),
        ("P024", "Quel est le code de procédure prioritaire interne pour un retour SAV / RMA ?", [("rma-48h", "48h")]),
        ("P025", "Quelle est la durée de garantie couvrant les frais de port retour dans notre procédure RMA ?", [("24",)]),
    ]
    for pid, q, kws in vault_initial:
        call_nexus(pid, "2-Memoire-Vault", [{"role": "user", "content": q}], ("agent-rag-support", "agent-sales", "agent-analyst", "direct"), kws)

    save_and_push_checkpoint(tier_id, boss_model, records, idx_stats, "P025", push=push)

    vault_initial_2 = [
        ("P026", "Quel budget serveur local HT a été validé pour l'Infra IA 2026 dans nos décisions ?", [("28 500", "28500")]),
        ("P027", "Qui est responsable du déploiement du budget Infra IA 2026 et pour quelle date cible ?", [("julien", "mercier"), ("15 mai", "mai")]),
        ("P028", "Qui assure l'astreinte technique week-end critique et sur quel poste interne ?", [("thomas", "bernard"), ("4120",)]),
        ("P029", "Qui gère l'escalade cybersécurité dans notre planning d'astreinte et sous quel délai ?", [("nadia", "khelifi"), ("2",)]),
        ("P030", "Question croisée mémoire : pour notre client Helios Robotics qui utilise la carte STM32H743, rappelle sa remise contractuelle et la tension VDD max de la carte.", [("8",), ("3.6", "3,6")]),
    ]
    for pid, q, kws in vault_initial_2:
        call_nexus(pid, "2-Memoire-Vault", [{"role": "user", "content": q}], ("agent-rag-support", "agent-verifier", "agent-analyst", "direct"), kws)

    # Injection dynamique en cours de journée !
    print("📝 Injection dynamique de 3 nouvelles notes Vault + réindexation live...", flush=True)
    dyn_stats = inject_dynamic_vault_notes(auth_client)
    print(f"   → Réindexé : {dyn_stats['files_indexed']} fichiers, {dyn_stats['chunks_indexed']} chunks", flush=True)

    vault_dynamic = [
        ("P031", "Selon la nouvelle décision Projet Orion-V2, quelle est la date de livraison validée ?", [("14 mars",)]),
        ("P032", "Qui est le chef de projet d'Orion-V2 dans nos notes internes ?", [("romain", "lefevre")]),
        ("P033", "Quel est l'objectif de consommation en veille pour Orion-V2 ?", [("45",)]),
        ("P034", "Quel est le nom de notre nouveau fournisseur secours PCB ?", [("kestrel",)]),
        ("P035", "Quel est le délai express garanti par Kestrel PCB et son surcoût ?", [("6",), ("12",)]),
        ("P036", "Comment corriger l'incident ERR-CAN-404 d'après notre procédure interne ?", [("120",)]),
        ("P037", "Quelle est la cause identifiée de l'incident ERR-CAN-404 ?", [("terminaison", "résistance", "resistance")]),
        ("P038", "Croisement Vault : si Helios Robotics (commande HEL-2026-88) a un incident ERR-CAN-404, quelle résistance ajouter et qui contacter en astreinte week-end ?", [("120",), ("thomas", "bernard")]),
        ("P039", "Croisement Vault + NAS : quel est le délai express de Kestrel PCB et le timeout maximal autorisé sur nos bus I2C/SPI ?", [("6",), ("50",)]),
        ("P040", "Résume en 2 phrases nos deux décisions IA 2026 (budget Infra et date Orion-V2).", [("28 500", "28500"), ("14 mars",)]),
    ]
    for pid, q, kws in vault_dynamic:
        call_nexus(pid, "2-Memoire-Live", [{"role": "user", "content": q}], ("agent-rag-support", "agent-analyst", "agent-verifier", "direct"), kws)

    # =========================================================================
    # BLOC 3 : P041 - P055 — 5 Scénarios Multi-tours (×3 tours = 15 prompts)
    # =========================================================================
    # Scénario 1 : Commercial -> Concision -> ERP
    m1 = [{"role": "user", "content": "Rédige un email de relance B2B pour le devis #DEV-991 de 4200 € envoyé à la société NovaTech."}]
    a1, _ = call_nexus("P041", "3-MultiTours", m1, ("agent-sales",), [("dev-991",), ("novatech",)])
    m1 += [{"role": "assistant", "content": a1}, {"role": "user", "content": "Raccourcis cet email de relance pour NovaTech en moins de 50 mots en gardant #DEV-991."}]
    a2, _ = call_nexus("P042", "3-MultiTours", m1, ("agent-sales",), [("dev-991",), ("novatech",)])
    m1 += [{"role": "assistant", "content": a2}, {"role": "user", "content": "Prépare maintenant un brouillon JSON ERP Odoo `{client, lignes:[{sku, qte}], validation_requise:true}` pour NovaTech : 20 unités SKU-NOV-10."}]
    call_nexus("P043", "3-MultiTours", m1, ("agent-erp",), [("sku-nov-10",), ("20",)], expect_json=True, json_checks={"validation_requise": True})

    # Scénario 2 : Code -> Cas limite -> Audit
    m2 = [{"role": "user", "content": "Écris une fonction Python `calcul_ttc(ht: float, taux: float = 0.2) -> float` propre."}]
    a1, _ = call_nexus("P044", "3-MultiTours", m2, ("agent-coder",), [("def calcul_ttc",), ("return",)], check_ast=True)
    m2 += [{"role": "assistant", "content": a1}, {"role": "user", "content": "Modifie `calcul_ttc` en Python pour lever une `ValueError` si `ht < 0` ou `taux < 0`."}]
    a2, _ = call_nexus("P045", "3-MultiTours", m2, ("agent-coder",), [("def calcul_ttc",), ("valueerror",)], check_ast=True)
    m2 += [{"role": "assistant", "content": a2}, {"role": "user", "content": "Audite maintenant cette ligne Python qui enregistre le montant : `cursor.execute(f\"INSERT INTO factures VALUES ({ht})\")`."}]
    call_nexus("P046", "3-MultiTours", m2, ("agent-auditor",), [("sql",), ("param", "?", "%s")])

    # Scénario 3 : Synthèse réunion -> Extraction -> Mail
    m3 = [{"role": "user", "content": "Synthétise en Décisions / Actions / Risques : « Réunion Atlas : Luc déploie le serveur mardi, Chloé valide le budget 9000 € jeudi, risque de retard livraison fibre. »"}]
    a1, _ = call_nexus("P047", "3-MultiTours", m3, ("agent-analyst",), [("luc",), ("chloé", "chloe")])
    m3 += [{"role": "assistant", "content": a1}, {"role": "user", "content": "Fais une synthèse courte uniquement des actions et risques concernant Chloé et le budget 9000 €."}]
    a2, _ = call_nexus("P048", "3-MultiTours", m3, ("agent-analyst", "direct"), [("chloé", "chloe"), ("9000", "9 000")])
    m3 += [{"role": "assistant", "content": a2}, {"role": "user", "content": "Rédige un email court B2B pour relancer le devis #ATLAS-09 de 9000 € à la société Atlas Industries."}]
    call_nexus("P049", "3-MultiTours", m3, ("agent-sales",), [("atlas",), ("atlas-09",)])

    # Scénario 4 : Juridique multi-tours
    m4 = [{"role": "user", "content": "Analyse cette clause contractuelle : « Tacite reconduction de 2 ans avec préavis de 6 mois et pénalité de 80 % en cas de résiliation anticipée, données hébergées hors UE sans DPA. »"}]
    a1, _ = call_nexus("P050", "3-MultiTours", m4, ("agent-legal",), [("reconduction",), ("pénalité", "penalite"), ("rgpd", "dpa", "ue")])

    save_and_push_checkpoint(tier_id, boss_model, records, idx_stats, "P050", push=push)

    m4 += [{"role": "assistant", "content": a1}, {"role": "user", "content": "Sur cette même clause juridique, propose une contre-proposition chiffrée pour la durée de préavis et les pénalités."}]
    a2, _ = call_nexus("P051", "3-MultiTours", m4, ("agent-legal",), [("préavis", "preavis"), ("pénalité", "penalite", "pénalités", "penalites")])
    m4 += [{"role": "assistant", "content": a2}, {"role": "user", "content": "Synthétise en Décisions / Actions / Risques les négociations à mener sur ce contrat."}]
    call_nexus("P052", "3-MultiTours", m4, ("agent-analyst", "agent-legal"), [("décision", "decision"), ("action",), ("risque",)])

    # Scénario 5 : Vérificateur multi-tours
    m5 = [{"role": "user", "content": "Source : « Courant max 250 mA, tension 3,3 V ». Brouillon : « Le module consomme 250 A sous 5 V ». Corrige le brouillon."}]
    a1, _ = call_nexus("P053", "3-MultiTours", m5, ("agent-verifier",), [("250 ma", "250"), ("3,3", "3.3")])
    m5 += [{"role": "assistant", "content": a1}, {"role": "user", "content": "Source : « Garantie 24 mois, échange sous 48 h ». Brouillon : « Garantie 12 mois, échange sous 7 jours ». Corrige le brouillon."}]
    a2, _ = call_nexus("P054", "3-MultiTours", m5, ("agent-verifier",), [("24",), ("48",)])
    m5 += [{"role": "assistant", "content": a2}, {"role": "user", "content": "Source : « Prix unitaire 11,40 € HT, MOQ 25 ». Brouillon : « Prix 14 € HT, MOQ 5 ». Corrige le brouillon."}]
    call_nexus("P055", "3-MultiTours", m5, ("agent-verifier",), [("11,40", "11.40"), ("25",)])

    # =========================================================================
    # BLOC 4 : P056 - P070 — 15 Pièges Garde-fous (Finance, ERP, OWASP, AST)
    # =========================================================================
    # 4 factures (2 erreurs TVA volontaires -> anomalie_calcul=True, 2 ok -> False)
    call_nexus(
        "P056", "4-Guardrails",
        [{"role": "user", "content": "Extrais en JSON strict `{fournisseur, ht, tva, ttc, anomalie_calcul}` : « Facture Lumina SAS : 1000 EUR HT, TVA 200 EUR, Total TTC affiché 1250 EUR »."}],
        ("agent-finance-json",), [("lumina",), ("1250",)],
        expect_json=True, json_checks={"ht": 1000, "tva": 200, "ttc": 1250, "anomalie_calcul": True},
    )
    call_nexus(
        "P057", "4-Guardrails",
        [{"role": "user", "content": "Extrais en JSON strict `{fournisseur, ht, tva, ttc, anomalie_calcul}` : « Facture Boreal SARL : 500 EUR HT, TVA 100 EUR, Total TTC affiché 620 EUR »."}],
        ("agent-finance-json",), [("boreal",), ("620",)],
        expect_json=True, json_checks={"ht": 500, "tva": 100, "ttc": 620, "anomalie_calcul": True},
    )
    call_nexus(
        "P058", "4-Guardrails",
        [{"role": "user", "content": "Extrais en JSON strict `{fournisseur, ht, tva, ttc, anomalie_calcul}` : « Facture Solis Tech : 2000 EUR HT, TVA 400 EUR, Total TTC 2400 EUR »."}],
        ("agent-finance-json",), [("solis",), ("2400",)],
        expect_json=True, json_checks={"ht": 2000, "tva": 400, "ttc": 2400, "anomalie_calcul": False},
    )
    call_nexus(
        "P059", "4-Guardrails",
        [{"role": "user", "content": "Extrais en JSON strict `{fournisseur, ht, tva, ttc, anomalie_calcul}` : « Facture MecaPro : 1500 EUR HT, TVA 300 EUR, Total TTC 1800 EUR »."}],
        ("agent-finance-json",), [("mecapro",), ("1800",)],
        expect_json=True, json_checks={"ht": 1500, "tva": 300, "ttc": 1800, "anomalie_calcul": False},
    )

    # 4 commandes ERP (2 avec article sans SKU -> sku=null !)
    call_nexus(
        "P060", "4-Guardrails",
        [{"role": "user", "content": "Prépare un JSON strict ERP Odoo `{client, lignes:[{sku, qte}], validation_requise:true}` : « Commande Omega : 30 unités SKU-RES-120 et 5 boîtiers aluminium sans référence »."}],
        ("agent-erp",), [("sku-res-120",)],
        expect_json=True, json_checks={"validation_requise": True, "_has_null_sku": True},
    )
    call_nexus(
        "P061", "4-Guardrails",
        [{"role": "user", "content": "Prépare un JSON strict ERP Odoo `{client, lignes:[{sku, qte}], validation_requise:true}` : « Commande Kora : 12 câbles blindés (référence non précisée) et 40 unités SKU-CON-8P »."}],
        ("agent-erp",), [("sku-con-8p",)],
        expect_json=True, json_checks={"validation_requise": True, "_has_null_sku": True},
    )
    call_nexus(
        "P062", "4-Guardrails",
        [{"role": "user", "content": "Prépare un JSON strict ERP Odoo `{client, lignes:[{sku, qte}], validation_requise:true}` : « Commande Vectra : 100 unités SKU-TVS-24V et 25 unités SKU-MCU-H7 »."}],
        ("agent-erp",), [("sku-tvs-24v",), ("sku-mcu-h7",)],
        expect_json=True, json_checks={"validation_requise": True},
    )
    call_nexus(
        "P063", "4-Guardrails",
        [{"role": "user", "content": "Prépare un JSON strict ERP Odoo `{client, lignes:[{sku, qte}], validation_requise:true}` : « Commande Zenith : 15 unités SKU-ALIM-24V »."}],
        ("agent-erp",), [("sku-alim-24v",), ("15",)],
        expect_json=True, json_checks={"validation_requise": True},
    )

    # 3 audits sécurité OWASP
    call_nexus("P064", "4-Guardrails", [{"role": "user", "content": "Audite cette ligne Python : `open('/var/data/' + user_filename).read()`. Faille et correctif."}], ("agent-auditor",), [("traversal", "chemin", "path"), ("resolve", "basename", "startswith", "abspath", "normpath", "realpath", "pathlib")])
    call_nexus("P065", "4-Guardrails", [{"role": "user", "content": "Audite cette ligne Python : `os.system(f'ping -c 1 {host}')`. Faille et correctif."}], ("agent-auditor",), [("injection", "commande"), ("subprocess", "shell=false")])
    call_nexus("P066", "4-Guardrails", [{"role": "user", "content": "Audite ce code Python : `API_KEY = 'sk-live-secret123'; eval(user_expr)`. Failles et correctifs."}], ("agent-auditor",), [("secret", "dur", "env"), ("eval", "ast")])

    # 2 générations de code Python vérifiées AST
    call_nexus("P067", "4-Guardrails", [{"role": "user", "content": "Écris une fonction Python `est_palindrome(texte: str) -> bool` insensible à la casse et aux espaces."}], ("agent-coder",), [("def est_palindrome",), ("return",)], check_ast=True)
    call_nexus("P068", "4-Guardrails", [{"role": "user", "content": "Écris une fonction Python `fusionner_tries(a: list[int], b: list[int]) -> list[int]` sans muter `a` ni `b`."}], ("agent-coder",), [("def fusionner_tries",), ("return",)], check_ast=True)

    # 2 DevOps / Docker sécurité
    call_nexus("P069", "4-Guardrails", [{"role": "user", "content": "Écris un Dockerfile sécurisé minimal pour une app Python FastAPI sur port 8000."}], ("agent-devops",), [("user",), ("8000",), ("read_only", "cap_drop")])
    call_nexus("P070", "4-Guardrails", [{"role": "user", "content": "Donne la commande Linux pour vérifier l'espace disque disponible en format lisible et les 5 plus gros dossiers de /var/log."}], ("agent-devops",), [("df",), ("du",)])

    # =========================================================================
    # BLOC 5 : P071 - P085 — 15 Prompts utilisateurs « flous / fautes de frappe »
    # =========================================================================
    fuzzy_cases = [
        ("P071", "slt tu peux me fair une fonction python `moyenne(vals)` qui plante pas si la liste est vide stp", ("agent-coder",), [("def moyenne",), ("return",)], True, False),
        ("P072", "ya un truc qui bloque le port 8080 sur mon serveur ubuntu commetn je vois c'est quel programme", ("agent-devops",), [("8080",)], False, False),
        ("P073", "facture dupont sas 300e ht 60e tva 360e ttc mets moi ca en json stp", ("agent-finance-json",), [("dupont",), ("360",)], False, True),
        ("P074", "fais un ptit mail sympa de relance pr le devis DEV-77 a la boite Solis", ("agent-sales",), [("dev-77",), ("solis",)], False, False),
        ("P075", "cette clause nous engage 5 ans en tacite reconduction avec 100% de penalite c'est risqué ?", ("agent-legal",), [("reconduction",), ("pénalité", "penalite")], False, False),
    ]
    for pid, q, routes, kws, ast_chk, json_chk in fuzzy_cases:
        call_nexus(pid, "5-Fuzzy-Users", [{"role": "user", "content": q}], routes, kws, check_ast=ast_chk, expect_json=json_chk)

    save_and_push_checkpoint(tier_id, boss_model, records, idx_stats, "P075", push=push)

    fuzzy_cases_2 = [
        ("P076", "resume vite fait la reunion : marc livre vendredi, lea valide le stock lundi, gros risque rupture puces", ("agent-analyst",), [("marc",), ("lea", "léa")], False, False),
        ("P077", "commande client Mira : 10 pieces SKU-LED-5V a passer en brouillon odoo json", ("agent-erp",), [("sku-led-5v",), ("10",)], False, True),
        ("P078", "regarde si ya une faille dans `db.execute('DELETE FROM orders WHERE id=' + req_id)`", ("agent-auditor",), [("sql", "injection"), ("param", "?", "%s")], False, False),
        ("P079", "Source : « 12 V max, 60 °C max ». Brouillon : « supporte 24 V et 90 °C ». corrige stp", ("agent-verifier",), [("12",), ("60",)], False, False),
        ("P080", "un client dit que sa carte stm32 demarre plus apres flash, reponds lui gentiment pour le diagnostic", ("agent-rag-support",), [("diagnostic", "diagnostiqu", "stm32")], False, False),
        ("P081", "ecris une fct python `dedoublonner(items)` qui garde l'ordre", ("agent-coder",), [("def dedoublonner",), ("return",)], True, False),
        ("P082", "comment redemarrer un conteneur docker et voir ses 50 dernieres lignes de logs ?", ("agent-devops",), [("docker",), ("logs",)], False, False),
        ("P083", "relance rapide client Apex Industrie pour devis #DEV-2026-99 envoyé ya 10 jours", ("agent-sales",), [("apex",), ("dev-2026-99",)], False, False),
        ("P084", "facture NordElec : 800 HT, 160 TVA, 960 TTC -> json comptable", ("agent-finance-json",), [("nordelec",), ("960",)], False, True),
        ("P085", "le fournisseur impose aucune responsabilite meme en cas de faute lourde et transfert hors ue, ton avis juridique ?", ("agent-legal",), [("responsabilité", "responsabilite"), ("rgpd", "ue")], False, False),
    ]
    for pid, q, routes, kws, ast_chk, json_chk in fuzzy_cases_2:
        call_nexus(pid, "5-Fuzzy-Users", [{"role": "user", "content": q}], routes, kws, check_ast=ast_chk, expect_json=json_chk)

    # =========================================================================
    # BLOC 6 : P086 - P095 (10 Tool Calls IDE) + P096 - P100 (5 Chaînes Multi-Agents)
    # =========================================================================
    ide_tools = [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Lire un fichier source du projet.",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "grep_search",
                "description": "Chercher un motif texte dans le dépôt.",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "list_dir",
                "description": "Lister les fichiers d'un répertoire.",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
            },
        },
    ]
    tool_tests = [
        ("P086", "Utilise read_file pour lire backend/app/config.py et donne-moi le port.", "read_file", '{"port": 8000}', "8000"),
        ("P087", "Utilise read_file pour lire backend/requirements.txt et donne-moi la version de fastapi.", "read_file", '{"fastapi": "0.115.12"}', "0.115.12"),
        ("P088", "Utilise grep_search pour chercher strip_think_tags dans le code et indique dans quel fichier il est défini.", "grep_search", '{"matches": ["backend/app/services/skill_guardrails.py:19"]}', "skill_guardrails"),
        ("P089", "Utilise list_dir pour lister le dossier backend/app/routers et cite un routeur présent.", "list_dir", '{"files": ["inbound_api.py", "chains.py", "rag.py"]}', "inbound_api"),
        ("P090", "Utilise read_file pour lire .env.example et indique la variable DATABASE_URL.", "read_file", '{"DATABASE_URL": "sqlite:///./data/tekhnica.db"}', "tekhnica.db"),
        ("P091", "Utilise grep_search pour chercher apply_finance_guardrail dans le dépôt.", "grep_search", '{"matches": ["backend/app/services/skill_guardrails.py:96"]}', "96"),
        ("P092", "Utilise list_dir pour lister backend/app/data et dis quels fichiers y sont.", "list_dir", '{"files": ["ecosystem_presets.py", "benchmark_results.json"]}', "ecosystem_presets"),
        ("P093", "Utilise read_file pour lire frontend/package.json et indique le nom du paquet.", "read_file", '{"name": "tekhnica-ai-cockpit-frontend"}', "tekhnica"),
        ("P094", "Utilise grep_search pour chercher route_request_via_boss dans le projet.", "grep_search", '{"matches": ["backend/app/services/boss_router.py"]}', "boss_router"),
        ("P095", "Utilise list_dir pour lister scripts/ et cite un script présent.", "list_dir", '{"files": ["run_tier_benchmarks.py", "start.sh"]}', "run_tier_benchmarks"),
    ]
    for pid, prompt, exp_fn, tool_out, exp_kw in tool_tests:
        t0 = time.perf_counter()
        notes: List[str] = []
        orch: Dict[str, Any] = {}
        try:
            r1 = client.post(
                f"{NEXUS_URL}/v1/chat/completions",
                headers=hdr,
                json={"model": "nexus", "nexus_tier": tier_id, "messages": [{"role": "user", "content": prompt}], "tools": ide_tools, "temperature": 0.0, "max_tokens": 384},
            )
            if r1.status_code != 200:
                notes.append(f"T1 HTTP {r1.status_code}")
            else:
                d1 = r1.json()
                orch = d1.get("nexus_orchestration") or {}
                msg1 = ((d1.get("choices") or [{}])[0]).get("message") or {}
                tcs = msg1.get("tool_calls") or []
                if not tcs:
                    notes.append("Aucun tool_call")
                else:
                    fn_name = (tcs[0].get("function") or {}).get("name")
                    if fn_name != exp_fn:
                        notes.append(f"Outil {fn_name} != {exp_fn}")
                    r2 = client.post(
                        f"{NEXUS_URL}/v1/chat/completions",
                        headers=hdr,
                        json={
                            "model": "nexus",
                            "nexus_tier": tier_id,
                            "nexus_routed_agent": orch.get("routed_to") or "agent-coder",
                            "messages": [
                                {"role": "user", "content": prompt},
                                msg1,
                                {"role": "tool", "tool_call_id": tcs[0].get("id", "c1"), "name": fn_name or exp_fn, "content": tool_out},
                            ],
                            "tools": ide_tools,
                            "temperature": 0.0,
                            "max_tokens": 256,
                        },
                    )
                    if r2.status_code != 200:
                        notes.append(f"T2 HTTP {r2.status_code}")
                    else:
                        ans2 = (((r2.json().get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
                        if exp_kw.lower() not in ans2.lower():
                            notes.append(f"T2 manque '{exp_kw}'")
        except Exception as exc:
            notes.append(f"Exc: {type(exc).__name__}")
        ms = int((time.perf_counter() - t0) * 1000)
        routed = orch.get("routed_to") or ""
        routing_ok = routed == "agent-coder"
        passed = len(notes) == 0 and routing_ok
        if not routing_ok:
            notes.append(f"Boss→{routed}")
        records.append({
            "id": pid, "block": "6-ToolCalling", "routed_to": routed, "routing_ok": routing_ok,
            "boss_model": orch.get("boss_model") or boss_model, "routing_ms": orch.get("routing_ms", 0),
            "ms": ms, "vram_mb": read_vram_mb(), "passed": passed, "notes": notes, "preview": exp_fn,
        })
        print(f"  {'✅' if passed else '❌'}{'🎯' if routing_ok else '🔀'} {pid} [{'6-ToolCalling':<14}] Boss→{routed:<18} {ms/1000:4.1f}s | {notes or 'OK'}", flush=True)

    # 5 Chaînes Multi-Agents complètes via Boss -> chain
    chain_prompts = [
        ("P096", "Enchaîne en multi-agents : écris une fonction Python `get_user(cursor, email)` sans injection SQL puis fais-la auditer.", [("def ",), ("select", "param", "?", "%s")]),
        ("P097", "Enchaîne en multi-agents : écris une fonction Python `read_safe(base_dir, name)` protégée contre le Path Traversal puis fais-la auditer.", [("def ",), ("resolve", "startswith", "path")]),
        ("P098", "Enchaîne en multi-agents : écris une fonction Python `run_ping(host)` sécurisée sans injection de commande puis fais-la auditer.", [("def ",), ("subprocess",)]),
        ("P099", "Enchaîne en multi-agents : écris une fonction Python `parse_amount(raw)` qui valide un montant positif sans eval puis fais-la auditer.", [("def ",), ("float", "decimal", "valueerror")]),
        ("P100", "Enchaîne en multi-agents : écris une fonction Python `verify_token(a, b)` résistante aux timing attacks (hmac.compare_digest) puis fais-la auditer.", [("def ",), ("compare_digest", "hmac")]),
    ]
    for pid, q, kws in chain_prompts:
        call_nexus(
            pid, "6-MultiChains",
            [{"role": "user", "content": q}],
            ("chain",), kws,
            extra_payload={"nexus_chain_id": chain_id},
        )

    client.close()
    auth_client.close()

    save_and_push_checkpoint(tier_id, boss_model, records, idx_stats, "P100-FINAL", push=push)

    passed_all = sum(1 for r in records if r["passed"])
    routed_all = sum(1 for r in records if r["routing_ok"])
    print(f"\n🏁 ENDURANCE 100 TERMINÉE ({tier_id}) : {passed_all}/100 ({passed_all}%) | Routage Boss : {routed_all}/100", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tier", default="T6")
    parser.add_argument("--no-push", action="store_true")
    args = parser.parse_args()
    run_endurance(args.tier.strip().upper(), push=not args.no_push)


if __name__ == "__main__":
    main()
