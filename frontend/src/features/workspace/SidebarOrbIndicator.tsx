import React from 'react';
import { getVoiceVisualMeta } from './voiceUi';

interface SidebarOrbIndicatorProps {
  active: boolean;
  systemStatus: string;
  voiceStatus: string;
  onClick: () => void;
}

/**
 * Compact Apple-style copper mini-orb mounted at the top of the 72px navigation rail.
 * Clicking returns directly to the original standby HologramCore Orb screen.
 */
export const SidebarOrbIndicator: React.FC<SidebarOrbIndicatorProps> = ({
  active,
  systemStatus,
  voiceStatus,
  onClick,
}) => {
  const voiceMeta = getVoiceVisualMeta(voiceStatus);
  const isLive = voiceMeta.isActive || systemStatus === 'PROCESSING';

  return (
    <button
      type="button"
      data-testid="rail-return-orb"
      onClick={onClick}
      title="Voltar à Orbe JARVIS"
      className="group mb-2 flex flex-col items-center gap-1 cursor-pointer focus-visible:outline-none"
    >
      <span
        className={`mini-orb relative flex items-center justify-center ${
          active ? 'ring-2 ring-[#e2a878]/50' : ''
        } ${isLive ? 'animate-pulse' : ''}`}
      >
        {voiceMeta.isActive && (
          <span
            className="h-2 w-2 rounded-full"
            style={{ backgroundColor: voiceMeta.hex, boxShadow: `0 0 8px ${voiceMeta.hex}` }}
          />
        )}
      </span>
      <span className="text-[9px] font-medium text-[#8e8e93] group-hover:text-[#f5d7bc] transition-colors">
        Orbe
      </span>
    </button>
  );
};
