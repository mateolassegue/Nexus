import React from 'react';
import { Handle, Position, NodeProps } from '@xyflow/react';
import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  Database,
  FileOutput,
  HardDrive,
  Wrench,
  Clock,
  Gauge,
} from 'lucide-react';
import { ChainNodeData } from '../types';
import { connectorTypeLabel, nodeTypeLabel } from '../lib/format';

function NodeIcon({ type }: { type: string }) {
  switch (type) {
    case 'input_nas':
      return <HardDrive className="h-4 w-4" />;
    case 'rag':
      return <Database className="h-4 w-4" />;
    case 'tool':
      return <Wrench className="h-4 w-4" />;
    case 'output':
      return <FileOutput className="h-4 w-4" />;
    case 'agent':
    default:
      return <Bot className="h-4 w-4" />;
  }
}

export const ChainNode: React.FC<NodeProps> = ({ data, selected }) => {
  const nodeData = data as ChainNodeData;
  const isDown = nodeData.status === 'down';
  const isDegraded = nodeData.status === 'degraded';

  const borderClass = isDown
    ? 'border-rose-500 ring-2 ring-rose-500/20'
    : isDegraded
      ? 'border-amber-400 ring-2 ring-amber-400/20'
      : selected
        ? 'border-navy ring-2 ring-navy/20 dark:border-sky-400 dark:ring-sky-400/20'
        : 'border-slate-200 hover:border-slate-300 dark:border-slate-700 dark:hover:border-slate-600';

  const headerBg = isDown
    ? 'bg-rose-50 text-rose-700 dark:bg-rose-950/60 dark:text-rose-300'
    : isDegraded
      ? 'bg-amber-50 text-amber-700 dark:bg-amber-950/60 dark:text-amber-300'
      : 'bg-slate-50 text-navy dark:bg-slate-800/80 dark:text-slate-200';

  const metrics = nodeData.metrics || { ttft_ms: 0, tokens_per_sec: 0, success_rate: 100, executions: 0, tokens_total: 0 };

  return (
    <div
      className={`w-[228px] rounded-xl border-2 bg-white shadow-card transition-all dark:bg-slate-900 ${borderClass}`}
    >
      <Handle
        type="target"
        position={Position.Left}
        className="!h-3 !w-3 !border-2 !border-white !bg-navy dark:!border-slate-900 dark:!bg-sky-400"
      />

      {/* En-tête du bloc */}
      <div className={`flex items-center justify-between rounded-t-[10px] border-b border-slate-100 px-3 py-2 dark:border-slate-800 ${headerBg}`}>
        <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide">
          <NodeIcon type={nodeData.node_type} />
          <span>{nodeTypeLabel(nodeData.node_type)}</span>
        </div>
        {isDown ? (
          <AlertTriangle className="h-4 w-4 animate-pulse text-rose-600 dark:text-rose-400" />
        ) : isDegraded ? (
          <AlertTriangle className="h-4 w-4 text-amber-500" />
        ) : (
          <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500" />
        )}
      </div>

      {/* Corps */}
      <div className="space-y-2 px-3 py-2.5">
        <div>
          <div className="truncate text-[13px] font-semibold text-slate-900 dark:text-slate-100">
            {nodeData.label}
          </div>
          <div className="mt-0.5 truncate text-[11px] text-slate-500 dark:text-slate-400">
            {nodeData.model || '—'}
          </div>
        </div>

        <div className="flex items-center justify-between text-[10px]">
          <span className="rounded bg-navy-50 px-1.5 py-0.5 font-medium text-navy dark:bg-slate-800 dark:text-sky-300">
            {connectorTypeLabel(nodeData.connector_type)}
          </span>
          <span className="font-mono text-slate-500 dark:text-slate-400">
            {metrics.success_rate?.toFixed(1) ?? '100.0'} % OK
          </span>
        </div>

        {/* Mini métriques */}
        <div className="grid grid-cols-2 gap-1.5 border-t border-slate-100 pt-2 text-[10px] text-slate-600 dark:border-slate-800 dark:text-slate-400">
          <div className="flex items-center gap-1">
            <Clock className="h-3 w-3 text-slate-400" />
            <span className={`font-mono ${isDown ? 'font-semibold text-rose-600 dark:text-rose-400' : ''}`}>
              {metrics.ttft_ms ? `${metrics.ttft_ms} ms` : '—'}
            </span>
          </div>
          <div className="flex items-center gap-1 justify-end">
            <Gauge className="h-3 w-3 text-slate-400" />
            <span className="font-mono">
              {metrics.tokens_per_sec > 0 ? `${metrics.tokens_per_sec} tok/s` : 'flux'}
            </span>
          </div>
        </div>

        {isDown && (
          <div className="rounded-md border border-rose-200 bg-rose-50 px-2 py-1 text-[10px] font-medium leading-tight text-rose-700 dark:border-rose-900 dark:bg-rose-950/60 dark:text-rose-300">
            {nodeData.last_error_code || 'ERREUR'} : {nodeData.last_error?.slice(0, 52) || 'Connexion refusée'}
          </div>
        )}
      </div>

      <Handle
        type="source"
        position={Position.Right}
        className="!h-3 !w-3 !border-2 !border-white !bg-navy dark:!border-slate-900 dark:!bg-sky-400"
      />
    </div>
  );
};
