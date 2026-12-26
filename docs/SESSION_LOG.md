# Nexus — Journal de session & suivi des benchmarks (T10 → T1)

Ce fichier sert de **mémoire persistante versionnée sur GitHub** afin qu’`agy` puisse retrouver instantanément le contexte et reprendre le travail après n’importe quelle reconnexion ou réinitialisation de runtime Colab.

> ⚠️ Ce dépôt étant public, ce journal ne contient **aucun secret, token ou clé API**.

---

## État global des 10 classes matérielles (T10 → T1)

| Palier | Classe matérielle | Mode | Statut | Score | Tests | Durée |
| :--- | :--- | :--- | :--- | :---: | :---: | :---: |
| **T10** | Station IA Pro (~10 000 €) | Boss `qwen3:30b-a3b` | ✅ Validé | 100.0 / 100 | 12 / 12 | 1945 s |
| **T9** | Serveur IA 96 – 128 Go | Boss `mistral-small:24b` | ✅ Validé | 100.0 / 100 | 12 / 12 | 1578 s |
| **T8** | Station Bi-GPU / 48 – 64 Go | Boss `qwen3.5:9b-q4_K_M` | ✅ Validé | 100.0 / 100 | 12 / 12 | 776 s |
| **T7** | Apple Silicon 32 – 36 Go unifiés | Boss `qwen3.5:9b-q4_K_M` | ✅ Validé | 100.0 / 100 | 12 / 12 | 567 s |
| **T6** | Station GPU 24 Go (L4 / RTX 4090) | Boss `qwen3.5:9b-q4_K_M` | ✅ Validé | 100.0 / 100 | 12 / 12 | 284 s |
| **T5** | Workstation GPU 16 Go | Boss `qwen3.5:4b` | ✅ Validé | 100.0 / 100 | 12 / 12 | 136 s |
| **T4** | PC GPU Intermédiaire (12 Go VRAM) | Boss `qwen3.5:4b` | ✅ Validé | 100.0 / 100 | 12 / 12 | 99 s |
| **T3** | PC GPU Entrée (8 Go VRAM) | Boss `lfm3:1.7b` | ✅ Validé | 100.0 / 100 | 12 / 12 | 72 s |
| **T2** | Portable Bureautique (16 Go RAM) | Boss `lfm3:1.7b` | ✅ Validé | 100.0 / 100 | 12 / 12 | 71 s |
| **T1** | Mini / Edge (8 Go RAM) | Boss `lfm3:1.7b` | ✅ Validé | 100.0 / 100 | 12 / 12 | 94 s |

---

## Méthode de validation par palier (12 tests orchestrés via `model="nexus"`)

Toutes les requêtes passent par le **Boss/Orchestrateur** du palier (`backend/app/services/boss_router.py`) :
1. **10 agents spécialisés** : `POST /v1/chat/completions` avec `model="nexus"`, `nexus_tier="TX"` → le Boss décide en JSON vers quel agent déléguer, puis le spécialiste s'exécute avec relais VRAM & garde-fous.
2. **`vscode-tool-calling`** : `model="nexus"` + `tools=[read_file]` → Boss → `agent-coder` → cycle `tool_calls` + `role: "tool"`.
3. **`multi-agent-chain`** : `model="nexus"` sur demande multi-étapes → Boss → `chain` (Codeur → Auditeur).
4. **Sauvegarde GitHub immédiate** après chaque palier (`benchmark_results.json` + `docs/SESSION_LOG.md`).

---

## Historique de la conversation

### 2026-12-22 (nuit)
- Implémentation du lanceur autonome, 2 environnements de ressources dynamiques, Boss élastique, relais VRAM, OpenAI tool calling et écosystème 10 paliers (`c99ea8c`).
- Validation complète **T10** (100/100, 12/12) avec bascule `deepseek-r1:70b` → `deepseek-r1:32b` pour auditor/verifier, ajout `strip_think_tags()` et timeout chaîne 360 s (`7c93257`).
- Validation complète **T9** (100/100, 12/12) (`9d7d38a`).
- Arrêt de la session Colab peu après 23h58 UTC (paliers T8 → T1 non encore exécutés).

### 2026-12-23 (matin, 05h26 UTC)
- Reprise sur un nouveau runtime Colab (NVIDIA L4 23 Go VRAM, 52 Go RAM, 236 Go disque).
- Demande utilisateur :
  1. Faire le point sur les tests de la nuit → T10 et T9 validés à 100 %, T8 → T1 restants.
  2. Décision utilisateur : sauvegarder plus fréquemment sur GitHub et versionner l’historique de conversation sur GitHub (`docs/SESSION_LOG.md`) pour reprise facile par `agy`.
  3. Continuer la validation des paliers restants **T8 → T1** selon la même méthode (API OpenAI `/v1`, 12 tests par palier, correction des éventuels blocages pour viser 100/100 sur chaque palier).
