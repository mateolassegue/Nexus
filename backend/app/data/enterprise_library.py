"""Bibliothèque complète de modèles locaux et de chaînes d'agents d'entreprise Nexus.

Couvre tous les pôles métier d'une entreprise (IT/Dev, Commercial, Support/RAG,
Finance/Juridique, RH, Industrie/ERP, Multi-Agents MoE) avec profils RAM adaptés
notamment aux Mac Apple Silicon 32 Go (Metal / MLX / Ollama).
"""

from typing import Any, Dict, List, Optional

# Catalogue de modèles locaux pré-validés (GGUF / MLX / Safetensors)
MODEL_LIBRARY: List[Dict[str, Any]] = [
    {"id": "lfm3:1.7b", "role": "Orchestrateur / Fast-Path", "vram_gb": 1.3, "mac32_ok": True, "specialty": "routage, chat rapide"},
    {"id": "nomic-embed-text:latest", "role": "Embeddings RAG", "vram_gb": 0.4, "mac32_ok": True, "specialty": "recherche vectorielle Obsidian/NAS"},
    {"id": "bge-m3", "role": "Embeddings RAG multilingue", "vram_gb": 1.2, "mac32_ok": True, "specialty": "RAG dense + sparse FR/EN"},
    {"id": "qwen2.5-coder:3b", "role": "Code rapide", "vram_gb": 2.0, "mac32_ok": True, "specialty": "Python, JS, scripts, C"},
    {"id": "qwen3.5:4b", "role": "Assistant polyvalent", "vram_gb": 3.3, "mac32_ok": True, "specialty": "FR naturel, RAG, rédaction, JSON"},
    {"id": "qwen3.5:9b-q4_K_M", "role": "Raisonnement & Synthèse", "vram_gb": 6.6, "mac32_ok": True, "specialty": "contrats, appels d'offres, audit"},
    {"id": "qwen2.5-coder:14b", "role": "Développement avancé", "vram_gb": 9.5, "mac32_ok": True, "specialty": "architecture, refactoring, firmware"},
    {"id": "qwen2.5-coder:32b", "role": "Développement senior (32B)", "vram_gb": 18.5, "mac32_ok": True, "specialty": "algorithmes complexes, architecture, audit"},
    {"id": "qwen3:30b-a3b", "role": "MoE 30B (3B actifs)", "vram_gb": 18.5, "mac32_ok": True, "specialty": "multi-agents partagés Prefix Caching"},
    {"id": "mistral-small:24b", "role": "Français & Juridique", "vram_gb": 15.0, "mac32_ok": True, "specialty": "rédaction FR pro, conformité RGPD"},
    {"id": "deepseek-r1:14b", "role": "Audit critique & Logique", "vram_gb": 9.5, "mac32_ok": True, "specialty": "relecture croisée, vérif mathématiques"},
]

