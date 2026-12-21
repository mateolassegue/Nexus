import { ChainStatus, ConnectorStatus, NodeTypeKind } from '../types';

export function statusMeta(status: ChainStatus): {
  label: string;
  bg: string;
  text: string;
  border: string;
  dot: string;
} {
  switch (status) {
    case 'operational':
      return {
        label: 'OPÉRATIONNEL',
        bg: 'bg-emerald-50 dark:bg-emerald-950/50',
        text: 'text-emerald-700 dark:text-emerald-300',
        border: 'border-emerald-200 dark:border-emerald-800',
        dot: 'bg-emerald-500',
      };
    case 'degraded':
      return {
        label: 'DÉGRADÉ - LENT',
        bg: 'bg-amber-50 dark:bg-amber-950/50',
        text: 'text-amber-700 dark:text-amber-300',
        border: 'border-amber-300 dark:border-amber-700',
        dot: 'bg-amber-500',
      };
    case 'down':
    default:
      return {
        label: 'EN PANNE',
        bg: 'bg-rose-50 dark:bg-rose-950/50',
        text: 'text-rose-700 dark:text-rose-300',
        border: 'border-rose-300 dark:border-rose-800',
        dot: 'bg-rose-500',
      };
  }
}

export function connectorStatusMeta(status: ConnectorStatus): {
  label: string;
  classes: string;
  dot: string;
} {
  switch (status) {
    case 'online':
      return {
        label: 'En ligne',
        classes: 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/50 dark:text-emerald-300 dark:border-emerald-800',
        dot: 'bg-emerald-500',
      };
    case 'degraded':
      return {
        label: 'Lent',
        classes: 'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-950/50 dark:text-amber-300 dark:border-amber-800',
        dot: 'bg-amber-500',
      };
    case 'error':
      return {
        label: 'En erreur',
        classes: 'bg-rose-50 text-rose-700 border-rose-200 dark:bg-rose-950/50 dark:text-rose-300 dark:border-rose-800',
        dot: 'bg-rose-500',
      };
    default:
      return {
        label: 'Non testé',
        classes: 'bg-slate-100 text-slate-600 border-slate-200 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700',
        dot: 'bg-slate-400',
      };
  }
}

export function nodeTypeLabel(type: NodeTypeKind | string): string {
  switch (type) {
    case 'input_nas':
      return 'Entrée / NAS';
    case 'rag':
      return 'RAG / Qdrant';
    case 'agent':
      return 'Modèle Agent';
    case 'tool':
      return 'Outil / Vérif';
    case 'output':
      return 'Sortie';
    default:
      return 'Bloc';
  }
}

export function connectorTypeLabel(type?: string): string {
  switch (type) {
    case 'llamacpp':
      return 'llama.cpp';
    case 'ollama':
      return 'Ollama';
    case 'mlx':
      return 'MLX';
    case 'vllm':
      return 'vLLM';
    case 'litellm':
      return 'LiteLLM';
    case 'openai_custom':
      return 'OpenAI-compat.';
    case 'qdrant':
      return 'Qdrant';
    case 'nas':
      return 'NAS';
    case 'n8n':
      return 'n8n';
    default:
      return type || 'Local';
  }
}

export function formatNumber(n: number | undefined | null): string {
  if (n === undefined || n === null || Number.isNaN(n)) return '0';
  return new Intl.NumberFormat('fr-FR').format(Math.round(n));
}

export function formatCompactTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2).replace('.', ',')} M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1).replace('.', ',')} k`;
  return String(n);
}

export function formatDateTimeFr(iso?: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleString('fr-FR', {
    day: '2-digit',
    month: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export function formatTimeFr(iso?: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}
