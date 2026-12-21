import React from 'react';
import { ClusterAvatarSpec, ClusterModel } from '../types';

export interface ActiveAgentAvatar {
  id: string;
  label: string;
  model: string;
  chainName: string;
  avatar: ClusterAvatarSpec;
}

interface PixelClusterHQProps {
  activeModels: ClusterModel[];
  activeAgents?: ActiveAgentAvatar[];
  inactiveModels: ClusterModel[];
  selectedModelId: string | null;
  busyModel: string | null;
  vramFreeGb: number;
  storagePct?: number;
  modelsDiskGb?: number;
  archiveFilesCount?: number;
  tick: number;
  onSelectModel: (id: string) => void;
  onLoadModel: (id: string) => void;
  onUnloadModel: (id: string) => void;
  onOpenAllInactive: () => void;
  onOpenArchives?: () => void;
}

const ACTIVE_SPOTS = [
  { left: '19%', top: '54%', bubble: '💻 Code' },
  { left: '43%', top: '42%', bubble: '⚡ GPU' },
  { left: '34%', top: '68%', bubble: '📋 Plan' },
  { left: '53%', top: '64%', bubble: '🔍 Audit' },
  { left: '24%', top: '72%', bubble: '📡 Sync' },
];

const LOUNGE_SPOTS = [
  { left: '72%', top: '44%', bubble: '☕' },
  { left: '84%', top: '46%', bubble: '💤' },
  { left: '75%', top: '70%', bubble: '💬' },
  { left: '88%', top: '68%', bubble: '☕' },
  { left: '68%', top: '62%', bubble: '💤' },
  { left: '91%', top: '54%', bubble: '🎮' },
  { left: '79%', top: '56%', bubble: '☕' },
  { left: '70%', top: '34%', bubble: '💤' },
];

/** Sprite 16x16 pixel-art net (crispEdges) */
export const PixelAgentSprite: React.FC<{ avatar: ClusterAvatarSpec; size?: number; active?: boolean }> = ({
  avatar,
  size = 32,
  active = true,
}) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 16 16"
    shapeRendering="crispEdges"
    aria-hidden="true"
  >
    {/* Ombre pixel */}
    <rect x="4" y="14" width="8" height="2" fill="#000000" fillOpacity="0.45" />
    {/* Jambes */}
    <rect x="5" y="12" width="2" height="3" fill="#1E293B" />
    <rect x="9" y="12" width="2" height="3" fill="#1E293B" />
    {/* Corps / veste */}
    <rect x="4" y="8" width="8" height="4" fill={avatar.suit} />
    {/* Bras */}
    <rect x="3" y="8" width="1" height="3" fill={avatar.suit} />
    <rect x="12" y="8" width="1" height="3" fill={avatar.suit} />
    {/* Cravate / badge */}
    <rect x="7" y="8" width="2" height="3" fill={avatar.accent} />
    {/* Tête */}
    <rect x="5" y="3" width="6" height="5" fill={avatar.skin} />
    {/* Cheveux */}
    <rect x="5" y="2" width="6" height="2" fill={avatar.hair} />
    <rect x="4" y="3" width="1" height="2" fill={avatar.hair} />
    <rect x="11" y="3" width="1" height="2" fill={avatar.hair} />
    {/* Yeux */}
    <rect x="6" y="5" width="1" height="1" fill="#0B0E11" />
    <rect x="9" y="5" width="1" height="1" fill="#0B0E11" />
    {/* Lunettes ou casque */}
    {avatar.accessory === 'glasses' && (
      <>
        <rect x="5" y="5" width="2" height="1" fill="#181C1F" fillOpacity="0.4" />
        <rect x="9" y="5" width="2" height="1" fill="#181C1F" fillOpacity="0.4" />
        <rect x="7" y="5" width="2" height="1" fill="#181C1F" />
      </>
    )}
    {avatar.accessory === 'headset' && (
      <>
        <rect x="4" y="4" width="1" height="2" fill={avatar.accent} />
        <rect x="11" y="4" width="1" height="2" fill={avatar.accent} />
      </>
    )}
    {/* Plumbob vert Sims au-dessus si actif */}
    {active && <rect x="7" y="0" width="2" height="1" fill="#4ADE80" />}
  </svg>
);