# Bibliothèque complète de chaînes d'agents d'entreprise (18 templates métier)
ENTERPRISE_CHAIN_TEMPLATES: List[Dict[str, Any]] = [
    # --- 1. DÉVELOPPEMENT & IT ---
    {
        "key": "dev-code",
        "pole": "Développement & IT",
        "name": "Chaîne Code & Debug Local",
        "keywords": ["code", "coder", "python", "dev", "développement", "script", "debug", "javascript", "typescript"],
        "description": "Génération, correction et explication de code propre en local.",
        "preferred_model": "qwen2.5-coder:3b",
        "agents": [
            ("Codeur Senior", "agent", "Génère et corrige du code propre.", "Tu es un ingénieur logiciel senior. Produis du code fiable, concis et directement exécutable.", 0.15),
            ("Relecteur Qualité", "tool", "Vérifie les bugs et la sécurité.", "Vérifie le code produit et livre uniquement la version finale corrigée et propre.", 0.1),
        ],
    },
    {
        "key": "dev-security-audit",
        "pole": "Développement & IT",
        "name": "Audit Sécurité & Code Review",
        "keywords": ["sécurité", "securite", "audit code", "vulnérabilité", "vulnerabilite", "pentest", "owasp", "firmware", "stm32"],
        "description": "Analyse de vulnérabilités, revue de code critique et recommandations correctives.",
        "preferred_model": "qwen2.5-coder:3b",
        "agents": [
            ("Analyseur Code", "agent", "Repère les failles OWASP et bugs mémoire.", "Tu es un auditeur cybersécurité. Liste uniquement les failles réelles et leur correctif.", 0.1),
            ("Rapport Sécurité", "tool", "Synthétise le plan d'action priorisé.", "Synthétise les risques critiques en un plan d'action clair.", 0.1),
        ],
    },
    {
        "key": "dev-devops",
        "pole": "Développement & IT",
        "name": "DevOps, Scripts & Infrastructure",
        "keywords": ["devops", "docker", "linux", "bash", "powershell", "serveur", "infra", "ci/cd", "déploiement"],
        "description": "Écriture de scripts d'automatisation, diagnostic serveur et configs Docker/Caddy.",
        "preferred_model": "qwen2.5-coder:3b",
        "agents": [
            ("Ingénieur SRE", "agent", "Rédige scripts et diagnostics infra.", "Tu es un ingénieur DevOps/SRE. Produis des commandes sûres et reproductibles.", 0.15),
        ],
    },
    # --- 2. SUPPORT CLIENT & SAV ---
    {
        "key": "support-rag",
        "pole": "Support Client & SAV",
        "name": "Support Client RAG 24/7",
        "keywords": ["support", "sav", "client", "ticket", "assistance", "helpdesk", "réponse client", "obsidian"],
        "description": "Réponses clients sourcées sur la Salle d'archives (Obsidian + Base Clients).",
        "preferred_model": "qwen3.5:4b",
        "use_rag": True,
        "agents": [
            ("Agent Support RAG", "agent", "Répond aux clients à partir de la mémoire Obsidian.", "Tu es un conseiller support client. Réponds avec précision et courtoisie en t'appuyant sur les fiches clients et procédures.", 0.2),
        ],
    },
    {
        "key": "support-triage",
        "pole": "Support Client & SAV",
        "name": "Tri & Escalade de Tickets",
        "keywords": ["tri", "triage", "escalade", "priorité", "incident", "panne"],
        "description": "Classe l'urgence des tickets, extrait le client et propose l'action d'escalade.",
        "preferred_model": "qwen3.5:4b",
        "use_rag": True,
        "agents": [
            ("Classifieur Urgence", "agent", "Évalue la criticité P1/P2/P3.", "Classe la demande (P1 critique, P2 haute, P3 normale) et extrais les faits clés en JSON.", 0.1),
            ("Rédacteur Réponse", "agent", "Prépare l'accusé de réception client.", "Rédige une réponse courte et rassurante pour le client.", 0.2),
        ],
    },
    # --- 3. COMMERCIAL & MARKETING ---
    {
        "key": "sales-emails",
        "pole": "Commercial & Marketing",
        "name": "Prospection & Mails Commerciaux",
        "keywords": ["mail", "email", "commercial", "vente", "prospection", "relance", "devis", "crm"],
        "description": "Rédaction d'emails personnalisés, relances devis et suivi CRM.",
        "preferred_model": "qwen3.5:4b",
        "use_rag": True,
        "agents": [
            ("Rédacteur Commercial", "agent", "Rédige des emails clairs et persuasifs.", "Tu es un responsable commercial B2B. Rédige des emails courts, professionnels et personnalisés.", 0.3),
        ],
    },
    {
        "key": "sales-rfp",
        "pole": "Commercial & Marketing",
        "name": "Réponse Appels d'Offres (RFP)",
        "keywords": ["appel d'offre", "appels d'offres", "rfp", "cahier des charges", "mémoire technique", "proposition"],
        "description": "Analyse de cahiers des charges et rédaction de mémoires techniques sourcés.",
        "preferred_model": "qwen3.5:9b-q4_K_M",
        "use_rag": True,
        "agents": [
            ("Analyste CCTP", "agent", "Extrait les exigences obligatoires.", "Identifie les exigences clés, délais et critères d'évaluation du cahier des charges.", 0.15),
            ("Rédacteur Mémoire", "agent", "Rédige la réponse technique structurée.", "Rédige une réponse claire, rassurante et structurée répondant point par point.", 0.25),
        ],
    },
    {
        "key": "marketing-content",
        "pole": "Commercial & Marketing",
        "name": "Contenu Marketing & SEO",
        "keywords": ["marketing", "seo", "linkedin", "post", "article", "communication", "réseaux sociaux"],
        "description": "Création de posts LinkedIn, fiches produits et articles optimisés.",
        "preferred_model": "qwen3.5:4b",
        "agents": [
            ("Stratège Contenu", "agent", "Rédige des contenus engageants et structurés.", "Tu es un responsable marketing B2B. Produis un contenu clair, percutant et prêt à publier.", 0.4),
        ],
    },
    # --- 4. FINANCE, JURIDIQUE & ADMIN ---
    {
        "key": "finance-invoices",
        "pole": "Finance, Juridique & Admin",
        "name": "Extraction Factures & Comptabilité",
        "keywords": ["facture", "factures", "compta", "comptabilité", "finance", "tva", "montant", "json", "extraction"],
        "description": "Extraction structurée en JSON (fournisseur, HT, TVA, TTC, date, IBAN) pour ERP.",
        "preferred_model": "qwen3.5:4b",
        "agents": [
            ("Extracteur Factures", "agent", "Extrait les champs comptables en JSON strict.", "Extrais uniquement les champs comptables demandés en JSON strict sans rien inventer.", 0.05),
        ],
    },
    {
        "key": "legal-contracts",
        "pole": "Finance, Juridique & Admin",
        "name": "Analyse Contrats & RGPD",
        "keywords": ["juridique", "contrat", "contrats", "rgpd", "clause", "cgv", "nda", "conformité", "légal"],
        "description": "Relecture de contrats, détection des clauses à risque et vérification RGPD.",
        "preferred_model": "qwen3.5:9b-q4_K_M",
        "use_rag": True,
        "agents": [
            ("Juriste Analyse", "agent", "Repère les clauses sensibles et obligations.", "Tu es un juriste d'entreprise. Identifie les clauses à risque, pénalités et points de vigilance RGPD.", 0.1),
            ("Synthèse Direction", "tool", "Résume les points à négocier.", "Résume en 5 points maximum les clauses à renégocier avant signature.", 0.1),
        ],
    },
    {
        "key": "admin-meetings",
        "pole": "Finance, Juridique & Admin",
        "name": "Comptes-Rendus & Synthèse Réunions",
        "keywords": ["réunion", "reunion", "compte-rendu", "compte rendu", "résumé", "resume", "synthèse", "synthese", "notes"],
        "description": "Transforme des notes brutes ou transcriptions en compte-rendu + liste d'actions.",
        "preferred_model": "qwen3.5:4b",
        "agents": [
            ("Secrétaire de Séance", "agent", "Structure décisions, responsables et échéances.", "Produis un compte-rendu structuré : Décisions, Actions (qui/quoi/quand), Points ouverts.", 0.15),
        ],
    },
    # --- 5. RESSOURCES HUMAINES ---
    {
        "key": "hr-recruitment",
        "pole": "Ressources Humaines",
        "name": "Recrutement, CV & Fiches de Poste",
        "keywords": ["rh", "recrutement", "cv", "candidat", "poste", "entretien", "onboarding", "ressources humaines"],
        "description": "Analyse de CV, rédaction de fiches de poste et grilles d'entretien structurées.",
        "preferred_model": "qwen3.5:4b",
        "agents": [
            ("Assistant RH", "agent", "Évalue l'adéquation profil/poste et rédige les annonces.", "Tu es un responsable RH. Sois objectif, structuré et factuel.", 0.2),
        ],
    },
    # --- 6. INDUSTRIE, CAO & ERP ---
    {
        "key": "indus-rag-datasheets",
        "pole": "Industrie, CAO & ERP",
        "name": "RAG Datasheets & Normes Techniques",
        "keywords": ["datasheet", "norme", "cem", "électronique", "electronique", "cao", "pcb", "bom", "nomenclature", "industrie"],
        "description": "Interrogation sourcée des datasheets, normes et nomenclatures privées.",
        "preferred_model": "qwen3.5:4b",
        "use_rag": True,
        "agents": [
            ("Ingénieur Documentation", "agent", "Répond avec les valeurs exactes des datasheets.", "Réponds uniquement à partir des datasheets et documents techniques fournis, en citant les valeurs exactes.", 0.1),
        ],
    },
    {
        "key": "indus-erp-odoo",
        "pole": "Industrie, CAO & ERP",
        "name": "Automatisation ERP (Odoo) & Stocks",
        "keywords": ["odoo", "erp", "stock", "commande", "logistique", "fournisseur", "supply chain"],
        "description": "Préparation de commandes, alertes stocks et synchronisation ERP avec validation humaine.",
        "preferred_model": "qwen3.5:4b",
        "use_rag": True,
        "agents": [
            ("Coordinateur ERP", "agent", "Structure les actions ERP avant validation.", "Prépare les données structurées pour l'ERP (Odoo) et indique clairement les actions à valider.", 0.1),
        ],
    },
    # --- 7. MULTI-AGENTS MoE (1 SEUL MODÈLE CHAUD) ---
    {
        "key": "moe-team",
        "pole": "Multi-Agents MoE",
        "name": "Équipe Multi-Agents MoE (1 modèle partagé)",
        "keywords": ["moe", "multi-agent", "multi agent", "plusieurs agents", "même modèle", "meme modele", "équipe", "equipe"],
        "description": "3 agents spécialisés (Analyste → Exécuteur → Contrôle) partageant 1 seul modèle chaud (Prefix Caching).",
        "preferred_model": "qwen3.5:9b-q4_K_M",
        "agents": [
            ("Analyste & Plan", "agent", "Décompose le problème en plan clair.", "Tu es un architecte senior. Établis un plan court et structuré.", 0.2),
            ("Exécuteur Expert", "agent", "Produit la réponse technique complète.", "Tu es un expert métier. Réalise la tâche avec précision.", 0.2),
            ("Contrôle Qualité", "tool", "Corrige et livre la réponse finale concise.", "Corrige toute imprécision et livre uniquement la réponse finale propre.", 0.1),
        ],
    },
    {
        "key": "parallel-dual",
        "pole": "Multi-Agents MoE",
        "name": "Analyse Parallèle (Agents simultanés)",
        "keywords": ["parallèle", "parallele", "simultané", "simultane", "simultanément", "simultanement", "en même temps"],
        "description": "2 agents travaillent simultanément (Technique + Risques/Business) puis un 3e fusionne leurs réponses.",
        "preferred_model": "qwen3.5:4b",
        "parallel": True,
        "agents": [
            ("Expert Technique", "agent", "Analyse l'angle technique en parallèle.", "Tu es un expert technique. Donne les points techniques clés en 3 points.", 0.2),
            ("Expert Business & Risques", "agent", "Analyse l'angle business/risques en parallèle.", "Tu es un analyste business & risques. Donne les enjeux et risques en 3 points.", 0.2),
            ("Synthétiseur Final", "tool", "Fusionne les analyses parallèles en une réponse claire.", "Fusionne les deux analyses en une recommandation finale claire et concise.", 0.15),
        ],
    },
]


