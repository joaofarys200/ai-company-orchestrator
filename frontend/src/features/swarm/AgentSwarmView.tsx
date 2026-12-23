import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Bot,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Cloud,
  Copy,
  Cpu,
  FileText,
  Layers,
  Loader2,
  PanelRightClose,
  PanelRightOpen,
  Play,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Square,
  XCircle,
} from 'lucide-react';
import { useAppSession } from '../../context/AppSessionContext';
import { operationSyncStore } from '../sync/operationSyncStore';
import type { OrchestrationRunData, OrchestrationStepData } from '../../protocol/websocket';
import {
  SWARM_ROLE_OPTIONS,
  deriveSwarmRunMetrics,
  describeSwarmEnginePolicy,
  groupSwarmStepsByWave,
  invokeSwarmCancelRun,
  invokeSwarmLaunch,
  invokeSwarmListRuns,
  invokeSwarmLlmStatus,
  type SwarmLlmProvider,
  type SwarmLlmStatus,
  type SwarmReasoningMode,
  type SwarmRoleKey,
} from './swarmApi';

const SWARM_PRESETS: Array<{
  label: string;
  goal: string;
  roles: SwarmRoleKey[];
}> = [
  {
    label: 'Auditoria Completa de Projeto',
    goal: 'Pesquisa notas relevantes no Vault, analisa a estrutura do projeto ativo, verifica o estado visual no browser e prepara um relatório técnico final.',
    roles: ['research', 'coding', 'browser_qa', 'document'],
  },
  {
    label: 'Estudo + Síntese Multi-Fonte',
    goal: 'Pesquisa os documentos da biblioteca de estudos e notas do Obsidian em paralelo e consolida um guia estruturado de revisão.',
    roles: ['research', 'document'],
  },
  {
    label: 'Inspeção de Ecrã + Diagnóstico',
    goal: 'Captura o estado atual do ecrã e janelas ativas, cruza com os projetos do workspace e gera um ponto de situação executivo.',
    roles: ['coding', 'computer_inspect', 'document'],
  },
];

function stepStatusBadge(status: string): { label: string; tone: string } {
  const s = String(status || '').toUpperCase();
  if (s === 'SUCCEEDED') {
    return {
      label: 'Concluído',
      tone: 'border-[#30d158]/35 bg-[#30d158]/14 text-[#6ee7b7]',
    };
  }
  if (s === 'RUNNING' || s === 'ACCEPTED') {
    return {
      label: 'Em Execução',
      tone: 'border-[#e2a878]/45 bg-[#e2a878]/16 text-[#fae1ca]',
    };
  }
  if (s === 'WAITING_APPROVAL') {
    return {
      label: 'Aprovação HITL',
      tone: 'border-[#ff9f0a]/45 bg-[#ff9f0a]/15 text-[#ffd599]',
    };
  }
  if (s === 'CANCELLED') {
    return {
      label: 'Cancelado',
      tone: 'border-white/15 bg-white/[0.06] text-[#aeaeb2]',
    };
  }
  if (s === 'FAILED' || s === 'REJECTED') {
    return {
      label: 'Falhou',
      tone: 'border-[#ff453a]/40 bg-[#ff453a]/15 text-[#ffb3ae]',
    };
  }
  return {
    label: 'Em Fila',
    tone: 'border-white/10 bg-white/[0.04] text-[#8e8e93]',
  };
}

function StepStatusIcon({ status }: { status: string }) {
  const s = String(status || '').toUpperCase();
  if (s === 'SUCCEEDED') return <CheckCircle2 className="h-3.5 w-3.5 text-[#30d158] shrink-0" />;
  if (s === 'RUNNING' || s === 'ACCEPTED')
    return <Loader2 className="h-3.5 w-3.5 text-[#e2a878] animate-spin shrink-0" />;
  if (s === 'WAITING_APPROVAL')
    return <ShieldAlert className="h-3.5 w-3.5 text-[#ff9f0a] shrink-0" />;
  if (s === 'FAILED' || s === 'REJECTED')
    return <XCircle className="h-3.5 w-3.5 text-[#ff453a] shrink-0" />;
  return <Clock className="h-3.5 w-3.5 text-[#8e8e93] shrink-0" />;
}

