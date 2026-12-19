import type {
  SqliteEventLogEntry,
  TauriPingResult,
  WorkerHealthSnapshot,
} from '../../../transport/TransportTypes.ts';
import type { ActionOperationRecord, SyncConnectionStatus, SyncMetrics } from '../../sync/operationSyncStore.ts';
import type {
  ComputerEnvironmentContextData,
  OrchestrationRunData,
  SentinelStatusData,
} from '../../../protocol/websocket';

export type RealCheckStatus = 'HEALTHY' | 'UNHEALTHY' | 'UNAVAILABLE';
export type OperationalStateKind = 'HEALTHY' | 'DEGRADED' | 'UNAVAILABLE';
export type ReliabilityGateKind = 'OBSERVED_OK' | 'ATTENTION_REQUIRED' | 'DEGRADED' | 'UNAVAILABLE';

export const PRODUCTION_WORKER_ROLES: ReadonlyArray<'ai' | 'study' | 'mission' | 'voice'> = [
  'ai',
  'study',
  'mission',
  'voice',
];

export interface RealHealthCheckItem {
  name: string;
  status: RealCheckStatus;
  details: string;
}

export interface RuntimeDiagnosticsInput {
  isConnected: boolean;
  connectionStatus: SyncConnectionStatus;
  workerHealth: WorkerHealthSnapshot[] | null;
  runtimePing: TauriPingResult | null;
  pingLatencyMs?: number | null;
  eventLogs?: SqliteEventLogEntry[] | null;
  sentinelStatus?: SentinelStatusData | null;
  diagnosticsUpdatedAt: number | null;
  diagnosticsError?: string | null;
  actionOperations: ActionOperationRecord[];
  orchestrationRuns: OrchestrationRunData[];
  computerContext: ComputerEnvironmentContextData | null;
  syncMetrics: SyncMetrics;
  pendingPermissionsCount: number;
}

export interface RuntimeDiagnosticsSummary {
  operationalState: OperationalStateKind;
  reliabilityGate: ReliabilityGateKind;
  workers: WorkerHealthSnapshot[];
  runningWorkersCount: number;
  healthyWorkersCount: number;
  totalWorkerRestarts: number;
  totalWorkerRssMb: number | null;
  succeededActionsCount: number;
  failedActionsCount: number;
  activeActionsCount: number;
  actionSuccessRatePct: number | null;
  actionSuccessRateLabel: string;
  pingLatencyMs: number | null;
  pingLatencyLabel: string;
  recentEventLogs: SqliteEventLogEntry[];
  eventLogsAvailable: boolean;
  sentinelPostureLabel: string;
  failedRunsCount: number;
  rejectedSyncEventsCount: number;
  checks: RealHealthCheckItem[];
  lastCheckLabel: string;
  captureSurfaceStatus: 'AVAILABLE' | 'UNAVAILABLE';
}

function isWorkerHealthy(worker: WorkerHealthSnapshot): boolean {
  const h = (worker.health || '').trim().toLowerCase();
  return Boolean(worker.running) && (h === 'healthy' || h === 'ok');
}

export function formatDiagnosticsTimestamp(tsMs: number | null): string {
  if (tsMs === null || !Number.isFinite(tsMs) || tsMs <= 0) {
    return 'UNAVAILABLE';
  }
  try {
    return new Date(tsMs).toISOString();
  } catch {
    return 'UNAVAILABLE';
  }
}

