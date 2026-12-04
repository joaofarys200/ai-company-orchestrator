import React from 'react';
import {
  AlertTriangle,
  KeyRound,
  Settings2,
  Shield,
  Trash2,
} from 'lucide-react';
import type {
  NodeParamField,
  NodeTypeContract,
  ValidationIssue,
  WorkflowEdgeDef,
  WorkflowNodeDef,
  WorkflowStepRunRecord,
} from './types';

interface NodeInspectorPanelProps {
  node: WorkflowNodeDef | null;
  edge: { index: number; def: WorkflowEdgeDef } | null;
  contract?: NodeTypeContract;
  issues: ValidationIssue[];
  stepRun?: WorkflowStepRunRecord | null;
  readOnly?: boolean;
  onChangeNode: (updated: WorkflowNodeDef) => void;
  onDeleteNode: (nodeKey: string) => void;
  onDeleteEdge: (index: number) => void;
}

const CRON_PRESETS: Array<{ label: string; expr: string }> = [
  { label: 'Semanal (Segundas 09:00 UTC)', expr: '0 9 * * 1' },
  { label: 'Diário (09:00 UTC)', expr: '0 9 * * *' },
  { label: 'A cada hora', expr: '0 * * * *' },
  { label: 'A cada 15 min', expr: '*/15 * * * *' },
];

