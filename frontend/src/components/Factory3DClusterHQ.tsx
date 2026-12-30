import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ClusterModel } from '../types';
import { ActiveAgentAvatar } from './PixelClusterHQ';

interface Factory3DClusterHQProps {
  activeModels: ClusterModel[];
  activeAgents?: ActiveAgentAvatar[];
  inactiveModels: ClusterModel[];
  selectedModelId: string | null;
  vramTotalGb: number;
  vramFreeGb: number;
  gpuName?: string;
  storageUsedGb?: number;
  storageTotalGb?: number;
  archiveFilesCount?: number;
  onSelectModel: (id: string) => void;
  onLoadModel: (id: string) => void;
  onUnloadModel: (id: string) => void;
}

function hexStringToInt(hex?: string, fallback = 0x3b74c8): number {
  if (!hex || typeof hex !== 'string') return fallback;
  const clean = hex.trim().replace(/^#/, '');
  if (!/^[0-9a-fA-F]{6}$/.test(clean)) return fallback;
  return parseInt(clean, 16);
}

export const Factory3DClusterHQ: React.FC<Factory3DClusterHQProps> = ({
  activeModels,
  activeAgents = [],
  inactiveModels,
  selectedModelId,
  vramTotalGb,
  vramFreeGb,
  gpuName,
  storageUsedGb,
  storageTotalGb,
  archiveFilesCount = 0,
  onSelectModel,
  onLoadModel,
  onUnloadModel,
}) => {
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const [bridgeReady, setBridgeReady] = useState(false);

  const activeIdsRef = useRef<Set<string>>(new Set());
  const inactiveIdsRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    activeIdsRef.current = new Set(activeModels.map((m) => m.id));
    inactiveIdsRef.current = new Set(inactiveModels.map((m) => m.id));
  }, [activeModels, inactiveModels]);

  const sendCommand = useCallback((action: string, payload?: unknown) => {
    const win = iframeRef.current?.contentWindow;
    if (!win) return;
    win.postMessage({ type: 'QG_CMD', action, payload }, window.location.origin);
  }, []);

  const syncedModels = useMemo(() => {
    const agentsByModel = new Map<string, ActiveAgentAvatar>();
    activeAgents.forEach((ag) => {
      if (ag.model && !agentsByModel.has(ag.model)) {
        agentsByModel.set(ag.model, ag);
      }
    });

    const seen = new Set<string>();
    const list: Array<{
      id: string;
      name: string;
      mission: string;
      sizeGb: number;
      active: boolean;
      colorHex: number;
      dot: string;
    }> = [];

    const pushModel = (m: ClusterModel, isActive: boolean) => {
      if (seen.has(m.id)) return;
      seen.add(m.id);
      const linkedAgent = agentsByModel.get(m.id);
      const mission = m.is_chef
        ? 'Orchestration'
        : linkedAgent
          ? linkedAgent.label
          : m.role || (isActive ? 'Actif GPU' : 'Repos');
      list.push({
        id: m.id,
        name: m.name || m.id,
        mission,
        sizeGb: Math.max(1, Number((m.vram_gb || 4).toFixed(1))),
        active: isActive,
        colorHex: hexStringToInt(m.avatar?.suit, m.is_chef ? 0xd63031 : 0x3b74c8),
        dot: m.avatar?.accent || (m.is_chef ? '#FFB4A6' : '#9ECBFA'),
      });
    };

    activeModels.forEach((m) => pushModel(m, true));
    inactiveModels.forEach((m) => pushModel(m, false));
    return list;
  }, [activeModels, inactiveModels, activeAgents]);

  const syncPayload = useMemo(
    () => ({
      models: syncedModels,
      vramTotalGb: vramTotalGb > 0 ? vramTotalGb : 16,
      vramFreeGb,
      gpuShort: gpuName || 'GPU Local',
      storageUsedGb: typeof storageUsedGb === 'number' ? storageUsedGb : null,
      storageTotalGb: typeof storageTotalGb === 'number' ? storageTotalGb : null,
      storageUsedStr:
        typeof storageUsedGb === 'number' ? `${storageUsedGb.toFixed(1)} Go` : '—',
      storageQuotaStr:
        typeof storageTotalGb === 'number' && storageTotalGb > 0
          ? `${storageTotalGb.toFixed(0)} Go`
          : '—',
      archiveFilesCount,
      selectedModelId,
    }),
    [
      syncedModels,
      vramTotalGb,
      vramFreeGb,
      gpuName,
      storageUsedGb,
      storageTotalGb,
      archiveFilesCount,
      selectedModelId,
    ]
  );

  useEffect(() => {
    if (!bridgeReady) return;
    sendCommand('syncNexusCluster', syncPayload);
  }, [bridgeReady, syncPayload, sendCommand]);

  useEffect(() => {
    const onMessage = (ev: MessageEvent) => {
      if (ev.source !== iframeRef.current?.contentWindow) return;
      const msg = ev.data;
      if (!msg || msg.type !== 'QG_EVENT') return;

      if (msg.event === 'qg:ready') {
        setBridgeReady(true);
        return;
      }

      if (msg.event === 'qg:model_selected' && msg.data?.id) {
        onSelectModel(String(msg.data.id));
        return;
      }

      if (msg.event === 'qg:model_moved' && msg.data?.id) {
        const modelId = String(msg.data.id);
        const toRoom = String(msg.data.toRoom || '');
        if (toRoom === 'rest' && activeIdsRef.current.has(modelId)) {
          onUnloadModel(modelId);
        } else if (
          (toRoom === 'atelier' || toRoom === 'archive') &&
          inactiveIdsRef.current.has(modelId)
        ) {
          onLoadModel(modelId);
        }
      }
    };

    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [onSelectModel, onLoadModel, onUnloadModel]);

  return (
    <div className="relative h-full w-full flex-1 bg-[#131820]">
      {!bridgeReady && (
        <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center bg-[#131820]/85 text-xs font-medium text-on-surface-variant">
          Chargement de l&apos;Usine 3D…
        </div>
      )}
      <iframe
        ref={iframeRef}
        src="/usine-3d.html?embed=1"
        title="Mon QG IA — Usine 3D"
        className="block h-full w-full border-0"
        allow="fullscreen"
      />
    </div>
  );
};
