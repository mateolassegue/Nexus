import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  Cpu,
  Download,
  FileText,
  GitBranch,
  HardDrive,
  Loader2,
  LogOut,
  MessageSquare,
  Search,
  Server,
  Settings,
  Shield,
  Workflow,
  X,
} from 'lucide-react';
import { apiFetch, withTenantParam } from '../lib/api';
import { useAuth } from '../lib/auth';
import { formatTimeFr } from '../lib/format';
import { ClusterStatus } from '../types';
import { PromptTraceEntry, PromptTracesTab } from './PromptTracesTab';
import { SettingsModal } from './SettingsModal';

interface AuditLogEntry {
  id: number;
  actor_email: string;
  action: string;
  resource_type: string;
  status_code: number;
  latency_ms: number | null;
  detail: string;
  created_at: string;
}

type LogCategory =
  | 'all'
  | 'cluster'
  | 'prompts'
  | 'orchestrator'
  | 'chains'
  | 'security'
  | 'errors';

interface LogCategoryMeta {
  id: LogCategory;
  label: string;
  badgeClass: string;
}

const LOG_CATEGORIES: LogCategoryMeta[] = [
  { id: 'all', label: 'Tout', badgeClass: 'bg-surface-container-high text-on-surface' },
  {
    id: 'cluster',
    label: 'Administration du cluster',
    badgeClass: 'bg-primary/15 text-primary border-primary/30',
  },
  {
    id: 'prompts',
    label: 'Prompts envoyés',
    badgeClass: 'bg-sky-500/15 text-sky-400 border-sky-500/30',
  },
  {
    id: 'orchestrator',
    label: "Décisions de l'orchestrateur",
    badgeClass: 'bg-violet-500/15 text-violet-400 border-violet-500/30',
  },
  {
    id: 'chains',
    label: 'Chaînes & connecteurs',
    badgeClass: 'bg-emerald-500/15 text-emerald-400 border-emerald-500/30',
  },
  {
    id: 'security',
    label: 'Sécurité & accès',
    badgeClass: 'bg-amber-500/15 text-amber-400 border-amber-500/30',
  },
  {
    id: 'errors',
    label: 'Erreurs',
    badgeClass: 'bg-error/15 text-error border-error/30',
  },
];

function classifyLog(entry: AuditLogEntry): Exclude<LogCategory, 'all' | 'errors'> {
  const a = entry.action.toUpperCase();
  const r = (entry.resource_type || '').toLowerCase();

  if (
    r === 'cluster' ||
    a.startsWith('MODEL_') ||
    a.startsWith('CLUSTER_') ||
    a.includes('VRAM')
  ) {
    return 'cluster';
  }
  if (
    a.startsWith('CHEF_') ||
    a.startsWith('ORCHESTRATOR_') ||
    a === 'NODE_FAILOVER'
  ) {
    return 'orchestrator';
  }
  if (
    a.includes('CHAIN_RUN') ||
    a.startsWith('RAG_SEARCH') ||
    a.startsWith('RAG_INDEX') ||
    a.startsWith('RAG_EMBEDDING') ||
    a.includes('PROMPT')
  ) {
    return 'prompts';
  }
  if (
    a.startsWith('LOGIN_') ||
    a.startsWith('USER_') ||
    a.startsWith('TENANT_')
  ) {
    return 'security';
  }
  return 'chains';
}

function matchesLogFilter(entry: AuditLogEntry, filter: LogCategory): boolean {
  if (filter === 'all') return true;
  if (filter === 'errors') return entry.status_code >= 400;
  const a = entry.action.toUpperCase();
  // Les requêtes envoyées à l'orchestrateur comptent aussi dans "Prompts envoyés"
  if (filter === 'prompts' && a === 'CHEF_PROPOSAL_CREATED') return true;
  return classifyLog(entry) === filter;
}

function categoryLabel(cat: Exclude<LogCategory, 'all' | 'errors'>): string {
  switch (cat) {
    case 'cluster':
      return 'Cluster';
    case 'prompts':
      return 'Prompt';
    case 'orchestrator':
      return 'Orchestrateur';
    case 'chains':
      return 'Chaîne';
    case 'security':
      return 'Sécurité';
  }
}

