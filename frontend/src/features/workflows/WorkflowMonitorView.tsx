import React, { useMemo, useState } from 'react';
import {
  Activity,
  Check,
  Clock,
  FileText,
  History,
  Pause,
  Play,
  ShieldAlert,
  Square,
  X,
} from 'lucide-react';
import { WorkflowCanvas } from './WorkflowCanvas';
import { NodeInspectorPanel } from './NodeInspectorPanel';
import type {
  NodeTypeContract,
  RunStatus,
  WorkflowApprovalRecord,
  WorkflowRunDetail,
  WorkflowRunRecord,
  WorkflowStepRunRecord,
  WorkflowVersionRecord,
} from './types';

interface WorkflowMonitorViewProps {
  runs: WorkflowRunRecord[];
  selectedRunDetail: WorkflowRunDetail | null;
  pendingApprovals: WorkflowApprovalRecord[];
  contractsMap: Record<string, NodeTypeContract>;
  versions: WorkflowVersionRecord[];
  onSelectRun: (runId: string) => void;
  onControlRun: (runId: string, action: 'pause' | 'resume' | 'cancel') => Promise<void>;
  onResolveApproval: (permissionRequestId: string, approved: boolean, note?: string) => Promise<void>;
}

const RUN_BADGE: Record<RunStatus, { label: string; cls: string }> = {
  pending: { label: 'Pendente', cls: 'border-slate-700 bg-slate-800/70 text-slate-300' },
  running: { label: 'Em Execução', cls: 'border-sky-400/40 bg-sky-500/15 text-sky-300' },
  waiting_approval: { label: 'Aguarda Aprovação', cls: 'border-amber-400/45 bg-amber-500/15 text-amber-200' },
  paused: { label: 'Pausado', cls: 'border-amber-400/35 bg-amber-500/10 text-amber-300' },
  completed: { label: 'Concluído', cls: 'border-emerald-400/40 bg-emerald-500/15 text-emerald-300' },
  failed: { label: 'Erro', cls: 'border-rose-400/45 bg-rose-500/15 text-rose-300' },
  cancelled: { label: 'Cancelado', cls: 'border-slate-700 bg-slate-800 text-slate-400' },
};