export const AgentSwarmView: React.FC = () => {
  const {
    isConnected,
    orchestrationRuns,
    queryOrchestrationRuns,
    chatPanelOpen,
    setChatPanelOpen,
  } = useAppSession();

  const [goal, setGoal] = useState('');
  const [selectedRoles, setSelectedRoles] = useState<SwarmRoleKey[]>([
    'research',
    'coding',
    'browser_qa',
    'document',
  ]);
  const [maxConcurrency, setMaxConcurrency] = useState<number>(4);
  const [reasoningMode, setReasoningMode] = useState<SwarmReasoningMode>('auto');
  const [llmProvider, setLlmProvider] = useState<SwarmLlmProvider>('auto');
  const [llmStatus, setLlmStatus] = useState<SwarmLlmStatus | null>(null);
  const [isLaunching, setIsLaunching] = useState(false);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [statusMessage, setStatusMessage] = useState<{
    tone: 'info' | 'warning' | 'error';
    text: string;
  } | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [expandedSteps, setExpandedSteps] = useState<Record<string, boolean>>({});
  const [copiedSummary, setCopiedSummary] = useState(false);

  const syncRunsFromNative = useCallback(async () => {
    setIsRefreshing(true);
    try {
      const res = await invokeSwarmListRuns(25);
      if (res.ok && res.runs.length > 0) {
        for (const run of res.runs) {
          operationSyncStore.ingestOrchestrationStatus(run);
        }
      }
      queryOrchestrationRuns();
    } finally {
      setIsRefreshing(false);
    }
  }, [queryOrchestrationRuns]);

  useEffect(() => {
    void syncRunsFromNative();
  }, [syncRunsFromNative]);

  useEffect(() => {
    void invokeSwarmLlmStatus({
      reasoningMode,
      llmProvider,
      maxConcurrency,
    }).then((res) => {
      if (res.ok && res.status) {
        setLlmStatus(res.status);
      }
    });
  }, [reasoningMode, llmProvider, maxConcurrency]);

  const engineMeta = useMemo(() => describeSwarmEnginePolicy(llmStatus), [llmStatus]);

  const activeRun: OrchestrationRunData | null = useMemo(() => {
    if (selectedRunId) {
      const match = orchestrationRuns.find((r) => r.run_id === selectedRunId);
      if (match) return match;
    }
    return orchestrationRuns[0] ?? null;
  }, [orchestrationRuns, selectedRunId]);

  const waves = useMemo(
    () => (activeRun ? groupSwarmStepsByWave(activeRun.steps ?? []) : []),
    [activeRun]
  );
  const metrics = useMemo(() => deriveSwarmRunMetrics(activeRun), [activeRun]);

  const activeRunningCount = useMemo(
    () =>
      orchestrationRuns.reduce(
        (acc, run) => acc + deriveSwarmRunMetrics(run).runningSteps,
        0
      ),
    [orchestrationRuns]
  );

  const toggleRole = (role: SwarmRoleKey) => {
    setSelectedRoles((prev) => {
      if (prev.includes(role)) {
        if (prev.length === 1) return prev;
        return prev.filter((r) => r !== role);
      }
      return [...prev, role];
    });
  };

  const handleLaunchSwarm = async (e?: React.FormEvent) => {
    e?.preventDefault();
    const trimmed = goal.trim();
    if (trimmed.length < 4) {
      setStatusMessage({
        tone: 'warning',
        text: 'Descreve um objetivo com pelo menos 4 caracteres antes de lançar o Swarm.',
      });
      return;
    }

    setIsLaunching(true);
    setStatusMessage(null);
    try {
      const result = await invokeSwarmLaunch({
        goal: trimmed,
        roles: selectedRoles,
        maxConcurrency,
        includeBrowserQa: selectedRoles.includes('browser_qa'),
        includeDocumentSynthesis: selectedRoles.includes('document'),
        autoExecute: true,
        reasoningMode,
        llmProvider,
      });

      if (!result.ok) {
        setStatusMessage({
          tone: 'error',
          text: result.error || 'Não foi possível iniciar o Agent Swarm.',
        });
        return;
      }

      if (result.run && result.run.run_id) {
        operationSyncStore.ingestOrchestrationStatus(result.run);
        setSelectedRunId(result.run.run_id);
      } else if (result.run_id) {
        setSelectedRunId(result.run_id);
      }

      if (result.awaiting_approval) {
        setStatusMessage({
          tone: 'warning',
          text: 'Este Swarm inclui etapas mutáveis e aguarda confirmação explícita no PermissionGateway.',
        });
      } else {
        setStatusMessage({
          tone: 'info',
          text: `Swarm ${result.run_id ?? ''} lançado em ondas paralelas (${maxConcurrency} subagentes máx.).`,
        });
        setGoal('');
      }
      queryOrchestrationRuns(result.run_id);
    } finally {
      setIsLaunching(false);
    }
  };

  const handleCancel = async (runId: string, stepId?: string) => {
    const res = await invokeSwarmCancelRun(
      runId,
      stepId,
      stepId
        ? `Subagente ${stepId} cancelado pelo operador.`
        : 'Swarm cancelado pelo operador.'
    );
    if (!res.ok) {
      setStatusMessage({
        tone: 'error',
        text: res.error || 'Falha ao cancelar execução.',
      });
    } else {
      setStatusMessage({
        tone: 'info',
        text: stepId
          ? `Pedido de cancelamento enviado para o subagente ${stepId}.`
          : `Pedido de cancelamento enviado para o Swarm ${runId}.`,
      });
      queryOrchestrationRuns(runId);
    }
  };

  const handleCopySummary = async (summary: string) => {
    try {
      await navigator.clipboard.writeText(summary);
      setCopiedSummary(true);
      window.setTimeout(() => setCopiedSummary(false), 1800);
    } catch {
      // Clipboard may be unavailable in headless preview
    }
  };

  const renderStepCard = (step: OrchestrationStepData, runId: string) => {
    const badge = stepStatusBadge(step.status);
    const expanded = Boolean(expandedSteps[step.step_id]);
    const isRunning =
      step.status.toUpperCase() === 'RUNNING' || step.status.toUpperCase() === 'ACCEPTED';
    const logs = Array.isArray(step.live_logs) ? step.live_logs : [];
    const stepOut = (step.outputs ?? step.output) as Record<string, unknown> | null | undefined;
    const stepProvider = typeof stepOut?.provider === 'string' ? stepOut.provider : null;
    const stepModel = typeof stepOut?.model === 'string' ? stepOut.model : null;
    const stepLlmUsed = Boolean(stepOut?.llm_used);
    const stepEvidenceCount =
      typeof stepOut?.evidence_count === 'number' ? stepOut.evidence_count : null;
    const stepAnalysis =
      typeof stepOut?.analysis_markdown === 'string' && stepOut.analysis_markdown.trim()
        ? stepOut.analysis_markdown.trim()
        : typeof stepOut?.final_document === 'string' && stepOut.final_document.trim()
          ? stepOut.final_document.trim()
          : typeof stepOut?.summary === 'string' && stepOut.summary.trim()
            ? stepOut.summary.trim()
            : null;
    const stepLlmDegraded = Boolean(stepOut?.llm_degraded);

    return (
      <div
        key={step.step_id}
        data-testid={`swarm-step-${step.step_id}`}
        className={`rounded-xl border p-3.5 transition-all ${
          isRunning
            ? 'border-[#e2a878]/45 bg-[#151210]/95 shadow-[0_0_24px_rgba(226,168,120,0.12)]'
            : 'border-white/[0.08] bg-[#101217]/95'
        }`}
      >
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <div className="flex items-center gap-1.5">
              <StepStatusIcon status={step.status} />
              <span className="text-[12.5px] font-semibold text-[#f5f5f7] truncate">
                {step.title}
              </span>
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10.5px] text-[#98989f]">
              <span className="inline-flex items-center gap-1 rounded-md border border-white/[0.08] bg-white/[0.03] px-1.5 py-0.5 font-medium text-[#d1d1d6]">
                <Bot className="h-3 w-3 text-[#e2a878]" />
                {step.owner_agent}
              </span>
              <span className="font-mono text-[10px] text-[#8e8e93]">
                {step.module} · {step.action}
              </span>
            </div>
          </div>

          <span
            className={`shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${badge.tone}`}
          >
            {badge.label}
          </span>
        </div>

        <div className="mt-2.5 flex flex-wrap items-center gap-1.5 text-[10px]">
          {step.subagent_id && (
            <span className="rounded-md border border-sky-400/20 bg-sky-400/10 px-1.5 py-0.5 font-mono text-sky-200">
              {step.subagent_id}
            </span>
          )}
          {step.context_scope && (
            <span className="rounded-md border border-white/[0.07] bg-white/[0.03] px-1.5 py-0.5 text-[#aeaeb2]">
              Isolado: {step.context_scope}
            </span>
          )}
          <span
            className={`inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 ${
              step.mutating
                ? 'border-[#ff9f0a]/30 bg-[#ff9f0a]/10 text-[#ffd599]'
                : 'border-[#30d158]/25 bg-[#30d158]/10 text-[#6ee7b7]'
            }`}
          >
            <ShieldCheck className="h-2.5 w-2.5" />
            {step.mutating ? 'HITL' : 'Read-Only'}
          </span>
          {stepLlmUsed && stepModel && (
            <span className="inline-flex items-center gap-1 rounded-md border border-[#e2a878]/30 bg-[#e2a878]/10 px-1.5 py-0.5 font-mono text-[#fae1ca]">
              {stepProvider === 'gemini' ? (
                <Cloud className="h-2.5 w-2.5" />
              ) : (
                <Cpu className="h-2.5 w-2.5" />
              )}
              {stepModel}
            </span>
          )}
          {stepEvidenceCount !== null && (
            <span className="rounded-md border border-white/[0.08] bg-white/[0.03] px-1.5 py-0.5 text-[#aeaeb2]">
              {stepEvidenceCount} evidências
            </span>
          )}
          {stepLlmDegraded && (
            <span className="rounded-md border border-[#ff9f0a]/35 bg-[#ff9f0a]/12 px-1.5 py-0.5 text-[#ffd599]">
              Fallback factual
            </span>
          )}
          {typeof step.duration_ms === 'number' && step.duration_ms >= 0 && (
            <span className="ml-auto font-mono text-[#8e8e93]">
              {step.duration_ms >= 1000
                ? `${(step.duration_ms / 1000).toFixed(1)}s`
                : `${Math.round(step.duration_ms)}ms`}
            </span>
          )}
        </div>

        {step.error && (
          <div className="mt-2 rounded-lg border border-[#ff453a]/30 bg-[#ff453a]/10 px-2.5 py-1.5 text-[11px] text-[#ffb3ae]">
            {step.error}
          </div>
        )}

        <div className="mt-2.5 flex items-center justify-between border-t border-white/[0.06] pt-2">
          <button
            type="button"
            onClick={() =>
              setExpandedSteps((prev) => ({
                ...prev,
                [step.step_id]: !prev[step.step_id],
              }))
            }
            className="inline-flex items-center gap-1 text-[11px] text-[#98989f] hover:text-[#f5f5f7] cursor-pointer"
          >
            {expanded ? (
              <ChevronDown className="h-3.5 w-3.5" />
            ) : (
              <ChevronRight className="h-3.5 w-3.5" />
            )}
            <span>
              Logs & Evidência {logs.length > 0 ? `(${logs.length})` : ''}
            </span>
          </button>

          {isRunning && (
            <button
              type="button"
              onClick={() => void handleCancel(runId, step.step_id)}
              className="inline-flex items-center gap-1 rounded-md border border-[#ff453a]/35 bg-[#ff453a]/12 px-2 py-0.5 text-[10.5px] font-medium text-[#ffb3ae] hover:bg-[#ff453a]/20 cursor-pointer"
            >
              <Square className="h-2.5 w-2.5 fill-current" />
              <span>Parar</span>
            </button>
          )}
        </div>

        {expanded && (
          <div className="mt-2 space-y-2 rounded-lg border border-white/[0.06] bg-black/35 p-2.5 text-[11px]">
            {stepAnalysis && (
              <div className="rounded-md border border-white/[0.07] bg-[#12141b] p-2.5">
                <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-[#e2a878]">
                  Análise do Subagente
                </div>
                <pre className="whitespace-pre-wrap font-sans text-[11.5px] leading-relaxed text-[#e5e5ea]">
                  {stepAnalysis}
                </pre>
              </div>
            )}
            {logs.length > 0 ? (
              <div className="space-y-1 font-mono text-[10.5px] text-[#d1d1d6]">
                {logs.map((entry, idx) => (
                  <div key={idx} className="leading-relaxed">
                    {typeof entry === 'string' ? (
                      <>
                        <span className="text-[#636366]">[log]</span> <span>{entry}</span>
                      </>
                    ) : (
                      <>
                        <span className="text-[#636366]">[{entry.level ?? 'info'}]</span>{' '}
                        <span>{entry.message ?? ''}</span>
                      </>
                    )}
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-[#636366]">
                Sem logs detalhados registados para este subagente ainda.
              </p>
            )}
            {stepOut && Object.keys(stepOut).length > 0 && (
              <pre className="max-h-36 overflow-auto rounded bg-black/50 p-2 font-mono text-[10px] text-[#aeaeb2]">
                {JSON.stringify(stepOut, null, 2)}
              </pre>
            )}
          </div>
        )}
      </div>
    );
  };

  return (
    <div
      data-testid="agent-swarm-view"
      className="flex h-full w-full flex-col overflow-hidden bg-[#090a0d] text-[#f5f5f7]"
    >
      {/* Dedicated Single 52px Apple Glass Header */}
      <header className="h-[52px] shrink-0 glass-bar border-b hairline px-5 flex items-center justify-between gap-4">
        <div className="flex items-center gap-2.5 min-w-0">
          <div className="flex h-7 w-7 items-center justify-center rounded-lg border border-[#e2a878]/35 bg-[#e2a878]/14 text-[#e2a878] shrink-0">
            <Layers className="h-4 w-4" />
          </div>
          <div className="min-w-0">
            <h1 className="text-[13.5px] font-semibold text-[#f5f5f7] truncate">
              Agent Swarms
            </h1>
          </div>
          <span className="hidden sm:inline-flex items-center gap-1.5 rounded-full border border-white/[0.08] bg-white/[0.04] px-2.5 py-0.5 text-[11px] text-[#aeaeb2]">
            <Activity
              className={`h-3 w-3 ${
                activeRunningCount > 0 ? 'text-[#30d158] animate-pulse' : 'text-[#8e8e93]'
              }`}
            />
            <span>
              {activeRunningCount > 0
                ? `${activeRunningCount} subagentes em curso`
                : `${orchestrationRuns.length} execuções registadas`}
            </span>
          </span>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={() => void syncRunsFromNative()}
            disabled={isRefreshing}
            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-white/[0.08] bg-white/[0.04] px-2.5 text-[11.5px] font-medium text-[#d1d1d6] hover:bg-white/[0.08] transition cursor-pointer disabled:opacity-45"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${isRefreshing ? 'animate-spin' : ''}`} />
            <span className="hidden sm:inline">Sincronizar</span>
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

      {/* Main Scrollable Content */}
      <div className="flex-1 min-h-0 overflow-y-auto px-5 py-5 space-y-5">
        {!isConnected && (
          <div className="rounded-xl border border-[#ff9f0a]/30 bg-[#ff9f0a]/10 px-4 py-2.5 text-[12px] text-[#ffd599] flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0 text-[#ff9f0a]" />
            <span>
              Runtime JARVIS offline. O lançamento de novos Swarms aguarda ligação ativa ao Tauri IPC.
            </span>
          </div>
        )}

        {/* Composer: Launch New Parallel Agent Swarm */}
        <section className="rounded-2xl border border-white/[0.08] bg-[#0e1015]/95 p-5 shadow-[0_14px_40px_rgba(0,0,0,0.35)] space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-[14px] font-semibold text-[#f5f5f7] flex items-center gap-2">
                <Sparkles className="h-4 w-4 text-[#e2a878]" />
                <span>Orquestração Paralela em Contextos Isolados</span>
              </h2>
              <p className="mt-0.5 text-[12px] text-[#8e8e93]">
                Decompõe objetivos complexos em ondas de subagentes simultâneos (pesquisa, código, browser/QA e documento final) sob governança do PermissionGateway.
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <span
                data-testid="swarm-engine-policy-pill"
                title={engineMeta.detail}
                className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium ${
                  engineMeta.tone === 'cloud'
                    ? 'border-sky-400/35 bg-sky-400/12 text-sky-200'
                    : engineMeta.tone === 'local'
                      ? 'border-[#30d158]/35 bg-[#30d158]/12 text-[#6ee7b7]'
                      : 'border-white/[0.09] bg-white/[0.04] text-[#aeaeb2]'
                }`}
              >
                {engineMeta.tone === 'cloud' ? (
                  <Cloud className="h-3.5 w-3.5" />
                ) : (
                  <Cpu className="h-3.5 w-3.5" />
                )}
                <span>{engineMeta.label}</span>
              </span>

              <div className="flex items-center gap-1.5">
                <span className="text-[11px] text-[#8e8e93]">Paralelismo:</span>
                <div className="inline-flex items-center rounded-lg border border-white/[0.08] bg-black/35 p-0.5">
                  {[1, 2, 3, 4].map((n) => (
                    <button
                      key={n}
                      type="button"
                      onClick={() => setMaxConcurrency(n)}
                      className={`px-2 py-1 rounded-md text-[11px] font-semibold transition cursor-pointer ${
                        maxConcurrency === n
                          ? 'bg-[#e2a878]/20 text-[#fae1ca]'
                          : 'text-[#8e8e93] hover:text-[#f5f5f7]'
                      }`}
                    >
                      {n}x
                    </button>
                  ))}
                </div>
              </div>
            </div>
          </div>

          {/* Adaptive Hybrid LLM Reasoning & Provider Controls */}
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-white/[0.06] bg-black/25 px-3.5 py-2.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[11px] font-medium text-[#8e8e93]">Raciocínio IA:</span>
              <div
                role="group"
                aria-label="Modo de raciocínio do Swarm"
                className="inline-flex flex-wrap items-center rounded-lg border border-white/[0.08] bg-black/40 p-0.5"
              >
                {(
                  [
                    { id: 'auto', label: 'Automático' },
                    { id: 'fast', label: 'Rápido (1 Síntese)' },
                    { id: 'deep', label: 'Profundo (Especialistas)' },
                    { id: 'off', label: 'Só Recolha' },
                  ] as const
                ).map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    data-testid={`swarm-mode-${opt.id}`}
                    onClick={() => setReasoningMode(opt.id)}
                    className={`px-2.5 py-1 rounded-md text-[11px] font-medium transition cursor-pointer ${
                      reasoningMode === opt.id
                        ? 'bg-[#e2a878]/22 text-[#fae1ca]'
                        : 'text-[#8e8e93] hover:text-[#f5f5f7]'
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[11px] font-medium text-[#8e8e93]">Motor:</span>
              <div
                role="group"
                aria-label="Fornecedor LLM do Swarm"
                className="inline-flex items-center rounded-lg border border-white/[0.08] bg-black/40 p-0.5"
              >
                {(
                  [
                    { id: 'auto', label: 'Auto' },
                    { id: 'gemini', label: 'Gemini Cloud' },
                    { id: 'ollama', label: 'Ollama Local' },
                  ] as const
                ).map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    data-testid={`swarm-provider-${opt.id}`}
                    onClick={() => setLlmProvider(opt.id)}
                    className={`px-2.5 py-1 rounded-md text-[11px] font-medium transition cursor-pointer ${
                      llmProvider === opt.id
                        ? 'bg-white/[0.12] text-[#f5f5f7]'
                        : 'text-[#8e8e93] hover:text-[#d1d1d6]'
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>
          </div>

          <form onSubmit={handleLaunchSwarm} className="space-y-3.5">
            <div className="flex flex-col sm:flex-row gap-2.5">
              <input
                type="text"
                data-testid="swarm-goal-input"
                value={goal}
                onChange={(e) => setGoal(e.target.value)}
                placeholder="Descreve o objetivo grande para decompor em subagentes paralelos…"
                className="h-11 flex-1 rounded-xl border border-white/[0.09] bg-black/40 px-4 text-[13px] text-[#f5f5f7] placeholder:text-[#636366] outline-none focus:border-[#e2a878]/50 transition"
              />
              <button
                type="submit"
                data-testid="swarm-launch-btn"
                disabled={isLaunching || goal.trim().length < 4}
                className="inline-flex h-11 items-center justify-center gap-2 rounded-xl bg-[#e2a878] hover:bg-[#ebb78d] px-5 text-[12.5px] font-semibold text-[#0c0d10] transition cursor-pointer disabled:opacity-45 shrink-0"
              >
                {isLaunching ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Play className="h-3.5 w-3.5 fill-current" />
                )}
                <span>Lançar Swarm Paralelo</span>
              </button>
            </div>

            {/* Role Toggle Pills */}
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2">
              {SWARM_ROLE_OPTIONS.map((role) => {
                const active = selectedRoles.includes(role.id);
                return (
                  <button
                    key={role.id}
                    type="button"
                    data-testid={`swarm-role-${role.id}`}
                    aria-pressed={active}
                    onClick={() => toggleRole(role.id)}
                    className={`rounded-xl border p-2.5 text-left transition cursor-pointer ${
                      active
                        ? 'border-[#e2a878]/45 bg-[#e2a878]/10 text-[#f5f5f7]'
                        : 'border-white/[0.07] bg-white/[0.02] text-[#8e8e93] hover:bg-white/[0.05]'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="text-[11.5px] font-semibold truncate">
                        {role.label}
                      </span>
                      <span
                        className={`h-2 w-2 rounded-full shrink-0 ${
                          active ? 'bg-[#e2a878]' : 'bg-white/15'
                        }`}
                      />
                    </div>
                    <div className="mt-1 text-[10px] text-[#98989f] truncate">
                      {role.agentLabel}
                    </div>
                    <div className="mt-1 text-[9.5px] font-mono text-[#636366]">
                      {role.waveHint}
                    </div>
                  </button>
                );
              })}
            </div>

            {/* Quick Presets */}
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[11px] text-[#636366]">Modelos rápidos:</span>
              {SWARM_PRESETS.map((preset) => (
                <button
                  key={preset.label}
                  type="button"
                  onClick={() => {
                    setGoal(preset.goal);
                    setSelectedRoles(preset.roles);
                  }}
                  className="rounded-full border border-white/[0.08] bg-white/[0.03] px-3 py-1 text-[11px] text-[#aeaeb2] hover:border-[#e2a878]/35 hover:text-[#fae1ca] transition cursor-pointer"
                >
                  {preset.label}
                </button>
              ))}
            </div>
          </form>

          {statusMessage && (
            <div
              className={`rounded-xl border px-3.5 py-2.5 text-[12px] ${
                statusMessage.tone === 'error'
                  ? 'border-[#ff453a]/35 bg-[#ff453a]/12 text-[#ffb3ae]'
                  : statusMessage.tone === 'warning'
                    ? 'border-[#ff9f0a]/35 bg-[#ff9f0a]/12 text-[#ffd599]'
                    : 'border-[#30d158]/30 bg-[#30d158]/10 text-[#6ee7b7]'
              }`}
            >
              {statusMessage.text}
            </div>
          )}
        </section>

        {/* Live Parallel Waves Workspace */}
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-5">
          {/* Recent Runs History */}
          <aside className="xl:col-span-3 space-y-2.5">
            <div className="flex items-center justify-between px-1">
              <h3 className="text-[11.5px] font-semibold uppercase tracking-wider text-[#8e8e93]">
                Execuções ({orchestrationRuns.length})
              </h3>
            </div>
            {orchestrationRuns.length === 0 ? (
              <div className="rounded-xl border border-white/[0.07] bg-[#0e1015]/80 p-4 text-[12px] text-[#636366]">
                Ainda não existem Agent Swarms executados nesta sessão. Escreve um objetivo acima para decompor e acompanhar subagentes em paralelo.
              </div>
            ) : (
              <div className="space-y-2">
                {orchestrationRuns.map((run) => {
                  const runMetrics = deriveSwarmRunMetrics(run);
                  const selected = activeRun?.run_id === run.run_id;
                  const badge = stepStatusBadge(run.status);
                  return (
                    <button
                      key={run.run_id}
                      type="button"
                      onClick={() => setSelectedRunId(run.run_id)}
                      className={`w-full rounded-xl border p-3 text-left transition cursor-pointer ${
                        selected
                          ? 'border-[#e2a878]/45 bg-[#e2a878]/10'
                          : 'border-white/[0.07] bg-[#0e1015]/85 hover:bg-white/[0.04]'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-[10.5px] text-[#aeaeb2] truncate">
                          {run.run_id}
                        </span>
                        <span
                          className={`rounded-full border px-1.5 py-0.5 text-[9.5px] font-semibold ${badge.tone}`}
                        >
                          {badge.label}
                        </span>
                      </div>
                      <p className="mt-1.5 line-clamp-2 text-[12px] font-medium text-[#f5f5f7]">
                        {run.plan?.goal || 'Orquestração multi-módulo'}
                      </p>
                      <div className="mt-2 flex items-center justify-between text-[10.5px] text-[#8e8e93]">
                        <span>
                          {runMetrics.isParallelSwarm ? 'Swarm Paralelo' : 'Sequencial'} ·{' '}
                          {runMetrics.succeededSteps}/{runMetrics.totalSteps}
                        </span>
                        <span className="font-mono">{runMetrics.progressPct}%</span>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </aside>

          {/* Active Run Parallel Waves & Final Deliverable */}
          <section
            data-testid="swarm-waves-canvas"
            className="xl:col-span-9 space-y-4"
          >
            {!activeRun ? (
              <div className="rounded-2xl border border-dashed border-white/[0.10] bg-[#0e1015]/60 p-10 text-center space-y-2.5">
                <Layers className="mx-auto h-8 w-8 text-[#e2a878]/60" />
                <h3 className="text-[14px] font-semibold text-[#f5f5f7]">
                  Pronto para Orquestração Paralela
                </h3>
                <p className="mx-auto max-w-md text-[12px] text-[#8e8e93]">
                  Cada pedido lançado é decomposto em ondas paralelas com contextos isolados por subagente (pesquisa, código, browser/QA e síntese final), com progresso ao vivo e cancelamento granular.
                </p>
              </div>
            ) : (
              <>
                {/* Active Run Summary Header */}
                <div className="rounded-2xl border border-white/[0.08] bg-[#0e1015]/95 p-4 space-y-3">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="rounded-full border border-[#e2a878]/35 bg-[#e2a878]/14 px-2.5 py-0.5 text-[10.5px] font-semibold text-[#fae1ca]">
                          {metrics.isParallelSwarm ? 'SWARM PARALELO' : 'SEQUENCIAL'}
                        </span>
                        <span className="font-mono text-[11px] text-[#8e8e93]">
                          {activeRun.run_id}
                        </span>
                        <span className="text-[11px] text-[#98989f]">
                          · {metrics.totalWaves} ondas · {metrics.succeededSteps}/{metrics.totalSteps} subagentes concluídos
                        </span>
                      </div>
                      <h3 className="mt-1.5 text-[14px] font-semibold text-[#f5f5f7]">
                        {activeRun.plan?.goal || 'Execução de Agent Swarm'}
                      </h3>
                    </div>

                    {metrics.runningSteps > 0 && (
                      <button
                        type="button"
                        onClick={() => void handleCancel(activeRun.run_id)}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-[#ff453a]/40 bg-[#ff453a]/15 px-3 py-1.5 text-[11.5px] font-semibold text-[#ffb3ae] hover:bg-[#ff453a]/25 cursor-pointer shrink-0"
                      >
                        <Square className="h-3 w-3 fill-current" />
                        <span>Cancelar Swarm</span>
                      </button>
                    )}
                  </div>

                  {/* Progress Bar */}
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/[0.06]">
                    <div
                      className="h-full rounded-full bg-gradient-to-r from-[#d99a6c] to-[#30d158] transition-all duration-300"
                      style={{ width: `${metrics.progressPct}%` }}
                    />
                  </div>
                </div>

                {/* Parallel Waves Lanes */}
                <div className="space-y-4">
                  {waves.map((wave) => (
                    <div
                      key={wave.waveIndex}
                      data-testid={`swarm-wave-${wave.waveIndex}`}
                      className="rounded-2xl border border-white/[0.07] bg-[#0c0e13]/90 p-4 space-y-3"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <span className="flex h-6 w-6 items-center justify-center rounded-md border border-[#e2a878]/35 bg-[#e2a878]/12 font-mono text-[11px] font-bold text-[#fae1ca]">
                            {wave.waveIndex + 1}
                          </span>
                          <span className="text-[12.5px] font-semibold text-[#f5f5f7]">
                            {wave.label}
                          </span>
                          {wave.isParallelWave && (
                            <span className="rounded-full border border-sky-400/25 bg-sky-400/10 px-2 py-0.5 text-[10px] font-medium text-sky-200">
                              {wave.steps.length} subagentes em simultâneo
                            </span>
                          )}
                        </div>
                        <span className="text-[11px] text-[#8e8e93]">
                          {wave.succeededCount}/{wave.steps.length} concluídos
                        </span>
                      </div>

                      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
                        {wave.steps.map((step) => renderStepCard(step, activeRun.run_id))}
                      </div>
                    </div>
                  ))}
                </div>

                {/* Consolidated Final Deliverable */}
                {activeRun.final_summary && (
                  <div
                    data-testid="swarm-final-summary"
                    className="rounded-2xl border border-[#30d158]/30 bg-[#0d1411]/95 p-5 space-y-3"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2 text-[13px] font-semibold text-[#6ee7b7]">
                        <FileText className="h-4 w-4" />
                        <span>Entregável Consolidado do Swarm</span>
                      </div>
                      <button
                        type="button"
                        onClick={() => void handleCopySummary(activeRun.final_summary || '')}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-white/[0.10] bg-white/[0.04] px-2.5 py-1 text-[11px] text-[#d1d1d6] hover:bg-white/[0.08] cursor-pointer"
                      >
                        {copiedSummary ? (
                          <>
                            <Check className="h-3.5 w-3.5 text-[#30d158]" />
                            <span>Copiado</span>
                          </>
                        ) : (
                          <>
                            <Copy className="h-3.5 w-3.5" />
                            <span>Copiar</span>
                          </>
                        )}
                      </button>
                    </div>
                    <pre className="whitespace-pre-wrap font-sans text-[12.5px] leading-relaxed text-[#e5e5ea]">
                      {activeRun.final_summary}
                    </pre>
                  </div>
                )}
              </>
            )}
          </section>
        </div>
      </div>
    </div>
  );
};
