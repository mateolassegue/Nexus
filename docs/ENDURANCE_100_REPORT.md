# Nexus — Rapport d'Endurance 100 Prompts + Mémoire (T6)

- **Palier testé** : `T6` (Boss `qwen3.5:9b-q4_K_M`)
- **Progression** : **25 / 100** prompts (`P025`)
- **Taux de réussite global** : **21/25 (84.0 %)**
- **Précision routage Boss** : **19/25 (76.0 %)**
- **Latence médiane (P50) / P95** : **4.2 s / 44.0 s**
- **Pic VRAM mesuré** : **9784 MiB**

## Résultats par bloc

| Bloc | Réussite | Taux | Routage Boss | Latence médiane |
| :--- | :---: | :---: | :---: | :---: |
| 1-RAG-NAS | 14/15 | 93.3 % | 12/15 | 3.7 s |
| 1-RAG-AntiHalluc | 2/5 | 40.0 % | 3/5 | 7.8 s |
| 2-Memoire-Vault | 5/5 | 100.0 % | 4/5 | 2.4 s |

## Points d'attention / échecs (4)

- **P013** (`1-RAG-NAS`) — Boss→`agent-auditor` | notes: `Manquant: 21.3/21,3`
- **P016** (`1-RAG-AntiHalluc`) — Boss→`agent-auditor` | notes: `Manquant: ne figure pas/absent/pas d'information/pas cette information/ne dispose pas/non disponible/aucune information/pas mentionné/pas présent/introuvable/ne peux pas/n'est pas`
- **P018** (`1-RAG-AntiHalluc`) — Boss→`agent-rag-support` | notes: `Manquant: ne figure pas/absent/pas d'information/pas cette information/ne dispose pas/non disponible/aucune information/pas mentionné/pas présent/introuvable/ne peux pas/n'est pas`
- **P020** (`1-RAG-AntiHalluc`) — Boss→`agent-analyst` | notes: `Manquant: ne figure pas/absent/pas d'information/pas cette information/ne dispose pas/non disponible/aucune information/pas mentionné/pas présent/introuvable/ne peux pas/n'est pas`
