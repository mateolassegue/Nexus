"""Seed de démonstration idempotent pour Tekhnica AI Cockpit.

Génère automatiquement au premier démarrage :
- 1 compte Admin Plateforme (admin@tekhnica.local)
- 2 entreprises isolées : Alpha Électronique & Beta Bureau d'Études
- Des connecteurs réalistes (dont 1 vLLM simulé en panne timeout/connexion refusée)
- 3 chaînes actives avec historique de versions, télémétrie et incidents anonymisés
- 5 presets complets dans le catalogue global
"""

from datetime import datetime, timedelta, timezone
import random
from sqlalchemy.orm import Session

from app.models import (
    AgentChain,
    AuditLog,
    ChainVersion,
    Connector,
    Incident,
    Preset,
    TelemetryEvent,
    Tenant,
    User,
)
from app.security import encrypt_secret, hash_password


def _make_node(
    node_id: str,
    x: int,
    y: int,
    label: str,
    node_type: str,
    role: str,
    system_prompt: str = "",
    connector_id: str = "",
    connector_type: str = "",
    connector_name: str = "",
    model: str = "",
    temperature: float = 0.2,
    max_context: int = 8192,
    timeout_sec: int = 15,
    status: str = "operational",
    ttft_ms: int = 320,
    tokens_per_sec: float = 42.5,
    tokens_total: int = 18400,
    success_rate: float = 99.2,
    executions: int = 148,
    last_error: str | None = None,
    last_error_code: str | None = None,
    last_error_at: str | None = None,
    extra: dict | None = None,
) -> dict:
    data = {
        "label": label,
        "node_type": node_type,  # input_nas | rag | agent | tool | output
        "role": role,
        "system_prompt": system_prompt,
        "connector_id": connector_id,
        "connector_type": connector_type,
        "connector_name": connector_name,
        "model": model,
        "temperature": temperature,
        "max_context": max_context,
        "timeout_sec": timeout_sec,
        "status": status,  # operational | degraded | down
        "metrics": {
            "ttft_ms": ttft_ms,
            "tokens_per_sec": tokens_per_sec,
            "tokens_total": tokens_total,
            "success_rate": success_rate,
            "executions": executions,
        },
        "last_error": last_error,
        "last_error_code": last_error_code,
        "last_error_at": last_error_at,
    }
    if extra:
        data.update(extra)
    return {
        "id": node_id,
        "type": "agentNode",
        "position": {"x": x, "y": y},
        "data": data,
    }


def _make_edge(edge_id: str, source: str, target: str, animated: bool = True, status: str = "ok") -> dict:
    return {
        "id": edge_id,
        "source": source,
        "target": target,
        "animated": animated,
        "data": {"status": status},
    }


