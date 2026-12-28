import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  BarChart3,
  Check,
  Download,
  Eraser,
  Package,
  Send,
  X,
  XCircle,
} from 'lucide-react';
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { apiFetch, withTenantParam } from '../lib/api';
import { useAuth } from '../lib/auth';
import {
  AgentChain,
  ChainNodeDTO,
  ChefProposal,
  ClusterAvatarSpec,
  ClusterModel,
  ClusterStatus,
  DashboardData,
} from '../types';
import { ActiveAgentAvatar, PixelAgentSprite, PixelClusterHQ } from '../components/PixelClusterHQ';
import { ArchivesModal } from '../components/ArchivesModal';
import { formatCompactTokens, formatNumber, formatTimeFr } from '../lib/format';

type MetricModalKind = 'none' | 'latency' | 'tokens' | 'tps' | 'load' | 'power' | 'memory';

interface LiveMetricSample {
  time: string;
  tps: number;
  load_pct: number;
  temp_c: number;
  power_w: number;
  mem_gb: number;
  mem_pct: number;
}

function fmtFr(n: number): string {
  return n.toFixed(1).replace('.', ',');
}

function renderInlineMarkdown(line: string): React.ReactNode[] {
  const parts = line.split(/(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)/g);
  return parts.map((part, idx) => {
    if (part.startsWith('**') && part.endsWith('**')) {
      return (
        <strong key={idx} className="font-semibold text-on-surface">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith('*') && part.endsWith('*') && part.length > 2) {
      return (
        <em key={idx} className="italic text-primary/90">
          {part.slice(1, -1)}
        </em>
      );
    }
    if (part.startsWith('`') && part.endsWith('`')) {
      return (
        <code
          key={idx}
          className="rounded bg-surface-container-high px-1 py-0.5 font-mono text-[10px] text-secondary"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    return <React.Fragment key={idx}>{part}</React.Fragment>;
  });
}

function renderMarkdownBlock(text: string): React.ReactNode {
  return text.split('\n').map((line, i) => {
    const trimmed = line.trim();
    if (!trimmed) return <div key={i} className="h-1.5" />;
    if (trimmed.startsWith('- ') || trimmed.startsWith('• ')) {
      return (
        <div key={i} className="flex items-start gap-1.5 pl-1">
          <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-primary" />
          <span>{renderInlineMarkdown(trimmed.slice(2))}</span>
        </div>
      );
    }
    return <div key={i}>{renderInlineMarkdown(line)}</div>;
  });
}

function extractInteractiveChoices(reply: string, modeUsed?: string): Array<{ label: string; prompt: string }> {
  // 1. Catalogue de chaînes d'entreprise -> boutons 1-clic directs
  if (modeUsed === 'catalog' || reply.includes('Voici les chaînes d\'entreprise prêtes à créer')) {
    const matches = Array.from(reply.matchAll(/\*\*([^*]+)\*\*/g)).map((m) => m[1].trim());
    const poles = new Set([
      'Développement & IT',
      'Support Client & SAV',
      'Commercial & Marketing',
      'Finance, Juridique & Admin',
      'Ressources Humaines',
      'Industrie, CAO & ERP',
      'Multi-Agents MoE',
    ]);
    const chainNames = matches.filter((m) => !poles.has(m));
    return chainNames.slice(0, 15).map((name) => ({
      label: name,
      prompt: `Crée une chaîne ${name}`,
    }));
  }

  // 2. Suggestions citées entre guillemets « ... »
  const quoted = Array.from(reply.matchAll(/«\s*([^»]+?)\s*»/g)).map((m) => m[1].trim());
  if (quoted.length > 0) {
    return quoted.slice(0, 4).map((q) => ({ label: q, prompt: q }));
  }

  // 3. Uniquement si l'Orchestrateur pose une vraie question de confirmation d'action (jamais sur "Comment puis-je t'aider ?")
  const lower = reply.toLowerCase();
  const isActionConfirm =
    reply.includes('?') &&
    (lower.includes('veux-tu que je') ||
      lower.includes('souhaites-tu que je') ||
      lower.includes('confirmes-tu') ||
      lower.includes('dois-je créer') ||
      lower.includes('dois-je supprimer'));
  if (isActionConfirm) {
    return [
      { label: 'Oui, vas-y', prompt: 'Oui, vas-y' },
      { label: 'Non merci', prompt: 'Non merci' },
    ];
  }
  return [];
}

const CHEF_SUGGESTIONS = [
  'Pourquoi cette chaîne est en panne ?',
  'Remplace le modèle d’audit par Ollama Qwen',
  'Ajoute une étape de relecture avant la sortie',
  'Rends le prompt de synthèse plus concis',
];

function fallbackNodeAvatar(nodeType: string): ClusterAvatarSpec {
  switch (nodeType) {
    case 'rag':
      return { skin: '#E5B89B', hair: '#1F2937', suit: '#065F46', accent: '#A7F3D0', accessory: 'none' };
    case 'tool':
      return { skin: '#F7D3B5', hair: '#2D3134', suit: '#1D4ED8', accent: '#CAD3FF', accessory: 'headset' };
    case 'input_nas':
      return { skin: '#F2C19E', hair: '#4B5563', suit: '#374151', accent: '#93C5FD', accessory: 'glasses' };
    case 'output':
      return { skin: '#D99B72', hair: '#181C1F', suit: '#0F766E', accent: '#FDE68A', accessory: 'stylus' };
    default:
      return { skin: '#E8B490', hair: '#7F2500', suit: '#006A61', accent: '#86F2E4', accessory: 'glasses' };
  }
}

export const CockpitPage: React.FC = () => {
  const { user, activeTenantId } = useAuth();
  const effTenant = user?.role === 'admin_plateforme' ? activeTenantId : null;

  const [cluster, setCluster] = useState<ClusterStatus | null>(null);
  const [chains, setChains] = useState<AgentChain[]>([]);
  const [dashMetrics, setDashMetrics] = useState<DashboardData | null>(null);
  const [activeChainId, setActiveChainId] = useState<string>('');
  const [chefHistory, setChefHistory] = useState<ChefProposal[]>([]);
  const [selectedModelId, setSelectedModelId] = useState<string | null>(null);
  const [selectedChainNode, setSelectedChainNode] = useState<ChainNodeDTO | null>(null);
  const [inspectedChainId, setInspectedChainId] = useState<string | null>(null);
  const [deactivatingChain, setDeactivatingChain] = useState(false);
  const [inactiveOpen, setInactiveOpen] = useState(false);
  const [archivesOpen, setArchivesOpen] = useState(false);
  const [catalogOpen, setCatalogOpen] = useState(false);
  const [catalogTab, setCatalogTab] = useState<'ecosystem' | 'templates'>('ecosystem');
  const [catalogTemplates, setCatalogTemplates] = useState<
    Array<{
      key: string;
      pole: string;
      name: string;
      description: string;
      preferred_model: string;
      tier_id?: string;
      use_rag: boolean;
      agents_count: number;
    }>
  >([]);
  const [ecosystemInfo, setEcosystemInfo] = useState<{
    detected_tier: { id: string; name: string; boss_model: string; embedding_model: string };
    agents: Array<{
      key: string;
      name: string;
      pole: string;
      role: string;
      skills: string[];
      use_rag: boolean;
      recommended_model: string;
    }>;
  } | null>(null);
  const [catalogSearch, setCatalogSearch] = useState('');
  const [deployingKey, setDeployingKey] = useState<string | null>(null);

  const openCatalogModal = async () => {
    setCatalogOpen(true);
    try {
      const [list, eco] = await Promise.all([
        apiFetch<typeof catalogTemplates>('/api/catalog/enterprise-templates').catch(() => []),
        apiFetch<NonNullable<typeof ecosystemInfo>>('/api/catalog/ecosystem').catch(() => null),
      ]);
      setCatalogTemplates(list);
      if (eco) setEcosystemInfo(eco);
    } catch {
      // ignore
    }
  };

  const handleDeployEcosystemAgent = async (agentKey: string, name: string) => {
    setDeployingKey(agentKey);
    try {
      await apiFetch(
        withTenantParam(`/api/catalog/ecosystem/agents/${agentKey}/deploy`, user?.role === 'admin_plateforme' ? activeTenantId : null),
        { method: 'POST' },
      );
      setCatalogOpen(false);
      await loadData();
      notify(`Agent « ${name} » calibré et ajouté.`);
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Échec du déploiement.');
    } finally {
      setDeployingKey(null);
    }
  };

  const handleDeployTemplate = async (key: string, name: string) => {
    setDeployingKey(key);
    try {
      await apiFetch(
        withTenantParam(`/api/catalog/enterprise-templates/${key}/deploy`, user?.role === 'admin_plateforme' ? activeTenantId : null),
        { method: 'POST' },
      );
      setCatalogOpen(false);
      await loadData();
      notify(`Chaîne « ${name} » calibrée et activée.`);
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Échec du déploiement.');
    } finally {
      setDeployingKey(null);
    }
  };
  const [metricModal, setMetricModal] = useState<MetricModalKind>('none');
  const [liveHistory, setLiveHistory] = useState<LiveMetricSample[]>([]);

  const [chatInput, setChatInput] = useState('');
  const [customReplies, setCustomReplies] = useState<Record<string, string>>({});
  const [answeredChoices, setAnsweredChoices] = useState<Record<string, string>>({});
  const [sending, setSending] = useState(false);
  const [busyModel, setBusyModel] = useState<string | null>(null);
  const [purging, setPurging] = useState(false);
  const [selectedOrchCandidate, setSelectedOrchCandidate] = useState<string>('');
  const [selectedOrchMode, setSelectedOrchMode] = useState<'auto' | 'manual'>('auto');
  const [activatingOrch, setActivatingOrch] = useState(false);
  const [tick, setTick] = useState(0);
  const [toast, setToast] = useState<string | null>(null);

  const chatEndRef = useRef<HTMLDivElement>(null);

  const notify = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast(null), 3500);
  };

  const pushSample = useCallback((cl: ClusterStatus) => {
    const sample: LiveMetricSample = {
      time: new Date().toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit', second: '2-digit' }),
      tps: cl.global_tps || 0,
      load_pct: cl.gpu_util_pct || 0,
      temp_c: cl.gpu_temp_c || 0,
      power_w: cl.power_w || 0,
      mem_gb: cl.vram_used_gb || 0,
      mem_pct: cl.vram_pct || 0,
    };
    setLiveHistory((prev) => [...prev.slice(-29), sample]);
  }, []);

  const loadData = useCallback(async () => {
    const [cl, chList, dash] = await Promise.all([
      apiFetch<ClusterStatus>('/api/cluster/status'),
      apiFetch<AgentChain[]>(withTenantParam('/api/chains', effTenant)),
      apiFetch<DashboardData>(withTenantParam('/api/tenants/current/dashboard', effTenant)),
    ]);
    setCluster(cl);
    pushSample(cl);
    setChains(chList);
    setDashMetrics(dash);
    setActiveChainId((prev) => {
      if (prev && chList.some((c) => c.id === prev)) return prev;
      const op = chList.find((c) => c.status === 'operational');
      return op?.id || chList[0]?.id || '';
    });
  }, [effTenant, pushSample]);

  const loadChefHistory = useCallback(async (cid: string) => {
    if (!cid) return;
    try {
      const h = await apiFetch<ChefProposal[]>(`/api/chains/${cid}/chef/history`);
      setChefHistory(h);
    } catch {
      setChefHistory([]);
    }
  }, []);

  useEffect(() => {
    loadData();
    const poll = setInterval(() => {
      Promise.all([
        apiFetch<ClusterStatus>('/api/cluster/status').catch(() => null),
        apiFetch<DashboardData>(withTenantParam('/api/tenants/current/dashboard', effTenant)).catch(() => null),
        apiFetch<AgentChain[]>(withTenantParam('/api/chains', effTenant)).catch(() => null),
      ])
        .then(([cl, dash, chList]) => {
          if (cl) {
            setCluster(cl);
            pushSample(cl);
          }
          if (dash) setDashMetrics(dash);
          if (chList) setChains(chList);
        })
        .catch(() => {});
    }, 6000);
    return () => clearInterval(poll);
  }, [loadData, pushSample, effTenant]);

  useEffect(() => {
    if (activeChainId) loadChefHistory(activeChainId);
  }, [activeChainId, loadChefHistory]);

  // Animation douce des collaborateurs dans l'open-space
  useEffect(() => {
    const timer = setInterval(() => {
      if (!document.documentElement.classList.contains('nexus-reduced-motion')) {
        setTick((t) => t + 1);
      }
    }, 2400);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [chefHistory.length, sending]);

  const activeModels = useMemo(
    () => (cluster?.models || []).filter((m) => m.active),
    [cluster],
  );
  // Salle de repos = uniquement les modèles assignés à une chaîne (fiche de poste)
  const restingAssignedModels = useMemo(
    () => (cluster?.models || []).filter((m) => !m.active && m.assigned),
    [cluster],
  );
  const inactiveModels = useMemo(
    () => (cluster?.models || []).filter((m) => !m.active),
    [cluster],
  );
  const onboarding = cluster?.onboarding;
  const needsOrchestrator = onboarding?.state === 'needs_orchestrator';
  const needsChains = onboarding?.state === 'needs_chains';

  useEffect(() => {
    if (onboarding?.recommended_orchestrator?.id && !selectedOrchCandidate) {
      setSelectedOrchCandidate(onboarding.recommended_orchestrator.id);
    }
  }, [onboarding?.recommended_orchestrator?.id, selectedOrchCandidate]);

  const handleActivateOrchestrator = async (modelId: string, mode: 'auto' | 'manual' = selectedOrchMode) => {
    if (!modelId || activatingOrch) return;
    setActivatingOrch(true);
    try {
      const res = await apiFetch<{ message?: string }>('/api/cluster/onboarding/orchestrator', {
        method: 'POST',
        body: JSON.stringify({ model: modelId, mode }),
      });
      await loadData();
      notify(res.message || `Orchestrateur ${modelId} activé.`);
    } catch (err) {
      notify(err instanceof Error ? err.message : "Impossible d'activer l'Orchestrateur.");
    } finally {
      setActivatingOrch(false);
    }
  };

  const chefModel: ClusterModel | undefined = useMemo(
    () => (cluster?.models || []).find((m) => m.is_chef),
    [cluster],
  );
  const selectedModel: ClusterModel | undefined = useMemo(
    () => (cluster?.models || []).find((m) => m.id === selectedModelId),
    [cluster, selectedModelId],
  );

  const findClusterModel = useCallback(
    (modelName?: string): ClusterModel | undefined => {
      const target = (modelName || '').trim();
      if (!target || !cluster?.models) return undefined;
      return cluster.models.find(
        (m) =>
          m.name === target ||
          (!target.includes(':') && m.name === `${target}:latest`) ||
          (target.endsWith(':latest') && m.name === target.slice(0, -7)),
      );
    },
    [cluster],
  );

  const findActivePull = useCallback(
    (modelName?: string) => {
      const target = (modelName || '').trim();
      if (!target || !cluster?.model_pulls) return undefined;
      return cluster.model_pulls.find(
        (p) =>
          (p.status === 'starting' || p.status === 'downloading') &&
          (p.model === target ||
            (!target.includes(':') && p.model === `${target}:latest`) ||
            (target.endsWith(':latest') && p.model === target.slice(0, -7))),
      );
    },
    [cluster],
  );

  const isNodeModelMissing = useCallback(
    (node: ChainNodeDTO): boolean => {
      const mdl = (node.data?.model || '').trim();
      if (!mdl || !cluster) return false;
      if (!['agent', 'rag', 'tool'].includes(node.data?.node_type)) return false;
      return !findClusterModel(mdl);
    },
    [cluster, findClusterModel],
  );

  const handlePullModel = async (modelName: string) => {
    const mdl = modelName.trim();
    if (!mdl) return;
    setBusyModel(mdl);
    try {
      await apiFetch('/api/cluster/models/pull', {
        method: 'POST',
        body: JSON.stringify({ model: mdl }),
      });
      await loadData();
      notify(`Modèle ${mdl} installé dans Ollama.`);
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Échec de l’installation.');
    } finally {
      setBusyModel(null);
    }
  };

  const handleLoadModel = async (modelName: string) => {
    setBusyModel(modelName);
    try {
      await apiFetch('/api/cluster/models/load', {
        method: 'POST',
        body: JSON.stringify({ model: modelName }),
      });
      await loadData();
      setSelectedModelId(modelName);
      setInactiveOpen(false);
      notify(`Modèle ${modelName} chargé en VRAM GPU.`);
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Échec du chargement VRAM.');
    } finally {
      setBusyModel(null);
    }
  };

  const handleUnloadModel = async (modelName: string) => {
    setBusyModel(modelName);
    try {
      await apiFetch('/api/cluster/models/unload', {
        method: 'POST',
        body: JSON.stringify({ model: modelName }),
      });
      await loadData();
      notify(`Modèle ${modelName} mis en veille (VRAM libérée).`);
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Échec du déchargement VRAM.');
    } finally {
      setBusyModel(null);
    }
  };

  const handleUnloadIdle = async () => {
    setPurging(true);
    try {
      const res = await apiFetch<{ message: string; count: number }>('/api/cluster/models/unload-idle', {
        method: 'POST',
      });
      await loadData();
      notify(res.message);
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Échec du nettoyage.');
    } finally {
      setPurging(false);
    }
  };

  const sendChefMessage = async (rawText: string) => {
    const text = rawText.trim();
    const targetId = activeChainId || 'workspace';
    if (!text || sending) return;
    setChatInput('');
    setSending(true);
    try {
      const prop = await apiFetch<ChefProposal>(`/api/chains/${targetId}/chef/propose`, {
        method: 'POST',
        body: JSON.stringify({ message: text, use_llm: true }),
      });
      setChefHistory((prev) => [...prev, prop]);
      if (targetId === 'workspace' && prop.status === 'applied') {
        await loadData();
      }
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Erreur lors de la communication avec le Chef.');
    } finally {
      setSending(false);
    }
  };

  const handleSubmitChat = async (e: React.FormEvent) => {
    e.preventDefault();
    await sendChefMessage(chatInput);
  };

  const handleChefApply = async (proposalId: string) => {
    const targetId = activeChainId || 'workspace';
    try {
      const upd = await apiFetch<ChefProposal>(`/api/chains/${targetId}/chef/${proposalId}/apply`, {
        method: 'POST',
      });
      setChefHistory((prev) => prev.map((p) => (p.id === proposalId ? upd : p)));
      await loadData();
      notify('Proposition du Chef appliquée et versionnée.');
    } catch (err) {
      notify(err instanceof Error ? err.message : "Impossible d'appliquer la proposition.");
    }
  };

  const handleChefReject = async (proposalId: string) => {
    const targetId = activeChainId || 'workspace';
    try {
      const upd = await apiFetch<ChefProposal>(`/api/chains/${targetId}/chef/${proposalId}/reject`, {
        method: 'POST',
      });
      setChefHistory((prev) => prev.map((p) => (p.id === proposalId ? upd : p)));
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Impossible de refuser la proposition.');
    }
  };

  const activeAgents = useMemo<ActiveAgentAvatar[]>(() => {
    const palette: Array<{ shirt: string; hair: string; accent: string }> = [
      { shirt: '#2563EB', hair: '#1E293B', accent: '#6BD8CB' },
      { shirt: '#7C3AED', hair: '#3B2F2F', accent: '#C4B5FD' },
      { shirt: '#059669', hair: '#111827', accent: '#6EE7B7' },
      { shirt: '#D97706', hair: '#451A03', accent: '#FCD34D' },
      { shirt: '#DB2777', hair: '#1F2937', accent: '#F9A8D4' },
    ];
    const out: ActiveAgentAvatar[] = [];
    let idx = 0;
    for (const ch of chains) {
      // Seul le 1er agent de chaque chaîne active est chargé dans l'Atelier au repos
      const firstAgent = (ch.nodes || []).find(
        (n) => n.data?.node_type === 'agent' || n.data?.node_type === 'tool',
      );
      if (firstAgent?.data) {
        const d = firstAgent.data;
        const p = palette[idx % palette.length];
        idx++;
        out.push({
          id: `${ch.id}-${firstAgent.id}`,
          label: d.label || 'Agent',
          model: d.model || '',
          chainName: ch.name,
          avatar: {
            skin: '#F2C9A0',
            hair: p.hair,
            suit: p.shirt,
            accent: p.accent,
            accessory: d.node_type === 'tool' ? 'glasses' : 'headset',
          },
        });
      }
    }
    return out;
  }, [chains]);

  const inspectedChain = useMemo(
    () => chains.find((c) => c.id === inspectedChainId) || null,
    [chains, inspectedChainId],
  );

  const handleDeactivateChain = async (chainId: string, chainName: string) => {
    setDeactivatingChain(true);
    try {
      await apiFetch(`/api/chains/${chainId}`, { method: 'DELETE' });
      setInspectedChainId(null);
      await loadData();
      notify(`Chaîne « ${chainName} » désactivée.`);
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Échec de la désactivation.');
    } finally {
      setDeactivatingChain(false);
    }
  };

  const vramPct = cluster?.vram_pct ?? 0;

  return (
    <div className="relative flex flex-col bg-surface text-on-surface lg:h-[calc(100vh-3.5rem)] lg:overflow-hidden">
      {toast && (
        <div className="fixed right-5 top-16 z-50 flex max-w-md items-center gap-2 rounded-lg border border-outline-variant bg-surface-container-low/95 px-3.5 py-2 text-[11px] font-medium text-on-surface shadow-xl backdrop-blur-md">
          <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-primary" />
          <span className="truncate">{toast}</span>
        </div>
      )}

      {/* Grille principale 3 colonnes Nexus (sans défilement global) */}
      <div className="grid flex-1 grid-cols-1 gap-4 p-4 lg:min-h-0 lg:grid-cols-[320px_1fr_310px] lg:overflow-hidden">
        {/* COLONNE GAUCHE : Chat avec l'Orchestrateur */}
        <aside
          aria-label="Discussion avec l'Orchestrateur"
          className="flex min-h-[420px] flex-col justify-between rounded-lg border border-outline-variant bg-surface-container-lowest lg:min-h-0 lg:overflow-hidden"
        >
          <div className="border-b border-outline-variant p-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="flex h-9 w-9 items-center justify-center overflow-hidden rounded-full border border-outline-variant bg-primary-fixed">
                  {chefModel ? (
                    <PixelAgentSprite avatar={chefModel.avatar} size={30} active />
                  ) : (
                    <span className="text-xs text-on-primary-fixed">IA</span>
                  )}
                </div>
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    <h2 className="font-headline text-headline-sm text-on-surface">Orchestrateur</h2>
                    {onboarding?.elastic_active && (
                      <span
                        title={onboarding.scale_reason || 'Boss Élastique : adapte automatiquement sa taille selon les autres modèles'}
                        className="rounded border border-primary/30 bg-primary/10 px-1.5 py-0.5 font-mono text-[9px] font-semibold text-primary"
                      >
                        Élastique
                      </span>
                    )}
                  </div>
                  {onboarding?.configured_orchestrator ? (
                    <div className="truncate font-mono text-[10px] text-success">
                      ● {onboarding.configured_orchestrator}
                    </div>
                  ) : needsOrchestrator ? (
                    <div className="truncate font-mono text-[10px] text-on-surface-variant">
                      En attente d&apos;activation
                    </div>
                  ) : null}
                </div>
              </div>
            </div>
          </div>

          {/* Fil de messages — Parcours guidé 1) Choix Orchestrateur -> 2) Proposition chaînes/agents */}
          <div className="flex flex-1 flex-col gap-3 overflow-y-auto p-3.5">
            {needsOrchestrator && onboarding ? (
              <div className="space-y-3 rounded-lg border border-primary/40 bg-surface-container-low p-3 text-xs">
                <div className="space-y-1">
                  <div className="inline-flex items-center gap-1.5 rounded-full border border-success/30 bg-success/10 px-2 py-0.5 font-mono text-[10px] font-semibold text-success">
                    ✓ Analyse perf / mémoire terminée
                  </div>
                  <p className="text-[11px] leading-relaxed text-on-surface-variant">
                    Recommandation basée uniquement sur la <strong className="text-on-surface">performance et la mémoire disponible</strong> (en gardant ≥ 70 % de place pour vos autres modèles) :
                  </p>
                </div>

                {/* Mode Boss Élastique vs Fixe */}
                <div className="inline-flex w-full rounded-md border border-outline-variant bg-surface-container-lowest p-0.5 text-[10px]">
                  <button
                    type="button"
                    onClick={() => setSelectedOrchMode('auto')}
                    className={`flex-1 rounded px-2 py-1 font-semibold transition ${
                      selectedOrchMode === 'auto'
                        ? 'bg-primary text-on-primary'
                        : 'text-on-surface-variant hover:text-on-surface'
                    }`}
                  >
                    Auto · Boss Élastique
                  </button>
                  <button
                    type="button"
                    onClick={() => setSelectedOrchMode('manual')}
                    className={`flex-1 rounded px-2 py-1 font-semibold transition ${
                      selectedOrchMode === 'manual'
                        ? 'bg-primary text-on-primary'
                        : 'text-on-surface-variant hover:text-on-surface'
                    }`}
                  >
                    Manuel · Fixe
                  </button>
                </div>

                <div className="space-y-1.5">
                  {onboarding.orchestrator_candidates.map((cand) => {
                    const isSelected = (selectedOrchCandidate || onboarding.recommended_orchestrator.id) === cand.id;
                    const disabled = !cand.fits_memory || !cand.fits_storage;
                    return (
                      <button
                        key={cand.id}
                        type="button"
                        disabled={disabled || activatingOrch}
                        onClick={() => setSelectedOrchCandidate(cand.id)}
                        className={`w-full rounded-md border p-2.5 text-left transition ${
                          isSelected
                            ? 'border-primary bg-primary/15'
                            : 'border-outline-variant bg-surface-container-lowest hover:border-primary/60'
                        } disabled:cursor-not-allowed disabled:opacity-45`}
                      >
                        <div className="flex items-center justify-between gap-1.5">
                          <span className="truncate font-mono text-[11px] font-semibold text-on-surface">
                            {cand.id}
                          </span>
                          <div className="flex items-center gap-1">
                            {cand.recommended && (
                              <span className="rounded bg-primary px-1.5 py-0.5 text-[9px] font-bold text-on-primary">
                                Recommandé
                              </span>
                            )}
                            <span className="rounded border border-outline-variant bg-surface-container px-1.5 py-0.5 font-mono text-[9px] text-on-surface-variant">
                              Palier {cand.tier} · {fmtFr(cand.required_gb)} Go
                            </span>
                          </div>
                        </div>
                        <div className="mt-1 text-[10px] font-medium text-success">
                          Laisse {fmtFr(cand.remaining_for_workers_gb)} Go {cand.ref_kind} aux agents ({cand.max_worker_label})
                        </div>
                        <p className="mt-0.5 text-[10px] leading-snug text-on-surface-variant">
                          {cand.summary}
                        </p>
                        {!cand.fits_memory && (
                          <div className="mt-1">
                            <span className="rounded bg-error/15 px-1.5 py-0.5 font-mono text-[9px] text-error">
                              Mémoire insuffisante
                            </span>
                          </div>
                        )}
                      </button>
                    );
                  })}
                </div>

                <button
                  type="button"
                  disabled={activatingOrch || !(selectedOrchCandidate || onboarding.recommended_orchestrator?.id)}
                  onClick={() =>
                    handleActivateOrchestrator(
                      selectedOrchCandidate || onboarding.recommended_orchestrator.id,
                      selectedOrchMode,
                    )
                  }
                  className="inline-flex w-full items-center justify-center gap-1.5 rounded-md bg-primary px-3 py-2 text-xs font-semibold text-on-primary transition hover:opacity-90 disabled:opacity-50"
                >
                  <Check className="h-3.5 w-3.5" />
                  {activatingOrch
                    ? 'Installation & activation en cours…'
                    : `Activer ${selectedOrchCandidate || onboarding.recommended_orchestrator.id}`}
                </button>
              </div>
            ) : chefHistory.length === 0 ? (
              <div className="space-y-2.5 rounded-md bg-surface-container-low p-3 text-xs leading-relaxed text-on-surface-variant">
                {needsChains && onboarding ? (
                  <>
                    <p>
                      <strong className="text-on-surface">
                        Orchestrateur prêt ({onboarding.configured_orchestrator}) !
                      </strong>{' '}
                      Aucune chaîne n&apos;est encore créée. Dites-moi ce que vous voulez faire et je vous proposerai les agents et la chaîne adaptés :
                    </p>
                    <div className="flex flex-col gap-1.5">
                      {onboarding.starter_intents.map((intent) => (
                        <button
                          key={intent.label}
                          type="button"
                          onClick={() => sendChefMessage(intent.prompt)}
                          className="rounded border border-outline-variant bg-surface-container px-2.5 py-1.5 text-left text-[11px] text-primary transition hover:border-primary"
                        >
                          <div className="font-medium">{intent.label}</div>
                          <div className="text-[10px] text-on-surface-variant">{intent.pole}</div>
                        </button>
                      ))}
                    </div>
                  </>
                ) : (
                  <>
                    <p>
                      Demandez à l’Orchestrateur d’organiser vos{' '}
                      <strong className="text-on-surface">chaînes d’agents</strong> et vos{' '}
                      <strong className="text-on-surface">modèles</strong>.
                    </p>
                    <div className="flex flex-col gap-1.5">
                      {CHEF_SUGGESTIONS.map((s) => (
                        <button
                          key={s}
                          type="button"
                          onClick={() => sendChefMessage(s)}
                          className="rounded border border-outline-variant bg-surface-container px-2.5 py-1.5 text-left text-[11px] text-primary transition hover:border-primary"
                        >
                          « {s} »
                        </button>
                      ))}
                    </div>
                  </>
                )}
              </div>
            ) : null}
            {chefHistory.map((item) => (
              <div key={item.id} className="space-y-2">
                <div className="flex flex-col items-end gap-1">
                  <span className="font-label text-[10px] text-on-surface-variant">
                    Vous • {formatTimeFr(item.created_at)}
                  </span>
                  <div className="max-w-[92%] rounded-md bg-primary p-2.5 text-xs text-on-primary">
                    {item.user_request}
                  </div>
                </div>
                <div className="space-y-2 rounded-md border border-outline-variant bg-surface-container-low p-2.5 text-xs text-on-surface">
                  {(() => {
                    const choices =
                      item.diff_summary?.length > 0
                        ? []
                        : extractInteractiveChoices(item.assistant_reply, item.mode_used);
                    const isCatalogMenu =
                      String(item.mode_used) === 'catalog' ||
                      item.assistant_reply.includes("Voici les chaînes d'entreprise prêtes à créer");
                    const displayText =
                      isCatalogMenu && choices.length > 0
                        ? 'Quelle chaîne d’agents souhaites-tu créer ?'
                        : item.assistant_reply;
                    const customVal = customReplies[item.id] || '';
                    const chosenAnswer = answeredChoices[item.id];
                    return (
                      <>
                        <div className="space-y-0.5 leading-relaxed">
                          {renderMarkdownBlock(displayText)}
                        </div>
                        {chosenAnswer ? (
                          <div className="mt-1.5 inline-flex items-center gap-1.5 rounded-md border border-success/30 bg-success/10 px-2 py-0.5 text-[10px] font-medium text-success">
                            <Check className="h-3 w-3 shrink-0" />
                            <span>{chosenAnswer}</span>
                          </div>
                        ) : choices.length > 0 && (
                          <div className="mt-2 space-y-1.5 rounded-lg border border-primary/30 bg-surface-container/70 p-2">
                            <div className="flex flex-wrap gap-1">
                              {choices.map((c, ci) => (
                                <button
                                  key={ci}
                                  type="button"
                                  disabled={sending}
                                  onClick={() => {
                                    setAnsweredChoices((prev) => ({ ...prev, [item.id]: c.label }));
                                    sendChefMessage(c.prompt);
                                  }}
                                  className="inline-flex items-center gap-1.5 rounded-md border border-outline-variant bg-surface-container-lowest px-2 py-1 text-left text-[10px] font-medium text-on-surface transition hover:border-primary hover:bg-primary/15 hover:text-primary disabled:opacity-40"
                                >
                                  <span className="font-mono text-[9px] text-primary">{ci + 1}</span>
                                  <span>{c.label}</span>
                                </button>
                              ))}
                            </div>
                            <form
                              onSubmit={(e) => {
                                e.preventDefault();
                                const v = customVal.trim();
                                if (!v || sending) return;
                                setAnsweredChoices((prev) => ({ ...prev, [item.id]: v }));
                                setCustomReplies((prev) => ({ ...prev, [item.id]: '' }));
                                sendChefMessage(v);
                              }}
                              className="flex items-center gap-1.5 pt-0.5"
                            >
                              <input
                                type="text"
                                value={customVal}
                                onChange={(e) =>
                                  setCustomReplies((prev) => ({ ...prev, [item.id]: e.target.value }))
                                }
                                placeholder="Autre réponse personnalisée..."
                                className="flex-1 rounded border border-outline-variant bg-surface-container-lowest px-2 py-1 text-[10px] text-on-surface placeholder:text-on-surface-variant/70 outline-none focus:border-primary"
                              />
                              <button
                                type="submit"
                                disabled={sending || !customVal.trim()}
                                className="inline-flex h-6 items-center justify-center rounded bg-primary px-2 text-[10px] font-semibold text-on-primary transition hover:opacity-90 disabled:opacity-40"
                              >
                                Envoyer
                              </button>
                            </form>
                          </div>
                        )}
                      </>
                    );
                  })()}
                  {item.diff_summary?.length > 0 && (
                    <div className="space-y-1.5 rounded border border-outline-variant bg-surface-container p-2 text-[11px]">
                      {item.diff_summary.map((d, i) => (
                        <div key={i} className="space-y-1">
                          <div className="font-semibold text-primary">{d.field}</div>
                          <div className="rounded bg-error-container/50 px-2 py-0.5 text-on-error-container">
                            Avant : {d.before}
                          </div>
                          <div className="rounded bg-success-container/60 px-2 py-0.5 text-on-success-container">
                            Après : {d.after}
                          </div>
                        </div>
                      ))}
                      {item.status === 'pending' && (
                        <div className="flex gap-1.5 pt-1">
                          <button
                            onClick={() => handleChefApply(item.id)}
                            className="inline-flex flex-1 items-center justify-center gap-1 rounded bg-success-container px-2 py-1 text-[11px] font-semibold text-on-success-container hover:brightness-110"
                          >
                            <Check className="h-3 w-3" /> Valider
                          </button>
                          <button
                            onClick={() => handleChefReject(item.id)}
                            className="inline-flex items-center justify-center gap-1 rounded border border-outline-variant bg-surface-container-lowest px-2 py-1 text-[11px] text-on-surface-variant"
                          >
                            <XCircle className="h-3 w-3" /> Refuser
                          </button>
                        </div>
                      )}
                      {item.status === 'applied' && (
                        <div className="text-[10px] font-semibold text-success">✓ Appliqué & versionné</div>
                      )}
                      {item.status === 'rejected' && (
                        <div className="text-[10px] font-medium text-on-surface-variant">Proposition refusée</div>
                      )}
                    </div>
                  )}
                </div>
              </div>
            ))}

            {sending && (
              <div className="rounded-md bg-surface-container-low p-2.5 text-xs text-secondary">
                L’Orchestrateur analyse la chaîne…
              </div>
            )}
            <div ref={chatEndRef} />
          </div>

          {/* Zone de saisie */}
          <form
            onSubmit={handleSubmitChat}
            className="flex items-end gap-2 rounded-b-lg border-t border-outline-variant bg-surface-container-low p-3"
          >
            <input
              value={chatInput}
              disabled={needsOrchestrator || activatingOrch}
              onChange={(e) => setChatInput(e.target.value)}
              placeholder={
                needsOrchestrator
                  ? "Validez d'abord l'IA de l'Orchestrateur ci-dessus…"
                  : needsChains
                    ? 'Que souhaitez-vous faire ? (code, support, mails…)'
                    : 'Organiser la chaîne ou les modèles…'
              }
              className="flex-1 rounded-md border border-outline-variant bg-surface-container-lowest px-3 py-2 text-xs text-on-surface placeholder:text-on-surface-variant focus:border-primary focus:outline-none disabled:cursor-not-allowed disabled:opacity-50"
            />
            <button
              type="submit"
              disabled={needsOrchestrator || activatingOrch || sending || !chatInput.trim()}
              aria-label="Envoyer"
              className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-primary text-on-primary transition hover:bg-primary-container hover:text-white disabled:opacity-40"
            >
              <Send className="h-4 w-4" />
            </button>
          </form>
        </aside>

        {/* COLONNE CENTRALE : Open-space + Chaîne active */}
        <div className="flex min-h-0 flex-col gap-4 lg:overflow-hidden">
          {/* Cluster : Quartier Général Pixel-Art */}
          <section className="flex shrink-0 flex-col gap-2.5 rounded-lg border border-outline-variant bg-surface-container-lowest p-4">
            <div className="flex items-center justify-between gap-3">
              <h2 className="font-display text-lg font-bold tracking-tight text-on-surface">
                Cluster
              </h2>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={purging || activeModels.length <= 1}
                  onClick={handleUnloadIdle}
                  title="Renvoyer tous les modèles ouvriers en salle de repos (garde uniquement l’Orchestrateur)"
                  className="inline-flex h-8 items-center gap-1.5 rounded-md border border-outline-variant bg-surface-container-low px-2.5 text-[11px] font-semibold text-on-surface-variant transition hover:border-primary hover:bg-surface-container hover:text-on-surface disabled:cursor-not-allowed disabled:opacity-40"
                >
                  <Eraser className="h-3.5 w-3.5" />
                  <span>{purging ? 'Nettoyage…' : 'Vider inactifs'}</span>
                </button>
                <button
                  type="button"
                  onClick={() => setInactiveOpen(true)}
                  title="Tous les modèles au repos"
                  className="relative inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-md border border-outline-variant bg-surface-container-low text-on-surface hover:bg-surface-container"
                >
                  <Package className="h-4 w-4" />
                  <span className="absolute -right-2 -top-2 inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-primary px-1 font-mono text-[11px] font-semibold text-on-primary">
                    {inactiveModels.length}
                  </span>
                </button>
              </div>
            </div>

            <PixelClusterHQ
              activeModels={activeModels}
              activeAgents={activeAgents}
              inactiveModels={restingAssignedModels}
              selectedModelId={selectedModelId}
              busyModel={busyModel}
              vramFreeGb={cluster?.vram_free_gb ?? 0}
              storagePct={cluster?.storage_pct ?? 0}
              modelsDiskGb={cluster?.models_disk_gb ?? 0}
              archiveFilesCount={cluster?.archive_files_count ?? 0}
              tick={tick}
              onSelectModel={(id) => {
                setSelectedChainNode(null);
                setSelectedModelId(id);
              }}
              onLoadModel={handleLoadModel}
              onUnloadModel={handleUnloadModel}
              onOpenAllInactive={() => setInactiveOpen(true)}
              onOpenArchives={() => setArchivesOpen(true)}
            />
          </section>

          {/* Chaînes d'agents : div déroulant interne (grands avatars, sans sous-titres, sans liste déroulante) */}
          <section className="flex min-h-0 flex-1 flex-col gap-3 rounded-lg border border-outline-variant bg-surface-container-lowest p-4">
            <div className="flex shrink-0 items-center justify-between gap-2">
              <h2 className="font-headline text-headline-md text-on-surface">Chaînes d’agents</h2>
              <div className="flex items-center gap-2">
                <span className="font-mono text-xs text-secondary">{chains.length} pipeline(s)</span>
                <button
                  type="button"
                  onClick={openCatalogModal}
                  className="inline-flex h-7 items-center gap-1 rounded-md border border-primary/40 bg-primary/10 px-2.5 text-[11px] font-semibold text-primary transition hover:bg-primary hover:text-on-primary"
                >
                  + Ajouter
                </button>
              </div>
            </div>

            <div className="min-h-0 flex-1 space-y-2.5 overflow-y-auto pr-1">
              {chains.length === 0 && (
                <div className="flex h-full min-h-[140px] flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-outline-variant bg-surface-container-low/60 p-6 text-center">
                  <div className="text-xs font-semibold text-on-surface">
                    {needsOrchestrator
                      ? "Aucune IA ni chaîne d'agents configurée"
                      : "Aucune chaîne d'agents créée pour le moment"}
                  </div>
                  <p className="max-w-md text-[11px] leading-relaxed text-on-surface-variant">
                    {needsOrchestrator
                      ? "L'analyse de votre machine est terminée. Validez l'IA Orchestrateur recommandée dans le panneau de gauche pour démarrer."
                      : `Votre Orchestrateur (${onboarding?.configured_orchestrator || 'actif'}) est prêt : décrivez ce que vous voulez faire à gauche ou ouvrez le catalogue (+ Ajouter).`}
                  </p>
                </div>
              )}
              {chains.map((chain) => {
                const isDown = chain.status === 'down';
                const isSelectedChain = chain.id === activeChainId;
                const missingInChain = Array.from(
                  new Set(
                    chain.nodes
                      .filter((n) => isNodeModelMissing(n))
                      .map((n) => (n.data.model || '').trim())
                      .filter(Boolean),
                  ),
                );
                const pullingInChain = missingInChain
                  .map((m) => findActivePull(m))
                  .filter((p): p is NonNullable<typeof p> => Boolean(p));
                const notInstalledCount = missingInChain.filter((m) => !findActivePull(m)).length;
                return (
                  <div
                    key={chain.id}
                    onClick={() => {
                      setActiveChainId(chain.id);
                      setSelectedModelId(null);
                      setSelectedChainNode(null);
                      setInspectedChainId(chain.id);
                    }}
                    className={`cursor-pointer rounded-md border p-3 transition ${
                      isDown
                        ? 'border-error/60 bg-error-container/15'
                        : notInstalledCount > 0
                          ? 'border-amber-500/60 bg-amber-500/5 hover:border-amber-400'
                          : isSelectedChain
                            ? 'border-primary/70 bg-surface-container-low'
                            : 'border-outline-variant bg-surface-container-low hover:border-outline'
                    }`}
                  >
                    <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-label text-xs font-semibold text-on-surface">
                          {chain.name}
                        </span>
                        <span
                          className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                            isDown
                              ? 'bg-error-container text-on-error-container'
                              : chain.status === 'degraded'
                                ? 'bg-tertiary-container text-on-tertiary-container'
                                : notInstalledCount > 0
                                  ? 'bg-amber-500/20 text-amber-400'
                                  : 'bg-success-container text-on-success-container'
                          }`}
                        >
                          {isDown
                            ? 'EN PANNE'
                            : chain.status === 'degraded'
                              ? 'LENT'
                              : notInstalledCount > 0
                                ? 'MODÈLE MANQUANT'
                                : 'OPÉRATIONNEL'}
                        </span>
                        {pullingInChain.length > 0 && (
                          <span className="inline-flex items-center gap-1 rounded-full border border-primary/40 bg-primary/15 px-2 py-0.5 font-mono text-[10px] font-semibold text-primary">
                            <Download className="h-3 w-3 animate-bounce" />
                            Téléchargement ({Math.round(pullingInChain[0].percent)} %)
                          </span>
                        )}
                        {notInstalledCount > 0 && (
                          <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/50 bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold text-amber-400">
                            <AlertTriangle className="h-3 w-3" />
                            {notInstalledCount} non installé{notInstalledCount > 1 ? 's' : ''}
                          </span>
                        )}
                      </div>
                      <span className="font-mono text-[11px] tabular-nums text-on-surface-variant">
                        v{chain.version} • {chain.avg_latency_ms} ms
                      </span>
                    </div>

                    <div className="flex flex-wrap items-center gap-2.5">
                      {chain.nodes.map((node, idx) => {
                        const nDown = node.data.status === 'down';
                        const matching = findClusterModel(node.data.model);
                        const activePull = !matching ? findActivePull(node.data.model) : undefined;
                        const isModelMissing = isNodeModelMissing(node);
                        const isModelLoaded = matching ? matching.active : false;
                        const isModelResting = matching ? !matching.active : false;
                        const agentMatch = activeAgents.find((a) => a.id === `${chain.id}-${node.id}`);
                        const avatarSpec = agentMatch?.avatar || fallbackNodeAvatar(node.data.node_type);
                        return (
                          <React.Fragment key={node.id}>
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                setActiveChainId(chain.id);
                                if (matching) {
                                  setSelectedChainNode(null);
                                  setSelectedModelId(matching.id);
                                } else {
                                  setSelectedModelId(null);
                                  setSelectedChainNode(node);
                                }
                              }}
                              title={
                                isModelMissing
                                  ? `Modèle ${node.data.model} non installé — cliquer pour installer`
                                  : `Voir les statistiques de ${node.data.label}`
                              }
                              className={`flex items-center gap-2.5 rounded-lg border px-3 py-2 text-left transition ${
                                selectedChainNode?.id === node.id || (matching && selectedModelId === matching.id)
                                  ? 'border-primary ring-2 ring-primary/30 bg-primary-fixed/50'
                                  : nDown
                                    ? 'border-error bg-error-container/30 text-on-error-container'
                                    : activePull
                                      ? 'border-dashed border-primary bg-primary/10'
                                      : isModelMissing
                                        ? 'border-dashed border-amber-500/80 bg-amber-500/10 hover:border-amber-400'
                                        : isModelLoaded
                                          ? 'border-success/80 bg-primary-fixed/40 hover:bg-primary-fixed'
                                          : isModelResting
                                            ? 'border-dashed border-outline-variant bg-surface-container-lowest/70 opacity-75 hover:opacity-100 hover:border-primary'
                                            : 'border-outline-variant bg-surface-container-lowest hover:border-secondary'
                              }`}
                            >
                              <div className="relative flex h-11 w-11 shrink-0 items-center justify-center">
                                <PixelAgentSprite avatar={avatarSpec} size={38} active={isModelLoaded} />
                                {nDown ? (
                                  <AlertTriangle className="absolute -right-1 -top-1 h-3.5 w-3.5 text-error" />
                                ) : activePull ? (
                                  <Download className="absolute -right-1 -top-1 h-3.5 w-3.5 animate-bounce text-primary" />
                                ) : isModelMissing ? (
                                  <AlertTriangle className="absolute -right-1 -top-1 h-3.5 w-3.5 text-amber-400" />
                                ) : isModelLoaded ? (
                                  <span className="absolute -right-0.5 -top-0.5 h-3 w-3 rounded-full border-2 border-surface-container-lowest bg-success" />
                                ) : isModelResting ? (
                                  <span className="absolute -right-0.5 -top-0.5 h-3 w-3 rounded-full border-2 border-surface-container-lowest bg-outline" />
                                ) : null}
                              </div>
                              <div className="min-w-0">
                                <div className="font-headline text-xs font-semibold text-on-surface">
                                  {node.data.label}
                                </div>
                                {activePull ? (
                                  <div className="mt-0.5 flex items-center gap-1 font-mono text-[10px] font-semibold text-primary">
                                    <span className="truncate max-w-[120px]">{node.data.model}</span>
                                    <span>• {Math.round(activePull.percent)}%</span>
                                  </div>
                                ) : isModelMissing ? (
                                  <div className="mt-0.5 flex items-center gap-1.5">
                                    <span className="truncate max-w-[110px] font-mono text-[10px] text-on-surface-variant">
                                      {node.data.model}
                                    </span>
                                    <span className="shrink-0 rounded bg-amber-500/20 px-1.5 py-0.5 text-[9px] font-bold text-amber-400">
                                      Non installé
                                    </span>
                                  </div>
                                ) : null}
                              </div>
                            </button>
                            {idx < chain.nodes.length - 1 && (
                              <ArrowRight
                                className={`h-4 w-4 shrink-0 ${
                                  nDown
                                    ? 'text-error'
                                    : isModelMissing
                                      ? 'text-amber-400'
                                      : isModelLoaded
                                        ? 'text-success'
                                        : isModelResting
                                          ? 'text-outline'
                                          : 'text-secondary'
                                }`}
                              />
                            )}
                          </React.Fragment>
                        );
                      })}
                    </div>
                  </div>
                );
              })}
            </div>
          </section>
        </div>

        {/* COLONNE DROITE : Statistiques cluster OU détail chaîne / modèle / bloc cliqué */}
        <aside className="flex flex-col gap-4 rounded-lg border border-outline-variant bg-surface-container-lowest p-4 lg:min-h-0 lg:overflow-y-auto">
          {!selectedModel && !selectedChainNode && !inspectedChain ? (
            <>
              <div className="flex items-center justify-between border-b border-outline-variant pb-3">
                <h2 className="font-headline text-headline-md text-on-surface">Statistiques du cluster</h2>
                <Activity className="h-5 w-5 text-primary" />
              </div>

              <div className="grid grid-cols-3 gap-2">
                <button
                  type="button"
                  onClick={() => setMetricModal('tps')}
                  title="Chronologie du débit"
                  className="group rounded-md border border-outline-variant bg-surface-container-low p-2.5 text-left transition hover:border-secondary hover:bg-surface-container"
                >
                  <span className="text-[11px] text-on-surface-variant">Débit</span>
                  <div className="mt-1 font-mono text-base font-semibold tabular-nums text-secondary">
                    {cluster ? `${cluster.global_tps}` : '—'}
                  </div>
                  <span className="text-[10px] text-on-surface-variant">tok/s</span>
                </button>

                <button
                  type="button"
                  onClick={() => setMetricModal('load')}
                  title="Chronologie de la charge"
                  className="group rounded-md border border-outline-variant bg-surface-container-low p-2.5 text-left transition hover:border-primary hover:bg-surface-container"
                >
                  <span className="text-[11px] text-on-surface-variant">Charge</span>
                  <div className="mt-1 font-mono text-base font-semibold tabular-nums text-on-surface">
                    {cluster ? `${cluster.gpu_util_pct} %` : '—'}
                  </div>
                  <span className="text-[10px] text-on-surface-variant">
                    {cluster ? `${cluster.gpu_temp_c} °C` : ''}
                  </span>
                </button>

                <button
                  type="button"
                  onClick={() => setMetricModal('power')}
                  title="Chronologie de la puissance"
                  className="group rounded-md border border-outline-variant bg-surface-container-low p-2.5 text-left transition hover:border-primary hover:bg-surface-container"
                >
                  <span className="text-[11px] text-on-surface-variant">Puissance</span>
                  <div className="mt-1 font-mono text-base font-semibold tabular-nums text-on-surface">
                    {cluster?.power_w !== null && cluster?.power_w !== undefined ? `${cluster.power_w} W` : '—'}
                  </div>
                  <span className="text-[10px] text-on-surface-variant">local</span>
                </button>
              </div>

              {/* Capacité unifiée GPU + CPU (cliquable pour chronologie) */}
              <button
                type="button"
                onClick={() => setMetricModal('memory')}
                title="Chronologie de la mémoire unifiée"
                className="w-full space-y-2 rounded-md border border-outline-variant bg-surface-container-low p-3 text-left transition hover:border-primary hover:bg-surface-container"
              >
                <div className="flex items-center justify-between">
                  <span className="font-headline text-xs font-semibold text-on-surface">
                    Mémoire unifiée
                  </span>
                  <span className="font-mono text-[11px] tabular-nums text-primary">{vramPct} %</span>
                </div>
                <div className="h-2 w-full overflow-hidden rounded-full bg-surface-container-high">
                  <div
                    className={`h-full rounded-full ${vramPct > 85 ? 'bg-error' : 'bg-primary'}`}
                    style={{ width: `${Math.min(100, vramPct)}%` }}
                  />
                </div>
                <div className="text-right font-mono text-[10px] tabular-nums text-on-surface-variant">
                  {cluster ? `${fmtFr(cluster.vram_used_gb)} / ${fmtFr(cluster.vram_total_gb)} Go` : '—'}
                </div>
              </button>

              {/* Métriques IA compactes : graphiques ouverts en pop-up au clic */}
              {dashMetrics && (
                <div className="space-y-3 border-t border-outline-variant pt-4">
                  <div className="flex items-center justify-between">
                    <h3 className="flex items-center gap-1.5 font-headline text-headline-sm text-on-surface">
                      <BarChart3 className="h-4 w-4 text-secondary" />
                      Métriques (12h)
                    </h3>
                    <span className="font-mono text-[11px] text-success">
                      {dashMetrics.kpis.avg_success_rate} % OK
                    </span>
                  </div>

                  <div className="grid grid-cols-2 gap-2 text-[11px]">
                    <button
                      type="button"
                      onClick={() => setMetricModal('tokens')}
                      title="Cliquer pour afficher le graphique des tokens"
                      className="group rounded-md border border-outline-variant bg-surface-container-low px-2.5 py-2 text-left transition hover:border-secondary hover:bg-surface-container"
                    >
                      <div className="flex items-center justify-between text-on-surface-variant">
                        <span>Tokens traités</span>
                        <BarChart3 className="h-3 w-3 opacity-60 group-hover:text-secondary group-hover:opacity-100" />
                      </div>
                      <div className="mt-0.5 font-mono text-sm font-semibold text-primary">
                        {formatCompactTokens(dashMetrics.kpis.total_tokens)}
                      </div>
                    </button>

                    <button
                      type="button"
                      onClick={() => setMetricModal('latency')}
                      title="Cliquer pour afficher le graphique de latence"
                      className="group rounded-md border border-outline-variant bg-surface-container-low px-2.5 py-2 text-left transition hover:border-primary hover:bg-surface-container"
                    >
                      <div className="flex items-center justify-between text-on-surface-variant">
                        <span>Latence moy.</span>
                        <Activity className="h-3 w-3 opacity-60 group-hover:text-primary group-hover:opacity-100" />
                      </div>
                      <div className="mt-0.5 font-mono text-sm font-semibold text-secondary">
                        {formatNumber(dashMetrics.kpis.avg_latency_ms)} ms
                      </div>
                    </button>

                    <button
                      type="button"
                      onClick={() => setMetricModal('tokens')}
                      className="col-span-2 flex items-center justify-between rounded-md border border-outline-variant bg-surface-container-low px-2.5 py-2 text-left transition hover:border-secondary hover:bg-surface-container"
                    >
                      <span className="text-on-surface-variant">Exécutions cumulées</span>
                      <span className="font-mono text-sm font-semibold text-on-surface">
                        {formatNumber(dashMetrics.kpis.total_executions)}
                      </span>
                    </button>
                  </div>
                </div>
              )}
            </>
          ) : inspectedChain ? (
            <div className="flex h-full flex-col gap-4">
              <div className="space-y-2.5 border-b border-outline-variant pb-3">
                <div className="flex items-center justify-between">
                  <button
                    type="button"
                    onClick={() => setInspectedChainId(null)}
                    className="inline-flex items-center gap-1 text-xs font-semibold text-primary hover:underline"
                  >
                    <ArrowLeft className="h-3.5 w-3.5" /> Retour au cluster
                  </button>
                  <span
                    className={`rounded-full px-2.5 py-0.5 text-[10px] font-semibold ${
                      inspectedChain.status === 'down'
                        ? 'bg-error-container text-on-error-container'
                        : inspectedChain.status === 'degraded'
                          ? 'bg-tertiary-container text-on-tertiary-container'
                          : 'bg-success-container text-on-success-container'
                    }`}
                  >
                    {inspectedChain.status === 'down'
                      ? 'EN PANNE'
                      : inspectedChain.status === 'degraded'
                        ? 'LENT'
                        : 'OPÉRATIONNEL'}
                  </span>
                </div>
                <div>
                  <h2 className="font-headline text-headline-md text-on-surface">
                    {inspectedChain.name}
                  </h2>
                  <div className="mt-0.5 flex items-center gap-2 text-[11px] text-on-surface-variant">
                    <span>{inspectedChain.category}</span>
                    <span>•</span>
                    <span className="font-mono">v{inspectedChain.version}</span>
                  </div>
                </div>
              </div>

              {/* Métriques de la chaîne */}
              <div className="grid grid-cols-2 gap-2 text-xs">
                <div className="rounded-md border border-outline-variant bg-surface-container-low p-2.5">
                  <span className="text-[11px] text-on-surface-variant">Latence moy.</span>
                  <div className="mt-1 font-mono text-sm font-semibold text-secondary">
                    {formatNumber(inspectedChain.avg_latency_ms)} ms
                  </div>
                </div>
                <div className="rounded-md border border-outline-variant bg-surface-container-low p-2.5">
                  <span className="text-[11px] text-on-surface-variant">Débit moy.</span>
                  <div className="mt-1 font-mono text-sm font-semibold text-primary">
                    {inspectedChain.avg_tokens_per_sec?.toFixed(1) ?? '0.0'} tok/s
                  </div>
                </div>
                <div className="rounded-md border border-outline-variant bg-surface-container-low p-2.5">
                  <span className="text-[11px] text-on-surface-variant">Exécutions</span>
                  <div className="mt-1 font-mono text-sm font-semibold text-on-surface">
                    {formatNumber(inspectedChain.total_executions)}
                  </div>
                </div>
                <div className="rounded-md border border-outline-variant bg-surface-container-low p-2.5">
                  <span className="text-[11px] text-on-surface-variant">Taux de succès</span>
                  <div className="mt-1 font-mono text-sm font-semibold text-success">
                    {(inspectedChain.success_rate ?? 100).toFixed(1)} %
                  </div>
                </div>
              </div>

              {/* Blocs / Agents de la chaîne */}
              <div className="space-y-1.5">
                <div className="text-[11px] font-semibold uppercase tracking-wider text-on-surface-variant">
                  Agents ({inspectedChain.nodes.length})
                </div>
                <div className="space-y-1.5">
                  {inspectedChain.nodes.map((n) => {
                    const mObj = findClusterModel(n.data.model);
                    const pullObj = !mObj ? findActivePull(n.data.model) : undefined;
                    const missing = isNodeModelMissing(n);
                    return (
                      <div
                        key={n.id}
                        className={`flex flex-col gap-1.5 rounded-md border px-2.5 py-2 text-[11px] ${
                          missing
                            ? 'border-amber-500/60 bg-amber-500/10'
                            : 'border-outline-variant bg-surface-container-low'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate font-medium text-on-surface">{n.data.label}</span>
                          {n.data.model && (
                            <span
                              className={`shrink-0 rounded-full px-1.5 py-0.5 text-[9px] font-semibold ${
                                mObj?.active
                                  ? 'bg-success-container text-on-success-container'
                                  : mObj
                                    ? 'bg-surface-container-high text-on-surface-variant'
                                    : pullObj
                                      ? 'bg-primary/20 text-primary'
                                      : missing
                                        ? 'bg-amber-500/20 text-amber-400'
                                        : 'bg-surface-container-high text-on-surface-variant'
                              }`}
                            >
                              {mObj?.active
                                ? 'Actif'
                                : mObj
                                  ? 'Installé'
                                  : pullObj
                                    ? `Téléchargement ${Math.round(pullObj.percent)}%`
                                    : missing
                                      ? 'Non installé'
                                      : 'OK'}
                            </span>
                          )}
                        </div>
                        {n.data.model && (
                          <div className="flex items-center justify-between gap-2">
                            <span className="truncate font-mono text-[10px] text-primary">
                              {n.data.model}
                            </span>
                            {missing && !pullObj && (
                              <button
                                type="button"
                                disabled={busyModel === n.data.model}
                                onClick={() => handlePullModel(n.data.model!)}
                                className="inline-flex shrink-0 items-center gap-1 rounded bg-primary px-2 py-0.5 text-[10px] font-semibold text-on-primary transition hover:opacity-90 disabled:opacity-50"
                              >
                                <Download className="h-3 w-3" />
                                {busyModel === n.data.model ? 'Installation…' : 'Installer'}
                              </button>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>

              <div className="flex-1" />

              {/* Bouton Désactiver en rouge tout en bas */}
              <button
                type="button"
                disabled={deactivatingChain}
                onClick={() => handleDeactivateChain(inspectedChain.id, inspectedChain.name)}
                className="inline-flex w-full items-center justify-center gap-2 rounded-md border border-error/60 bg-error/15 px-3 py-2 text-xs font-semibold text-error transition hover:bg-error hover:text-white disabled:opacity-40"
              >
                {deactivatingChain ? 'Désactivation...' : 'Désactiver'}
              </button>
            </div>
          ) : selectedModel ? (
            <div className="flex h-full flex-col gap-4">
              <div className="space-y-3 border-b border-outline-variant pb-3">
                <div className="flex items-center justify-between">
                  <button
                    type="button"
                    onClick={() => {
                      setSelectedModelId(null);
                      setSelectedChainNode(null);
                    }}
                    className="inline-flex items-center gap-1 text-xs font-semibold text-primary hover:underline"
                  >
                    <ArrowLeft className="h-3.5 w-3.5" /> Retour au cluster
                  </button>
                  <span
                    className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                      selectedModel.active
                        ? 'bg-success-container text-on-success-container'
                        : 'bg-surface-container-high text-on-surface-variant'
                    }`}
                  >
                    {selectedModel.active ? (selectedModel.is_chef ? 'Orchestrateur' : 'Actif') : 'Au repos'}
                  </span>
                </div>

                <div className="flex items-center gap-3">
                  <div className="flex h-14 w-14 shrink-0 items-center justify-center overflow-hidden rounded-md border border-outline-variant bg-surface-container-low">
                    <PixelAgentSprite avatar={selectedModel.avatar} size={44} active={selectedModel.active} />
                  </div>
                  <div className="min-w-0">
                    <h2 className="truncate font-headline text-headline-md text-on-surface">
                      {selectedModel.name}
                    </h2>
                  </div>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-2.5">
                <div className="rounded-md border border-outline-variant bg-surface-container-low p-3">
                  <span className="text-[11px] text-on-surface-variant">Empreinte</span>
                  <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-primary">
                    {fmtFr(selectedModel.vram_gb)} Go
                  </div>
                </div>
                <div className="rounded-md border border-outline-variant bg-surface-container-low p-3">
                  <span className="text-[11px] text-on-surface-variant">Débit</span>
                  <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-secondary">
                    {selectedModel.tps}
                  </div>
                </div>
              </div>

              <dl className="space-y-2 rounded-md border border-outline-variant bg-surface-container-low p-3 text-xs">
                <div className="flex justify-between gap-2">
                  <dt className="text-on-surface-variant">Paramètres</dt>
                  <dd className="font-mono text-on-surface">{selectedModel.param_size}</dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-on-surface-variant">Quantification</dt>
                  <dd className="font-mono text-on-surface">{selectedModel.quant}</dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-on-surface-variant">Contexte</dt>
                  <dd className="font-mono text-on-surface">{selectedModel.ctx}</dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-on-surface-variant">Affectation</dt>
                  <dd className="truncate font-mono text-on-surface">{selectedModel.gpu_label}</dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-on-surface-variant">Runner</dt>
                  <dd className="font-mono text-on-surface">{selectedModel.runner}</dd>
                </div>
              </dl>

              <p className="text-xs leading-relaxed text-on-surface-variant">{selectedModel.desc}</p>

              <div className="mt-auto">
                {selectedModel.is_chef ? (
                  <div className="w-full rounded-md border border-primary/40 bg-primary-fixed/40 px-4 py-2.5 text-center text-xs font-semibold text-primary">
                    Orchestrateur permanent
                  </div>
                ) : selectedModel.active ? (
                  <button
                    type="button"
                    disabled={busyModel === selectedModel.id}
                    onClick={() => handleUnloadModel(selectedModel.id)}
                    className="w-full rounded-md border border-outline-variant bg-surface-container-low px-4 py-2.5 text-xs font-semibold text-on-surface transition hover:bg-surface-container disabled:opacity-50"
                  >
                    {busyModel === selectedModel.id ? 'Déchargement…' : 'Mettre en veille'}
                  </button>
                ) : (
                  <button
                    type="button"
                    disabled={busyModel === selectedModel.id}
                    onClick={() => handleLoadModel(selectedModel.id)}
                    className="w-full rounded-md bg-primary px-4 py-2.5 text-xs font-semibold text-on-primary transition hover:bg-primary-container hover:text-white disabled:opacity-50"
                  >
                    {busyModel === selectedModel.id ? 'Chargement…' : 'Ajouter à l’atelier'}
                  </button>
                )}
              </div>
            </div>
          ) : selectedChainNode ? (
            <div className="flex h-full flex-col gap-4">
              <div className="space-y-3 border-b border-outline-variant pb-3">
                <div className="flex items-center justify-between">
                  <button
                    type="button"
                    onClick={() => setSelectedChainNode(null)}
                    className="inline-flex items-center gap-1 text-xs font-semibold text-primary hover:underline"
                  >
                    <ArrowLeft className="h-3.5 w-3.5" /> Retour au cluster
                  </button>
                  <span
                    className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                      selectedChainNode.data.status === 'down'
                        ? 'bg-error-container text-on-error-container'
                        : findActivePull(selectedChainNode.data.model)
                          ? 'bg-primary/20 text-primary'
                          : isNodeModelMissing(selectedChainNode)
                            ? 'bg-amber-500/20 text-amber-400'
                            : 'bg-success-container text-on-success-container'
                    }`}
                  >
                    {selectedChainNode.data.status === 'down'
                      ? 'En panne'
                      : findActivePull(selectedChainNode.data.model)
                        ? `Téléchargement ${Math.round(findActivePull(selectedChainNode.data.model)!.percent)}%`
                        : isNodeModelMissing(selectedChainNode)
                          ? 'Non installé'
                          : 'Opérationnel'}
                  </span>
                </div>

                <div className="flex items-center gap-3">
                  <div className="flex h-14 w-14 shrink-0 items-center justify-center overflow-hidden rounded-md border border-outline-variant bg-surface-container-low">
                    <PixelAgentSprite
                      avatar={fallbackNodeAvatar(selectedChainNode.data.node_type)}
                      size={44}
                      active={selectedChainNode.data.status !== 'down'}
                    />
                  </div>
                  <div className="min-w-0">
                    <h2 className="truncate font-headline text-headline-md text-on-surface">
                      {selectedChainNode.data.label}
                    </h2>
                  </div>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-2.5">
                <div className="rounded-md border border-outline-variant bg-surface-container-low p-3">
                  <span className="text-[11px] text-on-surface-variant">Latence (TTFT)</span>
                  <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-primary">
                    {selectedChainNode.data.metrics?.ttft_ms ? `${selectedChainNode.data.metrics.ttft_ms} ms` : '—'}
                  </div>
                </div>
                <div className="rounded-md border border-outline-variant bg-surface-container-low p-3">
                  <span className="text-[11px] text-on-surface-variant">Débit</span>
                  <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-secondary">
                    {selectedChainNode.data.metrics?.tokens_per_sec
                      ? `${selectedChainNode.data.metrics.tokens_per_sec} tok/s`
                      : '—'}
                  </div>
                </div>
              </div>

              <dl className="space-y-2 rounded-md border border-outline-variant bg-surface-container-low p-3 text-xs">
                <div className="flex justify-between gap-2">
                  <dt className="text-on-surface-variant">Modèle</dt>
                  <dd className="truncate font-mono text-on-surface">{selectedChainNode.data.model || '—'}</dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-on-surface-variant">Connecteur</dt>
                  <dd className="truncate font-mono text-on-surface">{selectedChainNode.data.connector_name || '—'}</dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-on-surface-variant">Exécutions</dt>
                  <dd className="font-mono text-on-surface">{selectedChainNode.data.metrics?.executions ?? 0}</dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-on-surface-variant">Succès</dt>
                  <dd className="font-mono text-on-surface">
                    {(selectedChainNode.data.metrics?.success_rate ?? 100).toFixed(1)} %
                  </dd>
                </div>
              </dl>

              {selectedChainNode.data.last_error && (
                <div className="rounded-md border border-error/50 bg-error-container/30 p-3 text-xs text-on-error-container">
                  {selectedChainNode.data.last_error}
                </div>
              )}

              {selectedChainNode.data.model && isNodeModelMissing(selectedChainNode) && (
                <div className="rounded-md border border-amber-500/50 bg-amber-500/10 p-3 text-xs text-amber-300">
                  <div className="flex items-center gap-1.5 font-semibold">
                    <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                    Modèle non installé dans Ollama
                  </div>
                  <p className="mt-1 text-[11px] text-on-surface-variant">
                    Le modèle <code className="font-mono text-on-surface">{selectedChainNode.data.model}</code> n&apos;est pas encore téléchargé localement.
                  </p>
                </div>
              )}

              <p className="text-xs leading-relaxed text-on-surface-variant">{selectedChainNode.data.role}</p>

              {selectedChainNode.data.model && isNodeModelMissing(selectedChainNode) && (
                  <button
                    type="button"
                    disabled={busyModel === selectedChainNode.data.model || Boolean(findActivePull(selectedChainNode.data.model))}
                    onClick={() => handlePullModel(selectedChainNode.data.model!)}
                    className="mt-auto inline-flex w-full items-center justify-center gap-1.5 rounded-md bg-primary px-4 py-2.5 text-xs font-semibold text-on-primary transition hover:bg-primary-container hover:text-white disabled:opacity-50"
                  >
                    <Download className="h-3.5 w-3.5" />
                    {findActivePull(selectedChainNode.data.model)
                      ? `Téléchargement (${Math.round(findActivePull(selectedChainNode.data.model)!.percent)} %)...`
                      : busyModel === selectedChainNode.data.model
                        ? 'Installation en cours…'
                        : `Installer ${selectedChainNode.data.model}`}
                  </button>
                )}
            </div>
          ) : null}
        </aside>
      </div>

      {/* MODALE : Chronologie détaillée au clic sur n'importe quelle valeur numérique */}
      {metricModal !== 'none' && (
        <div
          role="dialog"
          aria-modal="true"
          onClick={() => setMetricModal('none')}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-2xl overflow-hidden rounded-lg border border-outline-variant bg-surface-container-lowest text-on-surface shadow-2xl"
          >
            <div className="flex items-center justify-between border-b border-outline-variant px-5 py-4">
              <h2 className="font-headline text-base font-bold">
                {metricModal === 'latency' && 'Chronologie — Latence (12h)'}
                {metricModal === 'tokens' && 'Chronologie — Volume de tokens (12h)'}
                {metricModal === 'tps' && 'Chronologie — Débit global (tok/s)'}
                {metricModal === 'load' && 'Chronologie — Charge (%) & Température'}
                {metricModal === 'power' && 'Chronologie — Puissance (W)'}
                {metricModal === 'memory' && 'Chronologie — Mémoire unifiée (Go)'}
              </h2>
              <button
                type="button"
                onClick={() => setMetricModal('none')}
                className="rounded p-1 text-on-surface-variant hover:bg-surface-container"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            <div className="p-5">
              <div className="h-72 rounded-md border border-outline-variant bg-surface-container-low p-3">
                <ResponsiveContainer width="100%" height="100%">
                  {metricModal === 'latency' && dashMetrics ? (
                    <AreaChart data={dashMetrics.telemetry_series}>
                      <XAxis dataKey="hour" tick={{ fill: '#C4C5D7', fontSize: 11 }} axisLine={false} tickLine={false} />
                      <YAxis tick={{ fill: '#C4C5D7', fontSize: 11 }} axisLine={false} tickLine={false} />
                      <Tooltip
                        contentStyle={{ background: '#14181C', border: '1px solid #434655', borderRadius: 6, fontSize: 12, color: '#E0E3E7' }}
                        formatter={(v: number) => [`${v} ms`, 'Latence']}
                      />
                      <Area type="monotone" dataKey="latency_ms" stroke="#B7C4FF" strokeWidth={2.5} fill="#1E3A8A" fillOpacity={0.5} />
                    </AreaChart>
                  ) : metricModal === 'tokens' && dashMetrics ? (
                    <BarChart data={dashMetrics.telemetry_series}>
                      <XAxis dataKey="hour" tick={{ fill: '#C4C5D7', fontSize: 11 }} axisLine={false} tickLine={false} />
                      <YAxis tick={{ fill: '#C4C5D7', fontSize: 11 }} axisLine={false} tickLine={false} />
                      <Tooltip
                        contentStyle={{ background: '#14181C', border: '1px solid #434655', borderRadius: 6, fontSize: 12, color: '#E0E3E7' }}
                        formatter={(v: number) => [formatNumber(v), 'Tokens']}
                      />
                      <Bar dataKey="tokens" fill="#6BD8CB" radius={[5, 5, 0, 0]} />
                    </BarChart>
                  ) : metricModal === 'tps' ? (
                    <AreaChart data={liveHistory}>
                      <XAxis dataKey="time" tick={{ fill: '#C4C5D7', fontSize: 11 }} axisLine={false} tickLine={false} />
                      <YAxis tick={{ fill: '#C4C5D7', fontSize: 11 }} axisLine={false} tickLine={false} />
                      <Tooltip
                        contentStyle={{ background: '#14181C', border: '1px solid #434655', borderRadius: 6, fontSize: 12, color: '#E0E3E7' }}
                        formatter={(v: number) => [`${v} tok/s`, 'Débit']}
                      />
                      <Area type="monotone" dataKey="tps" stroke="#6BD8CB" strokeWidth={2.5} fill="#29A195" fillOpacity={0.35} />
                    </AreaChart>
                  ) : metricModal === 'load' ? (
                    <AreaChart data={liveHistory}>
                      <XAxis dataKey="time" tick={{ fill: '#C4C5D7', fontSize: 11 }} axisLine={false} tickLine={false} />
                      <YAxis domain={[0, 100]} tick={{ fill: '#C4C5D7', fontSize: 11 }} axisLine={false} tickLine={false} />
                      <Tooltip
                        contentStyle={{ background: '#14181C', border: '1px solid #434655', borderRadius: 6, fontSize: 12, color: '#E0E3E7' }}
                        formatter={(v: number) => [`${v} %`, 'Charge']}
                      />
                      <Area type="monotone" dataKey="load_pct" stroke="#B7C4FF" strokeWidth={2.5} fill="#1E3A8A" fillOpacity={0.45} />
                    </AreaChart>
                  ) : metricModal === 'power' ? (
                    <AreaChart data={liveHistory}>
                      <XAxis dataKey="time" tick={{ fill: '#C4C5D7', fontSize: 11 }} axisLine={false} tickLine={false} />
                      <YAxis tick={{ fill: '#C4C5D7', fontSize: 11 }} axisLine={false} tickLine={false} />
                      <Tooltip
                        contentStyle={{ background: '#14181C', border: '1px solid #434655', borderRadius: 6, fontSize: 12, color: '#E0E3E7' }}
                        formatter={(v: number) => [`${v} W`, 'Puissance']}
                      />
                      <Area type="monotone" dataKey="power_w" stroke="#FFB59C" strokeWidth={2.5} fill="#A73400" fillOpacity={0.35} />
                    </AreaChart>
                  ) : (
                    <AreaChart data={liveHistory}>
                      <XAxis dataKey="time" tick={{ fill: '#C4C5D7', fontSize: 11 }} axisLine={false} tickLine={false} />
                      <YAxis tick={{ fill: '#C4C5D7', fontSize: 11 }} axisLine={false} tickLine={false} />
                      <Tooltip
                        contentStyle={{ background: '#14181C', border: '1px solid #434655', borderRadius: 6, fontSize: 12, color: '#E0E3E7' }}
                        formatter={(v: number) => [`${v} Go`, 'Mémoire unifiée']}
                      />
                      <Area type="monotone" dataKey="mem_gb" stroke="#B7C4FF" strokeWidth={2.5} fill="#1E3A8A" fillOpacity={0.45} />
                    </AreaChart>
                  )}
                </ResponsiveContainer>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* MODALE : Modèles inactifs disponibles */}
      {inactiveOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="inactive-modal-title"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
        >
          <div className="w-full max-w-xl overflow-hidden rounded-lg border border-outline-variant bg-surface-container-lowest text-on-surface shadow-2xl">
            <div className="flex items-center justify-between border-b border-outline-variant p-5">
              <h2 id="inactive-modal-title" className="font-headline text-headline-md">Modèles inactifs disponibles</h2>
              <button
                onClick={() => setInactiveOpen(false)}
                className="rounded p-1 text-on-surface-variant hover:bg-surface-container"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            <div className="max-h-[420px] space-y-3 overflow-y-auto p-5">
              {inactiveModels.map((m) => (
                <div
                  key={m.id}
                  className="flex flex-col gap-2.5 rounded-md border border-outline-variant bg-surface-container-low p-3.5"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-3">
                      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-md border border-outline-variant bg-surface-container-lowest">
                        <PixelAgentSprite avatar={m.avatar} size={30} active={false} />
                      </div>
                      <div>
                        <div className="flex items-center gap-2">
                          <h3 className="font-headline text-sm font-semibold">{m.name}</h3>
                          <span
                            className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                              m.assigned
                                ? 'bg-secondary/20 text-secondary'
                                : 'bg-surface-container-high text-on-surface-variant'
                            }`}
                          >
                            {m.assigned ? 'Assigné' : 'Désactivé'}
                          </span>
                        </div>
                        <p className="font-mono text-[11px] text-on-surface-variant">
                          {fmtFr(m.vram_gb)} Go • {m.quant} • {m.param_size}
                        </p>
                      </div>
                    </div>
                    <span className="text-[11px] text-on-surface-variant">{m.office_zone}</span>
                  </div>
                  <div className="flex justify-end gap-2">
                    <button
                      onClick={() => {
                        setInactiveOpen(false);
                        setSelectedModelId(m.id);
                      }}
                      className="rounded border border-outline-variant bg-surface-container-lowest px-3 py-1.5 text-xs font-medium text-on-surface hover:bg-surface-container"
                    >
                      Voir stats
                    </button>
                    <button
                      disabled={busyModel === m.id}
                      onClick={() => handleLoadModel(m.id)}
                      className="rounded bg-primary px-3 py-1.5 text-xs font-semibold text-on-primary hover:bg-primary-container hover:text-white disabled:opacity-50"
                    >
                      {busyModel === m.id ? 'Chargement…' : 'Ajouter à l’atelier'}
                    </button>
                  </div>
                </div>
              ))}
            </div>

            <div className="flex items-center justify-between border-t border-outline-variant bg-surface-container-low px-5 py-3">
              <span className="font-mono text-xs text-on-surface-variant">
                Espace libre : {cluster ? `${fmtFr(cluster.vram_free_gb)} Go VRAM` : '—'}
              </span>
              <button
                onClick={() => setInactiveOpen(false)}
                className="rounded border border-outline-variant bg-surface-container-lowest px-4 py-1.5 text-xs font-semibold hover:bg-surface-container"
              >
                Fermer
              </button>
            </div>
          </div>
        </div>
      )}
      <ArchivesModal open={archivesOpen} onClose={() => setArchivesOpen(false)} />

      {/* Modale Catalogue complet des chaînes d'agents */}
      {catalogOpen && (
        <div
          role="dialog"
          aria-modal="true"
          onClick={() => setCatalogOpen(false)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="flex h-[80vh] max-h-[680px] w-full max-w-4xl flex-col overflow-hidden rounded-xl border border-outline-variant bg-surface-container-lowest text-on-surface shadow-2xl"
          >
            <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-outline-variant bg-surface-container-low/60 px-5 py-3">
              <div className="flex items-center gap-2">
                <h2 className="font-headline text-sm font-bold">Ajouter des agents calibrés</h2>
                {ecosystemInfo?.detected_tier && (
                  <span className="rounded-full border border-primary/30 bg-primary/10 px-2 py-0.5 font-mono text-[10px] font-semibold text-primary">
                    {ecosystemInfo.detected_tier.id} · {ecosystemInfo.detected_tier.name}
                  </span>
                )}
              </div>
              <div className="inline-flex rounded-md border border-outline-variant bg-surface-container p-0.5 text-[11px]">
                <button
                  type="button"
                  onClick={() => setCatalogTab('ecosystem')}
                  className={`rounded px-2.5 py-1 font-semibold transition ${
                    catalogTab === 'ecosystem'
                      ? 'bg-primary text-on-primary'
                      : 'text-on-surface-variant hover:text-on-surface'
                  }`}
                >
                  10 Agents Spécialisés
                </button>
                <button
                  type="button"
                  onClick={() => setCatalogTab('templates')}
                  className={`rounded px-2.5 py-1 font-semibold transition ${
                    catalogTab === 'templates'
                      ? 'bg-primary text-on-primary'
                      : 'text-on-surface-variant hover:text-on-surface'
                  }`}
                >
                  Chaînes Métier ({catalogTemplates.length})
                </button>
              </div>
              <input
                type="text"
                value={catalogSearch}
                onChange={(e) => setCatalogSearch(e.target.value)}
                placeholder="Rechercher un métier (factures, support, code, RH, MoE...)"
                className="w-60 rounded-md border border-outline-variant bg-surface-container-lowest px-2.5 py-1 text-xs text-on-surface outline-none focus:border-primary"
              />
              <button
                type="button"
                onClick={() => setCatalogOpen(false)}
                className="inline-flex h-7 w-7 items-center justify-center rounded-md text-on-surface-variant hover:bg-surface-container hover:text-on-surface"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="flex-1 overflow-y-auto p-4">
              {catalogTab === 'ecosystem' && ecosystemInfo ? (
                <div className="grid gap-2.5 sm:grid-cols-2">
                  {ecosystemInfo.agents
                    .filter((a) => {
                      const q = catalogSearch.trim().toLowerCase();
                      if (!q) return true;
                      return (
                        a.name.toLowerCase().includes(q) ||
                        a.pole.toLowerCase().includes(q) ||
                        a.role.toLowerCase().includes(q) ||
                        a.recommended_model.toLowerCase().includes(q)
                      );
                    })
                    .map((a) => (
                      <div
                        key={a.key}
                        className="flex flex-col justify-between gap-2 rounded-lg border border-outline-variant bg-surface-container-low p-3.5 transition hover:border-primary/50"
                      >
                        <div className="space-y-1.5">
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-xs font-bold text-on-surface">{a.name}</span>
                            <span className="shrink-0 rounded border border-outline-variant bg-surface-container px-1.5 py-0.5 text-[10px] text-on-surface-variant">
                              {a.pole}
                            </span>
                          </div>
                          <p className="text-[11px] leading-relaxed text-on-surface-variant">{a.role}</p>
                          <div className="flex flex-wrap gap-1">
                            {a.skills.map((sk) => (
                              <span
                                key={sk}
                                className="rounded bg-surface-container px-1.5 py-0.5 font-mono text-[9px] text-on-surface-variant"
                              >
                                {sk}
                              </span>
                            ))}
                          </div>
                        </div>
                        <div className="flex items-center justify-between gap-2 pt-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="font-mono text-[10px] font-semibold text-primary">
                              {a.recommended_model} {a.use_rag ? '+ RAG' : ''}
                            </span>
                            {cluster && (
                              <span
                                className={`rounded px-1.5 py-0.5 text-[9px] font-semibold ${
                                  findClusterModel(a.recommended_model)
                                    ? 'bg-success-container text-on-success-container'
                                    : 'bg-amber-500/20 text-amber-400'
                                }`}
                              >
                                {findClusterModel(a.recommended_model) ? 'Installé' : 'Non installé'}
                              </span>
                            )}
                          </div>
                          <button
                            type="button"
                            disabled={deployingKey === a.key}
                            onClick={() => handleDeployEcosystemAgent(a.key, a.name)}
                            className="rounded-md bg-primary px-2.5 py-1 text-[11px] font-semibold text-on-primary transition hover:opacity-90 disabled:opacity-40"
                          >
                            {deployingKey === a.key ? 'Déploiement...' : 'Déployer'}
                          </button>
                        </div>
                      </div>
                    ))}
                </div>
              ) : (
                <div className="grid gap-2.5 sm:grid-cols-2">
                  {catalogTemplates
                    .filter((t) => {
                      const q = catalogSearch.trim().toLowerCase();
                      if (!q) return true;
                      return (
                        t.name.toLowerCase().includes(q) ||
                        t.pole.toLowerCase().includes(q) ||
                        t.description.toLowerCase().includes(q)
                      );
                    })
                    .map((t) => (
                      <div
                        key={t.key}
                        className="flex flex-col justify-between gap-2 rounded-lg border border-outline-variant bg-surface-container-low p-3.5 transition hover:border-primary/50"
                      >
                        <div className="space-y-1">
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-xs font-bold text-on-surface">{t.name}</span>
                            <span className="shrink-0 rounded border border-outline-variant bg-surface-container px-1.5 py-0.5 text-[10px] text-on-surface-variant">
                              {t.pole}
                            </span>
                          </div>
                          <p className="text-[11px] leading-relaxed text-on-surface-variant">
                            {t.description}
                          </p>
                        </div>
                        <div className="flex items-center justify-between gap-2 pt-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="font-mono text-[10px] text-primary">
                              {t.preferred_model} · {t.agents_count} bloc(s){t.tier_id ? ` · ${t.tier_id}` : ''}
                            </span>
                            {cluster && t.preferred_model && (
                              <span
                                className={`rounded px-1.5 py-0.5 text-[9px] font-semibold ${
                                  findClusterModel(t.preferred_model)
                                    ? 'bg-success-container text-on-success-container'
                                    : 'bg-amber-500/20 text-amber-400'
                                }`}
                              >
                                {findClusterModel(t.preferred_model) ? 'Installé' : 'Non installé'}
                              </span>
                            )}
                          </div>
                          <button
                            type="button"
                            disabled={deployingKey === t.key}
                            onClick={() => handleDeployTemplate(t.key, t.name)}
                            className="rounded-md bg-primary px-2.5 py-1 text-[11px] font-semibold text-on-primary transition hover:opacity-90 disabled:opacity-40"
                          >
                            {deployingKey === t.key ? 'Ajout...' : 'Déployer'}
                          </button>
                        </div>
                      </div>
                    ))}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