function categoryBadgeStyle(cat: Exclude<LogCategory, 'all' | 'errors'>): string {
  switch (cat) {
    case 'cluster':
      return 'border-primary/30 bg-primary/10 text-primary';
    case 'prompts':
      return 'border-sky-500/30 bg-sky-500/10 text-sky-400';
    case 'orchestrator':
      return 'border-violet-500/30 bg-violet-500/10 text-violet-400';
    case 'chains':
      return 'border-emerald-500/30 bg-emerald-500/10 text-emerald-400';
    case 'security':
      return 'border-amber-500/30 bg-amber-500/10 text-amber-400';
  }
}

function fmtFr(n: number): string {
  return n.toFixed(1).replace('.', ',');
}

export const Layout: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { user, logout, activeTenantId, setActiveTenantId, availableTenants } = useAuth();
  const navigate = useNavigate();
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [logsOpen, setLogsOpen] = useState(false);
  const [logsTab, setLogsTab] = useState<'audit' | 'traces'>('traces');
  const [logs, setLogs] = useState<AuditLogEntry[]>([]);
  const [promptTraces, setPromptTraces] = useState<PromptTraceEntry[]>([]);
  const [logFilter, setLogFilter] = useState<LogCategory>('all');
  const [logSearch, setLogSearch] = useState('');
  const [cluster, setCluster] = useState<ClusterStatus | null>(null);
  const [pullsOpen, setPullsOpen] = useState(false);
  const [triggeringPull, setTriggeringPull] = useState<string | null>(null);
  const pullsRef = useRef<HTMLDivElement | null>(null);

  const isAdmin = user?.role === 'admin_plateforme';
  const modelPulls = cluster?.model_pulls || [];
  const activePulls = useMemo(
    () => modelPulls.filter((p) => p.status === 'starting' || p.status === 'downloading'),
    [modelPulls],
  );
  const hasActivePulls = activePulls.length > 0;
  const nexusActivity = cluster?.nexus_activity;
  const isNexusBusy = nexusActivity?.state === 'active' || nexusActivity?.state === 'replied';

  const fetchCluster = () => {
    apiFetch<ClusterStatus>('/api/cluster/status').then(setCluster).catch(() => {});
  };

  useEffect(() => {
    fetchCluster();
    const intervalMs = hasActivePulls || pullsOpen || isNexusBusy ? 1500 : 3000;
    const timer = setInterval(fetchCluster, intervalMs);
    return () => clearInterval(timer);
  }, [hasActivePulls, pullsOpen, isNexusBusy]);

  useEffect(() => {
    if (!pullsOpen) return;
    const onDocClick = (e: MouseEvent) => {
      if (pullsRef.current && !pullsRef.current.contains(e.target as Node)) {
        setPullsOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setPullsOpen(false);
    };
    document.addEventListener('mousedown', onDocClick);
    window.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDocClick);
      window.removeEventListener('keydown', onKey);
    };
  }, [pullsOpen]);

  const handleQuickPull = async (modelName: string) => {
    if (!modelName || triggeringPull) return;
    setTriggeringPull(modelName);
    try {
      await apiFetch('/api/cluster/models/pull', {
        method: 'POST',
        body: JSON.stringify({ model: modelName }),
      });
    } catch {
      // statut affiché via model_pulls
    } finally {
      setTriggeringPull(null);
      fetchCluster();
    }
  };

  const fetchLogs = async () => {
    const tenantArg = isAdmin ? activeTenantId : null;
    const [auditRes, tracesRes] = await Promise.allSettled([
      apiFetch<AuditLogEntry[]>(withTenantParam('/api/rag/audit-logs?limit=120', tenantArg)),
      apiFetch<PromptTraceEntry[]>(withTenantParam('/api/rag/prompt-traces?limit=60', tenantArg)),
    ]);
    if (auditRes.status === 'fulfilled') setLogs(auditRes.value);
    if (tracesRes.status === 'fulfilled') setPromptTraces(tracesRes.value);
  };

  const openLogs = async () => {
    setLogsTab('traces');
    setLogsOpen(true);
    await fetchLogs();
  };

  const runningTracesCount = useMemo(
    () => promptTraces.filter((t) => t.status === 'running').length,
    [promptTraces],
  );

  useEffect(() => {
    if (!logsOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setLogsOpen(false);
    };
    window.addEventListener('keydown', onKeyDown);
    const pollMs = logsTab === 'traces' || runningTracesCount > 0 ? 1000 : 3000;
    const timer = setInterval(fetchLogs, pollMs);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      clearInterval(timer);
    };
  }, [logsOpen, logsTab, runningTracesCount, activeTenantId]);

  const categoryCounts = useMemo(() => {
    const counts: Record<LogCategory, number> = {
      all: logs.length,
      cluster: 0,
      prompts: 0,
      orchestrator: 0,
      chains: 0,
      security: 0,
      errors: 0,
    };
    for (const entry of logs) {
      if (matchesLogFilter(entry, 'cluster')) counts.cluster++;
      if (matchesLogFilter(entry, 'prompts')) counts.prompts++;
      if (matchesLogFilter(entry, 'orchestrator')) counts.orchestrator++;
      if (matchesLogFilter(entry, 'chains')) counts.chains++;
      if (matchesLogFilter(entry, 'security')) counts.security++;
      if (matchesLogFilter(entry, 'errors')) counts.errors++;
    }
    return counts;
  }, [logs]);

  const filteredLogs = useMemo(() => {
    const q = logSearch.trim().toLowerCase();
    return logs.filter((entry) => {
      if (!matchesLogFilter(entry, logFilter)) return false;
      if (!q) return true;
      return (
        entry.action.toLowerCase().includes(q) ||
        entry.detail.toLowerCase().includes(q) ||
        entry.actor_email.toLowerCase().includes(q) ||
        String(entry.status_code).includes(q)
      );
    });
  }, [logs, logFilter, logSearch]);

  const handleLogout = async () => {
    await logout();
    navigate('/login');
  };

  const vramPct = cluster?.vram_pct ?? 0;
  const storagePct = cluster?.storage_pct ?? 0;
  const primaryActivePull = activePulls[0] || null;
  const recentCompletedPull = !primaryActivePull
    ? modelPulls.find((p) => p.status === 'completed') || null
    : null;
  const recentErrorPull = !primaryActivePull
    ? modelPulls.find((p) => p.status === 'error') || null
    : null;
  const missingModels = cluster?.missing_models || [];
  const installedCount = cluster?.models?.length ?? 0;

  return (
    <div className="flex min-h-screen flex-col bg-surface text-on-surface">
      {/* Barre unique fusionnée : Nexus | Installations modèles | Capacité VRAM | Stockage | Compte | Log | Paramètres | Exit */}
      <header className="sticky top-0 z-40 flex h-14 shrink-0 items-center justify-between gap-3 border-b border-outline-variant bg-surface-container-lowest px-5">
        {/* Gauche : Nexus + Suivi temps réel des installations de modèles */}
        <div className="flex min-w-0 items-center gap-3">
          <Link to="/" className="flex shrink-0 items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-md bg-primary text-on-primary">
              <Cpu className="h-4 w-4" />
            </div>
            <span className="font-headline text-base font-bold tracking-tight text-on-surface">
              Nexus
            </span>
          </Link>

          {/* État temps réel de Nexus : Inactif | Actif | Répondu | Erreur | Hors ligne */}
          {(() => {
            const act = nexusActivity || {
              state: cluster?.ollama_online ? 'idle' : 'offline',
              label: cluster?.ollama_online ? 'Inactif' : 'Hors ligne',
              detail: cluster?.ollama_online ? 'Prêt à recevoir un prompt' : 'Ollama non détecté',
              active_count: 0,
              elapsed_ms: 0,
            };
            const durLabel =
              act.elapsed_ms >= 1000
                ? `${(act.elapsed_ms / 1000).toFixed(1).replace('.', ',')} s`
                : act.elapsed_ms > 0
                  ? `${act.elapsed_ms} ms`
                  : '';
            const pillStyle =
              act.state === 'active'
                ? 'border-primary/50 bg-primary/15 text-primary shadow-sm'
                : act.state === 'replied'
                  ? 'border-success/40 bg-success/12 text-success'
                  : act.state === 'error' || act.state === 'offline'
                    ? 'border-error/40 bg-error/10 text-error'
                    : 'border-outline-variant bg-surface-container-low text-on-surface-variant hover:text-on-surface';
            return (
              <button
                type="button"
                onClick={openLogs}
                title={`État Nexus : ${act.label}${act.detail ? ` — ${act.detail}` : ''} (cliquer pour ouvrir les flux)`}
                className={`inline-flex max-w-[230px] items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-semibold transition ${pillStyle}`}
              >
                {act.state === 'active' ? (
                  <Loader2 className="h-3 w-3 shrink-0 animate-spin" />
                ) : act.state === 'replied' ? (
                  <CheckCircle2 className="h-3 w-3 shrink-0" />
                ) : act.state === 'error' || act.state === 'offline' ? (
                  <span className="h-2 w-2 shrink-0 rounded-full bg-error" />
                ) : (
                  <span className="h-2 w-2 shrink-0 rounded-full bg-success/80" />
                )}
                <span className="shrink-0">
                  {act.label}
                  {act.state === 'active' && act.active_count > 1 ? ` (${act.active_count})` : ''}
                </span>
                {act.state === 'active' && act.detail && (
                  <span className="hidden truncate font-normal opacity-85 xl:inline">
                    · {act.detail}
                  </span>
                )}
                {(act.state === 'active' || act.state === 'replied') && durLabel && (
                  <span className="shrink-0 font-mono text-[10px] tabular-nums opacity-85">
                    {durLabel}
                  </span>
                )}
              </button>
            );
          })()}

          <div className="hidden h-5 w-px bg-outline-variant sm:block" />

          {/* Suivi des installations de modèles (barre en haut + popover détaillé) */}
          <div ref={pullsRef} className="relative">
            <button
              type="button"
              onClick={() => {
                setPullsOpen((o) => !o);
                fetchCluster();
              }}
              title="Suivi des installations de modèles Ollama"
              className={`inline-flex items-center gap-2 rounded-lg border px-2.5 py-1 text-[11px] transition ${
                primaryActivePull
                  ? 'border-primary/50 bg-primary/12 text-on-surface shadow-sm'
                  : recentErrorPull
                    ? 'border-error/40 bg-error/10 text-error'
                    : recentCompletedPull
                      ? 'border-success/40 bg-success/10 text-success'
                      : missingModels.length > 0
                        ? 'border-amber-500/40 bg-amber-500/10 text-amber-400 hover:bg-amber-500/15'
                        : 'border-outline-variant bg-surface-container-low text-on-surface-variant hover:bg-surface-container-high hover:text-on-surface'
              }`}
            >
              {primaryActivePull ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-primary" />
                  <span className="max-w-[130px] truncate font-mono text-[11px] font-semibold text-on-surface">
                    {primaryActivePull.model}
                  </span>
                  <div className="hidden h-1.5 w-16 overflow-hidden rounded-full bg-surface-container-high sm:block">
                    <div
                      className="h-full rounded-full bg-primary transition-all duration-300"
                      style={{ width: `${Math.max(5, primaryActivePull.percent)}%` }}
                    />
                  </div>
                  <span className="font-mono text-[10px] font-bold tabular-nums text-primary">
                    {primaryActivePull.percent}%
                  </span>
                  {activePulls.length > 1 && (
                    <span className="rounded bg-primary/20 px-1 font-mono text-[9px] font-bold text-primary">
                      +{activePulls.length - 1}
                    </span>
                  )}
                </>
              ) : recentErrorPull ? (
                <>
                  <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                  <span className="max-w-[140px] truncate font-medium">
                    Échec {recentErrorPull.model}
                  </span>
                </>
              ) : recentCompletedPull ? (
                <>
                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
                  <span className="max-w-[150px] truncate font-medium">
                    {recentCompletedPull.model} installé
                  </span>
                </>
              ) : missingModels.length > 0 ? (
                <>
                  <Download className="h-3.5 w-3.5 shrink-0" />
                  <span className="hidden sm:inline font-medium">
                    {missingModels.length} modèle{missingModels.length > 1 ? 's' : ''} à installer
                  </span>
                  <span className="font-mono text-[10px] font-semibold sm:hidden">
                    {missingModels.length}
                  </span>
                </>
              ) : (
                <>
                  <Download className="h-3.5 w-3.5 shrink-0 text-on-surface-variant" />
                  <span className="hidden lg:inline">Modèles</span>
                  <span className="rounded bg-surface-container-high px-1.5 py-0.5 font-mono text-[10px] tabular-nums text-on-surface">
                    {installedCount}
                  </span>
                </>
              )}
            </button>

            {pullsOpen && (
              <div className="absolute left-0 top-full z-50 mt-2 w-80 overflow-hidden rounded-xl border border-outline-variant bg-surface-container-lowest shadow-2xl">
                <div className="flex items-center justify-between border-b border-outline-variant bg-surface-container-low/70 px-3 py-2">
                  <div className="flex items-center gap-1.5 text-xs font-bold text-on-surface">
                    <Download className="h-3.5 w-3.5 text-primary" />
                    <span>Installations de modèles</span>
                  </div>
                  <span className="font-mono text-[10px] text-on-surface-variant">
                    {activePulls.length > 0
                      ? `${activePulls.length} en cours`
                      : `${installedCount} installé${installedCount > 1 ? 's' : ''}`}
                  </span>
                </div>

                <div className="max-h-80 overflow-y-auto divide-y divide-outline-variant/40">
                  {modelPulls.length > 0 ? (
                    modelPulls.map((p) => {
                      const isWorking = p.status === 'starting' || p.status === 'downloading';
                      const isDone = p.status === 'completed';
                      const isErr = p.status === 'error';
                      return (
                        <div key={p.model} className="space-y-1.5 px-3 py-2.5">
                          <div className="flex items-center justify-between gap-2">
                            <span
                              className="truncate font-mono text-[11px] font-semibold text-on-surface"
                              title={p.model}
                            >
                              {p.model}
                            </span>
                            <span
                              className={`shrink-0 font-mono text-[10px] font-bold tabular-nums ${
                                isErr
                                  ? 'text-error'
                                  : isDone
                                    ? 'text-success'
                                    : 'text-primary'
                              }`}
                            >
                              {isErr ? 'Erreur' : isDone ? '100 %' : `${p.percent} %`}
                            </span>
                          </div>
                          <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-container-high">
                            <div
                              className={`h-full rounded-full transition-all duration-300 ${
                                isErr
                                  ? 'bg-error'
                                  : isDone
                                    ? 'bg-success'
                                    : 'bg-primary'
                              }`}
                              style={{
                                width: `${isWorking ? Math.max(4, p.percent) : 100}%`,
                              }}
                            />
                          </div>
                          <div className="flex items-center justify-between text-[10px] text-on-surface-variant">
                            <span className="truncate">{p.error || p.stage}</span>
                            {p.total_gb > 0 && (
                              <span className="shrink-0 font-mono tabular-nums">
                                {fmtFr(p.completed_gb)} / {fmtFr(p.total_gb)} Go
                                {p.speed_mb_s > 0 ? ` · ${fmtFr(p.speed_mb_s)} Mo/s` : ''}
                              </span>
                            )}
                          </div>
                        </div>
                      );
                    })
                  ) : (
                    <div className="px-3 py-3 text-[11px] text-on-surface-variant">
                      Aucune installation de modèle en cours.
                    </div>
                  )}

                  {missingModels.length > 0 && (
                    <div className="space-y-1.5 bg-amber-500/5 px-3 py-2.5">
                      <div className="text-[10px] font-semibold uppercase tracking-wider text-amber-400">
                        Modèles requis non installés ({missingModels.length})
                      </div>
                      {missingModels.map((m) => (
                        <div key={m} className="flex items-center justify-between gap-2">
                          <span className="truncate font-mono text-[11px] text-on-surface">
                            {m}
                          </span>
                          <button
                            type="button"
                            disabled={triggeringPull === m}
                            onClick={() => handleQuickPull(m)}
                            className="inline-flex shrink-0 items-center gap-1 rounded border border-primary/40 bg-primary/15 px-2 py-0.5 text-[10px] font-semibold text-primary hover:bg-primary/25 disabled:opacity-50"
                          >
                            {triggeringPull === m ? (
                              <Loader2 className="h-3 w-3 animate-spin" />
                            ) : (
                              <Download className="h-3 w-3" />
                            )}
                            Installer
                          </button>
                        </div>
                      ))}
                    </div>
                  )}

                  {cluster?.models && cluster.models.length > 0 && (
                    <div className="space-y-1 px-3 py-2">
                      <div className="text-[10px] font-semibold uppercase tracking-wider text-on-surface-variant">
                        Installés dans Ollama ({cluster.models.length})
                      </div>
                      <div className="flex flex-wrap gap-1">
                        {cluster.models.map((m) => (
                          <span
                            key={m.id}
                            className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${
                              m.active
                                ? 'border-success/30 bg-success/10 text-success'
                                : 'border-outline-variant bg-surface-container text-on-surface-variant'
                            }`}
                          >
                            {m.name}
                          </span>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Droite : Capacité RAM/VRAM | Stockage | Compte | Log | Paramètres | Exit */}
        <div className="flex items-center gap-3">
          {/* Capacité RAM / VRAM */}
          <div className="flex items-center gap-2" title="Mémoire unifiée (GPU VRAM + RAM)">
            <span className="hidden font-mono text-[11px] tabular-nums text-on-surface sm:inline">
              {cluster
                ? `${fmtFr(cluster.vram_used_gb)} / ${fmtFr(cluster.vram_total_gb)} Go (${vramPct} %)`
                : '—'}
            </span>
            <div className="h-2 w-20 overflow-hidden rounded-full bg-surface-container-high sm:w-24">
              <div
                className={`h-full rounded-full transition-all duration-300 ${
                  vramPct > 88 ? 'bg-error' : 'bg-primary'
                }`}
                style={{ width: `${Math.min(100, vramPct)}%` }}
              />
            </div>
          </div>

          <div className="hidden h-5 w-px bg-outline-variant md:block" />

          {/* Consommation de stockage (Disque + modèles/archives) */}
          <div
            className="hidden items-center gap-2 md:flex"
            title={
              cluster?.storage_total_gb
                ? `Stockage disque : ${fmtFr(cluster.storage_used_gb ?? 0)} / ${fmtFr(cluster.storage_total_gb)} Go (Modèles : ${fmtFr(cluster.models_disk_gb ?? 0)} Go · Archives : ${cluster.archive_files_count ?? 0} doc(s))`
                : 'Stockage disque'
            }
          >
            <HardDrive className="h-3.5 w-3.5 shrink-0 text-secondary" />
            <span className="font-mono text-[11px] tabular-nums text-on-surface">
              {cluster?.storage_total_gb
                ? `${fmtFr(cluster.storage_used_gb ?? 0)} / ${fmtFr(cluster.storage_total_gb)} Go (${storagePct} %)`
                : '—'}
            </span>
            <div className="h-2 w-16 overflow-hidden rounded-full bg-surface-container-high lg:w-20">
              <div
                className={`h-full rounded-full transition-all duration-300 ${
                  storagePct > 88 ? 'bg-error' : 'bg-secondary'
                }`}
                style={{ width: `${Math.min(100, storagePct)}%` }}
              />
            </div>
          </div>

          <div className="hidden h-5 w-px bg-outline-variant sm:block" />

          {/* Compte (titre uniquement, avant Log) */}
          <span className="hidden text-xs font-semibold text-on-surface md:inline">
            {user?.full_name}
          </span>

          <div className="hidden h-5 w-px bg-outline-variant md:block" />

          {/* Log (icône uniquement) */}
          <button
            type="button"
            onClick={openLogs}
            title="Journaux d'audit & activité"
            aria-label="Ouvrir les journaux d'audit"
            className="inline-flex h-8 w-8 items-center justify-center rounded-md border border-outline-variant bg-surface-container-low text-on-surface-variant transition hover:bg-surface-container-high hover:text-on-surface"
          >
            <FileText className="h-4 w-4" />
          </button>

          {/* Paramètres (ouvre la modale Paramètres Nexus) */}
          <button
            type="button"
            onClick={() => setSettingsOpen(true)}
            title="Paramètres Nexus"
            aria-label="Ouvrir les paramètres"
            className="inline-flex h-8 w-8 items-center justify-center rounded-md border border-outline-variant bg-surface-container-low text-on-surface-variant transition hover:bg-surface-container-high hover:text-on-surface"
          >
            <Settings className="h-4 w-4" />
          </button>

          {/* Exit */}
          <button
            type="button"
            onClick={handleLogout}
            title="Exit / Déconnexion"
            aria-label="Se déconnecter"
            className="inline-flex h-8 w-8 items-center justify-center rounded-md border border-outline-variant bg-surface-container-low text-on-surface-variant transition hover:bg-error-container hover:text-on-error-container"
          >
            <LogOut className="h-4 w-4" />
          </button>
        </div>
      </header>

      {/* Contenu principal */}
      <main className="flex-1">{children}</main>

      {/* Modale Paramètres Nexus */}
      <SettingsModal
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        cluster={cluster}
        onClusterRefresh={fetchCluster}
      />

      {/* Modale Journaux d'audit & activité */}
      {logsOpen && (
        <div
          role="dialog"
          aria-modal="true"
          onClick={() => setLogsOpen(false)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="flex h-[84vh] max-h-[780px] w-full max-w-6xl flex-col overflow-hidden rounded-xl border border-outline-variant bg-surface-container-lowest text-on-surface shadow-2xl"
          >
            {/* En-tête : titre Log + onglets Audit / Flux & Chaînes IA + recherche intégrée + fermeture */}
            <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-outline-variant bg-surface-container-low/60 px-4 py-2.5">
              <div className="flex shrink-0 items-center gap-3">
                <div className="flex items-center gap-2">
                  <div className="flex h-7 w-7 items-center justify-center rounded-lg border border-primary/30 bg-primary/10 text-primary">
                    <FileText className="h-3.5 w-3.5" />
                  </div>
                  <h2 className="font-headline text-sm font-bold tracking-tight">Log</h2>
                </div>

                {/* Onglets principaux du pop-up Log (Flux & Chaînes IA affiché par défaut) */}
                <div className="inline-flex items-center rounded-lg border border-outline-variant bg-surface-container p-0.5">
                  <button
                    type="button"
                    onClick={() => setLogsTab('traces')}
                    className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-[11px] font-semibold transition ${
                      logsTab === 'traces'
                        ? 'bg-primary text-on-primary shadow-sm'
                        : 'text-on-surface-variant hover:text-on-surface'
                    }`}
                  >
                    <Workflow className="h-3 w-3" />
                    <span>Flux &amp; Chaînes IA</span>
                    <span
                      className={`rounded px-1 font-mono text-[10px] tabular-nums ${
                        logsTab === 'traces'
                          ? 'bg-white/20 text-on-primary'
                          : 'bg-surface-container-high text-on-surface-variant'
                      }`}
                    >
                      {promptTraces.length}
                    </span>
                  </button>
                  <button
                    type="button"
                    onClick={() => setLogsTab('audit')}
                    className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-[11px] font-semibold transition ${
                      logsTab === 'audit'
                        ? 'bg-primary text-on-primary shadow-sm'
                        : 'text-on-surface-variant hover:text-on-surface'
                    }`}
                  >
                    <FileText className="h-3 w-3" />
                    <span>Journal d&apos;audit</span>
                    <span
                      className={`rounded px-1 font-mono text-[10px] tabular-nums ${
                        logsTab === 'audit'
                          ? 'bg-white/20 text-on-primary'
                          : 'bg-surface-container-high text-on-surface-variant'
                      }`}
                    >
                      {logs.length}
                    </span>
                  </button>
                </div>
              </div>

              <div className="relative flex-1 min-w-[200px] max-w-md">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-on-surface-variant" />
                <input
                  type="text"
                  value={logSearch}
                  onChange={(e) => setLogSearch(e.target.value)}
                  placeholder={
                    logsTab === 'traces'
                      ? 'Filtrer par prompt, modèle, chaîne ou opérateur...'
                      : 'Filtrer par titre, contexte, opérateur ou HTTP...'
                  }
                  className="w-full rounded-md border border-outline-variant bg-surface-container-lowest py-1 pl-8 pr-7 text-xs text-on-surface placeholder:text-on-surface-variant/70 outline-none transition focus:border-primary"
                />
                {logSearch && (
                  <button
                    type="button"
                    onClick={() => setLogSearch('')}
                    aria-label="Effacer la recherche"
                    className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-0.5 text-on-surface-variant hover:text-on-surface"
                  >
                    <X className="h-3 w-3" />
                  </button>
                )}
              </div>

              <button
                type="button"
                onClick={() => setLogsOpen(false)}
                aria-label="Fermer"
                className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-transparent text-on-surface-variant transition hover:border-outline-variant hover:bg-surface-container hover:text-on-surface"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {logsTab === 'traces' ? (
              <PromptTracesTab traces={promptTraces} search={logSearch} />
            ) : (
              <>
            {/* Barre de filtres */}
            <div className="shrink-0 border-b border-outline-variant bg-surface-container-low/30 px-4 py-2">
              <div className="flex flex-wrap items-center gap-1.5">
                {LOG_CATEGORIES.map((cat) => {
                  const active = logFilter === cat.id;
                  const count = categoryCounts[cat.id];
                  const Icon =
                    cat.id === 'cluster'
                      ? Server
                      : cat.id === 'prompts'
                        ? MessageSquare
                        : cat.id === 'orchestrator'
                          ? Bot
                          : cat.id === 'chains'
                            ? GitBranch
                            : cat.id === 'security'
                              ? Shield
                              : cat.id === 'errors'
                                ? AlertTriangle
                                : FileText;
                  return (
                    <button
                      key={cat.id}
                      type="button"
                      onClick={() => setLogFilter(cat.id)}
                      className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[10px] font-medium transition ${
                        active
                          ? 'border-primary bg-primary/15 text-primary shadow-sm'
                          : 'border-outline-variant/70 bg-surface-container-low text-on-surface-variant hover:border-outline-variant hover:bg-surface-container hover:text-on-surface'
                      }`}
                    >
                      <Icon className="h-3 w-3 shrink-0" />
                      <span>{cat.label}</span>
                      <span
                        className={`rounded px-1 font-mono text-[10px] tabular-nums ${
                          active
                            ? 'bg-primary/20 text-primary'
                            : 'bg-surface-container-high text-on-surface-variant'
                        }`}
                      >
                        {count}
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>

            {/* En-tête de colonnes */}
            <div className="grid shrink-0 grid-cols-[68px_46px_92px_190px_1fr_58px] items-center gap-2 border-b border-outline-variant/60 bg-surface-container-low/50 px-4 py-1.5 text-[10px] font-semibold uppercase tracking-wider text-on-surface-variant">
              <span>Heure</span>
              <span>HTTP</span>
              <span>Catégorie</span>
              <span>Titre</span>
              <span>Contexte</span>
              <span className="text-right">Latence</span>
            </div>

            {/* Liste des événements */}
            <div className="flex-1 overflow-y-auto divide-y divide-outline-variant/35">
              {filteredLogs.length === 0 ? (
                <div className="flex flex-col items-center justify-center gap-1.5 py-12 text-center">
                  <FileText className="h-6 w-6 text-on-surface-variant/50" />
                  <div className="text-xs font-medium text-on-surface-variant">
                    Aucun événement correspondant à ce filtre.
                  </div>
                </div>
              ) : (
                filteredLogs.map((l) => {
                  const cat = classifyLog(l);
                  const isError = l.status_code >= 400;
                  const contextText = [l.detail, l.actor_email].filter(Boolean).join(' · ');
                  return (
                    <div
                      key={l.id}
                      className={`grid grid-cols-[68px_46px_92px_190px_1fr_58px] items-center gap-2 px-4 py-1.5 text-[11px] transition hover:bg-surface-container-low/70 ${
                        isError ? 'bg-error/5' : ''
                      }`}
                    >
                      <span className="font-mono text-[10px] tabular-nums text-on-surface-variant">
                        {formatTimeFr(l.created_at)}
                      </span>
                      <span>
                        <span
                          className={`inline-flex items-center rounded border px-1 py-0.5 font-mono text-[10px] font-semibold tabular-nums leading-none ${
                            isError
                              ? 'border-error/40 bg-error/15 text-error'
                              : 'border-success/30 bg-success/10 text-success'
                          }`}
                        >
                          {l.status_code}
                        </span>
                      </span>
                      <span>
                        <span
                          className={`inline-flex items-center rounded border px-1.5 py-0.5 text-[10px] font-medium leading-none ${categoryBadgeStyle(
                            cat,
                          )}`}
                        >
                          {categoryLabel(cat)}
                        </span>
                      </span>
                      <span
                        className="truncate font-mono text-[11px] font-semibold text-on-surface"
                        title={l.action}
                      >
                        {l.action}
                      </span>
                      <span
                        className="truncate text-[11px] text-on-surface-variant"
                        title={contextText}
                      >
                        {contextText || '—'}
                      </span>
                      <span className="text-right font-mono text-[10px] tabular-nums text-on-surface-variant">
                        {l.latency_ms ? `${l.latency_ms} ms` : '—'}
                      </span>
                    </div>
                  );
                })
              )}
            </div>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
