import React from 'react';
import {
  Activity,
  AlertTriangle,
  Bot,
  CheckCircle2,
  Clock,
  Eye,
  Monitor,
  Pause,
  RefreshCw,
  ShieldAlert,
  Square,
  XCircle,
} from 'lucide-react';
import type {
  ComputerEnvironmentContextData,
  OrchestrationRunData,
  OrchestrationStepData,
} from '../../../protocol/websocket';
import type { ActionOperationRecord } from '../../sync/operationSyncStore';
import { usePermissionStore } from '../../permissions/PermissionStore';

interface MultiModuleOrchestrationPanelProps {
  isConnected: boolean;
  runs: OrchestrationRunData[];
  computerContext: ComputerEnvironmentContextData | null;
  actionOperations: ActionOperationRecord[];
  onRefreshContext: (
    surface?: 'auto' | 'browser_dom' | 'windows_uia' | 'desktop_win32',
    url?: string,
    continuous?: boolean
  ) => void;
  onRefreshRuns: () => void;
  onCancelRun: (runId: string, reason?: string) => void;
  onCancelOperation: (operationId: string, reason?: string) => void;
}

const AGENT_BADGE: Record<string, { label: string; tone: string }> = {
  alex: { label: 'Alex · Produto', tone: 'border-violet-400/35 bg-violet-500/15 text-violet-200' },
  clara: { label: 'Clara · Design', tone: 'border-pink-400/35 bg-pink-500/15 text-pink-200' },
  devon: { label: 'Devon · Engenharia', tone: 'border-cyan-400/35 bg-cyan-500/15 text-cyan-200' },
  quinn: { label: 'Quinn · QA', tone: 'border-emerald-400/35 bg-emerald-500/15 text-emerald-200' },
  computer: { label: 'Computer Agent', tone: 'border-amber-400/35 bg-amber-500/15 text-amber-200' },
};

function statusTone(status: string): string {
  const s = (status || '').toUpperCase();
  if (s === 'SUCCEEDED' || s === 'SATISFIED') return 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200';
  if (s === 'RUNNING' || s === 'ACCEPTED') return 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200';
  if (s === 'WAITING_APPROVAL') return 'border-amber-500/40 bg-amber-500/15 text-amber-200';
  if (s === 'CANCELLED') return 'border-slate-500/40 bg-slate-500/15 text-slate-300';
  if (s === 'FAILED' || s === 'REJECTED' || s === 'DIVERGED' || s === 'UNAVAILABLE') {
    return 'border-rose-500/40 bg-rose-500/15 text-rose-200';
  }
  return 'border-slate-700 bg-slate-800/60 text-slate-300';
}

function renderStatusIcon(status: string) {
  const s = (status || '').toUpperCase();
  if (s === 'SUCCEEDED') return <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400 shrink-0" />;
  if (s === 'RUNNING' || s === 'ACCEPTED') return <Activity className="h-3.5 w-3.5 text-cyan-400 animate-pulse shrink-0" />;
  if (s === 'WAITING_APPROVAL') return <ShieldAlert className="h-3.5 w-3.5 text-amber-400 shrink-0" />;
  if (s === 'FAILED' || s === 'REJECTED') return <XCircle className="h-3.5 w-3.5 text-rose-400 shrink-0" />;
  if (s === 'CANCELLED') return <Pause className="h-3.5 w-3.5 text-slate-400 shrink-0" />;
  return <Clock className="h-3.5 w-3.5 text-slate-400 shrink-0" />;
}