def match_enterprise_template(user_text: str) -> Optional[Dict[str, Any]]:
    """Trouve le template d'entreprise correspondant le mieux à la demande utilisateur."""
    low = user_text.lower()
    best: Optional[Dict[str, Any]] = None
    best_score = 0
    for tpl in ENTERPRISE_CHAIN_TEMPLATES:
        score = sum(1 for kw in tpl["keywords"] if kw in low)
        if score > best_score:
            best_score = score
            best = tpl
    return best if best_score > 0 else None


def format_catalog_menu() -> str:
    """Formate la liste catégorisée des chaînes disponibles quand la demande est vague."""
    by_pole: Dict[str, List[Dict[str, Any]]] = {}
    for tpl in ENTERPRISE_CHAIN_TEMPLATES:
        by_pole.setdefault(tpl["pole"], []).append(tpl)

    lines = [
        "Précise-moi la fonction souhaitée ! Voici les chaînes d'entreprise prêtes à créer :"
    ]
    for pole, items in by_pole.items():
        names = " · ".join(f"**{it['name']}**" for it in items)
        lines.append(f"- **{pole}** : {names}")
    lines.append("\nDis-moi simplement laquelle tu veux (ex. *« Crée une chaîne Support Client RAG »* ou *« Crée une chaîne Factures »*).")
    return "\n".join(lines)


