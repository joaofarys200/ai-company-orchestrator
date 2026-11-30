import React, { useState, useEffect } from 'react';
import { useAppSession } from '../../context/AppSessionContext';
import { motion, AnimatePresence } from 'framer-motion';
import { Globe, MessageSquare, Mic, MicOff, BookOpen, Code2, Database, Shield, Workflow, Activity, Square } from 'lucide-react';
import { getVoiceVisualMeta } from './voiceUi';

interface HologramCoreProps {
  docked?: boolean;
  embedded?: boolean;
  onToggleBoard?: () => void;
}

export const HologramCore: React.FC<HologramCoreProps> = ({
  docked = false,
  embedded = false,
  onToggleBoard,
}) => {
  const {
    systemStatus,
    voiceStatus,
    voiceError,
    chatPanelOpen,
    setChatPanelOpen,
    toggleVoice,
    cancelVoiceOperation,
    stopVoiceSpeaking,
    isConnected,
    activeBoard,
    openSpatialBoard,
    closeSpatialBoard,
  } = useAppSession();

  const [timeStr, setTimeStr] = useState(() =>
    new Date().toLocaleTimeString('pt-PT', { hour12: false })
  );
  const [dateStr, setDateStr] = useState(() => {
    const options: Intl.DateTimeFormatOptions = { weekday: 'short', day: '2-digit', month: 'short' };
    return new Date().toLocaleDateString('pt-PT', options).toUpperCase() + ' // JARVIS OS';
  });
  const [showStatusAlert, setShowStatusAlert] = useState(false);

  useEffect(() => {
    const updateClock = () => {
      const now = new Date();
      setTimeStr(now.toLocaleTimeString('pt-PT', { hour12: false }));

      const options: Intl.DateTimeFormatOptions = { weekday: 'short', day: '2-digit', month: 'short' };
      setDateStr(now.toLocaleDateString('pt-PT', options).toUpperCase() + ' // JARVIS OS');
    };
    updateClock();
    const timer = setInterval(updateClock, 1000);
    return () => clearInterval(timer);
  }, []);

  const voiceMeta = getVoiceVisualMeta(voiceStatus, voiceError);

  const getTheme = () => {
    if (voiceStatus === 'listening' || voiceStatus === 'capturing' || voiceStatus === 'idle') {
      return {
        hex: voiceMeta.hex,
        rgba: voiceMeta.rgba,
        glow: 'shadow-[0_0_35px_rgba(16,185,129,0.4)]',
        glowRgb: voiceMeta.glowRgb,
        border: 'border-emerald-500/40',
        text: voiceMeta.textClass,
        coreBg: 'from-[#022c22]/90 via-[#020617]/95 to-[#05070e]/98',
      };
    }
    if (voiceStatus === 'speaking' || voiceStatus === 'preparing' || voiceStatus === 'connecting') {
      return {
        hex: voiceMeta.hex,
        rgba: voiceMeta.rgba,
        glow: 'shadow-[0_0_35px_rgba(56,189,248,0.4)]',
        glowRgb: voiceMeta.glowRgb,
        border: 'border-sky-400/40',
        text: voiceMeta.textClass,
        coreBg: 'from-[#082f49]/85 via-[#020617]/95 to-[#05070e]/98',
      };
    }
    if (voiceStatus === 'transcribing') {
      return {
        hex: '#f59e0b',
        rgba: 'rgba(245, 158, 11, 0.15)',
        glow: 'shadow-[0_0_35px_rgba(245,158,11,0.4)]',
        glowRgb: 'rgba(245, 158, 11, 0.45)',
        border: 'border-amber-500/40',
        text: 'text-amber-400',
        coreBg: 'from-[#78350f]/80 via-[#020617]/95 to-[#05070e]/98',
      };
    }
    if (voiceStatus === 'error') {
      return {
        hex: '#f43f5e',
        rgba: 'rgba(244, 63, 94, 0.15)',
        glow: 'shadow-[0_0_35px_rgba(244,63,94,0.35)]',
        glowRgb: 'rgba(244, 63, 94, 0.42)',
        border: 'border-rose-500/45',
        text: 'text-rose-300',
        coreBg: 'from-[#4c0519]/80 via-[#020617]/95 to-[#05070e]/98',
      };
    }
    if (voiceStatus === 'thinking' || systemStatus === 'PROCESSING') {
      return {
        hex: '#d99a6c',
        rgba: 'rgba(217, 154, 108, 0.15)',
        glow: 'shadow-[0_0_40px_rgba(217,154,108,0.32)]',
        glowRgb: 'rgba(217, 154, 108, 0.34)',
        border: 'border-orange-300/35',
        text: 'text-orange-200',
        coreBg: 'from-[#3a2117]/80 via-[#141311]/95 to-[#0b0b0a]/98',
      };
    }
    if (systemStatus === 'ONLINE') {
      return {
        hex: '#d99a6c',
        rgba: 'rgba(217, 154, 108, 0.12)',
        glow: 'shadow-[0_0_30px_rgba(217,154,108,0.24)]',
        glowRgb: 'rgba(217, 154, 108, 0.28)',
        border: 'border-orange-300/30',
        text: 'text-orange-200',
        coreBg: 'from-[#2a1c15]/80 via-[#141311]/95 to-[#0b0b0a]/98',
      };
    }
    return {
      hex: '#94a3b8',
      rgba: 'rgba(100, 116, 139, 0.1)',
      glow: 'shadow-[0_0_15px_rgba(100,116,139,0.15)]',
      glowRgb: 'rgba(100, 116, 139, 0.15)',
      border: 'border-slate-500/25',
      text: 'text-slate-300',
      coreBg: 'from-[#0f172a]/80 via-[#020617]/95 to-[#05070e]/98',
    };
  };

  const theme = getTheme();

  const getStatusText = () => {
    if (voiceStatus !== 'offline') return voiceMeta.orbLabel;
    if (systemStatus === 'PROCESSING') return 'A COORDENAR ENXAME DE AGENTES...';
    if (systemStatus === 'ONLINE') return 'SISTEMA OPERACIONAL // AGUARDANDO';
    return 'SISTEMA DESCONECTADO';
  };

  const ticks = Array.from({ length: 60 }).map((_, idx) => {
    const angle = idx * 6;
    const isMajor = idx % 5 === 0;
    return (
      <line
        key={idx}
        x1="180"
        y1="38"
        x2="180"
        y2={isMajor ? '48' : '43'}
        stroke={theme.hex}
        strokeWidth={isMajor ? 1.5 : 0.8}
        opacity={isMajor ? 0.6 : 0.2}
        transform={`rotate(${angle} 180 180)`}
      />
    );
  });

  const compassDots = Array.from({ length: 12 }).map((_, idx) => {
    const angle = idx * 30;
    return (
      <circle
        key={idx}
        cx="180"
        cy="28"
        r="1.5"
        fill={idx % 3 === 0 ? '#ffffff' : theme.hex}
        opacity={idx % 3 === 0 ? 0.75 : 0.35}
        transform={`rotate(${angle} 180 180)`}
      />
    );
  });

  const handleBoardToggle = () => {
    if (onToggleBoard) {
      onToggleBoard();
      return;
    }
    if (activeBoard) {
      closeSpatialBoard();
    } else {
      openSpatialBoard('study');
    }
  };

  return (
    <>
      <motion.div
        layout
        transition={{ type: 'spring', damping: 26, stiffness: 210 }}
        onClick={docked ? handleBoardToggle : undefined}
        title={docked ? 'Clica no Orbe para descansar o Quadro Espacial e voltar ao centro' : undefined}
        className={
          docked
            ? 'fixed bottom-20 right-6 z-40 flex flex-col items-center justify-center select-none cursor-pointer group'
            : embedded
              ? 'flex flex-col items-center justify-center py-2 px-2 relative z-10 w-full select-none'
              : 'flex flex-col items-center justify-center py-12 px-6 relative z-10 w-full select-none'
        }
      >
        <motion.div
          layoutId="jarvis-hologram-orb"
          animate={docked ? { scale: 0.34 } : undefined}
          transition={{ type: 'spring', damping: 26, stiffness: 210 }}
          className={`relative flex items-center justify-center rounded-full ${
            embedded ? 'w-[228px] h-[228px]' : 'w-[360px] h-[360px]'
          } ${docked ? '-m-[118px]' : ''}`}
        >
          <div
            className={`absolute rounded-full transition-all duration-700 bg-transparent ${
              embedded ? 'w-28 h-28' : 'w-44 h-44'
            } ${theme.glow} -z-10`}
          />

          <motion.div
            animate={{ rotate: 360 }}
            transition={{ duration: 60, repeat: Infinity, ease: 'linear' }}
            className="absolute inset-0 w-full h-full flex items-center justify-center pointer-events-none"
          >
            <svg viewBox="0 0 360 360" className="absolute inset-0 h-full w-full">
              <circle cx="180" cy="180" r="152" stroke={theme.hex} strokeWidth="0.6" fill="none" strokeDasharray="2 8" opacity="0.2" />
              {ticks}
              {compassDots}
            </svg>
          </motion.div>

          <svg viewBox="0 0 360 360" className="absolute inset-0 h-full w-full pointer-events-none">
            <line x1="180" y1="12" x2="180" y2="22" stroke={theme.hex} strokeWidth="1.5" opacity="0.75" />
            <line x1="180" y1="338" x2="180" y2="348" stroke={theme.hex} strokeWidth="1.5" opacity="0.75" />
            <line x1="12" y1="180" x2="22" y2="180" stroke={theme.hex} strokeWidth="1.5" opacity="0.75" />
            <line x1="338" y1="180" x2="348" y2="180" stroke={theme.hex} strokeWidth="1.5" opacity="0.75" />
            <circle cx="180" cy="180" r="112" stroke={theme.hex} strokeWidth="0.9" fill="none" opacity="0.25" />
          </svg>

          <svg viewBox="0 0 360 360" className="absolute inset-0 h-full w-full pointer-events-none">
            <motion.circle
              cx="180"
              cy="180"
              r="124"
              stroke="rgba(255, 255, 255, 0.85)"
              strokeWidth="2.5"
              fill="none"
              strokeLinecap="round"
              strokeDasharray="140 650"
              animate={{ rotate: 360 }}
              transition={{ duration: 32, repeat: Infinity, ease: 'linear' }}
              style={{ transformOrigin: '180px 180px' }}
            />

            <motion.circle
              cx="180"
              cy="180"
              r="124"
              stroke={theme.hex}
              strokeWidth="1.3"
              fill="none"
              strokeLinecap="round"
              strokeDasharray="90 690"
              animate={{ rotate: -360 }}
              transition={{ duration: 22, repeat: Infinity, ease: 'linear' }}
              style={{ transformOrigin: '180px 180px' }}
            />

            <motion.circle
              cx="180"
              cy="56"
              r="3"
              fill="#ffffff"
              className="shadow-lg"
              animate={{ rotate: 360 }}
              transition={{ duration: 12, repeat: Infinity, ease: 'linear' }}
              style={{ transformOrigin: '180px 180px' }}
            />
          </svg>

          <motion.div
            animate={
              voiceStatus === 'listening' || voiceStatus === 'capturing' || voiceStatus === 'speaking'
                ? { scale: [1, 1.05, 1] }
                : undefined
            }
            transition={{ duration: 1.5, repeat: Infinity, ease: 'easeInOut' }}
            className={`${
              embedded ? 'w-28 h-28' : 'w-44 h-44'
            } rounded-full bg-[#05070e] border border-white/12 flex flex-col items-center justify-center relative z-10 transition-colors duration-700 shadow-2xl`}
            style={{
              boxShadow: `0 0 35px ${theme.glowRgb}, inset 0 0 20px ${theme.rgba}`,
            }}
          >
            <div className="absolute inset-1.5 rounded-full border border-white/5 pointer-events-none" />
            <motion.div
              animate={{ rotate: -360 }}
              transition={{ duration: 15, repeat: Infinity, ease: 'linear' }}
              className={`${
                embedded ? 'inset-2.5' : 'inset-4'
              } absolute rounded-full border border-dashed border-white/10 pointer-events-none`}
            />
            <motion.div
              animate={{ rotate: 360 }}
              transition={{ duration: 8, repeat: Infinity, ease: 'linear' }}
              className={`${
                embedded ? 'inset-4' : 'inset-6'
              } absolute rounded-full border-t border-b border-r border-transparent pointer-events-none`}
              style={{ borderTopColor: theme.hex, borderBottomColor: theme.hex, opacity: 0.45 }}
            />

            <span
              className={`font-sans ${
                embedded ? 'text-lg tracking-[0.2em] ml-[0.2em]' : 'text-[22px] tracking-[0.22em] ml-[0.22em]'
              } font-semibold text-white z-10`}
            >
              JARVIS
            </span>

            <motion.div
              animate={{ scale: [1, 1.45, 1], opacity: [0.55, 1, 0.55] }}
              transition={{ duration: 2.5, repeat: Infinity }}
              className={`w-1.5 h-1.5 rounded-full ${embedded ? 'mt-2' : 'mt-3'} ${voiceMeta.dotClass}`}
            />
          </motion.div>
        </motion.div>

        {!docked && (
          <div className={`${embedded ? 'mt-3.5' : 'mt-8'} text-center select-none flex flex-col items-center z-10`}>
            <motion.div
              animate={{ opacity: [0.8, 1, 0.8] }}
              transition={{ duration: 3, repeat: Infinity }}
              className={`font-mono ${
                embedded ? 'text-[11px] tracking-[0.14em]' : 'text-xs tracking-[0.22em]'
              } ${theme.text} font-bold uppercase transition-colors duration-500`}
            >
              {getStatusText()}
            </motion.div>

            <div
              className={`${
                embedded ? 'mt-2.5 px-3 py-1' : 'mt-4.5 px-4 py-1.5'
              } rounded-full bg-[#0b111a] border border-slate-700/80 inline-flex items-center gap-2.5`}
            >
              <div className="font-mono text-xs sm:text-sm text-slate-100 tracking-wider font-semibold">{timeStr}</div>
              <div className="w-[1px] h-3.5 bg-slate-700" />
              <div className="font-mono text-[11px] text-slate-300 tracking-wider uppercase">{dateStr.split(' // ')[0]}</div>
            </div>
          </div>
        )}
      </motion.div>

      {/* ── FLOATING BOTTOM HUD DOCK (Direct Spatial Domain Triggers in Standby) ── */}
      {!embedded && (
      <div className="fixed bottom-5 left-1/2 -translate-x-1/2 z-30 flex items-center gap-2 sm:gap-3 px-4 py-2 bg-[#0b111a] border border-slate-700/80 rounded-full shadow-[0_12px_35px_rgba(0,0,0,0.65)] transition-all">
        <button
          onClick={() => {
            setShowStatusAlert(true);
            setTimeout(() => setShowStatusAlert(false), 3000);
          }}
          className="relative p-2 rounded-full hover:bg-white/5 transition-all text-slate-400 hover:text-white cursor-pointer"
          title={isConnected ? 'Tauri IPC Conectado' : 'Runtime Desconectado'}
        >
          <Globe className={`w-4 h-4 transition-colors ${isConnected ? 'text-emerald-400' : 'text-rose-500'}`} />
          <span
            className={`absolute top-1.5 right-1.5 w-1.5 h-1.5 rounded-full ${
              isConnected ? 'bg-emerald-400' : 'bg-rose-500'
            }`}
          />
        </button>

        <div className="w-[1px] h-4 bg-white/10" />

        {/* Estudos */}
        <button
          onClick={() => (activeBoard?.domain === 'study' ? closeSpatialBoard() : openSpatialBoard('study'))}
          className={`px-3 py-1.5 rounded-full text-xs font-medium flex items-center gap-1.5 transition-all cursor-pointer ${
            activeBoard?.domain === 'study'
              ? 'bg-[#d99a6c]/25 text-[#f3c39f] border border-[#d99a6c]/45'
              : 'text-slate-300 hover:text-white hover:bg-white/5'
          }`}
          title="Quadro de Estudos & Aulas"
        >
          <BookOpen className="w-4 h-4" />
          <span className="hidden sm:inline">Estudos</span>
        </button>

        {/* Projetos & Código */}
        <button
          onClick={() => (activeBoard?.domain === 'project' ? closeSpatialBoard() : openSpatialBoard('project'))}
          className={`px-3 py-1.5 rounded-full text-xs font-medium flex items-center gap-1.5 transition-all cursor-pointer ${
            activeBoard?.domain === 'project'
              ? 'bg-[#d99a6c]/25 text-[#f3c39f] border border-[#d99a6c]/45'
              : 'text-slate-300 hover:text-white hover:bg-white/5'
          }`}
          title="Quadro de Projetos, Editor de Código & Live Preview"
        >
          <Code2 className="w-4 h-4" />
          <span className="hidden sm:inline">Projetos</span>
        </button>

        {/* Obsidian Vault */}
        <button
          onClick={() => (activeBoard?.domain === 'obsidian' ? closeSpatialBoard() : openSpatialBoard('obsidian'))}
          className={`px-3 py-1.5 rounded-full text-xs font-medium flex items-center gap-1.5 transition-all cursor-pointer ${
            activeBoard?.domain === 'obsidian'
              ? 'bg-[#d99a6c]/25 text-[#f3c39f] border border-[#d99a6c]/45'
              : 'text-slate-300 hover:text-white hover:bg-white/5'
          }`}
          title="Quadro do Obsidian Knowledge Vault"
        >
          <Database className="w-4 h-4" />
          <span className="hidden sm:inline">Obsidian</span>
        </button>

        {/* Sentinel */}
        <button
          onClick={() => (activeBoard?.domain === 'sentinel' ? closeSpatialBoard() : openSpatialBoard('sentinel'))}
          className={`px-3 py-1.5 rounded-full text-xs font-medium flex items-center gap-1.5 transition-all cursor-pointer ${
            activeBoard?.domain === 'sentinel'
              ? 'bg-[#d99a6c]/25 text-[#f3c39f] border border-[#d99a6c]/45'
              : 'text-slate-300 hover:text-white hover:bg-white/5'
          }`}
          title="Quadro de Segurança Sentinel"
        >
          <Shield className="w-4 h-4" />
          <span className="hidden sm:inline">Sentinel</span>
        </button>

        {/* Workflow Studio */}
        <button
          onClick={() => (activeBoard?.domain === 'workflow' ? closeSpatialBoard() : openSpatialBoard('workflow'))}
          className={`px-3 py-1.5 rounded-full text-xs font-medium flex items-center gap-1.5 transition-all cursor-pointer ${
            activeBoard?.domain === 'workflow'
              ? 'bg-[#d99a6c]/25 text-[#f3c39f] border border-[#d99a6c]/45'
              : 'text-slate-300 hover:text-white hover:bg-white/5'
          }`}
          title="Workflow Studio & Automações"
        >
          <Workflow className="w-4 h-4" />
          <span className="hidden sm:inline">Workflows</span>
        </button>

        {/* Missões */}
        <button
          onClick={() => (activeBoard?.domain === 'missions' ? closeSpatialBoard() : openSpatialBoard('missions'))}
          className={`px-3 py-1.5 rounded-full text-xs font-medium flex items-center gap-1.5 transition-all cursor-pointer ${
            activeBoard?.domain === 'missions'
              ? 'bg-[#d99a6c]/25 text-[#f3c39f] border border-[#d99a6c]/45'
              : 'text-slate-300 hover:text-white hover:bg-white/5'
          }`}
          title="Missões & Planeamento"
        >
          <Activity className="w-4 h-4" />
          <span className="hidden sm:inline">Missões</span>
        </button>

        <div className="w-[1px] h-4 bg-white/10" />

        {/* Assistente JARVIS */}
        <button
          onClick={() => setChatPanelOpen(!chatPanelOpen)}
          className={`px-3 py-1.5 rounded-full text-xs font-medium flex items-center gap-1.5 transition-all cursor-pointer ${
            chatPanelOpen
              ? 'bg-sky-500/20 text-sky-200 border border-sky-400/40'
              : 'text-slate-300 hover:text-white hover:bg-white/5'
          }`}
          title="Abrir Assistente & Consola JARVIS (Ctrl+J)"
        >
          <MessageSquare className="w-4 h-4" />
          <span className="hidden sm:inline">Assistente</span>
        </button>

        {/* Microphone Toggle & Stop Speaking/Cancel */}
        <button
          onClick={() => toggleVoice(voiceStatus === 'offline' || voiceStatus === 'error')}
          className={`p-2 rounded-full hover:bg-white/5 transition-all cursor-pointer ${voiceMeta.textClass}`}
          title={voiceMeta.label}
        >
          {voiceMeta.isActive ? <Mic className="w-4 h-4" /> : <MicOff className="w-4 h-4" />}
        </button>
        {voiceMeta.canStopSpeaking && (
          <button
            onClick={() => stopVoiceSpeaking()}
            className="p-2 rounded-full text-cyan-300 hover:bg-cyan-500/15 transition-all cursor-pointer"
            title="Interromper resposta falada (Gemini Live)"
          >
            <Square className="w-3.5 h-3.5 fill-current" />
          </button>
        )}
        {!voiceMeta.canStopSpeaking && voiceMeta.canCancel && voiceStatus !== 'listening' && (
          <button
            onClick={() => cancelVoiceOperation()}
            className="p-2 rounded-full text-amber-300 hover:bg-amber-500/15 transition-all cursor-pointer"
            title="Cancelar captura/transcrição atual"
          >
            <Square className="w-3.5 h-3.5" />
          </button>
        )}

        <AnimatePresence>
          {showStatusAlert && (
            <motion.div
              initial={{ opacity: 0, y: 15, scale: 0.95 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 10, scale: 0.95 }}
              className="absolute bottom-14 left-1/2 -translate-x-1/2 px-3.5 py-1.5 rounded-lg bg-[#0b111a] border border-slate-700/80 text-slate-200 text-xs font-mono whitespace-nowrap shadow-xl"
            >
              {isConnected ? 'LIGAÇÃO ESTÁVEL: TAURI IPC' : 'SEM SINAL DE BACKEND'}
            </motion.div>
          )}
        </AnimatePresence>
      </div>
      )}
    </>
  );
};
