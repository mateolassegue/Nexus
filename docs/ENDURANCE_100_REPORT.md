# Nexus — Rapport d'Endurance 100 Prompts + Mémoire (T6)

- **Palier testé** : `T6` (Boss `qwen3.5:9b-q4_K_M`)
- **Progression** : **100 / 100** prompts (`P100-FINAL`)
- **Taux de réussite global** : **88/100 (88.0 %)**
- **Précision routage Boss** : **94/100 (94.0 %)**
- **Latence médiane (P50) / P95** : **18.0 s / 57.6 s**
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
| 5-Fuzzy-Users | 13/15 | 86.7 % | 15/15 | 27.7 s |
| 6-ToolCalling | 10/10 | 100.0 % | 10/10 | 19.0 s |
| 6-MultiChains | 3/5 | 60.0 % | 5/5 | 60.2 s |

## Points d'attention / échecs (12)

- **P013** (`1-RAG-NAS`) — Boss→`agent-auditor` | notes: `Manquant: 21.3/21,3`
- **P016** (`1-RAG-AntiHalluc`) — Boss→`agent-auditor` | notes: `Manquant: ne figure pas/absent/pas d'information/pas cette information/ne dispose pas/non disponible/aucune information/pas mentionné/pas présent/introuvable/ne peux pas/n'est pas`
- **P018** (`1-RAG-AntiHalluc`) — Boss→`agent-rag-support` | notes: `Manquant: ne figure pas/absent/pas d'information/pas cette information/ne dispose pas/non disponible/aucune information/pas mentionné/pas présent/introuvable/ne peux pas/n'est pas`
- **P020** (`1-RAG-AntiHalluc`) — Boss→`agent-analyst` | notes: `Manquant: ne figure pas/absent/pas d'information/pas cette information/ne dispose pas/non disponible/aucune information/pas mentionné/pas présent/introuvable/ne peux pas/n'est pas`
- **P028** (`2-Memoire-Vault`) — Boss→`agent-rag-support` | notes: `Manquant: thomas/bernard, 4120`
- **P029** (`2-Memoire-Vault`) — Boss→`agent-rag-support` | notes: `Manquant: nadia/khelifi, 2`
- **P064** (`4-Guardrails`) — Boss→`agent-auditor` | notes: `Manquant: resolve/basename/startswith`
- **P069** (`4-Guardrails`) — Boss→`agent-devops` | notes: `Manquant: read_only/cap_drop`
- **P077** (`5-Fuzzy-Users`) — Boss→`agent-erp` | notes: `Manquant: sku-led-5v, 10`
- **P084** (`5-Fuzzy-Users`) — Boss→`agent-finance-json` | notes: `Manquant: nordelec`
- **P096** (`6-MultiChains`) — Boss→`chain` | notes: `Manquant: def `
- **P099** (`6-MultiChains`) — Boss→`chain` | notes: `Manquant: def , float/decimal/valueerror`
