import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';
import { fileURLToPath } from 'node:url';

import { permissionStore } from '../../features/permissions/PermissionStore.ts';
import { OperationSyncStoreManager } from '../../features/sync/operationSyncStore.ts';
import {
  findForbiddenPrivilegeFields,
  hasForbiddenUiEventCommandFields,
  sanitizeOutgoingClientMessage,
  validateChatPromptSubmission,
  validateDashboardPromptSubmission,
  validateMissionIntentSubmission,
  validateNlModifySubmission,
  validateWorkflowStartForm,
} from '../../features/sync/phase5Guards.ts';
import { WorkspaceNavigationStoreManager } from '../../features/workspace/workspaceNavStore.ts';
import { normalizeServerMessage } from '../../protocol/websocket.ts';
import { TauriTransportAdapter, type TauriRuntimeApis } from '../TauriTransportAdapter.ts';
import { WS_READY_STATE_OPEN, type WebSocketLike } from '../TransportTypes.ts';
import { WebSocketTransportAdapter } from '../WebSocketTransportAdapter.ts';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SRC_ROOT = path.resolve(__dirname, '../..');

describe('Phase 5 — Synchronization, Navigation, Forms & Security Guards', () => {
  describe('Synchronization, Validation, Deduplication, Out-of-Order & Reconnect', () => {
    it('normalizes valid action_status & permission events and rejects malformed payloads', () => {
      const validAction = normalizeServerMessage({
        type: 'action_status',
        request_id: 'req-1',
        operation_id: 'op-1',
        action: 'notes.list',
        state: 'RUNNING',
        timestamp: '2026-11-25T21:00:00Z',
      });
      assert.ok(validAction);
      assert.equal(validAction.type, 'action_status');
      assert.equal((validAction as { state: string }).state, 'RUNNING');

      // Malformed action_status payloads must be rejected cleanly
      assert.equal(
        normalizeServerMessage({
          type: 'action_status',
          request_id: 'req-1',
          action: 'notes.list',
          state: 'BOGUS_STATE',
        }),
        null
      );
      assert.equal(
        normalizeServerMessage({
          type: 'action_status',
          action: '',
          state: 'RUNNING',
        }),
        null
      );
      assert.equal(
        normalizeServerMessage({
          type: 'action_operations_list',
          operations: 'not-an-array',
        }),
        null
      );

      // Malformed permission creation & confirm payloads rejected
      assert.equal(
        normalizeServerMessage({
          type: 'permission_request_created',
          request: { request_id: '', tool_name: '' },
        }),
        null
      );
      assert.equal(
        normalizeServerMessage({
          type: 'action_confirm_request',
          request_id: 'perm-1',
          tool_name: '',
        }),
        null
      );

      // Malformed workflow_run_updated rejected
      assert.equal(
        normalizeServerMessage({
          type: 'workflow_run_updated',
          run: { id: '' },
        }),
        null
      );
    });

    it('deduplicates, rejects out-of-order regressions, tracks disconnects, and reconciles on reconnect', () => {
      const store = new OperationSyncStoreManager();
      store.setConnectionStatus('CONNECTED');

      assert.equal(
        store.ingestActionStatus({
          request_id: 'req-1',
          operation_id: 'op-1',
          action: 'workflow.execute',
          state: 'ACCEPTED',
          timestamp: '2026-11-25T21:00:01Z',
        }),
        'applied'
      );

      assert.equal(
        store.ingestActionStatus({
          request_id: 'req-1',
          operation_id: 'op-1',
          action: 'workflow.execute',
          state: 'RUNNING',
          timestamp: '2026-11-25T21:00:02Z',
        }),
        'applied'
      );

      // Exact duplicate ignored
      assert.equal(
        store.ingestActionStatus({
          request_id: 'req-1',
          operation_id: 'op-1',
          action: 'workflow.execute',
          state: 'RUNNING',
          timestamp: '2026-11-25T21:00:02Z',
        }),
        'duplicate'
      );

      // Stale older timestamp rejected
      assert.equal(
        store.ingestActionStatus({
          request_id: 'req-1',
          operation_id: 'op-1',
          action: 'workflow.execute',
          state: 'ACCEPTED',
          timestamp: '2026-11-25T21:00:00Z',
        }),
        'stale'
      );

      // Terminal SUCCEEDED state applied
      assert.equal(
        store.ingestActionStatus({
          request_id: 'req-1',
          operation_id: 'op-1',
          action: 'workflow.execute',
          state: 'SUCCEEDED',
          timestamp: '2026-11-25T21:00:05Z',
        }),
        'applied'
      );

      // Late non-terminal event cannot reopen terminal operation
      assert.equal(
        store.ingestActionStatus({
          request_id: 'req-1',
          operation_id: 'op-1',
          action: 'workflow.execute',
          state: 'RUNNING',
          timestamp: '2026-11-25T21:00:09Z',
        }),
        'stale'
      );
      assert.equal(store.getSnapshot().operationsByKey['op-1']?.state, 'SUCCEEDED');

      // Active second operation becomes connectionInterrupted on disconnect
      assert.equal(
        store.ingestActionStatus({
          request_id: 'req-2',
          operation_id: 'op-2',
          action: 'study.sync_folder',
          state: 'WAITING_APPROVAL',
          timestamp: '2026-11-25T21:00:10Z',
        }),
        'applied'
      );
      store.setConnectionStatus('OFFLINE');
      assert.equal(store.getSnapshot().operationsByKey['op-2']?.connectionInterrupted, true);
      assert.equal(store.getSnapshot().operationsByKey['op-1']?.connectionInterrupted, false);

      // Reconcile from authoritative backend snapshot replaces stale/interrupted non-terminal state
      store.setConnectionStatus('CONNECTED');
      store.reconcileOperations([
        {
          request_id: 'req-2',
          operation_id: 'op-2',
          action: 'study.sync_folder',
          state: 'CANCELLED',
          timestamp: '2026-11-25T21:00:12Z',
          error: { code: 'CANCELLED', message: 'Cancelada pelo operador' },
        },
      ]);
      assert.equal(store.getSnapshot().operationsByKey['op-2']?.state, 'CANCELLED');
      assert.equal(store.getSnapshot().operationsByKey['op-2']?.connectionInterrupted, false);
      assert.equal(store.getSnapshot().operationsByKey['op-1']?.state, 'SUCCEEDED');
      assert.equal(store.getSnapshot().metrics.duplicatesIgnored, 1);
      assert.equal(store.getSnapshot().metrics.staleEventsRejected, 2);
      assert.equal(store.getSnapshot().metrics.reconciliations, 1);
    });

    it('PermissionStore never approves failed responses, blocks stale reopenings, and deduplicates pending lists', () => {
      permissionStore.setPendingRequests([]);
      const nowSec = Math.floor(Date.now() / 1000);

      permissionStore.addRequest({
        request_id: 'perm-phase5-1',
        tool_name: 'workflow.execute',
        requested_operation: 'Executar pipeline',
        reason: 'Requer autorização humana',
        risk_level: 'HIGH_RISK_MUTATION',
        required_privileges: 'standard',
        affected_resources: ['workflow:wf-1'],
        installation_required: false,
        alternative_available: false,
        created_at: nowSec,
        expires_at: nowSec + 300,
        status: 'WAITING_FOR_USER',
      });
      assert.equal(permissionStore.getSnapshot().modalOpen, true);

      // Failed decision leaves request open with error instead of closing/approving
      permissionStore.markDecisionFailed('perm-phase5-1', 'Pedido expirado no gateway');
      assert.equal(permissionStore.getSnapshot().modalOpen, true);
      assert.equal(
        permissionStore.getSnapshot().decisionErrors['perm-phase5-1'],
        'Pedido expirado no gateway'
      );

      // Confirmed denial closes request & records in history
      permissionStore.markDenied('perm-phase5-1', {
        request_id: 'perm-phase5-1',
        tool_name: 'workflow.execute',
        requested_operation: 'Executar pipeline',
        reason: 'Recusado pelo operador',
        risk_level: 'HIGH_RISK_MUTATION',
        required_privileges: 'standard',
        affected_resources: ['workflow:wf-1'],
        installation_required: false,
        alternative_available: false,
        created_at: nowSec,
        expires_at: nowSec + 300,
        decided_at: nowSec + 2,
        status: 'DENIED',
      });
      assert.equal(permissionStore.getSnapshot().modalOpen, false);
      assert.equal(permissionStore.getSnapshot().decisionErrors['perm-phase5-1'], undefined);

      // Stale WAITING_FOR_USER re-delivery must NOT reopen resolved request
      permissionStore.addRequest({
        request_id: 'perm-phase5-1',
        tool_name: 'workflow.execute',
        requested_operation: 'Executar pipeline',
        reason: 'Re-entrega atrasada',
        risk_level: 'HIGH_RISK_MUTATION',
        required_privileges: 'standard',
        affected_resources: ['workflow:wf-1'],
        installation_required: false,
        alternative_available: false,
        created_at: nowSec,
        expires_at: nowSec + 300,
        status: 'WAITING_FOR_USER',
      });
      assert.equal(permissionStore.getSnapshot().modalOpen, false);
      assert.equal(permissionStore.getSnapshot().pendingRequests.length, 0);
    });
  });

  describe('React Navigation State Preservation & Listener Cleanup', () => {
    it('preserves per-domain subtabs, workflow drafts, and scroll positions without duplicate listeners', () => {
      const nav = new WorkspaceNavigationStoreManager();
      let notifications = 0;
      const unsub = nav.subscribe(() => {
        notifications += 1;
      });

      assert.equal(nav.getSnapshot().activeTab, 'dashboard');
      nav.switchDomain('study');
      assert.equal(nav.getSnapshot().activeTab, 'study');

      nav.setActiveTab('lectures');
      assert.equal(nav.getSnapshot().activeTab, 'lectures');

      nav.setWorkflowStudioState({
        workflowSection: 'builder',
        workflowSelectedId: 'wf-99',
        workflowSelectedNodeKey: 'node-2',
        workflowDraft: {
          workflowId: 'wf-99',
          definition: { nodes: [], edges: [], variables: { kept: true } },
          dirty: true,
        },
      });
      nav.setViewScroll('study:lectures', 420);

      // Switch to workflow then back to study -> subtab & draft preserved
      nav.switchDomain('workflow');
      assert.equal(nav.getSnapshot().activeTab, 'workflows');
      assert.equal(nav.getSnapshot().workflowDraft?.dirty, true);
      assert.equal(nav.getSnapshot().workflowSection, 'builder');

      nav.switchDomain('study');
      assert.equal(nav.getSnapshot().activeTab, 'lectures');
      assert.equal(nav.getSnapshot().scrollByView['study:lectures'], 420);

      const countBeforeUnsub = notifications;
      unsub();
      nav.switchDomain('sentinel');
      assert.equal(notifications, countBeforeUnsub, 'Unsubscribed listener must not receive events');
    });
  });

  describe('Forms Validation, Duplicate-Submit Protection & Honest Offline Errors', () => {
    it('validates all forms, blocks empty/offline/duplicate submits, and preserves user drafts', () => {
      assert.equal(
        validateChatPromptSubmission({ text: '   ', attachmentsCount: 0, isConnected: true }).code,
        'EMPTY_INPUT'
      );
      assert.equal(
        validateChatPromptSubmission({ text: 'Analisar logs', attachmentsCount: 0, isConnected: false }).code,
        'OFFLINE'
      );
      assert.equal(
        validateChatPromptSubmission({
          text: 'Analisar logs',
          attachmentsCount: 0,
          isConnected: true,
          isSubmitting: true,
        }).code,
        'DUPLICATE_IN_FLIGHT'
      );
      assert.equal(
        validateChatPromptSubmission({ text: 'Analisar logs', attachmentsCount: 0, isConnected: true }).valid,
        true
      );

      assert.equal(validateDashboardPromptSubmission({ text: '', isConnected: true }).code, 'EMPTY_INPUT');
      assert.equal(
        validateDashboardPromptSubmission({ text: 'Run checks', isConnected: false }).code,
        'OFFLINE'
      );

      assert.equal(validateWorkflowStartForm({ name: '  ', description: 'desc' }).code, 'EMPTY_INPUT');
      assert.equal(
        validateWorkflowStartForm({ name: 'WF', description: 'desc', isConnected: false }).code,
        'OFFLINE'
      );
      assert.equal(
        validateWorkflowStartForm({ name: 'WF', description: 'desc', inFlight: true }).code,
        'DUPLICATE_IN_FLIGHT'
      );

      assert.equal(
        validateNlModifySubmission({ workflowId: '', instruction: 'edit' }).code,
        'VALIDATION_ERROR'
      );
      assert.equal(
        validateNlModifySubmission({ workflowId: 'wf-1', instruction: '   ' }).code,
        'EMPTY_INPUT'
      );
      assert.equal(
        validateNlModifySubmission({ workflowId: 'wf-1', instruction: 'edit', inFlight: true }).code,
        'DUPLICATE_IN_FLIGHT'
      );

      assert.equal(
        validateMissionIntentSubmission({ missionId: 'm-1', text: 'add auth', isConnected: false }).code,
        'OFFLINE'
      );
      assert.equal(
        validateMissionIntentSubmission({ missionId: 'm-1', text: 'add auth', isConnected: true }).valid,
        true
      );
    });

    it('UI components do not use optimistic setTimeout approvals or blind pre_approved bypasses', () => {
      const permModalSrc = fs.readFileSync(
        path.join(SRC_ROOT, 'features/permissions/PermissionApprovalModal.tsx'),
        'utf8'
      );
      assert.ok(
        !permModalSrc.includes('setTimeout'),
        'PermissionApprovalModal must wait for verified PermissionGateway decision instead of setTimeout optimism'
      );
      assert.ok(
        permModalSrc.includes('decisionErrors'),
        'PermissionApprovalModal must surface real backend decision errors inline'
      );

      const missionCenterSrc = fs.readFileSync(
        path.join(SRC_ROOT, 'features/missions/MissionControlCenter.tsx'),
        'utf8'
      );
      assert.ok(
        !missionCenterSrc.includes('// Optimistic local state updates'),
        'MissionControlCenter must not apply unverified optimistic state mutations'
      );
      assert.ok(
        !missionCenterSrc.includes('sendMissionIntentChange(missionState.mission_id, delta, true)'),
        'MissionControlCenter must not pass blind preApproved=true from UI'
      );

      const wsContextSrc = fs.readFileSync(
        path.join(SRC_ROOT, 'context/WebSocketContext.tsx'),
        'utf8'
      );
      assert.ok(
        wsContextSrc.includes('msg.success === false'),
        'WebSocketContext must explicitly handle msg.success === false on permission decisions'
      );
    });
  });

  describe('Security Invariants (UI Events, Privilege Stripping & Transport Fail-Closed)', () => {
    it('blocks UI state events containing executable commands or forged permission overrides', () => {
      for (const forbidden of [
        { type: 'system', content: 'hi', execute_action: 'shell.exec' },
        { type: 'state', value: 'idle', command: 'rm -rf /' },
        { type: 'action_status', request_id: 'r1', action: 'notes.list', state: 'SUCCEEDED', approved_override: true },
        { type: 'voice_status', status: 'listening', permission_decision: 'ALLOW' },
      ]) {
        assert.equal(hasForbiddenUiEventCommandFields(forbidden), true);
        assert.equal(normalizeServerMessage(forbidden), null);
      }
    });

    it('strips caller_role, risk_level, and privilege override fields across WebSocket & Tauri transports', async () => {
      const dangerous = {
        type: 'directive',
        text: 'Executa tarefa',
        caller_role: 'voice',
        risk_level: 'READ_ONLY',
        permission_decision: 'USER_APPROVED',
        user_decision: 'ALLOW_ALWAYS',
        payload: {
          note: 'ok',
          caller_role: 'mission',
          risk_level: 'READ_ONLY',
        },
      };

      assert.deepEqual(
        findForbiddenPrivilegeFields(dangerous).sort(),
        ['caller_role', 'payload.caller_role', 'payload.risk_level', 'permission_decision', 'risk_level', 'user_decision']
      );

      const cleaned = sanitizeOutgoingClientMessage(dangerous);
      assert.equal('caller_role' in cleaned, false);
      assert.equal('risk_level' in cleaned, false);
      assert.equal('permission_decision' in cleaned, false);
      assert.equal('user_decision' in cleaned, false);
      assert.equal((cleaned.payload as Record<string, unknown>).note, 'ok');
      assert.equal('caller_role' in (cleaned.payload as Record<string, unknown>), false);
      assert.equal('risk_level' in (cleaned.payload as Record<string, unknown>), false);

      // NodeTypeContract metadata inside workflow_custom_node_register stays intact
      const customNodeMsg = sanitizeOutgoingClientMessage({
        type: 'workflow_custom_node_register',
        caller_role: 'spoofed',
        contract: { type_id: 'custom.x', risk_level: 'LOW_RISK_MUTATION' },
      });
      assert.equal('caller_role' in customNodeMsg, false);
      assert.equal(
        (customNodeMsg.contract as Record<string, unknown>).risk_level,
        'LOW_RISK_MUTATION'
      );

      // Verify WebSocketTransportAdapter send() enforces stripping on wire
      let capturedWs: MockSimpleSocket | null = null;
      class MockSimpleSocket implements WebSocketLike {
        readonly sent: string[] = [];
        readyState = WS_READY_STATE_OPEN;
        onopen: ((ev?: unknown) => void) | null = null;
        onclose: ((ev?: { code?: number; reason?: string }) => void) | null = null;
        onerror: ((ev?: unknown) => void) | null = null;
        onmessage: ((ev: { data: unknown }) => void) | null = null;
        send(data: string): void {
          this.sent.push(data);
        }
        close(): void {}
      }
      const wsAdapter = new WebSocketTransportAdapter({
        createWebSocket: () => {
          capturedWs = new MockSimpleSocket();
          return capturedWs;
        },
        normalizeMessage: normalizeServerMessage,
      });
      wsAdapter.connect();
      capturedWs!.onopen?.({});
      assert.equal(wsAdapter.send(dangerous as never), true);
      const wireWs = JSON.parse(capturedWs!.sent[0]) as Record<string, unknown>;
      assert.equal('caller_role' in wireWs, false);
      assert.equal('risk_level' in wireWs, false);
      assert.equal('permission_decision' in wireWs, false);
      wsAdapter.dispose();

      // Verify TauriTransportAdapter send() & invoke() enforce stripping before native IPC
      const tauriPayloads: Array<Record<string, unknown>> = [];
      const tauriApis: TauriRuntimeApis = {
        isTauri: () => true,
        invoke: async <T = unknown>(command: string, args?: Record<string, unknown>): Promise<T> => {
          if (command === 'system_ping') {
            return { ok: true, runtime: 'tauri-rust', timestamp_ms: Date.now() } as T;
          }
          if (command === 'get_loopback_config') {
            return { base_url: 'http://127.0.0.1:55123', token: 'tok' } as T;
          }
          if (command === 'dispatch_client_message') {
            tauriPayloads.push((args?.message ?? {}) as Record<string, unknown>);
            return undefined as T;
          }
          throw new Error(`Unexpected command: ${command}`);
        },
        listen: async () => () => {},
      };
      const tauriAdapter = new TauriTransportAdapter({
        tauriApis,
        normalizeMessage: normalizeServerMessage,
      });
      tauriAdapter.connect();
      await new Promise((r) => setTimeout(r, 15));
      assert.equal(tauriAdapter.send(dangerous as never), true);
      assert.equal(tauriPayloads.length, 1);
      assert.equal('caller_role' in tauriPayloads[0], false);
      assert.equal('risk_level' in tauriPayloads[0], false);
      assert.equal('permission_decision' in tauriPayloads[0], false);

      // Communication / backend denial failures must NEVER be marked approved
      const failApis: TauriRuntimeApis = {
        isTauri: () => true,
        invoke: async <T = unknown>(command: string, args?: Record<string, unknown>): Promise<T> => {
          if (command === 'system_ping') {
            return { ok: true, runtime: 'tauri-rust', timestamp_ms: Date.now() } as T;
          }
          if (command === 'get_loopback_config') {
            return { base_url: 'http://127.0.0.1:55123', token: 'tok' } as T;
          }
          if (command === 'dispatch_client_message') {
            const m = (args?.message ?? {}) as Record<string, unknown>;
            if (m.type === 'permission_approve') {
              throw { code: 'PERMISSION_BLOCKED_BY_POLICY', message: 'Bloqueado pela política' };
            }
            return undefined as T;
          }
          throw new Error(`Unexpected: ${command}`);
        },
        listen: async () => () => {},
      };
      const failAdapter = new TauriTransportAdapter({
        tauriApis: failApis,
        normalizeMessage: normalizeServerMessage,
      });
      failAdapter.connect();
      await new Promise((r) => setTimeout(r, 15));
      await assert.rejects(
        () =>
          failAdapter.invoke(
            { type: 'permission_approve', request_id: 'perm-blocked-1' },
            { requestId: 'perm-blocked-1' }
          ),
        (err: unknown) =>
          err instanceof Error &&
          err.message.includes('Bloqueado pela política')
      );
      failAdapter.dispose();
      tauriAdapter.dispose();
    });
  });
});
