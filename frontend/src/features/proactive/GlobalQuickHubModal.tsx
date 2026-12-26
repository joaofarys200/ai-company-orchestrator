import React, { useEffect, useState } from 'react';
import {
  Bell,
  BookOpen,
  Code2,
  Layers,
  Loader2,
  Mic,
  MicOff,
  Monitor,
  Plug,
  Radio,
  Send,
  Shield,
  Sparkles,
  X,
} from 'lucide-react';
import { useAppSession } from '../../context/AppSessionContext';
import { operationSyncStore } from '../sync/operationSyncStore';
import { deriveSwarmRunMetrics, invokeSwarmLaunch } from '../swarm/swarmApi';
import {
  formatProactiveTimestamp,
  invokeProactiveGetState,
  invokeProactiveMarkBriefingRead,
  type ProactiveStatePayload,
} from './proactiveApi';

interface GlobalQuickHubModalProps {
  isOpen: boolean;
  onClose: () => void;
}

export const GlobalQuickHubModal: React.FC<GlobalQuickHubModalProps> = ({
  isOpen,
  onClose,
}) => {
  const {
    sendDirective,
    setChatPanelOpen,
    openSpatialBoard,
    orchestrationRuns,
    voiceStatus,
    voiceMode,
    toggleVoice,
  } = useAppSession();

  const [input, setInput] = useState('');
  const [proactiveState, setProactiveState] = useState<ProactiveStatePayload | null>(null);
  const [launchingSwarm, setLaunchingSwarm] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);

  useEffect(() => {
    if (!isOpen) return;
    setErrorText(null);
    void invokeProactiveGetState(10).then((res) => {
      if (res.ok && res.state) {
        setProactiveState(res.state);
      }
    });
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  const activeSwarmSubagents = orchestrationRuns.reduce(
    (acc, r) => acc + deriveSwarmRunMetrics(r).runningSteps,
    0
  );
  const unreadBriefings = (proactiveState?.briefings ?? [])
    .filter((b) => !b.read)
    .slice(0, 3);
  const voiceActive = voiceStatus !== 'offline' && voiceStatus !== 'error';

  const handleSendDirective = (e?: React.FormEvent) => {
    e?.preventDefault();
    const trimmed = input.trim();
    if (!trimmed) return;
    sendDirective(trimmed);
    setChatPanelOpen(true);
    setInput('');
    onClose();
  };

  const handleLaunchAsSwarm = async () => {
    const trimmed = input.trim();
    if (trimmed.length < 4) {
      setErrorText('Escreve pelo menos 4 caracteres para decompor em Agent Swarm.');
      return;
    }
    setLaunchingSwarm(true);
    setErrorText(null);
    try {
      const res = await invokeSwarmLaunch({
        goal: trimmed,
        roles: ['research', 'coding', 'browser_qa', 'document'],
        maxConcurrency: 4,
        autoExecute: true,
        reasoningMode: 'auto',
        llmProvider: 'auto',
      });
      if (!res.ok) {
        setErrorText(res.error || 'Falha ao iniciar Agent Swarm.');
        return;
      }
      if (res.run && res.run.run_id) {
        operationSyncStore.ingestOrchestrationStatus(res.run);
      }
      setInput('');
      openSpatialBoard('swarm');
      onClose();
    } finally {
      setLaunchingSwarm(false);
    }
  };

  const handleJump = (domain: 'swarm' | 'proactive' | 'mcp' | 'study' | 'project' | 'computer' | 'sentinel') => {
    openSpatialBoard(domain);
    onClose();
  };

  return (
    <div
      data-testid="global-quick-hub-modal"
      className="fixed inset-0 z-[75] flex items-start justify-center bg-black/65 pt-[10vh] px-4 backdrop-blur-md"
      onClick={onClose}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-2xl overflow-hidden rounded-2xl border border-white/[0.12] bg-[#0e1016]/98 shadow-[0_28px_90px_rgba(0,0,0,0.75)]"
      >
        {/* Top Spotlight Input */}
        <form
          onSubmit={handleSendDirective}
          className="flex items-center gap-2.5 border-b border-white/[0.08] px-4 py-3.5"
        >
          <Sparkles className="h-4 w-4 text-[#e2a878] shrink-0" />
          <input
            autoFocus
            type="text"
            data-testid="quick-hub-input"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="Pergunta ao JARVIS ou lança um Agent Swarm paralelo…"
            className="flex-1 bg-transparent text-[14px] text-[#f5f5f7] placeholder:text-[#636366] outline-none"
          />

          <button
            type="button"
            onClick={() =>
              toggleVoice(!voiceActive, {
                mode: voiceMode === 'single' ? 'single' : 'hands_free',
              })
            }
            className={`inline-flex h-8 w-8 items-center justify-center rounded-full border transition cursor-pointer ${
              voiceActive
                ? 'border-[#30d158]/45 bg-[#30d158]/18 text-[#6ee7b7]'
                : 'border-white/[0.10] bg-white/[0.05] text-[#e2a878] hover:bg-[#e2a878]/15'
            }`}
            title="Alternar Voz Gemini Live"
          >
            {voiceActive ? <Mic className="h-3.5 w-3.5" /> : <MicOff className="h-3.5 w-3.5" />}
          </button>

          <button
            type="button"
            disabled={launchingSwarm || input.trim().length < 4}
            onClick={() => void handleLaunchAsSwarm()}
            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#e2a878]/40 bg-[#e2a878]/16 px-2.5 text-[11.5px] font-semibold text-[#fae1ca] hover:bg-[#e2a878]/25 transition cursor-pointer disabled:opacity-40"
          >
            {launchingSwarm ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Layers className="h-3.5 w-3.5" />
            )}
            <span>Swarm</span>
          </button>

          <button
            type="submit"
            disabled={!input.trim()}
            className="inline-flex h-8 items-center gap-1 rounded-lg bg-[#e2a878] hover:bg-[#ebb78d] px-3 text-[11.5px] font-semibold text-[#0c0d10] transition cursor-pointer disabled:opacity-40"
          >
            <Send className="h-3 w-3" />
            <span>Enviar</span>
          </button>

          <button
            type="button"
            onClick={onClose}
            aria-label="Fechar Paleta Rápida"
            className="inline-flex h-7 w-7 items-center justify-center rounded-lg text-[#8e8e93] hover:bg-white/[0.07] hover:text-white cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </form>

        {errorText && (
          <div className="border-b border-[#ff453a]/25 bg-[#ff453a]/10 px-4 py-2 text-[11.5px] text-[#ffb3ae]">
            {errorText}
          </div>
        )}

        {/* Live Status & Unread Briefings */}
        <div className="p-4 space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            <button
              type="button"
              onClick={() => handleJump('swarm')}
              className="flex items-center justify-between rounded-xl border border-white/[0.08] bg-white/[0.03] px-3.5 py-2.5 text-left hover:border-[#e2a878]/40 hover:bg-white/[0.05] transition cursor-pointer"
            >
              <div className="flex items-center gap-2.5">
                <Layers className="h-4 w-4 text-[#e2a878]" />
                <div>
                  <div className="text-[12px] font-semibold text-[#f5f5f7]">Agent Swarms</div>
                  <div className="text-[11px] text-[#8e8e93]">
                    {activeSwarmSubagents > 0
                      ? `${activeSwarmSubagents} subagentes ativos agora`
                      : `${orchestrationRuns.length} execuções registadas`}
                  </div>
                </div>
              </div>
              <span className="text-[10.5px] text-[#e2a878]">Abrir →</span>
            </button>

            <button
              type="button"
              onClick={() => handleJump('proactive')}
              className="flex items-center justify-between rounded-xl border border-white/[0.08] bg-white/[0.03] px-3.5 py-2.5 text-left hover:border-[#30d158]/40 hover:bg-white/[0.05] transition cursor-pointer"
            >
              <div className="flex items-center gap-2.5">
                <Radio className="h-4 w-4 text-[#30d158]" />
                <div>
                  <div className="text-[12px] font-semibold text-[#f5f5f7]">Agentes Proativos</div>
                  <div className="text-[11px] text-[#8e8e93]">
                    {proactiveState
                      ? `${proactiveState.active_agents_count} ativos · ${proactiveState.unread_briefings_count} por ler`
                      : 'System Tray daemon'}
                  </div>
                </div>
              </div>
              <span className="text-[10.5px] text-[#6ee7b7]">Abrir →</span>
            </button>
          </div>

          {/* Unread Briefings Quick Preview */}
          {unreadBriefings.length > 0 && (
            <div className="space-y-2">
              <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wider text-[#8e8e93]">
                <span className="inline-flex items-center gap-1.5">
                  <Bell className="h-3 w-3 text-[#e2a878]" />
                  <span>Briefings Recentes em Segundo Plano</span>
                </span>
              </div>
              <div className="space-y-1.5">
                {unreadBriefings.map((b) => (
                  <div
                    key={b.id}
                    className="flex items-start justify-between gap-3 rounded-xl border border-[#e2a878]/25 bg-[#141317] px-3 py-2.5"
                  >
                    <div className="min-w-0">
                      <div className="text-[12px] font-semibold text-[#f5f5f7] truncate">
                        {b.title}
                      </div>
                      <p className="mt-0.5 line-clamp-2 text-[11px] text-[#aeaeb2]">
                        {b.summary}
                      </p>
                      <span className="mt-1 inline-block font-mono text-[10px] text-[#636366]">
                        {b.agent_name} · {formatProactiveTimestamp(b.created_at)}
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() => {
                        void invokeProactiveMarkBriefingRead(b.id).then((res) => {
                          if (res.ok && res.state) setProactiveState(res.state);
                        });
                      }}
                      className="shrink-0 rounded-md border border-white/[0.08] bg-white/[0.04] px-2 py-1 text-[10.5px] text-[#d1d1d6] hover:bg-white/[0.09] cursor-pointer"
                    >
                      Lido
                    </button>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Quick Jump Strip */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.07] pt-3">
            <div className="flex flex-wrap items-center gap-1.5">
              {(
                [
                  { id: 'mcp', label: 'Conectores MCP', Icon: Plug },
                  { id: 'study', label: 'Estudos', Icon: BookOpen },
                  { id: 'project', label: 'Código', Icon: Code2 },
                  { id: 'computer', label: 'Ecrã', Icon: Monitor },
                  { id: 'sentinel', label: 'Sentinel', Icon: Shield },
                ] as const
              ).map(({ id, label, Icon }) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => handleJump(id)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-white/[0.07] bg-white/[0.03] px-2.5 py-1 text-[11px] text-[#aeaeb2] hover:bg-white/[0.08] hover:text-white transition cursor-pointer"
                >
                  <Icon className="h-3 w-3" />
                  <span>{label}</span>
                </button>
              ))}
            </div>
            <span className="font-mono text-[10px] text-[#636366]">
              Alt+Space (Global) · Esc para fechar
            </span>
          </div>
        </div>
      </div>
    </div>
  );
};