export const NodeInspectorPanel: React.FC<NodeInspectorPanelProps> = ({
  node,
  edge,
  contract,
  issues,
  stepRun,
  readOnly = false,
  onChangeNode,
  onDeleteNode,
  onDeleteEdge,
}) => {
  if (edge) {
    return (
      <aside className="flex h-full w-80 shrink-0 flex-col border-l border-slate-800/80 bg-[#0b111a] p-4">
        <div className="flex items-center justify-between border-b border-slate-800 pb-3">
          <h3 className="text-xs font-semibold text-slate-100">Ligação Selecionada</h3>
          <button
            type="button"
            disabled={readOnly}
            onClick={() => onDeleteEdge(edge.index)}
            className="inline-flex items-center gap-1 rounded border border-rose-400/40 bg-rose-500/15 px-2 py-1 text-[11px] text-rose-200 hover:bg-rose-500/25 disabled:opacity-40 cursor-pointer"
          >
            <Trash2 className="h-3 w-3" />
            <span>Remover</span>
          </button>
        </div>
        <div className="mt-4 space-y-2 text-xs text-slate-300">
          <div className="rounded-lg border border-slate-800 bg-[#0f1722] p-3">
            <div className="text-[10px] text-slate-500 uppercase">Origem</div>
            <div className="mt-0.5 font-mono text-sky-300">
              {edge.def.source_node_key} ({edge.def.source_port})
            </div>
          </div>
          <div className="rounded-lg border border-slate-800 bg-[#0f1722] p-3">
            <div className="text-[10px] text-slate-500 uppercase">Destino</div>
            <div className="mt-0.5 font-mono text-emerald-300">
              {edge.def.target_node_key} ({edge.def.target_port})
            </div>
          </div>
        </div>
      </aside>
    );
  }

  if (!node) {
    return (
      <aside className="flex h-full w-80 shrink-0 flex-col items-center justify-center border-l border-slate-800/80 bg-[#0b111a] p-6 text-center">
        <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-slate-800 bg-[#0f1722] text-slate-400">
          <Settings2 className="h-5 w-5" />
        </div>
        <h3 className="mt-3 text-xs font-semibold text-slate-200">Propriedades do Nó</h3>
        <p className="mt-1 text-[11px] leading-relaxed text-slate-400">
          Seleciona um nó no canvas para configurar parâmetros, permissões, retries ou consultar entradas e saídas.
        </p>
      </aside>
    );
  }

  const updateConfig = (key: string, val: unknown) => {
    onChangeNode({
      ...node,
      config: {
        ...node.config,
        [key]: val,
      },
    });
  };

  const renderParamInput = (field: NodeParamField) => {
    const rawVal = node.config[field.key] ?? field.default_value ?? '';
    const strVal = typeof rawVal === 'string' ? rawVal : rawVal === null || rawVal === undefined ? '' : JSON.stringify(rawVal);

    if (field.field_type === 'select') {
      return (
        <select
          disabled={readOnly}
          value={String(rawVal || field.options[0] || '')}
          onChange={(e) => updateConfig(field.key, e.target.value)}
          className="w-full rounded-md border border-slate-800 bg-[#0f1722] px-2.5 py-1.5 text-xs text-slate-100 focus:border-sky-400/50 focus:outline-none disabled:opacity-60"
        >
          {field.options.map((opt) => (
            <option key={opt} value={opt}>
              {opt}
            </option>
          ))}
        </select>
      );
    }

    if (field.field_type === 'boolean') {
      return (
        <label className="flex items-center gap-2 text-xs text-slate-200 cursor-pointer">
          <input
            type="checkbox"
            disabled={readOnly}
            checked={Boolean(rawVal)}
            onChange={(e) => updateConfig(field.key, e.target.checked)}
            className="rounded border-slate-700 bg-[#0f1722] accent-sky-400"
          />
          <span>Ativado</span>
        </label>
      );
    }

    if (field.field_type === 'number') {
      return (
        <input
          type="number"
          disabled={readOnly}
          value={rawVal === '' || rawVal === null || rawVal === undefined ? '' : Number(rawVal)}
          onChange={(e) => updateConfig(field.key, e.target.value === '' ? null : Number(e.target.value))}
          className="w-full rounded-md border border-slate-800 bg-[#0f1722] px-2.5 py-1.5 text-xs text-slate-100 focus:border-sky-400/50 focus:outline-none disabled:opacity-60"
        />
      );
    }

    if (field.field_type === 'schedule') {
      return (
        <div className="space-y-1.5">
          <input
            type="text"
            disabled={readOnly}
            value={String(rawVal || '')}
            onChange={(e) => updateConfig(field.key, e.target.value)}
            placeholder="0 9 * * 1"
            className="w-full rounded-md border border-slate-800 bg-[#0f1722] px-2.5 py-1.5 font-mono text-xs text-sky-200 focus:border-sky-400/50 focus:outline-none disabled:opacity-60"
          />
          {!readOnly && (
            <div className="flex flex-wrap gap-1">
              {CRON_PRESETS.map((p) => (
                <button
                  key={p.expr}
                  type="button"
                  onClick={() => updateConfig(field.key, p.expr)}
                  className="rounded border border-slate-800 bg-[#0f1722] px-1.5 py-0.5 text-[10px] text-slate-400 hover:border-sky-400/40 hover:text-sky-200 cursor-pointer"
                >
                  {p.label}
                </button>
              ))}
            </div>
          )}
        </div>
      );
    }

    if (field.field_type === 'textarea' || field.field_type === 'json') {
      const display =
        typeof rawVal === 'object' && rawVal !== null
          ? JSON.stringify(rawVal, null, 2)
          : String(rawVal || '');
      return (
        <textarea
          rows={field.field_type === 'json' ? 4 : 3}
          disabled={readOnly}
          value={display}
          onChange={(e) => {
            const text = e.target.value;
            if (field.field_type === 'json') {
              try {
                updateConfig(field.key, JSON.parse(text));
              } catch {
                updateConfig(field.key, text);
              }
            } else {
              updateConfig(field.key, text);
            }
          }}
          className="w-full rounded-md border border-slate-800 bg-[#0f1722] px-2.5 py-1.5 font-mono text-[11px] text-slate-100 focus:border-sky-400/50 focus:outline-none disabled:opacity-60"
        />
      );
    }

    return (
      <input
        type="text"
        disabled={readOnly}
        value={strVal}
        onChange={(e) => updateConfig(field.key, e.target.value)}
        className="w-full rounded-md border border-slate-800 bg-[#0f1722] px-2.5 py-1.5 text-xs text-slate-100 focus:border-sky-400/50 focus:outline-none disabled:opacity-60"
      />
    );
  };

  return (
    <aside
      data-testid="workflow-node-inspector"
      className="flex h-full w-80 shrink-0 flex-col border-l border-slate-800/80 bg-[#0b111a]"
    >
      {/* Header */}
      <div className="flex items-center justify-between gap-2 border-b border-slate-800/80 p-3.5">
        <div className="min-w-0">
          <div className="truncate text-[10px] font-mono text-sky-400">{node.node_type}</div>
          <h3 className="truncate text-xs font-semibold text-slate-100">{node.label}</h3>
        </div>
        {!readOnly && (
          <button
            type="button"
            onClick={() => onDeleteNode(node.node_key)}
            className="rounded-md border border-rose-400/35 bg-rose-500/10 p-1.5 text-rose-300 hover:bg-rose-500/20 cursor-pointer"
            title="Remover Nó do Workflow"
          >
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        )}
      </div>

      <div className="flex-1 overflow-y-auto p-3.5 space-y-4">
        {/* Node Diagnostics */}
        {issues.length > 0 && (
          <div className="space-y-1.5">
            {issues.map((iss, i) => (
              <div
                key={i}
                className={`flex items-start gap-2 rounded-lg border px-2.5 py-2 text-[11px] ${
                  iss.severity === 'error'
                    ? 'border-rose-400/40 bg-rose-500/10 text-rose-200'
                    : 'border-amber-400/40 bg-amber-500/10 text-amber-200'
                }`}
              >
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span>{iss.message}</span>
              </div>
            ))}
          </div>
        )}

        {/* Live Step Execution Result (when viewing a run) */}
        {stepRun && (
          <section className="rounded-lg border border-sky-400/30 bg-[#0f1722] p-3 space-y-2">
            <div className="flex items-center justify-between text-[11px] font-semibold text-sky-300">
              <span>Execução ({stepRun.status})</span>
              {stepRun.duration_ms != null && (
                <span className="font-mono text-slate-400">{stepRun.duration_ms}ms · tent. {stepRun.attempt}</span>
              )}
            </div>
            {stepRun.error_message && (
              <div className="rounded border border-rose-500/40 bg-rose-950/30 p-2 text-[11px] text-rose-200">
                {stepRun.error_message}
              </div>
            )}
            {stepRun.output && (
              <div>
                <div className="mb-1 text-[10px] font-semibold uppercase text-slate-400">Saída (JSON)</div>
                <pre className="max-h-40 overflow-auto rounded bg-[#080c12] p-2 font-mono text-[10px] text-emerald-200">
                  {JSON.stringify(stepRun.output, null, 2)}
                </pre>
              </div>
            )}
            {stepRun.logs.length > 0 && (
              <div>
                <div className="mb-1 text-[10px] font-semibold uppercase text-slate-400">Logs</div>
                <ul className="space-y-0.5 text-[10px] font-mono text-slate-300">
                  {stepRun.logs.map((l, idx) => (
                    <li key={idx}>• {l}</li>
                  ))}
                </ul>
              </div>
            )}
          </section>
        )}

        {/* Basic Identity */}
        <section className="space-y-2.5">
          <div>
            <label className="mb-1 block text-[11px] font-medium text-slate-300">Nome do Nó</label>
            <input
              type="text"
              disabled={readOnly}
              value={node.label}
              onChange={(e) => onChangeNode({ ...node, label: e.target.value })}
              className="w-full rounded-md border border-slate-800 bg-[#0f1722] px-2.5 py-1.5 text-xs text-slate-100 focus:border-sky-400/50 focus:outline-none disabled:opacity-60"
            />
          </div>
          <div>
            <label className="mb-1 block text-[11px] font-medium text-slate-300">Descrição Curta</label>
            <input
              type="text"
              disabled={readOnly}
              value={node.description}
              onChange={(e) => onChangeNode({ ...node, description: e.target.value })}
              className="w-full rounded-md border border-slate-800 bg-[#0f1722] px-2.5 py-1.5 text-xs text-slate-100 focus:border-sky-400/50 focus:outline-none disabled:opacity-60"
            />
          </div>
          <div className="text-[10px] font-mono text-slate-500">
            ID: <span className="text-slate-300">{node.node_key}</span> · Usar em templates:{' '}
            <code className="text-sky-300">{`{{steps.${node.node_key}.output}}`}</code>
          </div>
        </section>

        {/* Contract Parameters */}
        {contract && contract.params.length > 0 && (
          <section className="space-y-3 border-t border-slate-800/80 pt-3">
            <h4 className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">
              Parâmetros & Configuração
            </h4>
            {contract.params.map((field) => (
              <div key={field.key}>
                <label className="mb-1 flex items-center justify-between text-[11px] font-medium text-slate-200">
                  <span>
                    {field.label}
                    {field.required && <span className="ml-1 text-rose-400">*</span>}
                  </span>
                </label>
                {renderParamInput(field)}
                {field.help_text && (
                  <p className="mt-1 text-[10px] text-slate-500">{field.help_text}</p>
                )}
              </div>
            ))}
          </section>
        )}

        {/* Execution Policy & Retries */}
        <section className="space-y-2 border-t border-slate-800/80 pt-3">
          <h4 className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">
            Resiliência & Timeouts
          </h4>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="mb-1 block text-[10px] text-slate-400">Timeout (seg)</label>
              <input
                type="number"
                disabled={readOnly}
                value={node.timeout_secs ?? ''}
                placeholder="Sem limite"
                onChange={(e) =>
                  onChangeNode({
                    ...node,
                    timeout_secs: e.target.value === '' ? null : Number(e.target.value),
                  })
                }
                className="w-full rounded-md border border-slate-800 bg-[#0f1722] px-2 py-1 text-xs text-slate-100"
              />
            </div>
            <div>
              <label className="mb-1 block text-[10px] text-slate-400">Retentativas</label>
              <input
                type="number"
                disabled={readOnly}
                min={0}
                max={5}
                value={node.retry_max}
                onChange={(e) =>
                  onChangeNode({
                    ...node,
                    retry_max: Math.max(0, Math.min(5, Number(e.target.value || 0))),
                  })
                }
                className="w-full rounded-md border border-slate-800 bg-[#0f1722] px-2 py-1 text-xs text-slate-100"
              />
            </div>
          </div>
        </section>

        {/* Permissions & I/O Contract */}
        {contract && (
          <section className="space-y-2 border-t border-slate-800/80 pt-3">
            <h4 className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-400">
              <Shield className="h-3.5 w-3.5 text-sky-400" />
              <span>Contrato & Permissões</span>
            </h4>
            {contract.required_permissions.length > 0 ? (
              <div className="flex flex-wrap gap-1">
                {contract.required_permissions.map((perm) => (
                  <span
                    key={perm}
                    className="inline-flex items-center gap-1 rounded border border-amber-400/30 bg-amber-500/10 px-1.5 py-0.5 font-mono text-[10px] text-amber-200"
                  >
                    <KeyRound className="h-2.5 w-2.5" />
                    {perm}
                  </span>
                ))}
              </div>
            ) : (
              <p className="text-[11px] text-slate-500">Execução segura sem privilégios especiais.</p>
            )}
            <div className="text-[10px] text-slate-400">
              Saídas:{' '}
              <span className="font-mono text-slate-200">
                {contract.output_ports.map((p) => p.name).join(', ')}
              </span>
            </div>
          </section>
        )}
      </div>
    </aside>
  );
};
