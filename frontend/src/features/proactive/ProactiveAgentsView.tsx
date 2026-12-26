import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  Bell,
  BookOpen,
  CheckCheck,
  Clock,
  FolderGit2,
  Keyboard,
  Loader2,
  PanelRightClose,
  PanelRightOpen,
  Pause,
  Play,
  Radio,
  RefreshCw,
  Shield,
  Sun,
} from 'lucide-react';
import { useAppSession } from '../../context/AppSessionContext';
import { isTauriRuntime } from '../../transport/JarvisTransport';
import {
  formatProactiveTimestamp,
  invokeProactiveGetState,
  invokeProactiveMarkAllBriefingsRead,
  invokeProactiveMarkBriefingRead,
  invokeProactiveRunAgentNow,
  invokeProactiveSetSettings,
  invokeProactiveToggleAgent,
  summarizeProactiveState,
  type ProactiveAgentConfig,
  type ProactiveBriefingItem,
  type ProactiveStatePayload,
} from './proactiveApi';

function AgentIcon({ agentId }: { agentId: string }) {
  switch (agentId) {
    case 'daily_briefing':
      return <Sun className="h-4 w-4 text-[#e2a878]" />;
    case 'lecture_auto_synth':
      return <BookOpen className="h-4 w-4 text-sky-300" />;
    case 'project_watcher':
      return <FolderGit2 className="h-4 w-4 text-emerald-300" />;
    case 'sentinel_patrol':
      return <Shield className="h-4 w-4 text-amber-300" />;
    default:
      return <Radio className="h-4 w-4 text-[#e2a878]" />;
  }
}

function triggerBadgeText(agent: ProactiveAgentConfig): string {
  if (agent.trigger_kind === 'schedule' && agent.schedule_cron) {
    return `Agenda (${agent.schedule_cron})`;
  }
  if (agent.trigger_kind === 'file_watch') {
    return `File Watch · ${agent.interval_minutes}m`;
  }
  return `Intervalo · ${agent.interval_minutes}m`;
}

