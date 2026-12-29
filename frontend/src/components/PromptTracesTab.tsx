import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  ArrowRight,
  Bot,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  Cpu,
  Database,
  GitBranch,
  Globe,
  Loader2,
  MessageSquare,
  Send,
  Sparkles,
  User,
  Wrench,
  X,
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

interface ConnectionPopupState {
  fromLabel: string;
  fromModel?: string;
  toLabel: string;
  toModel?: string;
  handoffLabel?: string;
  latencyMs?: number;
  tokensOut?: number;
  primaryTitle: string;
  primaryMessage: string;
  secondaryTitle?: string;
  secondaryMessage?: string;
}

function formatDuration(ms: number): string {
  if (!ms || ms < 0) return '0 ms';
  if (ms < 1000) return `${ms} ms`;
  return `${(ms / 1000).toFixed(ms >= 10000 ? 1 : 2).replace('.', ',')} s`;
}

function routeTypeMeta(routeType: string): { label: string; cls: string } {
  switch (routeType) {
    case 'dynamic_plan':
      return {
        label: 'Tableau Autonome',
        cls: 'border-fuchsia-500/40 bg-fuchsia-500/15 text-fuchsia-300',
      };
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
        border: 'border-violet-500/45',
        bar: 'bg-violet-500',
        dot: 'bg-violet-400',
        label: 'Orchestrateur',
        Icon: Sparkles,
      };
    case 'rag':
      return {
        badge: 'bg-cyan-500/15 text-cyan-300 border-cyan-500/40',
        border: 'border-cyan-500/45',
        bar: 'bg-cyan-500',
        dot: 'bg-cyan-400',
        label: 'RAG / Archives',
        Icon: Database,
      };
    case 'web_search':
      return {
        badge: 'bg-sky-500/15 text-sky-300 border-sky-500/40',
        border: 'border-sky-500/45',
        bar: 'bg-sky-500',
        dot: 'bg-sky-400',
        label: 'Web Live',
        Icon: Globe,
      };
    case 'tool':
      return {
        badge: 'bg-amber-500/15 text-amber-300 border-amber-500/40',
        border: 'border-amber-500/45',
        bar: 'bg-amber-500',
        dot: 'bg-amber-400',
        label: 'Outil',
        Icon: Wrench,
      };
    case 'chef':
      return {
        badge: 'bg-indigo-500/15 text-indigo-300 border-indigo-500/40',
        border: 'border-indigo-500/45',
        bar: 'bg-indigo-500',
        dot: 'bg-indigo-400',
        label: 'Chef',
        Icon: Bot,
      };
    default:
      return {
        badge: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40',
        border: 'border-emerald-500/45',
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
  const [popup, setPopup] = useState<ConnectionPopupState | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  // Escape ferme uniquement le pop-up de connexion s'il est ouvert
  useEffect(() => {
    if (!popup) return;
    const onKeyCapture = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopImmediatePropagation();
        e.preventDefault();
        setPopup(null);
      }
    };
    window.addEventListener('keydown', onKeyCapture, true);
    return () => window.removeEventListener('keydown', onKeyCapture, true);
  }, [popup]);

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
            pour voir apparaître chaque prompt, son graphe de modèles et les temps associés.
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="relative flex-1 overflow-y-auto bg-surface-container-lowest p-4">
      {/* Zone unique : liste verticale des prompts avec graphe + temps en dessous */}
      <div className="space-y-4">
        {filtered.map((tr) => {
          const steps = tr.steps || [];
          const rtMeta = routeTypeMeta(tr.route_type);
          const sumStepsMs = steps.reduce((acc, s) => acc + Math.max(0, s.latency_ms || 0), 0);
          const timelineDenom = Math.max(1, sumStepsMs, tr.total_latency_ms || 0);
          const isRunning = tr.status === 'running';
          const isOk = tr.status === 'completed';

          return (
            <article
              key={tr.id}
              className={`overflow-hidden rounded-xl border shadow-sm transition ${
                isRunning
                  ? 'border-primary/60 bg-primary/5 ring-1 ring-primary/25'
                  : 'border-outline-variant bg-surface-container-low/25'
              }`}
            >
              {/* En-tête compact du prompt */}
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-outline-variant/70 bg-surface-container-low/60 px-4 py-2.5">
                <div className="flex min-w-0 flex-1 items-center gap-2.5">
                  <span
                    className={`inline-flex shrink-0 items-center gap-1 rounded-md border px-2 py-0.5 text-[10px] font-semibold ${rtMeta.cls}`}
                  >
                    <GitBranch className="h-3 w-3" />
                    {tr.chain_name || rtMeta.label}
                  </span>
                  <p
                    className="min-w-0 flex-1 truncate text-xs font-semibold text-on-surface"
                    title={tr.prompt_text}
                  >
                    {tr.prompt_text || '(Prompt vide)'}
                  </p>
                  {(() => {
                    const toolSteps = steps.filter((s) => s.role === 'tool' && (s.label.startsWith('Outil :') || s.label.startsWith('Résultat :')));
                    if (toolSteps.length === 0) return null;
                    return (
                      <div className="flex shrink-0 flex-wrap items-center gap-1">
                        {toolSteps.slice(0, 3).map((ts, ti) => (
                          <span
                            key={`tp-${tr.id}-${ti}`}
                            className="inline-flex items-center gap-1 rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[9.5px] font-semibold text-amber-300"
                          >
                            <Wrench className="h-2.5 w-2.5" />
                            {ts.label.replace(/^Outil\s*:\s*/, '').replace(/^Résultat\s*:\s*/, '↩ ')}
                          </span>
                        ))}
                        {toolSteps.length > 3 && (
                          <span className="font-mono text-[9.5px] text-amber-300">
                            +{toolSteps.length - 3}
                          </span>
                        )}
                      </div>
                    );
                  })()}
                </div>

                <div className="flex shrink-0 items-center gap-2.5 font-mono text-[10px] tabular-nums text-on-surface-variant">
                  {tr.tier_id && (
                    <span className="rounded border border-outline-variant bg-surface-container px-1.5 py-0.5 font-semibold">
                      {tr.tier_id}
                    </span>
                  )}
                  <span className="inline-flex items-center gap-1 font-semibold text-on-surface">
                    <Clock className="h-3 w-3 text-primary" />
                    {formatDuration(tr.total_latency_ms)}
                  </span>
                  {tr.total_tokens > 0 && (
                    <span className="inline-flex items-center gap-0.5">
                      <Zap className="h-3 w-3 text-amber-400" />
                      {tr.total_tokens} tok
                    </span>
                  )}
                  <span
                    className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-sans text-[10px] font-semibold ${
                      isRunning
                        ? 'border-primary/40 bg-primary/15 text-primary'
                        : isOk
                          ? 'border-success/30 bg-success/10 text-success'
                          : 'border-error/30 bg-error/10 text-error'
                    }`}
                  >
                    {isRunning ? (
                      <Loader2 className="h-2.5 w-2.5 animate-spin" />
                    ) : isOk ? (
                      <CheckCircle2 className="h-2.5 w-2.5" />
                    ) : (
                      <AlertCircle className="h-2.5 w-2.5" />
                    )}
                    {isRunning ? 'En cours…' : isOk ? 'OK' : 'Erreur'}
                  </span>
                  <span>{formatTimeFr(tr.created_at)}</span>
                </div>
              </div>

              {/* Graphe de la chaîne : cliquez sur les connexions pour voir les prompts en pop-up */}
              <div
                className="px-4 py-3.5"
                style={{
                  backgroundImage:
                    'radial-gradient(circle, rgba(148,163,184,0.16) 1px, transparent 1px)',
                  backgroundSize: '18px 18px',
                }}
              >
                <div className="overflow-x-auto pb-1">
                  <div className="mx-auto flex w-max items-center justify-center gap-1">
                    {/* Nœud Départ : Prompt */}
                    <button
                      type="button"
                      onClick={() =>
                        setPopup({
                          fromLabel: `Utilisateur (${tr.actor_email})`,
                          toLabel: steps[0]?.label || 'Nexus',
                          toModel: steps[0]?.model,
                          handoffLabel: 'Prompt initial',
                          primaryTitle: 'Prompt envoyé par l’utilisateur',
                          primaryMessage: tr.prompt_text || '—',
                        })
                      }
                      title="Cliquer pour lire le prompt complet"
                      className="flex w-[80px] shrink-0 flex-col items-center rounded-lg border border-primary/40 bg-surface-container-lowest/95 p-2 text-center shadow-sm transition hover:border-primary hover:shadow"
                    >
                      <div className="flex h-6 w-6 items-center justify-center rounded-full bg-primary/15 text-primary">
                        <User className="h-3 w-3" />
                      </div>
                      <div className="mt-1 text-[10px] font-bold text-on-surface">Prompt</div>
                      <div className="font-mono text-[9px] text-on-surface-variant">
                        {tr.prompt_text.length} car.
                      </div>
                    </button>

                  {steps.map((st, idx) => {
                    const style = getRoleStyle(st.role);
                    const RoleIcon = style.Icon;
                    const pctOfTotal = Math.min(
                      100,
                      Math.round(((st.latency_ms || 0) / timelineDenom) * 100),
                    );
                    const prevStep = idx > 0 ? steps[idx - 1] : null;
                    const connLabel =
                      idx === 0
                        ? 'Prompt'
                        : prevStep?.handoff_label || 'Message';

                    const openIncomingConnection = () => {
                      if (idx === 0) {
                        setPopup({
                          fromLabel: `Utilisateur (${tr.actor_email})`,
                          toLabel: st.label,
                          toModel: st.model,
                          handoffLabel: 'Prompt envoyé',
                          primaryTitle: `Message transmis à ${st.label}`,
                          primaryMessage: st.input_message || tr.prompt_text || '—',
                        });
                      } else if (prevStep) {
                        const prevOut = prevStep.output_message || prevStep.error || '—';
                        const nextIn = st.input_message || '';
                        const hasDifferentInput =
                          Boolean(nextIn.trim()) && nextIn.trim() !== prevOut.trim();
                        setPopup({
                          fromLabel: prevStep.label,
                          fromModel: prevStep.model,
                          toLabel: st.label,
                          toModel: st.model,
                          handoffLabel: prevStep.handoff_label || 'Échange intermédiaire',
                          latencyMs: prevStep.latency_ms,
                          tokensOut: prevStep.tokens_out,
                          primaryTitle: `Message produit par ${prevStep.label}`,
                          primaryMessage: prevOut,
                          secondaryTitle: hasDifferentInput
                            ? `Contexte complet reçu par ${st.label}`
                            : undefined,
                          secondaryMessage: hasDifferentInput ? nextIn : undefined,
                        });
                      }
                    };

                    const openStepDetails = () => {
                      setPopup({
                        fromLabel: prevStep ? prevStep.label : `Utilisateur (${tr.actor_email})`,
                        fromModel: prevStep?.model,
                        toLabel: st.label,
                        toModel: st.model,
                        handoffLabel: st.handoff_label || style.label,
                        latencyMs: st.latency_ms,
                        tokensOut: st.tokens_out,
                        primaryTitle: `Entrée reçue par ${st.label}`,
                        primaryMessage: st.input_message || tr.prompt_text || '—',
                        secondaryTitle: `Sortie produite par ${st.label}`,
                        secondaryMessage: st.output_message || st.error || '—',
                      });
                    };

                    return (
                      <React.Fragment key={`${tr.id}-${st.node_id}-${idx}`}>
                        {/* Connexion cliquable → pop-up du prompt / message intermédiaire */}
                        <button
                          type="button"
                          onClick={openIncomingConnection}
                          title={`Cliquer pour voir le message transmis vers ${st.label}`}
                          className="group flex shrink-0 flex-col items-center gap-0.5 px-0.5"
                        >
                          <span className="inline-flex max-w-[82px] items-center gap-1 truncate rounded-full border border-primary/40 bg-surface-container-lowest px-1.5 py-0.5 text-[9px] font-semibold text-primary shadow-sm transition group-hover:bg-primary group-hover:text-on-primary">
                            <MessageSquare className="h-2.5 w-2.5 shrink-0" />
                            <span className="truncate">{connLabel}</span>
                          </span>
                          <div className="flex items-center">
                            <div className="h-0.5 w-4 rounded-full bg-primary/50 transition group-hover:bg-primary" />
                            <ArrowRight className="-ml-1 h-3 w-3 text-primary/70 transition group-hover:text-primary" />
                          </div>
                        </button>

                        {/* Carte du modèle */}
                        <button
                          type="button"
                          onClick={openStepDetails}
                          title={`Cliquer pour voir l'entrée et la sortie de ${st.label}`}
                          className={`flex w-[150px] shrink-0 flex-col rounded-lg border bg-surface-container-lowest/95 p-2 text-left shadow-sm transition hover:ring-2 hover:ring-primary/40 ${
                            st.status === 'running'
                              ? 'border-primary ring-2 ring-primary/35 shadow-md'
                              : style.border
                          }`}
                        >
                          <div className="flex items-center justify-between gap-1">
                            <span
                              className={`inline-flex items-center gap-1 rounded border px-1 py-0.5 text-[8.5px] font-semibold ${style.badge}`}
                            >
                              <RoleIcon className="h-2.5 w-2.5" />
                              {style.label}
                            </span>
                            {st.status === 'running' ? (
                              <Loader2 className="h-3 w-3 animate-spin text-primary" />
                            ) : (
                              <span
                                className={`h-1.5 w-1.5 rounded-full ${
                                  st.status === 'error' ? 'bg-error' : 'bg-success'
                                }`}
                              />
                            )}
                          </div>

                          <div
                            className="mt-1 truncate text-[11px] font-bold text-on-surface"
                            title={st.label}
                          >
                            {idx + 1}. {st.label}
                          </div>

                          <div
                            className="mt-0.5 truncate rounded bg-surface-container px-1 py-0.5 font-mono text-[9.5px] text-on-surface-variant"
                            title={st.model || '—'}
                          >
                            {st.role === 'tool' && st.label.startsWith('Outil :')
                              ? st.input_message.replace(/\s+/g, ' ').slice(0, 28) || 'outil'
                              : st.model || 'modèle interne'}
                          </div>

                          <div className="mt-1.5 flex items-center justify-between font-mono text-[9.5px] tabular-nums">
                            <span className="font-semibold text-on-surface">
                              {formatDuration(st.latency_ms)}
                            </span>
                            <span className="text-[8.5px] text-on-surface-variant">
                              {st.tokens_per_sec > 0
                                ? `${st.tokens_per_sec} tok/s`
                                : st.tokens_out > 0
                                  ? `${st.tokens_out} tok`
                                  : `${pctOfTotal}%`}
                            </span>
                          </div>
                        </button>
                      </React.Fragment>
                    );
                  })}

                  {/* Connexion finale cliquable → pop-up de la réponse finale */}
                  <button
                    type="button"
                    onClick={() => {
                      const lastStep = steps[steps.length - 1];
                      setPopup({
                        fromLabel: lastStep?.label || 'Nexus',
                        fromModel: lastStep?.model,
                        toLabel: 'Réponse finale',
                        handoffLabel: 'Sortie finale',
                        latencyMs: lastStep?.latency_ms,
                        tokensOut: lastStep?.tokens_out,
                        primaryTitle: 'Réponse finale renvoyée à l’utilisateur',
                        primaryMessage: tr.final_output || lastStep?.output_message || '—',
                      });
                    }}
                    title="Cliquer pour voir la réponse finale"
                    className="group flex shrink-0 flex-col items-center gap-0.5 px-0.5"
                  >
                    <span className="inline-flex items-center gap-1 rounded-full border border-success/40 bg-success/10 px-1.5 py-0.5 text-[9px] font-semibold text-success transition group-hover:bg-success group-hover:text-white">
                      <MessageSquare className="h-2.5 w-2.5" />
                      Sortie
                    </span>
                    <div className="flex items-center">
                      <div className="h-0.5 w-4 rounded-full bg-success/50 transition group-hover:bg-success" />
                      <ArrowRight className="-ml-1 h-3 w-3 text-success" />
                    </div>
                  </button>

                  {/* Nœud Arrivée : Réponse */}
                  <button
                    type="button"
                    onClick={() => {
                      const lastStep = steps[steps.length - 1];
                      setPopup({
                        fromLabel: lastStep?.label || 'Nexus',
                        fromModel: lastStep?.model,
                        toLabel: 'Réponse finale',
                        handoffLabel: 'Sortie finale',
                        primaryTitle: 'Réponse finale renvoyée à l’utilisateur',
                        primaryMessage: tr.final_output || lastStep?.output_message || '—',
                      });
                    }}
                    title="Cliquer pour lire la réponse finale"
                    className={`flex w-[80px] shrink-0 flex-col items-center rounded-lg border bg-surface-container-lowest/95 p-2 text-center shadow-sm transition ${
                      isRunning
                        ? 'border-dashed border-primary/50 opacity-80'
                        : 'border-success/40 hover:border-success hover:shadow'
                    }`}
                  >
                    <div
                      className={`flex h-6 w-6 items-center justify-center rounded-full ${
                        isRunning
                          ? 'bg-primary/15 text-primary'
                          : 'bg-success/15 text-success'
                      }`}
                    >
                      {isRunning ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : (
                        <Send className="h-3 w-3" />
                      )}
                    </div>
                    <div className="mt-1 text-[10px] font-bold text-on-surface">
                      {isRunning ? 'En cours' : 'Réponse'}
                    </div>
                    <div className="font-mono text-[9px] text-on-surface-variant">
                      {isRunning ? '…' : `${(tr.final_output || '').length} car.`}
                    </div>
                  </button>
                  </div>
                </div>
              </div>

              {/* Temps en dessous du graphe (barre proportionnelle + légende des temps) */}
              {steps.length > 0 && (
                <div className="border-t border-outline-variant/60 bg-surface-container-low/40 px-4 py-2.5">
                  <div className="flex h-2.5 w-full overflow-hidden rounded-full bg-surface-container-high p-0.5 gap-0.5">
                    {steps.map((st, i) => {
                      const style = getRoleStyle(st.role);
                      const rawPct =
                        sumStepsMs > 0
                          ? ((st.latency_ms || 0) / sumStepsMs) * 100
                          : 100 / steps.length;
                      return (
                        <div
                          key={`bar-${tr.id}-${i}`}
                          title={`${st.label} (${st.model || st.role}) : ${formatDuration(st.latency_ms)} (${Math.round(rawPct)} %)`}
                          style={{ width: `${Math.max(6, rawPct)}%` }}
                          className={`h-full rounded-full ${style.bar} ${
                            st.status === 'running' ? 'animate-pulse' : ''
                          }`}
                        />
                      );
                    })}
                  </div>
                  <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-x-3.5 gap-y-1">
                      {steps.map((st, i) => {
                        const style = getRoleStyle(st.role);
                        const pct =
                          sumStepsMs > 0
                            ? Math.round(((st.latency_ms || 0) / sumStepsMs) * 100)
                            : Math.round(100 / steps.length);
                        return (
                          <span
                            key={`tm-${tr.id}-${i}`}
                            className="inline-flex items-center gap-1.5 text-[10px] text-on-surface-variant"
                          >
                            <span className={`h-2 w-2 rounded-full ${style.dot}`} />
                            <span className="font-medium text-on-surface">{st.label}</span>
                            {st.model && (
                              <span className="font-mono text-[9px] text-on-surface-variant/80">
                                ({st.model})
                              </span>
                            )}
                            <span className="font-mono font-semibold text-on-surface">
                              {formatDuration(st.latency_ms)}
                            </span>
                            <span className="font-mono text-[9px]">({pct}%)</span>
                          </span>
                        );
                      })}
                    </div>
                    <span className="font-mono text-[10px] font-semibold text-on-surface">
                      Total : {formatDuration(tr.total_latency_ms)}
                    </span>
                  </div>
                </div>
              )}
            </article>
          );
        })}
      </div>

      {/* Pop-up des prompts / messages intermédiaires au clic sur une connexion */}
      {popup && (
        <div
          role="dialog"
          aria-modal="true"
          onClick={() => setPopup(null)}
          className="fixed inset-0 z-[60] flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="flex max-h-[80vh] w-full max-w-3xl flex-col overflow-hidden rounded-xl border border-outline-variant bg-surface-container-lowest text-on-surface shadow-2xl"
          >
            {/* En-tête du pop-up de connexion */}
            <div className="flex shrink-0 items-center justify-between gap-3 border-b border-outline-variant bg-surface-container-low/80 px-4 py-3">
              <div className="flex min-w-0 flex-wrap items-center gap-2">
                <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-primary/30 bg-primary/10 text-primary">
                  <MessageSquare className="h-3.5 w-3.5" />
                </div>
                <div className="flex flex-wrap items-center gap-1.5 text-xs font-bold text-on-surface">
                  <span>{popup.fromLabel}</span>
                  {popup.fromModel && (
                    <span className="rounded bg-surface-container px-1.5 py-0.5 font-mono text-[10px] font-normal text-on-surface-variant">
                      {popup.fromModel}
                    </span>
                  )}
                  <ArrowRight className="h-3.5 w-3.5 text-primary" />
                  <span>{popup.toLabel}</span>
                  {popup.toModel && (
                    <span className="rounded bg-surface-container px-1.5 py-0.5 font-mono text-[10px] font-normal text-on-surface-variant">
                      {popup.toModel}
                    </span>
                  )}
                </div>
              </div>

              <div className="flex shrink-0 items-center gap-2">
                {typeof popup.latencyMs === 'number' && popup.latencyMs > 0 && (
                  <span className="rounded border border-outline-variant bg-surface-container px-1.5 py-0.5 font-mono text-[10px] text-on-surface-variant">
                    {formatDuration(popup.latencyMs)}
                  </span>
                )}
                <button
                  type="button"
                  onClick={() => setPopup(null)}
                  aria-label="Fermer"
                  className="inline-flex h-7 w-7 items-center justify-center rounded-md text-on-surface-variant transition hover:bg-surface-container hover:text-on-surface"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
            </div>

            {/* Contenu des messages échangés */}
            <div className="flex-1 space-y-3 overflow-y-auto p-4">
              <div className="overflow-hidden rounded-xl border border-outline-variant bg-surface-container-low/40">
                <div className="flex items-center justify-between border-b border-outline-variant/60 bg-surface-container-low px-3 py-2">
                  <span className="text-[11px] font-semibold text-on-surface">
                    {popup.primaryTitle}
                  </span>
                  <button
                    type="button"
                    onClick={() => handleCopy('primary', popup.primaryMessage)}
                    className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-on-surface-variant hover:bg-surface-container hover:text-on-surface"
                  >
                    {copiedKey === 'primary' ? (
                      <Check className="h-3 w-3 text-success" />
                    ) : (
                      <Copy className="h-3 w-3" />
                    )}
                    Copier
                  </button>
                </div>
                <pre className="max-h-72 overflow-y-auto whitespace-pre-wrap break-words p-3 font-mono text-[11px] leading-relaxed text-on-surface">
                  {popup.primaryMessage}
                </pre>
              </div>

              {popup.secondaryTitle && popup.secondaryMessage && (
                <div className="overflow-hidden rounded-xl border border-outline-variant bg-surface-container-low/40">
                  <div className="flex items-center justify-between border-b border-outline-variant/60 bg-surface-container-low px-3 py-2">
                    <span className="text-[11px] font-semibold text-on-surface">
                      {popup.secondaryTitle}
                    </span>
                    <button
                      type="button"
                      onClick={() => handleCopy('secondary', popup.secondaryMessage || '')}
                      className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-on-surface-variant hover:bg-surface-container hover:text-on-surface"
                    >
                      {copiedKey === 'secondary' ? (
                        <Check className="h-3 w-3 text-success" />
                      ) : (
                        <Copy className="h-3 w-3" />
                      )}
                      Copier
                    </button>
                  </div>
                  <pre className="max-h-72 overflow-y-auto whitespace-pre-wrap break-words p-3 font-mono text-[11px] leading-relaxed text-on-surface">
                    {popup.secondaryMessage}
                  </pre>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
