import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';
import { fileURLToPath } from 'node:url';

import { deriveRuntimeDiagnosticsSummary } from '../../features/missions/components/runtimeDiagnosticsHelper.ts';
import { OperationSyncStoreManager } from '../../features/sync/operationSyncStore.ts';
import { normalizeServerMessage } from '../../protocol/websocket.ts';
import { TauriTransportAdapter } from '../TauriTransportAdapter.ts';
import type { WorkerHealthSnapshot } from '../TransportTypes.ts';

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

    assert.match(prodOps, /NOT_IMPLEMENTED/);
    assert.match(prodOps, /UNAVAILABLE/);
    assert.match(prodOps, /refreshRuntimeDiagnostics/);
    assert.match(reliability, /NOT_IMPLEMENTED/);
    assert.match(reliability, /UNAVAILABLE/);
    assert.match(reliability, /refreshRuntimeDiagnostics/);
    assert.match(diagView, /deriveRuntimeDiagnosticsSummary/);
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
    assert.ok(offline.checks.every((c) => c.status === 'UNAVAILABLE'));

    // 2. All 4 production roles running & healthy -> HEALTHY
    const fourWorkers: WorkerHealthSnapshot[] = [
      { role: 'ai', running: true, pid: 101, capabilities: ['chat'], rss_memory_mb: 120, active_tasks: 0, health: 'Healthy', restart_count: 0 },
      { role: 'study', running: true, pid: 102, capabilities: ['study'], rss_memory_mb: 90, active_tasks: 0, health: 'Healthy', restart_count: 0 },
      { role: 'mission', running: true, pid: 103, capabilities: ['mission'], rss_memory_mb: 80, active_tasks: 0, health: 'Healthy', restart_count: 0 },
      { role: 'voice', running: true, pid: 104, capabilities: ['gemini_live'], rss_memory_mb: 70, active_tasks: 0, health: 'Healthy', restart_count: 0 },
    ];
    const healthy = deriveRuntimeDiagnosticsSummary({
      isConnected: true,
      connectionStatus: 'CONNECTED',
      workerHealth: fourWorkers,
      runtimePing: { ok: true, runtime: 'tauri-rust', timestamp_ms: 1796000000000 },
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

    // 3. One stopped worker OR failed ActionBus operation -> DEGRADED (fail-closed honesty)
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

  it('invokes real get_worker_health over TauriTransportAdapter without fabricating healthy workers on error', async () => {
    let failHealthIpc = false;
    const sampleHealth: WorkerHealthSnapshot[] = [
      { role: 'ai', running: true, pid: 4001, capabilities: ['obsidian_rag'], rss_memory_mb: 145.5, active_tasks: 1, health: 'Healthy', restart_count: 0 },
      { role: 'study', running: true, pid: 4002, capabilities: ['study'], rss_memory_mb: 112.0, active_tasks: 0, health: 'Healthy', restart_count: 0 },
      { role: 'mission', running: true, pid: 4003, capabilities: ['orchestration'], rss_memory_mb: 98.2, active_tasks: 0, health: 'Healthy', restart_count: 0 },
      { role: 'voice', running: true, pid: 4004, capabilities: ['gemini_live'], rss_memory_mb: 64.0, active_tasks: 0, health: 'Healthy', restart_count: 0 },
    ];

    const transport = new TauriTransportAdapter({
      normalizeMessage: normalizeServerMessage,
      tauriApis: {
        isTauri: () => true,
        invoke: async <T = unknown>(command: string): Promise<T> => {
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
          return null as T;
        },
        listen: async () => () => {},
      },
    });

    const got = await transport.system.getWorkerHealth?.();
    assert.equal(got?.length, 4);
    assert.equal(got?.[0].pid, 4001);

    failHealthIpc = true;
    const failed = await transport.system.getWorkerHealth?.();
    assert.equal(failed, null);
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