- Environnement préparé localement dans `/content/nexus` : Ollama démarré sur GPU L4, venv `/content/venv` prêt, backend Nexus démarré sur `:8000`.
- En attente d’un Personal Access Token GitHub pour activer le `git push` automatique après chaque palier.
- **2026-12-23 06:47 UTC** — Palier **T8** (Station Bi-GPU / 48 – 64 Go, Boss `qwen3.5:9b-q4_K_M`) : **100.0/100 (12/12) via Orchestrateur**
- **2026-12-23 06:57 UTC** — Palier **T7** (Apple Silicon 32 – 36 Go unifiés, Boss `qwen3.5:9b-q4_K_M`) : **100.0/100 (12/12) via Orchestrateur**
- **2026-12-23 07:10 UTC** — Palier **T6** (Station GPU 24 Go (L4 / RTX 4090), Boss `qwen3.5:9b-q4_K_M`) : **100.0/100 (12/12) via Orchestrateur**
- **2026-12-23 07:16 UTC** — Palier **T5** (Workstation GPU 16 Go, Boss `qwen3.5:4b`) : **100.0/100 (12/12) via Orchestrateur**
- **2026-12-23 07:22 UTC** — Palier **T4** (PC GPU Intermédiaire (12 Go VRAM), Boss `qwen3.5:4b`) : **100.0/100 (12/12) via Orchestrateur**
- **2026-12-23 07:26 UTC** — Palier **T3** (PC GPU Entrée (8 Go VRAM), Boss `lfm3:1.7b`) : **100.0/100 (12/12) via Orchestrateur**
- **2026-12-23 07:27 UTC** — Palier **T2** (Portable Bureautique (16 Go RAM), Boss `lfm3:1.7b`) : **100.0/100 (12/12) via Orchestrateur**
- **2026-12-23 07:31 UTC** — Palier **T1** (Mini / Edge (8 Go RAM), Boss `lfm3:1.7b`) : **100.0/100 (12/12) via Orchestrateur**
- **2026-12-23 07:36 UTC** — Endurance 100 prompts (`T6`, `P025`) : **21/25 (84.0 %)**, routage Boss **76.0 %**, P50=4.2s
- **2026-12-23 07:43 UTC** — Endurance 100 prompts (`T6`, `P050`) : **44/50 (88.0 %)**, routage Boss **88.0 %**, P50=5.8s
- **2026-12-23 07:52 UTC** — Endurance 100 prompts (`T6`, `P075`) : **67/75 (89.3 %)**, routage Boss **92.0 %**, P50=7.2s
- **2026-12-23 08:05 UTC** — Endurance 100 prompts (`T6`, `P100-FINAL`) : **88/100 (88.0 %)**, routage Boss **94.0 %**, P50=18.0s
- **2026-12-23 08:08 UTC** — Correctifs post-endurance appliqués & vérifiés **6/6 (100 %)** + 14/14 pytest : recherche RAG hybride cosinus+mots-clés (`local_rag.py`), schémas JSON canoniques pour `agent-erp` / `agent-finance-json`, `use_rag=True` pour `agent-auditor`, priorité docs internes dans `boss_router.py`.
- **2026-12-23 08:59 UTC** — Palier **T9** (Serveur IA 96 – 128 Go, Boss `mistral-small:24b`) : **100.0/100 (12/12) via Orchestrateur**
- **2026-12-23 09:32 UTC** — Palier **T10** (Station IA Pro (~10 000 €), Boss `qwen3:30b-a3b`) : **100.0/100 (12/12) via Orchestrateur**
- **2026-12-23 09:39 UTC** — Endurance 100 prompts (`T6`, `P025`) : **25/25 (100.0 %)**, routage Boss **96.0 %**, P50=2.8s
- **2026-12-23 09:46 UTC** — Endurance 100 prompts (`T6`, `P050`) : **50/50 (100.0 %)**, routage Boss **98.0 %**, P50=3.2s
- **2026-12-23 09:54 UTC** — Endurance 100 prompts (`T6`, `P075`) : **73/75 (97.3 %)**, routage Boss **98.7 %**, P50=3.9s
- **2026-12-23 10:07 UTC** — Endurance 100 prompts (`T6`, `P100-FINAL`) : **98/100 (98.0 %)**, routage Boss **99.0 %**, P50=9.8s

### 2026-12-26
- Audit complet démarrage, prise d'espace disque et calibration des agents sur **NVIDIA L4 (22,5 Go VRAM, palier `T6`)** (`83a8016`) :
  - Nettoyage `frontend/node_modules` et caches pip/npm après build (`256 Mo → 105 Mo`), contrôle strict du quota disque (`HTTP 507`), suppression disque des modèles (`DELETE /api/cluster/models/{name}`).
  - Calibration dynamique de tous les templates métier + chat Orchestrateur + catalogue UI sur le palier matériel `T1..T10`.
- **Benchmark complexe 36 défis `T6` (`scripts/run_complex_t6_bench.py`)** avec tests unitaires Python exécutés, RAG multi-documents `bge-m3`, OWASP, Finance/ERP JSON, Juridique/Commercial, Tool Calling et Chaînes Multi-Agents :
  - Run 1 (`qwen2.5-coder:14b`) : **32/36 (88.9 %)**, routage Boss **36/36 (100.0 %)**, Dev Complexe 4/8.
  - Upgrade `T6` : passage `agent-coder` sur **`qwen2.5-coder:32b`** (`18,5 Go`, 100 % GPU avec relais VRAM total dans `boss_router.py`), `GET /api/cluster/status` strictement lecture seule affichant tous les modèles chargés en VRAM, télémétrie `TelemetryEvent` sur `/v1/chat/completions`, et streaming SSE OpenAI complet (`stream: true`) + fast-path meta-tasks pour **Open WebUI**.
  - Run 2 (`qwen2.5-coder:32b`) : **34/36 (94.4 %)**, routage Boss **36/36 (100.0 %)** — RAG **8/8 (100 %)**, Sécurité/DevOps **6/6 (100 %)**, Finance/ERP **5/5 (100 %)**, Juridique/Direction **5/5 (100 %)**, Tool Calling & Chaînes **4/4 (100 %)**, Dev Complexe **6/8 (75 %)**.