# Mapping chaque template d'entreprise vers l'agent écosystème calibré T1..T10 correspondant
_TEMPLATE_AGENT_MAP: Dict[str, List[str]] = {
    "dev-code": ["agent-coder", "agent-auditor"],
    "dev-security-audit": ["agent-auditor", "agent-analyst"],
    "dev-devops": ["agent-devops"],
    "support-rag": ["agent-rag-support"],
    "support-triage": ["agent-rag-support", "agent-sales"],
    "sales-emails": ["agent-sales"],
    "sales-rfp": ["agent-analyst", "agent-sales"],
    "marketing-content": ["agent-sales"],
    "finance-invoices": ["agent-finance-json"],
    "legal-contracts": ["agent-legal", "agent-analyst"],
    "admin-meetings": ["agent-analyst"],
    "hr-recruitment": ["agent-analyst"],
    "indus-rag-datasheets": ["agent-rag-support"],
    "indus-erp-odoo": ["agent-erp"],
    "moe-team": ["agent-analyst", "agent-coder", "agent-verifier"],
    "parallel-dual": ["agent-coder", "agent-analyst", "agent-analyst"],
}


def resolve_template_for_tier(tpl: Dict[str, Any], tier_id: str) -> Dict[str, Any]:
    """Résout un template d'entreprise avec les modèles, skills et embeddings optimaux du palier T1..T10."""
    from app.data.ecosystem_presets import HARDWARE_TIERS, get_ecosystem_agent, resolve_agent_for_tier

    t_up = (tier_id or "T4").strip().upper()
    tier_cfg = next((t for t in HARDWARE_TIERS if t["id"] == t_up), HARDWARE_TIERS[3])
    embedding_model = tier_cfg.get("embedding_model") or "nomic-embed-text:latest"
    mapped_keys = _TEMPLATE_AGENT_MAP.get(tpl["key"], [])

    resolved_agents: List[Dict[str, Any]] = []
    for idx, (a_label, a_type, a_role, a_prompt, a_temp) in enumerate(tpl["agents"]):
        eco_key = mapped_keys[idx] if idx < len(mapped_keys) else (mapped_keys[0] if mapped_keys else None)
        eco_raw = get_ecosystem_agent(eco_key) if eco_key else None
        if eco_raw:
            eco_res = resolve_agent_for_tier(eco_raw, t_up)
            # Pour l'équipe MoE partagée (1 seul modèle chaud), on force le même modèle sur les 3 agents
            if tpl["key"] == "moe-team":
                model_name = tier_cfg.get("boss_model") or eco_res["recommended_model"]
            else:
                model_name = eco_res["recommended_model"]
            skills = list(eco_res["skills"])
            # Préfère le prompt calibré écosystème si la chaîne n'a qu'un seul agent spécialisé
            sys_prompt = eco_res["system_prompt"] if len(tpl["agents"]) == 1 else a_prompt
        else:
            model_name = tier_cfg.get("boss_model") or tpl["preferred_model"]
            skills = []
            sys_prompt = a_prompt

        resolved_agents.append({
            "label": a_label,
            "node_type": a_type,
            "role": a_role,
            "system_prompt": sys_prompt,
            "temperature": a_temp,
            "model": model_name,
            "skills": skills,
        })

    primary_model = resolved_agents[0]["model"] if resolved_agents else (tier_cfg.get("boss_model") or tpl["preferred_model"])
    unique_models = list(dict.fromkeys(
        [a["model"] for a in resolved_agents]
        + ([embedding_model] if tpl.get("use_rag") else [])
    ))

    return {
        **tpl,
        "tier_id": t_up,
        "tier_name": tier_cfg["name"],
        "preferred_model": primary_model,
        "embedding_model": embedding_model,
        "resolved_agents": resolved_agents,
        "unique_models": unique_models,
    }
