export interface VoiceShortcutKeyEventLike {
  altKey: boolean;
  ctrlKey: boolean;
  metaKey: boolean;
  repeat?: boolean;
  code?: string;
  key?: string;
  target?: {
    tagName?: string;
    isContentEditable?: boolean;
  } | null;
}

export function shouldTriggerOrbVoiceShortcut(event: VoiceShortcutKeyEventLike): boolean {
  if (!event.altKey || event.ctrlKey || event.metaKey || event.repeat) {
    return false;
  }
  const isSpace =
    event.code === 'Space' ||
    event.key === ' ' ||
    event.key === 'Spacebar' ||
    event.key === '\u00A0';
  if (!isSpace) {
    return false;
  }
  const tag = event.target?.tagName?.toUpperCase();
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || event.target?.isContentEditable) {
    return false;
  }
  return true;
}

export interface VoiceVisualMeta {
  status: string;
  label: string;
  orbLabel: string;
  shortLabel: string;
  hex: string;
  rgba: string;
  glowRgb: string;
  textClass: string;
  badgeClass: string;
  dotClass: string;
  isActive: boolean;
  isBusy: boolean;
  canCancel: boolean;
  canStopSpeaking: boolean;
}

export function getVoiceVisualMeta(
  voiceStatus: string,
  voiceError?: string | null,
): VoiceVisualMeta {
  switch (voiceStatus) {
    case 'connecting':
      return {
        status: voiceStatus,
        label: 'A ligar ao Gemini Live...',
        orbLabel: 'A LIGAR AO GEMINI LIVE...',
        shortLabel: 'A ligar',
        hex: '#38bdf8',
        rgba: 'rgba(56, 189, 248, 0.14)',
        glowRgb: 'rgba(56, 189, 248, 0.35)',
        textClass: 'text-sky-300',
        badgeClass: 'border-sky-400/40 bg-sky-500/15 text-sky-200',
        dotClass: 'bg-sky-400 animate-pulse',
        isActive: true,
        isBusy: true,
        canCancel: true,
        canStopSpeaking: false,
      };
    case 'preparing':
      return {
        status: voiceStatus,
        label: 'A preparar voz...',
        orbLabel: 'A PREPARAR MOTOR DE VOZ...',
        shortLabel: 'A preparar',
        hex: '#38bdf8',
        rgba: 'rgba(56, 189, 248, 0.14)',
        glowRgb: 'rgba(56, 189, 248, 0.35)',
        textClass: 'text-sky-300',
        badgeClass: 'border-sky-400/40 bg-sky-500/15 text-sky-200',
        dotClass: 'bg-sky-400 animate-pulse',
        isActive: true,
        isBusy: true,
        canCancel: true,
        canStopSpeaking: false,
      };
    case 'listening':
      return {
        status: voiceStatus,
        label: 'A aguardar fala...',
        orbLabel: 'A AGUARDAR FALA (VAD)...',
        shortLabel: 'A escutar',
        hex: '#10b981',
        rgba: 'rgba(16, 185, 129, 0.16)',
        glowRgb: 'rgba(16, 185, 129, 0.45)',
        textClass: 'text-emerald-400',
        badgeClass: 'border-emerald-400/45 bg-emerald-500/15 text-emerald-200',
        dotClass: 'bg-emerald-400 animate-pulse',
        isActive: true,
        isBusy: false,
        canCancel: true,
        canStopSpeaking: false,
      };
    case 'capturing':
      return {
        status: voiceStatus,
        label: 'A captar áudio...',
        orbLabel: 'A CAPTAR ÁUDIO...',
        shortLabel: 'A captar',
        hex: '#34d399',
        rgba: 'rgba(52, 211, 153, 0.2)',
        glowRgb: 'rgba(52, 211, 153, 0.55)',
        textClass: 'text-emerald-300',
        badgeClass: 'border-emerald-400/60 bg-emerald-500/25 text-emerald-100',
        dotClass: 'bg-rose-400 animate-ping',
        isActive: true,
        isBusy: true,
        canCancel: true,
        canStopSpeaking: false,
      };
    case 'transcribing':
      return {
        status: voiceStatus,
        label: 'A processar áudio...',
        orbLabel: 'GEMINI LIVE A PROCESSAR...',
        shortLabel: 'A transcrever',
        hex: '#f59e0b',
        rgba: 'rgba(245, 158, 11, 0.16)',
        glowRgb: 'rgba(245, 158, 11, 0.45)',
        textClass: 'text-amber-300',
        badgeClass: 'border-amber-400/45 bg-amber-500/15 text-amber-200',
        dotClass: 'bg-amber-400 animate-pulse',
        isActive: true,
        isBusy: true,
        canCancel: true,
        canStopSpeaking: false,
      };
    case 'thinking':
    case 'transcribed':
      return {
        status: voiceStatus,
        label: 'A processar pedido...',
        orbLabel: 'A PROCESSAR PEDIDO DE VOZ...',
        shortLabel: 'A pensar',
        hex: '#d99a6c',
        rgba: 'rgba(217, 154, 108, 0.16)',
        glowRgb: 'rgba(217, 154, 108, 0.4)',
        textClass: 'text-orange-200',
        badgeClass: 'border-orange-300/40 bg-orange-500/15 text-orange-100',
        dotClass: 'bg-orange-300 animate-pulse',
        isActive: true,
        isBusy: true,
        canCancel: true,
        canStopSpeaking: false,
      };
    case 'speaking':
      return {
        status: voiceStatus,
        label: 'A reproduzir resposta...',
        orbLabel: 'GEMINI LIVE A FALAR...',
        shortLabel: 'A falar',
        hex: '#38bdf8',
        rgba: 'rgba(56, 189, 248, 0.18)',
        glowRgb: 'rgba(56, 189, 248, 0.5)',
        textClass: 'text-cyan-300',
        badgeClass: 'border-cyan-400/50 bg-cyan-500/18 text-cyan-100',
        dotClass: 'bg-cyan-400 animate-pulse',
        isActive: true,
        isBusy: true,
        canCancel: true,
        canStopSpeaking: true,
      };
    case 'error':
      return {
        status: voiceStatus,
        label: voiceError ? `Erro: ${voiceError}` : 'Erro no sistema de voz',
        orbLabel: 'ERRO NO SISTEMA DE VOZ',
        shortLabel: 'Erro de voz',
        hex: '#f43f5e',
        rgba: 'rgba(244, 63, 94, 0.16)',
        glowRgb: 'rgba(244, 63, 94, 0.45)',
        textClass: 'text-rose-300',
        badgeClass: 'border-rose-500/45 bg-rose-500/15 text-rose-200',
        dotClass: 'bg-rose-400',
        isActive: false,
        isBusy: false,
        canCancel: false,
        canStopSpeaking: false,
      };
    case 'idle':
      return {
        status: voiceStatus,
        label: 'Voz em espera',
        orbLabel: 'VOZ PRONTA // EM ESPERA',
        shortLabel: 'Em espera',
        hex: '#10b981',
        rgba: 'rgba(16, 185, 129, 0.12)',
        glowRgb: 'rgba(16, 185, 129, 0.28)',
        textClass: 'text-emerald-300',
        badgeClass: 'border-emerald-400/35 bg-emerald-500/10 text-emerald-200',
        dotClass: 'bg-emerald-400',
        isActive: true,
        isBusy: false,
        canCancel: false,
        canStopSpeaking: false,
      };
    case 'offline':
    default:
      return {
        status: 'offline',
        label: 'Microfone desligado',
        orbLabel: 'SISTEMA OPERACIONAL // AGUARDANDO',
        shortLabel: 'Desligado',
        hex: '#64748b',
        rgba: 'rgba(100, 116, 139, 0.1)',
        glowRgb: 'rgba(100, 116, 139, 0.15)',
        textClass: 'text-slate-300',
        badgeClass: 'border-slate-700/80 bg-[#0f1722] text-slate-200 hover:border-slate-600 hover:text-white',
        dotClass: 'bg-slate-500',
        isActive: false,
        isBusy: false,
        canCancel: false,
        canStopSpeaking: false,
      };
  }
}
