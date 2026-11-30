import React, { useState } from 'react';
import {
  Activity,
  ArrowRight,
  BookOpen,
  Bot,
  Code2,
  Database,
  Mic,
  MicOff,
  Send,
  Shield,
  Sparkles,
  Square,
  Volume2,
  VolumeX,
  Workflow,
  X,
} from 'lucide-react';
import { HologramCore } from '../workspace/HologramCore';
import { getVoiceVisualMeta } from '../workspace/voiceUi';
import { CANONICAL_AGENTS, type CanonicalAgentId, type UnifiedDomain } from '../workspace/unifiedNavigation.ts';
import { validateDashboardPromptSubmission } from '../sync/phase5Guards';
import type {
  ObsidianVaultStatus,
  ProjectContextData,
  SentinelStatusData,
  VaultDiagnosticsData,
  VoiceCaptureMode,
  VoiceLanguage,
} from '../../protocol/websocket';
import type { StudyDocument } from '../study/types';
import { OllamaStatusBadge, useOllamaOnboarding } from '../ollama';

interface UnifiedDashboardViewProps {
  isConnected?: boolean;
  studyDocuments: StudyDocument[];
  projectContext: ProjectContextData | null;
  projectFilesCount: number;
  notesCount: number;
  obsidianVaultStatus?: ObsidianVaultStatus | null;
  vaultDiagnostics: VaultDiagnosticsData | null;
  missionsCount: number;
  activeMissionsCount: number;
  sentinelStatus: SentinelStatusData | null;
  voiceStatus: string;
  voiceMode?: VoiceCaptureMode;
  voiceLanguage?: VoiceLanguage;
  voiceError?: string | null;
  voiceTtsEnabled?: boolean;
  onToggleVoice: () => void;
  onStartSingleVoice?: () => void;
  onSetVoiceLanguage?: (lang: VoiceLanguage) => void;
  onToggleTts?: (enabled: boolean) => void;
  onCancelVoice?: () => void;
  onStopSpeaking?: () => void;
  onClearVoiceError?: () => void;
  onSelectDomain: (domain: UnifiedDomain) => void;
  onOpenAssistant: (prompt?: string, agentId?: CanonicalAgentId) => void;
  onOpenOllamaModal?: () => void;
}

/**
 * Unified Home / Dashboard integrating the JARVIS orb, quick specialist command launcher,
 * Ollama local AI health, and live operational summaries for every domain.
 */