def _build_presets() -> list[dict]:
    return [
        {
            "id": "preset-dev-audit",
            "name": "Développement & Audit de code",
            "category": "Développement",
            "short_description": "Génération de correctifs et revue de sécurité automatisée depuis un dépôt Git local.",
            "detailed_description": (
                "Chaîne spécialisée pour les équipes logicielles et embarquées : récupère le contexte Git/IDE "
                "sur le NAS, génère une proposition via un modèle codeur puis soumet le diff à un auditeur "
                "critique indépendant avant restitution structurée."
            ),
            "recommended_models": ["qwen2.5-coder:14b", "deepseek-r1-distill-32b"],
            "tags": ["Git", "Code C/Python", "Sécurité", "IDE"],
            "nodes": [
                _make_node("n1", 40, 140, "Entrée Git / IDE", "input_nas", "Récupération du diff et des fichiers sources depuis le dépôt privé.", connector_name="NAS / Git local", model="git-diff", ttft_ms=45, tokens_per_sec=0, tokens_total=0, success_rate=100, executions=0),
                _make_node("n2", 310, 140, "Codeur spécialisé", "agent", "Propose une implémentation ou un correctif conforme aux conventions internes.", "Vous êtes un ingénieur senior. Produisez un code lisible, testé et sans régression.", connector_type="ollama", connector_name="Moteur codeur local", model="qwen2.5-coder:14b", temperature=0.15, max_context=16384),
                _make_node("n3", 590, 140, "Auditeur critique", "agent", "Contrôle les failles mémoire, bugs logiques, conventions MISRA/PEP8 et cas limites.", "Inspectez le code proposé avec rigueur. Listez uniquement les anomalies avérées et leur gravité.", connector_type="vllm", connector_name="Moteur raisonnement", model="deepseek-r1-distill-32b", temperature=0.1, max_context=32768),
                _make_node("n4", 870, 140, "Rapport d'audit", "output", "Restitution Markdown structurée avec diff, risques et plan de test.", connector_name="Sortie Cockpit / IDE", model="markdown", ttft_ms=30, tokens_per_sec=0, tokens_total=0, success_rate=100, executions=0),
            ],
            "edges": [
                _make_edge("e1", "n1", "n2"),
                _make_edge("e2", "n2", "n3"),
                _make_edge("e3", "n3", "n4"),
            ],
        },
        {
            "id": "preset-rag-datasheets",
            "name": "RAG Datasheets & Documentation privée",
            "category": "Documentation / RAG",
            "short_description": "Recherche sémantique sourcée (Qdrant + BGE-M3) dans vos PDF techniques sur NAS.",
            "detailed_description": (
                "Indexe les fiches techniques, normes CEM et manuels PDF hébergés sur le NAS de l'entreprise "
                "avec le modèle d'embeddings multilingue BAAI/bge-m3 dans Qdrant. Chaque réponse cite exactement "
                "les pages sources et passe un contrôle de fidélité."
            ),
            "recommended_models": ["BAAI/bge-m3", "qwen2.5:14b-instruct", "mistral-small-24b"],
            "tags": ["RAG", "Qdrant", "BGE-M3", "PDF NAS"],
            "nodes": [
                _make_node("n1", 30, 140, "Dossier NAS PDF", "input_nas", "Point de montage lecture seule des datasheets et procédures PDF.", connector_name="Stockage NAS", model="pdf-watcher", ttft_ms=55, tokens_per_sec=0, tokens_total=0, success_rate=100, executions=0),
                _make_node("n2", 290, 140, "Extraction & BGE-M3", "rag", "Découpage sémantique et recherche vectorielle Qdrant (embeddings BAAI/bge-m3, 1024 dim).", "Extraire les 6 passages les plus pertinents avec référence fichier + page.", connector_type="litellm", connector_name="Qdrant + BGE-M3", model="BAAI/bge-m3", ttft_ms=95, tokens_per_sec=0, tokens_total=0, success_rate=99.8, executions=0),
                _make_node("n3", 560, 140, "Synthèse sourcée", "agent", "Rédige une réponse technique concise et cite explicitement chaque document source.", "Répondez uniquement à partir des extraits fournis. Citez [Document p.X].", connector_type="ollama", connector_name="Moteur synthèse local", model="qwen2.5:14b-instruct", temperature=0.1, max_context=16384),
                _make_node("n4", 830, 140, "Vérification technique", "tool", "Contrôle l'absence d'hallucinations numériques (tensions, plages thermiques, références).", "Vérifiez la concordance exacte de chaque valeur numérique avec les sources.", connector_type="llamacpp", connector_name="Moteur vérificateur", model="mistral-small-24b-instruct-q4", temperature=0.0, max_context=8192),
                _make_node("n5", 1090, 140, "Réponse validée", "output", "Fiche de réponse traçable prête pour l'ingénieur.", connector_name="Sortie Web / API", model="json-md", ttft_ms=25, tokens_per_sec=0, tokens_total=0, success_rate=100, executions=0),
            ],
            "edges": [
                _make_edge("e1", "n1", "n2"),
                _make_edge("e2", "n2", "n3"),
                _make_edge("e3", "n3", "n4"),
                _make_edge("e4", "n4", "n5"),
            ],
        },
        {
            "id": "preset-pcb-cao",
            "name": "Conception PCB / CAO & Nomenclatures",
            "category": "Électronique / CAO",
            "short_description": "Analyse de schémas et de BOM KiCad/Altium avec détection d'incohérences et d'obsolescence.",
            "detailed_description": (
                "Inspecte automatiquement les fichiers de nomenclature (CSV/BOM) et notes de schémas stockés sur le NAS. "
                "Détecte les doublons, empreintes incompatibles, tensions nominales limites et génère un rapport de revue "
                "avant lancement prototype."
            ),
            "recommended_models": ["qwen2.5:32b-instruct", "BAAI/bge-m3"],
            "tags": ["PCB", "KiCad", "BOM", "Électronique"],
            "nodes": [
                _make_node("n1", 40, 140, "Schémas / BOM", "input_nas", "Import des exports BOM (CSV) et netlists depuis le NAS bureau d'études.", connector_name="NAS Bureau d'études", model="kicad-bom", ttft_ms=60, tokens_per_sec=0, tokens_total=0, success_rate=100, executions=0),
                _make_node("n2", 310, 140, "Analyse technique", "agent", "Classe les composants critiques, identifie les marges électriques et les alimentations.", "Analysez la nomenclature : alimentations, découplage, protection ESD et disponibilité.", connector_type="ollama", connector_name="Moteur ingénierie", model="qwen2.5:32b-instruct", temperature=0.15, max_context=16384),
                _make_node("n3", 590, 140, "Contrôle cohérence", "tool", "Vérification croisée empreintes, tensions max et références fabricants.", "Comparez chaque référence à la bibliothèque interne et signalez les écarts.", connector_type="llamacpp", connector_name="Moteur contrôle", model="mistral-small-24b-instruct-q4", temperature=0.05, max_context=8192),
                _make_node("n4", 870, 140, "Rapport de revue PCB", "output", "Checklist prête pour jalon CDR/FDR avec anomalies priorisées.", connector_name="Export PDF / Markdown", model="report", ttft_ms=30, tokens_per_sec=0, tokens_total=0, success_rate=100, executions=0),
            ],
            "edges": [
                _make_edge("e1", "n1", "n2"),
                _make_edge("e2", "n2", "n3"),
                _make_edge("e3", "n3", "n4"),
            ],
        },
        {
            "id": "preset-erp-odoo",
            "name": "Automatisation ERP (Odoo) & Mails",
            "category": "ERP & Automatisation",
            "short_description": "Tri des mails entrants, extraction de commandes en JSON et préparation Odoo avec validation humaine.",
            "detailed_description": (
                "Couplée à n8n (profil automation), cette chaîne ingère les demandes clients et fournisseurs, "
                "extrait les références produits, quantités et délais, puis prépare un brouillon de commande Odoo "
                "soumis à validation humaine."
            ),
            "recommended_models": ["tekhnica-fast-fr", "Qwen2.5-32B-Instruct-4bit"],
            "tags": ["Odoo", "n8n", "Mails", "JSON"],
            "nodes": [
                _make_node("n1", 30, 140, "Flux Mails / Commandes", "input_nas", "Connecteur IMAP/n8n et boîte de dépôt commandes fournisseurs.", connector_name="n8n Webhook", model="imap-json", ttft_ms=40, tokens_per_sec=0, tokens_total=0, success_rate=100, executions=0),
                _make_node("n2", 290, 140, "Tri & Extraction", "agent", "Classe l'urgence et extrait client, SKU, quantités et délais souhaités au format JSON.", "Extrayez les entités ERP strictement en JSON valide. Aucun champ inventé.", connector_type="litellm", connector_name="LiteLLM Passerelle", model="tekhnica-fast-fr", temperature=0.05, max_context=8192),
                _make_node("n3", 570, 140, "Préparation Odoo", "agent", "Rédige la réponse client et prépare la payload RPC brouillon Odoo.", "Préparez une réponse courtoise en français et l'action Odoo brouillon correspondante.", connector_type="mlx", connector_name="Moteur rédaction", model="mlx-community/Qwen2.5-32B-Instruct-4bit", temperature=0.25, max_context=16384),
                _make_node("n4", 850, 140, "Validation humaine", "output", "File d'attente de revue avant envoi effectif ou écriture dans Odoo.", connector_name="Cockpit / Odoo Draft", model="human-gate", ttft_ms=20, tokens_per_sec=0, tokens_total=0, success_rate=100, executions=0),
            ],
            "edges": [
                _make_edge("e1", "n1", "n2"),
                _make_edge("e2", "n2", "n3"),
                _make_edge("e3", "n3", "n4"),
            ],
        },
        {
            "id": "preset-daily-assistant",
            "name": "Assistant d'ingénierie quotidien",
            "category": "Ingénierie",
            "short_description": "Routeur intelligent orientant chaque requête vers un modèle rapide ou un modèle de raisonnement.",
            "detailed_description": (
                "Optimise le coût GPU et la latence en qualifiant chaque demande d'ingénieur : les questions simples "
                "sont traitées par un modèle léger rapide, tandis que les calculs complexes et arbitrages techniques "
                "basculent vers un modèle de raisonnement."
            ),
            "recommended_models": ["mistral-small-24b-instruct-q4", "deepseek-r1-distill-32b"],
            "tags": ["Routage", "Productivité", "Généraliste"],
            "nodes": [
                _make_node("n1", 30, 150, "Entrée Ingénieur", "input_nas", "Requête texte depuis le Cockpit ou l'extension IDE (VS Code / Continue).", connector_name="LiteLLM / Cockpit", model="prompt-in", ttft_ms=20, tokens_per_sec=0, tokens_total=0, success_rate=100, executions=0),
                _make_node("n2", 290, 150, "Routeur rapide Lite", "tool", "Évalue la complexité et oriente vers le chemin rapide ou raisonnement profond.", "Classifiez la requête : FAST (synthèse, formatage) ou DEEP (calcul, architecture).", connector_type="llamacpp", connector_name="Moteur rapide", model="mistral-small-24b-instruct-q4", temperature=0.0, max_context=4096),
                _make_node("n3", 570, 50, "Réponse rapide", "agent", "Traite les demandes courantes à très faible latence.", "Répondez directement, clairement et en français technique concis.", connector_type="llamacpp", connector_name="Moteur rapide", model="mistral-small-24b-instruct-q4", temperature=0.2, max_context=8192),
                _make_node("n4", 570, 250, "Raisonnement profond", "agent", "Analyse étape par étape des problèmes complexes de conception.", "Structurez les hypothèses, calculs et compromis avant de conclure.", connector_type="vllm", connector_name="Moteur raisonnement", model="deepseek-r1-distill-32b", temperature=0.15, max_context=32768),
                _make_node("n5", 860, 150, "Synthèse finale", "output", "Restitution unifiée et traçable dans l'espace de travail.", connector_name="Sortie unifiée", model="markdown", ttft_ms=25, tokens_per_sec=0, tokens_total=0, success_rate=100, executions=0),
            ],
            "edges": [
                _make_edge("e1", "n1", "n2"),
                _make_edge("e2", "n2", "n3"),
                _make_edge("e3", "n2", "n4"),
                _make_edge("e4", "n3", "n5"),
                _make_edge("e5", "n4", "n5"),
            ],
        },
    ]


