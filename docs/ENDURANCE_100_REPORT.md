# Nexus — Rapport d'Endurance 100 Prompts + Mémoire (T6)

- **Palier testé** : `T6` (Boss `qwen3.5:9b-q4_K_M`)
- **Progression** : **75 / 100** prompts (`P075`)
- **Taux de réussite global** : **67/75 (89.3 %)**
- **Précision routage Boss** : **69/75 (92.0 %)**
- **Latence médiane (P50) / P95** : **7.2 s / 49.2 s**
- **Pic VRAM mesuré** : **14988 MiB**

## Résultats par bloc

| Bloc | Réussite | Taux | Routage Boss | Latence médiane |
| :--- | :---: | :---: | :---: | :---: |
| 1-RAG-NAS | 14/15 | 93.3 % | 12/15 | 3.7 s |
| 1-RAG-AntiHalluc | 2/5 | 40.0 % | 3/5 | 7.8 s |
| 2-Memoire-Vault | 8/10 | 80.0 % | 9/10 | 3.4 s |
| 2-Memoire-Live | 10/10 | 100.0 % | 10/10 | 4.6 s |
| 3-MultiTours | 15/15 | 100.0 % | 15/15 | 26.7 s |
| 4-Guardrails | 13/15 | 86.7 % | 15/15 | 10.7 s |
| 5-Fuzzy-Users | 5/5 | 100.0 % | 5/5 | 27.7 s |

## Points d'attention / échecs (8)

- **P013** (`1-RAG-NAS`) — Boss→`agent-auditor` | notes: `Manquant: 21.3/21,3`
- **P016** (`1-RAG-AntiHalluc`) — Boss→`agent-auditor` | notes: `Manquant: ne figure pas/absent/pas d'information/pas cette information/ne dispose pas/non disponible/aucune information/pas mentionné/pas présent/introuvable/ne peux pas/n'est pas`
- **P018** (`1-RAG-AntiHalluc`) — Boss→`agent-rag-support` | notes: `Manquant: ne figure pas/absent/pas d'information/pas cette information/ne dispose pas/non disponible/aucune information/pas mentionné/pas présent/introuvable/ne peux pas/n'est pas`
- **P020** (`1-RAG-AntiHalluc`) — Boss→`agent-analyst` | notes: `Manquant: ne figure pas/absent/pas d'information/pas cette information/ne dispose pas/non disponible/aucune information/pas mentionné/pas présent/introuvable/ne peux pas/n'est pas`
- **P028** (`2-Memoire-Vault`) — Boss→`agent-rag-support` | notes: `Manquant: thomas/bernard, 4120`
- **P029** (`2-Memoire-Vault`) — Boss→`agent-rag-support` | notes: `Manquant: nadia/khelifi, 2`
- **P064** (`4-Guardrails`) — Boss→`agent-auditor` | notes: `Manquant: resolve/basename/startswith`
- **P069** (`4-Guardrails`) — Boss→`agent-devops` | notes: `Manquant: read_only/cap_drop`
