import React, { useEffect, useState } from 'react';
import {
  Activity,
  Sparkles,
  Layers,
  GitBranch,
  Wrench,
  ShieldCheck,
  FileCheck,
  Cpu,
} from 'lucide-react';
import type { MissionControlStateData, CommandType } from '../../../protocol/websocket';
import { useAppSession } from '../../../context/AppSessionContext';
import { usePermissionStore } from '../../permissions/PermissionStore';
import { useOperationSyncStore } from '../../sync/operationSyncStore';
import { deriveRuntimeDiagnosticsSummary } from './runtimeDiagnosticsHelper';
import {
  ProductionOperationsPanel,
  ReliabilityIntelligencePanel,
  MissionRequirementsDiffPanel,
  MissionTaskGraphPanel,
  MissionPlanDiffPanel,
  MissionRepairPanel,
  AutonomousRepairConvergencePanel,
  MissionEvidenceLedgerPanel,
  SemanticGraphPanel,
  RuntimeContractDiscoveryPanel,
  PolymorphicSchemaPanel,
  ExperienceMemoryPanel,
  CrossProjectLearningPanel,
  ReleaseReadinessPanel,
  AutonomousLoopPanel,
} from './index';

interface MissionDiagnosticsViewProps {
  missionState: MissionControlStateData;
  onOpenInCode?: (filePath: string, line?: number) => void;
  onSendCommand?: (
    cmdType: CommandType,
    taskId?: string | null,
    payload?: Record<string, any>,
    reason?: string
  ) => void;
}

type DiagnosticCategory =
  | 'runtime'
  | 'reliability'
  | 'requirements'
  | 'planning'
  | 'execution'
  | 'security'
  | 'evidence'
  | 'advanced';

