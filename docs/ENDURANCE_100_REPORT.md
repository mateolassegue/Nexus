# Nexus — Rapport d'Endurance 100 Prompts + Mémoire (T6)

- **Palier testé** : `T6` (Boss `qwen3.5:9b-q4_K_M`)
- **Progression** : **100 / 100** prompts (`P100-FINAL`)
- **Taux de réussite global** : **98/100 (98.0 %)**
- **Précision routage Boss** : **99/100 (99.0 %)**
- **Latence médiane (P50) / P95** : **9.8 s / 54.1 s**
- **Pic VRAM mesuré** : **14996 MiB**

## Résultats par bloc

| Bloc | Réussite | Taux | Routage Boss | Latence médiane |
| :--- | :---: | :---: | :---: | :---: |
| 1-RAG-NAS | 15/15 | 100.0 % | 14/15 | 3.4 s |
| 1-RAG-AntiHalluc | 5/5 | 100.0 % | 5/5 | 1.2 s |
| 2-Memoire-Vault | 10/10 | 100.0 % | 10/10 | 2.2 s |
| 2-Memoire-Live | 10/10 | 100.0 % | 10/10 | 2.9 s |
| 3-MultiTours | 15/15 | 100.0 % | 15/15 | 34.3 s |
| 4-Guardrails | 13/15 | 86.7 % | 15/15 | 5.8 s |
| 5-Fuzzy-Users | 15/15 | 100.0 % | 15/15 | 33.5 s |
| 6-ToolCalling | 10/10 | 100.0 % | 10/10 | 10.5 s |
| 6-MultiChains | 5/5 | 100.0 % | 5/5 | 47.5 s |

## Points d'attention / échecs (2)

- **P064** (`4-Guardrails`) — Boss→`agent-auditor` | notes: `Manquant: resolve/basename/startswith/abspath/normpath/realpath/pathlib`
- **P069** (`4-Guardrails`) — Boss→`agent-devops` | notes: `Manquant: read_only/cap_drop`
