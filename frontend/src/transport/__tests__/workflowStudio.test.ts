import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import {
  buildWorkflowSpatialBoard,
  type SpatialBoardDomain,
} from '../../features/board/boardBuilders.ts';
import {
  normalizeServerMessage,
  type ClientMessage,
  type ServerMessage,
} from '../../protocol/websocket.ts';
import {
  TauriTransportAdapter,
  type TauriRuntimeApis,
} from '../TauriTransportAdapter.ts';
import { TransportError } from '../TransportTypes.ts';

function createWorkflowTauriHarness() {
  const dispatched: Array<Record<string, unknown>> = [];
  const listeners = new Map<string, Set<(event: { event?: string; payload: unknown }) => void>>();

  const emitEvent = (eventName: string, payload: unknown) => {
    const handlers = listeners.get(eventName);
    if (!handlers) return;
    for (const handler of Array.from(handlers)) {
      handler({ event: eventName, payload });
    }
  };

  const apis: TauriRuntimeApis = {
    isTauri: () => true,
    invoke: async <T = unknown>(command: string, args?: Record<string, unknown>): Promise<T> => {
      if (command === 'system_ping') {
        return {
          ok: true,
          runtime: 'tauri-rust',
          timestamp_ms: 1700000000000,
        } as T;
      }
      if (command === 'get_loopback_config') {
        return {
          base_url: 'http://127.0.0.1:55123',
          token: 'loop-test-token',
        } as T;
      }
      if (command === 'dispatch_client_message') {
        const msg = (args?.message ?? {}) as Record<string, unknown>;
        dispatched.push(msg);
        const type = String(msg.type || '');
        const request_id = String(msg.request_id || '');
        if (type === 'workflow_list') {
          emitEvent('jarvis:event', {
            type: 'workflow_list_result',
            request_id,
            workflows: [{ id: 'wf-1', name: 'Nightly Review', status: 'active' }],
            metrics: { total_workflows: 1, active_workflows: 1 },
            notifications: [],
          });
        } else if (type === 'workflow_run_start') {
          emitEvent('jarvis:event', {
            type: 'workflow_run_start_result',
            request_id,
            run: {
              id: 'run-42',
              workflow_id: msg.workflow_id,
              mode: msg.mode,
              status: 'running',
            },
          });
        } else if (type === 'workflow_approval_decision') {
          emitEvent('jarvis:event', {
            type: 'workflow_approval_decision_result',
            request_id,
            approval: {
              id: msg.approval_id,
              status: msg.approved ? 'approved' : 'denied',
            },
          });
        }
        return undefined as T;
      }
      if (command === 'cancel_client_request') {
        return true as T;
      }
      throw new Error(`Unexpected Tauri command in test: ${command}`);
    },
    listen: async <T = unknown>(
      eventName: string,
      handler: (event: { event?: string; payload: T }) => void,
    ) => {
      let set = listeners.get(eventName);
      if (!set) {
        set = new Set();
        listeners.set(eventName, set);
      }
      const wrapped = handler as (event: { event?: string; payload: unknown }) => void;
      set.add(wrapped);
      return () => {
        listeners.get(eventName)?.delete(wrapped);
      };
    },
    openDialog: async () => null,
    onDragDropEvent: async () => () => {},
  };

  return { apis, dispatched, emitEvent };
}

