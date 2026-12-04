import React, { useRef, useState } from 'react';
import { Check, GitBranch, Loader2, MinusCircle, PlusCircle, RefreshCw, Sparkles } from 'lucide-react';
import { Modal } from '../../components/Modal';
import {
  summarizeWorkflowPreviewValidation,
  validateNlModifySubmission,
} from '../sync/phase5Guards';
import type { WorkflowDefinition, WorkflowDiffPreview } from './types';

interface NlModifyModalProps {
  isOpen: boolean;
  workflowId: string;
  currentDefinition: WorkflowDefinition;
  onClose: () => void;
  onRequestPreview: (workflowId: string, instruction: string, currentDef: WorkflowDefinition) => Promise<WorkflowDiffPreview>;
  onApplyPreview: (workflowId: string, preview: WorkflowDiffPreview) => Promise<void>;
}

const SUGGESTIONS = [
  'Altera este Workflow para analisar apenas os pull requests abertos.',
  'Adiciona uma etapa para executar os testes antes de gerar o relatório.',
  'Quero que o Devon analise os problemas encontrados.',
  'Adiciona uma aprovação manual antes de guardar as alterações.',
  'Executa este processo todos os dias em vez de semanalmente.',
];

export const NlModifyModal: React.FC<NlModifyModalProps> = ({
  isOpen,
  workflowId,
  currentDefinition,
  onClose,
  onRequestPreview,
  onApplyPreview,
}) => {
  const [instruction, setInstruction] = useState('');
  const [preview, setPreview] = useState<WorkflowDiffPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const inFlightRef = useRef(false);

  const reset = () => {
    setInstruction('');
    setPreview(null);
    setBusy(false);
    setErr(null);
    inFlightRef.current = false;
  };

  const handleClose = () => {
    if (busy || inFlightRef.current) return;
    reset();
    onClose();
  };

  const handleGeneratePreview = async () => {
    const check = validateNlModifySubmission({
      workflowId,
      instruction,
      inFlight: inFlightRef.current || busy,
    });
    if (!check.valid) {
      setErr(check.error || 'Alteração inválida.');
      return;
    }
    inFlightRef.current = true;
    setBusy(true);
    setErr(null);
    try {
      const diff = await onRequestPreview(workflowId, instruction.trim(), currentDefinition);
      setPreview(diff);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      inFlightRef.current = false;
      setBusy(false);
    }
  };

  const handleApproveAndApply = async () => {
    if (!preview || !preview.validation.valid || inFlightRef.current || busy) return;
    inFlightRef.current = true;
    setBusy(true);
    setErr(null);
    try {
      await onApplyPreview(workflowId, preview);
      reset();
      onClose();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      inFlightRef.current = false;
      setBusy(false);
    }
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={handleClose}
      title="Modificar Workflow com Linguagem Natural"
      maxWidth="max-w-2xl"
    >
      {!preview ? (
        <div className="space-y-4">
          <textarea
            rows={4}
            value={instruction}
            onChange={(e) => setInstruction(e.target.value)}
            placeholder="Ex: Adiciona uma aprovação manual antes de guardar alterações ou altera a periodicidade para diária..."
            className="w-full rounded-lg border border-slate-800 bg-[#0f1722] px-3 py-2.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-400/60 focus:outline-none"
          />

          <div className="flex flex-wrap gap-1.5">
            {SUGGESTIONS.map((s) => (
              <button
                key={s}
                type="button"
                disabled={busy}
                onClick={() => setInstruction(s)}
                className="rounded-md border border-slate-800 bg-[#0f1722] px-2 py-1 text-[11px] text-slate-300 hover:border-sky-400/40 hover:text-sky-200 disabled:opacity-45 cursor-pointer"
              >
                {s}
              </button>
            ))}
          </div>

          {err && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              {err}
            </div>
          )}

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              disabled={busy}
              onClick={handleClose}
              className="rounded-lg border border-slate-700 bg-[#0f1722] px-3 py-2 text-xs text-slate-300 hover:text-white cursor-pointer"
            >
              Cancelar
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={handleGeneratePreview}
              className="inline-flex items-center gap-2 rounded-lg border border-sky-400/45 bg-sky-500/20 px-4 py-2 text-xs font-semibold text-sky-100 hover:bg-sky-500/30 disabled:opacity-45 cursor-pointer"
            >
              {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5 text-sky-300" />}
              <span>Pré-visualizar Alterações</span>
            </button>
          </div>
        </div>
      ) : (
        <div className="space-y-4">
          <div className="rounded-lg border border-sky-400/30 bg-sky-500/10 p-3">
            <div className="text-xs font-semibold text-sky-200">{preview.change_summary}</div>
            {preview.rationale && <p className="mt-1 text-[11px] text-slate-300">{preview.rationale}</p>}
          </div>

          <div className="max-h-72 overflow-y-auto space-y-3 pr-1 text-xs">
            {preview.added_nodes.length > 0 && (
              <section className="rounded-lg border border-emerald-400/30 bg-emerald-500/10 p-3">
                <div className="mb-1.5 flex items-center gap-1.5 font-semibold text-emerald-300">
                  <PlusCircle className="h-3.5 w-3.5" />
                  <span>Nós Adicionados ({preview.added_nodes.length})</span>
                </div>
                <ul className="space-y-1 text-[11px] text-emerald-100">
                  {preview.added_nodes.map((n) => (
                    <li key={n.node_key}>
                      + <strong>{n.label}</strong> (<code className="font-mono">{n.node_type}</code>)
                    </li>
                  ))}
                </ul>
              </section>
            )}

            {preview.modified_nodes.length > 0 && (
              <section className="rounded-lg border border-amber-400/30 bg-amber-500/10 p-3">
                <div className="mb-1.5 flex items-center gap-1.5 font-semibold text-amber-300">
                  <RefreshCw className="h-3.5 w-3.5" />
                  <span>Nós Modificados ({preview.modified_nodes.length})</span>
                </div>
                <div className="space-y-2 text-[11px] text-amber-100">
                  {preview.modified_nodes.map((m) => (
                    <div key={m.node_key} className="rounded bg-black/25 p-2">
                      <div className="font-semibold">
                        ~ {m.label} ({m.changed_fields.join(', ')})
                      </div>
                      <pre className="mt-1 overflow-auto text-[10px] text-slate-300">
                        {JSON.stringify(m.after.config, null, 2)}
                      </pre>
                    </div>
                  ))}
                </div>
              </section>
            )}

            {preview.removed_nodes.length > 0 && (
              <section className="rounded-lg border border-rose-400/30 bg-rose-500/10 p-3">
                <div className="mb-1.5 flex items-center gap-1.5 font-semibold text-rose-300">
                  <MinusCircle className="h-3.5 w-3.5" />
                  <span>Nós Removidos ({preview.removed_nodes.length})</span>
                </div>
                <ul className="space-y-1 text-[11px] text-rose-100">
                  {preview.removed_nodes.map((n) => (
                    <li key={n.node_key}>
                      - {n.label} (<code className="font-mono">{n.node_key}</code>)
                    </li>
                  ))}
                </ul>
              </section>
            )}

            {(preview.added_edges.length > 0 || preview.removed_edges.length > 0) && (
              <section className="rounded-lg border border-slate-800 bg-[#0f1722] p-3">
                <div className="mb-1.5 flex items-center gap-1.5 font-semibold text-slate-200">
                  <GitBranch className="h-3.5 w-3.5 text-sky-400" />
                  <span>Ligações & Dependências Afetadas</span>
                </div>
                <ul className="space-y-1 font-mono text-[11px] text-slate-300">
                  {preview.affected_dependencies.map((d, idx) => (
                    <li key={idx} className={d.startsWith('+') ? 'text-emerald-300' : 'text-rose-300'}>
                      {d}
                    </li>
                  ))}
                  {preview.condition_changes.map((c, idx) => (
                    <li key={`c-${idx}`} className="text-amber-300">
                      • {c}
                    </li>
                  ))}
                </ul>
              </section>
            )}

            {(() => {
              const guidance = summarizeWorkflowPreviewValidation(preview.validation);
              return (
                <>
                  {guidance.hasWarnings && (
                    <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-200 space-y-1">
                      <div>Avisos de validação: {guidance.warningSummary}</div>
                      {guidance.vaultReadOnlyHint && (
                        <div className="text-[11px] text-amber-300/90">{guidance.vaultReadOnlyHint}</div>
                      )}
                    </div>
                  )}
                  {guidance.hasErrors && (
                    <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200 space-y-1">
                      <div>Validação da proposta detetou erros: {guidance.errorSummary}</div>
                      {guidance.dagTopologyHint && (
                        <div className="text-[11px] text-rose-300/90">{guidance.dagTopologyHint}</div>
                      )}
                    </div>
                  )}
                </>
              );
            })()}
          </div>

          {err && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              {err}
            </div>
          )}

          <div className="flex items-center justify-between pt-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => setPreview(null)}
              className="rounded-lg border border-slate-700 bg-[#0f1722] px-3 py-2 text-xs text-slate-300 hover:text-white cursor-pointer"
            >
              Rejeitar / Ajustar Pedido
            </button>
            <button
              type="button"
              disabled={busy || !preview.validation.valid}
              onClick={handleApproveAndApply}
              className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/45 bg-emerald-500/20 px-4 py-2 text-xs font-semibold text-emerald-100 hover:bg-emerald-500/30 disabled:opacity-45 cursor-pointer"
            >
              {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
              <span>Aprovar & Guardar Nova Versão</span>
            </button>
          </div>
        </div>
      )}
    </Modal>
  );
};
