import React, { useEffect, useState } from 'react';
import {
  Activity,
  Cpu,
  Database,
  Monitor,
  RefreshCw,
  Sparkles,
} from 'lucide-react';
import { useAppSession } from '../../../context/AppSessionContext';
import { usePermissionStore } from '../../permissions/PermissionStore';
import { useOperationSyncStore } from '../../sync/operationSyncStore';
import { deriveRuntimeDiagnosticsSummary } from './runtimeDiagnosticsHelper';

interface ReliabilityIntelligencePanelProps {
  missionId?: string;
}

type ReliabilitySubtab = 'sync_telemetry' | 'computer_surface' | 'models_status';

export const ReliabilityIntelligencePanel: React.FC<ReliabilityIntelligencePanelProps> = ({
  missionId = 'active_runtime',
}) => {
  const {
    isConnected,
    runtimeWorkerHealth,
    runtimePing,
    runtimePingLatencyMs,
    runtimeEventLogs,
    runtimeDiagnosticsUpdatedAt,
    runtimeDiagnosticsError,
    isRefreshingRuntimeDiagnostics,
    refreshRuntimeDiagnostics,
    actionOperations,
    orchestrationRuns,
    computerContext,
    sentinelStatus,
  } = useAppSession();
  const syncState = useOperationSyncStore();
  const { pendingRequests } = usePermissionStore();

  const [activeSubtab, setActiveSubtab] = useState<ReliabilitySubtab>('sync_telemetry');

  useEffect(() => {
    void refreshRuntimeDiagnostics();
  }, [refreshRuntimeDiagnostics]);

  const summary = deriveRuntimeDiagnosticsSummary({
    isConnected,
    connectionStatus: syncState.connectionStatus,
    workerHealth: runtimeWorkerHealth,
    runtimePing,
    pingLatencyMs: runtimePingLatencyMs,
    eventLogs: runtimeEventLogs,
    sentinelStatus,
    diagnosticsUpdatedAt: runtimeDiagnosticsUpdatedAt,
    diagnosticsError: runtimeDiagnosticsError,
    actionOperations,
    orchestrationRuns,
    computerContext,
    syncMetrics: syncState.metrics,
    pendingPermissionsCount: pendingRequests.length,
  });

  const subtabs: Array<{ id: ReliabilitySubtab; label: string; icon: React.ComponentType<{ className?: string }>; elementId: string }> = [
    { id: 'sync_telemetry', label: '01. Sincronização & Workers', icon: Activity, elementId: 'rel-tab-observations' },
    { id: 'computer_surface', label: '02. Superfície ComputerAgent', icon: Monitor, elementId: 'rel-tab-computer-surface' },
    { id: 'models_status', label: '03. Telemetria SRE & Auditoria', icon: Cpu, elementId: 'rel-tab-models-status' },
  ];

  const handleEvaluate = () => {
    void refreshRuntimeDiagnostics();
  };

  return (
    <div className="flex flex-col h-full bg-slate-950 text-slate-100 rounded-lg overflow-hidden border border-slate-800 shadow-2xl">
      {/* Header */}
      <div className="flex items-center justify-between px-6 py-4 border-b border-slate-800 bg-[#0b111a]">
        <div className="flex items-center space-x-3">
          <div className="p-2 bg-indigo-500/10 rounded-lg border border-indigo-500/20 text-indigo-400">
            <Sparkles className="w-5 h-5" />
          </div>
          <div>
            <h2 className="text-lg font-bold tracking-tight text-white flex items-center gap-2">
              Integridade &amp; Fiabilidade Observada
              <span className="text-xs px-2 py-0.5 rounded-full font-mono font-semibold bg-indigo-500/20 text-indigo-300 border border-indigo-500/30">
                SYNC + IPC
              </span>
            </h2>
            <p className="text-xs text-slate-400 font-mono">
              Missão: {missionId} | Última atualização: {summary.lastCheckLabel}
            </p>
          </div>
        </div>

        <div className="flex items-center space-x-4">
          <div className="text-right">
            <div className="text-[10px] text-slate-400 uppercase tracking-wider font-mono">Estado de Fiabilidade</div>
            <div className="flex items-center justify-end gap-2">
              <span
                id="rel-gate-badge"
                className={`font-mono text-sm font-bold ${
                  summary.reliabilityGate === 'OBSERVED_OK'
                    ? 'text-emerald-400'
                    : summary.reliabilityGate === 'ATTENTION_REQUIRED'
                    ? 'text-amber-300'
                    : summary.reliabilityGate === 'DEGRADED'
                    ? 'text-rose-400'
                    : 'text-slate-300'
                }`}
              >
                {summary.reliabilityGate}
              </span>
            </div>
          </div>
          <button
            id="rel-eval-cycle-btn"
            type="button"
            onClick={handleEvaluate}
            disabled={isRefreshingRuntimeDiagnostics}
            className="flex items-center gap-2 px-3 py-1.5 bg-indigo-600 hover:bg-indigo-500 text-white rounded text-xs font-semibold transition-all shadow shadow-indigo-600/30 disabled:opacity-50 cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${isRefreshingRuntimeDiagnostics ? 'animate-spin' : ''}`} />
            {isRefreshingRuntimeDiagnostics ? 'A verificar...' : 'Revalidar Estado'}
          </button>
        </div>
      </div>

      {/* Navigation */}
      <div className="flex items-center overflow-x-auto border-b border-slate-800 bg-slate-900/40 px-2 scrollbar-thin scrollbar-thumb-slate-700">
        {subtabs.map((tab) => {
          const Icon = tab.icon;
          const isActive = activeSubtab === tab.id;
          return (
            <button
              key={tab.id}
              id={tab.elementId}
              type="button"
              onClick={() => setActiveSubtab(tab.id)}
              className={`flex items-center space-x-1.5 px-3 py-2.5 text-xs font-medium border-b-2 whitespace-nowrap transition-colors cursor-pointer ${
                isActive
                  ? 'border-indigo-400 text-indigo-300 bg-indigo-500/10'
                  : 'border-transparent text-slate-400 hover:text-slate-200 hover:bg-slate-800/40'
              }`}
            >
              <Icon className="w-3.5 h-3.5" />
              <span>{tab.label}</span>
            </button>
          );
        })}
      </div>

      {/* Content */}
      <div className="flex-1 p-6 overflow-y-auto bg-slate-950/60 font-sans">
        {activeSubtab === 'sync_telemetry' && (
          <div className="space-y-4" id="rel-content-observations">
            <h3 className="text-sm font-semibold text-slate-200">
              Métricas Reais de Sincronização (`OperationSyncStore`) &amp; Pool de Workers
            </h3>
            <div className="grid grid-cols-2 md:grid-cols-4 gap-4 font-mono">
              <div className="p-4 bg-slate-900/70 border border-slate-800 rounded-lg">
                <div className="text-xs text-slate-400">Eventos Aplicados</div>
                <div className="text-sm font-bold text-white mt-1">{syncState.metrics.appliedCount}</div>
              </div>
              <div className="p-4 bg-slate-900/70 border border-slate-800 rounded-lg">
                <div className="text-xs text-slate-400">Rejeitados / Obsoletos</div>
                <div className={`text-sm font-bold mt-1 ${summary.rejectedSyncEventsCount > 0 ? 'text-amber-300' : 'text-slate-200'}`}>
                  {summary.rejectedSyncEventsCount} (malformed={syncState.metrics.malformedRejected})
                </div>
              </div>
              <div className="p-4 bg-slate-900/70 border border-slate-800 rounded-lg">
                <div className="text-xs text-slate-400">Reconciliações / Duplicados</div>
                <div className="text-sm font-bold text-cyan-300 mt-1">
                  {syncState.metrics.reconciliations} / {syncState.metrics.duplicatesIgnored}
                </div>
              </div>
              <div className="p-4 bg-slate-900/70 border border-slate-800 rounded-lg">
                <div className="text-xs text-slate-400">Autorizações Pendentes (HITL)</div>
                <div className={`text-sm font-bold mt-1 ${pendingRequests.length > 0 ? 'text-amber-300' : 'text-slate-200'}`}>
                  {pendingRequests.length}
                </div>
              </div>
            </div>
          </div>
        )}

        {activeSubtab === 'computer_surface' && (
          <div className="space-y-4" id="rel-content-computer-surface">
            <h3 className="text-sm font-semibold text-slate-200">Perceção Real do ComputerAgent</h3>
            {!computerContext ? (
              <div className="p-4 bg-slate-900/70 border border-slate-800 rounded-lg font-mono text-xs text-slate-300">
                UNAVAILABLE — Nenhuma captura ambiental `computer_context_updated` recebida até ao momento.
              </div>
            ) : (
              <div className="p-4 bg-slate-900/70 border border-slate-800 rounded-lg space-y-2 font-mono text-xs">
                <div className="flex items-center justify-between">
                  <span className="text-white font-bold">Superfície: {computerContext.observed_state.surface}</span>
                  <span
                    className={`px-2 py-0.5 rounded border text-[10px] font-bold ${
                      computerContext.observed_state.capture_available
                        ? 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40'
                        : 'bg-rose-500/20 text-rose-300 border-rose-500/40'
                    }`}
                  >
                    {computerContext.observed_state.capture_available ? 'CAPTURE_AVAILABLE' : 'UNAVAILABLE'}
                  </span>
                </div>
                <p className="text-slate-300">
                  Inferred: {computerContext.inferred_state.summary} (confidence={computerContext.inferred_state.confidence})
                </p>
                <p className="text-slate-400">
                  Expected Verification: {computerContext.expected_state.verification_status}
                </p>
                {computerContext.observed_state.unavailable_reason && (
                  <p className="text-rose-300">
                    Reason: {computerContext.observed_state.unavailable_reason}
                  </p>
                )}
              </div>
            )}
          </div>
        )}

        {activeSubtab === 'models_status' && (
          <div className="space-y-4" id="rel-content-models-status">
            <h3 className="text-sm font-semibold text-slate-200">
              Telemetria SRE Real &amp; Auditoria de Fiabilidade (Tauri IPC + SQLite)
            </h3>

            <div className="grid grid-cols-2 md:grid-cols-4 gap-4 font-mono">
              <div className="p-4 bg-slate-900/70 border border-slate-800 rounded-lg">
                <div className="text-xs text-slate-400">Taxa Sucesso ActionBus</div>
                <div
                  className={`text-sm font-bold mt-1 ${
                    summary.actionSuccessRatePct === null
                      ? 'text-slate-300'
                      : summary.actionSuccessRatePct >= 90
                      ? 'text-emerald-300'
                      : 'text-amber-300'
                  }`}
                >
                  {summary.actionSuccessRateLabel}
                </div>
                <div className="text-[10px] text-slate-500 mt-0.5">
                  ok={summary.succeededActionsCount} failed={summary.failedActionsCount}
                </div>
              </div>

              <div className="p-4 bg-slate-900/70 border border-slate-800 rounded-lg">
                <div className="text-xs text-slate-400">Memória Workers (RSS)</div>
                <div className="text-sm font-bold text-cyan-300 mt-1">
                  {summary.totalWorkerRssMb !== null
                    ? `${summary.totalWorkerRssMb.toFixed(1)} MB`
                    : 'UNAVAILABLE'}
                </div>
                <div className="text-[10px] text-slate-500 mt-0.5">
                  restarts={runtimeWorkerHealth !== null ? summary.totalWorkerRestarts : 'UNAVAILABLE'}
                </div>
              </div>

              <div className="p-4 bg-slate-900/70 border border-slate-800 rounded-lg">
                <div className="text-xs text-slate-400">Latência IPC (system_ping)</div>
                <div className="text-sm font-bold text-white mt-1">{summary.pingLatencyLabel}</div>
                <div className="text-[10px] text-slate-500 mt-0.5">
                  {runtimePing ? `runtime=${runtimePing.runtime}` : 'UNAVAILABLE'}
                </div>
              </div>

              <div className="p-4 bg-slate-900/70 border border-slate-800 rounded-lg">
                <div className="text-xs text-slate-400">Sentinel / Eventos SQLite</div>
                <div className="text-sm font-bold text-slate-100 mt-1 truncate">
                  {summary.sentinelPostureLabel}
                </div>
                <div className="text-[10px] text-slate-500 mt-0.5">
                  ledger={summary.eventLogsAvailable ? `${summary.recentEventLogs.length} eventos` : 'UNAVAILABLE'}
                </div>
              </div>
            </div>

            <div className="p-4 bg-slate-900/70 border border-slate-800 rounded-lg space-y-2.5 font-mono text-xs">
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-2 font-bold text-slate-200">
                  <Database className="w-4 h-4 text-indigo-400" />
                  Eventos Recentes de Auditoria (`event_sourcing_log`)
                </span>
                <span className="px-2 py-0.5 rounded bg-slate-950 text-slate-300 border border-slate-700 font-bold text-[10px]">
                  {summary.eventLogsAvailable ? `${summary.recentEventLogs.length} OBSERVADOS` : 'UNAVAILABLE'}
                </span>
              </div>

              {!summary.eventLogsAvailable ? (
                <p className="text-slate-400">
                  UNAVAILABLE — Nenhum registo recebido de `sqlite_list_event_logs` (runtime desconectado ou fora do Tauri IPC).
                </p>
              ) : summary.recentEventLogs.length === 0 ? (
                <p className="text-slate-400">
                  Sem eventos registados na tabela `event_sourcing_log`.
                </p>
              ) : (
                <div className="space-y-1.5 max-h-56 overflow-y-auto pr-1">
                  {summary.recentEventLogs.slice(0, 10).map((ev) => (
                    <div
                      key={ev.id}
                      className="flex items-start justify-between gap-3 rounded bg-slate-950/70 border border-slate-800/90 px-2.5 py-2"
                    >
                      <div className="min-w-0">
                        <span className="font-semibold text-indigo-300">{ev.event_type}</span>
                        {ev.details && (
                          <p className="text-[11px] text-slate-400 mt-0.5 break-all line-clamp-2">
                            {ev.details}
                          </p>
                        )}
                      </div>
                      <span className="shrink-0 text-[10px] text-slate-500">{ev.timestamp}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
