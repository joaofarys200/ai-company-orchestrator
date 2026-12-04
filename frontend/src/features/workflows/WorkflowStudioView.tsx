import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Bell,
  CheckCircle2,
  Copy,
  Edit3,
  FlaskConical,
  LayoutGrid,
  Loader2,
  Pause,
  Play,
  Plus,
  Power,
  PowerOff,
  Save,
  Sparkles,
  Trash2,
  Workflow as WorkflowIcon,
} from 'lucide-react';
import { workspaceNavStore } from '../workspace/workspaceNavStore';
import { useWorkflowStudio } from './useWorkflowStudio';
import { NodeLibrarySidebar } from './NodeLibrarySidebar';
import { WorkflowCanvas } from './WorkflowCanvas';
import { NodeInspectorPanel } from './NodeInspectorPanel';
import { NewWorkflowModal } from './NewWorkflowModal';
import { NlModifyModal } from './NlModifyModal';
import { CustomNodeProposalModal } from './CustomNodeProposalModal';
import { WorkflowMonitorView } from './WorkflowMonitorView';
import type {
  NodeTypeContract,
  ValidationReport,
  WorkflowDefinition,
  WorkflowNodeDef,
  WorkflowStatus,
} from './types';

type StudioSection = 'library' | 'builder' | 'monitor';

const WF_STATUS_BADGE: Record<WorkflowStatus, { label: string; cls: string }> = {
  draft: { label: 'Rascunho', cls: 'border-slate-700 bg-slate-800/70 text-slate-300' },
  active: { label: 'Ativo', cls: 'border-emerald-400/40 bg-emerald-500/15 text-emerald-300' },
  paused: { label: 'Pausado', cls: 'border-amber-400/40 bg-amber-500/15 text-amber-200' },
  disabled: { label: 'Desativado', cls: 'border-slate-700 bg-slate-900 text-slate-400' },
};

