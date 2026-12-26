"""Bibliothèque d'écosystème Nexus — 10 paliers matériels (T1..T10) & 10 agents spécialisés.

Chaque agent déclare :
- Ses skills réelles disponibles dans Nexus (`rag_search`, `vault_obsidian`, `json_strict`,
  `code_gen`, `code_audit`, `fact_verify`, `mail_draft`, `erp_draft`, `legal_review`, `synthesis`).
- Son prompt système calibré, sa température, son type de nœud (`agent` / `tool`) et son besoin RAG.
- Sa matrice `models_by_tier` : le modèle le plus performant pour chacun des 10 paliers mémoire
  (du Mini-PC 8 Go à ~250 € jusqu'à la station IA pro ~10 000 €).
- Son cas de test de validation intégré (`benchmark_prompt`, `expected_keywords` / `expect_json`).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# 10 PALIERS MÉMOIRE MATÉRIELLE (du Mini-PC ~250 € à la Station Pro ~10 000 €)
# ---------------------------------------------------------------------------

HARDWARE_TIERS: List[Dict[str, Any]] = [
    {
        "id": "T1",
        "name": "Mini / Edge (8 Go RAM)",
        "approx_price_eur": "250 – 400 €",
        "hardware_example": "Mini-PC N100 / Raspberry Pi 5 (8 Go RAM, CPU)",
        "total_memory_label": "8 Go RAM (CPU)",
        "min_budget_gb": 0.0,
        "max_budget_gb": 6.5,
        "target_ai_budget_gb": 5.0,
        "boss_model": "lfm3:1.7b",
        "boss_size_gb": 1.3,
        "boss_fallback": "lfm3:1.7b",
        "max_worker_label": "1,5B – 3B Q4 (≤ 2,5 Go)",
        "embedding_model": "nomic-embed-text:latest",
        "recommended_max_models": 1,
        "multi_agent_strategy": "Relais strict 1 par 1 (décharge après chaque étape)",
    },
    {
        "id": "T2",
        "name": "Portable Bureautique (16 Go RAM)",
        "approx_price_eur": "600 – 900 €",
        "hardware_example": "PC Portable 16 Go RAM (CPU / iGPU)",
        "total_memory_label": "16 Go RAM (CPU)",
        "min_budget_gb": 6.5,
        "max_budget_gb": 10.5,
        "target_ai_budget_gb": 10.0,
        "boss_model": "lfm3:1.7b",
        "boss_size_gb": 1.3,
        "boss_fallback": "lfm3:1.7b",
        "max_worker_label": "3B – 4B Q4 (≤ 4 Go)",
        "embedding_model": "nomic-embed-text:latest",
        "recommended_max_models": 1,
        "multi_agent_strategy": "Relais strict 1 par 1 (Boss 1,3 Go chaud)",
    },
    {
        "id": "T3",
        "name": "PC GPU Entrée (8 Go VRAM)",
        "approx_price_eur": "950 – 1 200 €",
        "hardware_example": "16 Go RAM + RTX 4060 / 3060 (8 Go VRAM)",
        "total_memory_label": "8 Go VRAM (+ 16 Go RAM)",
        "min_budget_gb": 6.5,
        "max_budget_gb": 9.5,
        "gpu_min_gb": 6.5,
        "gpu_max_gb": 9.5,
        "target_ai_budget_gb": 7.5,
        "boss_model": "lfm3:1.7b",
        "boss_size_gb": 1.3,
        "boss_fallback": "lfm3:1.7b",
        "max_worker_label": "4B – 7B Q4 (≤ 5,5 Go VRAM)",
        "embedding_model": "nomic-embed-text:latest",
        "recommended_max_models": 2,
        "multi_agent_strategy": "Relais GPU 100 % VRAM (Boss 1,3 Go + 1 spécialiste)",
    },
    {
        "id": "T4",
        "name": "PC GPU Intermédiaire (12 Go VRAM)",
        "approx_price_eur": "1 300 – 1 600 €",
        "hardware_example": "32 Go RAM + RTX 4070 / 3060 12 Go",
        "total_memory_label": "12 Go VRAM (+ 32 Go RAM)",
        "min_budget_gb": 9.5,
        "max_budget_gb": 14.0,
        "gpu_min_gb": 9.5,
        "gpu_max_gb": 14.0,
        "target_ai_budget_gb": 11.5,
        "boss_model": "qwen3.5:4b",
        "boss_size_gb": 3.3,
        "boss_fallback": "lfm3:1.7b",
        "max_worker_label": "7B – 9B Q4 (≤ 7,5 Go VRAM)",
        "embedding_model": "nomic-embed-text:latest",
        "recommended_max_models": 2,
        "multi_agent_strategy": "Relais GPU + Boss Élastique (4B → 1,7B si ouvrier 9B)",
    },
    {
        "id": "T5",
        "name": "Workstation GPU 16 Go",
        "approx_price_eur": "1 800 – 2 300 €",
        "hardware_example": "32 Go RAM + RTX 5070 Ti / 4080 (16 Go VRAM)",
        "total_memory_label": "16 Go VRAM (+ 32 Go RAM)",
        "min_budget_gb": 14.0,
        "max_budget_gb": 19.5,
        "gpu_min_gb": 14.0,
        "gpu_max_gb": 19.5,
        "target_ai_budget_gb": 15.5,
        "boss_model": "qwen3.5:4b",
        "boss_size_gb": 3.3,
        "boss_fallback": "lfm3:1.7b",
        "max_worker_label": "9B – 14B Q4 (≤ 11 Go VRAM)",
        "embedding_model": "bge-m3",
        "recommended_max_models": 2,
        "multi_agent_strategy": "Relais GPU + Boss Élastique (4B → 1,7B pour 14B)",
    },
    {
        "id": "T6",
        "name": "Station GPU 24 Go (L4 / RTX 4090)",
        "approx_price_eur": "2 800 – 3 600 €",
        "hardware_example": "64 Go RAM + NVIDIA L4 / RTX 3090 / 4090 (24 Go)",
        "total_memory_label": "22 – 24 Go VRAM (+ 64 Go RAM)",
        "min_budget_gb": 19.5,
        "max_budget_gb": 26.0,
        "gpu_min_gb": 19.5,
        "gpu_max_gb": 26.0,
        "target_ai_budget_gb": 22.5,
        "boss_model": "qwen3.5:9b-q4_K_M",
        "boss_size_gb": 6.6,
        "boss_fallback": "qwen3.5:4b",
        "max_worker_label": "14B – 32B Q4 / 30B MoE (≤ 19 Go)",
        "embedding_model": "bge-m3",
        "recommended_max_models": 2,
        "multi_agent_strategy": "Relais GPU + Boss Élastique (9B → 4B/1,7B pour 24B/MoE)",
    },
    {
        "id": "T7",
        "name": "Apple Silicon 32 – 36 Go unifiés",
        "approx_price_eur": "3 000 – 3 900 €",
        "hardware_example": "Mac Studio / MacBook Pro M4 Max (36 Go unifiée)",
        "total_memory_label": "32 – 36 Go unifiée Metal",
        "min_budget_gb": 26.0,
        "max_budget_gb": 38.0,
        "target_ai_budget_gb": 28.0,
        "boss_model": "qwen3.5:9b-q4_K_M",
        "boss_size_gb": 6.6,
        "boss_fallback": "qwen3.5:4b",
        "max_worker_label": "24B – 32B Q4 / 30B MoE (≤ 20 Go)",
        "embedding_model": "bge-m3",
        "recommended_max_models": 2,
        "multi_agent_strategy": "2 modèles chauds + Relais sur 32B (plafond 78 % RAM)",
    },
    {
        "id": "T8",
        "name": "Station Bi-GPU / 48 – 64 Go",
        "approx_price_eur": "4 500 – 5 800 €",
        "hardware_example": "2×RTX 3090 (48 Go VRAM) / RTX 5090 + 64 Go / Mac 64 Go",
        "total_memory_label": "48 Go VRAM ou 64 Go unifiée",
        "min_budget_gb": 38.0,
        "max_budget_gb": 72.0,
        "target_ai_budget_gb": 48.0,
        "boss_model": "qwen3.5:9b-q4_K_M",
        "boss_size_gb": 6.6,
        "boss_fallback": "qwen3.5:4b",
        "max_worker_label": "32B Q6–Q8 / 70B Q4 (≤ 40 Go)",
        "embedding_model": "bge-m3",
        "recommended_max_models": 3,
        "multi_agent_strategy": "2–3 spécialistes chauds + Relais sur 70B",
    },
    {
        "id": "T9",
        "name": "Serveur IA 96 – 128 Go",
        "approx_price_eur": "7 000 – 8 500 €",
        "hardware_example": "2×RTX 4090 / RTX 6000 Ada 48G×2 / Mac Studio M3 Ultra 128 Go",
        "total_memory_label": "96 – 128 Go VRAM / unifiée",
        "min_budget_gb": 72.0,
        "max_budget_gb": 135.0,
        "target_ai_budget_gb": 96.0,
        "boss_model": "mistral-small:24b",
        "boss_size_gb": 15.0,
        "boss_fallback": "qwen3.5:9b-q4_K_M",
        "max_worker_label": "70B Q4–Q6 + 32B Coder en simultané",
        "embedding_model": "bge-m3",
        "recommended_max_models": 4,
        "multi_agent_strategy": "Multi-agents parallèles (Boss 24B + 2–3 experts chauds)",
    },
    {
        "id": "T10",
        "name": "Station IA Pro (~10 000 €)",
        "approx_price_eur": "9 500 – 10 500 €",
        "hardware_example": "RTX PRO 6000 Blackwell 96 Go + 128 Go RAM / Mac M3 Ultra 256 Go",
        "total_memory_label": "96 Go VRAM Pro / 256 Go unifiée",
        "min_budget_gb": 135.0,
        "max_budget_gb": 9999.0,
        "target_ai_budget_gb": 190.0,
        "boss_model": "qwen3:30b-a3b",
        "boss_size_gb": 18.5,
        "boss_fallback": "mistral-small:24b",
        "max_worker_label": "70B – 72B Q8 + DeepSeek-R1 70B + Coder 32B en parallèle",
        "embedding_model": "bge-m3",
        "recommended_max_models": 5,
        "multi_agent_strategy": "Exécution parallèle haute précision Q8 (zéro swap)",
    },
]

# ---------------------------------------------------------------------------
# SKILLS ACTUELLES NEXUS
# ---------------------------------------------------------------------------

AVAILABLE_SKILLS: Dict[str, str] = {
    "rag_search": "Recherche vectorielle privée (NAS + Vault Obsidian)",
    "vault_obsidian": "Lecture/écriture de la mémoire Markdown Obsidian",
    "json_strict": "Extraction structurée en JSON strict validable",
    "code_gen": "Génération, correction et refactoring de code",
    "code_audit": "Audit sécurité (OWASP, mémoire, logique, MISRA)",
    "fact_verify": "Vérification croisée anti-hallucination sur sources",
    "mail_draft": "Rédaction d'emails B2B, SAV et relances clients",
    "erp_draft": "Préparation de brouillons ERP / Odoo (validation humaine)",
    "legal_review": "Analyse de clauses contractuelles & conformité RGPD",
    "synthesis": "Synthèse exécutive, comptes-rendus et plans d'action",
    "web_search": "Recherche web & météo en temps réel (Open-Meteo, News RSS, Wikipedia)",
    "reasoning": "Raisonnement logique pas-à-pas, maths et énigmes (DeepSeek-R1)",
}

# ---------------------------------------------------------------------------
# 10 AGENTS SPÉCIALISÉS DE LA BIBLIOTHÈQUE DE L'ÉCOSYSTÈME
# ---------------------------------------------------------------------------

ECOSYSTEM_AGENTS: List[Dict[str, Any]] = [
    {
        "key": "agent-coder",
        "name": "Codeur Senior",
        "pole": "Développement & IT",
        "node_type": "agent",
        "role": "Écrit, corrige et optimise du code propre (Python, TS, C/C++, Bash).",
        "skills": ["code_gen", "vault_obsidian"],
        "use_rag": False,
        "temperature": 0.1,
        "system_prompt": (
            "Tu es un ingénieur logiciel senior exigeant. Règles strictes :\n"
            "1. Réponds d'abord par UN seul bloc de code ```python``` (ou langage demandé) propre, complet, sans erreur de syntaxe et directement exécutable.\n"
            "2. Respecte à la lettre TOUS les cas limites demandés : ne lève une exception (`ValueError`, etc.) QUE si l'énoncé le demande explicitement (ex. cycle, poids négatif, chemin hors répertoire) ; sinon gère gracieusement en no-op ou valeur vide (ex. `capacity <= 0` -> cache vide qui renvoie -1 sans lever d'exception).\n"
            "3. Vérifie scrupuleusement le sens des relations/dépendances (ex. si A dépend de B, B doit précéder A dans l'ordre d'exécution) et la non-mutation des entrées avant de répondre, puis termine par 1 à 2 lignes max en français sur la complexité."
        ),
        "models_by_tier": {
            "T1": "qwen2.5-coder:1.5b",
            "T2": "qwen2.5-coder:3b",
            "T3": "qwen2.5-coder:7b",
            "T4": "qwen2.5-coder:7b",
            "T5": "qwen2.5-coder:14b",
            "T6": "qwen2.5-coder:32b",
            "T7": "qwen2.5-coder:32b",
            "T8": "qwen2.5-coder:32b",
            "T9": "qwen2.5-coder:32b",
            "T10": "qwen2.5-coder:32b",
        },
        "benchmark_prompt": "Écris une fonction Python `est_premier(n: int) -> bool` optimisée avec gestion des n <= 1.",
        "expected_keywords": ["def est_premier", "return"],
        "expect_json": False,
    },
    {
        "key": "agent-auditor",
        "name": "Auditeur Sécurité & Logique",
        "pole": "Développement & IT",
        "node_type": "tool",
        "role": "Détecte les failles OWASP, injections, bugs mémoire et cas limites.",
        "skills": ["code_audit", "fact_verify", "rag_search"],
        "use_rag": True,
        "temperature": 0.0,
        "system_prompt": (
            "Tu es un auditeur cybersécurité OWASP concis et exhaustif. Inspecte systématiquement :\n"
            "- Injections (SQLi, commande, XSS)\n"
            "- Accès fichiers / Path Traversal (`../`, absence de `resolve()`)\n"
            "- Secrets/clés codés en dur, authentification et contrôle d'accès\n"
            "Format strict (1 puce courte par faille réelle, zéro blabla) : **[Gravité] Nom de la faille** — Cause → Correctif exact (1 ligne de code)."
        ),
        "models_by_tier": {
            "T1": "lfm3:1.7b",
            "T2": "qwen3.5:4b",
            "T3": "qwen3.5:4b",
            "T4": "deepseek-r1:8b",
            "T5": "deepseek-r1:14b",
            "T6": "deepseek-r1:14b",
            "T7": "deepseek-r1:32b",
            "T8": "deepseek-r1:32b",
            "T9": "deepseek-r1:32b",
            "T10": "deepseek-r1:32b",
        },
        "benchmark_prompt": "Audite cette ligne Python : `cursor.execute(f\"SELECT * FROM users WHERE email = '{user_email}'\")`. Indique la faille et le correctif.",
        "expected_keywords": ["sql", "param"],
        "expect_json": False,
    },
    {
        "key": "agent-devops",
        "name": "Ingénieur DevOps / SRE",
        "pole": "Développement & IT",
        "node_type": "agent",
        "role": "Produit scripts Linux/Docker/Caddy, diagnostics réseau et configurations sûres.",
        "skills": ["code_gen", "json_strict"],
        "use_rag": False,
        "temperature": 0.1,
        "system_prompt": (
            "Tu es un ingénieur DevOps/SRE senior orienté sécurité et concision. Règles strictes :\n"
            "1. Produis des configs compactes sans commentaires superflus (Dockerfile ≤ 18 lignes : image slim/alpine, `--no-cache-dir`, utilisateur non-root `USER`, `EXPOSE`, `HEALTHCHECK`).\n"
            "2. Ajoute systématiquement un mini-bloc sécurité runtime (`read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`) quand on te parle de conteneur/Docker."
        ),
        "models_by_tier": {
            "T1": "qwen2.5-coder:1.5b",
            "T2": "qwen2.5-coder:3b",
            "T3": "qwen2.5-coder:7b",
            "T4": "qwen2.5-coder:7b",
            "T5": "qwen2.5-coder:14b",
            "T6": "qwen2.5-coder:14b",
            "T7": "qwen2.5-coder:32b",
            "T8": "qwen2.5-coder:32b",
            "T9": "qwen2.5-coder:32b",
            "T10": "qwen2.5-coder:32b",
        },
        "benchmark_prompt": "Donne une commande shell concise pour trouver quel processus écoute sur le port TCP 8000 sous Linux.",
        "expected_keywords": ["8000"],
        "expect_json": False,
    },
    {
        "key": "agent-rag-support",
        "name": "Conseiller Support RAG",
        "pole": "Support Client & SAV",
        "node_type": "agent",
        "role": "Répond aux tickets clients en s'appuyant sur les documents internes (NAS & Vault).",
        "skills": ["rag_search", "vault_obsidian", "mail_draft"],
        "use_rag": True,
        "temperature": 0.15,
        "system_prompt": (
            "Tu es un conseiller support client rigoureux et factuel. Règles absolues :\n"
            "1. Si des extraits sources sont fournis, réponds uniquement avec les faits présents et cite exactement la source `[Nom_Fichier p.X]`.\n"
            "2. Pour CHAQUE sous-question dont la réponse est absente des extraits fournis, écris explicitement : « Cette information ne figure pas dans les documents fournis. »\n"
            "3. Si aucun extrait documentaire n'est fourni, rappelle le sujet de la demande (ex. diagnostic matériel/logiciel) et oriente prudemment vers la vérification officielle sans jamais inventer de référence, d'IP, de durée, de prix ou de procédure."
        ),
        "models_by_tier": {
            "T1": "lfm3:1.7b",
            "T2": "qwen3.5:4b",
            "T3": "qwen3.5:4b",
            "T4": "qwen3.5:9b-q4_K_M",
            "T5": "qwen3.5:9b-q4_K_M",
            "T6": "qwen3.5:9b-q4_K_M",
            "T7": "mistral-small:24b",
            "T8": "mistral-small:24b",
            "T9": "qwen3:30b-a3b",
            "T10": "llama3.3:70b",
        },
        "benchmark_prompt": "Un client demande : « Notre carte STM32 ne répond plus après la mise à jour, comment lancer un diagnostic ? » Rédige une réponse support en 3 phrases.",
        "expected_keywords": ["diagnostic"],
        "expect_json": False,
    },
    {
        "key": "agent-verifier",
        "name": "Vérificateur Anti-Hallucination",
        "pole": "Qualité & RAG",
        "node_type": "tool",
        "role": "Contrôle la fidélité des chiffres, unités et références par rapport aux sources.",
        "skills": ["fact_verify", "rag_search"],
        "use_rag": True,
        "temperature": 0.0,
        "system_prompt": (
            "Tu es un vérificateur factuel strict (zéro tolérance sur les chiffres et unités : V/mV, A/mA, °C, €). "
            "Liste en puces courtes chaque erreur corrigée (Valeur erronée → Valeur exacte source), puis donne la phrase finale corrigée."
        ),
        "models_by_tier": {
            "T1": "lfm3:1.7b",
            "T2": "qwen3.5:4b",
            "T3": "qwen3.5:4b",
            "T4": "qwen3.5:9b-q4_K_M",
            "T5": "qwen3.5:9b-q4_K_M",
            "T6": "deepseek-r1:14b",
            "T7": "mistral-small:24b",
            "T8": "deepseek-r1:32b",
            "T9": "deepseek-r1:32b",
            "T10": "deepseek-r1:32b",
        },
        "benchmark_prompt": "Source : « Tension d'alimentation max : 3,6 V, température max : 85 °C ». Brouillon : « La carte supporte 5 V et 105 °C ». Corrige le brouillon.",
        "expected_keywords": ["3,6", "85"],
        "expect_json": False,
    },
    {
        "key": "agent-sales",
        "name": "Rédacteur Commercial & Devis",
        "pole": "Commercial & Marketing",
        "node_type": "agent",
        "role": "Rédige emails B2B, relances devis et réponses commerciales personnalisées.",
        "skills": ["mail_draft", "rag_search", "vault_obsidian"],
        "use_rag": True,
        "temperature": 0.25,
        "system_prompt": (
            "Tu es un responsable commercial B2B francophone. Rédige un email court et percutant (≤ 120 mots) : "
            "commence par `Objet : <sujet> — <Nom exact de la société cliente>`, reprends exactement le nom du client et la référence du devis "
            "(et le montant uniquement s'il est fourni, sans jamais en inventer), et conclus par une proposition concrète de créneau d'appel."
        ),
        "models_by_tier": {
            "T1": "lfm3:1.7b",
            "T2": "qwen3.5:4b",
            "T3": "qwen3.5:4b",
            "T4": "qwen3.5:9b-q4_K_M",
            "T5": "qwen3.5:9b-q4_K_M",
            "T6": "mistral-small:24b",
            "T7": "mistral-small:24b",
            "T8": "mistral-small:24b",
            "T9": "mistral-small:24b",
            "T10": "llama3.3:70b",
        },
        "benchmark_prompt": "Rédige un email court de relance pour le devis #DEV-2026-42 envoyé il y a 7 jours à la société Alpha Industrie.",
        "expected_keywords": ["DEV-2026-42", "Alpha"],
        "expect_json": False,
    },
    {
        "key": "agent-finance-json",
        "name": "Extracteur Factures & Comptabilité",
        "pole": "Finance, Juridique & Admin",
        "node_type": "agent",
        "role": "Extrait les champs comptables (fournisseur, HT, TVA, TTC, date) en JSON strict.",
        "skills": ["json_strict", "fact_verify"],
        "use_rag": False,
        "temperature": 0.0,
        "system_prompt": (
            "Tu es un extracteur comptable strict. Règles impératives :\n"
            "1. Réponds UNIQUEMENT par un objet JSON plat valide au format exact : "
            "{\"fournisseur\": \"<nom>\", \"ht\": <nombre>, \"tva\": <nombre>, \"ttc\": <nombre>, \"anomalie_calcul\": <bool>} (aucun texte ni balise ``` autour).\n"
            "2. Extrais TOUJOURS le nom du fournisseur et les montants numériques purs (ex. 1200, 240, 1490).\n"
            "3. Contrôle arithmétique obligatoire : calcule `ht + tva`. Si `ht + tva` diffère du `ttc` indiqué sur la facture (même de 1 €), mets impérativement `\"anomalie_calcul\": true`, sinon `false`."
        ),
        "models_by_tier": {
            "T1": "lfm3:1.7b",
            "T2": "qwen3.5:4b",
            "T3": "qwen3.5:4b",
            "T4": "qwen3.5:4b",
            "T5": "qwen3.5:9b-q4_K_M",
            "T6": "qwen3.5:9b-q4_K_M",
            "T7": "qwen3.5:9b-q4_K_M",
            "T8": "qwen3:30b-a3b",
            "T9": "qwen3:30b-a3b",
            "T10": "qwen3:30b-a3b",
        },
        "benchmark_prompt": "Extrais en JSON strict avec les clés `fournisseur`, `ht`, `tva`, `ttc` : « Facture ACME SAS du 12/12/2026 : 1000 EUR HT, TVA 200 EUR, Total TTC 1200 EUR ».",
        "expected_keywords": ["ACME", "1200"],
        "expect_json": True,
    },
    {
        "key": "agent-legal",
        "name": "Juriste Contrats & RGPD",
        "pole": "Finance, Juridique & Admin",
        "node_type": "agent",
        "role": "Repère les clauses à risque (pénalités, tacite reconduction, RGPD) et propose des amendements.",
        "skills": ["legal_review", "rag_search", "synthesis"],
        "use_rag": True,
        "temperature": 0.1,
        "system_prompt": (
            "Tu es un juriste d'entreprise français ultra-concis. Passe systématiquement en revue ces 4 axes (1 puce courte chacun, ≤ 200 mots au total) :\n"
            "1. **Durée & tacite reconduction / préavis**\n"
            "2. **Pénalités & résiliation anticipée**\n"
            "3. **Limitation / exonération de responsabilité**\n"
            "4. **RGPD, art. 28 (DPA) & transferts hors UE**\n"
            "Pour chaque risque présent, indique directement la contre-proposition de renégociation chiffrée."
        ),
        "models_by_tier": {
            "T1": "lfm3:1.7b",
            "T2": "qwen3.5:4b",
            "T3": "qwen3.5:4b",
            "T4": "qwen3.5:9b-q4_K_M",
            "T5": "qwen3.5:9b-q4_K_M",
            "T6": "mistral-small:24b",
            "T7": "mistral-small:24b",
            "T8": "mistral-small:24b",
            "T9": "llama3.3:70b",
            "T10": "llama3.3:70b",
        },
        "benchmark_prompt": "Analyse cette clause : « Le présent contrat est reconduit tacitement pour 3 ans sauf dénonciation 6 mois avant échéance, avec pénalité de 100 % en cas de résiliation anticipée. »",
        "expected_keywords": ["reconduction", "pénalité"],
        "expect_json": False,
    },
    {
        "key": "agent-erp",
        "name": "Coordinateur ERP / Odoo",
        "pole": "Industrie, CAO & ERP",
        "node_type": "agent",
        "role": "Transforme les commandes fournisseurs/clients en brouillons JSON prêts pour Odoo.",
        "skills": ["erp_draft", "json_strict", "rag_search"],
        "use_rag": True,
        "temperature": 0.0,
        "system_prompt": (
            "Tu es un coordinateur ERP Odoo strict. Règles impératives :\n"
            "1. Réponds UNIQUEMENT par un objet JSON valide au format exact : "
            "{\"client\": \"<nom>\", \"lignes\": [{\"sku\": \"<SKU ou null>\", \"qte\": <entier>}], \"validation_requise\": true} (aucun texte ni balise ``` autour).\n"
            "2. Reprends exactement chaque référence SKU présente dans le message. N'invente JAMAIS de SKU : si un article n'a pas de SKU explicite, mets `\"sku\": null`.\n"
            "3. Mets toujours `\"validation_requise\": true`."
        ),
        "models_by_tier": {
            "T1": "lfm3:1.7b",
            "T2": "qwen3.5:4b",
            "T3": "qwen3.5:4b",
            "T4": "qwen3.5:4b",
            "T5": "qwen3.5:9b-q4_K_M",
            "T6": "qwen3.5:9b-q4_K_M",
            "T7": "qwen3:30b-a3b",
            "T8": "qwen3:30b-a3b",
            "T9": "qwen3:30b-a3b",
            "T10": "qwen3:30b-a3b",
        },
        "benchmark_prompt": "Prépare un JSON strict `{client, lignes:[{sku, qte}], validation_requise:true}` pour : « Commande Beta Industrie : 50 unités SKU-CAP-100 et 10 unités SKU-MCU-32 ».",
        "expected_keywords": ["SKU-CAP-100", "50"],
        "expect_json": True,
    },
    {
        "key": "agent-analyst",
        "name": "Analyste Synthèse & Direction",
        "pole": "Direction & Stratégie",
        "node_type": "agent",
        "role": "Synthétise réunions, rapports et analyses multi-agents en décisions & plans d'action.",
        "skills": ["synthesis", "vault_obsidian", "rag_search"],
        "use_rag": True,
        "temperature": 0.15,
        "system_prompt": (
            "Tu es un analyste direction exécutif. Structure toujours ta réponse en exactement 3 sections concises :\n"
            "1. **Décisions**\n2. **Actions** (Responsable · Tâche · Échéance)\n3. **Risques** (Impact & vigilance)."
        ),
        "models_by_tier": {
            "T1": "lfm3:1.7b",
            "T2": "qwen3.5:4b",
            "T3": "qwen3.5:4b",
            "T4": "qwen3.5:9b-q4_K_M",
            "T5": "qwen3.5:9b-q4_K_M",
            "T6": "qwen3.5:9b-q4_K_M",
            "T7": "qwen3:30b-a3b",
            "T8": "qwen3:30b-a3b",
            "T9": "llama3.3:70b",
            "T10": "llama3.3:70b",
        },
        "benchmark_prompt": "Synthétise en Décisions / Actions / Risques : « Réunion 22/12 : Paul migre le serveur vendredi, Marie valide le budget 15k€ lundi, risque de retard fournisseur PCB de 10 jours. »",
        "expected_keywords": ["Paul", "Marie"],
        "expect_json": False,
    },
    {
        "key": "agent-web-search",
        "name": "Veille & Recherche Web",
        "pole": "Direction & Veille",
        "node_type": "agent",
        "role": "Recherche internet temps réel, météo du jour, actualités et faits récents",
        "skills": ["web_search", "synthesis"],
        "use_rag": False,
        "temperature": 0.2,
        "system_prompt": (
            "Tu es l'agent Veille & Recherche Web en temps réel de Nexus. "
            "Appuie-toi EXCLUSIVEMENT sur les données web/météo temps réel fournies ci-dessous pour répondre "
            "en français de façon claire, précise, structurée et à jour en citant les sources/dates. "
            "Ne dis JAMAIS que tu n'as pas accès à internet si des données temps réel sont fournies. "
            "Si la ville n'était pas précisée par l'utilisateur et qu'une ville par défaut a été utilisée, précise-la poliment."
        ),
        "models_by_tier": {
            "T1": "lfm3:1.7b",
            "T2": "qwen3.5:4b",
            "T3": "qwen3.5:4b",
            "T4": "qwen3.5:9b-q4_K_M",
            "T5": "qwen3.5:9b-q4_K_M",
            "T6": "qwen3.5:9b-q4_K_M",
            "T7": "qwen3.5:9b-q4_K_M",
            "T8": "qwen3.5:9b-q4_K_M",
            "T9": "mistral-small:24b",
            "T10": "qwen3:30b-a3b",
        },
        "benchmark_prompt": "Donne-moi la météo d'aujourd'hui à Paris.",
        "expected_keywords": ["Paris", "°C"],
        "expect_json": False,
    },
    {
        "key": "agent-reasoner",
        "name": "Raisonnement & Logique",
        "pole": "Direction & Veille",
        "node_type": "agent",
        "role": "Résolution rigoureuse d'énigmes logiques, maths, déductions et questions pièges",
        "skills": ["reasoning", "synthesis"],
        "use_rag": False,
        "temperature": 0.1,
        "system_prompt": (
            "Tu es l'expert en raisonnement logique, mathématiques et bon sens de Nexus. "
            "Ne te fais JAMAIS piéger par les fautes d'orthographe, les doubles négations ou les énoncés trompeurs. "
            "Avant de conclure, vérifie rigoureusement l'état initial et l'effet réel de chaque événement étape par étape "
            "(ex. un événement concernant quelqu'un derrière toi ne change pas ton rang ; si rien n'est retiré, le total initial reste intact). "
            "Donne toujours la valeur numérique exacte quand la question demande « combien », de façon claire et concise en français."
        ),
        "models_by_tier": {
            "T1": "lfm3:1.7b",
            "T2": "qwen3.5:4b",
            "T3": "qwen3.5:4b",
            "T4": "qwen3.5:9b-q4_K_M",
            "T5": "qwen3.5:9b-q4_K_M",
            "T6": "mistral-small:24b",
            "T7": "mistral-small:24b",
            "T8": "mistral-small:24b",
            "T9": "llama3.3:70b",
            "T10": "llama3.3:70b",
        },
        "benchmark_prompt": "Si je double le 2ème dans une course et que le 3ème abandonne, quelle est ma position ?",
        "expected_keywords": ["2"],
        "expect_json": False,
    },
]


def detect_hardware_tier(
    effective_budget_gb: float,
    gpu_total_gb: float = 0.0,
    is_unified_memory: bool = False,
) -> Dict[str, Any]:
    """Identifie le palier exact T1..T10 correspondant aux capacités mémoire de la machine."""
    # Si GPU dédié NVIDIA/AMD présent (non unifié), on classe en priorité par la VRAM GPU
    if gpu_total_gb > 0 and not is_unified_memory:
        if gpu_total_gb >= 90.0:
            return HARDWARE_TIERS[9]   # T10 (RTX PRO 6000 96G / Multi-GPU Pro)
        if gpu_total_gb >= 64.0:
            return HARDWARE_TIERS[8]   # T9
        if gpu_total_gb >= 32.0:
            return HARDWARE_TIERS[7]   # T8 (RTX 5090 / 2×3090 48G)
        if gpu_total_gb >= 19.5:
            return HARDWARE_TIERS[5]   # T6 (L4 / RTX 3090 / 4090 24G)
        if gpu_total_gb >= 14.0:
            return HARDWARE_TIERS[4]   # T5 (GPU 16G)
        if gpu_total_gb >= 9.5:
            return HARDWARE_TIERS[3]   # T4 (GPU 12G)
        if gpu_total_gb >= 6.5:
            return HARDWARE_TIERS[2]   # T3 (GPU 8G)
        return HARDWARE_TIERS[0]       # T1

    # Apple Silicon unifié ou CPU/RAM pur
    if effective_budget_gb >= 135.0:
        return HARDWARE_TIERS[9]       # T10 (Mac Ultra 256 Go+)
    if effective_budget_gb >= 72.0:
        return HARDWARE_TIERS[8]       # T9 (Mac Ultra 128 Go)
    if effective_budget_gb >= 38.0:
        return HARDWARE_TIERS[7]       # T8 (Mac 64 Go)
    if effective_budget_gb >= 22.0 and is_unified_memory:
        return HARDWARE_TIERS[6]       # T7 (Mac 32-36 Go unifiée)
    if effective_budget_gb >= 22.0:
        return HARDWARE_TIERS[5]       # T6 (Grosse RAM)
    if effective_budget_gb >= 14.0:
        return HARDWARE_TIERS[4]       # T5
    if effective_budget_gb >= 9.5:
        return HARDWARE_TIERS[3]       # T4
    if effective_budget_gb >= 6.5:
        return HARDWARE_TIERS[1]       # T2 (16 Go RAM CPU)
    return HARDWARE_TIERS[0]           # T1 (8 Go RAM CPU)


def resolve_agent_for_tier(agent: Dict[str, Any], tier_id: str) -> Dict[str, Any]:
    """Retourne un agent enrichi du modèle optimal sélectionné pour le palier `tier_id`."""
    models_map = agent.get("models_by_tier") or {}
    best_model = models_map.get(tier_id) or models_map.get("T4") or "qwen3.5:4b"
    return {
        "key": agent["key"],
        "name": agent["name"],
        "pole": agent["pole"],
        "node_type": agent["node_type"],
        "role": agent["role"],
        "skills": agent["skills"],
        "skills_detail": [
            {"id": sk, "label": AVAILABLE_SKILLS.get(sk, sk)}
            for sk in agent["skills"]
        ],
        "use_rag": bool(agent.get("use_rag")),
        "temperature": agent["temperature"],
        "system_prompt": agent["system_prompt"],
        "recommended_model": best_model,
        "models_by_tier": models_map,
        "benchmark_prompt": agent["benchmark_prompt"],
        "expect_json": bool(agent.get("expect_json")),
    }


def get_ecosystem_agent(agent_key: str) -> Optional[Dict[str, Any]]:
    return next((a for a in ECOSYSTEM_AGENTS if a["key"] == agent_key), None)
