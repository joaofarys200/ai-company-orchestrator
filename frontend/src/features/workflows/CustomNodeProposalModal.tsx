import React, { useState } from 'react';
import { Check, Loader2, Shield, Sparkles } from 'lucide-react';
import { Modal } from '../../components/Modal';
import type { CustomNodeProposal, NodeTypeContract } from './types';

interface CustomNodeProposalModalProps {
  isOpen: boolean;
  onClose: () => void;
  onProposeNode: (description: string) => Promise<{
    proposal: CustomNodeProposal;
    similarCandidates: Array<NodeTypeContract & { score: number }>;
  }>;
  onRegisterNode: (contract: NodeTypeContract) => Promise<void>;
  onSelectExistingNode: (nodeType: string) => void;
}

export const CustomNodeProposalModal: React.FC<CustomNodeProposalModalProps> = ({
  isOpen,
  onClose,
  onProposeNode,
  onRegisterNode,
  onSelectExistingNode,
}) => {
  const [requestText, setRequestText] = useState('');
  const [proposal, setProposal] = useState<CustomNodeProposal | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const handleClose = () => {
    if (busy) return;
    setRequestText('');
    setProposal(null);
    setErr(null);
    onClose();
  };

  const handleAnalyze = async () => {
    if (!requestText.trim()) {
      setErr('Descreve a nova capacidade necessária.');
      return;
    }
    setBusy(true);
    setErr(null);
    try {
      const res = await onProposeNode(requestText.trim());
      setProposal(res.proposal);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleRegister = async () => {
    if (!proposal?.proposed_node) return;
    setBusy(true);
    setErr(null);
    try {
      await onRegisterNode(proposal.proposed_node);
      onSelectExistingNode(proposal.proposed_node.type_id);
      handleClose();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={handleClose}
      title="Análise & Criação de Novo Tipo de Nó"
      maxWidth="max-w-lg"
    >
      <div className="space-y-4">
        <p className="text-xs leading-relaxed text-slate-400">
          O JARVIS verifica primeiro toda a biblioteca existente para evitar redundâncias e só propõe um novo nó composto por primitivas seguras quando necessário.
        </p>

        <textarea
          rows={3}
          value={requestText}
          onChange={(e) => setRequestText(e.target.value)}
          placeholder="Ex: Consultar API de métricas + filtrar anomalias críticas + resumir com a Quinn"
          className="w-full rounded-lg border border-slate-800 bg-[#0f1722] px-3 py-2 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-400/50 focus:outline-none"
        />

        {proposal && (
          <div className="rounded-lg border border-slate-800 bg-[#0b111a] p-3.5 space-y-2.5 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-sky-300">
                {proposal.decision === 'propose_new'
                  ? 'Nova Capacidade Proposta'
                  : proposal.decision === 'configure_existing'
                  ? 'Reutilizar Nó Existente (Configuração)'
                  : 'Nó Existente Compatível'}
              </span>
              {proposal.matched_type_id && (
                <code className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300">
                  {proposal.matched_type_id}
                </code>
              )}
            </div>
            <p className="text-[11px] text-slate-300">{proposal.rationale}</p>
            {proposal.configuration_hint && (
              <div className="rounded border border-sky-400/25 bg-sky-500/10 p-2 text-[11px] text-sky-200">
                Dica: {proposal.configuration_hint}
              </div>
            )}

            {proposal.decision === 'propose_new' && proposal.proposed_node && (
              <div className="space-y-1.5 rounded border border-fuchsia-400/30 bg-fuchsia-500/10 p-2.5 text-[11px]">
                <div className="font-semibold text-fuchsia-200">
                  {proposal.proposed_node.name} (<code>{proposal.proposed_node.type_id}</code>)
                </div>
                <div className="text-slate-300">{proposal.proposed_node.description}</div>
                <div className="flex items-center gap-1.5 text-[10px] text-amber-200">
                  <Shield className="h-3 w-3" />
                  <span>
                    Permissões:{' '}
                    {proposal.proposed_node.required_permissions.length
                      ? proposal.proposed_node.required_permissions.join(', ')
                      : 'Nenhuma especial'}
                  </span>
                </div>
                <div className="text-[10px] font-mono text-slate-400">
                  Pipeline:{' '}
                  {proposal.proposed_node.primitive_pipeline
                    ?.map((p) => p.primitive_type)
                    .join(' -> ')}
                </div>
              </div>
            )}
          </div>
        )}

        {err && (
          <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
            {err}
          </div>
        )}

        <div className="flex justify-end gap-2 pt-1">
          <button
            type="button"
            disabled={busy}
            onClick={handleAnalyze}
            className="inline-flex items-center gap-1.5 rounded-lg border border-sky-400/40 bg-sky-500/15 px-3.5 py-2 text-xs font-semibold text-sky-200 hover:bg-sky-500/25 disabled:opacity-45 cursor-pointer"
          >
            {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
            <span>Consultar & Analisar</span>
          </button>

          {proposal?.matched_type_id && proposal.decision !== 'propose_new' && (
            <button
              type="button"
              onClick={() => {
                onSelectExistingNode(proposal.matched_type_id!);
                handleClose();
              }}
              className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/40 bg-emerald-500/20 px-3.5 py-2 text-xs font-semibold text-emerald-100 hover:bg-emerald-500/30 cursor-pointer"
            >
              <Check className="h-3.5 w-3.5" />
              <span>Adicionar Nó Recomendado</span>
            </button>
          )}

          {proposal?.decision === 'propose_new' && proposal.proposed_node && (
            <button
              type="button"
              disabled={busy}
              onClick={handleRegister}
              className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/40 bg-emerald-500/20 px-3.5 py-2 text-xs font-semibold text-emerald-100 hover:bg-emerald-500/30 disabled:opacity-45 cursor-pointer"
            >
              <Check className="h-3.5 w-3.5" />
              <span>Registar & Adicionar</span>
            </button>
          )}
        </div>
      </div>
    </Modal>
  );
};
