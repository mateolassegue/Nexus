"""Schémas Pydantic v2 pour l'API REST Tekhnica AI Cockpit."""

from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, ConfigDict, Field


# --- Auth ---
class LoginRequest(BaseModel):
    email: str = Field(..., examples=["operateur@alpha-elec.local"])
    password: str = Field(..., min_length=4)


class TenantMini(BaseModel):
    id: str
    name: str
    slug: str
    industry: str
    accent_color: str
    nas_status: str
    qdrant_collection: str
    embedding_model: str


class UserOut(BaseModel):
    id: str
    email: str
    full_name: str
    role: str
    tenant_id: Optional[str] = None
    tenant: Optional[TenantMini] = None
    last_login_at: Optional[datetime] = None


# --- Tenants & NAS ---
class TenantCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=160)
    slug: str = Field(..., min_length=2, max_length=80)
    industry: str = "Industrie"
    accent_color: str = "#0F294A"
    contact_email: Optional[str] = None
    nas_host: str = "nas-local.lan"
    nas_mount_path: str
    nas_protocol: str = "SMB3 / NFSv4"
    nas_total_gb: float = 1000.0
    embedding_model: str = "BAAI/bge-m3"
    admin_email: Optional[str] = None
    admin_password: Optional[str] = None
    admin_full_name: Optional[str] = None


class TenantUpdate(BaseModel):
    name: Optional[str] = None
    industry: Optional[str] = None
    accent_color: Optional[str] = None
    contact_email: Optional[str] = None
    is_active: Optional[bool] = None


class NasConfigUpdate(BaseModel):
    nas_host: str
    nas_mount_path: str
    nas_protocol: str = "SMB3 / NFSv4"
    embedding_model: str = "BAAI/bge-m3"
    qdrant_collection: Optional[str] = None


class TenantUserCreate(BaseModel):
    email: str = Field(..., min_length=4, max_length=160)
    full_name: str = Field(..., min_length=2, max_length=160)
    password: str = Field(..., min_length=8, max_length=128)


class TenantUserUpdate(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=2, max_length=160)
    password: Optional[str] = Field(default=None, min_length=8, max_length=128)
    is_active: Optional[bool] = None


class TenantUserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    email: str
    full_name: str
    role: str
    tenant_id: Optional[str] = None
    is_active: bool
    last_login_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


class TenantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    slug: str
    industry: str
    accent_color: str
    contact_email: Optional[str] = None
    nas_host: str
    nas_mount_path: str
    nas_protocol: str
    nas_status: str
    nas_used_gb: float
    nas_total_gb: float
    nas_last_check: Optional[datetime] = None
    qdrant_collection: str
    embedding_model: str
    indexed_documents: int
    is_active: bool
    created_at: datetime
    user_count: int = 0
    chain_count: int = 0
    connector_count: int = 0


# --- Connectors ---
class ConnectorCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=160)
    connector_type: str = Field(..., description="llamacpp | ollama | mlx | vllm | litellm | openai_custom")
    base_url: str
    api_key: Optional[str] = None
    default_model: str
    is_simulated: bool = False
    simulated_error: Optional[str] = None


class ConnectorUpdate(BaseModel):
    name: Optional[str] = None
    connector_type: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    default_model: Optional[str] = None
    is_simulated: Optional[bool] = None
    simulated_error: Optional[str] = None


class ConnectorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    tenant_id: str
    name: str
    connector_type: str
    base_url: str
    has_api_key: bool = False
    api_key_masked: Optional[str] = None
    default_model: str
    available_models: List[str] = []
    status: str
    last_latency_ms: Optional[int] = None
    last_error: Optional[str] = None
    last_checked_at: Optional[datetime] = None
    is_simulated: bool
    simulated_error: Optional[str] = None
    updated_at: Optional[datetime] = None


class ConnectorTestResult(BaseModel):
    connector_id: str
    status: str
    latency_ms: Optional[int] = None
    models: List[str] = []
    impacted_chain_ids: List[str] = []
    message: str
    checked_at: datetime


# --- Chains & Versions ---
class ChainCreate(BaseModel):
    name: str
    description: str = ""
    category: str = "Ingénierie"
    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []


class ChainUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None
    nodes: Optional[List[Dict[str, Any]]] = None
    edges: Optional[List[Dict[str, Any]]] = None
    version_summary: Optional[str] = "Modification manuelle"
    save_version: bool = True


class ChainReplaceConnector(BaseModel):
    old_connector_id: str
    new_connector_id: str
    new_model: Optional[str] = None


class NodeFailoverRequest(BaseModel):
    node_id: str
    fallback_connector_id: str
    fallback_model: Optional[str] = None


class ChainOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    tenant_id: str
    name: str
    description: str
    category: str
    preset_id: Optional[str] = None
    status: str
    version: int
    nodes: List[Dict[str, Any]]
    edges: List[Dict[str, Any]]
    avg_latency_ms: int
    avg_tokens_per_sec: float
    success_rate: float
    total_executions: int
    total_tokens: int
    open_incidents: int = 0
    updated_at: datetime


class ChainVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    chain_id: str
    version: int
    summary: str
    author_email: str
    source: str
    created_at: datetime


class IncidentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    chain_id: str
    node_id: str
    node_label: str
    severity: str
    error_code: str
    probable_cause: str
    technical_detail: str
    suggested_action: str
    resolved: bool
    resolved_at: Optional[datetime] = None
    created_at: datetime


# --- Catalog Presets ---
class PresetCreate(BaseModel):
    name: str
    category: str
    short_description: str
    detailed_description: str = ""
    recommended_models: List[str] = []
    tags: List[str] = []
    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []


class PresetUpdate(BaseModel):
    name: Optional[str] = None
    category: Optional[str] = None
    short_description: Optional[str] = None
    detailed_description: Optional[str] = None
    recommended_models: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    nodes: Optional[List[Dict[str, Any]]] = None
    edges: Optional[List[Dict[str, Any]]] = None


class PresetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    category: str
    short_description: str
    detailed_description: str
    recommended_models: List[str]
    tags: List[str]
    nodes: List[Dict[str, Any]]
    edges: List[Dict[str, Any]]


class DeployPresetRequest(BaseModel):
    name: Optional[str] = None
    tenant_id: Optional[str] = None


# --- Chef Orchestrator ---
class ChefPromptRequest(BaseModel):
    message: str = Field(..., min_length=2, max_length=2000)
    use_llm: bool = True


class ChefProposalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    chain_id: str
    user_email: str
    user_request: str
    assistant_reply: str
    action_type: str
    diff_summary: List[Dict[str, Any]]
    before_snapshot: Optional[Dict[str, Any]] = None
    after_snapshot: Optional[Dict[str, Any]] = None
    mode_used: str
    status: str
    created_at: datetime
    decided_at: Optional[datetime] = None


class RagEmbeddingTestRequest(BaseModel):
    sample_text: str = Field(default="Test de connectivité BGE-M3 Tekhnica", min_length=1, max_length=2000)
