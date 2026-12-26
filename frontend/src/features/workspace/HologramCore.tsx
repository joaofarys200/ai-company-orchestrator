import React, { useState, useEffect, useRef } from 'react';
import { useAppSession } from '../../context/AppSessionContext';
import { motion } from 'framer-motion';
import { MessageSquare, Mic, MicOff, BookOpen, Code2, Database, Layers, Monitor, Plug, Radio, Shield, Workflow, Square } from 'lucide-react';
import { getVoiceVisualMeta, shouldTriggerOrbVoiceShortcut } from './voiceUi';
import { useOllamaOnboarding } from '../ollama';
import { isTauriRuntime } from '../../transport/JarvisTransport';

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
    voiceMode,
    voiceError,
    chatPanelOpen,
    setChatPanelOpen,
    toggleVoice,
    setVoiceMode,
    cancelVoiceOperation,
    stopVoiceSpeaking,
    isConnected,
    activeBoard,
    openSpatialBoard,
    closeSpatialBoard,
    sendDirective,
    runtimeWorkerHealth,
    refreshRuntimeDiagnostics,
  } = useAppSession();

  const ollamaOnboarding = useOllamaOnboarding();
  const [quickPrompt, setQuickPrompt] = useState('');

  useEffect(() => {
    if (!embedded && !docked && isConnected && runtimeWorkerHealth === null) {
      void refreshRuntimeDiagnostics();
    }
  }, [docked, embedded, isConnected, refreshRuntimeDiagnostics, runtimeWorkerHealth]);

  const [timeStr, setTimeStr] = useState(() =>
    new Date().toLocaleTimeString('pt-PT', { hour12: false })
  );
  const [dateStr, setDateStr] = useState(() => {
    const options: Intl.DateTimeFormatOptions = { weekday: 'short', day: '2-digit', month: 'short' };
    return new Date().toLocaleDateString('pt-PT', options).toUpperCase() + ' // JARVIS OS';
  });

  const handleQuickPromptSubmit = (e?: React.FormEvent) => {
    e?.preventDefault();
    const trimmed = quickPrompt.trim();
    if (!trimmed) {
      setChatPanelOpen(true);
      return;
    }
    sendDirective(trimmed);
    setQuickPrompt('');
    setChatPanelOpen(true);
  };

  const healthyWorkersCount = runtimeWorkerHealth
    ? runtimeWorkerHealth.filter((w) => w.running && w.health !== 'unhealthy').length
    : null;
  const totalWorkersCount = runtimeWorkerHealth ? runtimeWorkerHealth.length : null;
  const ambientModelStatus = (() => {
    if (!isConnected) return 'Runtime desconectado';
    const diag = ollamaOnboarding.diagnostic;
    if (diag?.state === 'installed_and_ready' && diag.target_model) {
      return `${diag.target_model} local pronto`;
    }
    if (diag?.state === 'model_missing') return 'Modelo local por transferir';
    if (diag?.state === 'installed_not_running') return 'Ollama em standby';
    return systemStatus === 'PROCESSING' ? 'A processar diretiva…' : 'Tauri IPC ativo';
  })();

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

  const lastVoiceShortcutAtRef = useRef(0);

  useEffect(() => {
    if (docked || embedded) return;
    const triggerOrbVoice = () => {
      const now = Date.now();
      if (now - lastVoiceShortcutAtRef.current < 300) {
        return;
      }
      lastVoiceShortcutAtRef.current = now;
      const shouldActivate = voiceStatus === 'offline' || voiceStatus === 'error';
      const activeMode = voiceMode === 'single' ? 'single' : 'hands_free';
      toggleVoice(shouldActivate, { mode: activeMode });
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (
        !shouldTriggerOrbVoiceShortcut({
          altKey: event.altKey,
          ctrlKey: event.ctrlKey,
          metaKey: event.metaKey,
          repeat: event.repeat,
          code: event.code,
          key: event.key,
          target: target
            ? { tagName: target.tagName, isContentEditable: target.isContentEditable }
            : null,
        })
      ) {
        return;
      }
      event.preventDefault();
      triggerOrbVoice();
    };
    window.addEventListener('keydown', handleKeyDown);

    let disposed = false;
    let unlistenGlobal: (() => void) | null = null;
    if (isTauriRuntime()) {
      void import('@tauri-apps/api/event')
        .then(({ listen }) =>
          listen<{ action?: string }>('jarvis:global_shortcut', (ev) => {
            if (ev.payload?.action === 'quick_invoke') {
              triggerOrbVoice();
            }
          })
        )
        .then((unlisten) => {
          if (disposed) {
            unlisten();
          } else {
            unlistenGlobal = unlisten;
          }
        })
        .catch(() => {
          // Non-fatal in stubbed/browser environments
        });
    }

    return () => {
      disposed = true;
      window.removeEventListener('keydown', handleKeyDown);
      if (unlistenGlobal) {
        unlistenGlobal();
      }
    };
  }, [docked, embedded, toggleVoice, voiceMode, voiceStatus]);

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
    <div
      className={
        docked
          ? ''
          : embedded
            ? 'flex flex-col items-center justify-center w-full'
            : 'orb-stage relative flex h-full w-full flex-col items-center justify-between px-6 py-6 sm:px-8 sm:py-7 overflow-hidden'
      }
    >
      {/* Subtle Apple-quiet Top Ambient Bar (Standby only) */}
      {!docked && !embedded && (
        <div
          data-testid="orb-ambient-bar"
          className="w-full flex items-center justify-between text-[12px] text-[#8e8e93] select-none z-10"
        >
          <div className="flex items-center gap-2 min-w-0">
            <span
              className={`w-2 h-2 rounded-full shrink-0 ${
                isConnected ? 'bg-[#30d158]' : 'bg-[#ff453a]'
              }`}
            />
            <span className="font-medium text-[#d1d1d6] shrink-0">JARVIS OS</span>
            <span className="text-[#56565c]">·</span>
            <span className="truncate">{ambientModelStatus}</span>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={() => openSpatialBoard('sentinel')}
              className="px-3 py-1 rounded-full glass-bar border text-[11.5px] text-[#c7c7cc] hover:text-white transition cursor-pointer"
              title="Abrir Sentinel & Estado dos Workers"
            >
              {healthyWorkersCount !== null && totalWorkersCount !== null && totalWorkersCount > 0
                ? `${healthyWorkersCount}/${totalWorkersCount} Workers`
                : isConnected
                  ? 'Sentinel'
                  : 'Offline'}
            </button>
            <button
              type="button"
              onClick={() => openSpatialBoard('study')}
              className="px-3 py-1 rounded-full glass-bar border text-[11.5px] text-[#f5d7bc] hover:border-[#e2a878]/40 transition cursor-pointer"
            >
              Abrir Workspace
            </button>
          </div>
        </div>
      )}

      <motion.div
        layout
        transition={{ type: 'spring', damping: 26, stiffness: 210 }}
        onClick={docked ? handleBoardToggle : undefined}
        title={docked ? 'Clica no Orbe para voltar ao centro' : undefined}
        className={
          docked
            ? 'fixed bottom-20 right-6 z-40 flex flex-col items-center justify-center select-none cursor-pointer group'
            : embedded
              ? 'flex flex-col items-center justify-center py-2 px-2 relative z-10 w-full select-none'
              : 'flex flex-col items-center justify-center py-2 px-4 relative z-10 w-full select-none -mt-2'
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
                embedded ? 'mt-2.5 px-3 py-1' : 'mt-3.5 px-4 py-1.5'
              } rounded-full bg-[#0d1016]/90 border border-white/[0.10] inline-flex items-center gap-3`}
            >
              <div className="font-mono text-xs sm:text-[13px] text-[#f5f5f7] tracking-wider font-semibold">{timeStr}</div>
              <div className="w-[1px] h-3.5 bg-white/15" />
              <div className="font-mono text-[11px] text-[#98989f] tracking-wider uppercase">{dateStr.split(' // ')[0]}</div>
            </div>

            {/* Quiet Apple Spotlight Quick Chat / Voice Bar directly below clock */}
            {!embedded && (
              <form
                onSubmit={handleQuickPromptSubmit}
                data-testid="orb-quick-chat-bar"
                className="mt-5 w-[min(620px,calc(100vw-3rem))] glass-dock rounded-2xl px-4 py-2 flex items-center gap-2 select-auto"
              >
                <MessageSquare className="w-4 h-4 text-[#8e8e93] shrink-0" />
                <input
                  type="text"
                  aria-label="Escrever diretiva rápida ao JARVIS"
                  value={quickPrompt}
                  onChange={(e) => setQuickPrompt(e.target.value)}
                  placeholder="Escreve ao JARVIS ou usa Alt+Space para voz…"
                  className="flex-1 min-w-0 bg-transparent border-0 outline-none text-[13px] text-[#f5f5f7] placeholder:text-[#8e8e93]"
                />
                <div
                  role="group"
                  aria-label="Modo de captura de voz"
                  data-testid="orb-voice-mode-toggle"
                  className="inline-flex items-center rounded-full bg-white/[0.045] border border-white/[0.08] p-0.5 shrink-0"
                >
                  <button
                    type="button"
                    data-testid="orb-voice-mode-handsfree"
                    aria-pressed={voiceMode !== 'single'}
                    onClick={() => setVoiceMode('hands_free')}
                    title="Hands-Free contínuo (Alt+Space)"
                    className={`px-2 py-0.5 rounded-full text-[10.5px] font-medium whitespace-nowrap transition cursor-pointer ${
                      voiceMode !== 'single'
                        ? 'bg-white/[0.13] text-[#f5f5f7]'
                        : 'text-[#8e8e93] hover:text-[#d1d1d6]'
                    }`}
                  >
                    Hands-Free
                  </button>
                  <button
                    type="button"
                    data-testid="orb-voice-mode-ptt"
                    aria-pressed={voiceMode === 'single'}
                    onClick={() => setVoiceMode('single')}
                    title="Push-to-Talk: turno único de voz (Alt+Space)"
                    className={`px-2 py-0.5 rounded-full text-[10.5px] font-medium whitespace-nowrap transition cursor-pointer ${
                      voiceMode === 'single'
                        ? 'bg-[#d99a6c]/25 text-[#fbe5d1]'
                        : 'text-[#8e8e93] hover:text-[#d1d1d6]'
                    }`}
                  >
                    PTT
                  </button>
                </div>
                <button
                  type="button"
                  data-testid="orb-quick-voice-btn"
                  aria-label={
                    voiceMeta.isActive
                      ? `Desativar voz (${voiceMode === 'single' ? 'PTT' : 'Hands-Free'})`
                      : `Ativar voz em modo ${voiceMode === 'single' ? 'PTT' : 'Hands-Free'} (Alt+Space)`
                  }
                  onClick={() =>
                    toggleVoice(voiceStatus === 'offline' || voiceStatus === 'error', {
                      mode: voiceMode === 'single' ? 'single' : 'hands_free',
                    })
                  }
                  className={`w-8 h-8 rounded-full border flex items-center justify-center transition cursor-pointer shrink-0 ${
                    voiceMeta.isActive
                      ? 'bg-[#30d158]/20 border-[#30d158]/45 text-[#6ee7b7]'
                      : 'bg-white/[0.06] border-white/[0.10] text-[#d99a6c] hover:bg-[#d99a6c]/15'
                  }`}
                  title={`${voiceMeta.label} · ${voiceMode === 'single' ? 'PTT' : 'Hands-Free'} (Alt+Space)`}
                >
                  {voiceMeta.isActive ? <Mic className="w-3.5 h-3.5" /> : <MicOff className="w-3.5 h-3.5" />}
                </button>
                {voiceMeta.canStopSpeaking && (
                  <button
                    type="button"
                    onClick={() => stopVoiceSpeaking()}
                    className="w-8 h-8 rounded-full bg-white/[0.06] border border-white/[0.10] text-[#e2a878] hover:bg-white/[0.12] flex items-center justify-center transition cursor-pointer shrink-0"
                    title="Interromper resposta falada (Gemini Live)"
                  >
                    <Square className="w-3 h-3 fill-current" />
                  </button>
                )}
                {!voiceMeta.canStopSpeaking && voiceMeta.canCancel && voiceStatus !== 'listening' && (
                  <button
                    type="button"
                    onClick={() => cancelVoiceOperation()}
                    className="w-8 h-8 rounded-full bg-amber-500/15 border border-amber-400/35 text-amber-200 hover:bg-amber-500/25 flex items-center justify-center transition cursor-pointer shrink-0"
                    title="Cancelar operação de voz"
                  >
                    <Square className="w-3 h-3" />
                  </button>
                )}
                <button
                  type="submit"
                  data-testid="orb-quick-send-btn"
                  className="px-3.5 py-1.5 rounded-xl bg-[#d99a6c] hover:bg-[#e2a878] text-[#0c0d10] font-semibold text-[12px] transition cursor-pointer shrink-0"
                >
                  Enviar
                </button>
              </form>
            )}
          </div>
        )}
      </motion.div>

      {/* ── FLOATING APPLE TRANSLUCENT DOCK (1-Click Direct Domain Entry) ── */}
      {!embedded && (
        <nav
          aria-label="Dock principal do JARVIS OS"
          data-testid="orb-floating-dock"
          className="z-30 glass-dock rounded-full px-3 py-1.5 flex items-center gap-1 max-w-[calc(100vw-2rem)] overflow-x-auto"
        >
          <button
            type="button"
            data-testid="dock-domain-study"
            onClick={() => openSpatialBoard('study')}
            className={`dock-btn ${activeBoard?.domain === 'study' ? 'primary-glow' : ''}`}
            title="Estudos & Leitor PDF Nativo"
          >
            <BookOpen className="w-[15px] h-[15px]" />
            <span>Estudos</span>
          </button>

          <button
            type="button"
            data-testid="dock-domain-project"
            onClick={() => openSpatialBoard('project')}
            className={`dock-btn ${activeBoard?.domain === 'project' ? 'primary-glow' : ''}`}
            title="Projetos, Editor de Código & Live Preview"
          >
            <Code2 className="w-[15px] h-[15px]" />
            <span>Projetos</span>
          </button>

          <button
            type="button"
            data-testid="dock-domain-swarm"
            onClick={() => openSpatialBoard('swarm')}
            className={`dock-btn ${activeBoard?.domain === 'swarm' ? 'primary-glow' : ''}`}
            title="Agent Swarms — Orquestração Paralela de Subagentes"
          >
            <Layers className="w-[15px] h-[15px]" />
            <span>Swarms</span>
          </button>

          <button
            type="button"
            data-testid="dock-domain-proactive"
            onClick={() => openSpatialBoard('proactive')}
            className={`dock-btn ${activeBoard?.domain === 'proactive' ? 'primary-glow' : ''}`}
            title="Agentes Proativos em Segundo Plano & System Tray (Alt+Space)"
          >
            <Radio className="w-[15px] h-[15px]" />
            <span>Proativos</span>
          </button>

          <button
            type="button"
            data-testid="dock-domain-mcp"
            onClick={() => openSpatialBoard('mcp')}
            className={`dock-btn ${activeBoard?.domain === 'mcp' ? 'primary-glow' : ''}`}
            title="Conectores MCP (Canva, GitHub, Notion, Figma) & UI Generativa"
          >
            <Plug className="w-[15px] h-[15px]" />
            <span>MCP</span>
          </button>

          <button
            type="button"
            data-testid="dock-domain-computer"
            onClick={() => openSpatialBoard('computer')}
            className={`dock-btn ${!activeBoard || activeBoard.domain === 'computer' ? 'primary-glow' : ''}`}
            title="Ecrã & Ações — Computer Agent ao vivo"
          >
            <Monitor className="w-[15px] h-[15px]" />
            <span>Ecrã</span>
          </button>

          <button
            type="button"
            data-testid="dock-domain-obsidian"
            onClick={() => openSpatialBoard('obsidian')}
            className={`dock-btn ${activeBoard?.domain === 'obsidian' ? 'primary-glow' : ''}`}
            title="Obsidian Knowledge Vault"
          >
            <Database className="w-[15px] h-[15px]" />
            <span>Obsidian</span>
          </button>

          <button
            type="button"
            data-testid="dock-domain-workflow"
            onClick={() => openSpatialBoard('workflow')}
            className={`dock-btn ${activeBoard?.domain === 'workflow' ? 'primary-glow' : ''}`}
            title="Workflow Studio & Automações"
          >
            <Workflow className="w-[15px] h-[15px]" />
            <span>Workflows</span>
          </button>

          <button
            type="button"
            data-testid="dock-domain-sentinel"
            onClick={() => openSpatialBoard('sentinel')}
            className={`dock-btn ${activeBoard?.domain === 'sentinel' ? 'primary-glow' : ''}`}
            title="Sentinel Watchdog & Permissões"
          >
            <Shield className="w-[15px] h-[15px]" />
            <span>Sentinel</span>
          </button>

          <div className="w-[1px] h-4 bg-white/12 mx-1.5 shrink-0" />

          <button
            type="button"
            data-testid="dock-toggle-assistant"
            onClick={() => setChatPanelOpen(!chatPanelOpen)}
            className={`dock-btn ${chatPanelOpen ? 'primary-glow' : ''}`}
            title="Abrir Assistente & Consola JARVIS (Ctrl+J)"
          >
            <MessageSquare className="w-[15px] h-[15px]" />
            <span>Assistente</span>
          </button>
        </nav>
      )}
    </div>
  );
};
