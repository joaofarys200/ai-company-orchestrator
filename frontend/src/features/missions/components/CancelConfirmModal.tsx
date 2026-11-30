import React from 'react';
import { AlertOctagon } from 'lucide-react';
import { Modal } from '../../../components/Modal';

interface CancelConfirmModalProps {
  isOpen: boolean;
  cancelReason: string;
  onChangeReason: (reason: string) => void;
  onConfirm: () => void;
  onDismiss: () => void;
}

export const CancelConfirmModal: React.FC<CancelConfirmModalProps> = ({
  isOpen,
  cancelReason,
  onChangeReason,
  onConfirm,
  onDismiss,
}) => {
  return (
    <Modal
      isOpen={isOpen}
      onClose={onDismiss}
      title="Confirmar Cancelamento de Missão"
      size="md"
      footer={(
        <div className="flex items-center justify-end gap-2">
          <button
            id="btn-dismiss-cancel"
            type="button"
            onClick={onDismiss}
            className="rounded-md border border-slate-700 bg-[#0f1722] px-3 py-1.5 text-xs font-medium text-slate-300 hover:bg-slate-800 cursor-pointer"
          >
            Voltar
          </button>
          <button
            id="btn-confirm-cancel"
            type="button"
            onClick={onConfirm}
            className="rounded-md border border-rose-500/45 bg-rose-600 px-4 py-1.5 text-xs font-bold text-white shadow-lg hover:bg-rose-500 cursor-pointer"
          >
            Confirmar Cancelamento
          </button>
        </div>
      )}
    >
      <div id="cancel-confirm-modal" className="space-y-3">
        <div className="flex items-center gap-2.5 text-rose-400">
          <AlertOctagon className="h-5 w-5 shrink-0" />
          <p className="text-xs text-slate-300 leading-relaxed">
            O cancelamento é uma operação cooperativa irrevogável. A execução será interrompida e o histórico e evidências serão preservados no registo de auditoria.
          </p>
        </div>
        <div>
          <label className="block text-xs font-semibold uppercase tracking-wider text-slate-400 mb-1.5">
            Motivo do cancelamento:
          </label>
          <input
            id="input-cancel-reason"
            type="text"
            value={cancelReason}
            onChange={(e) => onChangeReason(e.target.value)}
            placeholder="Ex: Interrupção solicitada pelo utilizador para repriorização"
            className="w-full rounded-md border border-slate-800 bg-[#080c12] px-3 py-2 text-xs text-white placeholder-slate-500 focus:border-rose-400 focus:outline-none"
          />
        </div>
      </div>
    </Modal>
  );
};
