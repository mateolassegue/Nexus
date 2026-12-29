"""Modèles relationnels multi-tenant de Tekhnica AI Cockpit."""

from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Tenant(Base):
    """Entreprise cliente isolée (multi-tenant strict)."""

    __tablename__ = "tenants"

    id = Column(String(64), primary_key=True, index=True)
    name = Column(String(160), nullable=False)
    slug = Column(String(80), unique=True, nullable=False, index=True)
    industry = Column(String(120), nullable=False, default="Industrie")
    accent_color = Column(String(20), nullable=False, default="#0F294A")
    contact_email = Column(String(160), nullable=True)

    # Configuration NAS & RAG dédiée
    nas_host = Column(String(255), nullable=False, default="nas-local.lan")
    nas_mount_path = Column(String(255), nullable=False)
    nas_protocol = Column(String(32), nullable=False, default="SMB3 / NFSv4")
    nas_status = Column(String(32), nullable=False, default="connected")  # connected | degraded | offline
    nas_used_gb = Column(Float, nullable=False, default=120.0)
    nas_total_gb = Column(Float, nullable=False, default=1000.0)
    nas_last_check = Column(DateTime(timezone=True), default=utcnow)

    qdrant_collection = Column(String(120), nullable=False)
    embedding_model = Column(String(120), nullable=False, default="BAAI/bge-m3")
    indexed_documents = Column(Integer, nullable=False, default=0)

    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    users = relationship("User", back_populates="tenant", cascade="all, delete-orphan")
    connectors = relationship("Connector", back_populates="tenant", cascade="all, delete-orphan")
    chains = relationship("AgentChain", back_populates="tenant", cascade="all, delete-orphan")


class User(Base):
    """Utilisateur authentifié (admin_plateforme ou entreprise_user)."""

    __tablename__ = "users"

    id = Column(String(64), primary_key=True, index=True)
    email = Column(String(160), unique=True, nullable=False, index=True)
    full_name = Column(String(160), nullable=False)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(32), nullable=False, default="entreprise_user")  # admin_plateforme | entreprise_user
    tenant_id = Column(String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=True, index=True)
    is_active = Column(Boolean, nullable=False, default=True)
    last_login_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    tenant = relationship("Tenant", back_populates="users")


class Connector(Base):
    """Connecteur moteur IA compatible OpenAI (/v1), isolé par entreprise."""

    __tablename__ = "connectors"

    id = Column(String(64), primary_key=True, index=True)
    tenant_id = Column(String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(160), nullable=False)
    connector_type = Column(String(40), nullable=False)  # llamacpp | ollama | mlx | vllm | litellm | openai_custom
    base_url = Column(String(255), nullable=False)
    api_key_encrypted = Column(Text, nullable=True)
    default_model = Column(String(160), nullable=False)
    available_models = Column(JSON, nullable=False, default=list)

    status = Column(String(32), nullable=False, default="unknown")  # online | degraded | error | unknown
    last_latency_ms = Column(Integer, nullable=True)
    last_error = Column(String(255), nullable=True)
    last_checked_at = Column(DateTime(timezone=True), nullable=True)
    is_simulated = Column(Boolean, nullable=False, default=True)
    simulated_error = Column(String(255), nullable=True)

    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    tenant = relationship("Tenant", back_populates="connectors")


class AgentChain(Base):
    """Chaîne d'agents IA (graphe React Flow) appartenant à une entreprise."""

    __tablename__ = "agent_chains"

    id = Column(String(64), primary_key=True, index=True)
    tenant_id = Column(String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(180), nullable=False)
    description = Column(Text, nullable=False, default="")
    category = Column(String(80), nullable=False, default="Ingénierie")
    preset_id = Column(String(64), nullable=True)

    status = Column(String(32), nullable=False, default="operational")  # operational | degraded | down
    version = Column(Integer, nullable=False, default=1)
    nodes = Column(JSON, nullable=False, default=list)
    edges = Column(JSON, nullable=False, default=list)

    # Agrégats rapides pour le dashboard
    avg_latency_ms = Column(Integer, nullable=False, default=0)
    avg_tokens_per_sec = Column(Float, nullable=False, default=0.0)
    success_rate = Column(Float, nullable=False, default=100.0)
    total_executions = Column(Integer, nullable=False, default=0)
    total_tokens = Column(Integer, nullable=False, default=0)

    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    tenant = relationship("Tenant", back_populates="chains")
    versions = relationship("ChainVersion", back_populates="chain", cascade="all, delete-orphan")
    incidents = relationship("Incident", back_populates="chain", cascade="all, delete-orphan")


