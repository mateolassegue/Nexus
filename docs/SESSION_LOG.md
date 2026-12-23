# Nexus — Journal de session & suivi des benchmarks (T10 → T1)

Ce fichier sert de **mémoire persistante versionnée sur GitHub** afin qu’`agy` puisse retrouver instantanément le contexte et reprendre le travail après n’importe quelle reconnexion ou réinitialisation de runtime Colab.

> ⚠️ Ce dépôt étant public, ce journal ne contient **aucun secret, token ou clé API**.

---

## État global des 10 classes matérielles (T10 → T1)

| Palier | Classe matérielle | Statut | Score | Tests | Commit |
| :--- | :--- | :--- | :---: | :---: | :--- |
| **T10** | Station IA Pro (~10 000 €) | ✅ Validé | 100.0 / 100 | 12 / 12 | `7c93257` |
| **T9** | Serveur IA 96 – 128 Go | ✅ Validé | 100.0 / 100 | 12 / 12 | `9d7d38a` |
| **T8** | Station Bi-GPU / 48 – 64 Go | ⏳ À lancer | — | 0 / 12 | — |
| **T7** | Apple Silicon 32 – 36 Go unifiés | ⏳ À lancer | — | 0 / 12 | — |
| **T6** | Station GPU 24 Go (L4 / RTX 4090) | ⏳ À lancer | — | 0 / 12 | — |
| **T5** | Workstation GPU 16 Go | ⏳ À lancer | — | 0 / 12 | — |
| **T4** | PC GPU Intermédiaire (12 Go VRAM) | ⏳ À lancer | — | 0 / 12 | — |
| **T3** | PC GPU Entrée (8 Go VRAM) | ⏳ À lancer | — | 0 / 12 | — |
| **T2** | Portable Bureautique (16 Go RAM) | ⏳ À lancer | — | 0 / 12 | — |
| **T1** | Mini / Edge (8 Go RAM) | ⏳ À lancer | — | 0 / 12 | — |

---

## Méthode de validation par palier (12 tests via API OpenAI `/v1/chat/completions`)

Pour chaque palier `TX` :
1. **10 agents spécialisés de l’écosystème** (`agent-coder`, `agent-auditor`, `agent-devops`, `agent-rag-support`, `agent-verifier`, `agent-sales`, `agent-finance-json`, `agent-legal`, `agent-erp`, `agent-analyst`) appelés via `POST /v1/chat/completions` avec `model="<agent_key>"` et `nexus_tier="TX"`, vérifiant :
   - mots-clés attendus (`expected_keywords`)
   - JSON strict + garde-fous arithmétiques/SKU (`expect_json`, `anomalie_calcul`, `validation_requise`)
   - syntaxe Python AST valide (`agent-coder`)
   - absence de fuite `<think>...</think>`
2. **`vscode-tool-calling`** : appel `POST /v1/chat/completions` avec `model="agent-coder"`, `nexus_tier="TX"` et `tools=[...]` au format OpenAI, validant l’émission de `tool_calls` conformes et le cycle `role: "tool"`.
3. **`multi-agent-chain`** : exécution réelle d’une chaîne multi-agents (`chain-...`) configurée avec les modèles du palier `TX` via `POST /v1/chat/completions`.
4. **Enregistrement & push GitHub après CHAQUE palier** : mise à jour de `backend/app/data/benchmark_results.json` et de `docs/SESSION_LOG.md`, commit + `git push` immédiat.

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
