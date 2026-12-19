import React, { useEffect, useState } from 'react';
import {
  Activity,
  BookOpen,
  Database,
  HeartPulse,
  RefreshCw,
  Terminal,
} from 'lucide-react';
import { useAppSession } from '../../../context/AppSessionContext';
import { usePermissionStore } from '../../permissions/PermissionStore';
import { useOperationSyncStore } from '../../sync/operationSyncStore';
import { deriveRuntimeDiagnosticsSummary } from './runtimeDiagnosticsHelper';

interface ProductionOperationsPanelProps {
  missionId?: string;
}

type ProdOpsSubtab = 'runtime' | 'health' | 'action_bus' | 'sre_status';

export const ProductionOperationsPanel: React.FC<ProductionOperationsPanelProps> = ({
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

  const [activeSubtab, setActiveSubtab] = useState<ProdOpsSubtab>('runtime');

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

  const subtabs: Array<{ id: ProdOpsSubtab; label: string; icon: React.ComponentType<{ className?: string }>; elementId: string }> = [
    { id: 'runtime', label: '01. Workers & Runtime', icon: Activity, elementId: 'prod-ops-tab-runtime' },
    { id: 'health', label: '02. Healthchecks Reais', icon: HeartPulse, elementId: 'prod-ops-tab-health' },
    { id: 'action_bus', label: '03. ActionBus & Runs', icon: Terminal, elementId: 'prod-ops-tab-action-bus' },
    { id: 'sre_status', label: '04. Telemetria SRE & Ledger', icon: BookOpen, elementId: 'prod-ops-tab-sre-status' },
  ];

  const handleRefresh = () => {
    void refreshRuntimeDiagnostics();
  };

  return (
    <div className="flex flex-col h-full bg-slate-950 text-slate-100 rounded-lg overflow-hidden border border-slate-800 shadow-2xl">
      {/* Header */}
      <div className="flex items-center justify-between px-6 py-4 border-b border-slate-800 bg-[#0b111a]">
        <div className="flex items-center space-x-3">
          <div className="p-2 bg-indigo-500/20 text-indigo-400 rounded-md border border-indigo-500/30">
            <Activity className="w-5 h-5" />
          </div>
          <div>
            <div className="flex items-center space-x-2">
              <h2 className="text-lg font-bold text-white tracking-wide">
                Telemetria Real de Operações &amp; Workers
              </h2>
              <span className="text-xs px-2 py-0.5 rounded-full font-mono bg-indigo-500/10 text-indigo-400 border border-indigo-500/30">
                TAURI IPC
              </span>
            </div>
            <p className="text-xs text-slate-400 mt-0.5 font-mono">
              Missão: {missionId} | Última leitura: {summary.lastCheckLabel}
            </p>
          </div>
        </div>

        <div className="flex items-center space-x-4">
          <div className="flex flex-col items-end font-mono">
            <span className="text-[10px] text-slate-400 uppercase tracking-wider">Estado Observado</span>
            <span
              id="prod-ops-state-badge"
              className={`text-xs font-bold px-2.5 py-1 rounded border mt-0.5 ${
                summary.operationalState === 'HEALTHY'
                  ? 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40'
                  : summary.operationalState === 'DEGRADED'
                  ? 'bg-amber-500/20 text-amber-300 border-amber-500/40'
                  : 'bg-rose-500/20 text-rose-300 border-rose-500/40'
              }`}
            >
              {summary.operationalState}
            </span>
          </div>
          <button
            id="prod-ops-btn-evaluate"
            type="button"
            onClick={handleRefresh}
            disabled={isRefreshingRuntimeDiagnostics}
            className="flex items-center space-x-2 px-3.5 py-1.5 rounded bg-indigo-600 hover:bg-indigo-500 active:bg-indigo-700 text-white text-xs font-semibold shadow transition disabled:opacity-50 cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${isRefreshingRuntimeDiagnostics ? 'animate-spin' : ''}`} />
            <span>{isRefreshingRuntimeDiagnostics ? 'A consultar IPC...' : 'Atualizar Telemetria'}</span>
          </button>
        </div>
      </div>

      {/* Navigation */}
      <div className="flex items-center px-4 py-2 border-b border-slate-800 bg-slate-900/40 overflow-x-auto space-x-1 scrollbar-none">
        {subtabs.map((tab) => {
          const Icon = tab.icon;
          const isActive = activeSubtab === tab.id;
          return (
            <button
              key={tab.id}
              id={tab.elementId}
              type="button"
              onClick={() => setActiveSubtab(tab.id)}
              className={`flex items-center space-x-2 px-3 py-1.5 rounded text-xs font-medium whitespace-nowrap transition-all cursor-pointer ${
                isActive
                  ? 'bg-indigo-600 text-white shadow-md shadow-indigo-600/20'
                  : 'text-slate-400 hover:text-slate-200 hover:bg-slate-800/60'
              }`}
            >
              <Icon className="w-3.5 h-3.5" />
              <span>{tab.label}</span>
            </button>
          );
        })}
      </div>

      {/* Content */}
      <div className="flex-1 p-6 overflow-y-auto bg-slate-950/60">
        {activeSubtab === 'runtime' && (
          <div id="prod-ops-view-runtime" className="space-y-6">
            <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
              <div className="p-4 rounded-lg bg-slate-900/80 border border-slate-800">
                <span className="text-xs text-slate-400 font-mono">Workers Ativos</span>
                <p className="text-xl font-bold text-white mt-1">
                  {runtimeWorkerHealth !== null ? `${summary.runningWorkersCount} / ${summary.workers.length || 4}` : 'UNAVAILABLE'}
                </p>
                <span className="text-[10px] text-slate-400 font-mono">
                  Roles esperados: ai, study, mission, voice
                </span>
              </div>
              <div className="p-4 rounded-lg bg-slate-900/80 border border-slate-800">
                <span className="text-xs text-slate-400 font-mono">Tauri Core Ping</span>
                <p className="text-xl font-bold text-cyan-300 mt-1">
                  {runtimePing ? runtimePing.runtime : 'UNAVAILABLE'}
                </p>
                <span className="text-[10px] text-slate-400 font-mono">
                  {runtimePing
                    ? `ok=${String(runtimePing.ok)} · ${summary.pingLatencyLabel}`
                    : 'Sem resposta system_ping'}
                </span>
              </div>
              <div className="p-4 rounded-lg bg-slate-900/80 border border-slate-800">
                <span className="text-xs text-slate-400 font-mono">Falhas ActionBus</span>
                <p className={`text-xl font-bold mt-1 ${summary.failedActionsCount > 0 ? 'text-rose-400' : 'text-slate-200'}`}>
                  {summary.failedActionsCount}
                </p>
                <span className="text-[10px] text-slate-400 font-mono">
                  Ativas: {summary.activeActionsCount}
                </span>
              </div>
              <div className="p-4 rounded-lg bg-slate-900/80 border border-slate-800">
                <span className="text-xs text-slate-400 font-mono">Restarts Acumulados</span>
                <p className="text-xl font-bold text-white mt-1">
                  {runtimeWorkerHealth !== null ? summary.totalWorkerRestarts : 'UNAVAILABLE'}
                </p>
                <span className="text-[10px] text-slate-400 font-mono">Fonte: Rust WorkerSupervisor</span>
              </div>
            </div>

            {runtimeWorkerHealth === null || runtimeWorkerHealth.length === 0 ? (
              <div className="p-4 rounded-lg bg-slate-900/70 border border-amber-500/30 font-mono text-xs text-amber-200 space-y-1">
                <div className="font-bold">STATUS: UNAVAILABLE</div>
                <p>
                  {runtimeDiagnosticsError ||
                    'Nenhum snapshot real recebido de `get_worker_health`. Nenhuma métrica sintética foi gerada.'}
                </p>
              </div>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {runtimeWorkerHealth.map((w) => (
                  <div key={w.role} className="p-4 rounded-lg bg-slate-900/80 border border-slate-800 space-y-2 font-mono text-xs">
                    <div className="flex items-center justify-between">
                      <span className="font-bold text-white uppercase">worker:{w.role}</span>
                      <span
                        className={`px-2 py-0.5 rounded border text-[10px] font-bold ${
                          w.running
                            ? 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40'
                            : 'bg-rose-500/20 text-rose-300 border-rose-500/40'
                        }`}
                      >
                        {w.running ? w.health.toUpperCase() : 'STOPPED'}
                      </span>
                    </div>
                    <div className="text-slate-300 grid grid-cols-2 gap-1 text-[11px]">
                      <span>PID: {w.pid ?? 'none'}</span>
                      <span>RSS: {w.rss_memory_mb.toFixed(1)} MB</span>
                      <span>Active Tasks: {w.active_tasks}</span>
                      <span>Restarts: {w.restart_count}</span>
                    </div>
                    <div className="text-[10px] text-slate-400 truncate">
                      Capabilities: {w.capabilities.length > 0 ? w.capabilities.join(', ') : 'none'}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {activeSubtab === 'health' && (
          <div id="prod-ops-view-health" className="space-y-4">
            <h3 className="text-sm font-bold text-slate-200">
              Healthchecks Tri-State Observados (Tauri IPC &amp; Worker Pool)
            </h3>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {summary.checks.map((c) => (
                <div key={c.name} className="p-3.5 rounded-lg bg-slate-900/80 border border-slate-800 flex items-start justify-between gap-3">
                  <div>
                    <span className="font-mono text-xs font-semibold text-white">{c.name}</span>
                    <p className="text-[11px] text-slate-400 mt-1 font-mono break-all">{c.details}</p>
                  </div>
                  <span
                    className={`shrink-0 text-[10px] font-mono font-bold px-2 py-0.5 rounded border ${
                      c.status === 'HEALTHY'
                        ? 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40'
                        : c.status === 'UNHEALTHY'
                        ? 'bg-rose-500/20 text-rose-300 border-rose-500/40'
                        : 'bg-slate-700/50 text-slate-300 border-slate-600'
                    }`}
                  >
                    {c.status}
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}

        {activeSubtab === 'action_bus' && (
          <div id="prod-ops-view-action-bus" className="space-y-4">
            <h3 className="text-sm font-bold text-slate-200">
              Operações Reais no ActionBus ({actionOperations.length}) &amp; Orquestrações ({orchestrationRuns.length})
            </h3>
            {actionOperations.length === 0 ? (
              <div className="p-4 rounded-lg bg-slate-900/70 border border-slate-800 font-mono text-xs text-slate-400">
                Nenhuma operação registada nesta sessão pelo `OperationSyncStore`.
              </div>
            ) : (
              <div className="space-y-2 font-mono text-xs">
                {actionOperations.slice(0, 20).map((op) => (
                  <div key={op.key} className="p-3 rounded bg-slate-900/80 border border-slate-800 flex items-center justify-between gap-2">
                    <div>
                      <span className="font-bold text-indigo-300">{op.action}</span>
                      <span className="text-slate-400 ml-2">({op.caller_role || '?'} → {op.target_role || '?'})</span>
                    </div>
                    <span className="px-2 py-0.5 rounded border border-slate-700 bg-slate-950 text-slate-200 text-[10px]">
                      {op.state}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {activeSubtab === 'sre_status' && (
          <div id="prod-ops-view-sre-status" className="space-y-4">
            <div className="grid grid-cols-2 md:grid-cols-4 gap-4 font-mono">
              <div className="p-4 rounded-lg bg-slate-900/80 border border-slate-800">
                <span className="text-xs text-slate-400">Taxa Sucesso ActionBus</span>
                <p
                  className={`text-xl font-bold mt-1 ${
                    summary.actionSuccessRatePct === null
                      ? 'text-slate-300'
                      : summary.actionSuccessRatePct >= 90
                      ? 'text-emerald-300'
                      : 'text-amber-300'
                  }`}
                >
                  {summary.actionSuccessRateLabel}
                </p>
                <span className="text-[10px] text-slate-400">
                  OK: {summary.succeededActionsCount} · Falhas: {summary.failedActionsCount}
                </span>
              </div>

              <div className="p-4 rounded-lg bg-slate-900/80 border border-slate-800">
                <span className="text-xs text-slate-400">Memória Workers (RSS)</span>
                <p className="text-xl font-bold text-cyan-300 mt-1">
                  {summary.totalWorkerRssMb !== null
                    ? `${summary.totalWorkerRssMb.toFixed(1)} MB`
                    : 'UNAVAILABLE'}
                </p>
                <span className="text-[10px] text-slate-400">
                  Saudáveis: {runtimeWorkerHealth !== null ? `${summary.healthyWorkersCount}/${summary.workers.length || 4}` : 'UNAVAILABLE'}
                </span>
              </div>

              <div className="p-4 rounded-lg bg-slate-900/80 border border-slate-800">
                <span className="text-xs text-slate-400">Latência IPC (system_ping)</span>
                <p className="text-xl font-bold text-white mt-1">{summary.pingLatencyLabel}</p>
                <span className="text-[10px] text-slate-400">
                  Runtime: {runtimePing?.runtime || 'UNAVAILABLE'}
                </span>
              </div>

              <div className="p-4 rounded-lg bg-slate-900/80 border border-slate-800">
                <span className="text-xs text-slate-400">Postura Sentinel</span>
                <p className="text-sm font-bold text-slate-100 mt-2 truncate">
                  {summary.sentinelPostureLabel}
                </p>
                <span className="text-[10px] text-slate-400">
                  HITL pendentes: {pendingRequests.length}
                </span>
              </div>
            </div>

            <div className="p-4 rounded-lg bg-slate-900/80 border border-slate-800 space-y-3 font-mono text-xs">
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-2 font-bold text-slate-200">
                  <Database className="w-4 h-4 text-indigo-400" />
                  Ledger SQLite Observado (<code className="font-mono text-indigo-300">sqlite_list_event_logs</code>)
                </span>
                <span className="text-[10px] font-bold px-2 py-0.5 rounded border border-slate-700 bg-slate-950 text-slate-300">
                  {summary.eventLogsAvailable ? `${summary.recentEventLogs.length} REGISTOS` : 'UNAVAILABLE'}
                </span>
              </div>

              {!summary.eventLogsAvailable ? (
                <p className="text-amber-200">
                  UNAVAILABLE — Sem resposta ativa do comando <code className="font-mono">sqlite_list_event_logs</code> neste ambiente.
                </p>
              ) : summary.recentEventLogs.length === 0 ? (
                <p className="text-slate-400">
                  Ledger SQLite acessível — 0 eventos registados em `event_sourcing_log` até ao momento.
                </p>
              ) : (
                <div className="space-y-1.5 max-h-64 overflow-y-auto pr-1">
                  {summary.recentEventLogs.slice(0, 15).map((ev) => (
                    <div
                      key={ev.id}
                      className="p-2.5 rounded bg-slate-950/70 border border-slate-800/90 flex items-start justify-between gap-3"
                    >
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <span className="text-[10px] text-slate-500">#{ev.id}</span>
                          <span className="font-semibold text-indigo-300 truncate">{ev.event_type}</span>
                        </div>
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
