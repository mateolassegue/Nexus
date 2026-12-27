export type ChainStatus = 'operational' | 'degraded' | 'down';
export type ConnectorStatus = 'online' | 'degraded' | 'error' | 'unknown';
export type NodeTypeKind = 'input_nas' | 'rag' | 'agent' | 'tool' | 'output';
export type UserRole = 'admin_plateforme' | 'entreprise_user';

export interface TenantMini {
  id: string;
  name: string;
  slug: string;
  industry: string;
  accent_color: string;
  nas_status: string;
  qdrant_collection: string;
  embedding_model: string;
}

export interface User {
  id: string;
  email: string;
  full_name: string;
  role: UserRole;
  tenant_id: string | null;
  tenant: TenantMini | null;
  last_login_at?: string | null;
}

export interface Tenant extends TenantMini {
  contact_email?: string | null;
  nas_host: string;
  nas_mount_path: string;
  nas_protocol: string;
  nas_used_gb: number;
  nas_total_gb: number;
  nas_last_check?: string | null;
  indexed_documents: number;
  is_active: boolean;
  created_at: string;
  user_count: number;
  chain_count: number;
  connector_count: number;
}

export interface Connector {
  id: string;
  tenant_id: string;
  name: string;
  connector_type: 'llamacpp' | 'ollama' | 'mlx' | 'vllm' | 'litellm' | 'openai_custom';
  base_url: string;
  has_api_key: boolean;
  api_key_masked?: string | null;
  default_model: string;
  available_models: string[];
  status: ConnectorStatus;
  last_latency_ms?: number | null;
  last_error?: string | null;
  last_checked_at?: string | null;
  is_simulated: boolean;
  simulated_error?: string | null;
  updated_at?: string | null;
}

export interface ConnectorPreset {
  connector_type: string;
  label: string;
  default_url: string;
  default_model: string;
  description: string;
}

export interface NodeMetrics {
  ttft_ms: number;
  tokens_per_sec: number;
  tokens_total: number;
  success_rate: number;
  executions: number;
}

export interface ChainNodeData {
  [key: string]: unknown;
  label: string;
  node_type: NodeTypeKind;
  role: string;
  system_prompt?: string;
  connector_id?: string;
  connector_type?: string;
  connector_name?: string;
  model?: string;
  temperature?: number;
  max_context?: number;
  timeout_sec?: number;
  status: ChainStatus;
  metrics: NodeMetrics;
  last_error?: string | null;
  last_error_code?: string | null;
  last_error_at?: string | null;
}

export interface ChainNodeDTO {
  id: string;
  type: string;
  position: { x: number; y: number };
  data: ChainNodeData;
}

export interface ChainEdgeDTO {
  id: string;
  source: string;
  target: string;
  animated?: boolean;
  data?: { status?: 'ok' | 'warning' | 'error' };
}

export interface AgentChain {
  id: string;
  tenant_id: string;
  name: string;
  description: string;
  category: string;
  preset_id?: string | null;
  status: ChainStatus;
  version: number;
  nodes: ChainNodeDTO[];
  edges: ChainEdgeDTO[];
  avg_latency_ms: number;
  avg_tokens_per_sec: number;
  success_rate: number;
  total_executions: number;
  total_tokens: number;
  open_incidents: number;
  updated_at: string;
}

export interface ChainVersion {
  id: string;
  chain_id: string;
  version: number;
  summary: string;
  author_email: string;
  source: string;
  created_at: string;
}

export interface Incident {
  id: string;
  chain_id: string;
  node_id: string;
  node_label: string;
  severity: 'warning' | 'error';
  error_code: string;
  probable_cause: string;
  technical_detail: string;
  suggested_action: string;
  resolved: boolean;
  resolved_at?: string | null;
  created_at: string;
}

export interface DiagnosticIssue {
  node_id: string;
  node_label: string;
  status: ChainStatus;
  connector_id?: string;
  connector_name?: string;
  model?: string;
  probable_cause: string;
  error_code: string;
  timestamp: string;
  fallback_options: Array<{
    id: string;
    name: string;
    connector_type: string;
    default_model: string;
  }>;
}

export interface ChainDiagnostics {
  chain_id: string;
  chain_name: string;
  status: ChainStatus;
  issues_count: number;
  issues: DiagnosticIssue[];
  fallback_connectors: Array<{
    id: string;
    name: string;
    connector_type: string;
    default_model: string;
  }>;
  incidents: Incident[];
  anonymized_logs: Array<{
    id: number;
    timestamp: string;
    action: string;
    status_code: number;
    latency_ms: number | null;
    detail: string;
  }>;
  checked_at: string;
}

export interface Preset {
  id: string;
  name: string;
  category: string;
  short_description: string;
  detailed_description: string;
  recommended_models: string[];
  tags: string[];
  nodes: ChainNodeDTO[];
  edges: ChainEdgeDTO[];
}

