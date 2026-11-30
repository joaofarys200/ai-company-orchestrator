import React, { useEffect, useRef, useState } from 'react';
import {
  ShieldAlert,
  ShieldCheck,
  AlertTriangle,
  Lock,
  Clock,
  Terminal,
  RefreshCw,
  X,
  HelpCircle,
  Info,
} from 'lucide-react';
import { Modal } from '../../components/Modal';
import { usePermissionStore } from './PermissionStore';
import { useAppSession } from '../../context/AppSessionContext';
import type { PermissionRiskLevel } from '../../protocol/websocket';

export const PermissionApprovalModal: React.FC = () => {
  const {
    currentRequest,
    modalOpen,
    decisionErrors,
    setModalOpen,
    clearDecisionError,
  } = usePermissionStore();
  const { approvePermissionRequest, denyPermissionRequest } = useAppSession();
  const [submitting, setSubmitting] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const [criteriaWarning, setCriteriaWarning] = useState<string | null>(null);
  const inFlightRef = useRef(false);

  const currentReqId = currentRequest?.request_id ?? null;
  useEffect(() => {
    setLocalError(null);
    setCriteriaWarning(null);
    inFlightRef.current = false;
    setSubmitting(false);
  }, [currentReqId]);

  if (!modalOpen || !currentRequest) {
    return null;
  }

  const isBlockedByPolicy =
    currentRequest.status === 'BLOCKED_BY_POLICY' ||
    currentRequest.risk_level === 'CRITICAL_MUTATION';

  const isAdminRequired = currentRequest.status === 'ADMIN_PRIVILEGE_REQUIRED';
  const isInstallationRequired =
    currentRequest.status === 'INSTALLATION_REQUIRED' ||
    currentRequest.installation_required;
  const backendError = decisionErrors[currentRequest.request_id] || null;
  const activeError = localError || backendError;

  const handleApprove = async () => {
    if (inFlightRef.current || submitting || isBlockedByPolicy) return;
    inFlightRef.current = true;
    setSubmitting(true);
    setCriteriaWarning(null);
    setLocalError(null);
    const reqId = currentRequest.request_id;
    clearDecisionError(reqId);
    try {
      const result = await approvePermissionRequest(
        reqId,
        currentRequest.project_id || undefined,
        currentRequest.mission_id || undefined
      );
      if (!result.ok) {
        setLocalError(result.error || 'O servidor não confirmou a autorização deste pedido.');
      }
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : String(err));
    } finally {
      inFlightRef.current = false;
      setSubmitting(false);
    }
  };

  const handleDeny = async () => {
    if (inFlightRef.current || submitting) return;
    inFlightRef.current = true;
    setSubmitting(true);
    setCriteriaWarning(null);
    setLocalError(null);
    const reqId = currentRequest.request_id;
    clearDecisionError(reqId);
    try {
      const result = await denyPermissionRequest(
        reqId,
        'Recusado pelo operador humano',
        currentRequest.project_id || undefined,
        currentRequest.mission_id || undefined
      );
      if (!result.ok) {
        setLocalError(result.error || 'O servidor não confirmou a recusa deste pedido.');
      }
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : String(err));
    } finally {
      inFlightRef.current = false;
      setSubmitting(false);
    }
  };

  const handleUseLimitedFallback = () => {
    if (currentRequest.fallback_satisfies_acceptance_criteria === false) {
      setCriteriaWarning('A alternativa não cumpre todos os requisitos.');
      return;
    }
    void handleDeny();
  };

  const getRiskBadge = (risk: PermissionRiskLevel) => {
    switch (risk) {
      case 'READ_ONLY':
        return (
          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11px] font-medium bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">
            <ShieldCheck className="w-3.5 h-3.5" />
            READ ONLY
          </span>
        );
      case 'LOW_RISK_MUTATION':
        return (
          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11px] font-medium bg-cyan-500/10 text-cyan-400 border border-cyan-500/20">
            <HelpCircle className="w-3.5 h-3.5" />
            LOW RISK
          </span>
        );
      case 'HIGH_RISK_MUTATION':
        return (
          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11px] font-medium bg-amber-500/10 text-amber-400 border border-amber-500/20">
            <AlertTriangle className="w-3.5 h-3.5" />
            HIGH RISK
          </span>
        );
      case 'CRITICAL_MUTATION':
      default:
        return (
          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11px] font-medium bg-rose-500/10 text-rose-400 border border-rose-500/20">
            <Lock className="w-3.5 h-3.5" />
            CRITICAL
          </span>
        );
    }
  };

  return (
    <Modal
      isOpen={Boolean(modalOpen && currentRequest)}
      onClose={() => {
        if (isBlockedByPolicy) setModalOpen(false);
      }}
      title="Autorização JARVIS"
      hideHeader
      disableBackdropClose={!isBlockedByPolicy}
      size="xl"
      scrollable={false}
    >
      <div className="-m-5 text-slate-200 font-sans">
          {/* Header */}
          <div className="flex items-center justify-between px-6 py-4.5 border-b border-slate-800/90 bg-[#080c12]/60">
            <div className="flex items-center gap-3">
              <div
                className={`w-9 h-9 rounded-lg flex items-center justify-center border ${
                  isBlockedByPolicy
                    ? 'bg-rose-500/15 border-rose-500/30 text-rose-300'
                    : 'bg-amber-500/15 border-amber-500/30 text-amber-300'
                }`}
              >
                {isBlockedByPolicy ? (
                  <ShieldAlert className="w-5 h-5" />
                ) : (
                  <AlertTriangle className="w-5 h-5" />
                )}
              </div>
              <div>
                <h3 className="text-base font-semibold text-white tracking-tight">
                  JARVIS precisa da tua autorização
                </h3>
                <div className="text-xs text-amber-400/90 font-medium mt-0.5">
                  Esta alteração requer uma ferramenta externa.
                </div>
                <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-400 font-mono mt-0.5">
                  <span>ID: {currentRequest.request_id}</span>
                  {currentRequest.agent_id && (
                    <>
                      <span>•</span>
                      <span>Origem: {currentRequest.agent_id}</span>
                    </>
                  )}
                  {currentRequest.project_id && (
                    <>
                      <span>•</span>
                      <span>Projeto: {currentRequest.project_id}</span>
                    </>
                  )}
                  {currentRequest.mission_id && (
                    <>
                      <span>•</span>
                      <span>Missão: {currentRequest.mission_id}</span>
                    </>
                  )}
                </div>
              </div>
            </div>

            {isBlockedByPolicy && (
              <button
                onClick={() => setModalOpen(false)}
                className="text-slate-400 hover:text-white p-1 rounded-md hover:bg-slate-800 transition-colors cursor-pointer"
                title="Fechar"
              >
                <X className="w-5 h-5" />
              </button>
            )}
          </div>

          {/* Body */}
          <div className="max-h-[68vh] overflow-y-auto p-6 space-y-4 text-xs sm:text-sm">
            {/* Erro real de confirmação no servidor */}
            {activeError && (
              <div
                data-testid="permission-decision-error"
                className="p-3.5 rounded-lg bg-rose-500/15 border border-rose-500/40 text-rose-200 text-xs flex items-start gap-3"
              >
                <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
                <div>
                  <div className="font-semibold text-rose-300">
                    Falha ao confirmar decisão de autorização
                  </div>
                  <p className="text-rose-200/90 leading-relaxed font-sans mt-0.5">
                    {activeError}
                  </p>
                </div>
              </div>
            )}

            {/* Aviso de Bloqueio por Política */}
            {isBlockedByPolicy && (
              <div className="p-4 rounded-lg bg-rose-500/10 border border-rose-500/30 text-rose-200 text-xs flex items-start gap-3">
                <Lock className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
                <div className="space-y-1">
                  <div className="font-semibold text-rose-300">
                    Esta operação está bloqueada pela política de segurança atual.
                  </div>
                  <p className="text-rose-200/90 leading-relaxed font-sans">
                    {currentRequest.policy_reason ||
                      'Mutações críticas ou comandos com impacto estrutural no anfitrião não são permitidos pelo JARVIS Sentinel.'}
                  </p>
                </div>
              </div>
            )}

            {/* Aviso de Critérios Violados pela Alternativa */}
            {criteriaWarning && (
              <div className="p-3.5 rounded-lg bg-rose-500/15 border border-rose-500/35 text-rose-200 text-xs flex items-start gap-3">
                <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
                <div>
                  <div className="font-semibold text-rose-300">
                    A alternativa não cumpre todos os requisitos.
                  </div>
                  <p className="text-rose-200/90 leading-relaxed font-sans mt-0.5">
                    {currentRequest.fallback_limitations ||
                      'A solução alternativa não executa varredura ativa nem satisfaz a totalidade dos critérios de aceitação. A operação permanece bloqueada.'}
                  </p>
                </div>
              </div>
            )}

            {/* Aviso de Requisito de Administrador do Windows */}
            {isAdminRequired && (
              <div className="p-3.5 rounded-lg bg-amber-500/15 border border-amber-500/35 text-amber-200 text-xs flex items-start gap-3">
                <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
                <div>
                  <div className="font-semibold text-amber-300">
                    É necessária autorização administrativa do Windows.
                  </div>
                  <p className="text-amber-200/80 leading-relaxed font-sans">
                    A ferramenta requer privilégios elevados no sistema anfitrião. A aprovação
                    humana foi registada, mas o processo deve ser iniciado como Administrador.
                  </p>
                </div>
              </div>
            )}

            {/* Aviso de Instalação Necessária */}
            {isInstallationRequired && (
              <div className="p-3.5 rounded-lg bg-cyan-500/15 border border-cyan-500/35 text-cyan-200 text-xs flex items-start gap-3">
                <Terminal className="w-4 h-4 text-cyan-400 shrink-0 mt-0.5" />
                <div>
                  <div className="font-semibold text-cyan-300">
                    Instalação de Dependência Necessária
                  </div>
                  <p className="text-cyan-200/80 leading-relaxed font-sans">
                    A ferramenta não foi encontrada localmente. É necessário autorizar a instalação
                    oficial antes de prosseguir com a execução.
                  </p>
                </div>
              </div>
            )}

            {/* Tabela de Dados Estruturados */}
            <div className="bg-black/40 rounded-lg border border-white/8 p-4 space-y-3 text-xs font-mono">
              <div className="flex items-center justify-between">
                <span className="text-stone-400">Ferramenta:</span>
                <span className="text-white font-semibold text-sm">
                  {currentRequest.tool_name}
                </span>
              </div>

              <div className="flex items-center justify-between">
                <span className="text-stone-400">Risco:</span>
                <div>{getRiskBadge(currentRequest.risk_level)}</div>
              </div>

              {currentRequest.required_for && (
                <div>
                  <span className="text-stone-400 block mb-1">Necessidade:</span>
                  <p className="text-stone-200 font-sans text-xs bg-white/[0.03] p-2.5 rounded border border-white/5 leading-relaxed">
                    {currentRequest.required_for}
                  </p>
                </div>
              )}

              <div>
                <span className="text-stone-400 block mb-1">Porque:</span>
                <p className="text-stone-200 font-sans text-xs bg-white/[0.03] p-2.5 rounded border border-white/5 leading-relaxed">
                  {currentRequest.reason}
                </p>
              </div>

              <div className="flex items-center justify-between">
                <span className="text-stone-400">Estado:</span>
                <span className="text-amber-300 font-medium">
                  {isInstallationRequired
                    ? `${currentRequest.tool_name} não está instalado`
                    : currentRequest.status}
                </span>
              </div>

              <div className="flex items-center justify-between">
                <span className="text-stone-400">Privilégios Necessários:</span>
                <span className="text-stone-300 font-semibold">
                  {currentRequest.required_privileges}
                </span>
              </div>

              <div>
                <span className="text-stone-400 block mb-1">Impacto / Recursos Afetados:</span>
                <div className="text-stone-300 font-sans text-xs bg-white/[0.03] p-2 rounded border border-white/5">
                  {currentRequest.affected_resources.length > 0
                    ? currentRequest.affected_resources.join(', ')
                    : 'Sistema local de desenvolvimento'}
                </div>
              </div>

              {(currentRequest.alternative_available || currentRequest.fallback_description) && (
                <div className="pt-2 border-t border-white/8 space-y-2">
                  <span className="text-stone-400 block">Alternativa:</span>
                  <div className="p-2.5 rounded bg-white/[0.03] border border-white/10 text-stone-300 font-sans text-xs">
                    <span className="font-mono text-cyan-300">{currentRequest.fallback || currentRequest.fallback_description}</span>
                  </div>

                  {currentRequest.fallback_limitations && (
                    <div>
                      <span className="text-stone-400 block mb-1">Limitação da alternativa:</span>
                      <div className="p-2.5 rounded bg-amber-500/10 border border-amber-500/20 text-amber-300 font-sans text-xs flex items-start gap-2">
                        <Info className="w-3.5 h-3.5 shrink-0 text-amber-400 mt-0.5" />
                        <span>{currentRequest.fallback_limitations}</span>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* Scope / Expiration Footer */}
            <div className="flex items-center justify-between text-[11px] text-stone-400 px-1">
              <span className="flex items-center gap-1.5">
                <Clock className="w-3.5 h-3.5 text-stone-400" />
                <span>Autorização com escopo específico e temporário</span>
              </span>
              <span>Expira em: 5 minutos</span>
            </div>
          </div>

          {/* Actions / Buttons */}
          <div className="px-6 py-4 border-t border-slate-800/90 bg-[#080c12]/60 flex items-center justify-end gap-2 sm:gap-3 flex-wrap">
            {isBlockedByPolicy ? (
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                className="px-4 py-2 text-xs font-semibold rounded-lg bg-[#0f1722] border border-slate-700 hover:bg-slate-800 text-white transition-all cursor-pointer"
              >
                Compreendido
              </button>
            ) : (
              <>
                <button
                  type="button"
                  disabled={submitting}
                  onClick={handleDeny}
                  className="px-4 py-2 text-xs font-semibold rounded-lg border border-slate-700 bg-[#0f1722] hover:bg-slate-800 text-slate-300 hover:text-white transition-all disabled:opacity-50 cursor-pointer"
                >
                  Cancelar
                </button>

                {(currentRequest.alternative_available || currentRequest.fallback_description) && (
                  <button
                    type="button"
                    disabled={submitting}
                    onClick={handleUseLimitedFallback}
                    className="px-3.5 py-2 text-xs font-medium rounded-lg border border-amber-500/30 bg-amber-500/10 hover:bg-amber-500/20 text-amber-300 transition-all disabled:opacity-50 cursor-pointer"
                  >
                    Usar alternativa limitada
                  </button>
                )}

                <button
                  type="button"
                  disabled={submitting}
                  onClick={handleApprove}
                  className="px-5 py-2 text-xs font-semibold rounded-lg bg-sky-500 hover:bg-sky-400 text-slate-950 transition-all flex items-center gap-2 disabled:opacity-50 cursor-pointer"
                >
                  {submitting && <RefreshCw className="w-3.5 h-3.5 animate-spin" />}
                  <span>Autorizar {currentRequest.tool_name}</span>
                </button>
              </>
            )}
          </div>
      </div>
    </Modal>
  );
};