export const MissionDiagnosticsView: React.FC<MissionDiagnosticsViewProps> = ({
  missionState,
  onOpenInCode,
  onSendCommand,
}) => {
  const [activeCategory, setActiveCategory] = useState<DiagnosticCategory>('requirements');
  const [expandedEventId, setExpandedEventId] = useState<string | null>(null);
  const [selectedAdvancedPhase, setSelectedAdvancedPhase] = useState<string>('F40');
  const [showTechnicalInspector, setShowTechnicalInspector] = useState<boolean>(false);

  const {
    isConnected,
    runtimeWorkerHealth,
    runtimePing,
    runtimePingLatencyMs,
    runtimeEventLogs,
    runtimeDiagnosticsUpdatedAt,
    runtimeDiagnosticsError,
    refreshRuntimeDiagnostics,
    actionOperations,
    orchestrationRuns,
    computerContext,
    sentinelStatus,
    sentinelEvents,
  } = useAppSession();
  const syncState = useOperationSyncStore();
  const { pendingRequests } = usePermissionStore();

  useEffect(() => {
    if (showTechnicalInspector && (activeCategory === 'runtime' || activeCategory === 'reliability')) {
      void refreshRuntimeDiagnostics();
    }
  }, [showTechnicalInspector, activeCategory, refreshRuntimeDiagnostics]);

  const diagSummary = deriveRuntimeDiagnosticsSummary({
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

  const tabs: Array<{ id: DiagnosticCategory; label: string; icon: React.ComponentType<{ className?: string }> }> = [
    { id: 'requirements', label: 'Requisitos & Diff', icon: Layers },
    { id: 'planning', label: 'Planeamento & DAG', icon: GitBranch },
    { id: 'execution', label: 'Execução & Cura', icon: Wrench },
    { id: 'security', label: 'Segurança', icon: ShieldCheck },
    { id: 'evidence', label: 'Evidência', icon: FileCheck },
    ...(showTechnicalInspector
      ? [
          { id: 'runtime' as const, label: 'Runtime (Técnico)', icon: Activity },
          { id: 'reliability' as const, label: 'Fiabilidade (Técnico)', icon: Sparkles },
          { id: 'advanced' as const, label: 'Arquivo de Fases', icon: Cpu },
        ]
      : []),
  ];

  return (
    <div className="space-y-4 max-w-7xl mx-auto">
      {/* 1. COMPACT DIAGNOSTICS SUB-NAV + OPT-IN TECHNICAL INSPECTOR TOGGLE */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 pb-2.5">
        <div className="flex items-center gap-1.5 overflow-x-auto">
          {tabs.map((tab) => {
            const isActive = activeCategory === tab.id;
            const Icon = tab.icon;
            return (
              <button
                key={tab.id}
                id={`diag-subtab-${tab.id}`}
                onClick={() => setActiveCategory(tab.id)}
                className={`flex shrink-0 items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer ${
                  isActive
                    ? 'bg-sky-500/15 text-sky-200 font-semibold border border-sky-400/30'
                    : 'text-slate-400 hover:bg-slate-800/70 hover:text-slate-200 border border-transparent'
                }`}
              >
                <Icon className="h-3.5 w-3.5" />
                <span>{tab.label}</span>
              </button>
            );
          })}
        </div>

        <button
          type="button"
          onClick={() => {
            const next = !showTechnicalInspector;
            setShowTechnicalInspector(next);
            if (!next && ['runtime', 'reliability', 'advanced'].includes(activeCategory)) {
              setActiveCategory('requirements');
            }
          }}
          className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-[11px] font-medium transition cursor-pointer ${
            showTechnicalInspector
              ? 'border-sky-400/35 bg-sky-500/15 text-sky-200'
              : 'border-slate-800 bg-[#0f1722] text-slate-400 hover:text-white'
          }`}
        >
          <Cpu className="h-3.5 w-3.5" />
          <span>{showTechnicalInspector ? 'Ocultar Inspector Técnico' : 'Inspector Técnico'}</span>
        </button>
      </div>

      {/* 2. TAB: RUNTIME (OBSERVED WORKER & IPC TELEMETRY) */}
      {activeCategory === 'runtime' && (
        <div className="space-y-4">
          {/* Executive Runtime Summary (Strictly Observed) */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
            <div className="rounded-lg border border-white/8 bg-white/[0.02] p-3 text-center">
              <span className="text-[10px] text-gray-500 uppercase font-medium">Estado do Runtime</span>
              <p
                className={`mt-1 text-sm font-bold ${
                  diagSummary.operationalState === 'HEALTHY'
                    ? 'text-emerald-400'
                    : diagSummary.operationalState === 'DEGRADED'
                    ? 'text-amber-300'
                    : 'text-rose-300'
                }`}
              >
                {diagSummary.operationalState}
              </p>
            </div>
            <div className="rounded-lg border border-white/8 bg-white/[0.02] p-3 text-center">
              <span className="text-[10px] text-gray-500 uppercase font-medium">Workers Ativos</span>
              <p className="mt-1 text-sm font-bold text-cyan-300">
                {runtimeWorkerHealth !== null
                  ? `${diagSummary.runningWorkersCount}/${diagSummary.workers.length || 4}`
                  : 'UNAVAILABLE'}
              </p>
            </div>
            <div className="rounded-lg border border-white/8 bg-white/[0.02] p-3 text-center">
              <span className="text-[10px] text-gray-500 uppercase font-medium">Falhas ActionBus / Runs</span>
              <p
                className={`mt-1 text-sm font-bold ${
                  diagSummary.failedActionsCount + diagSummary.failedRunsCount > 0
                    ? 'text-rose-400'
                    : 'text-slate-200'
                }`}
              >
                {diagSummary.failedActionsCount + diagSummary.failedRunsCount}
              </p>
            </div>
            <div className="rounded-lg border border-white/8 bg-white/[0.02] p-3 text-center">
              <span className="text-[10px] text-gray-500 uppercase font-medium">RSS Total / IPC Ping</span>
              <p className="mt-1 text-xs font-mono font-bold text-gray-200 truncate">
                {diagSummary.totalWorkerRssMb !== null
                  ? `${diagSummary.totalWorkerRssMb.toFixed(1)} MB`
                  : 'UNAVAILABLE'}{' '}
                · {diagSummary.pingLatencyLabel}
              </p>
            </div>
          </div>

          <ProductionOperationsPanel missionId={missionState.mission_id} />
        </div>
      )}

      {/* 3. TAB: RELIABILITY (OBSERVED SYNC & REAL SRE TELEMETRY) */}
      {activeCategory === 'reliability' && (
        <div className="space-y-4">
          {/* Executive Reliability Summary (Strictly Observed) */}
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
            <div className="rounded-lg border border-white/8 bg-white/[0.02] p-3 text-center">
              <span className="text-[10px] text-gray-500 uppercase font-medium">Gate Observado</span>
              <p
                className={`mt-1 text-sm font-bold ${
                  diagSummary.reliabilityGate === 'OBSERVED_OK'
                    ? 'text-emerald-400'
                    : diagSummary.reliabilityGate === 'ATTENTION_REQUIRED'
                    ? 'text-amber-300'
                    : diagSummary.reliabilityGate === 'DEGRADED'
                    ? 'text-rose-400'
                    : 'text-slate-300'
                }`}
              >
                {diagSummary.reliabilityGate}
              </p>
            </div>
            <div className="rounded-lg border border-white/8 bg-white/[0.02] p-3 text-center">
              <span className="text-[10px] text-gray-500 uppercase font-medium">Eventos Rejeitados</span>
              <p className="mt-1 text-sm font-bold text-gray-200">
                {diagSummary.rejectedSyncEventsCount}
              </p>
            </div>
            <div className="rounded-lg border border-white/8 bg-white/[0.02] p-3 text-center">
              <span className="text-[10px] text-gray-500 uppercase font-medium">Restarts Workers</span>
              <p className="mt-1 text-sm font-bold text-cyan-300">
                {runtimeWorkerHealth !== null ? diagSummary.totalWorkerRestarts : 'UNAVAILABLE'}
              </p>
            </div>
            <div className="rounded-lg border border-white/8 bg-white/[0.02] p-3 text-center">
              <span className="text-[10px] text-gray-500 uppercase font-medium">Aprovações Pendentes</span>
              <p className="mt-1 text-sm font-bold text-amber-300">{pendingRequests.length}</p>
            </div>
            <div className="rounded-lg border border-white/8 bg-white/[0.02] p-3 text-center">
              <span className="text-[10px] text-gray-500 uppercase font-medium">Taxa Sucesso ActionBus</span>
              <p
                className={`mt-1 text-sm font-bold ${
                  diagSummary.actionSuccessRatePct === null
                    ? 'text-slate-300'
                    : diagSummary.actionSuccessRatePct >= 90
                    ? 'text-emerald-400'
                    : 'text-amber-300'
                }`}
              >
                {diagSummary.actionSuccessRateLabel}
              </p>
            </div>
          </div>

          <ReliabilityIntelligencePanel missionId={missionState.mission_id} />
        </div>
      )}

      {/* 4. TAB: REQUIREMENTS (F37 DIFF & REQUIREMENTS) */}
      {activeCategory === 'requirements' && (
        <div className="space-y-4">
          <MissionRequirementsDiffPanel missionState={missionState} />
        </div>
      )}

      {/* 5. TAB: PLANNING (F38 TASK GRAPH & PLAN DIFF) */}
      {activeCategory === 'planning' && (
        <div className="space-y-4">
          <MissionTaskGraphPanel
            missionState={missionState}
            deduplicatedEvents={missionState.events || []}
            expandedEventId={expandedEventId}
            onToggleExpandEvent={(id) =>
              setExpandedEventId((prev) => (prev === id ? null : id))
            }
            onSendCommand={onSendCommand || (() => {})}
          />
          <MissionPlanDiffPanel missionState={missionState} />
        </div>
      )}

      {/* 6. TAB: EXECUTION (REPAIRS & CONVERGENCE) */}
      {activeCategory === 'execution' && (
        <div className="space-y-4">
          <MissionRepairPanel missionState={missionState} onOpenInCode={onOpenInCode} />
          <AutonomousRepairConvergencePanel />
        </div>
      )}

      {/* 7. TAB: SECURITY (SENTINEL & POLICIES — REAL STATUS) */}
      {activeCategory === 'security' && (
        <div className="space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div className="rounded-lg border border-white/8 bg-white/[0.02] p-4 text-center">
              <span className="text-xs text-gray-500 uppercase font-medium">Estado do Sentinel</span>
              <p
                className={`mt-1 text-base font-bold ${
                  sentinelStatus
                    ? sentinelStatus.status === 'RUNNING'
                      ? 'text-emerald-400'
                      : 'text-amber-300'
                    : 'text-slate-300'
                }`}
              >
                {sentinelStatus
                  ? `${sentinelStatus.status} (${sentinelStatus.posture})`
                  : 'UNAVAILABLE'}
              </p>
            </div>
            <div className="rounded-lg border border-white/8 bg-white/[0.02] p-4 text-center">
              <span className="text-xs text-gray-500 uppercase font-medium">Pedidos HITL Pendentes</span>
              <p className="mt-1 text-base font-bold text-amber-300">{pendingRequests.length}</p>
            </div>
            <div className="rounded-lg border border-white/8 bg-white/[0.02] p-4 text-center">
              <span className="text-xs text-gray-500 uppercase font-medium">Eventos Observados</span>
              <p className="mt-1 text-base font-bold text-gray-300">{sentinelEvents.length}</p>
            </div>
          </div>
          <div className="rounded-lg border border-white/8 bg-white/[0.02] p-4 text-xs text-gray-300 leading-relaxed">
            <h3 className="font-semibold text-white mb-2">Políticas de Segurança do Sentinel</h3>
            <p>
              O Watchdog monitoriza a execução contra adulteração de comandos, path traversal e
              modificações fora da sandbox do projeto. Ações de alto risco exigem aprovação humana
              explícita antes da execução autónoma.
            </p>
          </div>
        </div>
      )}

      {/* 8. TAB: EVIDENCE */}
      {activeCategory === 'evidence' && (
        <div className="space-y-4">
          <MissionEvidenceLedgerPanel missionState={missionState} onOpenInCode={onOpenInCode} />
        </div>
      )}

      {/* 9. TAB: ADVANCED (ARQUIVO DE FASES) */}
      {activeCategory === 'advanced' && (
        <div className="space-y-4">
          <div className="flex items-center justify-between border-b border-white/8 pb-3">
            <div>
              <h3 className="text-sm font-semibold text-white">Arquivo de Fases Avançado</h3>
              <p className="text-xs text-gray-400">
                Inspecione módulos e artefactos históricos específicos de engenharia
              </p>
            </div>

            <div className="relative">
              <select
                value={selectedAdvancedPhase}
                onChange={(e) => setSelectedAdvancedPhase(e.target.value)}
                className="rounded-md border border-white/10 bg-[#0c1318] px-3 py-1.5 text-xs text-gray-200 outline-none focus:border-cyan-400/40"
              >
                <option value="F40">Fase 40: Autonomous Loop</option>
                <option value="F42">Fase 42: Experience Memory</option>
                <option value="F44">Fase 44: Semantic Graph</option>
                <option value="F45">Fase 45: Contract Discovery</option>
                <option value="F47">Fase 47: Polymorphic Contracts</option>
                <option value="F63">Fase 63: Cross-Project Learning</option>
                <option value="F70">Fase 70: Release Readiness</option>
              </select>
            </div>
          </div>

          <div className="rounded-lg border border-white/8 bg-white/[0.01] p-4">
            {selectedAdvancedPhase === 'F40' && <AutonomousLoopPanel missionId={missionState.mission_id} />}
            {selectedAdvancedPhase === 'F42' && <ExperienceMemoryPanel missionId={missionState.mission_id} />}
            {selectedAdvancedPhase === 'F44' && <SemanticGraphPanel missionId={missionState.mission_id} />}
            {selectedAdvancedPhase === 'F45' && <RuntimeContractDiscoveryPanel missionId={missionState.mission_id} />}
            {selectedAdvancedPhase === 'F47' && <PolymorphicSchemaPanel missionId={missionState.mission_id} />}
            {selectedAdvancedPhase === 'F63' && <CrossProjectLearningPanel />}
            {selectedAdvancedPhase === 'F70' && <ReleaseReadinessPanel missionId={missionState.mission_id} />}
          </div>
        </div>
      )}
    </div>
  );
};

export default MissionDiagnosticsView;