export interface ChefDiffItem {
  field: string;
  before: string;
  after: string;
}

export interface ChefProposal {
  id: string;
  chain_id: string;
  user_email: string;
  user_request: string;
  assistant_reply: string;
  action_type: 'diagnostic' | 'modify';
  diff_summary: ChefDiffItem[];
  before_snapshot?: { nodes: ChainNodeDTO[]; edges: ChainEdgeDTO[] } | null;
  after_snapshot?: { nodes: ChainNodeDTO[]; edges: ChainEdgeDTO[] } | null;
  mode_used: 'llm' | 'rules';
  status: 'pending' | 'applied' | 'rejected' | 'info';
  created_at: string;
  decided_at?: string | null;
}

export interface DashboardData {
  scope: 'tenant' | 'platform';
  global_status: ChainStatus;
  tenant: Tenant | null;
  tenants: Tenant[];
  kpis: {
    active_chains: number;
    operational_chains: number;
    down_chains: number;
    degraded_chains: number;
    connectors_total: number;
    connectors_online: number;
    open_incidents: number;
    avg_latency_ms: number;
    avg_success_rate: number;
    total_executions: number;
    total_tokens: number;
  };
  chains: Array<{
    id: string;
    tenant_id: string;
    name: string;
    category: string;
    status: ChainStatus;
    version: number;
    node_count: number;
    avg_latency_ms: number;
    avg_tokens_per_sec: number;
    success_rate: number;
    total_executions: number;
    open_incidents: number;
    updated_at: string;
  }>;
  incidents: Array<{
    id: string;
    chain_id: string;
    node_id: string;
    node_label: string;
    severity: string;
    error_code: string;
    probable_cause: string;
    suggested_action: string;
    created_at: string;
  }>;
  telemetry_series: Array<{
    hour: string;
    latency_ms: number;
    tokens: number;
    errors: number;
    calls: number;
  }>;
  recent_logs: Array<{
    id: number;
    actor_email: string;
    action: string;
    resource_type: string;
    status_code: number;
    latency_ms: number | null;
    detail: string;
    created_at: string;
  }>;
}

export interface ClusterAvatarSpec {
  skin: string;
  hair: string;
  suit: string;
  accent: string;
  accessory: 'glasses' | 'headset' | 'stylus' | 'none' | string;
}

export interface ClusterModel {
  id: string;
  name: string;
  office_zone: string;
  role: string;
  is_chef: boolean;
  assigned?: boolean;
  active: boolean;
  vram_gb: number;
  param_size: string;
  quant: string;
  ctx: string;
  runner: string;
  gpu_label: string;
  capabilities: string[];
  tps: string;
  latency: string;
  tasks: number;
  desc: string;
  avatar: ClusterAvatarSpec;
}

export interface ClusterGpuInfo {
  index: number;
  name: string;
  vram_total_gb: number;
  vram_used_gb: number;
  vram_free_gb: number;
  utilization_pct: number;
  temperature_c: number;
  power_w: number | null;
  power_limit_w: number | null;
}

export interface ClusterNetworkInfo {
  hostname: string;
  lan_ip: string;
  active_port: number;
  access_url: string;
  local_url: string;
  public_url?: string | null;
  public_tunnel_active?: boolean;
  public_tunnel_managed?: boolean;
  api_url_lan?: string;
  api_url_local?: string;
  api_url_public?: string | null;
  port_candidates: number[];
  port_fallback_used: boolean;
}

export interface ResourceMemoryEnv {
  label: string;
  mode: 'auto' | 'manual';
  manual_limit_gb: number | null;
  reserve_os_gb: number;
  physical_total_gb: number;
  ram_total_gb: number;
  ram_used_gb: number;
  ram_free_gb: number;
  gpu_total_gb: number;
  gpu_used_gb: number;
  gpu_free_gb: number;
  is_unified_memory: boolean;
  other_programs_gb: number;
  models_loaded_gb: number;
  models_vram_gb: number;
  models_ram_gb: number;
  dynamic_max_gb: number;
  effective_budget_gb: number;
  headroom_now_gb: number;
  budget_used_pct: number;
  capped_by_live_load: boolean;
  recommended_max_models: number;
}

export interface ResourceStorageEnv {
  label: string;
  mode: 'auto' | 'manual';
  manual_limit_gb: number | null;
  reserve_os_gb: number;
  disk_total_gb: number;
  disk_used_gb: number;
  disk_free_gb: number;
  other_disk_used_gb: number;
  nexus_total_gb: number;
  breakdown: {
    models_disk_gb: number;
    ai_memory_gb: number;
    presets_and_chains_gb: number;
    app_runtime_gb?: number;
    ai_memory_mb: number;
    presets_and_chains_mb: number;
    app_runtime_mb?: number;
  };
  counts: {
    models_installed: number;
    vault_files: number;
    nas_files: number;
    presets: number;
    enterprise_templates: number;
    active_chains: number;
  };
  dynamic_max_gb: number;
  effective_budget_gb: number;
  remaining_gb: number;
  budget_used_pct: number;
  capped_by_free_space: boolean;
}

