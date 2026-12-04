import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';
import { fileURLToPath } from 'node:url';

import { OperationSyncStoreManager } from '../../features/sync/operationSyncStore.ts';
import { normalizeServerMessage, type ClientMessage } from '../../protocol/websocket.ts';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SRC_ROOT = path.resolve(__dirname, '../..');

describe('Phase 6 — Multi-Module Orchestration & Computer Agent Sync', () => {
  it('normalizes valid orchestration_status & computer_context_updated and blocks spoofed UI event commands', () => {
    const validRunMsg = normalizeServerMessage({
      type: 'orchestration_status',
      run_id: 'run_phase6_001',
      operation_id: 'op-phase6-1',
      status: 'RUNNING',
      progress_percentage: 50,
      run: {
        run_id: 'run_phase6_001',
        status: 'RUNNING',
        progress_percentage: 50,
        plan: {
          plan_id: 'plan_1',
          goal: 'Analisar e validar fluxo Web via Computer Agent',
          proposer: 'alex',
        },
        steps: [
          {
            step_id: 's1',
            title: 'Analisar requisitos',
            owner_agent: 'alex',
            module: 'product',
            action: 'product.analyze',
            status: 'SUCCEEDED',
            depends_on: [],
            mutating: false,
            risk_level: 'READ_ONLY',
            attempt_count: 1,
          },
          {
            step_id: 's2',
            title: 'Interagir com browser',
            owner_agent: 'computer',
            module: 'computer',
            action: 'computer.interact',
            status: 'RUNNING',
            depends_on: ['s1'],
            mutating: true,
            risk_level: 'HIGH_RISK_MUTATION',
            attempt_count: 1,
            permission_request_id: 'perm-granted-1',
            authorizer: 'permission_gateway',
          },
        ],
      },
    });

    assert.ok(validRunMsg);
    assert.equal(validRunMsg.type, 'orchestration_status');
    if (validRunMsg.type === 'orchestration_status') {
      assert.equal(validRunMsg.run_id, 'run_phase6_001');
      assert.equal(validRunMsg.run.steps.length, 2);
      assert.equal(validRunMsg.run.steps[1].owner_agent, 'computer');
      assert.equal(validRunMsg.run.steps[1].authorizer, 'permission_gateway');
    }

    // Fail-closed: state event containing forbidden execution/override command fields must be dropped
    assert.equal(
      normalizeServerMessage({
        type: 'orchestration_status',
        run_id: 'run_evil',
        execute_tool: 'computer.interact',
        run: { run_id: 'run_evil', status: 'RUNNING', progress_percentage: 0, steps: [] },
      }),
      null
    );
    assert.equal(
      normalizeServerMessage({
        type: 'computer_context_updated',
        command: 'rm -rf /',
        context: {
          observed_state: {},
          inferred_state: {},
          expected_state: {},
        },
      }),
      null
    );
  });

  it('keeps observed, inferred, and expected Computer Agent context strictly separated and tracks unavailability', () => {
    const validCtx = normalizeServerMessage({
      type: 'computer_context_updated',
      context: {
        observed_state: {
          surface: 'desktop_win32',
          capture_method: 'win32_metadata_only',
          capture_available: false,
          input_available: false,
          active_window_title: '',
          browser_url: '',
          browser_title: '',
          stale: false,
          unavailable_reason: 'DESKTOP_SURFACE_UNAVAILABLE: screen grab failed',
        },
        inferred_state: {
          active_context_kind: 'unavailable',
          interactive_targets_count: 0,
          surface_ready_for_interaction: false,
          confidence: 0.05,
          uncertainty: 0.95,
          limitations: ['DESKTOP_SURFACE_UNAVAILABLE: screen grab failed'],
          summary: 'Perceção limitada (desktop_win32)',
        },
        expected_state: {
          verification_status: 'UNVERIFIABLE',
          divergences: ['Sem títulos de janela observáveis para verificar painel.'],
        },
      },
    });

    assert.ok(validCtx);
    assert.equal(validCtx.type, 'computer_context_updated');
    if (validCtx.type === 'computer_context_updated') {
      assert.equal(validCtx.context.observed_state.capture_available, false);
      assert.equal(validCtx.context.inferred_state.uncertainty, 0.95);
      assert.equal(validCtx.context.expected_state.verification_status, 'UNVERIFIABLE');
    }

    // Malformed computer_context_updated missing expected_state must fail cleanly
    assert.equal(
      normalizeServerMessage({
        type: 'computer_context_updated',
        context: { observed_state: {}, inferred_state: {} },
      }),
      null
    );
  });

  it('updates OperationSyncStore cleanly on Phase 6 events without creating a second state source', () => {
    const store = new OperationSyncStoreManager();
    store.setConnectionStatus('CONNECTED');

    assert.equal(
      store.ingestOrchestrationStatus({
        run_id: 'run_sync_1',
        status: 'RUNNING',
        progress_percentage: 25,
        steps: [],
      }),
      'applied'
    );
    assert.equal(
      store.ingestComputerContext({
        observed_state: {
          surface: 'browser_dom',
          capture_method: 'playwright_dom_and_screenshot',
          capture_available: true,
          input_available: true,
          active_window_title: 'Test App',
          browser_url: 'http://127.0.0.1:8123/',
          browser_title: 'Test App',
          stale: false,
        },
        inferred_state: {
          active_context_kind: 'browser_dom',
          interactive_targets_count: 2,
          surface_ready_for_interaction: true,
          confidence: 0.9,
          uncertainty: 0.1,
          limitations: [],
          summary: 'Browser observado.',
        },
        expected_state: {
          verification_status: 'SATISFIED',
          divergences: [],
        },
      }),
      'applied'
    );

    const snap = store.getSnapshot();
    assert.equal(snap.orchestrationRuns.length, 1);
    assert.equal(snap.orchestrationRuns[0].run_id, 'run_sync_1');
    assert.equal(snap.computerContext?.observed_state.surface, 'browser_dom');
    assert.equal(snap.computerContext?.inferred_state.confidence, 0.9);

    // Malformed ingestion rejected and counted in metrics
    assert.equal(store.ingestComputerContext(null), 'malformed');
    assert.equal(store.getSnapshot().metrics.malformedRejected, 1);

    // Compile-time check for outbound Phase 6 client messages
    const msgs: ClientMessage[] = [
      { type: 'computer_perceive', surface: 'auto' },
      { type: 'orchestration_query', operation: 'list', limit: 10 },
      { type: 'orchestration_cancel', run_id: 'run_sync_1', reason: 'operator_cancelled' },
    ];
    assert.equal(msgs.length, 3);
  });

  it('verifies MissionControlCenter and MultiModuleOrchestrationPanel wire Phase 6 telemetry without faking offline readiness', () => {
    const mcc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/missions/MissionControlCenter.tsx'),
      'utf8'
    );
    assert.match(mcc, /MultiModuleOrchestrationPanel/);
    assert.match(mcc, /id:\s*'orchestration'/);
    assert.match(mcc, /cancelOrchestrationRun/);

    const panel = fs.readFileSync(
      path.join(SRC_ROOT, 'features/missions/components/MultiModuleOrchestrationPanel.tsx'),
      'utf8'
    );
    assert.match(panel, /observed_state/);
    assert.match(panel, /inferred_state/);
    assert.match(panel, /expected_state/);
    assert.match(panel, /disabled=\{!isConnected\}/);
    assert.match(panel, /onCancelRun/);
  });
});