export const MultiModuleOrchestrationPanel: React.FC<MultiModuleOrchestrationPanelProps> = ({
  isConnected,
  runs,
  computerContext,
  actionOperations,
  onRefreshContext,
  onRefreshRuns,
  onCancelRun,
  onCancelOperation,
}) => {
  const { pendingRequests: pendingPermissions } = usePermissionStore();
  const activeRun = runs[0] ?? null;
  const effectiveContext = computerContext || activeRun?.environment_snapshot || null;

  return (
    <div className="space-y-5">
      {!isConnected && (
        <div className="rounded-lg border border-amber-500/35 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200 flex items-center gap-2">
          <AlertTriangle className="h-4 w-4 text-amber-400 shrink-0" />
          <span>Sem ligação ativa ao runtime JARVIS. O estado abaixo reflete apenas a última sincronização conhecida (pode estar desatualizado).</span>
        </div>
      )}

      {/* 1. COMPUTER ENVIRONMENT CONTEXT: OBSERVED / INFERRED / EXPECTED SEPARATION */}
      <div className="rounded-xl border border-slate-800 bg-[#0b111a]/95 p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Monitor className="h-4 w-4 text-cyan-300" />
            <h3 className="text-sm font-semibold text-slate-100">
              Contexto Ambiental do Computer Agent
            </h3>
            {effectiveContext && (
              <span
                className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase ${
                  effectiveContext.observed_state.capture_available
                    ? 'border-emerald-500/35 bg-emerald-500/15 text-emerald-200'
                    : 'border-rose-500/35 bg-rose-500/15 text-rose-200'
                }`}
              >
                {effectiveContext.observed_state.capture_available ? 'Captura Real Ativa' : 'Captura Indisponível'}
              </span>
            )}
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={!isConnected}
              onClick={() => onRefreshContext('auto', undefined, false)}
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900/90 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-cyan-500/50 disabled:opacity-40 cursor-pointer"
            >
              <Eye className="h-3.5 w-3.5 text-cyan-300" />
              <span>Observar Agora</span>
            </button>
            <button
              type="button"
              disabled={!isConnected}
              onClick={onRefreshRuns}
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900/90 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-cyan-500/50 disabled:opacity-40 cursor-pointer"
            >
              <RefreshCw className="h-3.5 w-3.5 text-slate-300" />
              <span>Sincronizar</span>
            </button>
          </div>
        </div>

        {!effectiveContext ? (
          <div className="rounded-lg border border-slate-800/90 bg-slate-950/60 p-3 text-xs text-slate-400">
            Nenhuma observação do Computer Agent registada nesta sessão ainda. Clica em &ldquo;Observar Agora&rdquo; para recolher estado real.
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
            {/* Observed */}
            <div className="rounded-lg border border-slate-800 bg-[#0f1722] p-3 space-y-1.5">
              <div className="text-[11px] font-semibold uppercase tracking-wide text-cyan-300">
                Estado Observado (Real)
              </div>
              <div className="text-slate-300">
                Superfície: <span className="font-mono text-slate-100">{effectiveContext.observed_state.surface}</span>
              </div>
              <div className="text-slate-300">
                Método: <span className="font-mono text-slate-100">{effectiveContext.observed_state.capture_method}</span>
              </div>
              {effectiveContext.observed_state.active_window_title && (
                <div className="text-slate-300 truncate">
                  Janela/Título: <span className="text-slate-100">{effectiveContext.observed_state.active_window_title}</span>
                </div>
              )}
              {effectiveContext.observed_state.browser_url && (
                <div className="text-slate-300 truncate">
                  URL: <span className="font-mono text-cyan-200">{effectiveContext.observed_state.browser_url}</span>
                </div>
              )}
              {effectiveContext.observed_state.unavailable_reason && (
                <div className="text-rose-300 text-[11px]">
                  Limitação: {effectiveContext.observed_state.unavailable_reason}
                </div>
              )}
            </div>

            {/* Inferred */}
            <div className="rounded-lg border border-slate-800 bg-[#0f1722] p-3 space-y-1.5">
              <div className="text-[11px] font-semibold uppercase tracking-wide text-violet-300">
                Estado Inferido &amp; Incerteza
              </div>
              <div className="text-slate-200">{effectiveContext.inferred_state.summary}</div>
              <div className="flex items-center gap-3 text-[11px] text-slate-300">
                <span>Confiança: {Math.round(effectiveContext.inferred_state.confidence * 100)}%</span>
                <span>Incerteza: {Math.round(effectiveContext.inferred_state.uncertainty * 100)}%</span>
              </div>
              {effectiveContext.inferred_state.limitations.length > 0 && (
                <ul className="list-disc pl-4 text-[11px] text-amber-300/90 space-y-0.5">
                  {effectiveContext.inferred_state.limitations.slice(0, 3).map((lim, i) => (
                    <li key={i}>{lim}</li>
                  ))}
                </ul>
              )}
            </div>

            {/* Expected */}
            <div className="rounded-lg border border-slate-800 bg-[#0f1722] p-3 space-y-1.5">
              <div className="text-[11px] font-semibold uppercase tracking-wide text-emerald-300">
                Expectativas do Plano
              </div>
              <div>
                <span className={`inline-flex rounded border px-1.5 py-0.5 text-[10px] font-semibold ${statusTone(effectiveContext.expected_state.verification_status)}`}>
                  {effectiveContext.expected_state.verification_status}
                </span>
              </div>
              {effectiveContext.expected_state.divergences.length > 0 ? (
                <ul className="list-disc pl-4 text-[11px] text-rose-300 space-y-0.5">
                  {effectiveContext.expected_state.divergences.map((div, i) => (
                    <li key={i}>{div}</li>
                  ))}
                </ul>
              ) : (
                <div className="text-[11px] text-slate-400">
                  Sem divergências registadas na última verificação.
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      {/* 2. PENDING PERMISSIONS LINKED TO PHASE 5/6 AUTHORIZATION STORE */}
      {pendingPermissions.length > 0 && (
        <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 p-3 flex items-center justify-between text-xs text-amber-100">
          <div className="flex items-center gap-2">
            <ShieldAlert className="h-4 w-4 text-amber-400 shrink-0" />
            <span>
              Existem <strong>{pendingPermissions.length}</strong> autorização(ões) pendente(s) no PermissionGateway antes de continuar etapas mutáveis.
            </span>
          </div>
          <button
            type="button"
            onClick={() => usePermissionStore.getState().setModalOpen(true)}
            className="rounded border border-amber-400/40 bg-amber-500/20 px-3 py-1 font-medium text-amber-100 hover:bg-amber-500/30 cursor-pointer"
          >
            Rever Pedido
          </button>
        </div>
      )}

      {/* 3. MULTI-MODULE PLAN & DEPENDENCY GRAPH STEPS */}
      <div className="rounded-xl border border-slate-800 bg-[#0b111a]/95 p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Bot className="h-4 w-4 text-cyan-300" />
            <h3 className="text-sm font-semibold text-slate-100">
              Plano Composto Multi-Módulo ({runs.length} execução/ões)
            </h3>
          </div>
          {activeRun && ['RUNNING', 'WAITING_APPROVAL', 'PLANNED'].includes(activeRun.status.toUpperCase()) && (
            <button
              type="button"
              disabled={!isConnected}
              onClick={() => onCancelRun(activeRun.run_id, 'Cancelado pelo operador via painel Phase 6')}
              className="inline-flex items-center gap-1.5 rounded-md border border-rose-500/40 bg-rose-500/15 px-3 py-1 text-xs font-medium text-rose-200 hover:bg-rose-500/25 disabled:opacity-40 cursor-pointer"
            >
              <Square className="h-3.5 w-3.5" />
              <span>Cancelar Execução ({activeRun.run_id})</span>
            </button>
          )}
        </div>

        {!activeRun ? (
          <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-4 text-xs text-slate-400">
            Nenhum plano multi-módulo em curso. Planos coordenados entre Alex, Clara, Devon, Quinn e Computer Agent aparecem aqui em tempo real com dependências e verificações reais.
          </div>
        ) : (
          <div className="space-y-3">
            <div className="rounded-lg border border-slate-800 bg-[#0f1722] p-3 flex flex-wrap items-center justify-between gap-2">
              <div className="space-y-0.5">
                <div className="text-xs font-semibold text-slate-100">
                  {activeRun.plan?.goal || activeRun.run_id}
                </div>
                <div className="text-[11px] text-slate-400 font-mono">
                  run_id={activeRun.run_id} · proponente={activeRun.proposer || 'orchestrator'}
                </div>
              </div>
              <div className="flex items-center gap-2">
                <span className="text-xs font-mono text-slate-300">{activeRun.progress_percentage}%</span>
                <span className={`rounded border px-2 py-0.5 text-[11px] font-semibold ${statusTone(activeRun.status)}`}>
                  {activeRun.status}
                </span>
              </div>
            </div>

            {activeRun.error && (
              <div className="rounded-lg border border-rose-500/35 bg-rose-500/10 p-2.5 text-xs text-rose-200">
                Erro de execução: {activeRun.error}
              </div>
            )}

            <div className="space-y-2">
              {(activeRun.steps || []).map((step: OrchestrationStepData) => {
                const badge = AGENT_BADGE[step.owner_agent] || {
                  label: step.owner_agent,
                  tone: 'border-slate-600 bg-slate-800 text-slate-200',
                };
                return (
                  <div
                    key={step.step_id}
                    className="rounded-lg border border-slate-800/90 bg-[#0f1722]/90 p-3 flex flex-col gap-1.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        {renderStatusIcon(step.status)}
                        <span className="font-semibold text-slate-100">{step.title}</span>
                        <span className="font-mono text-[10px] text-slate-400">({step.step_id})</span>
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${badge.tone}`}>
                          {badge.label}
                        </span>
                        <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                          {step.action}
                        </span>
                        <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${statusTone(step.status)}`}>
                          {step.status}
                        </span>
                      </div>
                    </div>

                    <div className="flex flex-wrap gap-3 text-[11px] text-slate-400">
                      <span>Módulo: <span className="text-slate-200">{step.module}</span></span>
                      <span>Risco: <span className="text-slate-200">{step.risk_level}</span></span>
                      {step.depends_on.length > 0 && (
                        <span>Depende de: <span className="font-mono text-slate-200">{step.depends_on.join(', ')}</span></span>
                      )}
                      {step.permission_request_id && (
                        <span>Grant: <span className="font-mono text-cyan-200">{step.permission_request_id}</span></span>
                      )}
                    </div>

                    {step.error && (
                      <div className="text-[11px] text-rose-300">Falha: {step.error}</div>
                    )}
                    {step.recovery_note && (
                      <div className="text-[11px] text-amber-200">Recuperação: {step.recovery_note}</div>
                    )}
                  </div>
                );
              })}
            </div>

            {activeRun.recovery_events && activeRun.recovery_events.length > 0 && (
              <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 space-y-1">
                <div className="text-[11px] font-semibold uppercase text-amber-200">Registo de Recuperação Controlada</div>
                {activeRun.recovery_events.map((ev, idx) => (
                  <div key={idx} className="text-[11px] text-slate-300 font-mono">
                    [{String(ev.step_id || '')}] {String(ev.policy || '')} -&gt; {String(ev.outcome || '')}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      {/* 4. AUTHORITATIVE ACTIONBUS OPERATIONS LOG REUSING PHASE 5 STORE */}
      {actionOperations.length > 0 && (
        <div className="rounded-xl border border-slate-800 bg-[#0b111a]/95 p-4 space-y-2">
          <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-300">
            Operações ActionBus Ativas/Recentes
          </h4>
          <div className="space-y-1.5">
            {actionOperations.slice(0, 8).map((op) => (
              <div
                key={op.key}
                className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-800 bg-[#0f1722] px-3 py-1.5 text-[11px]"
              >
                <div className="flex items-center gap-2">
                  <span className="font-mono text-cyan-200">{op.action}</span>
                  <span className="font-mono text-slate-500">{op.operation_id || op.request_id}</span>
                </div>
                <div className="flex items-center gap-2">
                  <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${statusTone(op.state)}`}>
                    {op.state}
                  </span>
                  {op.operation_id && ['ACCEPTED', 'RUNNING', 'WAITING_APPROVAL'].includes(op.state) && (
                    <button
                      type="button"
                      onClick={() => onCancelOperation(op.operation_id!, 'Cancelado no painel')}
                      className="rounded border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 text-[10px] text-rose-200 hover:bg-rose-500/25 cursor-pointer"
                    >
                      Cancelar
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};
