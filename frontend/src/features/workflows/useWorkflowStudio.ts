import { useCallback, useEffect, useRef, useState } from 'react';
import {
  createTransportRequestId,
  TransportError,
  useTransport,
} from '../../transport';
import type { ClientMessage, ServerMessage } from '../../protocol/websocket';
import type {
  CustomNodeProposal,
  InterviewSessionRecord,
  NodeTypeContract,
  ValidationReport,
  WorkflowApprovalRecord,
  WorkflowDefinition,
  WorkflowDetail,
  WorkflowDiffPreview,
  WorkflowGenerationProgressEvent,
  WorkflowMetricsSnapshot,
  WorkflowNotificationRecord,
  WorkflowRunDetail,
  WorkflowRunRecord,
  WorkflowStatus,
  WorkflowSummary,
} from './types';

function asPayload(res: unknown): Record<string, unknown> {
  return typeof res === 'object' && res !== null ? (res as Record<string, unknown>) : {};
}

export function useWorkflowStudio() {
  const transport = useTransport();

  const [workflows, setWorkflows] = useState<WorkflowSummary[]>([]);
  const [metrics, setMetrics] = useState<WorkflowMetricsSnapshot | null>(null);
  const [notifications, setNotifications] = useState<WorkflowNotificationRecord[]>([]);
  const [pendingApprovals, setPendingApprovals] = useState<WorkflowApprovalRecord[]>([]);
  const [builtinNodes, setBuiltinNodes] = useState<NodeTypeContract[]>([]);
  const [customNodes, setCustomNodes] = useState<NodeTypeContract[]>([]);
  const [runs, setRuns] = useState<WorkflowRunRecord[]>([]);
  const [activeInterviews, setActiveInterviews] = useState<InterviewSessionRecord[]>([]);

  const [selectedDetail, setSelectedDetail] = useState<WorkflowDetail | null>(null);
  const [selectedRunDetail, setSelectedRunDetail] = useState<WorkflowRunDetail | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isConnected, setIsConnected] = useState<boolean>(() => transport.system.isReady());
  const detailFetchSeqRef = useRef(0);
  const runFetchSeqRef = useRef(0);
  const [generationProgress, setGenerationProgress] =
    useState<WorkflowGenerationProgressEvent | null>(null);

  const callWf = useCallback(
    async (msg: Record<string, unknown>, timeoutMs = 45000): Promise<Record<string, unknown>> => {
      setError(null);
      const res = await transport.invoke(msg as ClientMessage, { timeoutMs });
      return asPayload(res);
    },
    [transport],
  );

  const refreshAll = useCallback(async () => {
    setIsLoading(true);
    try {
      const [listRes, libRes, runsRes, appRes, ivRes] = await Promise.all([
        callWf({ type: 'workflow_list' }),
        callWf({ type: 'workflow_node_library' }),
        callWf({ type: 'workflow_run_list', limit: 60 }),
        callWf({ type: 'workflow_approval_list' }),
        callWf({ type: 'workflow_ai_interview_list', limit: 5 }).catch(() => ({ interviews: [] })),
      ]);
      setWorkflows((listRes.workflows as WorkflowSummary[]) || []);
      setMetrics((listRes.metrics as WorkflowMetricsSnapshot) || null);
      setNotifications((listRes.notifications as WorkflowNotificationRecord[]) || []);
      setBuiltinNodes((libRes.builtin_nodes as NodeTypeContract[]) || []);
      setCustomNodes((libRes.custom_nodes as NodeTypeContract[]) || []);
      setRuns((runsRes.runs as WorkflowRunRecord[]) || []);
      setPendingApprovals((appRes.approvals as WorkflowApprovalRecord[]) || []);
      setActiveInterviews((ivRes.interviews as InterviewSessionRecord[]) || []);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setIsLoading(false);
    }
  }, [callWf]);

  const loadWorkflowDetail = useCallback(
    async (workflowId: string): Promise<WorkflowDetail | null> => {
      const seq = ++detailFetchSeqRef.current;
      try {
        const res = await callWf({ type: 'workflow_get', workflow_id: workflowId });
        const detail = (res.detail as WorkflowDetail) || null;
        if (seq === detailFetchSeqRef.current) {
          setSelectedDetail(detail);
        }
        return detail;
      } catch (err) {
        if (seq === detailFetchSeqRef.current) {
          setError(err instanceof Error ? err.message : String(err));
        }
        return null;
      }
    },
    [callWf],
  );

  const loadRunDetail = useCallback(
    async (runId: string): Promise<WorkflowRunDetail | null> => {
      const seq = ++runFetchSeqRef.current;
      try {
        const res = await callWf({ type: 'workflow_run_get', run_id: runId });
        const detail = (res.detail as WorkflowRunDetail) || null;
        if (seq === runFetchSeqRef.current) {
          setSelectedRunDetail(detail);
        }
        return detail;
      } catch (err) {
        if (seq === runFetchSeqRef.current) {
          setError(err instanceof Error ? err.message : String(err));
        }
        return null;
      }
    },
    [callWf],
  );

  // Live reactive listener + reconnect reconciliation for background runs, step progress, approvals & notifications
  useEffect(() => {
    const initTimer = window.setTimeout(() => {
      if (transport.system.isReady()) {
        void refreshAll();
      }
    }, 0);
    const unsubStatus = transport.subscribeConnectionState((snap) => {
      setIsConnected(snap.status === 'CONNECTED');
    });
    const unsubConnected = transport.onConnected(() => {
      void refreshAll();
    });
    const unsubscribe = transport.subscribeAny((raw) => {
      const msg = raw as Record<string, unknown>;
      const t = String(msg.type || '');
      if (t === 'workflow_run_updated') {
        const updatedRun = msg.run as WorkflowRunRecord | undefined;
        if (updatedRun) {
          setRuns((prev) => {
            const others = prev.filter((r) => r.id !== updatedRun.id);
            return [updatedRun, ...others].slice(0, 60);
          });
          setSelectedRunDetail((cur) => {
            if (cur && cur.run.id === updatedRun.id) {
              void loadRunDetail(updatedRun.id);
            }
            return cur;
          });
        }
        void callWf({ type: 'workflow_list' })
          .then((res) => {
            setWorkflows((res.workflows as WorkflowSummary[]) || []);
            setMetrics((res.metrics as WorkflowMetricsSnapshot) || null);
          })
          .catch(() => {});
      } else if (t === 'workflow_step_updated') {
        const runId = String(msg.run_id || '');
        setSelectedRunDetail((cur) => {
          if (cur && cur.run.id === runId) {
            void loadRunDetail(runId);
          }
          return cur;
        });
        if (String(msg.status || '') === 'waiting_approval') {
          void callWf({ type: 'workflow_approval_list' })
            .then((res) => setPendingApprovals((res.approvals as WorkflowApprovalRecord[]) || []))
            .catch(() => {});
        }
      } else if (t === 'workflow_approval_resolved') {
        void callWf({ type: 'workflow_approval_list' })
          .then((res) => setPendingApprovals((res.approvals as WorkflowApprovalRecord[]) || []))
          .catch(() => {});
      } else if (t === 'workflow_notification') {
        const note = msg.notification as WorkflowNotificationRecord | undefined;
        if (note) {
          setNotifications((prev) => [note, ...prev.filter((n) => n.id !== note.id)].slice(0, 50));
        }
      } else if (t === 'workflow_ai_generate_progress') {
        const prog = msg as unknown as WorkflowGenerationProgressEvent;
        if (typeof prog.request_id === 'string' && typeof prog.seq === 'number') {
          setGenerationProgress((prev) => {
            if (prev && prev.request_id === prog.request_id && prog.seq <= prev.seq) {
              return prev;
            }
            return prog;
          });
        }
      }
    });
    return () => {
      window.clearTimeout(initTimer);
      unsubStatus();
      unsubConnected();
      unsubscribe();
    };
  }, [callWf, loadRunDetail, refreshAll, transport]);

  const createWorkflow = useCallback(
    async (name: string, description: string, definition?: WorkflowDefinition): Promise<WorkflowDetail> => {
      const res = await callWf({ type: 'workflow_create', name, description, definition });
      const detail = res.detail as WorkflowDetail;
      setSelectedDetail(detail);
      await refreshAll();
      return detail;
    },
    [callWf, refreshAll],
  );

  const saveVersion = useCallback(
    async (
      workflowId: string,
      definition: WorkflowDefinition,
      options?: { changeSummary?: string; autoLayout?: boolean; activate?: boolean },
    ): Promise<{ detail: WorkflowDetail; validation: ValidationReport }> => {
      const res = await callWf({
        type: 'workflow_save_version',
        workflow_id: workflowId,
        definition,
        change_summary: options?.changeSummary || 'Edição no construtor visual',
        auto_layout: options?.autoLayout ?? false,
        activate: options?.activate ?? false,
      });
      const detail = res.detail as WorkflowDetail;
      const validation = res.validation as ValidationReport;
      setSelectedDetail(detail);
      await refreshAll();
      return { detail, validation };
    },
    [callWf, refreshAll],
  );

  const validateDefinition = useCallback(
    async (definition: WorkflowDefinition): Promise<ValidationReport> => {
      const res = await callWf({ type: 'workflow_validate', definition });
      return res.validation as ValidationReport;
    },
    [callWf],
  );

  const autoLayoutDefinition = useCallback(
    async (definition: WorkflowDefinition): Promise<{ definition: WorkflowDefinition; validation: ValidationReport }> => {
      const res = await callWf({ type: 'workflow_auto_layout', definition });
      return {
        definition: res.definition as WorkflowDefinition,
        validation: res.validation as ValidationReport,
      };
    },
    [callWf],
  );

  const setWorkflowStatus = useCallback(
    async (workflowId: string, status: WorkflowStatus) => {
      const res = await callWf({ type: 'workflow_set_status', workflow_id: workflowId, status });
      const detail = res.detail as WorkflowDetail | undefined;
      if (detail) setSelectedDetail(detail);
      await refreshAll();
    },
    [callWf, refreshAll],
  );

  const duplicateWorkflow = useCallback(
    async (workflowId: string) => {
      await callWf({ type: 'workflow_duplicate', workflow_id: workflowId });
      await refreshAll();
    },
    [callWf, refreshAll],
  );

  const deleteWorkflow = useCallback(
    async (workflowId: string) => {
      await callWf({ type: 'workflow_delete', workflow_id: workflowId });
      setSelectedDetail((cur) => (cur?.workflow.id === workflowId ? null : cur));
      await refreshAll();
    },
    [callWf, refreshAll],
  );

  const startRun = useCallback(
    async (workflowId: string, mode: 'live' | 'test', payload: Record<string, unknown> = {}) => {
      const res = await callWf({ type: 'workflow_run_start', workflow_id: workflowId, mode, payload });
      const run = res.run as WorkflowRunRecord;
      await loadRunDetail(run.id);
      await refreshAll();
      return run;
    },
    [callWf, loadRunDetail, refreshAll],
  );

  const controlRun = useCallback(
    async (runId: string, action: 'pause' | 'resume' | 'cancel') => {
      const type =
        action === 'pause'
          ? 'workflow_run_pause'
          : action === 'resume'
          ? 'workflow_run_resume'
          : 'workflow_run_cancel';
      await callWf({ type, run_id: runId });
      await loadRunDetail(runId);
      await refreshAll();
    },
    [callWf, loadRunDetail, refreshAll],
  );

  const resolveApproval = useCallback(
    async (permissionRequestId: string, approved: boolean, note?: string) => {
      await callWf({
        type: 'workflow_approval_resolve',
        permission_request_id: permissionRequestId,
        approved,
        note,
      });
      await refreshAll();
      if (selectedRunDetail) {
        await loadRunDetail(selectedRunDetail.run.id);
      }
    },
    [callWf, loadRunDetail, refreshAll, selectedRunDetail],
  );

  const markNotificationRead = useCallback(
    async (notificationId: string) => {
      const res = await callWf({ type: 'workflow_notification_read', notification_id: notificationId });
      setNotifications((res.notifications as WorkflowNotificationRecord[]) || []);
    },
    [callWf],
  );

  // ── AI CAPABILITIES ──────────────────────────────────────────────────────
  const startInterview = useCallback(
    async (name: string, description: string, workflowId?: string): Promise<InterviewSessionRecord> => {
      const res = await callWf(
        { type: 'workflow_ai_interview_start', name, description, workflow_id: workflowId },
        120000,
      );
      return res.interview as InterviewSessionRecord;
    },
    [callWf],
  );

  const answerInterview = useCallback(
    async (
      interviewId: string,
      answer: unknown,
      questionId?: string,
      idempotencyKey?: string,
    ): Promise<InterviewSessionRecord> => {
      const res = await callWf(
        {
          type: 'workflow_ai_interview_answer',
          interview_id: interviewId,
          question_id: questionId,
          idempotency_key: idempotencyKey,
          answer,
        },
        120000,
      );
      return res.interview as InterviewSessionRecord;
    },
    [callWf],
  );

  const getInterview = useCallback(
    async (interviewId: string): Promise<InterviewSessionRecord> => {
      const res = await callWf({ type: 'workflow_ai_interview_get', interview_id: interviewId });
      return res.interview as InterviewSessionRecord;
    },
    [callWf],
  );

  const listActiveInterviews = useCallback(async (): Promise<InterviewSessionRecord[]> => {
    const res = await callWf({ type: 'workflow_ai_interview_list', limit: 5 });
    const list = (res.interviews as InterviewSessionRecord[]) || [];
    setActiveInterviews(list);
    return list;
  }, [callWf]);

  const backInterview = useCallback(
    async (interviewId: string): Promise<InterviewSessionRecord> => {
      const res = await callWf({ type: 'workflow_ai_interview_back', interview_id: interviewId });
      return res.interview as InterviewSessionRecord;
    },
    [callWf],
  );

  const generateFromInterview = useCallback(
    async (
      interviewId: string,
      options?: { signal?: AbortSignal; requestId?: string },
    ): Promise<WorkflowDetail> => {
      const requestId =
        options?.requestId ?? createTransportRequestId('workflow_ai_generate');
      setError(null);
      setGenerationProgress(null);

      const resPayload = await transport.invoke<ServerMessage>(
        {
          type: 'workflow_ai_generate',
          interview_id: interviewId,
          request_id: requestId,
        } as unknown as ClientMessage,
        {
          requestId,
          timeoutMs: 180000,
          signal: options?.signal,
          matchResponse: (msg, corrId) => {
            const rec = asPayload(msg);
            const t = String(rec.type || '');
            if (t === 'workflow_ai_generate_progress') {
              return { kind: 'ignore' };
            }
            if (t === 'workflow_ai_generated') {
              return { kind: 'resolve', value: msg };
            }
            if (t === 'workflow_ai_generate_cancelled') {
              return {
                kind: 'reject',
                error: new TransportError(
                  'ABORTED',
                  String(rec.message || 'Geração do workflow cancelada pelo utilizador.'),
                  { requestId: corrId },
                ),
              };
            }
            if (t === 'workflow_ai_generate_failed' || t === 'system') {
              const codeStr = typeof rec.code === 'string' && rec.code ? `[${rec.code}] ` : '';
              const text = String(
                rec.message || rec.content || rec.error || 'Falha ao gerar workflow.',
              );
              return {
                kind: 'reject',
                error: new TransportError('REMOTE_ERROR', `${codeStr}${text}`, {
                  requestId: corrId,
                }),
              };
            }
            return { kind: 'ignore' };
          },
        },
      );

      const res = asPayload(resPayload);
      const detail = res.detail as WorkflowDetail;
      setSelectedDetail(detail);
      await refreshAll();
      return detail;
    },
    [refreshAll, transport],
  );

  const cancelWorkflowGeneration = useCallback(
    async (requestId: string, reason = 'user_cancelled'): Promise<boolean> => {
      if (!requestId) {
        return false;
      }
      if (transport.system.cancelRequest) {
        return transport.system.cancelRequest(requestId, reason);
      }
      return false;
    },
    [transport],
  );

  const previewNlModify = useCallback(
    async (workflowId: string, instruction: string, currentDef: WorkflowDefinition): Promise<WorkflowDiffPreview> => {
      const res = await callWf(
        {
          type: 'workflow_ai_modify_preview',
          workflow_id: workflowId,
          instruction,
          current_definition: currentDef,
        },
        180000,
      );
      return res.preview as WorkflowDiffPreview;
    },
    [callWf],
  );

  const applyNlModify = useCallback(
    async (workflowId: string, preview: WorkflowDiffPreview): Promise<WorkflowDetail> => {
      const res = await callWf({
        type: 'workflow_ai_modify_apply',
        workflow_id: workflowId,
        proposed_definition: preview.proposed_definition,
        change_summary: preview.change_summary,
      });
      const detail = res.detail as WorkflowDetail;
      setSelectedDetail(detail);
      await refreshAll();
      return detail;
    },
    [callWf, refreshAll],
  );

  const proposeCustomNode = useCallback(
    async (capabilityDescription: string): Promise<{
      proposal: CustomNodeProposal;
      similarCandidates: Array<NodeTypeContract & { score: number }>;
    }> => {
      const res = await callWf(
        { type: 'workflow_ai_propose_node', capability_description: capabilityDescription },
        135000,
      );
      return {
        proposal: res.proposal as CustomNodeProposal,
        similarCandidates: (res.similar_candidates as Array<NodeTypeContract & { score: number }>) || [],
      };
    },
    [callWf],
  );

  const registerCustomNode = useCallback(
    async (contract: NodeTypeContract) => {
      const res = await callWf({ type: 'workflow_custom_node_register', contract });
      setBuiltinNodes((res.builtin_nodes as NodeTypeContract[]) || []);
      setCustomNodes((res.custom_nodes as NodeTypeContract[]) || []);
    },
    [callWf],
  );

  return {
    workflows,
    metrics,
    notifications,
    pendingApprovals,
    builtinNodes,
    customNodes,
    allContracts: [...builtinNodes, ...customNodes],
    runs,
    selectedDetail,
    selectedRunDetail,
    isLoading,
    isConnected,
    error,
    setError,
    setSelectedDetail,
    setSelectedRunDetail,
    refreshAll,
    loadWorkflowDetail,
    loadRunDetail,
    createWorkflow,
    saveVersion,
    validateDefinition,
    autoLayoutDefinition,
    setWorkflowStatus,
    duplicateWorkflow,
    deleteWorkflow,
    startRun,
    controlRun,
    resolveApproval,
    markNotificationRead,
    startInterview,
    answerInterview,
    backInterview,
    getInterview,
    listActiveInterviews,
    activeInterviews,
    generationProgress,
    generateFromInterview,
    cancelWorkflowGeneration,
    previewNlModify,
    applyNlModify,
    proposeCustomNode,
    registerCustomNode,
  };
}
