import React, { useEffect, useRef, useState } from 'react';
import {
  ArrowDownLeft,
  ArrowUpRight,
  Bot,
  Check,
  Copy,
  Cpu,
  Globe,
  HardDrive,
  KeyRound,
  Palette,
  Plus,
  RefreshCw,
  Server,
  Settings,
  Sliders,
  Trash2,
  X,
} from 'lucide-react';
import { apiFetch, withTenantParam } from '../lib/api';
import { useAuth } from '../lib/auth';
import { ClusterOnboarding, ClusterResources, ClusterStatus, Connector } from '../types';

interface RagStatusInfo {
  embedding_model?: string;
  indexed_documents?: number;
  qdrant_status?: string;
  local_index?: {
    files_count?: number;
    chunks_count?: number;
    model?: string;
  } | null;
}

interface InboundApiKeyOut {
  id: string;
  tenant_id: string;
  label: string;
  key_masked: string;
  scope: string;
  is_active: boolean;
  created_by_email: string;
  last_used_at?: string | null;
  created_at: string;
  api_key?: string | null;
}

type SettingsTab = 'general' | 'agents' | 'appearance' | 'api' | 'storage';

interface ChainSummary {
  id: string;
  name: string;
  category: string;
  status: string;
  nodes: Array<{
    id: string;
    data?: {
      label?: string;
      role?: string;
      model?: string;
      node_type?: string;
      status?: string;
    };
  }>;
}

interface AppearancePrefs {
  theme: 'dark' | 'light' | 'contrast';
  density: 'compact' | 'standard' | 'comfortable';
  reducedMotion: boolean;
  refreshSeconds: number;
}

const PREFS_KEY = 'nexus_ui_prefs';

function loadPrefs(): AppearancePrefs {
  try {
    const raw = localStorage.getItem(PREFS_KEY);
    if (raw) return { theme: 'dark', density: 'standard', reducedMotion: false, refreshSeconds: 6, ...JSON.parse(raw) };
  } catch {
    // ignore
  }
  return { theme: 'dark', density: 'standard', reducedMotion: false, refreshSeconds: 6 };
}

function applyPrefsToDom(prefs: AppearancePrefs) {
  const root = document.documentElement;
  root.dataset.nexusTheme = prefs.theme;
  root.dataset.nexusDensity = prefs.density;
  if (prefs.reducedMotion) {
    root.classList.add('nexus-reduced-motion');
  } else {
    root.classList.remove('nexus-reduced-motion');
  }
}

function fmtFr(n: number): string {
  return n.toFixed(1).replace('.', ',');
}