class ChainVersion(Base):
    """Historique de versions d'une chaîne pour retour arrière en 1 clic."""

    __tablename__ = "chain_versions"
    __table_args__ = (UniqueConstraint("chain_id", "version", name="uq_chain_version"),)

    id = Column(String(64), primary_key=True, index=True)
    chain_id = Column(String(64), ForeignKey("agent_chains.id", ondelete="CASCADE"), nullable=False, index=True)
    tenant_id = Column(String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    version = Column(Integer, nullable=False)
    summary = Column(String(255), nullable=False)
    author_email = Column(String(160), nullable=False)
    source = Column(String(32), nullable=False, default="manual")  # manual | chef | rollback | seed | catalog
    nodes_snapshot = Column(JSON, nullable=False)
    edges_snapshot = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    chain = relationship("AgentChain", back_populates="versions")


class Incident(Base):
    """Incident technique anonymisé (sans contenu brut de prompt)."""

    __tablename__ = "incidents"

    id = Column(String(64), primary_key=True, index=True)
    tenant_id = Column(String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    chain_id = Column(String(64), ForeignKey("agent_chains.id", ondelete="CASCADE"), nullable=False, index=True)
    node_id = Column(String(64), nullable=False)
    node_label = Column(String(160), nullable=False)
    severity = Column(String(24), nullable=False, default="error")  # warning | error
    error_code = Column(String(64), nullable=False)
    probable_cause = Column(String(255), nullable=False)
    technical_detail = Column(Text, nullable=False, default="")
    suggested_action = Column(String(120), nullable=False, default="retest")
    resolved = Column(Boolean, nullable=False, default=False)
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    chain = relationship("AgentChain", back_populates="incidents")


class TelemetryEvent(Base):
    """Télémétrie anonymisée (métadonnées uniquement : latence, tokens, code)."""

    __tablename__ = "telemetry_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    chain_id = Column(String(64), ForeignKey("agent_chains.id", ondelete="CASCADE"), nullable=False, index=True)
    node_id = Column(String(64), nullable=True)
    event_type = Column(String(48), nullable=False, default="inference")
    latency_ms = Column(Integer, nullable=False, default=0)
    ttft_ms = Column(Integer, nullable=False, default=0)
    tokens_in = Column(Integer, nullable=False, default=0)
    tokens_out = Column(Integer, nullable=False, default=0)
    tokens_per_sec = Column(Float, nullable=False, default=0.0)
    status_code = Column(Integer, nullable=False, default=200)
    error_code = Column(String(64), nullable=True)
    timestamp = Column(DateTime(timezone=True), default=utcnow, index=True)


class Preset(Base):
    """Modèle de chaîne global géré par l'admin plateforme."""

    __tablename__ = "presets"

    id = Column(String(64), primary_key=True, index=True)
    name = Column(String(180), nullable=False)
    category = Column(String(80), nullable=False, index=True)
    short_description = Column(String(300), nullable=False)
    detailed_description = Column(Text, nullable=False, default="")
    recommended_models = Column(JSON, nullable=False, default=list)
    tags = Column(JSON, nullable=False, default=list)
    nodes = Column(JSON, nullable=False, default=list)
    edges = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class ChefProposal(Base):
    """Proposition structurée Avant/Après générée par l'agent Chef."""

    __tablename__ = "chef_proposals"

    id = Column(String(64), primary_key=True, index=True)
    tenant_id = Column(String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    chain_id = Column(String(64), ForeignKey("agent_chains.id", ondelete="CASCADE"), nullable=False, index=True)
    user_email = Column(String(160), nullable=False)
    user_request = Column(Text, nullable=False)
    assistant_reply = Column(Text, nullable=False)
    action_type = Column(String(48), nullable=False, default="diagnostic")  # diagnostic | modify
    diff_summary = Column(JSON, nullable=False, default=list)
    before_snapshot = Column(JSON, nullable=True)
    after_snapshot = Column(JSON, nullable=True)
    mode_used = Column(String(32), nullable=False, default="rules")  # llm | rules
    status = Column(String(24), nullable=False, default="pending")  # pending | applied | rejected | info
    created_at = Column(DateTime(timezone=True), default=utcnow)
    decided_at = Column(DateTime(timezone=True), nullable=True)


class AuditLog(Base):
    """Journal d'audit strictement technique (jamais de prompts bruts)."""

    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String(64), nullable=True, index=True)
    actor_email = Column(String(160), nullable=False)
    action = Column(String(80), nullable=False)
    resource_type = Column(String(48), nullable=False)
    resource_id = Column(String(80), nullable=True)
    status_code = Column(Integer, nullable=False, default=200)
    latency_ms = Column(Integer, nullable=True)
    detail = Column(String(255), nullable=False, default="")
    created_at = Column(DateTime(timezone=True), default=utcnow, index=True)


class InboundApiKey(Base):
    """Clé API entrante distribuée aux applications clientes pour appeler Nexus."""

    __tablename__ = "inbound_api_keys"

    id = Column(String(64), primary_key=True)
    tenant_id = Column(String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    label = Column(String(160), nullable=False)
    key_prefix = Column(String(24), nullable=False)
    key_hash = Column(String(128), nullable=False, unique=True, index=True)
    key_encrypted = Column(Text, nullable=True)
    scope = Column(String(80), nullable=False, default="chains:run")
    is_active = Column(Boolean, nullable=False, default=True)
    created_by_email = Column(String(160), nullable=False)
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class ClientRecord(Base):
    """Fiche client structurée en SQLite (synchronisée en Markdown dans le coffre Obsidian)."""

    __tablename__ = "client_records"

    id = Column(String(64), primary_key=True)
    tenant_id = Column(String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(160), nullable=False)
    company = Column(String(160), nullable=False, default="")
    email = Column(String(160), nullable=False, default="")
    phone = Column(String(64), nullable=False, default="")
    status = Column(String(32), nullable=False, default="actif")  # prospect | actif | inactif
    tags_json = Column(Text, nullable=False, default="[]")
    notes = Column(Text, nullable=False, default="")
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PromptTrace(Base):
    """Trace structurée d'exécution d'un prompt (modèles, durées, chaîne et échanges intermédiaires)."""

    __tablename__ = "prompt_traces"

    id = Column(String(64), primary_key=True, index=True)
    tenant_id = Column(String(64), nullable=True, index=True)
    actor_email = Column(String(160), nullable=False, default="system")
    source = Column(String(48), nullable=False, default="inbound_api")  # inbound_api | chain_run | chef_chat
    prompt_text = Column(Text, nullable=False, default="")
    final_output = Column(Text, nullable=False, default="")
    chain_id = Column(String(64), nullable=True)
    chain_name = Column(String(180), nullable=True)
    route_type = Column(String(48), nullable=False, default="boss_direct")
    tier_id = Column(String(16), nullable=True)
    status = Column(String(24), nullable=False, default="completed")  # completed | failed
    total_latency_ms = Column(Integer, nullable=False, default=0)
    total_tokens = Column(Integer, nullable=False, default=0)
    models_used = Column(JSON, nullable=False, default=list)
    steps = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime(timezone=True), default=utcnow, index=True)


class LearnedRoutine(Base):
    """Mémoire procédurale des routines & plans réussis (algorithme hybride lexical + bge-m3)."""

    __tablename__ = "learned_routines"

    id = Column(String(64), primary_key=True, index=True)
    tenant_id = Column(String(64), nullable=True, index=True)
    prompt_raw = Column(Text, nullable=False)
    prompt_norm = Column(Text, nullable=False, index=True)
    embedding = Column(JSON, nullable=True)  # vecteur bge-m3 normalisé (optionnel si hors-ligne)
    kind = Column(String(32), nullable=False, default="specialist")  # dynamic_plan | specialist | tool_routine | static_qa
    routed_to = Column(String(80), nullable=False, default="direct")
    plan_steps = Column(JSON, nullable=False, default=list)  # [{agent_key, objective, tools}]
    tools_used = Column(JSON, nullable=False, default=list)
    cached_reply = Column(Text, nullable=True)  # uniquement pour static_qa sûr
    hit_count = Column(Integer, nullable=False, default=1)
    success_count = Column(Integer, nullable=False, default=1)
    last_used_at = Column(DateTime(timezone=True), default=utcnow, index=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)
