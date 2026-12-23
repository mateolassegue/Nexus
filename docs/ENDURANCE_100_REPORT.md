# Nexus — Rapport d'Endurance 100 Prompts + Mémoire (T6)

- **Palier testé** : `T6` (Boss `qwen3.5:9b-q4_K_M`)
- **Progression** : **50 / 100** prompts (`P050`)
- **Taux de réussite global** : **50/50 (100.0 %)**
- **Précision routage Boss** : **49/50 (98.0 %)**
- **Latence médiane (P50) / P95** : **3.2 s / 49.0 s**
- **Pic VRAM mesuré** : **14996 MiB**

## Résultats par bloc

| Bloc | Réussite | Taux | Routage Boss | Latence médiane |
| :--- | :---: | :---: | :---: | :---: |
| 1-RAG-NAS | 15/15 | 100.0 % | 14/15 | 3.4 s |
| 1-RAG-AntiHalluc | 5/5 | 100.0 % | 5/5 | 1.2 s |
| 2-Memoire-Vault | 10/10 | 100.0 % | 10/10 | 2.2 s |
| 2-Memoire-Live | 10/10 | 100.0 % | 10/10 | 2.9 s |
| 3-MultiTours | 10/10 | 100.0 % | 10/10 | 34.3 s |

## Points d'attention

Aucun échec sur l'ensemble des prompts exécutés !