export const ProactiveAgentsView: React.FC = () => {
  const { chatPanelOpen, setChatPanelOpen } = useAppSession();
  const [state, setState] = useState<ProactiveStatePayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [runningAgentId, setRunningAgentId] = useState<string | null>(null);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [expandedBriefingId, setExpandedBriefingId] = useState<string | null>(null);

  const loadState = useCallback(async () => {
    setLoading(true);
    const res = await invokeProactiveGetState(50);
    if (res.ok && res.state) {
      setState(res.state);
      setErrorBanner(null);
    } else {
      setErrorBanner(res.error || 'Daemon de Agentes Proativos indisponível.');
    }
    setLoading(false);
  }, []);

  useEffect(() => {
    void loadState();

    if (!isTauriRuntime()) return;
    let disposed = false;
    const unlisteners: Array<() => void> = [];

    void import('@tauri-apps/api/event')
      .then(async ({ listen }) => {
        const un1 = await listen<ProactiveStatePayload>('jarvis:proactive_state', (ev) => {
          if (!disposed && ev.payload) {
            setState(ev.payload);
          }
        });
        const un2 = await listen<ProactiveBriefingItem>('jarvis:proactive_briefing', (ev) => {
          if (!disposed && ev.payload) {
            setState((prev) => {
              if (!prev) return prev;
              const deduped = [
                ev.payload,
                ...prev.briefings.filter((b) => b.id !== ev.payload.id),
              ].slice(0, 50);
              const unreadCount = deduped.filter((b) => !b.read).length;
              return {
                ...prev,
                briefings: deduped,
                unread_briefings_count: unreadCount,
              };
            });
          }
        });
        if (disposed) {
          un1();
          un2();
        } else {
          unlisteners.push(un1, un2);
        }
      })
      .catch(() => {
        // Non-fatal in stubbed environments
      });

    return () => {
      disposed = true;
      for (const fn of unlisteners) fn();
    };
  }, [loadState]);

  const summary = useMemo(() => summarizeProactiveState(state), [state]);

  const visibleBriefings = useMemo(() => {
    const items = state?.briefings ?? [];
    return unreadOnly ? items.filter((b) => !b.read) : items;
  }, [state?.briefings, unreadOnly]);

  const handleToggleAgent = async (agent: ProactiveAgentConfig) => {
    const res = await invokeProactiveToggleAgent({
      agentId: agent.id,
      enabled: !agent.enabled,
    });
    if (res.ok && res.state) {
      setState(res.state);
      setErrorBanner(null);
    } else {
      setErrorBanner(res.error || 'Falha ao atualizar agente proativo.');
    }
  };

  const handleRunAgentNow = async (agentId: string) => {
    setRunningAgentId(agentId);
    setErrorBanner(null);
    try {
      const res = await invokeProactiveRunAgentNow(agentId);
      if (!res.ok) {
        setErrorBanner(res.error || 'Falha ao executar agente proativo.');
      } else {
        await loadState();
      }
    } finally {
      setRunningAgentId(null);
    }
  };

  const handleSetSettings = async (patch: { closeToTray?: boolean; paused?: boolean }) => {
    const res = await invokeProactiveSetSettings(patch);
    if (res.ok && res.state) {
      setState(res.state);
      setErrorBanner(null);
    } else {
      setErrorBanner(res.error || 'Falha ao guardar definições do daemon.');
    }
  };

  const handleMarkRead = async (briefingId: string) => {
    const res = await invokeProactiveMarkBriefingRead(briefingId);
    if (res.ok && res.state) {
      setState(res.state);
    }
  };

  const handleMarkAllRead = async () => {
    const res = await invokeProactiveMarkAllBriefingsRead();
    if (res.ok && res.state) {
      setState(res.state);
    }
  };

  return (
    <div
      data-testid="proactive-agents-view"
      className="flex h-full w-full flex-col overflow-hidden bg-[#090a0d] text-[#f5f5f7]"
    >
      {/* Dedicated Single 52px Apple Glass Header */}
      <header className="h-[52px] shrink-0 glass-bar border-b hairline px-5 flex items-center justify-between gap-4">
        <div className="flex items-center gap-2.5 min-w-0">
          <div className="flex h-7 w-7 items-center justify-center rounded-lg border border-[#30d158]/35 bg-[#30d158]/14 text-[#6ee7b7] shrink-0">
            <Radio className="h-4 w-4" />
          </div>
          <h1 className="text-[13.5px] font-semibold text-[#f5f5f7] truncate">
            Agentes Proativos
          </h1>
          <span
            data-testid="proactive-daemon-badge"
            className={`hidden sm:inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[10.5px] font-semibold ${
              !state
                ? 'border-white/10 bg-white/[0.04] text-[#8e8e93]'
                : state.paused
                  ? 'border-[#ff9f0a]/35 bg-[#ff9f0a]/14 text-[#ffd599]'
                  : 'border-[#30d158]/35 bg-[#30d158]/14 text-[#6ee7b7]'
            }`}
          >
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                !state
                  ? 'bg-[#8e8e93]'
                  : state.paused
                    ? 'bg-[#ff9f0a]'
                    : 'bg-[#30d158] animate-pulse'
              }`}
            />
            <span>{summary.daemonModeLabel}</span>
          </span>
          <span className="hidden md:inline-flex items-center gap-1 rounded-full border border-white/[0.08] bg-white/[0.04] px-2.5 py-0.5 text-[10.5px] font-mono text-[#aeaeb2]">
            <Keyboard className="h-3 w-3 text-[#e2a878]" />
            <span>{state?.global_shortcut || 'Alt+Space'}</span>
          </span>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          {state && (
            <button
              type="button"
              data-testid="proactive-pause-toggle"
              onClick={() => void handleSetSettings({ paused: !state.paused })}
              className={`inline-flex h-8 items-center gap-1.5 rounded-lg border px-3 text-[11.5px] font-medium transition cursor-pointer ${
                state.paused
                  ? 'border-[#30d158]/35 bg-[#30d158]/14 text-[#6ee7b7] hover:bg-[#30d158]/22'
                  : 'border-[#ff9f0a]/35 bg-[#ff9f0a]/12 text-[#ffd599] hover:bg-[#ff9f0a]/20'
              }`}
            >
              {state.paused ? (
                <>
                  <Play className="h-3 w-3 fill-current" />
                  <span>Retomar</span>
                </>
              ) : (
                <>
                  <Pause className="h-3 w-3" />
                  <span>Pausar</span>
                </>
              )}
            </button>
          )}

          <button
            type="button"
            onClick={() => void loadState()}
            disabled={loading}
            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-white/[0.08] bg-white/[0.04] px-2.5 text-[11.5px] font-medium text-[#d1d1d6] hover:bg-white/[0.08] transition cursor-pointer disabled:opacity-45"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span className="hidden sm:inline">Atualizar</span>
          </button>

          <button
            type="button"
            data-testid="toggle-context-assistant"
            onClick={() => setChatPanelOpen(!chatPanelOpen)}
            className={`inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-[11.5px] font-medium transition cursor-pointer ${
              chatPanelOpen
                ? 'border-[#e2a878]/40 bg-[#e2a878]/15 text-[#fae1ca]'
                : 'border-white/[0.08] bg-white/[0.04] text-[#d1d1d6] hover:bg-white/[0.08] hover:text-white'
            }`}
            title="Alternar Assistente & Consola JARVIS (Ctrl+J)"
          >
            {chatPanelOpen ? (
              <PanelRightClose className="h-3.5 w-3.5 text-[#e2a878]" />
            ) : (
              <PanelRightOpen className="h-3.5 w-3.5 text-[#e2a878]" />
            )}
            <span className="hidden md:inline">Assistente</span>
          </button>
        </div>
      </header>

      {/* Main Content */}
      <div className="flex-1 min-h-0 overflow-y-auto px-5 py-5 space-y-5">
        {errorBanner && (
          <div className="rounded-xl border border-[#ff9f0a]/35 bg-[#ff9f0a]/10 px-4 py-2.5 text-[12px] text-[#ffd599] flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0 text-[#ff9f0a]" />
            <span>{errorBanner}</span>
          </div>
        )}

        {/* System Tray Daemon & Global Shortcut Control Bar */}
        <section className="rounded-2xl border border-white/[0.08] bg-[#0e1015]/95 p-4 flex flex-wrap items-center justify-between gap-4">
          <div className="space-y-0.5">
            <div className="text-[13px] font-semibold text-[#f5f5f7]">
              Modo Discreto na System Tray (Windows)
            </div>
            <p className="text-[12px] text-[#8e8e93]">
              Ao fechar a janela, o JARVIS OS permanece ativo na bandeja do sistema a executar os agentes proativos. Prima{' '}
              <kbd className="rounded border border-white/15 bg-white/[0.06] px-1.5 py-0.5 font-mono text-[10.5px] text-[#fae1ca]">
                Alt+Space
              </kbd>{' '}
              em qualquer ecrã para abrir a Paleta Rápida & Briefings.
            </p>
          </div>

          <button
            type="button"
            role="switch"
            data-testid="proactive-close-to-tray-switch"
            aria-checked={Boolean(state?.close_to_tray)}
            disabled={!state}
            onClick={() =>
              state && void handleSetSettings({ closeToTray: !state.close_to_tray })
            }
            className={`inline-flex items-center gap-2.5 rounded-full border px-3.5 py-1.5 text-[11.5px] font-medium transition cursor-pointer disabled:opacity-45 ${
              state?.close_to_tray
                ? 'border-[#30d158]/40 bg-[#30d158]/14 text-[#6ee7b7]'
                : 'border-white/[0.10] bg-white/[0.04] text-[#aeaeb2]'
            }`}
          >
            <span>
              {state?.close_to_tray
                ? 'Minimizar para Tray ao Fechar: ATIVO'
                : 'Minimizar para Tray ao Fechar: DESLIGADO'}
            </span>
          </button>
        </section>

        {/* Two-Column Split: Agents Config + Live Briefings Inbox */}
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-5">
          {/* Left: Background Agents */}
          <section className="xl:col-span-5 space-y-3">
            <div className="flex items-center justify-between px-1">
              <h2 className="text-[11.5px] font-semibold uppercase tracking-wider text-[#8e8e93]">
                Agentes em Segundo Plano ({summary.activeAgentsCount}/{summary.totalAgentsCount} ativos)
              </h2>
            </div>

            {!state ? (
              <div className="rounded-xl border border-white/[0.07] bg-[#0e1015]/80 p-5 text-[12px] text-[#8e8e93]">
                {loading
                  ? 'A sincronizar estado dos agentes proativos com o motor Rust…'
                  : 'Estado indisponível fora do runtime desktop Tauri.'}
              </div>
            ) : (
              <div className="space-y-3">
                {state.agents.map((agent) => {
                  const isRunning = runningAgentId === agent.id;
                  return (
                    <div
                      key={agent.id}
                      data-testid={`proactive-agent-${agent.id}`}
                      className={`rounded-2xl border p-4 transition ${
                        agent.enabled
                          ? 'border-white/[0.09] bg-[#101218]/95'
                          : 'border-white/[0.05] bg-[#0c0d11]/70 opacity-75'
                      }`}
                    >
                      <div className="flex items-start justify-between gap-3">
                        <div className="flex items-start gap-2.5 min-w-0">
                          <div className="mt-0.5 flex h-8 w-8 items-center justify-center rounded-xl border border-white/[0.08] bg-white/[0.04] shrink-0">
                            <AgentIcon agentId={agent.id} />
                          </div>
                          <div className="min-w-0">
                            <div className="text-[13px] font-semibold text-[#f5f5f7]">
                              {agent.name}
                            </div>
                            <p className="mt-0.5 text-[11.5px] leading-relaxed text-[#8e8e93]">
                              {agent.description}
                            </p>
                          </div>
                        </div>

                        <button
                          type="button"
                          role="switch"
                          aria-checked={agent.enabled}
                          onClick={() => void handleToggleAgent(agent)}
                          className={`shrink-0 rounded-full border px-2.5 py-1 text-[10.5px] font-semibold transition cursor-pointer ${
                            agent.enabled
                              ? 'border-[#30d158]/40 bg-[#30d158]/14 text-[#6ee7b7]'
                              : 'border-white/10 bg-white/[0.04] text-[#8e8e93]'
                          }`}
                        >
                          {agent.enabled ? 'Ativo' : 'Pausado'}
                        </button>
                      </div>

                      <div className="mt-3 flex flex-wrap items-center gap-2 text-[10.5px] text-[#98989f]">
                        <span className="rounded-md border border-white/[0.08] bg-white/[0.03] px-2 py-0.5 font-mono text-[#d1d1d6]">
                          {triggerBadgeText(agent)}
                        </span>
                        {agent.watch_target && (
                          <span className="truncate font-mono text-[10px] text-[#636366]">
                            {agent.watch_target}
                          </span>
                        )}
                      </div>

                      <div className="mt-3 flex items-center justify-between border-t border-white/[0.06] pt-2.5">
                        <div className="flex items-center gap-1.5 text-[11px] text-[#8e8e93]">
                          <Clock className="h-3.5 w-3.5" />
                          <span>{formatProactiveTimestamp(agent.last_run_at)}</span>
                          {agent.runs_count > 0 && (
                            <span className="font-mono text-[10px] text-[#636366]">
                              · {agent.runs_count}x
                            </span>
                          )}
                        </div>

                        <button
                          type="button"
                          data-testid={`proactive-run-${agent.id}`}
                          disabled={isRunning}
                          onClick={() => void handleRunAgentNow(agent.id)}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-[#e2a878]/35 bg-[#e2a878]/14 px-2.5 py-1 text-[11px] font-semibold text-[#fae1ca] hover:bg-[#e2a878]/22 transition cursor-pointer disabled:opacity-45"
                        >
                          {isRunning ? (
                            <Loader2 className="h-3 w-3 animate-spin" />
                          ) : (
                            <Play className="h-3 w-3 fill-current" />
                          )}
                          <span>Executar Agora</span>
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          {/* Right: Live Briefings Inbox */}
          <section
            data-testid="proactive-briefings-inbox"
            className="xl:col-span-7 space-y-3"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 px-1">
              <div className="flex items-center gap-2">
                <Bell className="h-3.5 w-3.5 text-[#e2a878]" />
                <h2 className="text-[11.5px] font-semibold uppercase tracking-wider text-[#8e8e93]">
                  Inbox de Briefings ({summary.unreadBriefingsCount} por ler)
                </h2>
              </div>

              <div className="flex items-center gap-2">
                <div className="inline-flex rounded-lg border border-white/[0.08] bg-black/35 p-0.5 text-[11px]">
                  <button
                    type="button"
                    onClick={() => setUnreadOnly(false)}
                    className={`rounded-md px-2.5 py-1 font-medium cursor-pointer ${
                      !unreadOnly
                        ? 'bg-white/[0.10] text-[#f5f5f7]'
                        : 'text-[#8e8e93] hover:text-[#d1d1d6]'
                    }`}
                  >
                    Todos
                  </button>
                  <button
                    type="button"
                    onClick={() => setUnreadOnly(true)}
                    className={`rounded-md px-2.5 py-1 font-medium cursor-pointer ${
                      unreadOnly
                        ? 'bg-white/[0.10] text-[#f5f5f7]'
                        : 'text-[#8e8e93] hover:text-[#d1d1d6]'
                    }`}
                  >
                    Por ler ({summary.unreadBriefingsCount})
                  </button>
                </div>

                {summary.unreadBriefingsCount > 0 && (
                  <button
                    type="button"
                    onClick={() => void handleMarkAllRead()}
                    className="inline-flex items-center gap-1 rounded-lg border border-white/[0.08] bg-white/[0.04] px-2.5 py-1 text-[11px] text-[#d1d1d6] hover:bg-white/[0.08] cursor-pointer"
                  >
                    <CheckCheck className="h-3.5 w-3.5 text-[#30d158]" />
                    <span>Marcar todos lidos</span>
                  </button>
                )}
              </div>
            </div>

            {visibleBriefings.length === 0 ? (
              <div className="rounded-2xl border border-dashed border-white/[0.10] bg-[#0e1015]/60 p-10 text-center space-y-2">
                <Bell className="mx-auto h-7 w-7 text-[#e2a878]/50" />
                <h3 className="text-[13.5px] font-semibold text-[#f5f5f7]">
                  {unreadOnly
                    ? 'Sem briefings por ler'
                    : 'Ainda sem briefings gerados'}
                </h3>
                <p className="mx-auto max-w-md text-[12px] text-[#8e8e93]">
                  Clica em &ldquo;Executar Agora&rdquo; em qualquer agente proativo à esquerda ou aguarda a execução automática na System Tray para receber briefings baseados em dados reais.
                </p>
              </div>
            ) : (
              <div className="space-y-3">
                {visibleBriefings.map((briefing) => {
                  const isWarn =
                    briefing.severity === 'warning' || briefing.severity === 'alert';
                  const expanded = expandedBriefingId === briefing.id;
                  return (
                    <article
                      key={briefing.id}
                      data-testid={`proactive-briefing-${briefing.id}`}
                      className={`rounded-2xl border p-4 transition ${
                        !briefing.read
                          ? isWarn
                            ? 'border-[#ff9f0a]/40 bg-[#15120d]/95'
                            : 'border-[#e2a878]/35 bg-[#121114]/95'
                          : 'border-white/[0.07] bg-[#0e1015]/85'
                      }`}
                    >
                      <div className="flex items-start justify-between gap-3">
                        <div className="flex items-start gap-2.5 min-w-0">
                          <div className="mt-0.5 flex h-7 w-7 items-center justify-center rounded-lg border border-white/[0.08] bg-white/[0.04] shrink-0">
                            <AgentIcon agentId={briefing.agent_id} />
                          </div>
                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-2">
                              {!briefing.read && (
                                <span className="h-2 w-2 rounded-full bg-[#e2a878] shrink-0" />
                              )}
                              <h3 className="text-[13px] font-semibold text-[#f5f5f7]">
                                {briefing.title}
                              </h3>
                              <span className="rounded-md border border-white/[0.08] bg-white/[0.03] px-1.5 py-0.5 text-[10px] text-[#aeaeb2]">
                                {briefing.agent_name}
                              </span>
                            </div>
                            <p className="mt-1.5 text-[12.5px] leading-relaxed text-[#d1d1d6]">
                              {briefing.summary}
                            </p>
                          </div>
                        </div>

                        <span className="shrink-0 font-mono text-[10.5px] text-[#636366]">
                          {formatProactiveTimestamp(briefing.created_at)}
                        </span>
                      </div>

                      <div className="mt-3 flex items-center justify-between border-t border-white/[0.06] pt-2.5">
                        <button
                          type="button"
                          onClick={() =>
                            setExpandedBriefingId(expanded ? null : briefing.id)
                          }
                          className="text-[11px] font-medium text-[#98989f] hover:text-[#f5f5f7] cursor-pointer"
                        >
                          {expanded ? 'Ocultar detalhes técnicos' : 'Ver dados recolhidos'}
                        </button>

                        {!briefing.read && (
                          <button
                            type="button"
                            onClick={() => void handleMarkRead(briefing.id)}
                            className="inline-flex items-center gap-1 rounded-md border border-white/[0.08] bg-white/[0.04] px-2.5 py-1 text-[11px] text-[#d1d1d6] hover:bg-white/[0.08] cursor-pointer"
                          >
                            <CheckCheck className="h-3 w-3 text-[#30d158]" />
                            <span>Marcar lido</span>
                          </button>
                        )}
                      </div>

                      {expanded && (
                        <pre className="mt-2.5 max-h-48 overflow-auto rounded-xl border border-white/[0.06] bg-black/45 p-3 font-mono text-[10.5px] text-[#aeaeb2]">
                          {JSON.stringify(briefing.details, null, 2)}
                        </pre>
                      )}
                    </article>
                  );
                })}
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  );
};
