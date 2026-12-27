import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  ArrowRight,
  Bot,
  CheckCircle2,
  Clock,
  Copy,
  Check,
  Cpu,
  Database,
  GitBranch,
  Globe,
  Layers,
  MessageSquare,
  Send,
  Sparkles,
  User,
  Wrench,
  Zap,
} from 'lucide-react';
import { formatTimeFr } from '../lib/format';

export interface PromptTraceStep {
  index: number;
  node_id: string;
  label: string;
  role: string;
  model: string;
  latency_ms: number;
  tokens_in: number;
  tokens_out: number;
  tokens_per_sec: number;
  status: string;
  input_message: string;
  output_message: string;
  handoff_label?: string;
  error?: string;
}

export interface PromptTraceEntry {
  id: string;
  tenant_id: string | null;
  actor_email: string;
  source: string;
  prompt_text: string;
  final_output: string;
  chain_id: string | null;
  chain_name: string | null;
  route_type: string;
  tier_id: string | null;
  status: string;
  total_latency_ms: number;
  total_tokens: number;
  models_used: string[];
  steps: PromptTraceStep[];
  created_at: string;
}

function formatDuration(ms: number): string {
  if (!ms || ms < 0) return '0 ms';
  if (ms < 1000) return `${ms} ms`;
  return `${(ms / 1000).toFixed(ms >= 10000 ? 1 : 2).replace('.', ',')} s`;
}

function routeTypeMeta(routeType: string): { label: string; cls: string } {
  switch (routeType) {
    case 'multi_agent_chain':
      return {
        label: 'Chaîne Multi-Agents',
        cls: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-400',
      };
    case 'boss_to_agent':
      return {
        label: 'Boss → Spécialiste',
        cls: 'border-violet-500/40 bg-violet-500/15 text-violet-400',
      };
    case 'tool_calling':
      return {
        label: 'Appel d’outils',
        cls: 'border-amber-500/40 bg-amber-500/15 text-amber-400',
      };
    case 'chef_orchestrator':
      return {
        label: 'Chef Orchestrateur',
        cls: 'border-indigo-500/40 bg-indigo-500/15 text-indigo-400',
      };
    case 'fast_path':
      return {
        label: 'Fast-Path',
        cls: 'border-cyan-500/40 bg-cyan-500/15 text-cyan-400',
      };
    default:
      return {
        label: 'Direct',
        cls: 'border-sky-500/40 bg-sky-500/15 text-sky-400',
      };
  }
}

interface RoleStyle {
  badge: string;
  border: string;
  bg: string;
  bar: string;
  dot: string;
  label: string;
  Icon: React.FC<{ className?: string }>;
}

function getRoleStyle(role: string): RoleStyle {
  switch (role) {
    case 'boss':
      return {
        badge: 'bg-violet-500/15 text-violet-300 border-violet-500/40',
        border: 'border-violet-500/50',
        bg: 'bg-violet-500/10',
        bar: 'bg-violet-500',
        dot: 'bg-violet-400',
        label: 'Orchestrateur',
        Icon: Sparkles,
      };
    case 'rag':
      return {
        badge: 'bg-cyan-500/15 text-cyan-300 border-cyan-500/40',
        border: 'border-cyan-500/50',
        bg: 'bg-cyan-500/10',
        bar: 'bg-cyan-500',
        dot: 'bg-cyan-400',
        label: 'RAG / Archives',
        Icon: Database,
      };
    case 'web_search':
      return {
        badge: 'bg-sky-500/15 text-sky-300 border-sky-500/40',
        border: 'border-sky-500/50',
        bg: 'bg-sky-500/10',
        bar: 'bg-sky-500',
        dot: 'bg-sky-400',
        label: 'Web Live',
        Icon: Globe,
      };
    case 'tool':
      return {
        badge: 'bg-amber-500/15 text-amber-300 border-amber-500/40',
        border: 'border-amber-500/50',
        bg: 'bg-amber-500/10',
        bar: 'bg-amber-500',
        dot: 'bg-amber-400',
        label: 'Outil / Vérif',
        Icon: Wrench,
      };
    case 'chef':
      return {
        badge: 'bg-indigo-500/15 text-indigo-300 border-indigo-500/40',
        border: 'border-indigo-500/50',
        bg: 'bg-indigo-500/10',
        bar: 'bg-indigo-500',
        dot: 'bg-indigo-400',
        label: 'Chef',
        Icon: Bot,
      };
    default:
      return {
        badge: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40',
        border: 'border-emerald-500/50',
        bg: 'bg-emerald-500/10',
        bar: 'bg-emerald-500',
        dot: 'bg-emerald-400',
        label: 'Modèle IA',
        Icon: Cpu,
      };
  }
}

