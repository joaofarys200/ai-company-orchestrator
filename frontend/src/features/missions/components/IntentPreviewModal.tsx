import React from 'react';
import { Edit3, Sparkles, Check } from 'lucide-react';
import { Modal } from '../../../components/Modal';

interface IntentPreviewModalProps {
  isOpen: boolean;
  intentInputText: string;
  isAnalyzingIntent: boolean;
  isApplyingIntent: boolean;
  currentIntentPreview: any | null;
  errorMessage?: string | null;
  onChangeInputText: (text: string) => void;
  onAnalyzeIntent: (presetText?: string) => void;
  onApplyIntent: () => void;
  onClose: () => void;
}

export const IntentPreviewModal: React.FC<IntentPreviewModalProps> = ({
  isOpen,
  intentInputText,
  isAnalyzingIntent,
  isApplyingIntent,
  currentIntentPreview,
  errorMessage = null,
  onChangeInputText,
  onAnalyzeIntent,
  onApplyIntent,
  onClose,
}) => {
  const presets = [
    'Adiciona autenticação',
    'Não alteres a API existente',
    'Remove exportação CSV',
    'Faz com React em vez de vanilla JS',
    'Dá prioridade ao backend',
  ];

  const getImpactLevel = (impact: any): string => {
    if (typeof impact === 'object' && impact !== null) {
      return impact.level || 'LOCAL';
    }
    return String(impact || 'LOCAL');
  };

  const impactLevel = currentIntentPreview ? getImpactLevel(currentIntentPreview.impact) : 'LOCAL';

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      size="2xl"
      title={(
        <span id="intent-preview-modal" className="inline-flex items-center gap-2 text-sky-300">
          <Edit3 className="h-4 w-4" />
          <span className="text-slate-100">Editar Intenção / Objetivo em Runtime</span>
        </span>
      )}
      footer={(
        <div className="flex items-center justify-end gap-2">
          <button
            id="btn-cancel-intent"
            type="button"
            onClick={onClose}
            className="rounded-md border border-slate-700 bg-[#0f1722] px-3 py-1.5 text-xs font-medium text-slate-300 hover:bg-slate-800 cursor-pointer"
          >
            Cancelar
          </button>
          <button
            id="btn-apply-intent"
            type="button"
            disabled={isApplyingIntent || !currentIntentPreview}
            onClick={onApplyIntent}
            className="inline-flex items-center gap-1.5 rounded-md border border-sky-400/40 bg-sky-500/20 px-4 py-1.5 text-xs font-semibold text-sky-100 hover:bg-sky-500/30 disabled:opacity-50 cursor-pointer"
          >
            <Check className="h-3.5 w-3.5" />
            <span>
              {currentIntentPreview?.approval_status === 'CONFIRM_REQUIRED'
                ? 'Confirmar & Aplicar Alteração'
                : 'Aplicar Delta de Intenção'}
            </span>
          </button>
        </div>
      )}
    >
      <div className="space-y-4">
        <p className="text-xs text-slate-300">
          Altere os objetivos funcionais, restrições ou abordagem da missão durante a execução. O pedido é avaliado como um <strong>Delta de Intenção</strong> formal, validado pelo Mission Gate e re-planeado com segurança de DAG.
        </p>

        <div>
          <label className="block text-xs font-semibold uppercase tracking-wider text-slate-400 mb-1.5">
            Instrução Semântica do Utilizador:
          </label>
          <textarea
            id="input-intent-text"
            rows={3}
            value={intentInputText}
            onChange={(e) => onChangeInputText(e.target.value)}
            placeholder="Ex: Adiciona autenticação; Não alteres a API existente; Remove exportação CSV; Faz com React em vez de vanilla JS..."
            className="w-full rounded-md border border-slate-800 bg-[#080c12] px-3 py-2 text-xs text-white placeholder-slate-500 focus:border-sky-400 focus:outline-none"
          />
          <div className="mt-2 flex flex-wrap gap-1.5">
            <span className="text-[10px] text-slate-500 self-center">Exemplos:</span>
            {presets.map((preset) => (
              <button
                key={preset}
                type="button"
                onClick={() => {
                  onChangeInputText(preset);
                  onAnalyzeIntent(preset);
                }}
                className="rounded bg-[#0f1722] px-2 py-0.5 text-[10px] text-slate-300 hover:bg-sky-500/15 hover:text-sky-200 border border-slate-800 cursor-pointer"
              >
                {preset}
              </button>
            ))}
          </div>
        </div>

        <div className="flex justify-end">
          <button
            id="btn-analyze-intent"
            type="button"
            disabled={isAnalyzingIntent}
            onClick={() => onAnalyzeIntent()}
            className="inline-flex items-center gap-1.5 rounded-md border border-sky-400/35 bg-sky-500/15 px-3 py-1.5 text-xs font-semibold text-sky-200 hover:bg-sky-500/25 disabled:opacity-40 cursor-pointer"
          >
            <Sparkles className="h-3.5 w-3.5" />
            <span>{isAnalyzingIntent ? 'A Analisar...' : 'Analisar Impacto da Intenção'}</span>
          </button>
        </div>

        {errorMessage && (
          <div
            data-testid="intent-preview-error"
            className="rounded-lg border border-rose-500/40 bg-rose-950/35 px-3 py-2 text-xs text-rose-200"
          >
            {errorMessage}
          </div>
        )}

        {currentIntentPreview && (
          <div id="intent-preview-content" className="rounded-lg border border-slate-800 bg-[#080c12] p-4 space-y-3">
            <div className="flex items-center justify-between border-b border-slate-800 pb-2">
              <span className="font-mono text-xs font-bold text-sky-300">
                DELTA DE INTENÇÃO DETETADO: {currentIntentPreview.operation}
              </span>
              <span
                id="preview-impact-badge"
                className={`rounded px-2 py-0.5 text-[10px] font-bold ${
                  impactLevel === 'STRUCTURAL'
                    ? 'bg-indigo-500/25 text-indigo-200 border border-indigo-400/40'
                    : impactLevel === 'MISSION_WIDE'
                    ? 'bg-rose-500/25 text-rose-200 border border-rose-500/40'
                    : impactLevel === 'PARTIAL'
                    ? 'bg-amber-500/25 text-amber-200 border border-amber-500/40'
                    : 'bg-emerald-500/25 text-emerald-200 border border-emerald-500/40'
                }`}
              >
                IMPACTO: {impactLevel}
              </span>
            </div>

            <div className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
              <div className="rounded border border-slate-800 bg-[#0f1722] p-2">
                <span className="text-[10px] text-slate-400">Escopo Previsto:</span>
                <p id="preview-predicted-scope" className="font-mono font-bold text-white mt-0.5">
                  {currentIntentPreview.scope || impactLevel}
                </p>
              </div>
              <div className="rounded border border-slate-800 bg-[#0f1722] p-2">
                <span className="text-[10px] text-slate-400">Risco Determinístico:</span>
                <p id="preview-predicted-risk" className="font-mono font-bold text-amber-300 mt-0.5">
                  {currentIntentPreview.risk || (impactLevel === 'STRUCTURAL' ? 'MEDIUM' : 'LOW')}
                </p>
              </div>
              <div className="rounded border border-slate-800 bg-[#0f1722] p-2">
                <span className="text-[10px] text-slate-400">Tarefas Previstas:</span>
                <p id="preview-predicted-tasks" className="font-mono font-bold text-sky-300 mt-0.5">
                  +{currentIntentPreview.tasks_affected?.length || 2} previstas
                </p>
              </div>
              <div className="rounded border border-slate-800 bg-[#0f1722] p-2">
                <span className="text-[10px] text-slate-400">Ficheiros Afetados:</span>
                <p id="preview-predicted-files" className="font-mono font-bold text-indigo-300 mt-0.5">
                  {currentIntentPreview.files_count || (impactLevel === 'STRUCTURAL' ? '3 direct, 2 indirect' : '1 direct')}
                </p>
              </div>
            </div>

            <div className="rounded border border-sky-500/20 bg-sky-950/20 p-2 text-[11px] text-sky-200/90 flex items-center justify-between">
              <span>Zero False Success: {currentIntentPreview.evidence_affected?.length || 1} evidência requer revalidação</span>
              <span className="font-semibold text-sky-300">Validação Browser: Necessária</span>
            </div>

            {currentIntentPreview.requires_pause && (
              <div className="rounded border border-amber-500/30 bg-amber-950/20 p-2 text-xs text-amber-200">
                <strong>Pausa Preventiva Ativa:</strong> Como o impacto é {impactLevel}, a missão será pausada durante o replan para garantir integridade do scheduler.
              </div>
            )}

            {currentIntentPreview.conflicts && currentIntentPreview.conflicts.length > 0 && (
              <div id="preview-conflict-alert" className="rounded border border-rose-500/40 bg-rose-950/30 p-2.5 text-xs text-rose-200 space-y-1">
                <strong className="block font-bold">Conflito Detetado:</strong>
                {currentIntentPreview.conflicts.map((c: any, i: number) => (
                  <p key={i}>• {c.conflict_type || 'CONFLITO'}: {c.reason || c.description || JSON.stringify(c)}</p>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </Modal>
  );
};
