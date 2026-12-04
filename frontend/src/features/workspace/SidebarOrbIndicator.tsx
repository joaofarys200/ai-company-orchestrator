import React from 'react';
import { getVoiceVisualMeta } from './voiceUi';

interface SidebarOrbIndicatorProps {
  active: boolean;
  systemStatus: string;
  voiceStatus: string;
  onClick: () => void;
}

/**
 * Compact orbital indicator mounted at the top of the unified navigation rail.
 * Mirrors JARVIS runtime/voice state and opens the integrated Início / Dashboard view.
 */
export const SidebarOrbIndicator: React.FC<SidebarOrbIndicatorProps> = ({
  active,
  systemStatus,
  voiceStatus,
  onClick,
}) => {
  const voiceMeta = getVoiceVisualMeta(voiceStatus);
  const isLive = voiceMeta.isActive || systemStatus === 'PROCESSING';
  const coreColor =
    voiceStatus !== 'offline' && voiceStatus !== 'idle'
      ? voiceMeta.hex
      : systemStatus === 'ONLINE' || systemStatus === 'PROCESSING'
        ? '#d99a6c'
        : '#64748b';

  return (
    <button
      type="button"
      data-testid="rail-domain-dashboard"
      onClick={onClick}
      title="Início — Orbe JARVIS & Resumo Operacional"
      className={`group relative mb-1 flex h-10 w-10 items-center justify-center rounded-xl border transition cursor-pointer ${
        active
          ? 'border-[#d99a6c]/45 bg-[#d99a6c]/12 shadow-[0_0_16px_rgba(217,154,108,0.18)]'
          : 'border-slate-800/90 bg-[#0f1722] hover:border-[#d99a6c]/35 hover:bg-[#141e2e]'
      }`}
    >
      {active && <span className="absolute left-0 top-2 bottom-2 w-0.5 rounded-r bg-[#d99a6c]" />}
      <span className="relative flex h-6 w-6 items-center justify-center">
        <span
          className={`absolute inset-0 rounded-full border border-dashed opacity-70 ${
            isLive ? 'animate-spin' : ''
          }`}
          style={{ borderColor: coreColor, animationDuration: '9s' }}
        />
        <span
          className={`h-2.5 w-2.5 rounded-full transition-transform group-hover:scale-110 ${
            isLive ? 'animate-pulse' : ''
          }`}
          style={{
            backgroundColor: coreColor,
            boxShadow: `0 0 10px ${coreColor}`,
          }}
        />
      </span>
    </button>
  );
};