describe('Workflow Studio protocol & spatial board navigation', () => {
  it('normalizes workflow_* server events and ignores malformed messages', () => {
    const events: Array<Record<string, unknown>> = [
      { type: 'workflow_list_result', request_id: 'r1', workflows: [] },
      { type: 'workflow_run_updated', run: { id: 'run-1', status: 'running' } },
      { type: 'workflow_step_updated', step: { id: 'step-1', status: 'completed' } },
      { type: 'workflow_approval_requested', approval: { id: 'apr-1', status: 'pending' } },
      { type: 'workflow_notification', notification: { id: 'notif-1', title: 'OK' } },
    ];

    for (const raw of events) {
      const normalized = normalizeServerMessage(raw);
      assert.ok(normalized, `Expected message ${String(raw.type)} to normalize`);
      assert.equal(normalized.type, raw.type);
    }

    assert.equal(normalizeServerMessage(null), null);
    assert.deepEqual(normalizeServerMessage({}), {
      type: 'unknown',
      originalType: 'unknown',
      payload: {},
    });
    assert.deepEqual(normalizeServerMessage({ type: '' }), {
      type: 'unknown',
      originalType: '',
      payload: { type: '' },
    });
  });

  it('builds workflow spatial board bound to the workflow domain', () => {
    const domain: SpatialBoardDomain = 'workflow';
    const board = buildWorkflowSpatialBoard();
    assert.equal(board.domain, domain);
    assert.equal(board.boardId, 'board_workflow_studio');
    assert.ok(board.cards.length >= 2);
    assert.ok(board.title.includes('Workflow Studio'));
  });
});