interface Props {
  traces: PromptTraceEntry[];
  search: string;
}

export const PromptTracesTab: React.FC<Props> = ({ traces, search }) => {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedStepIdx, setSelectedStepIdx] = useState<number>(0);
  const [messageMode, setMessageMode] = useState<'step' | 'thread'>('step');
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return traces;
    return traces.filter((t) => {
      const modelsStr = (t.models_used || []).join(' ').toLowerCase();
      return (
        (t.prompt_text || '').toLowerCase().includes(q) ||
        (t.chain_name || '').toLowerCase().includes(q) ||
        (t.actor_email || '').toLowerCase().includes(q) ||
        modelsStr.includes(q) ||
        (t.steps || []).some(
          (s) =>
            (s.label || '').toLowerCase().includes(q) ||
            (s.model || '').toLowerCase().includes(q),
        )
      );
    });
  }, [traces, search]);

  useEffect(() => {
    if (filtered.length === 0) {
      setSelectedId(null);
      return;
    }
    if (!selectedId || !filtered.some((t) => t.id === selectedId)) {
      setSelectedId(filtered[0].id);
      setSelectedStepIdx(0);
    }
  }, [filtered, selectedId]);

  const activeTrace = useMemo(
    () => filtered.find((t) => t.id === selectedId) || filtered[0] || null,
    [filtered, selectedId],
  );

  useEffect(() => {
    setSelectedStepIdx(0);
  }, [activeTrace?.id]);

  const handleCopy = (key: string, text: string) => {
    navigator.clipboard?.writeText(text).catch(() => {});
    setCopiedKey(key);
    setTimeout(() => setCopiedKey((cur) => (cur === key ? null : cur)), 1500);
  };

  if (filtered.length === 0) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-3 px-6 py-12 text-center">
        <div className="flex h-12 w-12 items-center justify-center rounded-xl border border-primary/30 bg-primary/10 text-primary">
          <GitBranch className="h-6 w-6" />
        </div>
        <div className="max-w-md space-y-1">
          <h3 className="text-sm font-semibold text-on-surface">
            Aucune trace de prompt enregistrée pour le moment
          </h3>
          <p className="text-xs text-on-surface-variant">
            Envoyez un prompt via le chat Orchestrateur, exécutez une chaîne d&apos;agents ou appelez{' '}
            <code className="rounded bg-surface-container px-1 py-0.5 font-mono text-[11px]">
              /v1/chat/completions
            </code>{' '}
            pour visualiser ici le graphe des modèles, leurs temps d&apos;exécution et les messages
            intermédiaires échangés.
          </p>
        </div>
      </div>
    );
  }

  const steps = activeTrace?.steps || [];
  const safeStepIdx = Math.min(selectedStepIdx, Math.max(0, steps.length - 1));
  const activeStep = steps[safeStepIdx] || null;
  const sumStepsMs = steps.reduce((acc, s) => acc + Math.max(0, s.latency_ms || 0), 0);
  const timelineDenom = Math.max(1, sumStepsMs, activeTrace?.total_latency_ms || 0);

  return (
    <div className="flex flex-1 min-h-0 overflow-hidden">
      {/* Colonne gauche : liste des prompts */}
      <aside className="flex w-[280px] shrink-0 flex-col border-r border-outline-variant bg-surface-container-low/30">
        <div className="flex items-center justify-between border-b border-outline-variant/60 px-3 py-2 text-[10px] font-semibold uppercase tracking-wider text-on-surface-variant">
          <span>Prompts ({filtered.length})</span>
          <span>Temps</span>
        </div>
        <div className="flex-1 overflow-y-auto divide-y divide-outline-variant/40">
          {filtered.map((tr) => {
            const isSelected = activeTrace?.id === tr.id;
            const rtMeta = routeTypeMeta(tr.route_type);
            const isErr = tr.status !== 'completed';
            return (
              <button
                key={tr.id}
                type="button"
                onClick={() => setSelectedId(tr.id)}
                className={`w-full px-3 py-2.5 text-left transition ${
                  isSelected
                    ? 'bg-primary/12 border-l-2 border-l-primary'
                    : 'hover:bg-surface-container/60 border-l-2 border-l-transparent'
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <p className="line-clamp-2 text-[11px] font-semibold leading-snug text-on-surface">
                    {tr.prompt_text || '(Prompt vide)'}
                  </p>
                  <span
                    className={`shrink-0 rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold tabular-nums ${
                      isErr
                        ? 'bg-error/15 text-error'
                        : 'bg-surface-container-high text-on-surface'
                    }`}
                  >
                    {formatDuration(tr.total_latency_ms)}
                  </span>
                </div>

                <div className="mt-1.5 flex flex-wrap items-center gap-1">
                  <span
                    className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[9px] font-semibold ${rtMeta.cls}`}
                  >
                    <GitBranch className="h-2.5 w-2.5" />
                    {rtMeta.label}
                  </span>
                  <span className="rounded bg-surface-container px-1.5 py-0.5 font-mono text-[9px] text-on-surface-variant">
                    {tr.steps.length} étape{tr.steps.length > 1 ? 's' : ''}
                  </span>
                </div>

                {tr.models_used && tr.models_used.length > 0 && (
                  <div className="mt-1.5 flex flex-wrap gap-1">
                    {tr.models_used.slice(0, 3).map((m) => (
                      <span
                        key={m}
                        className="max-w-[160px] truncate rounded border border-outline-variant/60 bg-surface-container-lowest px-1.5 py-0.5 font-mono text-[9px] text-on-surface-variant"
                        title={m}
                      >
                        {m}
                      </span>
                    ))}
                    {tr.models_used.length > 3 && (
                      <span className="font-mono text-[9px] text-on-surface-variant">
                        +{tr.models_used.length - 3}
                      </span>
                    )}
                  </div>
                )}

                <div className="mt-1.5 flex items-center justify-between text-[9px] text-on-surface-variant/80">
                  <span className="truncate max-w-[165px]" title={tr.chain_name || ''}>
                    {tr.chain_name || tr.source}
                  </span>
                  <span className="font-mono tabular-nums">{formatTimeFr(tr.created_at)}</span>
                </div>
              </button>
            );
          })}
        </div>
      </aside>

      {/* Colonne droite : visualisation graphique de la chaîne, temps par modèle & échanges inter-modèles */}
      {activeTrace && (
        <section className="flex flex-1 min-w-0 flex-col overflow-y-auto bg-surface-container-lowest">
          {/* 1. Bandeau récapitulatif : Prompt + Chaîne + Métriques */}
          <div className="shrink-0 border-b border-outline-variant bg-surface-container-low/40 px-4 py-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span
                  className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[10px] font-semibold ${
                    routeTypeMeta(activeTrace.route_type).cls
                  }`}
                >
                  <GitBranch className="h-3 w-3" />
                  {activeTrace.chain_name || routeTypeMeta(activeTrace.route_type).label}
                </span>
                {activeTrace.tier_id && (
                  <span className="rounded border border-outline-variant bg-surface-container px-1.5 py-0.5 font-mono text-[10px] font-semibold text-on-surface-variant">
                    {activeTrace.tier_id}
                  </span>
                )}
                <span
                  className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                    activeTrace.status === 'completed'
                      ? 'border-success/30 bg-success/10 text-success'
                      : 'border-error/30 bg-error/10 text-error'
                  }`}
                >
                  {activeTrace.status === 'completed' ? (
                    <CheckCircle2 className="h-3 w-3" />
                  ) : (
                    <AlertCircle className="h-3 w-3" />
                  )}
                  {activeTrace.status === 'completed' ? 'Terminé' : 'Erreur'}
                </span>
              </div>

              <div className="flex items-center gap-3 font-mono text-[11px] tabular-nums text-on-surface-variant">
                <span className="inline-flex items-center gap-1 font-semibold text-on-surface">
                  <Clock className="h-3.5 w-3.5 text-primary" />
                  {formatDuration(activeTrace.total_latency_ms)}
                </span>
                {activeTrace.total_tokens > 0 && (
                  <span className="inline-flex items-center gap-1">
                    <Zap className="h-3.5 w-3.5 text-amber-400" />
                    {activeTrace.total_tokens} tok
                  </span>
                )}
                <span className="inline-flex items-center gap-1">
                  <Layers className="h-3.5 w-3.5 text-secondary" />
                  {activeTrace.models_used.length || steps.length} modèle
                  {(activeTrace.models_used.length || steps.length) > 1 ? 's' : ''}
                </span>
              </div>
            </div>

            {/* Prompt initial */}
            <div className="mt-2.5 rounded-lg border border-outline-variant/70 bg-surface-container-lowest px-3 py-2">
              <div className="mb-1 flex items-center justify-between text-[10px] font-semibold uppercase tracking-wider text-on-surface-variant">
                <span className="inline-flex items-center gap-1">
                  <User className="h-3 w-3 text-primary" />
                  Prompt envoyé ({activeTrace.actor_email})
                </span>
                <span className="font-mono normal-case">{formatTimeFr(activeTrace.created_at)}</span>
              </div>
              <p className="max-h-20 overflow-y-auto whitespace-pre-wrap text-xs text-on-surface">
                {activeTrace.prompt_text}
              </p>
            </div>
          </div>

          {/* 2. Barre graphique de répartition du temps entre modèles (Timeline) */}
          {steps.length > 0 && (
            <div className="shrink-0 border-b border-outline-variant/70 px-4 py-2.5">
              <div className="mb-1.5 flex items-center justify-between text-[10px] font-semibold uppercase tracking-wider text-on-surface-variant">
                <span>Répartition graphique du temps par modèle</span>
                <span className="font-mono normal-case">
                  Total : {formatDuration(activeTrace.total_latency_ms)}
                </span>
              </div>
              <div className="flex h-4 w-full overflow-hidden rounded-full bg-surface-container-high p-0.5 gap-0.5">
                {steps.map((st, i) => {
                  const style = getRoleStyle(st.role);
                  const rawPct =
                    sumStepsMs > 0
                      ? ((st.latency_ms || 0) / sumStepsMs) * 100
                      : 100 / steps.length;
                  const widthPct = Math.max(6, rawPct);
                  const isSel = i === safeStepIdx;
                  return (
                    <button
                      key={`${st.node_id}-${i}`}
                      type="button"
                      onClick={() => {
                        setSelectedStepIdx(i);
                        setMessageMode('step');
                      }}
                      title={`${st.label} (${st.model || st.role}) : ${formatDuration(st.latency_ms)} (${Math.round(rawPct)} %)`}
                      style={{ width: `${widthPct}%` }}
                      className={`h-full rounded-full transition-all ${style.bar} ${
                        isSel
                          ? 'ring-2 ring-white/80 brightness-110'
                          : 'opacity-80 hover:opacity-100'
                      }`}
                    />
                  );
                })}
              </div>
              <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1">
                {steps.map((st, i) => {
                  const style = getRoleStyle(st.role);
                  const pct =
                    sumStepsMs > 0
                      ? Math.round(((st.latency_ms || 0) / sumStepsMs) * 100)
                      : Math.round(100 / steps.length);
                  return (
                    <button
                      key={`leg-${st.node_id}-${i}`}
                      type="button"
                      onClick={() => {
                        setSelectedStepIdx(i);
                        setMessageMode('step');
                      }}
                      className={`inline-flex items-center gap-1.5 rounded px-1.5 py-0.5 text-[10px] transition ${
                        i === safeStepIdx
                          ? 'bg-surface-container-high font-semibold text-on-surface'
                          : 'text-on-surface-variant hover:text-on-surface'
                      }`}
                    >
                      <span className={`h-2 w-2 rounded-full ${style.dot}`} />
                      <span>{st.label}</span>
                      <span className="font-mono text-[9px] text-on-surface-variant">
                        {formatDuration(st.latency_ms)} ({pct}%)
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {/* 3. Graphe interactif de la chaîne & des modèles */}
          <div
            className="shrink-0 border-b border-outline-variant px-4 py-4"
            style={{
              backgroundImage:
                'radial-gradient(circle, rgba(148,163,184,0.16) 1px, transparent 1px)',
              backgroundSize: '18px 18px',
            }}
          >
            <div className="mb-2.5 flex items-center justify-between">
              <span className="text-[10px] font-semibold uppercase tracking-wider text-on-surface-variant">
                Graphe d&apos;exécution de la chaîne — cliquez sur un modèle ou un lien pour voir les
                messages intermédiaires
              </span>
            </div>

            <div className="flex items-center gap-1.5 overflow-x-auto pb-2">
              {/* Nœud Départ : Utilisateur */}
              <div className="flex w-[112px] shrink-0 flex-col items-center rounded-xl border border-primary/40 bg-surface-container-lowest/95 p-2.5 text-center shadow-sm">
                <div className="flex h-7 w-7 items-center justify-center rounded-full bg-primary/15 text-primary">
                  <User className="h-3.5 w-3.5" />
                </div>
                <div className="mt-1.5 text-[10px] font-bold text-on-surface">Prompt</div>
                <div className="mt-0.5 font-mono text-[9px] text-on-surface-variant">
                  {activeTrace.prompt_text.length} car.
                </div>
              </div>

              {steps.map((st, idx) => {
                const style = getRoleStyle(st.role);
                const RoleIcon = style.Icon;
                const isSel = idx === safeStepIdx;
                const pctOfTotal = Math.min(
                  100,
                  Math.round(((st.latency_ms || 0) / timelineDenom) * 100),
                );
                const prevHandoff =
                  idx === 0
                    ? 'Entrée'
                    : steps[idx - 1]?.handoff_label || 'Message intermédiaire';

                return (
                  <React.Fragment key={`${st.node_id}-${idx}`}>
                    {/* Flèche graphique inter-modèles cliquable */}
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedStepIdx(idx);
                        setMessageMode('step');
                      }}
                      title={`Voir le message transmis à ${st.label}`}
                      className="group flex shrink-0 flex-col items-center gap-1 px-0.5"
                    >
                      <span
                        className={`max-w-[110px] truncate rounded-full border px-1.5 py-0.5 text-[9px] font-medium transition ${
                          isSel
                            ? 'border-primary bg-primary/15 text-primary'
                            : 'border-outline-variant bg-surface-container-lowest text-on-surface-variant group-hover:border-primary/60 group-hover:text-on-surface'
                        }`}
                      >
                        {prevHandoff}
                      </span>
                      <div className="flex items-center">
                        <div
                          className={`h-0.5 w-7 rounded-full transition ${
                            isSel ? 'bg-primary' : 'bg-outline-variant group-hover:bg-primary/60'
                          }`}
                        />
                        <ArrowRight
                          className={`-ml-1 h-3.5 w-3.5 transition ${
                            isSel
                              ? 'text-primary'
                              : 'text-outline-variant group-hover:text-primary/70'
                          }`}
                        />
                      </div>
                    </button>

                    {/* Carte graphique du modèle / étape */}
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedStepIdx(idx);
                        setMessageMode('step');
                      }}
                      className={`group relative flex w-[196px] shrink-0 flex-col rounded-xl border bg-surface-container-lowest/95 p-2.5 text-left shadow-sm transition ${
                        isSel
                          ? `${style.border} ring-2 ring-primary/40 shadow-md`
                          : 'border-outline-variant hover:border-primary/50'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-1.5">
                        <span
                          className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[9px] font-semibold ${style.badge}`}
                        >
                          <RoleIcon className="h-2.5 w-2.5" />
                          {style.label}
                        </span>
                        <span
                          className={`h-2 w-2 rounded-full ${
                            st.status === 'error' ? 'bg-error' : 'bg-success'
                          }`}
                        />
                      </div>

                      <div
                        className="mt-1.5 truncate text-xs font-bold text-on-surface"
                        title={st.label}
                      >
                        {idx + 1}. {st.label}
                      </div>

                      <div
                        className="mt-0.5 truncate rounded bg-surface-container px-1.5 py-0.5 font-mono text-[10px] text-on-surface-variant"
                        title={st.model || '—'}
                      >
                        {st.model || 'modèle interne'}
                      </div>

                      {/* Temps + débit */}
                      <div className="mt-2 flex items-center justify-between font-mono text-[10px] tabular-nums">
                        <span className="font-semibold text-on-surface">
                          {formatDuration(st.latency_ms)}
                        </span>
                        <span className="text-[9px] text-on-surface-variant">
                          {st.tokens_per_sec > 0
                            ? `${st.tokens_per_sec} tok/s`
                            : st.tokens_out > 0
                              ? `${st.tokens_out} tok`
                              : `${pctOfTotal}%`}
                        </span>
                      </div>
                      <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-surface-container-high">
                        <div
                          className={`h-full rounded-full ${style.bar}`}
                          style={{ width: `${Math.max(8, pctOfTotal)}%` }}
                        />
                      </div>
                    </button>
                  </React.Fragment>
                );
              })}

              {/* Flèche vers Réponse finale */}
              <div className="flex shrink-0 flex-col items-center gap-1 px-0.5">
                <span className="rounded-full border border-success/40 bg-success/10 px-1.5 py-0.5 text-[9px] font-medium text-success">
                  Sortie
                </span>
                <div className="flex items-center">
                  <div className="h-0.5 w-6 rounded-full bg-success/50" />
                  <ArrowRight className="-ml-1 h-3.5 w-3.5 text-success" />
                </div>
              </div>

              {/* Nœud Arrivée : Réponse finale */}
              <div className="flex w-[118px] shrink-0 flex-col items-center rounded-xl border border-success/40 bg-surface-container-lowest/95 p-2.5 text-center shadow-sm">
                <div className="flex h-7 w-7 items-center justify-center rounded-full bg-success/15 text-success">
                  <Send className="h-3.5 w-3.5" />
                </div>
                <div className="mt-1.5 text-[10px] font-bold text-on-surface">Réponse</div>
                <div className="mt-0.5 font-mono text-[9px] text-on-surface-variant">
                  {(activeTrace.final_output || '').length} car.
                </div>
              </div>
            </div>
          </div>

          {/* 4. Inspecteur des messages intermédiaires entre modèles */}
          <div className="flex flex-1 flex-col p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <MessageSquare className="h-4 w-4 text-primary" />
                <h3 className="text-xs font-bold text-on-surface">
                  Messages intermédiaires entre les modèles
                </h3>
                {activeStep && messageMode === 'step' && (
                  <span className="rounded-full border border-outline-variant bg-surface-container px-2 py-0.5 font-mono text-[10px] text-on-surface-variant">
                    Étape {safeStepIdx + 1}/{steps.length} · {activeStep.label}
                  </span>
                )}
              </div>

              <div className="inline-flex rounded-lg border border-outline-variant bg-surface-container-low p-0.5 text-[10px] font-medium">
                <button
                  type="button"
                  onClick={() => setMessageMode('step')}
                  className={`rounded-md px-2.5 py-1 transition ${
                    messageMode === 'step'
                      ? 'bg-primary text-on-primary shadow-sm'
                      : 'text-on-surface-variant hover:text-on-surface'
                  }`}
                >
                  Étape sélectionnée
                </button>
                <button
                  type="button"
                  onClick={() => setMessageMode('thread')}
                  className={`rounded-md px-2.5 py-1 transition ${
                    messageMode === 'thread'
                      ? 'bg-primary text-on-primary shadow-sm'
                      : 'text-on-surface-variant hover:text-on-surface'
                  }`}
                >
                  Fil complet ({steps.length})
                </button>
              </div>
            </div>

            {messageMode === 'step' && activeStep ? (
              <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                {/* Entrée reçue par le modèle */}
                <div className="flex flex-col rounded-xl border border-outline-variant bg-surface-container-low/40 overflow-hidden">
                  <div className="flex items-center justify-between border-b border-outline-variant/60 bg-surface-container-low px-3 py-2">
                    <div className="flex items-center gap-1.5 text-[11px] font-semibold text-on-surface">
                      <span className="h-2 w-2 rounded-full bg-sky-400" />
                      <span>
                        Entrée reçue{' '}
                        <span className="font-normal text-on-surface-variant">
                          (depuis {safeStepIdx === 0 ? 'Utilisateur' : steps[safeStepIdx - 1]?.label})
                        </span>
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() => handleCopy(`in-${safeStepIdx}`, activeStep.input_message || '')}
                      className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-on-surface-variant hover:bg-surface-container hover:text-on-surface"
                    >
                      {copiedKey === `in-${safeStepIdx}` ? (
                        <Check className="h-3 w-3 text-success" />
                      ) : (
                        <Copy className="h-3 w-3" />
                      )}
                      Copier
                    </button>
                  </div>
                  <pre className="max-h-60 overflow-y-auto whitespace-pre-wrap break-words p-3 font-mono text-[11px] leading-relaxed text-on-surface">
                    {activeStep.input_message || '—'}
                  </pre>
                </div>

                {/* Sortie produite / transmise au modèle suivant */}
                <div className="flex flex-col rounded-xl border border-outline-variant bg-surface-container-low/40 overflow-hidden">
                  <div className="flex items-center justify-between border-b border-outline-variant/60 bg-surface-container-low px-3 py-2">
                    <div className="flex items-center gap-1.5 text-[11px] font-semibold text-on-surface">
                      <span
                        className={`h-2 w-2 rounded-full ${
                          activeStep.status === 'error' ? 'bg-error' : 'bg-emerald-400'
                        }`}
                      />
                      <span>
                        Message produit{' '}
                        <span className="font-normal text-on-surface-variant">
                          (vers{' '}
                          {safeStepIdx < steps.length - 1
                            ? steps[safeStepIdx + 1]?.label
                            : 'Réponse finale'}
                          )
                        </span>
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() =>
                        handleCopy(
                          `out-${safeStepIdx}`,
                          activeStep.output_message || activeStep.error || '',
                        )
                      }
                      className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-on-surface-variant hover:bg-surface-container hover:text-on-surface"
                    >
                      {copiedKey === `out-${safeStepIdx}` ? (
                        <Check className="h-3 w-3 text-success" />
                      ) : (
                        <Copy className="h-3 w-3" />
                      )}
                      Copier
                    </button>
                  </div>
                  <pre className="max-h-60 overflow-y-auto whitespace-pre-wrap break-words p-3 font-mono text-[11px] leading-relaxed text-on-surface">
                    {activeStep.output_message || activeStep.error || '—'}
                  </pre>
                </div>
              </div>
            ) : (
              /* Fil chronologique complet des échanges inter-modèles */
              <div className="space-y-3">
                {steps.map((st, idx) => {
                  const style = getRoleStyle(st.role);
                  const RoleIcon = style.Icon;
                  const targetLabel =
                    idx < steps.length - 1 ? steps[idx + 1]?.label : 'Réponse finale utilisateur';
                  return (
                    <div
                      key={`thread-${st.node_id}-${idx}`}
                      className="relative rounded-xl border border-outline-variant bg-surface-container-low/40 p-3"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-outline-variant/50">
                        <div className="flex flex-wrap items-center gap-2">
                          <span
                            className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] font-semibold ${style.badge}`}
                          >
                            <RoleIcon className="h-3 w-3" />
                            {idx + 1}. {st.label}
                          </span>
                          <span className="font-mono text-[10px] text-on-surface-variant">
                            {st.model || st.role}
                          </span>
                          <span className="inline-flex items-center gap-1 text-[10px] text-on-surface-variant">
                            <ArrowRight className="h-3 w-3 text-primary" />
                            <span>{targetLabel}</span>
                          </span>
                        </div>
                        <div className="flex items-center gap-2 font-mono text-[10px] text-on-surface-variant">
                          <span className="font-semibold text-on-surface">
                            {formatDuration(st.latency_ms)}
                          </span>
                          {st.tokens_out > 0 && <span>{st.tokens_out} tok</span>}
                        </div>
                      </div>
                      <pre className="mt-2 max-h-44 overflow-y-auto whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-on-surface">
                        {st.output_message || st.error || '—'}
                      </pre>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </section>
      )}
    </div>
  );
};