export interface ModelCompatibilityItem {
  id: string;
  role: string;
  specialty: string;
  required_gb: number;
  installed: boolean;
  loaded: boolean;
  fits_memory_budget: boolean;
  fits_now: boolean;
  fits_storage: boolean;
  tier: 'gpu_optimal' | 'ram_offload' | 'too_large';
}

export interface OrchestratorCandidate {
  id: string;
  tier: string;
  perf_score: number;
  recommendation_score: number;
  title: string;
  required_gb: number;
  summary: string;
  strengths: string[];
  installed: boolean;
  loaded: boolean;
  fits_memory: boolean;
  fits_gpu_fast: boolean;
  fits_storage: boolean;
  boss_share_pct: number;
  remaining_for_workers_gb: number;
  remaining_after_workers_gb: number;
  max_worker_label: string;
  ref_kind: string;
  recommended: boolean;
}

export interface OnboardingStarterIntent {
  label: string;
  prompt: string;
  pole: string;
}

export interface ClusterOnboarding {
  state: 'needs_orchestrator' | 'needs_chains' | 'ready';
  clean_start: boolean;
  ollama_online: boolean;
  orchestrator_mode: 'auto' | 'manual';
  elastic_active: boolean;
  configured_orchestrator: string | null;
  nominal_orchestrator: string | null;
  scale_reason: string | null;
  orchestrator_installed: boolean;
  orchestrator_loaded: boolean;
  chains_count: number;
  active_workers_gb: number;
  analysis_summary: {
    memory_budget_gb: number;
    gpu_total_gb: number;
    ram_free_gb: number;
    ram_total_gb: number;
    storage_remaining_gb: number;
    storage_free_gb: number;
    recommended_max_models: number;
  };
  recommended_orchestrator: OrchestratorCandidate;
  orchestrator_candidates: OrchestratorCandidate[];
  starter_intents: OnboardingStarterIntent[];
}

export interface HardwareTierInfo {
  id: string;
  name: string;
  boss_model: string;
  embedding_model: string;
  recommended_max_models: number;
  multi_agent_strategy: string;
}

export interface ClusterResources {
  scanned_at: string;
  hardware_tier?: HardwareTierInfo;
  network: ClusterNetworkInfo;
  memory_env: ResourceMemoryEnv;
  storage_env: ResourceStorageEnv;
  model_compatibility: ModelCompatibilityItem[];
}

export interface ModelPullProgress {
  model: string;
  status: 'starting' | 'downloading' | 'completed' | 'error';
  stage: string;
  percent: number;
  completed_gb: number;
  total_gb: number;
  speed_mb_s: number;
  source: string;
  error?: string | null;
  started_at?: number | null;
  updated_at?: number | null;
  finished_at?: number | null;
}

export interface NexusActivityState {
  state: 'offline' | 'active' | 'replied' | 'error' | 'idle';
  label: string;
  detail: string;
  active_count: number;
  elapsed_ms: number;
}

export interface ClusterStatus {
  ollama_online: boolean;
  ollama_url: string;
  cluster_label: string;
  hardware_profile?: string;
  recommended_max_models?: number;
  vram_total_gb: number;
  vram_used_gb: number;
  vram_free_gb: number;
  vram_pct: number;
  storage_total_gb?: number;
  storage_used_gb?: number;
  storage_free_gb?: number;
  storage_pct?: number;
  models_disk_gb?: number;
  archive_files_count?: number;
  gpu_util_pct: number;
  gpu_temp_c: number;
  power_w: number | null;
  power_limit_w: number | null;
  global_tps: number;
  total_tasks: number;
  active_count: number;
  inactive_count: number;
  assigned_models?: string[];
  missing_models?: string[];
  gpus: ClusterGpuInfo[];
  models: ClusterModel[];
  model_pulls?: ModelPullProgress[];
  nexus_activity?: NexusActivityState;
  network?: ClusterNetworkInfo;
  resources?: ClusterResources;
  onboarding?: ClusterOnboarding;
}

export interface ChainRunStep {
  node_id: string;
  label: string;
  node_type: string;
  status: 'ok' | 'error';
  mode?: string;
  connector?: string;
  model?: string;
  latency_ms?: number;
  tokens_in?: number;
  tokens_out?: number;
  tokens_per_sec?: number;
  hits_count?: number;
  sources?: string[];
  preview?: string;
  output?: string;
  error?: string;
}

export interface ChainRunResult {
  chain_id: string;
  chain_name: string;
  run_status: 'completed' | 'failed';
  failed_node_id?: string | null;
  total_latency_ms: number;
  total_tokens: number;
  rag_sources: Array<{ source: string; score: number; excerpt: string }>;
  final_output: string;
  steps: ChainRunStep[];
  chain_status: ChainStatus;
}