function renderInlineMd(line: string): React.ReactNode[] {
  return line.split(/(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)/g).map((part, idx) => {
    if (part.startsWith('**') && part.endsWith('**')) {
      return <strong key={idx} className="font-semibold">{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith('*') && part.endsWith('*') && part.length > 2) {
      return <em key={idx} className="italic">{part.slice(1, -1)}</em>;
    }
    if (part.startsWith('`') && part.endsWith('`')) {
      return (
        <code key={idx} className="rounded bg-surface-container-high px-1 py-0.5 font-mono text-[10px]">
          {part.slice(1, -1)}
        </code>
      );
    }
    return <React.Fragment key={idx}>{part}</React.Fragment>;
  });
}

function renderMd(text: string): React.ReactNode {
  return text.split('\n').map((line, i) => {
    const trimmed = line.trim();
    if (!trimmed) return <div key={i} className="h-1" />;
    if (trimmed.startsWith('- ') || trimmed.startsWith('• ')) {
      return (
        <div key={i} className="flex items-start gap-1.5 pl-1">
          <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-primary" />
          <span>{renderInlineMd(trimmed.slice(2))}</span>
        </div>
      );
    }
    return <div key={i}>{renderInlineMd(line)}</div>;
  });
}

interface SettingsModalProps {
  open: boolean;
  onClose: () => void;
  cluster: ClusterStatus | null;
  onClusterRefresh: () => void;
}

export const SettingsModal: React.FC<SettingsModalProps> = ({
  open,
  onClose,
  cluster,
  onClusterRefresh,
}) => {
  const { user, activeTenantId } = useAuth();
  const isAdmin = user?.role === 'admin_plateforme';

  const [tab, setTab] = useState<SettingsTab>('general');
  const [prefs, setPrefs] = useState<AppearancePrefs>(loadPrefs);
  const [connectors, setConnectors] = useState<Connector[]>([]);
  const [ragStatus, setRagStatus] = useState<RagStatusInfo | null>(null);
  const [storageBusy, setStorageBusy] = useState<string | null>(null);
  const [storageMsg, setStorageMsg] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [inboundKeys, setInboundKeys] = useState<InboundApiKeyOut[]>([]);
  const [newKeyLabel, setNewKeyLabel] = useState('');
  const [creatingKey, setCreatingKey] = useState(false);
  const [keyError, setKeyError] = useState<string | null>(null);
  const [apiTestKey, setApiTestKey] = useState('');
  const [apiTestInput, setApiTestInput] = useState('');
  const [apiTestBusy, setApiTestBusy] = useState(false);
  const [apiTestMessages, setApiTestMessages] = useState<
    Array<{ role: 'user' | 'assistant'; content: string; meta?: string }>
  >([]);
  const [chainsList, setChainsList] = useState<ChainSummary[]>([]);
  const [agentPrompt, setAgentPrompt] = useState('');
  const [agentBusy, setAgentBusy] = useState(false);
  const [agentMsg, setAgentMsg] = useState<string | null>(null);
  const [resources, setResources] = useState<ClusterResources | null>(null);
  const [onboarding, setOnboarding] = useState<ClusterOnboarding | null>(null);
  const [bossModelInput, setBossModelInput] = useState('');
  const [bossModeInput, setBossModeInput] = useState<'auto' | 'manual'>('auto');
  const [bossCustomModel, setBossCustomModel] = useState('');
  const [bossBusy, setBossBusy] = useState(false);
  const [bossMsg, setBossMsg] = useState<string | null>(null);
  const [memModeInput, setMemModeInput] = useState<'auto' | 'manual'>('auto');
  const [memLimitInput, setMemLimitInput] = useState('16');
  const [diskModeInput, setDiskModeInput] = useState<'auto' | 'manual'>('auto');
  const [diskLimitInput, setDiskLimitInput] = useState('50');
  const [policyDirty, setPolicyDirty] = useState(false);
  const [tunnelBusy, setTunnelBusy] = useState(false);
  const [tunnelError, setTunnelError] = useState<string | null>(null);
  const apiChatEndRef = useRef<HTMLDivElement>(null);

  const handleToggleTunnel = async (action: 'start' | 'stop') => {
    setTunnelBusy(true);
    setTunnelError(null);
    try {
      await apiFetch(`/api/cluster/tunnel/${action}`, { method: 'POST' });
      await fetchApiAndStorage();
      onClusterRefresh?.();
    } catch (err) {
      setTunnelError(err instanceof Error ? err.message : 'Impossible de gérer le tunnel HTTPS.');
    } finally {
      setTunnelBusy(false);
    }
  };

  useEffect(() => {
    apiChatEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [apiTestMessages, apiTestBusy]);

  useEffect(() => {
    applyPrefsToDom(prefs);
    try {
      localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
    } catch {
      // ignore
    }
  }, [prefs]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  const fetchApiAndStorage = async () => {
    try {
      const [conns, rag, keys, chains, resData, onbData] = await Promise.all([
        apiFetch<Connector[]>(withTenantParam('/api/connectors', isAdmin ? activeTenantId : null)).catch(
          () => [],
        ),
        apiFetch<RagStatusInfo>(withTenantParam('/api/rag/status', isAdmin ? activeTenantId : null)).catch(
          () => null,
        ),
        apiFetch<InboundApiKeyOut[]>(
          withTenantParam('/api/inbound-keys', isAdmin ? activeTenantId : null),
        ).catch(() => []),
        apiFetch<ChainSummary[]>(
          withTenantParam('/api/chains', isAdmin ? activeTenantId : null),
        ).catch(() => []),
        apiFetch<ClusterResources>('/api/cluster/resources').catch(() => null),
        apiFetch<ClusterOnboarding>('/api/cluster/onboarding').catch(() => null),
      ]);
      setConnectors(conns);
      setRagStatus(rag);
      setInboundKeys(keys);
      setChainsList(chains);
      if (onbData) {
        setOnboarding(onbData);
        setBossModelInput((prev) => prev || onbData.configured_orchestrator || onbData.recommended_orchestrator?.id || '');
        if (!bossBusy) {
          setBossModeInput(onbData.orchestrator_mode || 'auto');
        }
      }
      if (resData) {
        setResources(resData);
        if (!policyDirty) {
          setMemModeInput(resData.memory_env.mode);
          setMemLimitInput(
            String(
              resData.memory_env.manual_limit_gb ??
                Math.max(4, Math.round(resData.memory_env.dynamic_max_gb)),
            ),
          );
          setDiskModeInput(resData.storage_env.mode);
          setDiskLimitInput(
            String(
              resData.storage_env.manual_limit_gb ??
                Math.max(10, Math.round(resData.storage_env.dynamic_max_gb)),
            ),
          );
        }
      }
    } catch {
      // keep previous state on transient error
    }
  };

  useEffect(() => {
    if (!open) return;
    fetchApiAndStorage();
    setStorageMsg(null);
    const timer = setInterval(fetchApiAndStorage, 4000);
    return () => clearInterval(timer);
  }, [open, activeTenantId]);

  const handleCreateInboundKey = async (e: React.FormEvent) => {
    e.preventDefault();
    const label = newKeyLabel.trim();
    if (!label || creatingKey) return;
    setCreatingKey(true);
    setKeyError(null);
    try {
      const created = await apiFetch<InboundApiKeyOut>(
        withTenantParam('/api/inbound-keys', isAdmin ? activeTenantId : null),
        {
          method: 'POST',
          body: JSON.stringify({ label, scope: 'Chaînes + Orchestrateur' }),
        },
      );
      if (created.api_key) {
        setApiTestKey(created.api_key);
      }
      setInboundKeys((prev) => [created, ...prev.filter((k) => k.id !== created.id)]);
      setNewKeyLabel('');
    } catch (err) {
      setKeyError(err instanceof Error ? err.message : 'Impossible de créer la clé API.');
    } finally {
      setCreatingKey(false);
    }
  };

  const handleDeleteInboundKey = async (id: string) => {
    try {
      await apiFetch(`/api/inbound-keys/${id}`, { method: 'DELETE' });
      setInboundKeys((prev) => prev.filter((k) => k.id !== id));
    } catch {
      // ignore
    }
  };

  const handleApiTestSend = async (e: React.FormEvent) => {
    e.preventDefault();
    const prompt = apiTestInput.trim();
    const key = apiTestKey.trim();
    if (!prompt || !key || apiTestBusy) return;
    const nextHistory = [
      ...apiTestMessages.map((m) => ({ role: m.role, content: m.content })),
      { role: 'user' as const, content: prompt },
    ];
    setApiTestMessages((prev) => [...prev, { role: 'user', content: prompt }]);
    setApiTestInput('');
    setApiTestBusy(true);
    const t0 = performance.now();
    try {
      const resp = await fetch('/v1/chat/completions', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${key}`,
        },
        body: JSON.stringify({
          messages: nextHistory,
        }),
      });
      const elapsed = Math.round(performance.now() - t0);
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        setApiTestMessages((prev) => [
          ...prev,
          {
            role: 'assistant',
            content: `Erreur HTTP ${resp.status} : ${err.detail || resp.statusText}`,
            meta: `${elapsed} ms`,
          },
        ]);
      } else {
        const data = await resp.json();
        const reply = data?.choices?.[0]?.message?.content || '(Réponse vide)';
        const tokens = data?.usage?.total_tokens ?? 0;
        setApiTestMessages((prev) => [
          ...prev,
          {
            role: 'assistant',
            content: reply,
            meta: `${data.model || 'nexus'} · ${tokens} tok · ${elapsed} ms`,
          },
        ]);
      }
    } catch {
      setApiTestMessages((prev) => [
        ...prev,
        { role: 'assistant', content: "Impossible de joindre /v1/chat/completions." },
      ]);
    } finally {
      setApiTestBusy(false);
    }
  };

  if (!open) return null;

  const copyText = (id: string, value: string) => {
    navigator.clipboard?.writeText(value).catch(() => {});
    setCopiedId(id);
    setTimeout(() => setCopiedId((prev) => (prev === id ? null : prev)), 1600);
  };

  const handleChangeBossModel = async (targetModel: string, mode: 'auto' | 'manual' = bossModeInput) => {
    const model = targetModel.trim();
    if ((!model && mode === 'manual') || bossBusy) return;
    setBossBusy(true);
    setBossMsg(null);
    try {
      const res = await apiFetch<{ message?: string; onboarding?: ClusterOnboarding }>(
        '/api/cluster/onboarding/orchestrator',
        {
          method: 'POST',
          body: JSON.stringify({ model: model || null, mode }),
        },
      );
      if (res.onboarding) {
        setOnboarding(res.onboarding);
        setBossModelInput(res.onboarding.configured_orchestrator || model);
      }
      setBossCustomModel('');
      setBossMsg(res.message || `Orchestrateur mis à jour (${mode === 'auto' ? 'Boss Élastique' : 'Manuel'}).`);
      onClusterRefresh();
    } catch (err) {
      setBossMsg(err instanceof Error ? err.message : "Impossible de changer le modèle de l'Orchestrateur.");
    } finally {
      setBossBusy(false);
    }
  };

  const handleRebalanceBoss = async () => {
    if (bossBusy) return;
    setBossBusy(true);
    setBossMsg(null);
    try {
      const res = await apiFetch<{ decision?: { action?: string; reason?: string } }>(
        '/api/cluster/onboarding/rebalance',
        { method: 'POST' },
      );
      await fetchApiAndStorage();
      onClusterRefresh();
      setBossMsg(
        res.decision?.action && res.decision.action !== 'none'
          ? res.decision.reason || 'Boss Élastique rééquilibré.'
          : 'Le Boss est déjà au palier optimal pour la charge actuelle.',
      );
    } catch (err) {
      setBossMsg(err instanceof Error ? err.message : 'Erreur lors du rééquilibrage.');
    } finally {
      setBossBusy(false);
    }
  };

  const handleResetBossModel = async () => {
    if (bossBusy) return;
    setBossBusy(true);
    setBossMsg(null);
    try {
      await apiFetch('/api/cluster/onboarding/orchestrator', { method: 'DELETE' });
      setBossModelInput('');
      setBossMsg("Orchestrateur désactivé (aucune IA active).");
      await fetchApiAndStorage();
      onClusterRefresh();
    } catch (err) {
      setBossMsg(err instanceof Error ? err.message : "Impossible de réinitialiser l'Orchestrateur.");
    } finally {
      setBossBusy(false);
    }
  };

  const handleUnloadIdle = async () => {
    setStorageBusy('unload');
    setStorageMsg(null);
    try {
      const res = await apiFetch<{ message?: string }>('/api/cluster/models/unload-idle', { method: 'POST' });
      setStorageMsg(res.message || 'Modèles inactifs déchargés de la mémoire.');
      await fetchApiAndStorage();
      onClusterRefresh();
    } catch {
      setStorageMsg('Impossible de libérer la mémoire pour le moment.');
    } finally {
      setStorageBusy(null);
    }
  };

  const handleSaveResourcePolicy = async (target: 'memory' | 'storage') => {
    setStorageBusy(target);
    setStorageMsg(null);
    try {
      const body =
        target === 'memory'
          ? {
              memory_mode: memModeInput,
              memory_manual_limit_gb: memModeInput === 'manual' ? Number(memLimitInput) : null,
            }
          : {
              storage_mode: diskModeInput,
              storage_manual_limit_gb: diskModeInput === 'manual' ? Number(diskLimitInput) : null,
            };
      const updated = await apiFetch<ClusterResources>('/api/cluster/resources', {
        method: 'PUT',
        body: JSON.stringify(body),
      });
      setResources(updated);
      setPolicyDirty(false);
      setStorageMsg(
        target === 'memory'
          ? `Environnement Mémoire mis à jour (${updated.memory_env.mode === 'auto' ? 'Auto dynamique' : `Manuel ${fmtFr(updated.memory_env.effective_budget_gb)} Go`}).`
          : `Environnement Stockage mis à jour (${updated.storage_env.mode === 'auto' ? 'Auto dynamique' : `Manuel ${fmtFr(updated.storage_env.effective_budget_gb)} Go`}).`,
      );
      onClusterRefresh();
    } catch (err) {
      setStorageMsg(err instanceof Error ? err.message : 'Erreur lors de la sauvegarde de la politique.');
    } finally {
      setStorageBusy(null);
    }
  };

  const handleReindexRag = async () => {
    setStorageBusy('rag');
    setStorageMsg(null);
    try {
      const res = await apiFetch<{ files_indexed?: number; chunks_indexed?: number }>(
        withTenantParam('/api/rag/index', isAdmin ? activeTenantId : null),
        { method: 'POST' },
      );
      setStorageMsg(
        `Indexation terminée : ${res.files_indexed ?? 0} fichier(s), ${res.chunks_indexed ?? 0} segments.`,
      );
      await fetchApiAndStorage();
    } catch {
      setStorageMsg("Erreur lors de la réindexation NAS / RAG.");
    } finally {
      setStorageBusy(null);
    }
  };

  const vramPct = cluster?.vram_pct ?? 0;

  const handleCreateAgentChain = async (e: React.FormEvent) => {
    e.preventDefault();
    const txt = agentPrompt.trim();
    if (!txt || agentBusy) return;
    setAgentBusy(true);
    setAgentMsg(null);
    try {
      const msg = txt.toLowerCase().includes('chaîne') || txt.toLowerCase().includes('chaine')
        ? txt
        : `Crée une chaîne ${txt}`;
      const res = await apiFetch<{ id?: string; status?: string; assistant_reply?: string }>(
        '/api/chains/workspace/chef/propose',
        {
          method: 'POST',
          body: JSON.stringify({ message: msg, use_llm: false }),
        },
      );
      if (res.id && res.status === 'pending') {
        await apiFetch(`/api/chains/workspace/chef/${res.id}/apply`, { method: 'POST' });
        setAgentPrompt('');
        setAgentMsg('Chaîne et agents calibrés pour votre machine créés avec succès.');
      } else {
        setAgentPrompt('');
        setAgentMsg(res.assistant_reply || 'Précisez le métier souhaité (ex. code, support RAG, factures, ERP).');
      }
      await fetchApiAndStorage();
      onClusterRefresh();
    } catch (err) {
      setAgentMsg(err instanceof Error ? err.message : "Erreur lors de la création de l'agent.");
    } finally {
      setAgentBusy(false);
    }
  };

  const handleDeleteDiskModel = async (modelName: string) => {
    setStorageBusy(`del:${modelName}`);
    setStorageMsg(null);
    try {
      const res = await apiFetch<{ message?: string }>(
        `/api/cluster/models/${encodeURIComponent(modelName)}`,
        { method: 'DELETE' },
      );
      setStorageMsg(res.message || `Modèle ${modelName} supprimé du disque.`);
      await fetchApiAndStorage();
      onClusterRefresh();
    } catch (err) {
      setStorageMsg(err instanceof Error ? err.message : `Impossible de supprimer ${modelName}.`);
    } finally {
      setStorageBusy(null);
    }
  };

  const handleDeleteChain = async (chainId: string) => {
    try {
      await apiFetch(`/api/chains/${chainId}`, { method: 'DELETE' });
      setChainsList((prev) => prev.filter((c) => c.id !== chainId));
      onClusterRefresh();
    } catch {
      // ignore
    }
  };

  const navItems: { id: SettingsTab; label: string; icon: React.ComponentType<{ className?: string }> }[] = [
    { id: 'general', label: 'Général', icon: Sliders },
    { id: 'agents', label: 'Agents', icon: Bot },
    { id: 'appearance', label: 'Apparence', icon: Palette },
    { id: 'api', label: 'API & Clés', icon: KeyRound },
    { id: 'storage', label: 'Place & Stockage', icon: HardDrive },
  ];

  return (
    <div
      role="dialog"
      aria-modal="true"
      onClick={onClose}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="flex h-[78vh] max-h-[680px] w-full max-w-4xl flex-col overflow-hidden rounded-xl border border-outline-variant bg-surface-container-lowest text-on-surface shadow-2xl"
      >
        {/* En-tête */}
        <div className="flex items-center justify-between border-b border-outline-variant bg-surface-container-low/60 px-5 py-3.5">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-primary/30 bg-primary/10 text-primary">
              <Settings className="h-4 w-4" />
            </div>
            <div>
              <h2 className="font-headline text-sm font-bold tracking-tight">Paramètres Nexus</h2>
              <p className="text-[11px] text-on-surface-variant">
                Configuration générale, apparence, clés API distribuées et gestion de la place
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Fermer les paramètres"
            className="inline-flex h-8 w-8 items-center justify-center rounded-md border border-transparent text-on-surface-variant transition hover:border-outline-variant hover:bg-surface-container hover:text-on-surface"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Corps : navigation gauche + contenu droite */}
        <div className="flex min-h-0 flex-1 flex-col sm:flex-row">
          {/* Navigation latérale */}
          <aside className="flex shrink-0 gap-1 overflow-x-auto border-b border-outline-variant bg-surface-container-low/40 p-2.5 sm:w-52 sm:flex-col sm:border-b-0 sm:border-r">
            {navItems.map((item) => {
              const Icon = item.icon;
              const active = tab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setTab(item.id)}
                  className={`flex items-center gap-2.5 rounded-lg px-3 py-2 text-left text-xs font-medium transition ${
                    active
                      ? 'bg-primary/15 text-primary'
                      : 'text-on-surface-variant hover:bg-surface-container hover:text-on-surface'
                  }`}
                >
                  <Icon className="h-4 w-4 shrink-0" />
                  <span className="whitespace-nowrap">{item.label}</span>
                </button>
              );
            })}
          </aside>

          {/* Panneau actif */}
          <div className="flex-1 overflow-y-auto p-5">
            {/* ONGLET 1 : GÉNÉRAL (SERVEUR AUTO-DÉPLOYÉ & RÉSEAU) */}
            {tab === 'general' && (
              <div className="space-y-4">
                <div>
                  <h3 className="font-headline text-sm font-bold">Serveur web &amp; réseau local</h3>
                  <p className="text-xs text-on-surface-variant">
                    Nexus détecte automatiquement l&apos;IP de l&apos;appareil et sélectionne le premier port libre.
                  </p>
                </div>

                {(() => {
                  const net = resources?.network || cluster?.network;
                  return (
                    <div className="rounded-lg border border-outline-variant bg-surface-container-low p-4 space-y-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <Globe className="h-4 w-4 text-primary" />
                          <span className="text-xs font-semibold">Accès réseau de l&apos;appareil</span>
                        </div>
                        <span className="rounded-full border border-success/30 bg-success/10 px-2 py-0.5 font-mono text-[10px] text-success">
                          Port {net?.active_port ?? '8000'} actif
                        </span>
                      </div>

                      <div className="grid gap-2 sm:grid-cols-2">
                        <div className="flex items-center justify-between gap-2 rounded border border-outline-variant/60 bg-surface-container-lowest px-3 py-2">
                          <div className="min-w-0">
                            <div className="text-[10px] uppercase tracking-wider text-on-surface-variant">
                              Adresse IP de l&apos;appareil
                            </div>
                            <div className="truncate font-mono text-xs font-semibold text-on-surface">
                              {net?.access_url || window.location.origin}
                            </div>
                          </div>
                          <button
                            type="button"
                            onClick={() => copyText('lan-url', net?.access_url || window.location.origin)}
                            title="Copier l'URL réseau"
                            className="shrink-0 rounded p-1.5 text-on-surface-variant hover:bg-surface-container hover:text-on-surface"
                          >
                            {copiedId === 'lan-url' ? (
                              <Check className="h-3.5 w-3.5 text-success" />
                            ) : (
                              <Copy className="h-3.5 w-3.5" />
                            )}
                          </button>
                        </div>

                        <div className="rounded border border-outline-variant/60 bg-surface-container-lowest px-3 py-2">
                          <div className="text-[10px] uppercase tracking-wider text-on-surface-variant">
                            Accès local &amp; hôte
                          </div>
                          <div className="truncate font-mono text-xs text-on-surface">
                            {net?.local_url || 'http://127.0.0.1:8000'} · {net?.hostname || 'local'}
                          </div>
                        </div>
                      </div>

                      {net?.port_candidates && net.port_candidates.length > 0 && (
                        <div className="space-y-1.5">
                          <div className="text-[10px] font-medium text-on-surface-variant">
                            Ordre de bascule automatique des ports ({net.port_fallback_used ? 'port de secours sélectionné' : 'port principal libre'}) :
                          </div>
                          <div className="flex flex-wrap gap-1.5">
                            {net.port_candidates.map((p) => (
                              <span
                                key={p}
                                className={`rounded border px-2 py-0.5 font-mono text-[10px] ${
                                  p === net.active_port
                                    ? 'border-primary bg-primary/15 font-semibold text-primary'
                                    : 'border-outline-variant/60 bg-surface-container-lowest text-on-surface-variant'
                                }`}
                              >
                                :{p}
                              </span>
                            ))}
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })()}

                {/* Modèle de l'Orchestrateur (Boss) — Perf/Mémoire + Boss Élastique */}
                <div className="rounded-lg border border-outline-variant bg-surface-container-low p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Bot className="h-4 w-4 text-primary" />
                      <div>
                        <div className="text-xs font-semibold">Modèle de l&apos;Orchestrateur (Boss)</div>
                        <div className="text-[10px] text-on-surface-variant">
                          Classé par performance &amp; place laissée aux autres modèles (indépendant de ce qui est installé)
                        </div>
                      </div>
                    </div>
                    <div className="flex items-center gap-1.5">
                      {onboarding?.elastic_active && (
                        <span className="rounded-full border border-primary/30 bg-primary/10 px-2 py-0.5 font-mono text-[10px] text-primary">
                          Boss Élastique
                        </span>
                      )}
                      <span
                        className={`rounded-full border px-2 py-0.5 font-mono text-[10px] ${
                          onboarding?.configured_orchestrator
                            ? 'border-success/30 bg-success/10 text-success'
                            : 'border-outline-variant bg-surface-container text-on-surface-variant'
                        }`}
                      >
                        {onboarding?.configured_orchestrator || 'Non activé'}
                      </span>
                    </div>
                  </div>

                  {onboarding?.scale_reason && (
                    <div className="rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-[11px] text-amber-300">
                      {onboarding.scale_reason}
                    </div>
                  )}

                  {bossMsg && (
                    <div className="rounded-md border border-primary/30 bg-primary/10 px-3 py-1.5 text-xs text-primary">
                      {bossMsg}
                    </div>
                  )}

                  {onboarding && (
                    <div className="space-y-2.5">
                      {/* Sélecteur Mode Auto (Boss Élastique) vs Manuel (Fixe) */}
                      <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-outline-variant/60 bg-surface-container-lowest p-2">
                        <div className="inline-flex rounded-md border border-outline-variant bg-surface-container-low p-0.5 text-[11px]">
                          <button
                            type="button"
                            onClick={() => {
                              setBossModeInput('auto');
                              setBossModelInput(onboarding.recommended_orchestrator.id);
                            }}
                            className={`rounded px-2.5 py-1 font-medium transition ${
                              bossModeInput === 'auto'
                                ? 'bg-primary text-on-primary'
                                : 'text-on-surface-variant hover:text-on-surface'
                            }`}
                          >
                            Auto (Boss Élastique)
                          </button>
                          <button
                            type="button"
                            onClick={() => setBossModeInput('manual')}
                            className={`rounded px-2.5 py-1 font-medium transition ${
                              bossModeInput === 'manual'
                                ? 'bg-primary text-on-primary'
                                : 'text-on-surface-variant hover:text-on-surface'
                            }`}
                          >
                            Manuel (Fixe)
                          </button>
                        </div>
                        <span className="text-[10px] text-on-surface-variant">
                          {bossModeInput === 'auto'
                            ? 'Rétrograde automatiquement si un ouvrier lourd a besoin de VRAM'
                            : 'Garde ce modèle de Boss fixe en mémoire'}
                        </span>
                      </div>

                      <div className="grid gap-1.5 sm:grid-cols-2">
                        {onboarding.orchestrator_candidates.map((cand) => {
                          const selected = bossModelInput === cand.id;
                          const isCurrent = onboarding.configured_orchestrator === cand.id;
                          const disabled = !cand.fits_memory || !cand.fits_storage;
                          return (
                            <button
                              key={cand.id}
                              type="button"
                              disabled={disabled || bossBusy}
                              onClick={() => setBossModelInput(cand.id)}
                              className={`rounded-md border p-2.5 text-left transition ${
                                selected
                                  ? 'border-primary bg-primary/15'
                                  : 'border-outline-variant bg-surface-container-lowest hover:border-primary/60'
                              } disabled:cursor-not-allowed disabled:opacity-45`}
                            >
                              <div className="flex items-center justify-between gap-1">
                                <span className="truncate font-mono text-[11px] font-semibold text-on-surface">
                                  {cand.id}
                                </span>
                                <span className="shrink-0 font-mono text-[9px] text-on-surface-variant">
                                  Palier {cand.tier} · {fmtFr(cand.required_gb)} Go
                                </span>
                              </div>
                              <div className="mt-1 text-[10px] font-medium text-success">
                                Laisse {fmtFr(cand.remaining_for_workers_gb)} Go {cand.ref_kind} ({cand.max_worker_label})
                              </div>
                              <div className="mt-1 flex flex-wrap gap-1">
                                {isCurrent && (
                                  <span className="rounded bg-success/15 px-1.5 py-0.5 font-mono text-[9px] font-semibold text-success">
                                    Actif
                                  </span>
                                )}
                                {cand.recommended && (
                                  <span className="rounded bg-primary/20 px-1.5 py-0.5 font-mono text-[9px] font-semibold text-primary">
                                    Recommandé ({cand.recommendation_score}/100)
                                  </span>
                                )}
                                <span className="rounded bg-surface-container px-1.5 py-0.5 font-mono text-[9px] text-on-surface-variant">
                                  {cand.boss_share_pct} % mémoire
                                </span>
                              </div>
                            </button>
                          );
                        })}
                      </div>

                      {/* Autre modèle personnalisé + actions */}
                      <div className="flex flex-wrap items-center gap-2 pt-1">
                        <input
                          type="text"
                          value={bossCustomModel}
                          onChange={(e) => {
                            setBossCustomModel(e.target.value);
                            if (e.target.value.trim()) setBossModeInput('manual');
                          }}
                          placeholder="Ou saisir un autre modèle Ollama personnalisé…"
                          className="min-w-[180px] flex-1 rounded-md border border-outline-variant bg-surface-container-lowest px-2.5 py-1.5 font-mono text-[11px] text-on-surface placeholder:text-on-surface-variant/70 outline-none focus:border-primary"
                        />
                        <button
                          type="button"
                          disabled={bossBusy || (bossModeInput === 'manual' && !(bossCustomModel.trim() || bossModelInput.trim()))}
                          onClick={() => handleChangeBossModel(bossCustomModel.trim() || bossModelInput, bossModeInput)}
                          className="rounded-md bg-primary px-3 py-1.5 text-[11px] font-semibold text-on-primary transition hover:opacity-90 disabled:opacity-45"
                        >
                          {bossBusy ? 'Activation…' : 'Appliquer'}
                        </button>
                        {onboarding.elastic_active && (
                          <button
                            type="button"
                            disabled={bossBusy}
                            onClick={handleRebalanceBoss}
                            title="Rééquilibrer maintenant selon la mémoire occupée par les ouvriers"
                            className="rounded-md border border-outline-variant bg-surface-container px-2.5 py-1.5 text-[11px] font-medium text-on-surface transition hover:border-primary/50 disabled:opacity-45"
                          >
                            Rééquilibrer
                          </button>
                        )}
                        {onboarding.configured_orchestrator && (
                          <button
                            type="button"
                            disabled={bossBusy}
                            onClick={handleResetBossModel}
                            title="Désactiver l'Orchestrateur actuel (libérer la VRAM)"
                            className="rounded-md border border-outline-variant bg-surface-container px-2.5 py-1.5 text-[11px] font-medium text-on-surface-variant transition hover:border-error/50 hover:text-error disabled:opacity-45"
                          >
                            Désactiver
                          </button>
                        )}
                      </div>
                    </div>
                  )}
                </div>

                <div className="rounded-lg border border-outline-variant bg-surface-container-low p-4 space-y-2.5">
                  <div className="flex items-center gap-2">
                    <Cpu className="h-4 w-4 text-secondary" />
                    <span className="text-xs font-semibold">Profil matériel &amp; moteur IA local</span>
                  </div>
                  <div className="grid gap-2 sm:grid-cols-3 text-[11px]">
                    <div className="rounded border border-outline-variant/60 bg-surface-container-lowest p-2.5">
                      <div className="text-[10px] text-on-surface-variant">Profil détecté</div>
                      <div className="mt-0.5 truncate font-medium">
                        {cluster?.hardware_profile || cluster?.cluster_label || '—'}
                      </div>
                    </div>
                    <div className="rounded border border-outline-variant/60 bg-surface-container-lowest p-2.5">
                      <div className="text-[10px] text-on-surface-variant">Moteur Ollama</div>
                      <div className="mt-0.5 flex items-center gap-1.5 font-mono font-medium">
                        <span
                          className={`h-2 w-2 rounded-full ${
                            cluster?.ollama_online ? 'bg-success' : 'bg-error'
                          }`}
                        />
                        {cluster?.ollama_online ? 'En ligne' : 'Hors ligne'}
                      </div>
                    </div>
                    <div className="rounded border border-outline-variant/60 bg-surface-container-lowest p-2.5">
                      <div className="text-[10px] text-on-surface-variant">Modèles chauds recommandés</div>
                      <div className="mt-0.5 font-mono font-medium">
                        {resources?.memory_env.recommended_max_models ?? cluster?.recommended_max_models ?? 1} simultané(s)
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            )}

            {/* ONGLET 2 : AGENTS */}
            {tab === 'agents' && (
              <div className="space-y-4">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="font-headline text-sm font-bold">Agents &amp; chaînes</h3>
                  <span className="rounded-full border border-outline-variant bg-surface-container px-2 py-0.5 font-mono text-[10px] text-on-surface-variant">
                    {chainsList.reduce((acc, c) => acc + (c.nodes?.length || 0), 0)} agent(s) · {chainsList.length} chaîne(s)
                  </span>
                </div>

                {/* Créer de nouveaux agents via l'Orchestrateur */}
                <form onSubmit={handleCreateAgentChain} className="flex gap-2">
                  <input
                    type="text"
                    value={agentPrompt}
                    onChange={(e) => setAgentPrompt(e.target.value)}
                    placeholder="Ex. multi-agents MoE, pour coder en Python, support client RAG..."
                    className="flex-1 rounded-md border border-outline-variant bg-surface-container-low px-3 py-1.5 text-xs text-on-surface placeholder:text-on-surface-variant/70 outline-none focus:border-primary"
                  />
                  <button
                    type="submit"
                    disabled={!agentPrompt.trim() || agentBusy}
                    className="inline-flex items-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-xs font-semibold text-on-primary transition hover:opacity-90 disabled:opacity-40"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    {agentBusy ? 'Création...' : 'Créer'}
                  </button>
                </form>

                {agentMsg && (
                  <div className="rounded-lg border border-primary/30 bg-primary/10 px-3 py-2 text-xs text-primary">
                    {agentMsg}
                  </div>
                )}

                {/* Liste des chaînes et de tous leurs agents */}
                {chainsList.length === 0 ? (
                  <div className="rounded-lg border border-outline-variant bg-surface-container-low py-10 text-center text-xs text-on-surface-variant">
                    Aucun agent créé pour le moment. Utilisez le champ ci-dessus pour en créer.
                  </div>
                ) : (
                  <div className="space-y-2.5">
                    {chainsList.map((ch) => (
                      <div
                        key={ch.id}
                        className="rounded-lg border border-outline-variant bg-surface-container-low p-3 space-y-2"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <span className="text-xs font-semibold">{ch.name}</span>
                            <span className="rounded border border-outline-variant bg-surface-container px-1.5 py-0.5 text-[10px] text-on-surface-variant">
                              {ch.category}
                            </span>
                          </div>
                          <button
                            type="button"
                            onClick={() => handleDeleteChain(ch.id)}
                            title="Supprimer cette chaîne et ses agents"
                            className="rounded p-1 text-on-surface-variant hover:bg-error/15 hover:text-error"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </div>

                        <div className="grid gap-1.5 sm:grid-cols-2">
                          {(ch.nodes || []).map((n) => (
                            <div
                              key={n.id}
                              className="flex items-center justify-between gap-2 rounded border border-outline-variant/60 bg-surface-container-lowest px-2.5 py-1.5 text-[11px]"
                            >
                              <div className="min-w-0">
                                <div className="truncate font-medium text-on-surface">
                                  {n.data?.label || n.id}
                                </div>
                                {n.data?.role && (
                                  <div className="truncate text-[10px] text-on-surface-variant">
                                    {n.data.role}
                                  </div>
                                )}
                              </div>
                              {n.data?.model && (
                                <span className="shrink-0 rounded border border-primary/25 bg-primary/10 px-1.5 py-0.5 font-mono text-[10px] text-primary">
                                  {n.data.model}
                                </span>
                              )}
                            </div>
                          ))}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* ONGLET 2 : APPARENCE */}
            {tab === 'appearance' && (
              <div className="space-y-5">
                <div>
                  <h3 className="font-headline text-sm font-bold">Apparence</h3>
                  <p className="text-xs text-on-surface-variant">
                    Personnalise le contraste, la densité et les animations du cockpit Nexus.
                  </p>
                </div>

                <div className="space-y-2">
                  <div className="text-xs font-semibold">Thème d&apos;interface</div>
                  <div className="grid gap-2.5 sm:grid-cols-3">
                    {(
                      [
                        {
                          id: 'dark',
                          title: 'Sombre Nexus',
                          desc: 'Palette sombre optimisée pour les sessions prolongées',
                        },
                        {
                          id: 'light',
                          title: 'Clair',
                          desc: 'Interface lumineuse pour environnements très éclairés',
                        },
                        {
                          id: 'contrast',
                          title: 'Contraste renforcé',
                          desc: 'Bordures et lisibilité accrues',
                        },
                      ] as const
                    ).map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        onClick={() => setPrefs((p) => ({ ...p, theme: opt.id }))}
                        className={`rounded-lg border p-3.5 text-left transition ${
                          prefs.theme === opt.id
                            ? 'border-primary bg-primary/10'
                            : 'border-outline-variant bg-surface-container-low hover:bg-surface-container'
                        }`}
                      >
                        <div className="flex items-center justify-between">
                          <span className="text-xs font-semibold">{opt.title}</span>
                          {prefs.theme === opt.id && <Check className="h-3.5 w-3.5 text-primary" />}
                        </div>
                        <p className="mt-1 text-[11px] text-on-surface-variant">{opt.desc}</p>
                      </button>
                    ))}
                  </div>
                </div>

                <div className="space-y-2">
                  <div className="text-xs font-semibold">Densité d&apos;affichage</div>
                  <div className="grid grid-cols-3 gap-2">
                    {(
                      [
                        { id: 'compact', label: 'Compacte' },
                        { id: 'standard', label: 'Standard' },
                        { id: 'comfortable', label: 'Confortable' },
                      ] as const
                    ).map((d) => (
                      <button
                        key={d.id}
                        type="button"
                        onClick={() => setPrefs((p) => ({ ...p, density: d.id }))}
                        className={`rounded-md border px-3 py-2 text-xs font-medium transition ${
                          prefs.density === d.id
                            ? 'border-primary bg-primary/15 text-primary'
                            : 'border-outline-variant bg-surface-container-low text-on-surface-variant hover:text-on-surface'
                        }`}
                      >
                        {d.label}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="flex items-center justify-between rounded-lg border border-outline-variant bg-surface-container-low p-3.5">
                  <div>
                    <div className="text-xs font-semibold">Réduire les animations</div>
                    <div className="text-[11px] text-on-surface-variant">
                      Limite les mouvements des avatars dans l&apos;atelier du cluster.
                    </div>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={prefs.reducedMotion}
                    onClick={() => setPrefs((p) => ({ ...p, reducedMotion: !p.reducedMotion }))}
                    className={`relative inline-flex h-5 w-9 items-center rounded-full transition ${
                      prefs.reducedMotion ? 'bg-primary' : 'bg-surface-container-high'
                    }`}
                  >
                    <span
                      className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white transition ${
                        prefs.reducedMotion ? 'translate-x-4' : 'translate-x-1'
                      }`}
                    />
                  </button>
                </div>
              </div>
            )}

            {/* ONGLET 3 : API & CLÉS (ENTRANTE + SORTANTE) */}
            {tab === 'api' && (
              <div className="space-y-6">
                {/* SECTION 1 : API ENTRANTE */}
                <div className="space-y-3">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <div className="flex h-6 w-6 items-center justify-center rounded-md border border-primary/30 bg-primary/10 text-primary">
                        <ArrowDownLeft className="h-3.5 w-3.5" />
                      </div>
                      <h3 className="font-headline text-sm font-bold">API entrante</h3>
                    </div>
                    <span className="shrink-0 rounded-full border border-success/30 bg-success/10 px-2 py-0.5 font-mono text-[10px] text-success">
                      En direct
                    </span>
                  </div>

                  {/* URLs d'accès API OpenAI-compatible (/v1) : Public/Google Colab + Réseau local (LAN) */}
                  {(() => {
                    const net = resources?.network || cluster?.network;
                    const browserOrigin =
                      typeof window !== 'undefined' ? window.location.origin.replace(/\/$/, '') : '';
                    const isBrowserPublic =
                      browserOrigin.startsWith('https://') &&
                      !browserOrigin.includes('localhost') &&
                      !browserOrigin.includes('127.0.0.1');
                    const publicBaseUrl = net?.public_url || (isBrowserPublic ? browserOrigin : null);
                    const publicApiUrl =
                      net?.api_url_public || (publicBaseUrl ? `${publicBaseUrl}/v1` : null);
                    const lanApiUrl =
                      net?.api_url_lan ||
                      (net?.access_url ? `${net.access_url}/v1` : `${browserOrigin}/v1`);
                    const localApiUrl = net?.api_url_local || 'http://127.0.0.1:8000/v1';

                    return (
                      <div className="rounded-lg border border-outline-variant bg-surface-container-low p-3.5 space-y-2.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-1.5 text-xs font-semibold text-on-surface">
                            <Globe className="h-3.5 w-3.5 text-primary" />
                            <span>URLs d&apos;accès API (OpenAI-compatible /v1)</span>
                          </div>
                          <div className="flex items-center gap-1.5">
                            {publicApiUrl ? (
                              <>
                                <span className="rounded-full border border-success/30 bg-success/10 px-2 py-0.5 font-mono text-[10px] text-success">
                                  Accès distant actif
                                </span>
                                {net?.public_tunnel_managed && (
                                  <button
                                    type="button"
                                    disabled={tunnelBusy}
                                    onClick={() => handleToggleTunnel('stop')}
                                    className="rounded border border-outline-variant px-2 py-0.5 text-[10px] font-medium text-on-surface-variant hover:bg-error/10 hover:text-error disabled:opacity-50"
                                  >
                                    Arrêter tunnel
                                  </button>
                                )}
                              </>
                            ) : (
                              <button
                                type="button"
                                disabled={tunnelBusy}
                                onClick={() => handleToggleTunnel('start')}
                                className="inline-flex items-center gap-1 rounded-md border border-primary/40 bg-primary/15 px-2.5 py-1 text-[10px] font-semibold text-primary transition hover:bg-primary/25 disabled:opacity-50"
                              >
                                <Globe className="h-3 w-3" />
                                {tunnelBusy ? 'Ouverture tunnel HTTPS...' : 'Activer URL HTTPS publique'}
                              </button>
                            )}
                          </div>
                        </div>

                        {tunnelError && (
                          <div className="rounded border border-error/40 bg-error/10 px-2.5 py-1.5 text-[11px] text-error">
                            {tunnelError}
                          </div>
                        )}

                        <div className="grid gap-2 sm:grid-cols-2">
                          {/* URL Publique / Distante (Google Colab / Internet) */}
                          <div className="flex items-center justify-between gap-2 rounded border border-primary/35 bg-surface-container-lowest px-3 py-2 sm:col-span-2">
                            <div className="min-w-0">
                              <div className="text-[10px] font-semibold uppercase tracking-wider text-primary">
                                URL Publique / Distante (Google Colab &amp; hors réseau)
                              </div>
                              <div className="truncate font-mono text-xs font-semibold text-on-surface">
                                {publicApiUrl || 'Non activée — cliquez sur « Activer URL HTTPS publique »'}
                              </div>
                            </div>
                            {publicApiUrl && (
                              <button
                                type="button"
                                onClick={() => copyText('api-public-url', publicApiUrl)}
                                title="Copier l'URL API publique"
                                className="shrink-0 rounded p-1.5 text-on-surface-variant hover:bg-surface-container hover:text-on-surface"
                              >
                                {copiedId === 'api-public-url' ? (
                                  <Check className="h-3.5 w-3.5 text-success" />
                                ) : (
                                  <Copy className="h-3.5 w-3.5" />
                                )}
                              </button>
                            )}
                          </div>

                          {/* URL Réseau Local (LAN) */}
                          <div className="flex items-center justify-between gap-2 rounded border border-outline-variant/60 bg-surface-container-lowest px-3 py-2">
                            <div className="min-w-0">
                              <div className="text-[10px] uppercase tracking-wider text-on-surface-variant">
                                URL Réseau local (LAN / Wi-Fi)
                              </div>
                              <div className="truncate font-mono text-[11px] font-medium text-on-surface">
                                {lanApiUrl}
                              </div>
                            </div>
                            <button
                              type="button"
                              onClick={() => copyText('api-lan-url', lanApiUrl)}
                              title="Copier l'URL API LAN"
                              className="shrink-0 rounded p-1.5 text-on-surface-variant hover:bg-surface-container hover:text-on-surface"
                            >
                              {copiedId === 'api-lan-url' ? (
                                <Check className="h-3.5 w-3.5 text-success" />
                              ) : (
                                <Copy className="h-3.5 w-3.5" />
                              )}
                            </button>
                          </div>

                          {/* URL Locale (machine hôte) + Modèle */}
                          <div className="flex items-center justify-between gap-2 rounded border border-outline-variant/60 bg-surface-container-lowest px-3 py-2">
                            <div className="min-w-0">
                              <div className="text-[10px] uppercase tracking-wider text-on-surface-variant">
                                URL Locale &amp; Modèle OpenAI
                              </div>
                              <div className="truncate font-mono text-[11px] text-on-surface">
                                {localApiUrl} · <span className="font-semibold text-primary">nexus</span>
                              </div>
                            </div>
                            <button
                              type="button"
                              onClick={() => copyText('api-local-url', localApiUrl)}
                              title="Copier l'URL locale"
                              className="shrink-0 rounded p-1.5 text-on-surface-variant hover:bg-surface-container hover:text-on-surface"
                            >
                              {copiedId === 'api-local-url' ? (
                                <Check className="h-3.5 w-3.5 text-success" />
                              ) : (
                                <Copy className="h-3.5 w-3.5" />
                              )}
                            </button>
                          </div>
                        </div>

                        <div className="text-[10px] text-on-surface-variant">
                          Compatible <strong>Open WebUI</strong>, <strong>VS Code (Continue, Cline, Roo Code, Copilot BYOK)</strong>, <strong>n8n</strong> et tout client OpenAI : utilisez l&apos;URL <code className="font-mono">/v1</code> ci-dessus, le modèle <code className="font-mono font-semibold text-on-surface">nexus</code> et votre clé <code className="font-mono">nx_live_...</code>.
                        </div>

                        {/* Config prête à copier pour VS Code (Continue.dev / Cline / Roo Code / Copilot BYOK) */}
                        {(() => {
                          const bestApiUrl = publicApiUrl || lanApiUrl;
                          const keyPlaceholder = apiTestKey.trim() || 'nx_live_VOTRE_CLE';
                          const continueYaml = `name: Nexus Local\nversion: 1.0.0\nschema: v1\nmodels:\n  - name: Nexus (Chat & Agents)\n    provider: openai\n    model: nexus\n    apiBase: ${bestApiUrl}\n    apiKey: ${keyPlaceholder}\n    roles:\n      - chat\n      - edit\n      - apply\n  - name: Nexus Autocomplete\n    provider: openai\n    model: nexus\n    apiBase: ${bestApiUrl}\n    apiKey: ${keyPlaceholder}\n    roles:\n      - autocomplete`;
                          return (
                            <div className="rounded-md border border-outline-variant/70 bg-surface-container-lowest p-2.5 space-y-2">
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <span className="text-[11px] font-semibold text-on-surface">
                                  Intégration VS Code (Continue.dev · Cline · Roo Code · Copilot BYOK)
                                </span>
                                <button
                                  type="button"
                                  onClick={() => copyText('vscode-continue-yaml', continueYaml)}
                                  className="inline-flex items-center gap-1 rounded border border-primary/40 bg-primary/10 px-2 py-0.5 text-[10px] font-semibold text-primary hover:bg-primary/20"
                                >
                                  {copiedId === 'vscode-continue-yaml' ? (
                                    <Check className="h-3 w-3 text-success" />
                                  ) : (
                                    <Copy className="h-3 w-3" />
                                  )}
                                  Copier config Continue (.yaml)
                                </button>
                              </div>
                              <div className="grid gap-1.5 text-[10px] text-on-surface-variant sm:grid-cols-3">
                                <div className="rounded bg-surface-container-low px-2 py-1">
                                  <span className="font-semibold text-on-surface">Provider :</span> OpenAI Compatible
                                </div>
                                <div className="rounded bg-surface-container-low px-2 py-1 truncate" title={bestApiUrl}>
                                  <span className="font-semibold text-on-surface">Base URL :</span>{' '}
                                  <code className="font-mono">{bestApiUrl}</code>
                                </div>
                                <div className="rounded bg-surface-container-low px-2 py-1">
                                  <span className="font-semibold text-on-surface">Model ID :</span>{' '}
                                  <code className="font-mono font-semibold text-primary">nexus</code>
                                </div>
                              </div>
                            </div>
                          );
                        })()}
                      </div>
                    );
                  })()}

                  {/* Créer une nouvelle clé API entrante */}
                  {keyError && (
                    <div className="rounded-md border border-error/40 bg-error/10 px-3 py-1.5 text-xs text-error">
                      {keyError}
                    </div>
                  )}
                  <form onSubmit={handleCreateInboundKey} className="flex gap-2">
                    <input
                      type="text"
                      value={newKeyLabel}
                      onChange={(e) => setNewKeyLabel(e.target.value)}
                      placeholder="Nom de l'application (ex. ERP Interne, Bot Slack, n8n...)"
                      className="flex-1 rounded-md border border-outline-variant bg-surface-container-low px-3 py-1.5 text-xs text-on-surface placeholder:text-on-surface-variant/70 outline-none focus:border-primary"
                    />
                    <button
                      type="submit"
                      disabled={!newKeyLabel.trim() || creatingKey}
                      className="inline-flex items-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-xs font-semibold text-on-primary transition hover:opacity-90 disabled:opacity-40"
                    >
                      <Plus className="h-3.5 w-3.5" />
                      {creatingKey ? 'Création...' : 'Générer une clé'}
                    </button>
                  </form>

                  {/* Liste des clés entrantes distribuées (persistées en base SQLite) */}
                  {inboundKeys.length === 0 ? (
                    <div className="rounded-lg border border-outline-variant bg-surface-container-low py-5 text-center text-xs text-on-surface-variant">
                      Aucune clé API entrante générée. Créez-en une ci-dessus pour connecter une application à Nexus.
                    </div>
                  ) : (
                    <div className="space-y-2">
                      {inboundKeys.map((item) => (
                        <div
                          key={item.id}
                          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-outline-variant bg-surface-container-low px-3.5 py-2.5"
                        >
                          <div className="min-w-0">
                            <div className="text-xs font-semibold">{item.label}</div>
                            <div className="mt-1 font-mono text-[11px] text-on-surface-variant">
                              {item.key_masked}
                            </div>
                          </div>
                          <div className="flex items-center gap-1">
                            {item.api_key && (
                              <button
                                type="button"
                                onClick={() => copyText(item.id, item.api_key!)}
                                title="Copier la clé API"
                                className="rounded p-1.5 text-on-surface-variant hover:bg-surface-container hover:text-on-surface"
                              >
                                {copiedId === item.id ? (
                                  <Check className="h-3.5 w-3.5 text-success" />
                                ) : (
                                  <Copy className="h-3.5 w-3.5" />
                                )}
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => handleDeleteInboundKey(item.id)}
                              title="Révoquer cette clé"
                              className="rounded p-1.5 text-on-surface-variant hover:bg-error/15 hover:text-error"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}

                  {/* Chat de test connecté directement à POST /v1/chat/completions */}
                  <div className="rounded-lg border border-primary/30 bg-surface-container-low/80 p-3 space-y-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-primary">
                        Chat de test API entrante (/v1/chat/completions)
                      </span>
                      <span className="font-mono text-[10px] text-on-surface-variant">
                        Simule une app cliente externe
                      </span>
                    </div>
                    <input
                      type="password"
                      value={apiTestKey}
                      onChange={(e) => setApiTestKey(e.target.value)}
                      placeholder="Collez votre clé nx_live_... (pré-remplie à la création)"
                      className="w-full rounded-md border border-outline-variant bg-surface-container-lowest px-2.5 py-1.5 font-mono text-[11px] text-on-surface outline-none focus:border-primary"
                    />
                    {apiTestMessages.length > 0 && (
                      <div className="max-h-36 space-y-1.5 overflow-y-auto rounded-md border border-outline-variant/60 bg-surface-container-lowest p-2.5 text-[11px]">
                        {apiTestMessages.map((m, idx) => (
                          <div
                            key={idx}
                            className={`flex flex-col ${m.role === 'user' ? 'items-end' : 'items-start'}`}
                          >
                            <div
                              className={`max-w-[88%] space-y-0.5 rounded-md px-2.5 py-1.5 leading-relaxed ${
                                m.role === 'user'
                                  ? 'bg-primary text-on-primary'
                                  : 'border border-outline-variant bg-surface-container-low text-on-surface'
                              }`}
                            >
                              {m.role === 'assistant' ? renderMd(m.content) : m.content}
                            </div>
                            {m.meta && (
                              <span className="mt-0.5 font-mono text-[9px] text-on-surface-variant">
                                {m.meta}
                              </span>
                            )}
                          </div>
                        ))}
                        <div ref={apiChatEndRef} />
                      </div>
                    )}
                    <form onSubmit={handleApiTestSend} className="flex gap-2">
                      <input
                        type="text"
                        value={apiTestInput}
                        onChange={(e) => setApiTestInput(e.target.value)}
                        placeholder="Envoyez un prompt comme une app externe..."
                        className="flex-1 rounded-md border border-outline-variant bg-surface-container-lowest px-2.5 py-1.5 text-xs text-on-surface outline-none focus:border-primary"
                      />
                      <button
                        type="submit"
                        disabled={!apiTestKey.trim() || !apiTestInput.trim() || apiTestBusy}
                        className="rounded-md bg-primary px-3 py-1.5 text-xs font-semibold text-on-primary transition hover:opacity-90 disabled:opacity-40"
                      >
                        {apiTestBusy ? 'Envoi...' : 'Tester'}
                      </button>
                    </form>
                  </div>
                </div>

                <div className="border-t border-outline-variant/60" />

                {/* SECTION 2 : API SORTANTE */}
                <div className="space-y-3">
                  <div className="flex items-center gap-2">
                    <div className="flex h-6 w-6 items-center justify-center rounded-md border border-secondary/30 bg-secondary/10 text-secondary">
                      <ArrowUpRight className="h-3.5 w-3.5" />
                    </div>
                    <h3 className="font-headline text-sm font-bold">API sortante</h3>
                  </div>

                  {connectors.length === 0 ? (
                    <div className="rounded-lg border border-outline-variant bg-surface-container-low py-8 text-center text-xs text-on-surface-variant">
                      Aucun connecteur sortant configuré pour cet espace.
                    </div>
                  ) : (
                    <div className="space-y-2">
                      {connectors.map((c) => (
                        <div
                          key={c.id}
                          className="rounded-lg border border-outline-variant bg-surface-container-low p-3"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex items-center gap-2">
                              <span
                                className={`h-2 w-2 rounded-full ${
                                  c.status === 'online' ? 'bg-success' : 'bg-error'
                                }`}
                              />
                              <span className="text-xs font-semibold">{c.name}</span>
                              <span className="rounded border border-outline-variant bg-surface-container px-1.5 py-0.5 font-mono text-[10px] uppercase text-on-surface-variant">
                                {c.connector_type}
                              </span>
                            </div>
                            <span className="font-mono text-[10px] text-on-surface-variant">
                              {c.last_latency_ms ? `${c.last_latency_ms} ms` : c.status}
                            </span>
                          </div>

                          <div className="mt-2 grid gap-2 sm:grid-cols-2">
                            <div className="rounded border border-outline-variant/60 bg-surface-container-lowest px-2.5 py-1.5">
                              <div className="text-[9px] uppercase tracking-wider text-on-surface-variant">
                                Clé sortante
                              </div>
                              <div className="truncate font-mono text-[11px] text-on-surface">
                                {c.has_api_key ? c.api_key_masked || '••••••••••••' : 'Aucune clé (local)'}
                              </div>
                            </div>

                            <div className="flex items-center justify-between gap-2 rounded border border-outline-variant/60 bg-surface-container-lowest px-2.5 py-1.5">
                              <div className="min-w-0">
                                <div className="text-[9px] uppercase tracking-wider text-on-surface-variant">
                                  Endpoint
                                </div>
                                <div className="truncate font-mono text-[11px] text-on-surface">
                                  {c.base_url}
                                </div>
                              </div>
                              <button
                                type="button"
                                onClick={() => copyText(c.id, c.base_url)}
                                title="Copier l'endpoint"
                                className="shrink-0 rounded p-1 text-on-surface-variant hover:bg-surface-container hover:text-on-surface"
                              >
                                {copiedId === c.id ? (
                                  <Check className="h-3.5 w-3.5 text-success" />
                                ) : (
                                  <Copy className="h-3.5 w-3.5" />
                                )}
                              </button>
                            </div>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            )}

            {/* ONGLET 4 : PLACE & STOCKAGE (2 ENVIRONNEMENTS DYNAMIQUES) */}
            {tab === 'storage' && (
              <div className="space-y-4">
                <div>
                  <h3 className="font-headline text-sm font-bold">
                    2 Environnements de ressources (dynamiques)
                  </h3>
                  <p className="text-xs text-on-surface-variant">
                    Scannés en temps réel selon les programmes actifs : <strong>Mémoire (RAM/VRAM)</strong> pour les modèles IA et <strong>Stockage</strong> pour la mémoire IA &amp; les presets d&apos;agents.
                  </p>
                </div>

                {storageMsg && (
                  <div className="rounded-lg border border-primary/30 bg-primary/10 px-3.5 py-2 text-xs text-primary">
                    {storageMsg}
                  </div>
                )}

                {/* ENVIRONNEMENT 1 : MÉMOIRE VIVE (RAM) & VRAM GPU POUR LES MODÈLES IA */}
                {(() => {
                  const mem = resources?.memory_env;
                  const memPct = mem ? mem.budget_used_pct : vramPct;
                  return (
                    <div className="rounded-lg border border-outline-variant bg-surface-container-low p-4 space-y-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <Server className="h-4 w-4 text-primary" />
                          <div>
                            <div className="text-xs font-semibold">
                              1. Mémoire vive (RAM) &amp; VRAM — Modèles IA
                            </div>
                            <div className="text-[10px] text-on-surface-variant">
                              S&apos;adapte automatiquement selon les autres logiciels actifs sur l&apos;appareil
                            </div>
                          </div>
                        </div>
                        <span className="font-mono text-xs tabular-nums">
                          {mem
                            ? `${fmtFr(mem.models_loaded_gb)} / ${fmtFr(mem.effective_budget_gb)} Go alloués`
                            : cluster
                              ? `${fmtFr(cluster.vram_used_gb)} / ${fmtFr(cluster.vram_total_gb)} Go`
                              : '—'}
                        </span>
                      </div>

                      {/* Sélecteur Auto dynamique vs Manuel */}
                      <div className="flex flex-wrap items-center gap-2 rounded-md border border-outline-variant/60 bg-surface-container-lowest p-2.5">
                        <div className="inline-flex rounded-md border border-outline-variant bg-surface-container-low p-0.5 text-[11px]">
                          <button
                            type="button"
                            onClick={() => {
                              setMemModeInput('auto');
                              setPolicyDirty(true);
                            }}
                            className={`rounded px-2.5 py-1 font-medium transition ${
                              memModeInput === 'auto'
                                ? 'bg-primary text-on-primary'
                                : 'text-on-surface-variant hover:text-on-surface'
                            }`}
                          >
                            Auto (max dynamique)
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setMemModeInput('manual');
                              setPolicyDirty(true);
                            }}
                            className={`rounded px-2.5 py-1 font-medium transition ${
                              memModeInput === 'manual'
                                ? 'bg-primary text-on-primary'
                                : 'text-on-surface-variant hover:text-on-surface'
                            }`}
                          >
                            Manuel (Go)
                          </button>
                        </div>

                        {memModeInput === 'manual' && (
                          <div className="flex items-center gap-1.5 text-xs">
                            <input
                              type="number"
                              min={1}
                              max={2048}
                              step={0.5}
                              value={memLimitInput}
                              onChange={(e) => {
                                setMemLimitInput(e.target.value);
                                setPolicyDirty(true);
                              }}
                              className="w-20 rounded border border-outline-variant bg-surface-container-low px-2 py-1 font-mono text-xs text-on-surface outline-none focus:border-primary"
                            />
                            <span className="text-[11px] text-on-surface-variant">Go max</span>
                          </div>
                        )}

                        <button
                          type="button"
                          onClick={() => handleSaveResourcePolicy('memory')}
                          disabled={storageBusy === 'memory'}
                          className="ml-auto rounded-md bg-primary px-2.5 py-1 text-[11px] font-semibold text-on-primary transition hover:opacity-90 disabled:opacity-50"
                        >
                          {storageBusy === 'memory' ? 'Application...' : 'Appliquer'}
                        </button>
                      </div>

                      <div className="h-2.5 w-full overflow-hidden rounded-full bg-surface-container-high">
                        <div
                          className={`h-full rounded-full transition-all ${
                            memPct > 88 ? 'bg-error' : 'bg-primary'
                          }`}
                          style={{ width: `${Math.min(100, memPct)}%` }}
                        />
                      </div>

                      {mem && (
                        <div className="grid gap-2 sm:grid-cols-4 text-[11px]">
                          <div className="rounded border border-outline-variant/60 bg-surface-container-lowest p-2">
                            <div className="text-[10px] text-on-surface-variant">Disponible maintenant</div>
                            <div className="mt-0.5 font-mono font-semibold text-success">
                              {fmtFr(mem.headroom_now_gb)} Go
                            </div>
                          </div>
                          <div className="rounded border border-outline-variant/60 bg-surface-container-lowest p-2">
                            <div className="text-[10px] text-on-surface-variant">Autres programmes</div>
                            <div className="mt-0.5 font-mono font-medium">
                              {fmtFr(mem.other_programs_gb)} Go
                            </div>
                          </div>
                          <div className="rounded border border-outline-variant/60 bg-surface-container-lowest p-2">
                            <div className="text-[10px] text-on-surface-variant">VRAM GPU libre</div>
                            <div className="mt-0.5 font-mono font-medium">
                              {mem.gpu_total_gb > 0
                                ? `${fmtFr(mem.gpu_free_gb)} / ${fmtFr(mem.gpu_total_gb)} Go`
                                : mem.is_unified_memory
                                  ? 'Unifiée Metal'
                                  : 'CPU seul'}
                            </div>
                          </div>
                          <div className="rounded border border-outline-variant/60 bg-surface-container-lowest p-2">
                            <div className="text-[10px] text-on-surface-variant">RAM système libre</div>
                            <div className="mt-0.5 font-mono font-medium">
                              {fmtFr(mem.ram_free_gb)} / {fmtFr(mem.ram_total_gb)} Go
                            </div>
                          </div>
                        </div>
                      )}

                      {mem?.capped_by_live_load && (
                        <div className="rounded border border-amber-500/40 bg-amber-500/10 px-2.5 py-1.5 text-[11px] text-amber-300">
                          Plafond manuel temporairement réduit à {fmtFr(mem.effective_budget_gb)} Go car d&apos;autres programmes occupent actuellement {fmtFr(mem.other_programs_gb)} Go.
                        </div>
                      )}

                      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-on-surface-variant">
                        <span>
                          Modèles chargés : <strong className="text-on-surface">{cluster?.active_count ?? 0}</strong> ·
                          Capacité recommandée : <strong className="text-on-surface">{mem?.recommended_max_models ?? 1}</strong> simultané(s) ·
                          Réserve OS : <strong className="text-on-surface">{mem ? fmtFr(mem.reserve_os_gb) : '—'} Go</strong>
                        </span>
                        <button
                          type="button"
                          onClick={handleUnloadIdle}
                          disabled={storageBusy === 'unload'}
                          className="inline-flex items-center gap-1.5 rounded-md border border-outline-variant bg-surface-container px-2.5 py-1 text-[11px] font-medium text-on-surface transition hover:border-primary/50 disabled:opacity-50"
                        >
                          <Trash2 className="h-3 w-3" />
                          {storageBusy === 'unload' ? 'Libération...' : 'Libérer les modèles inactifs'}
                        </button>
                      </div>

                      {/* Compatibilité en temps réel des modèles de la bibliothèque */}
                      {resources?.model_compatibility && resources.model_compatibility.length > 0 && (
                        <div className="space-y-1.5 pt-1 border-t border-outline-variant/50">
                          <div className="text-[10px] font-semibold uppercase tracking-wider text-on-surface-variant">
                            Compatibilité temps réel de la bibliothèque de modèles
                          </div>
                          <div className="grid gap-1.5 sm:grid-cols-2">
                            {resources.model_compatibility.map((m) => (
                              <div
                                key={m.id}
                                className="flex items-center justify-between gap-2 rounded border border-outline-variant/50 bg-surface-container-lowest px-2.5 py-1.5 text-[11px]"
                              >
                                <div className="min-w-0">
                                  <div className="truncate font-mono font-medium text-on-surface">
                                    {m.id}
                                  </div>
                                  <div className="truncate text-[10px] text-on-surface-variant">
                                    {m.role} · {fmtFr(m.required_gb)} Go
                                  </div>
                                </div>
                                <span
                                  className={`shrink-0 rounded px-1.5 py-0.5 font-mono text-[9px] font-semibold ${
                                    m.loaded
                                      ? 'bg-primary/20 text-primary'
                                      : m.tier === 'gpu_optimal' && m.fits_now
                                        ? 'bg-success/15 text-success'
                                        : m.tier === 'ram_offload' && m.fits_now
                                          ? 'bg-secondary/15 text-secondary'
                                          : 'bg-error/15 text-error'
                                  }`}
                                >
                                  {m.loaded
                                    ? 'Chargé'
                                    : m.tier === 'gpu_optimal' && m.fits_now
                                      ? 'GPU OK'
                                      : m.tier === 'ram_offload' && m.fits_now
                                        ? 'RAM OK'
                                        : 'Trop grand'}
                                </span>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })()}

                {/* ENVIRONNEMENT 2 : STOCKAGE DISQUE (MÉMOIRE IA, PRESETS & CHAÎNES D'AGENTS) */}
                {(() => {
                  const st = resources?.storage_env;
                  const diskPct = st ? st.budget_used_pct : (cluster?.storage_pct ?? 0);
                  return (
                    <div className="rounded-lg border border-outline-variant bg-surface-container-low p-4 space-y-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <HardDrive className="h-4 w-4 text-secondary" />
                          <div>
                            <div className="text-xs font-semibold">
                              2. Stockage — Mémoire IA, Presets &amp; Chaînes d&apos;agents
                            </div>
                            <div className="text-[10px] text-on-surface-variant">
                              Espace alloué aux archives RAG/Vault, presets d&apos;agents et modèles locaux
                            </div>
                          </div>
                        </div>
                        <span className="font-mono text-xs tabular-nums">
                          {st
                            ? `${fmtFr(st.nexus_total_gb)} / ${fmtFr(st.effective_budget_gb)} Go alloués`
                            : '—'}
                        </span>
                      </div>

                      {/* Sélecteur Auto dynamique vs Manuel */}
                      <div className="flex flex-wrap items-center gap-2 rounded-md border border-outline-variant/60 bg-surface-container-lowest p-2.5">
                        <div className="inline-flex rounded-md border border-outline-variant bg-surface-container-low p-0.5 text-[11px]">
                          <button
                            type="button"
                            onClick={() => {
                              setDiskModeInput('auto');
                              setPolicyDirty(true);
                            }}
                            className={`rounded px-2.5 py-1 font-medium transition ${
                              diskModeInput === 'auto'
                                ? 'bg-secondary text-white'
                                : 'text-on-surface-variant hover:text-on-surface'
                            }`}
                          >
                            Auto (max dynamique)
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setDiskModeInput('manual');
                              setPolicyDirty(true);
                            }}
                            className={`rounded px-2.5 py-1 font-medium transition ${
                              diskModeInput === 'manual'
                                ? 'bg-secondary text-white'
                                : 'text-on-surface-variant hover:text-on-surface'
                            }`}
                          >
                            Manuel (Go)
                          </button>
                        </div>

                        {diskModeInput === 'manual' && (
                          <div className="flex items-center gap-1.5 text-xs">
                            <input
                              type="number"
                              min={1}
                              max={100000}
                              step={1}
                              value={diskLimitInput}
                              onChange={(e) => {
                                setDiskLimitInput(e.target.value);
                                setPolicyDirty(true);
                              }}
                              className="w-24 rounded border border-outline-variant bg-surface-container-low px-2 py-1 font-mono text-xs text-on-surface outline-none focus:border-secondary"
                            />
                            <span className="text-[11px] text-on-surface-variant">Go max</span>
                          </div>
                        )}

                        <button
                          type="button"
                          onClick={() => handleSaveResourcePolicy('storage')}
                          disabled={storageBusy === 'storage'}
                          className="ml-auto rounded-md bg-secondary px-2.5 py-1 text-[11px] font-semibold text-white transition hover:opacity-90 disabled:opacity-50"
                        >
                          {storageBusy === 'storage' ? 'Application...' : 'Appliquer'}
                        </button>
                      </div>

                      <div className="h-2.5 w-full overflow-hidden rounded-full bg-surface-container-high">
                        <div
                          className={`h-full rounded-full transition-all ${
                            diskPct > 90 ? 'bg-error' : 'bg-secondary'
                          }`}
                          style={{ width: `${Math.min(100, diskPct)}%` }}
                        />
                      </div>

                      <div className="grid gap-2 sm:grid-cols-4 text-[11px]">
                        <div className="rounded border border-outline-variant/60 bg-surface-container-lowest p-2.5">
                          <div className="text-[10px] text-on-surface-variant">Modèles IA stockés</div>
                          <div className="mt-0.5 font-mono font-semibold">
                            {st ? `${fmtFr(st.breakdown.models_disk_gb)} Go` : '—'}
                          </div>
                          <div className="text-[10px] text-on-surface-variant">
                            {st?.counts.models_installed ?? cluster?.models.length ?? 0} modèle(s) installé(s)
                          </div>
                        </div>

                        <div className="rounded border border-outline-variant/60 bg-surface-container-lowest p-2.5">
                          <div className="text-[10px] text-on-surface-variant">Mémoire des IA (RAG / Vault)</div>
                          <div className="mt-0.5 font-mono font-semibold">
                            {st ? `${fmtFr(st.breakdown.ai_memory_mb)} Mo` : '—'}
                          </div>
                          <div className="text-[10px] text-on-surface-variant">
                            {ragStatus?.local_index?.files_count ?? ragStatus?.indexed_documents ?? 0} doc(s) · {(st?.counts.vault_files ?? 0) + (st?.counts.nas_files ?? 0)} fichier(s)
                          </div>
                        </div>

                        <div className="rounded border border-outline-variant/60 bg-surface-container-lowest p-2.5">
                          <div className="text-[10px] text-on-surface-variant">Presets &amp; Chaînes</div>
                          <div className="mt-0.5 font-mono font-semibold">
                            {st ? `${fmtFr(st.breakdown.presets_and_chains_mb)} Mo` : '—'}
                          </div>
                          <div className="text-[10px] text-on-surface-variant">
                            {(st?.counts.presets ?? 0) + (st?.counts.enterprise_templates ?? 0)} presets · {st?.counts.active_chains ?? 0} chaîne(s)
                          </div>
                        </div>

                        <div className="rounded border border-outline-variant/60 bg-surface-container-lowest p-2.5">
                          <div className="text-[10px] text-on-surface-variant">Runtime Nexus (venv/UI)</div>
                          <div className="mt-0.5 font-mono font-semibold">
                            {st?.breakdown.app_runtime_mb !== undefined ? `${fmtFr(st.breakdown.app_runtime_mb)} Mo` : '—'}
                          </div>
                          <div className="text-[10px] text-on-surface-variant">
                            Environnement isolé
                          </div>
                        </div>
                      </div>

                      {/* Liste des modèles installés sur disque avec suppression rapide */}
                      {cluster && cluster.models.length > 0 && (
                        <div className="space-y-1.5 border-t border-outline-variant/50 pt-2">
                          <div className="text-[10px] font-semibold uppercase tracking-wider text-on-surface-variant">
                            Modèles Ollama sur disque (libérer de l&apos;espace)
                          </div>
                          <div className="grid gap-1.5 sm:grid-cols-2">
                            {cluster.models.map((m) => (
                              <div
                                key={m.id}
                                className="flex items-center justify-between gap-2 rounded border border-outline-variant/50 bg-surface-container-lowest px-2.5 py-1.5 text-[11px]"
                              >
                                <div className="min-w-0">
                                  <div className="truncate font-mono font-medium text-on-surface">{m.name}</div>
                                  <div className="text-[10px] text-on-surface-variant">
                                    {fmtFr(m.vram_gb)} Go · {m.is_chef ? 'Orchestrateur actif' : m.active ? 'En VRAM' : 'Sur disque'}
                                  </div>
                                </div>
                                {!m.is_chef && (
                                  <button
                                    type="button"
                                    disabled={storageBusy === `del:${m.name}`}
                                    onClick={() => handleDeleteDiskModel(m.name)}
                                    title={`Supprimer ${m.name} du disque`}
                                    className="shrink-0 rounded p-1 text-on-surface-variant transition hover:bg-error/15 hover:text-error disabled:opacity-40"
                                  >
                                    <Trash2 className="h-3.5 w-3.5" />
                                  </button>
                                )}
                              </div>
                            ))}
                          </div>
                        </div>
                      )}

                      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-on-surface-variant">
                        <span>
                          Restant dans le quota :{' '}
                          <strong className="text-on-surface">{st ? `${fmtFr(st.remaining_gb)} Go` : '—'}</strong> ·
                          Disque libre OS :{' '}
                          <strong className="text-on-surface">{st ? `${fmtFr(st.disk_free_gb)} Go` : '—'}</strong>
                        </span>
                        <button
                          type="button"
                          onClick={handleReindexRag}
                          disabled={storageBusy === 'rag'}
                          className="inline-flex items-center gap-1.5 rounded-md border border-outline-variant bg-surface-container px-3 py-1.5 text-[11px] font-medium text-on-surface transition hover:border-primary/50 disabled:opacity-50"
                        >
                          <RefreshCw className={`h-3 w-3 ${storageBusy === 'rag' ? 'animate-spin' : ''}`} />
                          {storageBusy === 'rag' ? 'Indexation en cours...' : 'Réindexer les documents NAS'}
                        </button>
                      </div>
                    </div>
                  );
                })()}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