export const UnifiedDashboardView: React.FC<UnifiedDashboardViewProps> = ({
  studyDocuments,
  projectContext,
  projectFilesCount,
  notesCount,
  obsidianVaultStatus,
  vaultDiagnostics,
  missionsCount,
  activeMissionsCount,
  sentinelStatus,
  voiceStatus,
  voiceMode = 'hands_free',
  voiceLanguage = 'auto',
  voiceError = null,
  voiceTtsEnabled = true,
  onToggleVoice,
  onStartSingleVoice,
  onSetVoiceLanguage,
  onToggleTts,
  onCancelVoice,
  onStopSpeaking,
  onClearVoiceError,
  onSelectDomain,
  onOpenAssistant,
  onOpenOllamaModal,
  isConnected = true,
}) => {
  const [quickPrompt, setQuickPrompt] = useState('');
  const [promptError, setPromptError] = useState<string | null>(null);
  const [selectedAgent, setSelectedAgent] = useState<CanonicalAgentId | null>(null);
  const onboarding = useOllamaOnboarding();
  const voiceMeta = getVoiceVisualMeta(voiceStatus, voiceError);

  const latestStudy = studyDocuments[0];

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const check = validateDashboardPromptSubmission({
      text: quickPrompt,
      isConnected,
    });
    if (!check.valid) {
      setPromptError(check.error || 'Pedido inválido.');
      return;
    }
    const cleaned = quickPrompt.trim();
    setPromptError(null);
    onOpenAssistant(cleaned, selectedAgent ?? undefined);
    setQuickPrompt('');
  };

  const domainCards: Array<{
    id: UnifiedDomain;
    title: string;
    metric: string;
    detail: string;
    action: string;
    icon: React.ComponentType<{ className?: string }>;
    tone: string;
  }> = [
    {
      id: 'study',
      title: 'Estudos',
      metric: `${studyDocuments.length} materiais`,
      detail: latestStudy ? `Último aberto: ${latestStudy.title}` : 'Biblioteca pronta para PDFs e aulas',
      action: 'Abrir leitor',
      icon: BookOpen,
      tone: 'text-sky-300 border-sky-400/25 bg-sky-500/10',
    },
    {
      id: 'project',
      title: 'Código & Projetos',
      metric: projectContext?.project_name || 'Sem projeto aberto',
      detail: projectContext
        ? `${projectFilesCount} ficheiros carregados`
        : 'Escolhe ou cria um projeto no editor Monaco',
      action: 'Abrir editor',
      icon: Code2,
      tone: 'text-cyan-300 border-cyan-400/25 bg-cyan-500/10',
    },
    {
      id: 'obsidian',
      title: 'Conhecimento',
      metric:
        obsidianVaultStatus?.state === 'error'
          ? 'Vault inacessível'
          : obsidianVaultStatus?.state === 'connected'
          ? `${obsidianVaultStatus.vault_name || 'Obsidian'} · ${notesCount} notas`
          : 'Nenhum Vault associado',
      detail:
        obsidianVaultStatus?.state === 'error'
          ? obsidianVaultStatus.error_message || 'Pasta indisponível. Seleciona outro Vault.'
          : obsidianVaultStatus?.state === 'connected'
          ? vaultDiagnostics
            ? `Qualidade média: ${vaultDiagnostics.quality_average.toFixed(1)}%`
            : obsidianVaultStatus.display_location || 'Cofre associado em modo só leitura'
          : 'Associa a pasta do teu Vault Obsidian (só leitura)',
      action: obsidianVaultStatus?.state === 'connected' ? 'Explorar cofre' : 'Associar Vault',
      icon: Database,
      tone: 'text-indigo-300 border-indigo-400/25 bg-indigo-500/10',
    },
    {
      id: 'workflow',
      title: 'Workflows',
      metric: 'Studio Visual',
      detail: 'Geração assistida por IA, nós, ligações e execuções',
      action: 'Abrir Studio',
      icon: Workflow,
      tone: 'text-teal-300 border-teal-400/25 bg-teal-500/10',
    },
    {
      id: 'missions',
      title: 'Missões',
      metric: `${activeMissionsCount} ativas / ${missionsCount} total`,
      detail: 'Orquestração Alex, Clara, Devon & Quinn, DAG e Debates',
      action: 'Ver missões',
      icon: Activity,
      tone: 'text-amber-300 border-amber-400/25 bg-amber-500/10',
    },
    {
      id: 'sentinel',
      title: 'Sentinel',
      metric: `Postura ${sentinelStatus?.posture || 'GOOD'}`,
      detail:
        sentinelStatus?.status === 'RUNNING'
          ? 'Monitorização contínua ativa'
          : 'Auditoria e permissões de segurança',
      action: 'Abrir painel',
      icon: Shield,
      tone: 'text-emerald-300 border-emerald-400/25 bg-emerald-500/10',
    },
  ];

  return (
    <div
      data-testid="unified-dashboard-view"
      className="flex h-full flex-col overflow-y-auto bg-[#080c12] p-5"
    >
      <div className="mx-auto flex w-full max-w-[1360px] flex-col gap-5">
        {/* Hero strip combining HologramCore orb + Command Launcher */}
        <section className="grid gap-4 rounded-xl border border-slate-800/80 bg-[#0b111a] p-5 md:grid-cols-[260px_minmax(0,1fr)] md:items-center">
          <div className="flex flex-col items-center justify-center rounded-lg border border-slate-800/80 bg-[#080c12] px-3 py-4">
            <HologramCore embedded />
          </div>

          <div className="flex min-w-0 flex-col gap-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="inline-flex items-center gap-1.5 text-xs font-medium text-[#e5a87a]">
                  <Sparkles className="h-3.5 w-3.5" />
                  <span>Centro de Operações JARVIS OS</span>
                </div>
                <h1 className="mt-1 text-xl font-semibold tracking-tight text-slate-50">
                  Workspace Unificado
                </h1>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {onboarding.supported && onOpenOllamaModal && (
                  <OllamaStatusBadge
                    diagnostic={onboarding.diagnostic}
                    pullStatus={onboarding.pullStatus}
                    loading={onboarding.loading}
                    onClick={onOpenOllamaModal}
                  />
                )}
                {onSetVoiceLanguage && (
                  <div
                    className="inline-flex h-8.5 items-center rounded-md border border-slate-700/80 bg-[#0f1722] p-0.5 text-[11px]"
                    title="Idioma de voz (Auto / Português / Inglês)"
                  >
                    {(['auto', 'pt', 'en'] as VoiceLanguage[]).map((lang) => (
                      <button
                        key={lang}
                        type="button"
                        onClick={() => onSetVoiceLanguage(lang)}
                        className={`rounded px-2 py-1 font-medium uppercase transition cursor-pointer ${
                          voiceLanguage === lang
                            ? 'bg-sky-500/20 text-sky-200'
                            : 'text-slate-400 hover:text-slate-200'
                        }`}
                      >
                        {lang}
                      </button>
                    ))}
                  </div>
                )}
                {onToggleTts && (
                  <button
                    type="button"
                    onClick={() => onToggleTts(!voiceTtsEnabled)}
                    title={voiceTtsEnabled ? 'Resposta falada (TTS) ativa' : 'Resposta falada (TTS) silenciada'}
                    className={`inline-flex h-8.5 w-8.5 items-center justify-center rounded-md border transition cursor-pointer ${
                      voiceTtsEnabled
                        ? 'border-cyan-500/35 bg-cyan-500/12 text-cyan-200'
                        : 'border-slate-700/80 bg-[#0f1722] text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {voiceTtsEnabled ? <Volume2 className="h-3.5 w-3.5" /> : <VolumeX className="h-3.5 w-3.5" />}
                  </button>
                )}
                {onStartSingleVoice && !voiceMeta.isActive && (
                  <button
                    type="button"
                    onClick={onStartSingleVoice}
                    data-testid="voice-single-btn"
                    className="inline-flex h-8.5 items-center gap-1.5 rounded-md border border-slate-700/80 bg-[#0f1722] px-2.5 text-xs font-medium text-slate-200 hover:border-slate-600 hover:text-white transition cursor-pointer"
                    title="Captar apenas 1 comando de voz (modo normal)"
                  >
                    <Mic className="h-3.5 w-3.5 text-sky-400" />
                    <span>Voz 1x</span>
                  </button>
                )}
                <button
                  type="button"
                  onClick={onToggleVoice}
                  data-testid="voice-handsfree-btn"
                  className={`inline-flex h-8.5 items-center gap-1.5 rounded-md border px-3 text-xs font-medium whitespace-nowrap transition cursor-pointer ${voiceMeta.badgeClass}`}
                  title={voiceMeta.label}
                >
                  <span className={`h-2 w-2 rounded-full ${voiceMeta.dotClass}`} />
                  {voiceMeta.isActive ? (
                    <Mic className="h-3.5 w-3.5" />
                  ) : (
                    <MicOff className="h-3.5 w-3.5 opacity-75" />
                  )}
                  <span>
                    {voiceMeta.isActive
                      ? `${voiceMode === 'single' ? 'Voz 1x' : 'Hands-Free'} · ${voiceMeta.shortLabel}`
                      : voiceStatus === 'error'
                      ? 'Voz · Erro'
                      : 'Voz Hands-Free'}
                  </span>
                </button>
                {voiceMeta.canStopSpeaking && onStopSpeaking && (
                  <button
                    type="button"
                    onClick={onStopSpeaking}
                    data-testid="voice-stop-speaking-btn"
                    className="inline-flex h-8.5 items-center gap-1 rounded-md border border-cyan-400/50 bg-cyan-500/20 px-2.5 text-xs font-medium text-cyan-100 hover:bg-cyan-500/30 transition cursor-pointer"
                    title="Interromper reprodução TTS"
                  >
                    <Square className="h-3 w-3 fill-current" />
                    <span>Parar</span>
                  </button>
                )}
                {!voiceMeta.canStopSpeaking && voiceMeta.canCancel && voiceStatus !== 'listening' && onCancelVoice && (
                  <button
                    type="button"
                    onClick={onCancelVoice}
                    data-testid="voice-cancel-btn"
                    className="inline-flex h-8.5 items-center gap-1 rounded-md border border-amber-400/45 bg-amber-500/15 px-2.5 text-xs font-medium text-amber-200 hover:bg-amber-500/25 transition cursor-pointer"
                    title="Cancelar operação de voz"
                  >
                    <Square className="h-3 w-3" />
                    <span>Cancelar</span>
                  </button>
                )}
              </div>
            </div>
            {voiceStatus === 'error' && voiceError && (
              <div
                data-testid="voice-error-banner"
                className="flex items-center justify-between gap-2 rounded-md border border-rose-500/40 bg-rose-500/12 px-3 py-1.5 text-xs text-rose-200"
              >
                <span>{voiceError}</span>
                {onClearVoiceError && (
                  <button
                    type="button"
                    onClick={onClearVoiceError}
                    className="rounded p-0.5 text-rose-300 hover:bg-rose-500/20 hover:text-white cursor-pointer"
                    aria-label="Fechar erro de voz"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                )}
              </div>
            )}

            <form onSubmit={handleSubmit} className="flex flex-col gap-2.5">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="inline-flex items-center gap-1 text-xs font-medium text-slate-300 mr-1">
                  <Bot className="h-3.5 w-3.5 text-sky-400" />
                  <span>Agente:</span>
                </span>
                {CANONICAL_AGENTS.map((agent) => {
                  const isSelected = selectedAgent === agent.id;
                  return (
                    <button
                      key={agent.id}
                      type="button"
                      onClick={() => setSelectedAgent(isSelected ? null : agent.id)}
                      className={`rounded-md border px-2.5 py-1 text-xs font-medium transition cursor-pointer ${
                        isSelected
                          ? agent.badgeClasses
                          : 'border-slate-700/80 bg-[#0f1722] text-slate-300 hover:border-slate-600 hover:text-white'
                      }`}
                      title={agent.role}
                    >
                      {agent.name} · {agent.role.split(',')[0]}
                    </button>
                  );
                })}
              </div>

              <div className="flex items-center gap-2">
                <input
                  type="text"
                  value={quickPrompt}
                  onChange={(e) => {
                    setQuickPrompt(e.target.value);
                    if (promptError) setPromptError(null);
                  }}
                  placeholder={
                    selectedAgent
                      ? `Escreve uma tarefa para ${CANONICAL_AGENTS.find((a) => a.id === selectedAgent)?.name}...`
                      : 'Pede ao JARVIS ou escolhe Alex, Clara, Devon ou Quinn...'
                  }
                  className="h-9.5 min-w-0 flex-1 rounded-md border border-slate-700/80 bg-[#0f1722] px-3 text-xs text-slate-100 placeholder-slate-400 outline-none focus:border-sky-400/60"
                />
                <button
                  type="submit"
                  disabled={!quickPrompt.trim()}
                  className="inline-flex h-9.5 shrink-0 items-center gap-1.5 rounded-md bg-sky-500 px-4 text-xs font-semibold text-slate-950 transition hover:bg-sky-400 disabled:cursor-not-allowed disabled:opacity-45 cursor-pointer"
                >
                  <Send className="h-3.5 w-3.5" />
                  <span>Enviar</span>
                </button>
              </div>
              {promptError && (
                <div
                  data-testid="dashboard-prompt-error"
                  className="rounded-md border border-rose-500/40 bg-rose-950/35 px-3 py-1.5 text-xs text-rose-200"
                >
                  {promptError}
                </div>
              )}
            </form>
          </div>
        </section>

        {/* Domain Operational Cards */}
        <section className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {domainCards.map((card) => {
            const Icon = card.icon;
            return (
              <button
                key={card.id}
                type="button"
                onClick={() => onSelectDomain(card.id)}
                className="group flex flex-col justify-between rounded-xl border border-slate-800/90 bg-[#0b111a] p-4 text-left transition hover:border-sky-400/40 hover:bg-[#0f1722] cursor-pointer"
              >
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <div className={`inline-flex h-8 w-8 items-center justify-center rounded-lg border ${card.tone}`}>
                      <Icon className="h-4 w-4" />
                    </div>
                    <span className="inline-flex items-center gap-1 text-xs font-medium text-slate-300 group-hover:text-sky-300 transition">
                      <span>{card.action}</span>
                      <ArrowRight className="h-3.5 w-3.5 transition-transform group-hover:translate-x-0.5" />
                    </span>
                  </div>
                  <h2 className="mt-3 text-sm font-semibold text-slate-50">{card.title}</h2>
                  <p className="mt-0.5 text-xs font-semibold text-sky-300 truncate">{card.metric}</p>
                </div>
                <p className="mt-2.5 text-xs leading-relaxed text-slate-400 line-clamp-2">{card.detail}</p>
              </button>
            );
          })}
        </section>
      </div>
    </div>
  );
};