export const WorkflowStudioView: React.FC = () => {
  const studio = useWorkflowStudio();
  const initialNav = useMemo(() => workspaceNavStore.getSnapshot(), []);
  const [section, setSection] = useState<StudioSection>(initialNav.workflowSection || 'library');
  const [newModalOpen, setNewModalOpen] = useState(false);
  const [nlModifyOpen, setNlModifyOpen] = useState(false);
  const [customNodeModalOpen, setCustomNodeModalOpen] = useState(false);
  const [notificationsOpen, setNotificationsOpen] = useState(false);

  const [draftDef, setDraftDef] = useState<WorkflowDefinition>(() =>
    initialNav.workflowDraft?.definition ?? {
      nodes: [],
      edges: [],
      variables: {},
    }
  );
  const [dirty, setDirty] = useState<boolean>(() => Boolean(initialNav.workflowDraft?.dirty));
  const [validation, setValidation] = useState<ValidationReport | null>(null);
  const [selectedNodeKey, setSelectedNodeKey] = useState<string | null>(initialNav.workflowSelectedNodeKey);
  const [selectedEdgeIdx, setSelectedEdgeIdx] = useState<number | null>(null);
  const [actionBusy, setActionBusy] = useState(false);
  const actionInFlightRef = useRef(false);
  const restoredSelectedRef = useRef(false);

  useEffect(() => {
    workspaceNavStore.setWorkflowStudioState({
      workflowSection: section,
      workflowSelectedNodeKey: selectedNodeKey,
      workflowSelectedId: studio.selectedDetail?.workflow.id ?? initialNav.workflowSelectedId,
      workflowDraft: studio.selectedDetail?.workflow.id
        ? {
            workflowId: studio.selectedDetail.workflow.id,
            definition: draftDef,
            dirty,
          }
        : initialNav.workflowDraft,
    });
  }, [section, selectedNodeKey, studio.selectedDetail?.workflow.id, draftDef, dirty, initialNav.workflowSelectedId, initialNav.workflowDraft]);

  useEffect(() => {
    if (restoredSelectedRef.current) return;
    restoredSelectedRef.current = true;
    const savedId = initialNav.workflowSelectedId;
    if (savedId && !studio.selectedDetail && studio.isConnected) {
      void studio.loadWorkflowDetail(savedId).then((detail) => {
        if (detail && !initialNav.workflowDraft?.dirty && detail.current_version) {
          setDraftDef(detail.current_version.definition);
          setValidation(detail.current_version.validation_report || null);
          setDirty(false);
          void studio
            .validateDefinition(detail.current_version.definition)
            .then(setValidation)
            .catch(() => {});
        }
      });
    }
  }, [initialNav.workflowDraft?.dirty, initialNav.workflowSelectedId, studio]);

  const contractsMap = useMemo(() => {
    const m: Record<string, NodeTypeContract> = {};
    for (const c of studio.allContracts) {
      m[c.type_id] = c;
    }
    return m;
  }, [studio.allContracts]);

  const syncDraftFromDetail = (detail: typeof studio.selectedDetail) => {
    if (detail?.current_version) {
      setDraftDef(detail.current_version.definition);
      setValidation(detail.current_version.validation_report || null);
      setDirty(false);
      setSelectedNodeKey(null);
      setSelectedEdgeIdx(null);
    }
  };

  const unreadCount = useMemo(
    () => studio.notifications.filter((n) => !n.read).length,
    [studio.notifications],
  );

  const handleOpenInBuilder = async (workflowId: string) => {
    const detail = await studio.loadWorkflowDetail(workflowId);
    syncDraftFromDetail(detail);
    setSection('builder');
    if (detail?.current_version) {
      void studio
        .validateDefinition(detail.current_version.definition)
        .then(setValidation)
        .catch(() => {});
    }
  };

  const handleAddNodeToCanvas = (nodeType: string, customX?: number, customY?: number) => {
    const contract = contractsMap[nodeType];
    const baseKey = nodeType.split('.').pop() || 'node';
    let idx = draftDef.nodes.length + 1;
    let key = `${baseKey}_${idx}`;
    while (draftDef.nodes.some((n) => n.node_key === key)) {
      idx += 1;
      key = `${baseKey}_${idx}`;
    }

    const defaultCfg: Record<string, unknown> = {};
    if (contract) {
      for (const p of contract.params) {
        if (p.default_value !== undefined && p.default_value !== null) {
          defaultCfg[p.key] = p.default_value;
        }
      }
    }

    const newNode: WorkflowNodeDef = {
      node_key: key,
      node_type: nodeType,
      category: contract?.category || 'custom',
      label: contract?.name || nodeType,
      description: contract?.description || '',
      config: defaultCfg,
      pos_x: customX ?? 160 + (draftDef.nodes.length % 4) * 280,
      pos_y: customY ?? 140 + Math.floor(draftDef.nodes.length / 4) * 150,
      timeout_secs: null,
      retry_max: 0,
      retry_backoff_ms: 1000,
    };

    const nextDef: WorkflowDefinition = {
      ...draftDef,
      nodes: [...draftDef.nodes, newNode],
    };
    setDraftDef(nextDef);
    setSelectedNodeKey(key);
    setSelectedEdgeIdx(null);
    setDirty(true);
    void studio.validateDefinition(nextDef).then(setValidation).catch(() => {});
  };

  const handleMoveNode = (nodeKey: string, x: number, y: number) => {
    setDraftDef((prev) => ({
      ...prev,
      nodes: prev.nodes.map((n) => (n.node_key === nodeKey ? { ...n, pos_x: x, pos_y: y } : n)),
    }));
    setDirty(true);
  };

  const handleConnectPorts = (sourceKey: string, sourcePort: string, targetKey: string, targetPort: string) => {
    if (sourceKey === targetKey) return;
    if (
      draftDef.edges.some(
        (e) =>
          e.source_node_key === sourceKey &&
          e.source_port === sourcePort &&
          e.target_node_key === targetKey &&
          e.target_port === targetPort,
      )
    ) {
      return;
    }
    const nextDef: WorkflowDefinition = {
      ...draftDef,
      edges: [
        ...draftDef.edges,
        {
          source_node_key: sourceKey,
          source_port: sourcePort,
          target_node_key: targetKey,
          target_port: targetPort,
          condition_label: sourcePort === 'out' ? null : sourcePort,
        },
      ],
    };
    setDraftDef(nextDef);
    setDirty(true);
    void studio.validateDefinition(nextDef).then(setValidation).catch(() => {});
  };

  const handleDeleteEdge = (edgeIdx: number) => {
    const nextDef: WorkflowDefinition = {
      ...draftDef,
      edges: draftDef.edges.filter((_, idx) => idx !== edgeIdx),
    };
    setDraftDef(nextDef);
    setSelectedEdgeIdx(null);
    setDirty(true);
    void studio.validateDefinition(nextDef).then(setValidation).catch(() => {});
  };

  const handleDeleteNode = (nodeKey: string) => {
    const nextDef: WorkflowDefinition = {
      ...draftDef,
      nodes: draftDef.nodes.filter((n) => n.node_key !== nodeKey),
      edges: draftDef.edges.filter((e) => e.source_node_key !== nodeKey && e.target_node_key !== nodeKey),
    };
    setDraftDef(nextDef);
    setSelectedNodeKey(null);
    setDirty(true);
    void studio.validateDefinition(nextDef).then(setValidation).catch(() => {});
  };

  const handleUpdateNode = (updated: WorkflowNodeDef) => {
    const nextDef: WorkflowDefinition = {
      ...draftDef,
      nodes: draftDef.nodes.map((n) => (n.node_key === updated.node_key ? updated : n)),
    };
    setDraftDef(nextDef);
    setDirty(true);
  };

  const handleSaveVersion = async () => {
    if (!studio.selectedDetail || actionInFlightRef.current || actionBusy) return;
    if (!studio.isConnected) {
      studio.setError('Sem ligação ativa ao servidor JARVIS para guardar versão.');
      return;
    }
    actionInFlightRef.current = true;
    setActionBusy(true);
    try {
      const res = await studio.saveVersion(studio.selectedDetail.workflow.id, draftDef);
      setValidation(res.validation);
      setDirty(false);
    } catch (err) {
      studio.setError(err instanceof Error ? err.message : String(err));
    } finally {
      actionInFlightRef.current = false;
      setActionBusy(false);
    }
  };

  const handleValidateNow = async () => {
    if (actionInFlightRef.current || actionBusy) return;
    actionInFlightRef.current = true;
    setActionBusy(true);
    try {
      const rep = await studio.validateDefinition(draftDef);
      setValidation(rep);
    } catch (err) {
      studio.setError(err instanceof Error ? err.message : String(err));
    } finally {
      actionInFlightRef.current = false;
      setActionBusy(false);
    }
  };

  const handleAutoLayout = async () => {
    if (actionInFlightRef.current || actionBusy) return;
    actionInFlightRef.current = true;
    setActionBusy(true);
    try {
      const res = await studio.autoLayoutDefinition(draftDef);
      setDraftDef(res.definition);
      setValidation(res.validation);
      setDirty(true);
    } catch (err) {
      studio.setError(err instanceof Error ? err.message : String(err));
    } finally {
      actionInFlightRef.current = false;
      setActionBusy(false);
    }
  };

  const handleRunWorkflow = async (mode: 'live' | 'test') => {
    if (!studio.selectedDetail || actionInFlightRef.current || actionBusy) return;
    if (!studio.isConnected) {
      studio.setError('Sem ligação ativa ao runtime JARVIS para iniciar execução.');
      return;
    }
    if (draftDef.nodes.length === 0) {
      studio.setError('Adiciona pelo menos um nó antes de executar o Workflow.');
      return;
    }
    if (validation && !validation.valid) {
      studio.setError(
        `Corrige os erros de validação antes de executar: ${validation.errors.map((e) => e.message).join('; ')}`
      );
      return;
    }
    actionInFlightRef.current = true;
    setActionBusy(true);
    try {
      if (dirty) {
        const saved = await studio.saveVersion(studio.selectedDetail.workflow.id, draftDef);
        setValidation(saved.validation);
        if (!saved.validation.valid) {
          studio.setError('Versão guardada com erros de validação. Execução não iniciada.');
          return;
        }
        setDirty(false);
      }
      await studio.startRun(studio.selectedDetail.workflow.id, mode);
      setSection('monitor');
    } catch (err) {
      studio.setError(err instanceof Error ? err.message : String(err));
    } finally {
      actionInFlightRef.current = false;
      setActionBusy(false);
    }
  };

  const handleActivateToggle = async () => {
    if (!studio.selectedDetail || actionInFlightRef.current || actionBusy) return;
    if (!studio.isConnected) {
      studio.setError('Sem ligação ativa ao servidor JARVIS para alterar estado do Workflow.');
      return;
    }
    const wf = studio.selectedDetail.workflow;
    actionInFlightRef.current = true;
    setActionBusy(true);
    try {
      if (dirty) {
        await studio.saveVersion(wf.id, draftDef);
        setDirty(false);
      }
      const nextStatus: WorkflowStatus = wf.status === 'active' ? 'paused' : 'active';
      await studio.setWorkflowStatus(wf.id, nextStatus);
    } catch (err) {
      studio.setError(err instanceof Error ? err.message : String(err));
    } finally {
      actionInFlightRef.current = false;
      setActionBusy(false);
    }
  };

  const selectedNode = useMemo(
    () => draftDef.nodes.find((n) => n.node_key === selectedNodeKey) || null,
    [draftDef.nodes, selectedNodeKey],
  );

  return (
    <div data-testid="workflow-studio-view" className="flex h-full w-full flex-col overflow-hidden bg-[#080c12] text-slate-200">
      {/* Top Studio Bar */}
      <header className="flex h-10.5 shrink-0 items-center justify-between gap-3 border-b border-slate-800/80 bg-[#0b111a] px-4">
        <div className="flex items-center gap-4">
          <div className="flex items-center gap-2">
            <WorkflowIcon className="h-4 w-4 text-sky-400" />
            <span className="text-xs font-semibold text-white">Workflow Studio</span>
          </div>

          <nav className="flex items-center gap-1 rounded-lg border border-slate-800 bg-[#0f1722] p-0.5 text-[11px]">
            {[
              { id: 'library' as const, label: 'Workflows', icon: LayoutGrid },
              { id: 'builder' as const, label: 'Construtor Visual', icon: Edit3, disabled: !studio.selectedDetail },
              { id: 'monitor' as const, label: `Execuções & Monitor (${studio.runs.length})`, icon: Activity },
            ].map((item) => {
              const Icon = item.icon;
              return (
                <button
                  key={item.id}
                  type="button"
                  disabled={item.disabled}
                  onClick={() => setSection(item.id)}
                  className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 font-medium transition cursor-pointer disabled:opacity-35 disabled:cursor-not-allowed ${
                    section === item.id ? 'bg-sky-500/20 text-sky-200' : 'text-slate-400 hover:text-white'
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" />
                  <span>{item.label}</span>
                </button>
              );
            })}
          </nav>
        </div>

        <div className="flex items-center gap-2">
          {/* Approvals Counter Pill */}
          {studio.pendingApprovals.length > 0 && (
            <button
              type="button"
              onClick={() => setSection('monitor')}
              className="inline-flex items-center gap-1.5 rounded-lg border border-amber-400/40 bg-amber-500/15 px-2.5 py-1 text-[11px] font-semibold text-amber-200 hover:bg-amber-500/25 cursor-pointer"
            >
              <span>{studio.pendingApprovals.length} Aprovação(ões)</span>
            </button>
          )}

          {/* Notifications Bell */}
          <div className="relative">
            <button
              type="button"
              onClick={() => setNotificationsOpen((v) => !v)}
              className="relative flex h-8 w-8 items-center justify-center rounded-lg border border-slate-800 bg-[#0f1722] text-slate-300 hover:border-slate-700 hover:text-white cursor-pointer"
              title="Notificações de Workflows"
            >
              <Bell className="h-4 w-4" />
              {unreadCount > 0 && (
                <span className="absolute -right-1 -top-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-sky-500 px-1 text-[9px] font-bold text-slate-950">
                  {unreadCount}
                </span>
              )}
            </button>
            {notificationsOpen && (
              <div className="absolute right-0 top-10 z-50 w-80 rounded-xl border border-slate-700 bg-[#0b111a] p-3 shadow-2xl">
                <div className="mb-2 text-xs font-semibold text-white">Notificações</div>
                <div className="max-h-64 overflow-y-auto space-y-2">
                  {studio.notifications.length === 0 ? (
                    <div className="text-[11px] text-slate-500">Sem notificações.</div>
                  ) : (
                    studio.notifications.map((n) => (
                      <div
                        key={n.id}
                        onClick={() => studio.markNotificationRead(n.id)}
                        className={`rounded-lg border p-2 text-[11px] cursor-pointer ${
                          n.read
                            ? 'border-slate-800 bg-[#080c12] text-slate-400'
                            : 'border-sky-400/35 bg-sky-500/10 text-slate-200'
                        }`}
                      >
                        <div className="font-semibold">{n.title}</div>
                        <div className="mt-0.5 text-slate-400">{n.body}</div>
                      </div>
                    ))
                  )}
                </div>
              </div>
            )}
          </div>

          <button
            type="button"
            data-testid="new-workflow-button"
            onClick={() => setNewModalOpen(true)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-sky-400/45 bg-sky-500/20 px-3 py-1.5 text-xs font-semibold text-sky-100 hover:bg-sky-500/30 cursor-pointer"
          >
            <Plus className="h-3.5 w-3.5" />
            <span>Novo Workflow</span>
          </button>
        </div>
      </header>

      {/* Disconnected / Sync Status Strip */}
      {!studio.isConnected && (
        <div
          data-testid="workflow-studio-offline-banner"
          className="flex items-center justify-between border-b border-amber-500/35 bg-amber-950/30 px-4 py-2 text-xs text-amber-200"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
            <span>
              Sem ligação ativa ao runtime JARVIS — execuções e gravações requerem ligação restabelecida.
            </span>
          </div>
        </div>
      )}

      {/* Error Strip */}
      {studio.error && (
        <div className="flex items-center justify-between border-b border-rose-500/35 bg-rose-950/35 px-4 py-2 text-xs text-rose-200">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0 text-rose-400" />
            <span>{studio.error}</span>
          </div>
          <button
            type="button"
            onClick={() => studio.setError(null)}
            className="text-[11px] text-rose-300 underline cursor-pointer"
          >
            Dispensar
          </button>
        </div>
      )}

      {/* SECTION 1: LIBRARY HUB */}
      {section === 'library' && (
        <div className="flex-1 overflow-y-auto p-6">
          <div className="mx-auto max-w-6xl space-y-6">
            {/* Metrics Summary Row */}
            {studio.metrics && (
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                {[
                  { label: 'Total de Workflows', val: studio.metrics.total_workflows, tone: 'text-white' },
                  { label: 'Ativos Automáticos', val: studio.metrics.active_workflows, tone: 'text-emerald-300' },
                  { label: 'Execuções Ativas', val: studio.metrics.running_runs, tone: 'text-sky-300' },
                  { label: 'Aguarda Aprovação', val: studio.metrics.waiting_approval_runs, tone: 'text-amber-300' },
                ].map((m) => (
                  <div key={m.label} className="rounded-xl border border-slate-800/80 bg-[#0b111a] p-3.5">
                    <div className="text-[11px] text-slate-400">{m.label}</div>
                    <div className={`mt-1 text-xl font-bold ${m.tone}`}>{m.val}</div>
                  </div>
                ))}
              </div>
            )}

            {studio.isLoading && studio.workflows.length === 0 ? (
              <div className="flex items-center justify-center py-16 text-xs text-slate-400">
                <Loader2 className="mr-2 h-4 w-4 animate-spin text-sky-400" />
                A carregar Workflows...
              </div>
            ) : studio.workflows.length === 0 ? (
              <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-800 bg-[#0b111a]/60 py-16 text-center">
                <WorkflowIcon className="h-10 w-10 text-sky-400/70" />
                <h2 className="mt-3 text-sm font-semibold text-white">Ainda não tens Workflows configurados</h2>
                <p className="mt-1 max-w-md text-xs text-slate-400">
                  Descreve em linguagem natural o processo que pretendes automatizar — o JARVIS entrevista-te para esclarecer requisitos e constrói o grafo visual real.
                </p>
                <button
                  type="button"
                  onClick={() => setNewModalOpen(true)}
                  className="mt-5 inline-flex items-center gap-2 rounded-lg border border-sky-400/45 bg-sky-500/20 px-4 py-2 text-xs font-semibold text-sky-100 hover:bg-sky-500/30 cursor-pointer"
                >
                  <Sparkles className="h-3.5 w-3.5 text-sky-300" />
                  <span>Novo Workflow</span>
                </button>
              </div>
            ) : (
              <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-3">
                {studio.workflows.map((wf) => {
                  const badge = WF_STATUS_BADGE[wf.status];
                  return (
                    <article
                      key={wf.id}
                      className="flex flex-col justify-between rounded-xl border border-slate-800/90 bg-[#0b111a] p-4 transition hover:border-slate-700"
                    >
                      <div>
                        <div className="flex items-start justify-between gap-2">
                          <h3 className="text-sm font-semibold text-white">{wf.name}</h3>
                          <span className={`shrink-0 rounded border px-2 py-0.5 text-[10px] font-medium ${badge.cls}`}>
                            {badge.label}
                          </span>
                        </div>
                        <p className="mt-1.5 line-clamp-2 text-xs text-slate-400">
                          {wf.description || 'Sem descrição'}
                        </p>
                        <div className="mt-3 flex flex-wrap items-center gap-2 text-[10px] font-mono text-slate-400">
                          <span>v{wf.latest_version_number}</span>
                          <span>·</span>
                          <span>{wf.node_count} nós</span>
                          {wf.last_run_status && (
                            <>
                              <span>·</span>
                              <span className="text-sky-300">Última exec: {wf.last_run_status}</span>
                            </>
                          )}
                        </div>
                      </div>

                      <div className="mt-4 flex flex-wrap items-center justify-between gap-1.5 border-t border-slate-800/80 pt-3">
                        <button
                          type="button"
                          onClick={() => void handleOpenInBuilder(wf.id)}
                          className="inline-flex items-center gap-1 rounded-md border border-sky-400/35 bg-sky-500/15 px-2.5 py-1 text-[11px] font-medium text-sky-200 hover:bg-sky-500/25 cursor-pointer"
                        >
                          <Edit3 className="h-3 w-3" />
                          <span>Editar</span>
                        </button>

                        <div className="flex items-center gap-1">
                          <button
                            type="button"
                            onClick={() =>
                              void studio
                                .setWorkflowStatus(wf.id, wf.status === 'active' ? 'paused' : 'active')
                                .catch((e) => studio.setError(String(e)))
                            }
                            title={wf.status === 'active' ? 'Pausar / Desativar' : 'Ativar'}
                            className="rounded-md border border-slate-800 bg-[#0f1722] p-1.5 text-slate-300 hover:border-emerald-400/40 hover:text-emerald-200 cursor-pointer"
                          >
                            {wf.status === 'active' ? <PowerOff className="h-3.5 w-3.5 text-amber-300" /> : <Power className="h-3.5 w-3.5 text-emerald-300" />}
                          </button>
                          <button
                            type="button"
                            onClick={() => void studio.duplicateWorkflow(wf.id)}
                            title="Duplicar Workflow"
                            className="rounded-md border border-slate-800 bg-[#0f1722] p-1.5 text-slate-300 hover:border-sky-400/40 hover:text-sky-200 cursor-pointer"
                          >
                            <Copy className="h-3.5 w-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={() => void studio.deleteWorkflow(wf.id).catch((e) => studio.setError(String(e)))}
                            title="Eliminar Workflow"
                            className="rounded-md border border-slate-800 bg-[#0f1722] p-1.5 text-slate-400 hover:border-rose-400/40 hover:text-rose-300 cursor-pointer"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      )}

      {/* SECTION 2: 3-PANE VISUAL BUILDER */}
      {section === 'builder' && studio.selectedDetail && (
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
          {/* Builder Action Toolbar */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 bg-[#0b111a]/80 px-4 py-2">
            <div className="flex items-center gap-2.5 min-w-0">
              <span className="truncate text-xs font-semibold text-white">
                {studio.selectedDetail.workflow.name}
              </span>
              <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-sky-300">
                v{studio.selectedDetail.current_version?.version_number || 1}
              </span>
              <span className={`rounded border px-2 py-0.5 text-[10px] font-medium ${WF_STATUS_BADGE[studio.selectedDetail.workflow.status].cls}`}>
                {WF_STATUS_BADGE[studio.selectedDetail.workflow.status].label}
              </span>
              {dirty && <span className="text-[10px] text-amber-300">· Alterações por guardar</span>}
            </div>

            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                onClick={() => setNlModifyOpen(true)}
                className="inline-flex items-center gap-1 rounded-md border border-indigo-400/40 bg-indigo-500/15 px-2.5 py-1 text-[11px] font-medium text-indigo-200 hover:bg-indigo-500/25 cursor-pointer"
              >
                <Sparkles className="h-3 w-3" />
                <span>Alterar com IA</span>
              </button>

              <button
                type="button"
                onClick={handleValidateNow}
                className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#0f1722] px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-sky-400/40 cursor-pointer"
              >
                <CheckCircle2 className="h-3 w-3 text-sky-400" />
                <span>Validar</span>
              </button>

              <button
                type="button"
                disabled={actionBusy}
                onClick={handleSaveVersion}
                className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#0f1722] px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-sky-400/40 disabled:opacity-45 cursor-pointer"
              >
                <Save className="h-3 w-3" />
                <span>Guardar Versão</span>
              </button>

              <button
                type="button"
                disabled={actionBusy}
                onClick={() => void handleRunWorkflow('test')}
                className="inline-flex items-center gap-1 rounded-md border border-amber-400/40 bg-amber-500/15 px-2.5 py-1 text-[11px] font-medium text-amber-200 hover:bg-amber-500/25 disabled:opacity-45 cursor-pointer"
              >
                <FlaskConical className="h-3 w-3" />
                <span>Testar Workflow</span>
              </button>

              <button
                type="button"
                disabled={actionBusy}
                onClick={() => void handleRunWorkflow('live')}
                className="inline-flex items-center gap-1 rounded-md border border-sky-400/45 bg-sky-500/20 px-2.5 py-1 text-[11px] font-semibold text-sky-100 hover:bg-sky-500/30 disabled:opacity-45 cursor-pointer"
              >
                <Play className="h-3 w-3" />
                <span>Executar</span>
              </button>

              <button
                type="button"
                disabled={actionBusy}
                onClick={handleActivateToggle}
                className={`inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-[11px] font-semibold disabled:opacity-45 cursor-pointer ${
                  studio.selectedDetail.workflow.status === 'active'
                    ? 'border-amber-400/45 bg-amber-500/20 text-amber-100 hover:bg-amber-500/30'
                    : 'border-emerald-400/45 bg-emerald-500/20 text-emerald-100 hover:bg-emerald-500/30'
                }`}
              >
                {studio.selectedDetail.workflow.status === 'active' ? (
                  <>
                    <Pause className="h-3 w-3" />
                    <span>Pausar Workflow</span>
                  </>
                ) : (
                  <>
                    <Power className="h-3 w-3" />
                    <span>Ativar Workflow</span>
                  </>
                )}
              </button>
            </div>
          </div>

          {/* Global Validation Feedback Banner if Errors / Warnings */}
          {validation && (validation.errors.length > 0 || validation.warnings.length > 0) && (
            <div className="flex flex-wrap items-center gap-2 border-b border-slate-800/80 bg-[#0b111a]/95 px-4 py-1.5 text-[11px]">
              {validation.errors.length > 0 && (
                <span className="inline-flex items-center gap-1 text-rose-300">
                  <AlertTriangle className="h-3.5 w-3.5" />
                  <strong>{validation.errors.length} erro(s):</strong> {validation.errors[0].message}
                </span>
              )}
              {validation.warnings.length > 0 && (
                <span className="inline-flex items-center gap-1 text-amber-300">
                  <span>· {validation.warnings.length} aviso(s): {validation.warnings[0].message}</span>
                </span>
              )}
            </div>
          )}

          {/* 3-Pane Builder Body */}
          <div className="flex min-h-0 flex-1 overflow-hidden">
            <NodeLibrarySidebar
              contracts={studio.allContracts}
              onAddNode={(nt) => handleAddNodeToCanvas(nt)}
              onOpenProposeCustomNode={() => setCustomNodeModalOpen(true)}
            />

            <div className="min-w-0 flex-1">
              <WorkflowCanvas
                definition={draftDef}
                contracts={contractsMap}
                selectedNodeKey={selectedNodeKey}
                selectedEdgeIndex={selectedEdgeIdx}
                validationIssues={[
                  ...(validation?.errors || []),
                  ...(validation?.warnings || []),
                ]}
                onSelectNode={(nk) => {
                  setSelectedNodeKey(nk);
                  setSelectedEdgeIdx(null);
                }}
                onSelectEdge={(ei) => {
                  setSelectedEdgeIdx(ei);
                  setSelectedNodeKey(null);
                }}
                onMoveNode={handleMoveNode}
                onConnectPorts={handleConnectPorts}
                onDeleteEdge={handleDeleteEdge}
                onDropNewNode={(nt, x, y) => handleAddNodeToCanvas(nt, x, y)}
                onAutoLayout={handleAutoLayout}
              />
            </div>

            <NodeInspectorPanel
              node={selectedNode}
              edge={
                selectedEdgeIdx !== null && draftDef.edges[selectedEdgeIdx]
                  ? { index: selectedEdgeIdx, def: draftDef.edges[selectedEdgeIdx] }
                  : null
              }
              contract={selectedNode ? contractsMap[selectedNode.node_type] : undefined}
              issues={[
                ...(validation?.errors || []),
                ...(validation?.warnings || []),
              ].filter((i) => i.node_key === selectedNodeKey)}
              onChangeNode={handleUpdateNode}
              onDeleteNode={handleDeleteNode}
              onDeleteEdge={handleDeleteEdge}
            />
          </div>
        </div>
      )}

      {/* SECTION 3: EXECUTION MONITOR & HISTORY */}
      {section === 'monitor' && (
        <WorkflowMonitorView
          runs={studio.runs}
          selectedRunDetail={studio.selectedRunDetail}
          pendingApprovals={studio.pendingApprovals}
          contractsMap={contractsMap}
          versions={studio.selectedDetail?.versions || []}
          onSelectRun={(rid) => void studio.loadRunDetail(rid)}
          onControlRun={studio.controlRun}
          onResolveApproval={studio.resolveApproval}
        />
      )}

      {/* Centered Overlay Modals */}
      <NewWorkflowModal
        isOpen={newModalOpen}
        onClose={() => setNewModalOpen(false)}
        onCreateBlank={async (name, desc) => {
          const detail = await studio.createWorkflow(name, desc);
          syncDraftFromDetail(detail);
          setSection('builder');
        }}
        onStartInterview={(n, d) => studio.startInterview(n, d)}
        onAnswerInterview={(id, ans, qid, idem) => studio.answerInterview(id, ans, qid, idem)}
        onBackInterview={(id) => studio.backInterview(id)}
        resumableInterviews={studio.activeInterviews}
        generationProgress={studio.generationProgress}
        onCancelGenerate={(reqId) => studio.cancelWorkflowGeneration(reqId)}
        onGenerateWorkflow={async (id, opts) => {
          const detail = await studio.generateFromInterview(id, opts);
          syncDraftFromDetail(detail);
          setSection('builder');
          return detail;
        }}
      />

      {studio.selectedDetail && (
        <NlModifyModal
          isOpen={nlModifyOpen}
          workflowId={studio.selectedDetail.workflow.id}
          currentDefinition={draftDef}
          onClose={() => setNlModifyOpen(false)}
          onRequestPreview={studio.previewNlModify}
          onApplyPreview={async (wfId, preview) => {
            const detail = await studio.applyNlModify(wfId, preview);
            syncDraftFromDetail(detail);
          }}
        />
      )}

      <CustomNodeProposalModal
        isOpen={customNodeModalOpen}
        onClose={() => setCustomNodeModalOpen(false)}
        onProposeNode={studio.proposeCustomNode}
        onRegisterNode={studio.registerCustomNode}
        onSelectExistingNode={(typeId) => handleAddNodeToCanvas(typeId)}
      />
    </div>
  );
};