export function deriveRuntimeDiagnosticsSummary(
  input: RuntimeDiagnosticsInput
): RuntimeDiagnosticsSummary {
  const workers = Array.isArray(input.workerHealth) ? input.workerHealth : [];
  const workersByRole = new Map<string, WorkerHealthSnapshot>();
  for (const w of workers) {
    workersByRole.set(w.role, w);
  }

  const runningWorkersCount = workers.filter((w) => w.running).length;
  const healthyWorkersCount = workers.filter(isWorkerHealthy).length;
  const totalWorkerRestarts = workers.reduce((acc, w) => acc + (Number(w.restart_count) || 0), 0);

  const succeededActionsCount = input.actionOperations.filter(
    (op) => op.state === 'SUCCEEDED'
  ).length;
  const failedActionsCount = input.actionOperations.filter(
    (op) => op.state === 'FAILED' || op.state === 'REJECTED' || op.state === 'UNAVAILABLE'
  ).length;
  const activeActionsCount = input.actionOperations.filter(
    (op) => op.state === 'ACCEPTED' || op.state === 'RUNNING' || op.state === 'WAITING_APPROVAL'
  ).length;
  const settledActionsCount = succeededActionsCount + failedActionsCount;
  const actionSuccessRatePct =
    settledActionsCount > 0
      ? Math.round((succeededActionsCount / settledActionsCount) * 1000) / 10
      : null;
  const actionSuccessRateLabel =
    actionSuccessRatePct !== null ? `${actionSuccessRatePct.toFixed(1)}%` : 'UNAVAILABLE';

  const failedRunsCount = input.orchestrationRuns.filter((r) => r.status === 'FAILED').length;
  const rejectedSyncEventsCount =
    (input.syncMetrics.malformedRejected || 0) + (input.syncMetrics.staleEventsRejected || 0);

  const hasWorkerSnapshot = input.workerHealth !== null && workers.length > 0;
  const totalWorkerRssMb =
    input.isConnected && hasWorkerSnapshot
      ? Math.round(
          workers.reduce(
            (acc, w) =>
              acc + (Number.isFinite(w.rss_memory_mb) ? Math.max(0, Number(w.rss_memory_mb)) : 0),
            0
          ) * 10
        ) / 10
      : null;

  const rawPingLatency = input.pingLatencyMs ?? input.runtimePing?.latency_ms ?? null;
  const pingLatencyMs =
    input.isConnected &&
    input.runtimePing !== null &&
    typeof rawPingLatency === 'number' &&
    Number.isFinite(rawPingLatency) &&
    rawPingLatency >= 0
      ? Math.round(rawPingLatency * 10) / 10
      : null;
  const pingLatencyLabel = pingLatencyMs !== null ? `${pingLatencyMs.toFixed(1)} ms` : 'UNAVAILABLE';

  const eventLogsAvailable = input.isConnected && Array.isArray(input.eventLogs);
  const recentEventLogs = eventLogsAvailable ? input.eventLogs!.slice(0, 25) : [];

  const sentinelPostureLabel =
    input.isConnected && input.sentinelStatus
      ? `${input.sentinelStatus.status} (${input.sentinelStatus.posture})`
      : 'UNAVAILABLE';

  const missingProductionRoles = PRODUCTION_WORKER_ROLES.filter((role) => !workersByRole.has(role));
  const allWorkersHealthy =
    hasWorkerSnapshot &&
    missingProductionRoles.length === 0 &&
    workers.every((w) => isWorkerHealthy(w));

  let operationalState: OperationalStateKind;
  if (!input.isConnected || !hasWorkerSnapshot) {
    operationalState = 'UNAVAILABLE';
  } else if (!allWorkersHealthy || failedActionsCount > 0 || failedRunsCount > 0) {
    operationalState = 'DEGRADED';
  } else {
    operationalState = 'HEALTHY';
  }

  let reliabilityGate: ReliabilityGateKind;
  if (!input.isConnected || !hasWorkerSnapshot) {
    reliabilityGate = 'UNAVAILABLE';
  } else if (!allWorkersHealthy || failedActionsCount > 0 || failedRunsCount > 0 || rejectedSyncEventsCount > 0) {
    reliabilityGate = 'DEGRADED';
  } else if (input.pendingPermissionsCount > 0) {
    reliabilityGate = 'ATTENTION_REQUIRED';
  } else {
    reliabilityGate = 'OBSERVED_OK';
  }

  const checks: RealHealthCheckItem[] = [
    {
      name: 'tauri_ipc_ping',
      status:
        !input.isConnected || !input.runtimePing
          ? 'UNAVAILABLE'
          : input.runtimePing.ok
          ? 'HEALTHY'
          : 'UNHEALTHY',
      details: input.runtimePing
        ? `runtime=${input.runtimePing.runtime} ok=${String(input.runtimePing.ok)}${
            pingLatencyMs !== null ? ` latency=${pingLatencyMs.toFixed(1)}ms` : ''
          }`
        : input.diagnosticsError || 'Ping Tauri IPC indisponível neste ambiente.',
    },
    ...PRODUCTION_WORKER_ROLES.map((role): RealHealthCheckItem => {
      const snap = workersByRole.get(role);
      if (!input.isConnected || !snap) {
        return {
          name: `worker_${role}`,
          status: 'UNAVAILABLE',
          details: `Sem snapshot ativo para o worker '${role}'.`,
        };
      }
      const healthy = isWorkerHealthy(snap);
      return {
        name: `worker_${role}`,
        status: healthy ? 'HEALTHY' : 'UNHEALTHY',
        details: `running=${String(snap.running)} health=${snap.health} pid=${snap.pid ?? 'none'} rss_mb=${snap.rss_memory_mb.toFixed(1)} restarts=${snap.restart_count}`,
      };
    }),
    {
      name: 'action_bus_sync',
      status:
        !input.isConnected
          ? 'UNAVAILABLE'
          : failedActionsCount > 0 || rejectedSyncEventsCount > 0
          ? 'UNHEALTHY'
          : 'HEALTHY',
      details: input.isConnected
        ? `ops=${input.actionOperations.length} ok=${succeededActionsCount} active=${activeActionsCount} failed=${failedActionsCount} rate=${actionSuccessRateLabel} malformed=${input.syncMetrics.malformedRejected}`
        : 'Transporte desconectado.',
    },
    {
      name: 'sqlite_event_ledger',
      status: eventLogsAvailable ? 'HEALTHY' : 'UNAVAILABLE',
      details: eventLogsAvailable
        ? `${recentEventLogs.length} evento(s) lido(s) de sqlite_list_event_logs`
        : 'Sem leitura real de sqlite_list_event_logs.',
    },
    {
      name: 'computer_agent_surface',
      status:
        !input.computerContext
          ? 'UNAVAILABLE'
          : input.computerContext.observed_state.capture_available
          ? 'HEALTHY'
          : 'UNHEALTHY',
      details: input.computerContext
        ? `surface=${input.computerContext.observed_state.surface} capture=${String(input.computerContext.observed_state.capture_available)} reason=${input.computerContext.observed_state.unavailable_reason || 'ok'}`
        : 'Nenhuma perceção ComputerAgent capturada nesta sessão.',
    },
  ];

  const captureSurfaceStatus =
    input.computerContext && input.computerContext.observed_state.capture_available
      ? 'AVAILABLE'
      : 'UNAVAILABLE';

  return {
    operationalState,
    reliabilityGate,
    workers,
    runningWorkersCount,
    healthyWorkersCount,
    totalWorkerRestarts,
    totalWorkerRssMb,
    succeededActionsCount,
    failedActionsCount,
    activeActionsCount,
    actionSuccessRatePct,
    actionSuccessRateLabel,
    pingLatencyMs,
    pingLatencyLabel,
    recentEventLogs,
    eventLogsAvailable,
    sentinelPostureLabel,
    failedRunsCount,
    rejectedSyncEventsCount,
    checks,
    lastCheckLabel: formatDiagnosticsTimestamp(input.diagnosticsUpdatedAt),
    captureSurfaceStatus,
  };
}
