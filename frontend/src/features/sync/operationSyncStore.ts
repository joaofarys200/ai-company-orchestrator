import { useSyncExternalStore } from 'react';
import type {
  ActionBusState,
  ActionStatusData,
  ComputerEnvironmentContextData,
  OrchestrationRunData,
} from '../../protocol/websocket';

export type SyncConnectionStatus = 'CONNECTED' | 'RECONNECTING' | 'OFFLINE';

export interface ActionOperationRecord {
  key: string;
  operation_id: string | null;
  request_id: string;
  action: string;
  state: ActionBusState;
  target_role?: string | null;
  caller_role?: string | null;
  timestamp: string;
  timestampMs: number;
  hop_count?: number;
  error?: {
    code: string;
    message: string;
    details?: unknown;
  } | null;
  result?: Record<string, unknown> | null;
  connectionInterrupted: boolean;
}

export interface SyncMetrics {
  appliedCount: number;
  duplicatesIgnored: number;
  staleEventsRejected: number;
  malformedRejected: number;
  reconciliations: number;
}

export interface OperationSyncState {
  connectionStatus: SyncConnectionStatus;
  operations: ActionOperationRecord[];
  operationsByKey: Record<string, ActionOperationRecord>;
  orchestrationRuns: OrchestrationRunData[];
  orchestrationRunsById: Record<string, OrchestrationRunData>;
  computerContext: ComputerEnvironmentContextData | null;
  lastReconciledAt: number | null;
  lastError: string | null;
  metrics: SyncMetrics;
}

const VALID_ACTION_STATES = new Set<ActionBusState>([
  'ACCEPTED',
  'RUNNING',
  'WAITING_APPROVAL',
  'SUCCEEDED',
  'FAILED',
  'REJECTED',
  'UNAVAILABLE',
  'NOT_IMPLEMENTED',
  'CANCELLED',
]);

const TERMINAL_ACTION_STATES = new Set<ActionBusState>([
  'SUCCEEDED',
  'FAILED',
  'REJECTED',
  'UNAVAILABLE',
  'NOT_IMPLEMENTED',
  'CANCELLED',
]);

const STATE_RANK: Record<ActionBusState, number> = {
  ACCEPTED: 1,
  RUNNING: 2,
  WAITING_APPROVAL: 2,
  CANCELLED: 3,
  FAILED: 3,
  REJECTED: 3,
  UNAVAILABLE: 3,
  NOT_IMPLEMENTED: 3,
  SUCCEEDED: 3,
};

const MAX_TRACKED_OPERATIONS = 150;

export function isTerminalActionState(state: ActionBusState): boolean {
  return TERMINAL_ACTION_STATES.has(state);
}

function parseTimestampMs(rawTs: unknown): number {
  if (typeof rawTs === 'number' && Number.isFinite(rawTs)) {
    return rawTs > 1e12 ? rawTs : rawTs * 1000;
  }
  if (typeof rawTs === 'string' && rawTs.trim()) {
    const parsed = Date.parse(rawTs);
    if (Number.isFinite(parsed)) {
      return parsed;
    }
  }
  return 0;
}

function toRecordFromActionStatus(payload: ActionStatusData): ActionOperationRecord | null {
  if (!payload || typeof payload !== 'object') {
    return null;
  }
  const requestId = typeof payload.request_id === 'string' ? payload.request_id.trim() : '';
  const operationId =
    typeof payload.operation_id === 'string' && payload.operation_id.trim()
      ? payload.operation_id.trim()
      : null;
  const action = typeof payload.action === 'string' ? payload.action.trim() : '';
  const state = payload.state;

  if ((!requestId && !operationId) || !action || !VALID_ACTION_STATES.has(state)) {
    return null;
  }

  const key = operationId || requestId;
  return {
    key,
    operation_id: operationId,
    request_id: requestId || key,
    action,
    state,
    target_role: payload.target_role ?? null,
    caller_role: payload.caller_role ?? null,
    timestamp: typeof payload.timestamp === 'string' ? payload.timestamp : '',
    timestampMs: parseTimestampMs(payload.timestamp),
    hop_count: typeof payload.hop_count === 'number' ? payload.hop_count : undefined,
    error: payload.error ?? null,
    result: payload.result ?? null,
    connectionInterrupted: false,
  };
}