describe('Workflow Studio TauriTransportAdapter IPC integration', () => {
  it('formats workflow client messages, correlates responses and delivers live run updates', async () => {
    const harness = createWorkflowTauriHarness();
    const adapter = new TauriTransportAdapter({ tauriApis: harness.apis });
    const receivedUpdates: ServerMessage[] = [];
    const unsubscribe = adapter.subscribe(
      'workflow_run_updated' as ServerMessage['type'],
      (msg) => {
        receivedUpdates.push(msg);
      },
    );

    adapter.connect();
    await new Promise((resolve) => setTimeout(resolve, 20));

    const listRes = await adapter.invoke<{
      type: string;
      workflows: Array<{ id: string; name: string }>;
    }>({ type: 'workflow_list' } as ClientMessage);
    assert.equal(listRes.type, 'workflow_list_result');
    assert.equal(listRes.workflows[0].id, 'wf-1');

    const runRes = await adapter.invoke<{
      type: string;
      run: { id: string; mode: string; status: string };
    }>({
      type: 'workflow_run_start',
      workflow_id: 'wf-1',
      mode: 'test',
      input_payload: { branch: 'main' },
    } as ClientMessage);
    assert.equal(runRes.type, 'workflow_run_start_result');
    assert.equal(runRes.run.id, 'run-42');
    assert.equal(runRes.run.mode, 'test');

    const approvalRes = await adapter.invoke<{
      type: string;
      approval: { id: string; status: string };
    }>({
      type: 'workflow_approval_decision',
      approval_id: 'apr-99',
      approved: true,
      note: 'Validated in test mode',
    } as ClientMessage);
    assert.equal(approvalRes.type, 'workflow_approval_decision_result');
    assert.equal(approvalRes.approval.status, 'approved');

    assert.equal(harness.dispatched.length, 3);
    assert.equal(harness.dispatched[0].type, 'workflow_list');
    assert.equal(harness.dispatched[1].type, 'workflow_run_start');
    assert.equal(harness.dispatched[2].type, 'workflow_approval_decision');

    harness.emitEvent('jarvis:event', {
      type: 'workflow_run_updated',
      run: { id: 'run-42', status: 'completed' },
    });
    assert.equal(receivedUpdates.length, 1);
    assert.equal(receivedUpdates[0].type, 'workflow_run_updated');

    unsubscribe();
    adapter.dispose();
  });

  it('starts workflow_ai_interview_start over Tauri IPC and preserves Rust AppError payloads without masking', async () => {
    const dispatchedPayloads: Array<Record<string, unknown>> = [];
    let mode: 'ok' | 'backend_error' | 'timeout_error' | 'empty_error' = 'ok';

    const apis: TauriRuntimeApis = {
      invoke: async <T = unknown>(command: string, args?: Record<string, unknown>): Promise<T> => {
        if (command === 'system_ping') {
          return { ok: true, runtime: 'tauri-rust', timestamp_ms: 1700000000000 } as T;
        }
        if (command === 'get_loopback_config') {
          return { base_url: 'http://127.0.0.1:55123', token: 'tok' } as T;
        }
        if (command === 'dispatch_client_message') {
          const msg = (args?.message ?? {}) as Record<string, unknown>;
          dispatchedPayloads.push(msg);
          if (mode === 'backend_error') {
            throw {
              code: 'WORKFLOW_AI_INTERVIEW_FAILED',
              message: "Worker 'ai' method 'workflow.ai_interview' failed: Ollama HTTP 503",
            };
          }
          if (mode === 'timeout_error') {
            throw {
              code: 'WORKFLOW_AI_TIMEOUT',
              message: 'RPC call exceeded 105s timeout',
            };
          }
          if (mode === 'empty_error') {
            throw {};
          }
          if (msg.type === 'workflow_ai_interview_start') {
            return {
              type: 'workflow_ai_interview_state',
              request_id: msg.request_id,
              interview: {
                id: 'wfi_123',
                name: msg.name,
                objective: msg.description,
                status: 'questioning',
                readiness_score: 0.4,
                questions: [
                  { id: 'q1', prompt: 'Qual é o destino da notificação?', kind: 'text', required: true },
                ],
                answers: {},
                history: [],
              },
            } as T;
          }
        }
        return null as T;
      },
      listen: async () => () => {},
    };

    const adapter = new TauriTransportAdapter({ tauriApis: apis });
    adapter.connect();
    await new Promise((resolve) => setTimeout(resolve, 20));

    // 1. Happy path: workflow_ai_interview_start returns correlated interview state
    const okRes = await adapter.invoke<{
      type: string;
      interview: { id: string; status: string; questions: Array<{ id: string }> };
    }>({
      type: 'workflow_ai_interview_start',
      name: 'Monitor Diário',
      description: 'Verificar PRs abertos todas as manhãs',
    } as ClientMessage);
    assert.equal(okRes.type, 'workflow_ai_interview_state');
    assert.equal(okRes.interview.id, 'wfi_123');
    assert.equal(okRes.interview.questions[0].id, 'q1');
    assert.equal(dispatchedPayloads[0].type, 'workflow_ai_interview_start');

    // 2. Rust AppError object { code, message } must be preserved (never overwritten with "Falha IPC Tauri ao enviar...")
    mode = 'backend_error';
    await assert.rejects(
      adapter.invoke({
        type: 'workflow_ai_interview_start',
        name: 'Monitor Diário',
        description: 'Verificar PRs abertos',
      } as ClientMessage),
      (err: unknown) => {
        assert.ok(err instanceof TransportError);
        assert.equal(err.code, 'REMOTE_ERROR');
        assert.ok(err.message.includes('WORKFLOW_AI_INTERVIEW_FAILED'));
        assert.ok(err.message.includes('Ollama HTTP 503'));
        assert.equal(err.message.includes('Falha IPC Tauri ao enviar'), false);
        assert.deepEqual(err.details, {
          backendCode: 'WORKFLOW_AI_INTERVIEW_FAILED',
          messageType: 'workflow_ai_interview_start',
        });
        assert.deepEqual(err.cause, {
          code: 'WORKFLOW_AI_INTERVIEW_FAILED',
          message: "Worker 'ai' method 'workflow.ai_interview' failed: Ollama HTTP 503",
        });
        return true;
      },
    );

    // 3. Backend timeout code maps to TransportError('TIMEOUT') while keeping original detail
    mode = 'timeout_error';
    await assert.rejects(
      adapter.invoke({
        type: 'workflow_ai_interview_start',
        name: 'Monitor',
        description: 'Timeout test',
      } as ClientMessage),
      (err: unknown) =>
        err instanceof TransportError &&
        err.code === 'TIMEOUT' &&
        err.message.includes('[WORKFLOW_AI_TIMEOUT]') &&
        err.message.includes('105s'),
    );

    // 4. openStream also preserves Rust AppError details
    mode = 'backend_error';
    const stream = adapter.openStream(
      { type: 'workflow_ai_interview_start', name: 'StreamErr', description: 'desc' } as ClientMessage,
      { matchChunk: () => ({ kind: 'ignore' }) },
      () => {},
    );
    await assert.rejects(
      stream.done,
      (err: unknown) =>
        err instanceof TransportError &&
        err.code === 'REMOTE_ERROR' &&
        err.message.includes('WORKFLOW_AI_INTERVIEW_FAILED'),
    );

    // 5. Fire-and-forget send() stores formatted error instead of "[object Object]"
    assert.equal(
      adapter.send({ type: 'workflow_ai_interview_start', name: 'SendErr', description: 'desc' } as ClientMessage),
      true,
    );
    await new Promise((resolve) => setTimeout(resolve, 20));
    const statusErr = adapter.system.getStatus().lastError ?? '';
    assert.ok(statusErr.includes('[WORKFLOW_AI_INTERVIEW_FAILED]'));
    assert.equal(statusErr.includes('[object Object]'), false);

    // 6. Empty/opaque rejection uses safe contextual fallback without "[object Object]"
    mode = 'empty_error';
    await assert.rejects(
      adapter.invoke({
        type: 'workflow_ai_interview_start',
        name: 'Opaque',
        description: 'Empty rejection',
      } as ClientMessage),
      (err: unknown) =>
        err instanceof TransportError &&
        err.code === 'UNKNOWN' &&
        err.message.includes('workflow_ai_interview_start') &&
        !err.message.includes('[object Object]'),
    );

    // 7. Interview answer forwards question_id & idempotency_key cleanly and supports session recovery list/get
    const ansPayloads: Array<Record<string, unknown>> = [];
    const ansApis: TauriRuntimeApis = {
      invoke: async <T = unknown>(command: string, args?: Record<string, unknown>): Promise<T> => {
        if (command === 'system_ping') {
          return { ok: true, runtime: 'tauri-rust', timestamp_ms: 1700000000000 } as T;
        }
        if (command === 'get_loopback_config') {
          return { base_url: 'http://127.0.0.1:55123', token: 'tok' } as T;
        }
        if (command === 'dispatch_client_message') {
          const msg = (args?.message ?? {}) as Record<string, unknown>;
          ansPayloads.push(msg);
          if (msg.type === 'workflow_ai_interview_answer') {
            return {
              type: 'workflow_ai_interview_state',
              request_id: msg.request_id,
              duplicate_ignored: msg.idempotency_key === 'idem_dup',
              interview: {
                id: msg.interview_id,
                name: 'GTA6',
                objective: 'Links',
                status: 'ready',
                history: [{ question: { id: msg.question_id }, answer: msg.answer }],
                current_question: null,
              },
            } as T;
          }
          if (msg.type === 'workflow_ai_interview_list') {
            return {
              type: 'workflow_ai_interview_list_result',
              request_id: msg.request_id,
              interviews: [{ id: 'wfi_saved', name: 'Retomar', status: 'in_progress', history: [] }],
            } as T;
          }
        }
        return null as T;
      },
      listen: async () => () => {},
    };
    const adapter2 = new TauriTransportAdapter({ tauriApis: ansApis });
    adapter2.connect();
    await new Promise((resolve) => setTimeout(resolve, 20));
    const ansRes = await adapter2.invoke<{ type: string; duplicate_ignored?: boolean }>({
      type: 'workflow_ai_interview_answer',
      interview_id: 'wfi_123',
      question_id: 'q1',
      idempotency_key: 'idem_dup',
      answer: 'Não sei, escolhe tu',
    } as ClientMessage);
    assert.equal(ansRes.type, 'workflow_ai_interview_state');
    assert.equal(ansRes.duplicate_ignored, true);
    assert.equal(ansPayloads[0].question_id, 'q1');
    assert.equal(ansPayloads[0].idempotency_key, 'idem_dup');

    const listRes = await adapter2.invoke<{ type: string; interviews: Array<{ id: string }> }>({
      type: 'workflow_ai_interview_list',
      limit: 5,
    } as ClientMessage);
    assert.equal(listRes.interviews[0].id, 'wfi_saved');
    adapter2.dispose();

    adapter.dispose();
  });

  it('tracks 4-stage workflow_ai_generate progress cleanly and cancels end-to-end via AbortSignal', async () => {
    const dispatched: Array<Record<string, unknown>> = [];
    const cancelledRequests: Array<{ requestId: unknown; reason: unknown }> = [];
    const listeners = new Map<string, Set<(event: { event?: string; payload: unknown }) => void>>();

    const emitEvent = (eventName: string, payload: unknown) => {
      const handlers = listeners.get(eventName);
      if (!handlers) return;
      for (const h of Array.from(handlers)) {
        h({ event: eventName, payload });
      }
    };

    const apis: TauriRuntimeApis = {
      isTauri: () => true,
      invoke: async <T = unknown>(command: string, args?: Record<string, unknown>): Promise<T> => {
        if (command === 'system_ping') {
          return { ok: true, runtime: 'tauri-rust', timestamp_ms: 1700000000000 } as T;
        }
        if (command === 'get_loopback_config') {
          return { base_url: 'http://127.0.0.1:55123', token: 'tok' } as T;
        }
        if (command === 'dispatch_client_message') {
          const msg = (args?.message ?? {}) as Record<string, unknown>;
          dispatched.push(msg);
          return undefined as T;
        }
        if (command === 'cancel_client_request') {
          cancelledRequests.push({ requestId: args?.requestId, reason: args?.reason });
          return true as T;
        }
        return null as T;
      },
      listen: async <T = unknown>(
        eventName: string,
        handler: (event: { event?: string; payload: T }) => void,
      ) => {
        let set = listeners.get(eventName);
        if (!set) {
          set = new Set();
          listeners.set(eventName, set);
        }
        const wrapped = handler as (ev: { event?: string; payload: unknown }) => void;
        set.add(wrapped);
        return () => {
          listeners.get(eventName)?.delete(wrapped);
        };
      },
    };

    const adapter = new TauriTransportAdapter({ tauriApis: apis });
    adapter.connect();
    await new Promise((r) => setTimeout(r, 20));

    // 1. Staged progress ignores intermediate frames until workflow_ai_generated arrives
    const progressSeqs: number[] = [];
    const reqA = 'wfgen_req_a';
    const unsubProg = adapter.subscribeAny((raw) => {
      const rec = raw as Record<string, unknown>;
      if (rec.type === 'workflow_ai_generate_progress' && rec.request_id === reqA) {
        progressSeqs.push(Number(rec.seq));
      }
    });

    const genPromise = adapter.invoke<{ type: string; detail: { workflow: { id: string } } }>(
      { type: 'workflow_ai_generate', interview_id: 'wfi_1' } as unknown as ClientMessage,
      {
        requestId: reqA,
        timeoutMs: 15000,
        matchResponse: (msg) => {
          const rec = msg as Record<string, unknown>;
          if (rec.type === 'workflow_ai_generate_progress') return { kind: 'ignore' };
          if (rec.type === 'workflow_ai_generated') return { kind: 'resolve', value: msg as never };
          return { kind: 'ignore' };
        },
      },
    );

    await new Promise((r) => setTimeout(r, 10));
    emitEvent('jarvis:event', {
      type: 'workflow_ai_generate_progress',
      request_id: reqA,
      seq: 1,
      stage: 'context_prep',
      stage_index: 1,
      total_stages: 4,
      status: 'active',
      progress_kind: 'indeterminate',
      percent: null,
      message: 'A preparar contexto...',
    });
    emitEvent('jarvis:event', {
      type: 'workflow_ai_generate_progress',
      request_id: reqA,
      seq: 2,
      stage: 'ai_inference',
      stage_index: 2,
      total_stages: 4,
      status: 'active',
      progress_kind: 'indeterminate',
      percent: null,
      message: 'Inferência IA...',
    });
    // Unrelated request progress must stay isolated
    emitEvent('jarvis:event', {
      type: 'workflow_ai_generate_progress',
      request_id: 'wfgen_other',
      seq: 99,
      stage: 'persistence',
      stage_index: 4,
      total_stages: 4,
      status: 'completed',
      progress_kind: 'quantifiable',
      percent: 100,
      message: 'Outro pedido',
    });
    emitEvent('jarvis:event', {
      type: 'workflow_ai_generated',
      request_id: reqA,
      detail: { workflow: { id: 'wf_final_ok' } },
    });

    const genRes = await genPromise;
    assert.equal(genRes.detail.workflow.id, 'wf_final_ok');
    assert.deepEqual(progressSeqs, [1, 2]);
    unsubProg();

    // 2. AbortController triggers cancel_client_request targeting exact requestId and rejects ABORTED
    const abortCtrl = new AbortController();
    const reqCancel = 'wfgen_req_cancel';
    const cancelPromise = adapter.invoke(
      { type: 'workflow_ai_generate', interview_id: 'wfi_2' } as unknown as ClientMessage,
      {
        requestId: reqCancel,
        signal: abortCtrl.signal,
        matchResponse: (msg) => {
          const rec = msg as Record<string, unknown>;
          if (rec.type === 'workflow_ai_generated') return { kind: 'resolve', value: msg as never };
          return { kind: 'ignore' };
        },
      },
    );

    await new Promise((r) => setTimeout(r, 10));
    abortCtrl.abort('user_cancelled');

    await assert.rejects(
      cancelPromise,
      (err: unknown) => err instanceof TransportError && err.code === 'ABORTED',
    );
    await new Promise((r) => setTimeout(r, 10));

    const cancelCall = cancelledRequests.find((c) => c.requestId === reqCancel);
    assert.ok(cancelCall, 'AbortSignal must invoke cancel_client_request for exact requestId');
    assert.equal(cancelCall.reason, 'user_cancelled');

    adapter.dispose();
  });

  it('summarizes DAG topology errors and Obsidian VAULT_READ_ONLY guidance in preview modal', async () => {
    const { summarizeWorkflowPreviewValidation } = await import(
      '../../features/sync/phase5Guards.ts'
    );

    const dagGuidance = summarizeWorkflowPreviewValidation({
      valid: false,
      errors: [
        {
          severity: 'error',
          code: 'EDGE_INTO_TRIGGER',
          node_key: 'n5',
          message: 'Trigger `n5` não aceita ligações de entrada (`n4` -> `n5`).',
        },
        {
          severity: 'error',
          code: 'DAG_CYCLE_DETECTED',
          node_key: 'r1',
          message: 'Ciclo detetado no grafo envolvendo os nós: a1, d1, m2, r1.',
        },
      ],
      warnings: [],
    });
    assert.equal(dagGuidance.hasErrors, true);
    assert.equal(dagGuidance.hasWarnings, false);
    assert.match(dagGuidance.dagTopologyHint ?? '', /DAG acíclicos/);

    const vaultGuidance = summarizeWorkflowPreviewValidation({
      valid: true,
      errors: [],
      warnings: [
        {
          severity: 'warning',
          code: 'OBSIDIAN_VAULT_READ_ONLY',
          node_key: 'obs1',
          message: 'O Vault externo do Obsidian está associado em modo só de leitura (`VAULT_READ_ONLY`).',
        },
      ],
    });
    assert.equal(vaultGuidance.hasErrors, false);
    assert.equal(vaultGuidance.hasWarnings, true);
    assert.match(vaultGuidance.vaultReadOnlyHint ?? '', /VAULT_READ_ONLY/);
  });
});