export const WorkflowMonitorView: React.FC<WorkflowMonitorViewProps> = ({
  runs,
  selectedRunDetail,
  pendingApprovals,
  contractsMap,
  versions,
  onSelectRun,
  onControlRun,
  onResolveApproval,
}) => {
  const [selectedNodeKey, setSelectedNodeKey] = useState<string | null>(null);
  const [monitorTab, setMonitorTab] = useState<'canvas' | 'artifacts' | 'versions'>('canvas');
  const [busyActions, setBusyActions] = useState<Record<string, boolean>>({});
  const [monitorError, setMonitorError] = useState<string | null>(null);

  const runActionWithGuard = async (key: string, fn: () => Promise<void>) => {
    if (busyActions[key]) return;
    setMonitorError(null);
    setBusyActions((prev) => ({ ...prev, [key]: true }));
    try {
      await fn();
    } catch (err) {
      setMonitorError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyActions((prev) => ({ ...prev, [key]: false }));
    }
  };

  const stepRunsByNode = useMemo(() => {
    const m: Record<string, WorkflowStepRunRecord> = {};
    if (!selectedRunDetail) return m;
    for (const s of selectedRunDetail.steps) {
      m[s.node_key] = s;
    }
    return m;
  }, [selectedRunDetail]);

  const selectedNode = useMemo(() => {
    if (!selectedRunDetail || !selectedNodeKey) return null;
    return selectedRunDetail.version_definition.nodes.find((n) => n.node_key === selectedNodeKey) || null;
  }, [selectedNodeKey, selectedRunDetail]);

  return (
    <div className="flex h-full w-full flex-col overflow-hidden bg-[#080c12]">
      {monitorError && (
        <div className="flex items-center justify-between border-b border-rose-500/35 bg-rose-950/35 px-4 py-2 text-xs text-rose-200">
          <span>{monitorError}</span>
          <button
            type="button"
            onClick={() => setMonitorError(null)}
            className="text-[11px] underline text-rose-300 cursor-pointer"
          >
            Dispensar
          </button>
        </div>
      )}
      {/* Pending Approvals Alert Strip */}
      {pendingApprovals.length > 0 && (
        <div className="border-b border-amber-400/30 bg-amber-950/25 px-4 py-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-xs text-amber-200">
              <ShieldAlert className="h-4 w-4 text-amber-400" />
              <span className="font-semibold">
                {pendingApprovals.length} aprovação(ões) humana(s) pendente(s)
              </span>
            </div>
            <div className="flex flex-wrap gap-2">
              {pendingApprovals.map((app) => (
                <div
                  key={app.id}
                  className="flex items-center gap-2 rounded-lg border border-amber-400/30 bg-[#0b111a] px-2.5 py-1 text-[11px]"
                >
                  <span className="font-medium text-slate-200">{app.operation}</span>
                  <button
                    type="button"
                    disabled={Boolean(busyActions[`apr:${app.permission_request_id}`])}
                    onClick={() =>
                      void runActionWithGuard(`apr:${app.permission_request_id}`, () =>
                        onResolveApproval(app.permission_request_id, true)
                      )
                    }
                    className="inline-flex items-center gap-1 rounded bg-emerald-500/20 px-2 py-0.5 text-emerald-200 hover:bg-emerald-500/30 disabled:opacity-45 cursor-pointer"
                  >
                    <Check className="h-3 w-3" />
                    Aprovar
                  </button>
                  <button
                    type="button"
                    disabled={Boolean(busyActions[`apr:${app.permission_request_id}`])}
                    onClick={() =>
                      void runActionWithGuard(`apr:${app.permission_request_id}`, () =>
                        onResolveApproval(app.permission_request_id, false, 'Rejeitado na monitorização')
                      )
                    }
                    className="inline-flex items-center gap-1 rounded bg-rose-500/20 px-2 py-0.5 text-rose-200 hover:bg-rose-500/30 disabled:opacity-45 cursor-pointer"
                  >
                    <X className="h-3 w-3" />
                    Rejeitar
                  </button>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      <div className="flex min-h-0 flex-1 overflow-hidden">
        {/* Left: Executions List */}
        <aside className="flex w-80 shrink-0 flex-col border-r border-slate-800/80 bg-[#0b111a]">
          <div className="flex items-center justify-between border-b border-slate-800/80 px-3.5 py-3">
            <div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
              <Activity className="h-3.5 w-3.5 text-sky-400" />
              <span>Histórico de Execuções</span>
            </div>
            <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-mono text-slate-400">
              {runs.length}
            </span>
          </div>

          <div className="flex-1 overflow-y-auto p-2 space-y-1.5">
            {runs.length === 0 ? (
              <div className="p-6 text-center text-xs text-slate-500">
                Ainda não existem execuções registadas.
              </div>
            ) : (
              runs.map((run) => {
                const badge = RUN_BADGE[run.status] || RUN_BADGE.pending;
                const active = selectedRunDetail?.run.id === run.id;
                return (
                  <button
                    key={run.id}
                    type="button"
                    onClick={() => onSelectRun(run.id)}
                    className={`w-full rounded-lg border p-2.5 text-left transition cursor-pointer ${
                      active
                        ? 'border-sky-400/50 bg-sky-500/10'
                        : 'border-slate-800/80 bg-[#0f1722]/70 hover:border-slate-700'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-xs font-semibold text-slate-100">{run.workflow_name}</span>
                      <span className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] font-medium ${badge.cls}`}>
                        {badge.label}
                      </span>
                    </div>
                    <div className="mt-1.5 flex items-center justify-between text-[10px] font-mono text-slate-400">
                      <span>v{run.version_number} · {run.mode} · {run.trigger_kind}</span>
                      <span className="flex items-center gap-1">
                        <Clock className="h-2.5 w-2.5" />
                        {new Date(run.created_at).toLocaleTimeString('pt-PT', { hour: '2-digit', minute: '2-digit' })}
                      </span>
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </aside>

        {/* Center + Right: Run Inspection */}
        {!selectedRunDetail ? (
          <div className="flex flex-1 flex-col items-center justify-center p-8 text-center">
            <Activity className="h-8 w-8 text-slate-600" />
            <h3 className="mt-3 text-sm font-semibold text-slate-200">Seleciona uma Execução</h3>
            <p className="mt-1 max-w-sm text-xs text-slate-400">
              Visualiza o grafo exato da versão executada, estado em tempo real de cada nó, entradas, saídas, logs e artifacts.
            </p>
          </div>
        ) : (
          <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
            {/* Run Toolbar */}
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/80 bg-[#0b111a] px-4 py-2.5">
              <div className="flex items-center gap-3 min-w-0">
                <span className="truncate text-xs font-semibold text-white">
                  {selectedRunDetail.run.workflow_name}
                </span>
                <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-sky-300">
                  v{selectedRunDetail.run.version_number} (Imutável)
                </span>
                <span className={`rounded border px-2 py-0.5 text-[10px] font-medium ${RUN_BADGE[selectedRunDetail.run.status].cls}`}>
                  {RUN_BADGE[selectedRunDetail.run.status].label}
                </span>
              </div>

              <div className="flex items-center gap-2">
                <div className="flex rounded-lg border border-slate-800 bg-[#0f1722] p-0.5 text-[11px]">
                  {[
                    { id: 'canvas' as const, label: 'Grafo & Passos', icon: Activity },
                    { id: 'artifacts' as const, label: `Resultados (${selectedRunDetail.artifacts.length})`, icon: FileText },
                    { id: 'versions' as const, label: `Versões (${versions.length})`, icon: History },
                  ].map((tab) => {
                    const Icon = tab.icon;
                    return (
                      <button
                        key={tab.id}
                        type="button"
                        onClick={() => setMonitorTab(tab.id)}
                        className={`inline-flex items-center gap-1 rounded px-2.5 py-1 cursor-pointer ${
                          monitorTab === tab.id ? 'bg-sky-500/20 text-sky-200' : 'text-slate-400 hover:text-white'
                        }`}
                      >
                        <Icon className="h-3 w-3" />
                        <span>{tab.label}</span>
                      </button>
                    );
                  })}
                </div>

                {selectedRunDetail.run.status === 'running' && (
                  <button
                    type="button"
                    disabled={Boolean(busyActions[`run:${selectedRunDetail.run.id}`])}
                    onClick={() =>
                      void runActionWithGuard(`run:${selectedRunDetail.run.id}`, () =>
                        onControlRun(selectedRunDetail.run.id, 'pause')
                      )
                    }
                    className="inline-flex items-center gap-1 rounded-md border border-amber-400/40 bg-amber-500/15 px-2.5 py-1 text-[11px] font-medium text-amber-200 hover:bg-amber-500/25 disabled:opacity-45 cursor-pointer"
                  >
                    <Pause className="h-3 w-3" />
                    <span>Pausar</span>
                  </button>
                )}
                {selectedRunDetail.run.status === 'paused' && (
                  <button
                    type="button"
                    disabled={Boolean(busyActions[`run:${selectedRunDetail.run.id}`])}
                    onClick={() =>
                      void runActionWithGuard(`run:${selectedRunDetail.run.id}`, () =>
                        onControlRun(selectedRunDetail.run.id, 'resume')
                      )
                    }
                    className="inline-flex items-center gap-1 rounded-md border border-emerald-400/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-medium text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-45 cursor-pointer"
                  >
                    <Play className="h-3 w-3" />
                    <span>Retomar</span>
                  </button>
                )}
                {['pending', 'running', 'waiting_approval', 'paused'].includes(selectedRunDetail.run.status) && (
                  <button
                    type="button"
                    disabled={Boolean(busyActions[`run:${selectedRunDetail.run.id}`])}
                    onClick={() =>
                      void runActionWithGuard(`run:${selectedRunDetail.run.id}`, () =>
                        onControlRun(selectedRunDetail.run.id, 'cancel')
                      )
                    }
                    className="inline-flex items-center gap-1 rounded-md border border-rose-400/40 bg-rose-500/15 px-2.5 py-1 text-[11px] font-medium text-rose-200 hover:bg-rose-500/25 disabled:opacity-45 cursor-pointer"
                  >
                    <Square className="h-3 w-3" />
                    <span>Cancelar</span>
                  </button>
                )}
              </div>
            </div>

            {monitorTab === 'canvas' && (
              <div className="flex min-h-0 flex-1 overflow-hidden">
                <div className="min-w-0 flex-1">
                  <WorkflowCanvas
                    definition={selectedRunDetail.version_definition}
                    contracts={contractsMap}
                    selectedNodeKey={selectedNodeKey}
                    selectedEdgeIndex={null}
                    stepRunsByNode={stepRunsByNode}
                    readOnly
                    onSelectNode={setSelectedNodeKey}
                    onSelectEdge={() => {}}
                    onMoveNode={() => {}}
                    onConnectPorts={() => {}}
                    onDeleteEdge={() => {}}
                  />
                </div>
                <NodeInspectorPanel
                  node={selectedNode}
                  edge={null}
                  contract={selectedNode ? contractsMap[selectedNode.node_type] : undefined}
                  issues={[]}
                  stepRun={selectedNode ? stepRunsByNode[selectedNode.node_key] : null}
                  readOnly
                  onChangeNode={() => {}}
                  onDeleteNode={() => {}}
                  onDeleteEdge={() => {}}
                />
              </div>
            )}

            {monitorTab === 'artifacts' && (
              <div className="flex-1 overflow-y-auto p-6 space-y-4">
                {selectedRunDetail.artifacts.length === 0 ? (
                  <div className="text-xs text-slate-500">Nenhum relatório ou artifact gerado nesta execução.</div>
                ) : (
                  selectedRunDetail.artifacts.map((art) => (
                    <article key={art.id} className="rounded-xl border border-slate-800 bg-[#0b111a] p-4 space-y-2">
                      <div className="flex items-center justify-between">
                        <h4 className="text-xs font-semibold text-white">{art.title}</h4>
                        <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[10px] text-sky-300">
                          {art.artifact_kind}
                        </span>
                      </div>
                      {art.file_path && (
                        <div className="font-mono text-[10px] text-emerald-300">Ficheiro: {art.file_path}</div>
                      )}
                      {art.content && (
                        <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-lg bg-[#080c12] p-3 font-mono text-[11px] text-slate-200">
                          {art.content}
                        </pre>
                      )}
                    </article>
                  ))
                )}
              </div>
            )}

            {monitorTab === 'versions' && (
              <div className="flex-1 overflow-y-auto p-6 space-y-2.5">
                {versions.map((v) => (
                  <div
                    key={v.id}
                    className={`rounded-xl border p-3.5 text-xs ${
                      v.id === selectedRunDetail.run.version_id
                        ? 'border-sky-400/50 bg-sky-500/10'
                        : 'border-slate-800 bg-[#0b111a]'
                    }`}
                  >
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-white">
                        Versão v{v.version_number}
                        {v.id === selectedRunDetail.run.version_id && (
                          <span className="ml-2 text-[10px] text-sky-300">(Executada neste Run)</span>
                        )}
                      </span>
                      <span className="font-mono text-[10px] text-slate-400">
                        {v.created_by} · {new Date(v.created_at).toLocaleString('pt-PT')}
                      </span>
                    </div>
                    <p className="mt-1 text-[11px] text-slate-300">{v.change_summary}</p>
                    <div className="mt-1.5 text-[10px] font-mono text-slate-500">
                      {v.definition.nodes.length} nós · {v.definition.edges.length} ligações · {v.validation_status}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
};
