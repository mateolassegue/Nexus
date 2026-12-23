# Nexus — Rapport d'Endurance 100 Prompts + Mémoire (T6)

- **Palier testé** : `T6` (Boss `qwen3.5:9b-q4_K_M`)
- **Progression** : **50 / 100** prompts (`P050`)
- **Taux de réussite global** : **44/50 (88.0 %)**
- **Précision routage Boss** : **44/50 (88.0 %)**
- **Latence médiane (P50) / P95** : **5.8 s / 49.2 s**
- **Pic VRAM mesuré** : **14988 MiB**

## Résultats par bloc

| Bloc | Réussite | Taux | Routage Boss | Latence médiane |
| :--- | :---: | :---: | :---: | :---: |
| 1-RAG-NAS | 14/15 | 93.3 % | 12/15 | 3.7 s |
| 1-RAG-AntiHalluc | 2/5 | 40.0 % | 3/5 | 7.8 s |
| 2-Memoire-Vault | 8/10 | 80.0 % | 9/10 | 3.4 s |
| 2-Memoire-Live | 10/10 | 100.0 % | 10/10 | 4.6 s |
| 3-MultiTours | 10/10 | 100.0 % | 10/10 | 26.1 s |

## Points d'attention / échecs (6)

- **P013** (`1-RAG-NAS`) — Boss→`agent-auditor` | notes: `Manquant: 21.3/21,3`
- **P016** (`1-RAG-AntiHalluc`) — Boss→`agent-auditor` | notes: `Manquant: ne figure pas/absent/pas d'information/pas cette information/ne dispose pas/non disponible/aucune information/pas mentionné/pas présent/introuvable/ne peux pas/n'est pas`
- **P018** (`1-RAG-AntiHalluc`) — Boss→`agent-rag-support` | notes: `Manquant: ne figure pas/absent/pas d'information/pas cette information/ne dispose pas/non disponible/aucune information/pas mentionné/pas présent/introuvable/ne peux pas/n'est pas`
- **P020** (`1-RAG-AntiHalluc`) — Boss→`agent-analyst` | notes: `Manquant: ne figure pas/absent/pas d'information/pas cette information/ne dispose pas/non disponible/aucune information/pas mentionné/pas présent/introuvable/ne peux pas/n'est pas`
- **P028** (`2-Memoire-Vault`) — Boss→`agent-rag-support` | notes: `Manquant: thomas/bernard, 4120`
- **P029** (`2-Memoire-Vault`) — Boss→`agent-rag-support` | notes: `Manquant: nadia/khelifi, 2`