export class OperationSyncStoreManager {
  private state: OperationSyncState = {
    connectionStatus: 'OFFLINE',
    operations: [],
    operationsByKey: {},
    orchestrationRuns: [],
    orchestrationRunsById: {},
    computerContext: null,
    lastReconciledAt: null,
    lastError: null,
    metrics: {
      appliedCount: 0,
      duplicatesIgnored: 0,
      staleEventsRejected: 0,
      malformedRejected: 0,
      reconciliations: 0,
    },
  };

  private listeners = new Set<() => void>();

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): OperationSyncState => this.state;

  private notify(): void {
    for (const listener of Array.from(this.listeners)) {
      listener();
    }
  }

  private sortAndPrune(map: Record<string, ActionOperationRecord>): {
    operations: ActionOperationRecord[];
    operationsByKey: Record<string, ActionOperationRecord>;
  } {
    const entries = Object.values(map).sort((a, b) => {
      const aActive = isTerminalActionState(a.state) ? 1 : 0;
      const bActive = isTerminalActionState(b.state) ? 1 : 0;
      if (aActive !== bActive) return aActive - bActive;
      return b.timestampMs - a.timestampMs;
    });

    const kept = entries.slice(0, MAX_TRACKED_OPERATIONS);
    const nextMap: Record<string, ActionOperationRecord> = {};
    for (const op of kept) {
      nextMap[op.key] = op;
    }
    return { operations: kept, operationsByKey: nextMap };
  }

  recordMalformedEvent(reason?: string): void {
    this.state = {
      ...this.state,
      lastError: reason || this.state.lastError,
      metrics: {
        ...this.state.metrics,
        malformedRejected: this.state.metrics.malformedRejected + 1,
      },
    };
    this.notify();
  }

  setConnectionStatus(status: SyncConnectionStatus): void {
    if (this.state.connectionStatus === status) {
      return;
    }

    let nextByKey = this.state.operationsByKey;
    let updatedOperations = false;
    if (status !== 'CONNECTED') {
      const mutated: Record<string, ActionOperationRecord> = {};
      for (const [key, op] of Object.entries(this.state.operationsByKey)) {
        if (!isTerminalActionState(op.state) && !op.connectionInterrupted) {
          mutated[key] = { ...op, connectionInterrupted: true };
          updatedOperations = true;
        } else {
          mutated[key] = op;
        }
      }
      if (updatedOperations) {
        nextByKey = mutated;
      }
    }

    const sorted = updatedOperations
      ? this.sortAndPrune(nextByKey)
      : { operations: this.state.operations, operationsByKey: this.state.operationsByKey };

    this.state = {
      ...this.state,
      connectionStatus: status,
      operations: sorted.operations,
      operationsByKey: sorted.operationsByKey,
    };
    this.notify();
  }

  ingestActionStatus(
    payload: ActionStatusData
  ): 'applied' | 'duplicate' | 'stale' | 'malformed' {
    const incoming = toRecordFromActionStatus(payload);
    if (!incoming) {
      this.recordMalformedEvent('Evento action_status inválido ou incompleto rejeitado.');
      return 'malformed';
    }

    const existing = this.state.operationsByKey[incoming.key];
    if (existing) {
      const sameState = existing.state === incoming.state;
      const sameTimestamp = existing.timestamp === incoming.timestamp;
      const sameErrorCode = (existing.error?.code ?? null) === (incoming.error?.code ?? null);
      const sameErrorMsg = (existing.error?.message ?? null) === (incoming.error?.message ?? null);
      if (sameState && sameTimestamp && sameErrorCode && sameErrorMsg) {
        this.state = {
          ...this.state,
          metrics: {
            ...this.state.metrics,
            duplicatesIgnored: this.state.metrics.duplicatesIgnored + 1,
          },
        };
        this.notify();
        return 'duplicate';
      }

      if (isTerminalActionState(existing.state) && !isTerminalActionState(incoming.state)) {
        this.state = {
          ...this.state,
          metrics: {
            ...this.state.metrics,
            staleEventsRejected: this.state.metrics.staleEventsRejected + 1,
          },
        };
        this.notify();
        return 'stale';
      }

      if (
        incoming.timestampMs > 0 &&
        existing.timestampMs > 0 &&
        incoming.timestampMs < existing.timestampMs
      ) {
        this.state = {
          ...this.state,
          metrics: {
            ...this.state.metrics,
            staleEventsRejected: this.state.metrics.staleEventsRejected + 1,
          },
        };
        this.notify();
        return 'stale';
      }

      if (
        incoming.timestampMs === existing.timestampMs &&
        STATE_RANK[incoming.state] < STATE_RANK[existing.state]
      ) {
        this.state = {
          ...this.state,
          metrics: {
            ...this.state.metrics,
            staleEventsRejected: this.state.metrics.staleEventsRejected + 1,
          },
        };
        this.notify();
        return 'stale';
      }
    }

    const nextMap = {
      ...this.state.operationsByKey,
      [incoming.key]: incoming,
    };
    const sorted = this.sortAndPrune(nextMap);

    this.state = {
      ...this.state,
      operations: sorted.operations,
      operationsByKey: sorted.operationsByKey,
      lastError: incoming.error?.message ?? (incoming.state === 'SUCCEEDED' ? null : this.state.lastError),
      metrics: {
        ...this.state.metrics,
        appliedCount: this.state.metrics.appliedCount + 1,
      },
    };
    this.notify();
    return 'applied';
  }

  reconcileOperations(serverOperations: ActionStatusData[]): void {
    const nextMap: Record<string, ActionOperationRecord> = {};

    for (const item of serverOperations) {
      const normalized = toRecordFromActionStatus(item);
      if (!normalized) {
        continue;
      }
      nextMap[normalized.key] = normalized;
    }

    // Preserve completed local history that may have been evicted, while discarding
    // phantom local non-terminal operations absent from an authoritative server snapshot.
    for (const [key, existing] of Object.entries(this.state.operationsByKey)) {
      if (!nextMap[key] && isTerminalActionState(existing.state)) {
        nextMap[key] = existing;
      }
    }

    const sorted = this.sortAndPrune(nextMap);
    this.state = {
      ...this.state,
      operations: sorted.operations,
      operationsByKey: sorted.operationsByKey,
      lastReconciledAt: Date.now(),
      metrics: {
        ...this.state.metrics,
        reconciliations: this.state.metrics.reconciliations + 1,
      },
    };
    this.notify();
  }

  ingestOrchestrationStatus(run: OrchestrationRunData): 'applied' | 'malformed' {
    if (!run || typeof run !== 'object' || typeof run.run_id !== 'string' || !run.run_id.trim()) {
      this.recordMalformedEvent('Evento orchestration_status inválido ou sem run_id.');
      return 'malformed';
    }
    const nextById = {
      ...this.state.orchestrationRunsById,
      [run.run_id]: run,
    };
    const runs = Object.values(nextById).sort((a, b) =>
      String(b.updated_at || b.created_at || '').localeCompare(String(a.updated_at || a.created_at || ''))
    );
    const envCtx =
      run.environment_snapshot && typeof run.environment_snapshot === 'object'
        ? run.environment_snapshot
        : this.state.computerContext;
    this.state = {
      ...this.state,
      orchestrationRunsById: nextById,
      orchestrationRuns: runs.slice(0, 30),
      computerContext: envCtx,
      metrics: {
        ...this.state.metrics,
        appliedCount: this.state.metrics.appliedCount + 1,
      },
    };
    this.notify();
    return 'applied';
  }

  ingestComputerContext(ctx: ComputerEnvironmentContextData | null | undefined): 'applied' | 'malformed' {
    if (!ctx || typeof ctx !== 'object' || !ctx.observed_state || !ctx.inferred_state || !ctx.expected_state) {
      this.recordMalformedEvent('Evento computer_context_updated inválido.');
      return 'malformed';
    }
    this.state = {
      ...this.state,
      computerContext: ctx,
      metrics: {
        ...this.state.metrics,
        appliedCount: this.state.metrics.appliedCount + 1,
      },
    };
    this.notify();
    return 'applied';
  }

  resetForTest(): void {
    this.state = {
      connectionStatus: 'OFFLINE',
      operations: [],
      operationsByKey: {},
      orchestrationRuns: [],
      orchestrationRunsById: {},
      computerContext: null,
      lastReconciledAt: null,
      lastError: null,
      metrics: {
        appliedCount: 0,
        duplicatesIgnored: 0,
        staleEventsRejected: 0,
        malformedRejected: 0,
        reconciliations: 0,
      },
    };
    this.notify();
  }
}

export const operationSyncStore = new OperationSyncStoreManager();

export function useOperationSyncStore(): OperationSyncState {
  return useSyncExternalStore(
    operationSyncStore.subscribe,
    operationSyncStore.getSnapshot,
    operationSyncStore.getSnapshot
  );
}
