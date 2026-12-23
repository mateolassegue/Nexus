# Nexus — Rapport d'Endurance 100 Prompts + Mémoire (T6)

- **Palier testé** : `T6` (Boss `qwen3.5:9b-q4_K_M`)
- **Progression** : **25 / 100** prompts (`P025`)
- **Taux de réussite global** : **25/25 (100.0 %)**
- **Précision routage Boss** : **24/25 (96.0 %)**
- **Latence médiane (P50) / P95** : **2.8 s / 24.0 s**
- **Pic VRAM mesuré** : **9794 MiB**

## Résultats par bloc

| Bloc | Réussite | Taux | Routage Boss | Latence médiane |
| :--- | :---: | :---: | :---: | :---: |
| 1-RAG-NAS | 15/15 | 100.0 % | 14/15 | 3.4 s |
| 1-RAG-AntiHalluc | 5/5 | 100.0 % | 5/5 | 1.2 s |
| 2-Memoire-Vault | 5/5 | 100.0 % | 5/5 | 2.0 s |

## Points d'attention

Aucun échec sur l'ensemble des prompts exécutés !
