import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';
import { fileURLToPath } from 'node:url';

import { deriveRuntimeDiagnosticsSummary } from '../../features/missions/components/runtimeDiagnosticsHelper.ts';
import { OperationSyncStoreManager } from '../../features/sync/operationSyncStore.ts';
import { normalizeServerMessage } from '../../protocol/websocket.ts';
import { TauriTransportAdapter } from '../TauriTransportAdapter.ts';
import type { SqliteEventLogEntry, WorkerHealthSnapshot } from '../TransportTypes.ts';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SRC_ROOT = path.resolve(__dirname, '../..');

describe('Diagnostics UI Honesty & Real Tauri Worker Telemetry', () => {
  it('blocks simulated metrics, legacy 127.0.0.1:8000 / PID 14820 strings, and fake setTimeout approvals across Mission Diagnostics panels', () => {
    const prodOps = fs.readFileSync(
      path.join(SRC_ROOT, 'features/missions/components/ProductionOperationsPanel.tsx'),
      'utf8'
    );
    const reliability = fs.readFileSync(
      path.join(SRC_ROOT, 'features/missions/components/ReliabilityIntelligencePanel.tsx'),
      'utf8'
    );
    const diagView = fs.readFileSync(
      path.join(SRC_ROOT, 'features/missions/components/MissionDiagnosticsView.tsx'),
      'utf8'
    );
    const combined = `${prodOps}\n${reliability}\n${diagView}`;

    const forbiddenPatterns: RegExp[] = [
      /127\.0\.0\.1:8000/,
      /port_8000_listening/,
      /port\s*5173/,
      /PID:\s*14820|PID\s+14820/,
      /118\.4\s*ms/,
      /0\.12%/,
      /INC-HTTP-5XX-01/,
      /HYPO-8421/,
      /CERT-RB-998241/,
      /REAL_RUNTIME_OBSERVATION/,
      /REAL_RUNTIME\b/,
      /auth-service-local/,
      /Saudável \(Healthy\)/,
      /99\.9%/,
      /Há 2s/,
      /Baixo \(Low Risk\)/,
      /Aprovadas \(Passed\)/,
      /setTimeout\s*\(/,
    ];

    for (const pat of forbiddenPatterns) {
      assert.equal(
        pat.test(combined),
        false,
        `Simulated/legacy pattern matched in Mission Diagnostics panels: ${pat.source}`
      );
    }

    assert.doesNotMatch(prodOps, /NOT_IMPLEMENTED/);
    assert.doesNotMatch(reliability, /NOT_IMPLEMENTED/);
    assert.doesNotMatch(diagView, /NOT_IMPLEMENTED/);
    assert.match(prodOps, /totalWorkerRssMb/);
    assert.match(prodOps, /actionSuccessRateLabel/);
    assert.match(prodOps, /pingLatencyLabel/);
    assert.match(prodOps, /recentEventLogs/);
    assert.match(prodOps, /UNAVAILABLE/);
    assert.match(prodOps, /refreshRuntimeDiagnostics/);
    assert.match(reliability, /totalWorkerRssMb/);
    assert.match(reliability, /actionSuccessRateLabel/);
    assert.match(reliability, /pingLatencyLabel/);
    assert.match(reliability, /UNAVAILABLE/);
    assert.match(reliability, /refreshRuntimeDiagnostics/);
    assert.match(diagView, /deriveRuntimeDiagnosticsSummary/);
    assert.match(diagView, /actionSuccessRateLabel/);
  });

  it('derives UNAVAILABLE, DEGRADED, and HEALTHY strictly from real worker and ActionBus telemetry', () => {
    const syncStore = new OperationSyncStoreManager();
    const emptySnap = syncStore.getSnapshot();

    // 1. Disconnected / missing worker health snapshot -> UNAVAILABLE (never HEALTHY or APPROVED!)
    const offline = deriveRuntimeDiagnosticsSummary({
      isConnected: false,
      connectionStatus: 'OFFLINE',
      workerHealth: null,
      runtimePing: null,
      pingLatencyMs: null,
      eventLogs: null,
      sentinelStatus: null,
      diagnosticsUpdatedAt: null,
      actionOperations: emptySnap.operations,
      orchestrationRuns: emptySnap.orchestrationRuns,
      computerContext: emptySnap.computerContext,
      syncMetrics: emptySnap.metrics,
      pendingPermissionsCount: 0,
    });
    assert.equal(offline.operationalState, 'UNAVAILABLE');
    assert.equal(offline.reliabilityGate, 'UNAVAILABLE');
    assert.equal(offline.lastCheckLabel, 'UNAVAILABLE');
    assert.equal(offline.totalWorkerRssMb, null);
    assert.equal(offline.succeededActionsCount, 0);
    assert.equal(offline.actionSuccessRatePct, null);
    assert.equal(offline.actionSuccessRateLabel, 'UNAVAILABLE');
    assert.equal(offline.pingLatencyMs, null);
    assert.equal(offline.pingLatencyLabel, 'UNAVAILABLE');
    assert.equal(offline.eventLogsAvailable, false);
    assert.deepEqual(offline.recentEventLogs, []);
    assert.equal(offline.sentinelPostureLabel, 'UNAVAILABLE');
    assert.ok(offline.checks.every((c) => c.status === 'UNAVAILABLE'));

    // 2. All 4 production roles running & healthy -> HEALTHY (0 actions still keeps rate UNAVAILABLE, never 99.9%)
    const fourWorkers: WorkerHealthSnapshot[] = [
      { role: 'ai', running: true, pid: 101, capabilities: ['chat'], rss_memory_mb: 120, active_tasks: 0, health: 'Healthy', restart_count: 0 },
      { role: 'study', running: true, pid: 102, capabilities: ['study'], rss_memory_mb: 90, active_tasks: 0, health: 'Healthy', restart_count: 0 },
      { role: 'mission', running: true, pid: 103, capabilities: ['mission'], rss_memory_mb: 80, active_tasks: 0, health: 'Healthy', restart_count: 0 },
      { role: 'voice', running: true, pid: 104, capabilities: ['gemini_live'], rss_memory_mb: 70, active_tasks: 0, health: 'Healthy', restart_count: 0 },
    ];
    const sampleLogs: SqliteEventLogEntry[] = [
      { id: 42, event_type: 'action.succeeded', details: 'computer.perceive', timestamp: '2026-12-14T20:10:00Z' },
    ];
    const healthy = deriveRuntimeDiagnosticsSummary({
      isConnected: true,
      connectionStatus: 'CONNECTED',
      workerHealth: fourWorkers,
      runtimePing: { ok: true, runtime: 'tauri-rust', timestamp_ms: 1796000000000, latency_ms: 3.4 },
      eventLogs: sampleLogs,
      diagnosticsUpdatedAt: 1796000000000,
      actionOperations: emptySnap.operations,
      orchestrationRuns: emptySnap.orchestrationRuns,
      computerContext: emptySnap.computerContext,
      syncMetrics: emptySnap.metrics,
      pendingPermissionsCount: 0,
    });
    assert.equal(healthy.operationalState, 'HEALTHY');
    assert.equal(healthy.reliabilityGate, 'OBSERVED_OK');
    assert.equal(healthy.runningWorkersCount, 4);
    assert.equal(healthy.totalWorkerRssMb, 360);
    assert.equal(healthy.succeededActionsCount, 0);
    assert.equal(healthy.actionSuccessRatePct, null);
    assert.equal(healthy.actionSuccessRateLabel, 'UNAVAILABLE');
    assert.equal(healthy.pingLatencyMs, 3.4);
    assert.equal(healthy.pingLatencyLabel, '3.4 ms');
    assert.equal(healthy.eventLogsAvailable, true);
    assert.equal(healthy.recentEventLogs.length, 1);

    // 3. Real action outcomes derive exact actionSuccessRatePct from observed operations
    const withRealOps = deriveRuntimeDiagnosticsSummary({
      isConnected: true,
      connectionStatus: 'CONNECTED',
      workerHealth: fourWorkers,
      runtimePing: { ok: true, runtime: 'tauri-rust', timestamp_ms: 1796000000000, latency_ms: 2.1 },
      eventLogs: sampleLogs,
      diagnosticsUpdatedAt: 1796000000000,
      actionOperations: [
        { key: 'op-1', operation_id: 'op-1', request_id: 'r-1', action: 'computer.perceive', state: 'SUCCEEDED', timestamp: '2026-12-14T20:10:00Z', timestampMs: 1, connectionInterrupted: false },
        { key: 'op-2', operation_id: 'op-2', request_id: 'r-2', action: 'computer.perceive', state: 'SUCCEEDED', timestamp: '2026-12-14T20:10:01Z', timestampMs: 2, connectionInterrupted: false },
        { key: 'op-3', operation_id: 'op-3', request_id: 'r-3', action: 'computer.click', state: 'SUCCEEDED', timestamp: '2026-12-14T20:10:02Z', timestampMs: 3, connectionInterrupted: false },
        { key: 'op-4', operation_id: 'op-4', request_id: 'r-4', action: 'computer.click', state: 'FAILED', timestamp: '2026-12-14T20:10:03Z', timestampMs: 4, connectionInterrupted: false },
      ],
      orchestrationRuns: emptySnap.orchestrationRuns,
      computerContext: emptySnap.computerContext,
      syncMetrics: emptySnap.metrics,
      pendingPermissionsCount: 0,
    });
    assert.equal(withRealOps.succeededActionsCount, 3);
    assert.equal(withRealOps.failedActionsCount, 1);
    assert.equal(withRealOps.actionSuccessRatePct, 75);
    assert.equal(withRealOps.actionSuccessRateLabel, '75.0%');
    assert.equal(withRealOps.operationalState, 'DEGRADED');

    // 4. One stopped worker OR failed ActionBus operation -> DEGRADED (fail-closed honesty)
    const degradedWorkers = fourWorkers.map((w) =>
      w.role === 'voice' ? { ...w, running: false, pid: null, health: 'Stopped', restart_count: 2 } : w
    );
    const degraded = deriveRuntimeDiagnosticsSummary({
      isConnected: true,
      connectionStatus: 'CONNECTED',
      workerHealth: degradedWorkers,
      runtimePing: { ok: true, runtime: 'tauri-rust', timestamp_ms: 1796000000000 },
      diagnosticsUpdatedAt: 1796000000000,
      actionOperations: emptySnap.operations,
      orchestrationRuns: emptySnap.orchestrationRuns,
      computerContext: emptySnap.computerContext,
      syncMetrics: emptySnap.metrics,
      pendingPermissionsCount: 1,
    });
    assert.equal(degraded.operationalState, 'DEGRADED');
    assert.equal(degraded.reliabilityGate, 'DEGRADED');
    assert.equal(degraded.totalWorkerRestarts, 2);
    const voiceCheck = degraded.checks.find((c) => c.name === 'worker_voice');
    assert.equal(voiceCheck?.status, 'UNHEALTHY');
  });

  it('invokes real get_worker_health, system_ping latency, and sqlite_list_event_logs over TauriTransportAdapter without fabricating data on error', async () => {
    let failHealthIpc = false;
    let failLogsIpc = false;
    let capturedLimit: unknown = null;
    const sampleHealth: WorkerHealthSnapshot[] = [
      { role: 'ai', running: true, pid: 4001, capabilities: ['obsidian_rag'], rss_memory_mb: 145.5, active_tasks: 1, health: 'Healthy', restart_count: 0 },
      { role: 'study', running: true, pid: 4002, capabilities: ['study'], rss_memory_mb: 112.0, active_tasks: 0, health: 'Healthy', restart_count: 0 },
      { role: 'mission', running: true, pid: 4003, capabilities: ['orchestration'], rss_memory_mb: 98.2, active_tasks: 0, health: 'Healthy', restart_count: 0 },
      { role: 'voice', running: true, pid: 4004, capabilities: ['gemini_live'], rss_memory_mb: 64.0, active_tasks: 0, health: 'Healthy', restart_count: 0 },
    ];
    const sampleLogs: SqliteEventLogEntry[] = [
      { id: 10, event_type: 'worker.ready', details: 'ai worker booted', timestamp: '2026-12-14T20:00:00Z' },
      { id: 9, event_type: 'action.executed', details: 'study.list', timestamp: '2026-12-14T19:59:58Z' },
    ];

    const transport = new TauriTransportAdapter({
      normalizeMessage: normalizeServerMessage,
      tauriApis: {
        isTauri: () => true,
        invoke: async <T = unknown>(command: string, args?: Record<string, unknown>): Promise<T> => {
          if (command === 'system_ping') {
            return { ok: true, runtime: 'tauri-rust', timestamp_ms: Date.now() } as T;
          }
          if (command === 'get_loopback_config') {
            return { base_url: 'http://127.0.0.1:49999', token: 'tok-diag' } as T;
          }
          if (command === 'get_worker_health') {
            if (failHealthIpc) {
              throw new Error('IPC error');
            }
            return sampleHealth as T;
          }
          if (command === 'sqlite_list_event_logs') {
            capturedLimit = args?.limit;
            if (failLogsIpc) {
              throw new Error('SQLite IPC error');
            }
            return sampleLogs as T;
          }
          return null as T;
        },
        listen: async () => () => {},
      },
    });

    const ping = await transport.system.pingNative?.();
    assert.equal(ping?.ok, true);
    assert.equal(typeof ping?.latency_ms, 'number');
    assert.ok((ping?.latency_ms ?? -1) >= 0);

    const got = await transport.system.getWorkerHealth?.();
    assert.equal(got?.length, 4);
    assert.equal(got?.[0].pid, 4001);

    const logs = await transport.system.listEventLogs?.(15);
    assert.equal(capturedLimit, 15);
    assert.equal(logs?.length, 2);
    assert.equal(logs?.[0].event_type, 'worker.ready');

    failHealthIpc = true;
    failLogsIpc = true;
    const failed = await transport.system.getWorkerHealth?.();
    assert.equal(failed, null);
    const failedLogs = await transport.system.listEventLogs?.(15);
    assert.equal(failedLogs, null);
    transport.dispose();
  });

  it('blocks simulated metrics and fake approvals in ComputerAgentView and SentinelDashboard', () => {
    const computerSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/computer/ComputerAgentView.tsx'),
      'utf8'
    );
    const sentinelSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/sentinel/SentinelDashboard.tsx'),
      'utf8'
    );
    const combined = `${computerSrc}\n${sentinelSrc}`;

    const forbiddenPatterns: RegExp[] = [
      /127\.0\.0\.1:8000/,
      /PID:\s*14820|PID\s+14820/,
      /Portal Faturas/,
      /3\/3 testes OK/,
      /FASE S2: CONTINUOUS WATCHDOG/,
    ];
    for (const pat of forbiddenPatterns) {
      assert.equal(
        pat.test(combined),
        false,
        `Forbidden simulated/legacy text matched in ComputerAgentView or SentinelDashboard: ${pat.source}`
      );
    }

    assert.match(computerSrc, /refreshComputerContext/);
    assert.match(computerSrc, /cancelActionOperation/);
    assert.match(computerSrc, /usePermissionStore/);
    assert.match(sentinelSrc, /runtimeWorkerHealth/);
    assert.match(sentinelSrc, /usePermissionStore/);
  });
});