export const PixelClusterHQ: React.FC<PixelClusterHQProps> = ({
  activeModels,
  activeAgents = [],
  inactiveModels,
  selectedModelId,
  busyModel,
  vramFreeGb,
  storagePct = 0,
  modelsDiskGb = 0,
  archiveFilesCount = 0,
  tick,
  onSelectModel,
  onLoadModel,
  onUnloadModel,
  onOpenAllInactive,
  onOpenArchives,
}) => {
  const [dragOverZone, setDragOverZone] = React.useState<'none' | 'office' | 'lounge'>('none');

  const handleDropZone = (zone: 'office' | 'lounge', e: React.DragEvent) => {
    e.preventDefault();
    setDragOverZone('none');
    const modelId = e.dataTransfer.getData('text/model-id');
    const sourceZone = e.dataTransfer.getData('text/source-zone');
    if (!modelId || sourceZone === zone) return;
    if (zone === 'office') {
      onLoadModel(modelId);
    } else {
      onUnloadModel(modelId);
    }
  };

  return (
    <div className="relative h-[210px] w-full overflow-hidden rounded-lg border-2 border-outline-variant bg-[#12161B]">
      {/* Zones de dépôt Drag & Drop : Atelier GPU (gauche 62.5%) | Salle de repos (droite 37.5%) */}
      <div
        onDragOver={(e) => {
          e.preventDefault();
          if (dragOverZone !== 'office') setDragOverZone('office');
        }}
        onDragLeave={() => setDragOverZone('none')}
        onDrop={(e) => handleDropZone('office', e)}
        className={`absolute inset-y-0 left-0 z-10 w-[62.5%] transition ${
          dragOverZone === 'office' ? 'bg-primary/15 ring-2 ring-inset ring-primary' : ''
        }`}
      />
      <div
        onDragOver={(e) => {
          e.preventDefault();
          if (dragOverZone !== 'lounge') setDragOverZone('lounge');
        }}
        onDragLeave={() => setDragOverZone('none')}
        onDrop={(e) => handleDropZone('lounge', e)}
        className={`absolute inset-y-0 right-0 z-10 w-[37.5%] transition ${
          dragOverZone === 'lounge' ? 'bg-secondary/15 ring-2 ring-inset ring-secondary' : ''
        }`}
      />
      {/* Décor Pixel-Art du Quartier Général (vue de haut, proportions verrouillées) */}
      <svg
        className="pointer-events-none absolute inset-0 h-full w-full"
        viewBox="0 0 600 210"
        preserveAspectRatio="xMidYMid slice"
        shapeRendering="crispEdges"
        aria-hidden="true"
      >
        {/* Sol carrelé zone bureaux (gauche) */}
        <defs>
          <pattern id="officeTile" width="20" height="20" patternUnits="userSpaceOnUse">
            <rect width="20" height="20" fill="#151B22" />
            <rect width="10" height="10" fill="#181F27" />
            <rect x="10" y="10" width="10" height="10" fill="#181F27" />
          </pattern>
          <pattern id="loungeTile" width="20" height="20" patternUnits="userSpaceOnUse">
            <rect width="20" height="20" fill="#1A181F" />
            <rect width="10" height="10" fill="#1F1C26" />
            <rect x="10" y="10" width="10" height="10" fill="#1F1C26" />
          </pattern>
        </defs>

        {/* Zone Bureaux Actifs (0..375) */}
        <rect x="0" y="0" width="375" height="210" fill="url(#officeTile)" />
        {/* Zone Salle de Repos (375..600) */}
        <rect x="375" y="0" width="225" height="210" fill="url(#loungeTile)" />

        {/* Mur de séparation avec porte ouverte au milieu */}
        <rect x="372" y="0" width="6" height="72" fill="#313744" />
        <rect x="372" y="132" width="6" height="78" fill="#313744" />
        <rect x="373" y="72" width="4" height="60" fill="#2A3446" fillOpacity="0.45" />

        {/* --- MOBILIER ZONE BUREAUX --- */}
        {/* Tapis bleu direction */}
        <rect x="26" y="42" width="150" height="86" fill="#1E3A8A" fillOpacity="0.28" />
        {/* Grand bureau Chef */}
        <rect x="44" y="54" width="88" height="32" fill="#5C4033" />
        <rect x="46" y="56" width="84" height="28" fill="#785443" />
        {/* Double écran pixel lumineux */}
        <rect x="56" y="60" width="24" height="12" fill="#0F172A" />
        <rect x="58" y="62" width="20" height="8" fill="#6BD8CB" />
        <rect x="86" y="60" width="24" height="12" fill="#0F172A" />
        <rect x="88" y="62" width="20" height="8" fill="#B7C4FF" />

        {/* Baie Serveur GPU (haut centre) avec LEDs */}
        <rect x="210" y="14" width="94" height="28" fill="#1E242E" />
        <rect x="214" y="18" width="86" height="20" fill="#0F1319" />
        <rect x="220" y="22" width="6" height="4" fill="#4ADE80" />
        <rect x="230" y="22" width="6" height="4" fill="#6BD8CB" />
        <rect x="240" y="22" width="6" height="4" fill="#B7C4FF" />
        <rect x="254" y="22" width="6" height="4" fill="#4ADE80" />
        <rect x="264" y="22" width="6" height="4" fill="#4ADE80" />
        <rect x="282" y="22" width="12" height="4" fill="#1D4ED8" />

        {/* Table de réunion / collab */}
        <rect x="214" y="116" width="112" height="48" fill="#3B4254" />
        <rect x="218" y="120" width="104" height="40" fill="#4A5368" />
        {/* Chaises pixel */}
        <rect x="232" y="106" width="14" height="8" fill="#1E3A8A" />
        <rect x="264" y="106" width="14" height="8" fill="#1E3A8A" />
        <rect x="296" y="106" width="14" height="8" fill="#1E3A8A" />
        <rect x="232" y="166" width="14" height="8" fill="#1E3A8A" />
        <rect x="264" y="166" width="14" height="8" fill="#1E3A8A" />
        <rect x="296" y="166" width="14" height="8" fill="#1E3A8A" />

        {/* Bibliothèques Salle d'archives (bas gauche) : livres proportionnels au stockage */}
        <rect x="26" y="138" width="150" height="46" fill="#1C2330" fillOpacity="0.65" />
        {[34, 82, 130].map((bx, bIdx) => {
          const totalSlots = 27; // 3 bibliothèques x 3 étagères x 3 livres
          const filledSlots = Math.max(
            storagePct > 0 ? 1 : 0,
            Math.round((Math.min(100, Math.max(0, storagePct)) / 100) * totalSlots),
          );
          const bookColors = ['#F59E0B', '#6BD8CB', '#60A5FA', '#F472B6', '#4ADE80', '#A78BFA', '#FB923C'];
          return (
            <g key={bx}>
              {/* Cadre bibliothèque bois sombre */}
              <rect x={bx} y="144" width="38" height="34" fill="#3B2B20" />
              <rect x={bx + 2} y="146" width="34" height="30" fill="#231914" />
              {/* 3 étagères */}
              {[0, 1, 2].map((shelfIdx) => {
                const sy = 146 + shelfIdx * 10;
                return (
                  <g key={shelfIdx}>
                    <rect x={bx + 2} y={sy + 8} width="34" height="2" fill="#5C4033" />
                    {[0, 1, 2].map((slotIdx) => {
                      const globalIdx = bIdx * 9 + shelfIdx * 3 + slotIdx;
                      if (globalIdx >= filledSlots) return null;
                      const color = bookColors[(globalIdx * 3 + shelfIdx) % bookColors.length];
                      const h = 6 + ((globalIdx + slotIdx) % 2);
                      const lx = bx + 4 + slotIdx * 10;
                      return (
                        <g key={slotIdx}>
                          <rect x={lx} y={sy + 8 - h} width="4" height={h} fill={color} />
                          <rect x={lx + 5} y={sy + 8 - (h - 1)} width="3" height={h - 1} fill={color} fillOpacity="0.75" />
                        </g>
                      );
                    })}
                  </g>
                );
              })}
            </g>
          );
        })}

        {/* --- MOBILIER SALLE DE REPOS --- */}
        {/* Tapis lounge */}
        <rect x="404" y="54" width="166" height="114" fill="#2A2438" fillOpacity="0.65" />
        {/* Canapé pixel */}
        <rect x="424" y="32" width="92" height="26" fill="#3B2F63" />
        <rect x="428" y="36" width="84" height="18" fill="#4E3E82" />
        <rect x="424" y="32" width="10" height="26" fill="#2C224A" />
        <rect x="506" y="32" width="10" height="26" fill="#2C224A" />

        {/* Comptoir Machine à café */}
        <rect x="536" y="24" width="44" height="28" fill="#4A3528" />
        <rect x="546" y="28" width="18" height="16" fill="#1E293B" />
        <rect x="550" y="32" width="10" height="6" fill="#FFB59C" />
        {/* Table basse */}
        <rect x="444" y="102" width="60" height="28" fill="#6B4F3B" />
        <rect x="448" y="106" width="52" height="20" fill="#82614A" />
        {/* Tasses pixel */}
        <rect x="458" y="112" width="6" height="6" fill="#E0E3E7" />
        <rect x="484" y="114" width="6" height="6" fill="#6BD8CB" />
      </svg>

      {/* Zones visibles de l'Atelier (gauche) : grille 2x2 */}
      <div className="pointer-events-none absolute inset-y-0 left-0 z-10 grid w-[62.5%] grid-cols-12 grid-rows-2 gap-1.5 p-2 pt-7">
        {/* Zone Orchestrateur */}
        <div className="col-span-6 row-span-1 flex flex-col justify-between rounded border border-primary/50 bg-primary-fixed/15 px-2 py-1">
          <span className="font-mono text-[9px] font-semibold uppercase tracking-wide text-primary">
            Orchestrateur
          </span>
        </div>
        {/* Zone Pôle Ingénierie / Code */}
        <div className="col-span-6 row-span-1 flex flex-col justify-between rounded border border-secondary/45 bg-surface-container-lowest/20 px-2 py-1">
          <span className="font-mono text-[9px] font-semibold uppercase tracking-wide text-secondary">
            Pôle Ingénierie
          </span>
        </div>
        {/* Zone Salle d'archives (Mémoire & Stockage — cliquable) */}
        <button
          type="button"
          onClick={onOpenArchives}
          title="Ouvrir la Salle d'archives (Mémoire Obsidian & Base Clients)"
          className="pointer-events-auto col-span-6 row-span-1 flex flex-col justify-between rounded border border-amber-400/40 bg-amber-500/10 px-2 py-1 text-left transition hover:border-amber-300 hover:bg-amber-500/20"
        >
          <div className="flex w-full items-center justify-between gap-1">
            <span className="whitespace-nowrap font-mono text-[9px] font-semibold uppercase tracking-wide text-amber-300">
              Salle d&apos;archives
            </span>
            <span className="whitespace-nowrap font-mono text-[8px] text-amber-200/80">
              {modelsDiskGb.toFixed(1).replace('.', ',')} Go · {archiveFilesCount} doc
            </span>
          </div>
        </button>
        {/* Zone Studio & RAG */}
        <div className="col-span-6 row-span-1 flex flex-col justify-between rounded border border-secondary/45 bg-surface-container-lowest/20 px-2 py-1">
          <span className="font-mono text-[9px] font-semibold uppercase tracking-wide text-secondary">
            Studio & RAG
          </span>
        </div>
      </div>

      {/* Étiquettes de zones */}
      <div className="pointer-events-none absolute left-2.5 top-1.5 z-10 rounded bg-surface-container-lowest/85 px-2 py-0.5 font-mono text-[10px] font-semibold text-primary border border-outline-variant/60">
        ATELIER ({activeModels.length + activeAgents.length})
      </div>
      <div className="pointer-events-none absolute right-2.5 top-1.5 z-10 rounded bg-surface-container-lowest/85 px-2 py-0.5 font-mono text-[10px] font-semibold text-secondary border border-outline-variant/60">
        SALLE DE REPOS • {vramFreeGb.toFixed(1).replace('.', ',')} Go libre
      </div>

      {/* Avatars des AGENTS de chaînes actives qui se baladent dans l'Atelier */}
      {activeAgents.map((agent, idx) => {
        const wp = ACTIVE_SPOTS[(tick + (idx + activeModels.length) * 2 + 1) % ACTIVE_SPOTS.length];
        const isBusy = busyModel === agent.model;
        return (
          <button
            key={agent.id}
            type="button"
            onClick={() => onSelectModel(agent.model)}
            style={{ left: wp.left, top: wp.top }}
            title={`${agent.label} (${agent.chainName} · ${agent.model})`}
            className="absolute z-20 flex -translate-x-1/2 -translate-y-1/2 cursor-pointer flex-col items-center transition-all duration-[2200ms] ease-in-out hover:z-30"
          >
            <span
              className={`mb-0.5 rounded border px-1.5 py-0.5 font-mono text-[8px] shadow ${
                isBusy
                  ? 'animate-pulse border-primary bg-primary text-on-primary font-semibold'
                  : 'border-secondary/60 bg-surface-container-lowest/95 text-secondary'
              }`}
            >
              {isBusy ? `⚡ ${agent.label}` : agent.label}
            </span>
            <div className="character-bob">
              <PixelAgentSprite avatar={agent.avatar} size={30} active />
            </div>
            <span className="mt-0.5 max-w-[100px] truncate rounded bg-surface-container-lowest/95 px-1.5 py-0.5 font-mono text-[8px] font-medium text-on-surface shadow border border-outline-variant/60">
              {agent.label}
            </span>
          </button>
        );
      })}

      {/* Modèles ACTIFS qui se baladent dans la zone Bureaux */}
      {activeModels.map((model, idx) => {
        const wp = ACTIVE_SPOTS[(tick + idx * 2) % ACTIVE_SPOTS.length];
        const isSelected = selectedModelId === model.id;
        return (
          <button
            key={model.id}
            type="button"
            draggable={!model.is_chef}
            onDragStart={(e) => {
              if (model.is_chef) {
                e.preventDefault();
                return;
              }
              e.dataTransfer.setData('text/model-id', model.id);
              e.dataTransfer.setData('text/source-zone', 'office');
              e.dataTransfer.effectAllowed = 'move';
            }}
            onDragEnd={() => setDragOverZone('none')}
            onClick={() => onSelectModel(model.id)}
            title={
              model.is_chef
                ? `${model.name} (Orchestrateur permanent) — cliquez pour voir les stats`
                : `${model.name} (${model.vram_gb.toFixed(1).replace('.', ',')} Go) — glissez vers la salle de repos pour mettre en veille`
            }
            style={{ left: wp.left, top: wp.top }}
            className={`absolute z-20 flex -translate-x-1/2 -translate-y-1/2 flex-col items-center transition-all duration-[2200ms] ease-in-out hover:z-30 ${
              model.is_chef ? 'cursor-pointer' : 'cursor-grab active:cursor-grabbing'
            } ${isSelected ? 'scale-110' : ''}`}
          >
            <span className="mb-0.5 rounded bg-surface-container-lowest/95 px-1.5 py-0.5 font-mono text-[9px] text-on-surface shadow border border-outline-variant/70">
              {wp.bubble}
            </span>
            <div className="character-bob">
              <PixelAgentSprite avatar={model.avatar} size={model.is_chef ? 38 : 32} active />
            </div>
            <span
              className={`mt-0.5 max-w-[110px] truncate rounded px-1.5 py-0.5 font-mono text-[9px] font-semibold shadow ${
                model.is_chef
                  ? 'bg-primary text-on-primary'
                  : 'bg-secondary text-on-secondary'
              }`}
            >
              {model.name}
            </span>
          </button>
        );
      })}

      {/* Modèles AU REPOS qui se baladent dans la Salle de repos (1 clic = appeler en VRAM) */}
      {inactiveModels.slice(0, 7).map((m, idx) => {
        const sp = LOUNGE_SPOTS[(idx + Math.floor((tick + idx) / 2)) % LOUNGE_SPOTS.length];
        const isLoading = busyModel === m.id;
        return (
          <button
            key={m.id}
            type="button"
            draggable={!isLoading}
            disabled={isLoading}
            onDragStart={(e) => {
              e.dataTransfer.setData('text/model-id', m.id);
              e.dataTransfer.setData('text/source-zone', 'lounge');
              e.dataTransfer.effectAllowed = 'move';
            }}
            onDragEnd={() => setDragOverZone('none')}
            onClick={() => onLoadModel(m.id)}
            title={`${m.name} (${m.vram_gb.toFixed(1).replace('.', ',')} Go) — cliquez ou glissez vers l’atelier pour charger en VRAM`}
            style={{ left: sp.left, top: sp.top }}
            className={`group absolute z-20 flex -translate-x-1/2 -translate-y-1/2 cursor-grab flex-col items-center transition-all duration-[2500ms] ease-in-out active:cursor-grabbing hover:z-30 hover:scale-115 ${
              isLoading ? 'animate-pulse' : ''
            }`}
          >
            <span className="mb-0.5 rounded bg-surface-container-lowest/85 px-1 text-[9px] opacity-80 group-hover:opacity-100">
              {isLoading ? '⏳' : sp.bubble}
            </span>
            <div className="character-bob">
              <PixelAgentSprite avatar={m.avatar} size={28} active={false} />
            </div>
          </button>
        );
      })}

      {inactiveModels.length > 7 && (
        <button
          type="button"
          onClick={onOpenAllInactive}
          title="Voir tous les modèles au repos"
          className="absolute bottom-2 right-2 z-30 rounded-full border border-outline-variant bg-surface-container-lowest/95 px-2 py-0.5 font-mono text-[10px] font-semibold text-primary hover:border-primary"
        >
          +{inactiveModels.length - 7} repos
        </button>
      )}
    </div>
  );
};