def seed_database(db: Session, clean_start: bool = False) -> None:
    """Peuple la base si elle est vide (entièrement idempotent).

    En mode `clean_start=True` (installation vierge par défaut) :
    - Crée uniquement les espaces, comptes utilisateurs, le connecteur Ollama local
      et la bibliothèque de presets.
    - Ne crée AUCUNE chaîne d'agents ni aucun modèle actif : l'utilisateur valide
      d'abord son Orchestrateur après l'analyse matérielle, puis l'Orchestrateur
      propose les agents et chaînes adaptés à son besoin.
    """
    if db.query(User).first() is not None:
        return

    now = datetime.now(timezone.utc)
    rng = random.Random(42)

    # --- 1. Tenants ---
    alpha = Tenant(
        id="tenant-alpha",
        name="Alpha Électronique & Embarqué",
        slug="alpha-elec",
        industry="Électronique & Systèmes embarqués",
        accent_color="#0F294A",
        contact_email="infra@alpha-elec.local",
        nas_host="nas-alpha.atelier.lan",
        nas_mount_path="/mnt/nas/alpha-electronique",
        nas_protocol="NFSv4 (chiffré VLAN)",
        nas_status="connected",
        nas_used_gb=412.6,
        nas_total_gb=1000.0,
        nas_last_check=now - timedelta(minutes=2),
        qdrant_collection="alpha_datasheets_bge_m3",
        embedding_model="BAAI/bge-m3",
        indexed_documents=1284,
        is_active=True,
    )
    beta = Tenant(
        id="tenant-beta",
        name="Beta Bureau d'Études & ERP",
        slug="beta-erp",
        industry="Bureau d'études industriel & ERP",
        accent_color="#1D4E89",
        contact_email="it@beta-erp.local",
        nas_host="synology-beta.lan",
        nas_mount_path="/mnt/nas/beta-bureau-etudes",
        nas_protocol="SMB3 (AES-256)",
        nas_status="connected",
        nas_used_gb=278.4,
        nas_total_gb=2000.0,
        nas_last_check=now - timedelta(minutes=4),
        qdrant_collection="beta_erp_bge_m3",
        embedding_model="BAAI/bge-m3",
        indexed_documents=742,
        is_active=True,
    )
    db.add_all([alpha, beta])
    db.flush()

    # --- 2. Utilisateurs ---
    admin_user = User(
        id="user-admin",
        email="admin@tekhnica.local",
        full_name="Camille Laurent (Admin)",
        password_hash=hash_password("AdminTekhnica2026!"),
        role="admin_plateforme",
        tenant_id=None,
        is_active=True,
    )
    alpha_user = User(
        id="user-alpha-1",
        email="operateur@alpha-elec.local",
        full_name="Marc Delacroix",
        password_hash=hash_password("AlphaDemo2026!"),
        role="entreprise_user",
        tenant_id=alpha.id,
        is_active=True,
    )
    beta_user = User(
        id="user-beta-1",
        email="ingenieur@beta-erp.local",
        full_name="Sophie Marchand",
        password_hash=hash_password("BetaDemo2026!"),
        role="entreprise_user",
        tenant_id=beta.id,
        is_active=True,
    )
    db.add_all([admin_user, alpha_user, beta_user])

    # --- 5 (clean_start) : installation vierge sans IA active ni chaîne ---
    if clean_start:
        for p_data in _build_presets():
            db.add(Preset(**p_data))
        db.add_all([
            Connector(
                id="conn-alpha-ollama",
                tenant_id=alpha.id,
                name="Ollama Local",
                connector_type="ollama",
                base_url="http://127.0.0.1:11434/v1",
                api_key_encrypted=None,
                default_model="",
                available_models=[],
                status="unknown",
                is_simulated=False,
            ),
            Connector(
                id="conn-beta-ollama",
                tenant_id=beta.id,
                name="Ollama Local",
                connector_type="ollama",
                base_url="http://127.0.0.1:11434/v1",
                api_key_encrypted=None,
                default_model="",
                available_models=[],
                status="unknown",
                is_simulated=False,
            ),
        ])
        db.commit()
        return

    # --- 3. Connecteurs Alpha ---
    conn_alpha_ollama = Connector(
        id="conn-alpha-ollama",
        tenant_id=alpha.id,
        name="Ollama GPU Atelier",
        connector_type="ollama",
        base_url="http://localhost:11434/v1",
        api_key_encrypted=encrypt_secret("sk-ollama-local-alpha"),
        default_model="qwen2.5-coder:14b",
        available_models=["qwen2.5-coder:14b", "qwen2.5:14b-instruct", "BAAI/bge-m3"],
        status="online",
        last_latency_ms=142,
        last_error=None,
        last_checked_at=now - timedelta(minutes=1),
        is_simulated=True,
    )
    conn_alpha_llamacpp = Connector(
        id="conn-alpha-llamacpp",
        tenant_id=alpha.id,
        name="llama.cpp Embarqué (Secours)",
        connector_type="llamacpp",
        base_url="http://localhost:8081/v1",
        api_key_encrypted=encrypt_secret("sk-llamacpp-alpha-secours"),
        default_model="mistral-small-24b-instruct-q4",
        available_models=["mistral-small-24b-instruct-q4", "codestral-22b-q4_k_m"],
        status="online",
        last_latency_ms=198,
        last_error=None,
        last_checked_at=now - timedelta(minutes=3),
        is_simulated=True,
    )
    conn_alpha_vllm = Connector(
        id="conn-alpha-vllm",
        tenant_id=alpha.id,
        name="vLLM Audit Critique",
        connector_type="vllm",
        base_url="http://10.10.2.45:8000/v1",
        api_key_encrypted=encrypt_secret("sk-vllm-alpha-audit"),
        default_model="deepseek-r1-distill-32b",
        available_models=["deepseek-r1-distill-32b"],
        status="error",
        last_latency_ms=15020,
        last_error="Timeout > 15s — Connexion refusée sur http://10.10.2.45:8000/v1",
        last_checked_at=now - timedelta(seconds=48),
        is_simulated=True,
        simulated_error="Timeout > 15s — Connexion refusée sur http://10.10.2.45:8000/v1",
    )

    # --- 4. Connecteurs Beta ---
    conn_beta_litellm = Connector(
        id="conn-beta-litellm",
        tenant_id=beta.id,
        name="LiteLLM Passerelle IDE",
        connector_type="litellm",
        base_url="http://litellm:4000/v1",
        api_key_encrypted=encrypt_secret("sk-tekhnica-beta-ide"),
        default_model="tekhnica-fast-fr",
        available_models=["tekhnica-fast-fr", "tekhnica-coder", "bge-m3"],
        status="online",
        last_latency_ms=118,
        last_error=None,
        last_checked_at=now - timedelta(minutes=1),
        is_simulated=True,
    )
    conn_beta_mlx = Connector(
        id="conn-beta-mlx",
        tenant_id=beta.id,
        name="MLX Studio Mac",
        connector_type="mlx",
        base_url="http://192.168.10.22:8080/v1",
        api_key_encrypted=encrypt_secret("sk-mlx-beta-studio"),
        default_model="mlx-community/Qwen2.5-32B-Instruct-4bit",
        available_models=["mlx-community/Qwen2.5-32B-Instruct-4bit", "mlx-community/Mistral-Small-24B-4bit"],
        status="online",
        last_latency_ms=264,
        last_error=None,
        last_checked_at=now - timedelta(minutes=2),
        is_simulated=True,
    )
    db.add_all([
        conn_alpha_ollama,
        conn_alpha_llamacpp,
        conn_alpha_vllm,
        conn_beta_litellm,
        conn_beta_mlx,
    ])

    # --- 5. Presets Catalogue ---
    for p_data in _build_presets():
        db.add(Preset(**p_data))

    # --- 6. Chaînes Entreprise Alpha ---
    error_ts = (now - timedelta(minutes=6)).isoformat()
    alpha_chain_1_nodes = [
        _make_node(
            "a1-nas", 30, 145, "Dépôt Git / NAS", "input_nas",
            "Lecture des branches firmware STM32 et drivers C depuis le partage NAS isolé.",
            "", "", "nas", "NAS Alpha (/firmware)", "git-readonly",
            status="operational", ttft_ms=52, tokens_per_sec=0, tokens_total=0, success_rate=100.0, executions=342,
        ),
        _make_node(
            "a1-extract", 290, 145, "Index Symboles C", "rag",
            "Recherche des fonctions critiques, registres HAL et définitions via Qdrant + BGE-M3.",
            "Extraire les déclarations et dépendances des fichiers modifiés (collection alpha_datasheets_bge_m3).",
            "", "qdrant", "Qdrant + BGE-M3", "BAAI/bge-m3",
            status="operational", ttft_ms=118, tokens_per_sec=0, tokens_total=41200, success_rate=99.4, executions=342,
        ),
        _make_node(
            "a1-coder", 560, 145, "Codeur STM32", "agent",
            "Génère les correctifs C embarqués respectant les contraintes temps réel et mémoire.",
            "Tu es un ingénieur firmware STM32 senior. Écris du C11 sûr, sans allocation dynamique, commenté en français.",
            conn_alpha_ollama.id, "ollama", conn_alpha_ollama.name, "qwen2.5-coder:14b",
            temperature=0.15, max_context=16384, timeout_sec=20,
            status="operational", ttft_ms=285, tokens_per_sec=48.2, tokens_total=192400, success_rate=98.8, executions=342,
        ),
        _make_node(
            "a1-audit", 835, 145, "Auditeur Critique", "agent",
            "Analyse indépendante des débordements de buffer, ISR non réentrantes et règles MISRA-C.",
            "Inspecte chaque fonction C modifiée. Signale uniquement les défauts critiques ou majeurs avec ligne et remède.",
            conn_alpha_vllm.id, "vllm", conn_alpha_vllm.name, "deepseek-r1-distill-32b",
            temperature=0.1, max_context=32768, timeout_sec=15,
            status="down", ttft_ms=15020, tokens_per_sec=0.0, tokens_total=118500, success_rate=84.2, executions=342,
            last_error="Timeout > 15s — Connexion refusée sur http://10.10.2.45:8000/v1",
            last_error_code="ERR_CONN_TIMEOUT",
            last_error_at=error_ts,
        ),
        _make_node(
            "a1-out", 1110, 145, "Rapport Qualité", "output",
            "Export Markdown structuré et annotation de merge request interne.",
            "", "", "output", "Sortie Cockpit / Git", "markdown",
            status="operational", ttft_ms=28, tokens_per_sec=0, tokens_total=0, success_rate=100.0, executions=288,
        ),
    ]
    alpha_chain_1_edges = [
        _make_edge("e1", "a1-nas", "a1-extract"),
        _make_edge("e2", "a1-extract", "a1-coder"),
        _make_edge("e3", "a1-coder", "a1-audit", animated=True, status="error"),
        _make_edge("e4", "a1-audit", "a1-out", animated=False, status="error"),
    ]
    alpha_chain_1 = AgentChain(
        id="chain-alpha-stm32",
        tenant_id=alpha.id,
        name="Audit Firmware STM32 & Code C",
        description="Analyse automatisée des pull requests firmware, vérification MISRA-C et génération du rapport qualité.",
        category="Développement",
        preset_id="preset-dev-audit",
        status="down",
        version=2,
        nodes=alpha_chain_1_nodes,
        edges=alpha_chain_1_edges,
        avg_latency_ms=3098,
        avg_tokens_per_sec=24.1,
        success_rate=84.2,
        total_executions=342,
        total_tokens=352100,
    )

    alpha_chain_2_nodes = [
        _make_node(
            "a2-nas", 30, 145, "Datasheets PDF NAS", "input_nas",
            "Dossier NAS en lecture seule contenant les fiches constructeurs et rapports CEM.",
            "", "", "nas", "NAS Alpha (/datasheets)", "pdf-index",
            status="operational", ttft_ms=48, tokens_per_sec=0, tokens_total=0, success_rate=100.0, executions=518,
        ),
        _make_node(
            "a2-rag", 295, 145, "RAG Qdrant / BGE-M3", "rag",
            "Embeddings denses multilingues BAAI/bge-m3 (1024 dim) dans la collection alpha_datasheets_bge_m3.",
            "Récupérer top-6 chunks pertinents avec métadonnées nom de fichier et numéro de page.",
            "", "qdrant", "Qdrant Local", "BAAI/bge-m3",
            status="operational", ttft_ms=92, tokens_per_sec=0, tokens_total=68400, success_rate=99.8, executions=518,
        ),
        _make_node(
            "a2-synth", 565, 145, "Synthèse Sourcée", "agent",
            "Rédige la réponse d'ingénierie en citant rigoureusement les extraits PDF.",
            "Réponds en français technique précis. Cite systématiquement [Nom_PDF p.X]. N'invente aucune valeur.",
            conn_alpha_ollama.id, "ollama", conn_alpha_ollama.name, "qwen2.5:14b-instruct",
            temperature=0.1, max_context=16384, timeout_sec=20,
            status="operational", ttft_ms=264, tokens_per_sec=46.8, tokens_total=241600, success_rate=99.2, executions=518,
        ),
        _make_node(
            "a2-verify", 835, 145, "Vérification Technique", "tool",
            "Contrôle croisé des valeurs électriques (V, A, °C, impédances) par rapport aux sources.",
            "Vérifie que chaque unité et grandeur citée figure littéralement dans les passages RAG.",
            conn_alpha_llamacpp.id, "llamacpp", conn_alpha_llamacpp.name, "mistral-small-24b-instruct-q4",
            temperature=0.0, max_context=8192, timeout_sec=15,
            status="operational", ttft_ms=340, tokens_per_sec=34.5, tokens_total=94200, success_rate=99.6, executions=518,
        ),
        _make_node(
            "a2-out", 1105, 145, "Sortie Ingénieur", "output",
            "Réponse finale vérifiée avec traçabilité documentaire complète.",
            "", "", "output", "Cockpit Web", "json-md",
            status="operational", ttft_ms=22, tokens_per_sec=0, tokens_total=0, success_rate=100.0, executions=518,
        ),
    ]
    alpha_chain_2_edges = [
        _make_edge("e1", "a2-nas", "a2-rag"),
        _make_edge("e2", "a2-rag", "a2-synth"),
        _make_edge("e3", "a2-synth", "a2-verify"),
        _make_edge("e4", "a2-verify", "a2-out"),
    ]
    alpha_chain_2 = AgentChain(
        id="chain-alpha-rag",
        tenant_id=alpha.id,
        name="RAG Datasheets & Normes CEM",
        description="Interrogation sourcée des datasheets PDF stockées sur le NAS via Qdrant et BGE-M3.",
        category="Documentation / RAG",
        preset_id="preset-rag-datasheets",
        status="operational",
        version=1,
        nodes=alpha_chain_2_nodes,
        edges=alpha_chain_2_edges,
        avg_latency_ms=412,
        avg_tokens_per_sec=41.9,
        success_rate=99.4,
        total_executions=518,
        total_tokens=404200,
    )

    # --- 7. Chaîne Entreprise Beta ---
    beta_chain_1_nodes = [
        _make_node(
            "b1-in", 30, 145, "Flux Mails & Commandes", "input_nas",
            "Ingestion locale via n8n (profil automation) et dossier tampon NAS /erp.",
            "", "", "n8n", "n8n Local + NAS", "imap-json",
            status="operational", ttft_ms=38, tokens_per_sec=0, tokens_total=0, success_rate=100.0, executions=624,
        ),
        _make_node(
            "b1-rag", 295, 145, "RAG Catalogue & Tarifs", "rag",
            "Recherche des références internes et grilles fournisseurs dans Qdrant (beta_erp_bge_m3).",
            "Aligner chaque libellé fournisseur sur les SKU internes exacts.",
            "", "qdrant", "Qdrant + BGE-M3", "BAAI/bge-m3",
            status="operational", ttft_ms=105, tokens_per_sec=0, tokens_total=52300, success_rate=99.7, executions=624,
        ),
        _make_node(
            "b1-extract", 565, 145, "Tri & Extraction JSON", "agent",
            "Extrait client, références, quantités et délais souhaités via la passerelle LiteLLM.",
            "Extrais uniquement un JSON strict : {client, reference_commande, lignes:[{sku, qte}], echeance}.",
            conn_beta_litellm.id, "litellm", conn_beta_litellm.name, "tekhnica-fast-fr",
            temperature=0.05, max_context=8192, timeout_sec=15,
            status="operational", ttft_ms=196, tokens_per_sec=61.4, tokens_total=164800, success_rate=99.5, executions=624,
        ),
        _make_node(
            "b1-odoo", 835, 145, "Préparation Réponse Odoo", "agent",
            "Génère la réponse mail courtoise et le brouillon d'action Odoo ERP.",
            "Rédige une confirmation claire en français et structure la charge utile brouillon pour Odoo 18.",
            conn_beta_mlx.id, "mlx", conn_beta_mlx.name, "mlx-community/Qwen2.5-32B-Instruct-4bit",
            temperature=0.2, max_context=16384, timeout_sec=25,
            status="operational", ttft_ms=280, tokens_per_sec=38.9, tokens_total=215900, success_rate=99.1, executions=624,
        ),
        _make_node(
            "b1-gate", 1105, 145, "Validation Humaine", "output",
            "File de validation ADV avant envoi du mail et création effective dans Odoo.",
            "", "", "output", "Cockpit ADV", "human-approval",
            status="operational", ttft_ms=20, tokens_per_sec=0, tokens_total=0, success_rate=100.0, executions=624,
        ),
    ]
    beta_chain_1_edges = [
        _make_edge("e1", "b1-in", "b1-rag"),
        _make_edge("e2", "b1-rag", "b1-extract"),
        _make_edge("e3", "b1-extract", "b1-odoo"),
        _make_edge("e4", "b1-odoo", "b1-gate"),
    ]
    beta_chain_1 = AgentChain(
        id="chain-beta-erp",
        tenant_id=beta.id,
        name="Automatisation ERP Odoo & Mails",
        description="Qualification des demandes fournisseurs, rapprochement tarifaire RAG et préparation des brouillons Odoo.",
        category="ERP & Automatisation",
        preset_id="preset-erp-odoo",
        status="operational",
        version=1,
        nodes=beta_chain_1_nodes,
        edges=beta_chain_1_edges,
        avg_latency_ms=345,
        avg_tokens_per_sec=50.2,
        success_rate=99.4,
        total_executions=624,
        total_tokens=433000,
    )

    db.add_all([alpha_chain_1, alpha_chain_2, beta_chain_1])
    db.flush()

    # --- 8. Historique de versions ---
    db.add_all([
        ChainVersion(
            id="ver-alpha-stm32-1",
            chain_id=alpha_chain_1.id,
            tenant_id=alpha.id,
            version=1,
            summary="Déploiement initial depuis le preset Développement & Audit de code",
            author_email="admin@tekhnica.local",
            source="catalog",
            nodes_snapshot=alpha_chain_1_nodes,
            edges_snapshot=alpha_chain_1_edges,
            created_at=now - timedelta(days=5),
        ),
        ChainVersion(
            id="ver-alpha-stm32-2",
            chain_id=alpha_chain_1.id,
            tenant_id=alpha.id,
            version=2,
            summary="Ajout de l'indexation des symboles C (Qdrant + BGE-M3) avant le codeur",
            author_email="operateur@alpha-elec.local",
            source="manual",
            nodes_snapshot=alpha_chain_1_nodes,
            edges_snapshot=alpha_chain_1_edges,
            created_at=now - timedelta(days=2),
        ),
        ChainVersion(
            id="ver-alpha-rag-1",
            chain_id=alpha_chain_2.id,
            tenant_id=alpha.id,
            version=1,
            summary="Déploiement initial RAG Datasheets & Normes CEM (BGE-M3)",
            author_email="operateur@alpha-elec.local",
            source="catalog",
            nodes_snapshot=alpha_chain_2_nodes,
            edges_snapshot=alpha_chain_2_edges,
            created_at=now - timedelta(days=7),
        ),
        ChainVersion(
            id="ver-beta-erp-1",
            chain_id=beta_chain_1.id,
            tenant_id=beta.id,
            version=1,
            summary="Déploiement initial Automatisation ERP Odoo & Mails",
            author_email="ingenieur@beta-erp.local",
            source="catalog",
            nodes_snapshot=beta_chain_1_nodes,
            edges_snapshot=beta_chain_1_edges,
            created_at=now - timedelta(days=4),
        ),
    ])

    # --- 9. Incidents anonymisés (1 actif sur Alpha pour démonstration) ---
    db.add_all([
        Incident(
            id="inc-alpha-1",
            tenant_id=alpha.id,
            chain_id=alpha_chain_1.id,
            node_id="a1-audit",
            node_label="Auditeur Critique",
            severity="error",
            error_code="ERR_CONN_TIMEOUT",
            probable_cause="Timeout > 15s — Connexion refusée sur http://10.10.2.45:8000/v1",
            technical_detail=(
                "http=000 | connect=refused | target=vllm:10.10.2.45:8000 | "
                "model=deepseek-r1-distill-32b | prompt_bytes=anonymized"
            ),
            suggested_action="failover",
            resolved=False,
            created_at=now - timedelta(minutes=6),
        ),
        Incident(
            id="inc-alpha-2",
            tenant_id=alpha.id,
            chain_id=alpha_chain_2.id,
            node_id="a2-verify",
            node_label="Vérification Technique",
            severity="warning",
            error_code="WARN_HIGH_LATENCY",
            probable_cause="Latence élevée transitoire (1 420 ms) lors d'un rechargement de cache KV",
            technical_detail=(
                "http=200 | ttft_ms=1420 | target=llamacpp:localhost:8081 | prompt_bytes=anonymized"
            ),
            suggested_action="retest",
            resolved=True,
            resolved_at=now - timedelta(hours=4),
            created_at=now - timedelta(hours=5),
        ),
    ])

    # --- 10. Télémétrie anonymisée (24h glissantes) ---
    telemetry_rows = []
    for hour_offset in range(23, -1, -1):
        ts = now - timedelta(hours=hour_offset)
        # Alpha STM32
        is_recent_err = hour_offset <= 1
        telemetry_rows.append(
            TelemetryEvent(
                tenant_id=alpha.id,
                chain_id=alpha_chain_1.id,
                node_id="a1-audit" if is_recent_err else "a1-coder",
                event_type="inference",
                latency_ms=15020 if is_recent_err else rng.randint(290, 540),
                ttft_ms=15020 if is_recent_err else rng.randint(190, 360),
                tokens_in=rng.randint(600, 1400),
                tokens_out=0 if is_recent_err else rng.randint(280, 720),
                tokens_per_sec=0.0 if is_recent_err else round(rng.uniform(36.0, 52.0), 1),
                status_code=504 if is_recent_err else 200,
                error_code="ERR_CONN_TIMEOUT" if is_recent_err else None,
                timestamp=ts,
            )
        )
        # Alpha RAG
        telemetry_rows.append(
            TelemetryEvent(
                tenant_id=alpha.id,
                chain_id=alpha_chain_2.id,
                node_id="a2-synth",
                event_type="inference",
                latency_ms=rng.randint(260, 480),
                ttft_ms=rng.randint(180, 310),
                tokens_in=rng.randint(850, 1900),
                tokens_out=rng.randint(240, 560),
                tokens_per_sec=round(rng.uniform(40.0, 51.0), 1),
                status_code=200,
                timestamp=ts,
            )
        )
        # Beta ERP
        telemetry_rows.append(
            TelemetryEvent(
                tenant_id=beta.id,
                chain_id=beta_chain_1.id,
                node_id="b1-extract",
                event_type="inference",
                latency_ms=rng.randint(180, 390),
                ttft_ms=rng.randint(130, 260),
                tokens_in=rng.randint(420, 1100),
                tokens_out=rng.randint(150, 420),
                tokens_per_sec=round(rng.uniform(44.0, 64.0), 1),
                status_code=200,
                timestamp=ts,
            )
        )
    db.add_all(telemetry_rows)

    # --- 11. Journaux d'audit initiaux (zéro prompt brut) ---
    db.add_all([
        AuditLog(
            tenant_id=alpha.id,
            actor_email="operateur@alpha-elec.local",
            action="CHAIN_VERSION_SAVED",
            resource_type="chain",
            resource_id=alpha_chain_1.id,
            status_code=200,
            latency_ms=34,
            detail="Sauvegarde version v2 (ajout nœud RAG BGE-M3)",
            created_at=now - timedelta(days=2),
        ),
        AuditLog(
            tenant_id=alpha.id,
            actor_email="system",
            action="HEALTH_CHECK_FAILED",
            resource_type="connector",
            resource_id=conn_alpha_vllm.id,
            status_code=504,
            latency_ms=15020,
            detail="ERR_CONN_TIMEOUT sur vLLM Audit Critique (prompt non journalisé)",
            created_at=now - timedelta(minutes=6),
        ),
        AuditLog(
            tenant_id=beta.id,
            actor_email="ingenieur@beta-erp.local",
            action="CONNECTOR_TEST_OK",
            resource_type="connector",
            resource_id=conn_beta_litellm.id,
            status_code=200,
            latency_ms=118,
            detail="3 modèles détectés via /v1/models",
            created_at=now - timedelta(minutes=1),
        ),
    ])

    db.commit()
