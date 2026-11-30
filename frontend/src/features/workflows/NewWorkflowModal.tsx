import React, { useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Ban,
  Check,
  History,
  Loader2,
  RotateCcw,
  Sparkles,
  Workflow,
} from 'lucide-react';
import { Modal } from '../../components/Modal';
import { createTransportRequestId } from '../../transport';
import { OllamaOnboardingPanel, useOllamaOnboarding } from '../ollama';
import type {
  InterviewQuestion,
  InterviewSessionRecord,
  WorkflowDetail,
  WorkflowGenerationProgressEvent,
  WorkflowGenerationStage,
} from './types';

interface NewWorkflowModalProps {
  isOpen: boolean;
  onClose: () => void;
  onCreateBlank: (name: string, description: string) => Promise<void>;
  onStartInterview: (name: string, description: string) => Promise<InterviewSessionRecord>;
  onAnswerInterview: (
    interviewId: string,
    answer: unknown,
    questionId?: string,
    idempotencyKey?: string,
  ) => Promise<InterviewSessionRecord>;
  onBackInterview: (interviewId: string) => Promise<InterviewSessionRecord>;
  onGenerateWorkflow: (
    interviewId: string,
    options?: { signal?: AbortSignal; requestId?: string },
  ) => Promise<WorkflowDetail>;
  onCancelGenerate?: (requestId: string) => Promise<boolean>;
  generationProgress?: WorkflowGenerationProgressEvent | null;
  resumableInterviews?: InterviewSessionRecord[];
}

const EXAMPLE_PROMPT =
  'Quero um Workflow que analise semanalmente os meus repositórios GitHub, identifique problemas, execute testes, peça ao Devon para analisar os problemas encontrados e produza um relatório com os resultados.';

const GENERATION_STAGES: Array<{
  id: WorkflowGenerationStage;
  index: number;
  label: string;
}> = [
  { id: 'context_prep', index: 1, label: '1. Preparação do contexto' },
  { id: 'ai_inference', index: 2, label: '2. Inferência da IA / geração dos nós' },
  { id: 'layout_and_validation', index: 3, label: '3. Layout e validação' },
  { id: 'persistence', index: 4, label: '4. Persistência' },
];

type GenerationOutcome = 'idle' | 'running' | 'cancelling' | 'cancelled' | 'error' | 'success';

export const NewWorkflowModal: React.FC<NewWorkflowModalProps> = ({
  isOpen,
  onClose,
  onCreateBlank,
  onStartInterview,
  onAnswerInterview,
  onBackInterview,
  onGenerateWorkflow,
  onCancelGenerate,
  generationProgress = null,
  resumableInterviews = [],
}) => {
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [interview, setInterview] = useState<InterviewSessionRecord | null>(null);
  const [currentAnswer, setCurrentAnswer] = useState<unknown>('');
  const [multiChoiceSelection, setMultiChoiceSelection] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [busyMessage, setBusyMessage] = useState<string | null>(null);
  const [buildingGraph, setBuildingGraph] = useState(false);
  const [generationOutcome, setGenerationOutcome] = useState<GenerationOutcome>('idle');
  const [readyInterviewId, setReadyInterviewId] = useState<string | null>(null);
  const [modalError, setModalError] = useState<string | null>(null);
  const ollamaOnboarding = useOllamaOnboarding();
  const inFlightRef = useRef(false);
  const generateAbortRef = useRef<AbortController | null>(null);
  const generateReqIdRef = useRef<string | null>(null);
  const stepIdemRef = useRef<{ turnKey: string; idemKey: string } | null>(null);

  const nextIdempotencyKey = (interviewId: string, questionId: string, historyLen: number) => {
    const turnKey = `${interviewId}:${questionId}:${historyLen}`;
    if (stepIdemRef.current?.turnKey === turnKey) {
      return stepIdemRef.current.idemKey;
    }
    const idemKey = `wfi_${interviewId}_${questionId}_${historyLen}_${Date.now()}`;
    stepIdemRef.current = { turnKey, idemKey };
    return idemKey;
  };

  const resetAll = () => {
    setName('');
    setDescription('');
    setInterview(null);
    setCurrentAnswer('');
    setMultiChoiceSelection([]);
    setBusy(false);
    setBusyMessage(null);
    setBuildingGraph(false);
    setGenerationOutcome('idle');
    setReadyInterviewId(null);
    setModalError(null);
    inFlightRef.current = false;
    generateAbortRef.current = null;
    generateReqIdRef.current = null;
    stepIdemRef.current = null;
  };

  const triggerCancelGeneration = async () => {
    const reqId = generateReqIdRef.current;
    const ctrl = generateAbortRef.current;
    if (!ctrl && !reqId) return;
    setGenerationOutcome('cancelling');
    if (reqId && onCancelGenerate) {
      void onCancelGenerate(reqId).catch(() => {});
    }
    if (ctrl && !ctrl.signal.aborted) {
      ctrl.abort('user_cancelled');
    }
  };

  const runTrackedGeneration = async (interviewId: string): Promise<boolean> => {
    const reqId = createTransportRequestId('workflow_ai_generate');
    const controller = new AbortController();
    generateAbortRef.current = controller;
    generateReqIdRef.current = reqId;
    setReadyInterviewId(interviewId);
    setBuildingGraph(true);
    setGenerationOutcome('running');
    setModalError(null);

    try {
      await onGenerateWorkflow(interviewId, {
        signal: controller.signal,
        requestId: reqId,
      });
      setGenerationOutcome('success');
      return true;
    } catch (err) {
      const code = (err as { code?: unknown } | null)?.code;
      const isCancelled =
        controller.signal.aborted ||
        code === 'ABORTED' ||
        (err instanceof Error && err.name === 'AbortError');
      if (isCancelled) {
        setGenerationOutcome('cancelled');
        setModalError(null);
        return false;
      }
      setGenerationOutcome('error');
      setModalError(err instanceof Error ? err.message : String(err));
      return false;
    } finally {
      generateAbortRef.current = null;
      generateReqIdRef.current = null;
      setBuildingGraph(false);
      setBusy(false);
      setBusyMessage(null);
      inFlightRef.current = false;
    }
  };

  const handleClose = () => {
    if (buildingGraph) {
      void triggerCancelGeneration();
      resetAll();
      onClose();
      return;
    }
    if (busy) return;
    resetAll();
    onClose();
  };

  const primeAnswerForQuestion = (q?: InterviewQuestion | null) => {
    if (!q) return;
    if (q.field_type === 'multi_choice') {
      setMultiChoiceSelection(Array.isArray(q.default_value) ? (q.default_value as string[]) : []);
      setCurrentAnswer([]);
    } else if (q.field_type === 'boolean') {
      setCurrentAnswer(typeof q.default_value === 'boolean' ? q.default_value : true);
    } else {
      setCurrentAnswer(q.default_value ?? (q.options?.[0]?.value ?? ''));
    }
  };

  const handleStartWithJarvis = async () => {
    if (inFlightRef.current) return;
    const cleanName = name.trim();
    const cleanDesc = description.trim();
    if (!cleanName || !cleanDesc) {
      setModalError('Preenche o nome e a descrição do objetivo do Workflow.');
      return;
    }
    inFlightRef.current = true;
    setModalError(null);
    setBusy(true);
    setBusyMessage('A analisar o objetivo e preparar a 1ª pergunta...');
    try {
      const sess = await onStartInterview(cleanName, cleanDesc);
      if (sess.status === 'ready') {
        const created = await runTrackedGeneration(sess.id);
        if (created) {
          resetAll();
          onClose();
        }
        return;
      }
      if (!sess.current_question || !sess.current_question.prompt?.trim()) {
        throw new Error('O assistente AI não formulou nenhuma pergunta de clarificação válida.');
      }
      setInterview(sess);
      primeAnswerForQuestion(sess.current_question);
    } catch (err) {
      setModalError(err instanceof Error ? err.message : String(err));
    } finally {
      if (!generateAbortRef.current) {
        inFlightRef.current = false;
        setBusy(false);
        setBusyMessage(null);
        setBuildingGraph(false);
      }
    }
  };

  const submitAnswerValue = async (val: unknown) => {
    if (!interview || !interview.current_question || inFlightRef.current) return;
    const q = interview.current_question;

    if (
      q.required &&
      (val === null ||
        val === undefined ||
        (typeof val === 'string' && !val.trim()) ||
        (Array.isArray(val) && val.length === 0))
    ) {
      setModalError('Esta resposta é obrigatória para continuar (ou clica em "Não sei / Escolhe tu").');
      return;
    }

    const idemKey = nextIdempotencyKey(interview.id, q.id, interview.history.length);
    inFlightRef.current = true;
    setModalError(null);
    setBusy(true);
    setBusyMessage('A processar resposta...');
    try {
      const nextSess = await onAnswerInterview(interview.id, val, q.id, idemKey);
      if (nextSess.status === 'ready') {
        setInterview(nextSess);
        const created = await runTrackedGeneration(nextSess.id);
        if (created) {
          resetAll();
          onClose();
        }
        return;
      }
      if (!nextSess.current_question || !nextSess.current_question.prompt?.trim()) {
        throw new Error('O assistente AI não formulou nenhuma pergunta de clarificação válida.');
      }
      stepIdemRef.current = null;
      setInterview(nextSess);
      primeAnswerForQuestion(nextSess.current_question);
    } catch (err) {
      setModalError(err instanceof Error ? err.message : String(err));
    } finally {
      if (!generateAbortRef.current) {
        inFlightRef.current = false;
        setBusy(false);
        setBusyMessage(null);
        setBuildingGraph(false);
      }
    }
  };

  const handleSubmitQuestion = async () => {
    if (!interview || !interview.current_question) return;
    const q = interview.current_question;
    const val = q.field_type === 'multi_choice' ? multiChoiceSelection : currentAnswer;
    await submitAnswerValue(val);
  };

  const handleDelegateToJarvis = async () => {
    await submitAnswerValue('Não sei, escolhe tu');
  };

  const handleResumeSavedInterview = async (saved: InterviewSessionRecord) => {
    if (inFlightRef.current) return;
    if (saved.status === 'ready') {
      inFlightRef.current = true;
      setBusy(true);
      setInterview(saved);
      const created = await runTrackedGeneration(saved.id);
      if (created) {
        resetAll();
        onClose();
      }
      return;
    }
    setInterview(saved);
    primeAnswerForQuestion(saved.current_question);
  };

  const handleGoBack = async () => {
    if (!interview || interview.history.length === 0 || inFlightRef.current) return;
    const prevEntry = interview.history[interview.history.length - 1];
    inFlightRef.current = true;
    setBusy(true);
    setModalError(null);
    try {
      const updated = await onBackInterview(interview.id);
      stepIdemRef.current = null;
      setInterview(updated);
      const q = updated.current_question;
      if (q?.field_type === 'multi_choice') {
        setMultiChoiceSelection(Array.isArray(prevEntry.answer) ? (prevEntry.answer as string[]) : []);
      } else {
        setCurrentAnswer(prevEntry.answer ?? '');
      }
    } catch (err) {
      setModalError(err instanceof Error ? err.message : String(err));
    } finally {
      inFlightRef.current = false;
      setBusy(false);
    }
  };

  const handleCreateBlank = async () => {
    const cleanName = name.trim();
    if (!cleanName) {
      setModalError('Define pelo menos o nome do Workflow.');
      return;
    }
    setBusy(true);
    setModalError(null);
    try {
      await onCreateBlank(cleanName, description.trim());
      resetAll();
      onClose();
    } catch (err) {
      setModalError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const renderQuestionField = (q: InterviewQuestion) => {
    if (q.field_type === 'single_choice' && q.options?.length) {
      return (
        <div className="space-y-2">
          {q.options.map((opt) => {
            const active = currentAnswer === opt.value;
            return (
              <button
                key={opt.value}
                type="button"
                onClick={() => setCurrentAnswer(opt.value)}
                className={`flex w-full items-start justify-between rounded-lg border p-3 text-left transition cursor-pointer ${
                  active
                    ? 'border-sky-400/60 bg-sky-500/15 text-sky-100'
                    : 'border-slate-800 bg-[#0f1722] text-slate-300 hover:border-slate-700'
                }`}
              >
                <div>
                  <div className="text-xs font-semibold">{opt.label}</div>
                  {opt.description && <div className="mt-0.5 text-[11px] text-slate-400">{opt.description}</div>}
                </div>
                {active && <Check className="mt-0.5 h-4 w-4 text-sky-400 shrink-0" />}
              </button>
            );
          })}
        </div>
      );
    }

    if (q.field_type === 'multi_choice' && q.options?.length) {
      return (
        <div className="space-y-2">
          {q.options.map((opt) => {
            const checked = multiChoiceSelection.includes(opt.value);
            return (
              <button
                key={opt.value}
                type="button"
                onClick={() =>
                  setMultiChoiceSelection((prev) =>
                    checked ? prev.filter((x) => x !== opt.value) : [...prev, opt.value],
                  )
                }
                className={`flex w-full items-start justify-between rounded-lg border p-3 text-left transition cursor-pointer ${
                  checked
                    ? 'border-sky-400/60 bg-sky-500/15 text-sky-100'
                    : 'border-slate-800 bg-[#0f1722] text-slate-300 hover:border-slate-700'
                }`}
              >
                <div>
                  <div className="text-xs font-semibold">{opt.label}</div>
                  {opt.description && <div className="mt-0.5 text-[11px] text-slate-400">{opt.description}</div>}
                </div>
                <span
                  className={`flex h-4 w-4 items-center justify-center rounded border ${
                    checked ? 'border-sky-400 bg-sky-400 text-slate-950' : 'border-slate-600'
                  }`}
                >
                  {checked && <Check className="h-3 w-3" />}
                </span>
              </button>
            );
          })}
        </div>
      );
    }

    if (q.field_type === 'boolean') {
      return (
        <div className="grid grid-cols-2 gap-3">
          {[
            { v: true, label: 'Sim, exigir / ativar' },
            { v: false, label: 'Não necessário' },
          ].map((item) => (
            <button
              key={String(item.v)}
              type="button"
              onClick={() => setCurrentAnswer(item.v)}
              className={`rounded-lg border p-3 text-xs font-semibold transition cursor-pointer ${
                currentAnswer === item.v
                  ? 'border-sky-400/60 bg-sky-500/15 text-sky-100'
                  : 'border-slate-800 bg-[#0f1722] text-slate-300 hover:border-slate-700'
              }`}
            >
              {item.label}
            </button>
          ))}
        </div>
      );
    }

    if (q.field_type === 'schedule') {
      return (
        <div className="space-y-2.5">
          <input
            type="text"
            value={String(currentAnswer || '')}
            onChange={(e) => setCurrentAnswer(e.target.value)}
            placeholder={q.placeholder || 'Ex: Semanal às segundas às 09:00 ou `0 9 * * 1`'}
            className="w-full rounded-lg border border-slate-800 bg-[#0f1722] px-3 py-2 text-xs text-slate-100 focus:border-sky-400/50 focus:outline-none"
          />
          <div className="flex flex-wrap gap-1.5">
            {[
              { label: 'Semanal (Seg 09:00)', value: 'Semanal às segundas às 09:00 UTC (0 9 * * 1)' },
              { label: 'Diário (09:00)', value: 'Todos os dias às 09:00 UTC (0 9 * * *)' },
              { label: 'Manual', value: 'Apenas execução manual sob pedido' },
            ].map((p) => (
              <button
                key={p.label}
                type="button"
                onClick={() => setCurrentAnswer(p.value)}
                className="rounded-md border border-slate-800 bg-[#0f1722] px-2.5 py-1 text-[11px] text-slate-300 hover:border-sky-400/40 cursor-pointer"
              >
                {p.label}
              </button>
            ))}
          </div>
        </div>
      );
    }

    if (q.field_type === 'number') {
      return (
        <input
          type="number"
          value={currentAnswer === '' ? '' : Number(currentAnswer)}
          onChange={(e) => setCurrentAnswer(e.target.value === '' ? '' : Number(e.target.value))}
          placeholder={q.placeholder || 'Introduz um número'}
          className="w-full rounded-lg border border-slate-800 bg-[#0f1722] px-3 py-2 text-xs text-slate-100 focus:border-sky-400/50 focus:outline-none"
        />
      );
    }

    return (
      <input
        type="text"
        value={String(currentAnswer || '')}
        onChange={(e) => setCurrentAnswer(e.target.value)}
        placeholder={q.placeholder || 'Escreve a tua resposta...'}
        onKeyDown={(e) => {
          if (e.key === 'Enter') {
            e.preventDefault();
            void handleSubmitQuestion();
          }
        }}
        className="w-full rounded-lg border border-slate-800 bg-[#0f1722] px-3 py-2 text-xs text-slate-100 focus:border-sky-400/50 focus:outline-none"
      />
    );
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={handleClose}
      title={interview ? `Entrevista JARVIS — ${interview.name}` : 'Novo Workflow'}
      maxWidth="max-w-xl"
    >
      {buildingGraph || generationOutcome === 'cancelled' || (generationOutcome === 'error' && readyInterviewId) ? (
        <div data-testid="workflow-generation-panel" className="py-4 space-y-4">
          <div className="flex items-start justify-between gap-3">
            <div className="flex items-center gap-3">
              <div
                className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border ${
                  generationOutcome === 'cancelled'
                    ? 'border-amber-400/40 bg-amber-500/15 text-amber-300'
                    : generationOutcome === 'error'
                      ? 'border-rose-400/40 bg-rose-500/15 text-rose-300'
                      : 'border-sky-400/35 bg-sky-500/15 text-sky-300'
                }`}
              >
                {generationOutcome === 'cancelled' ? (
                  <Ban className="h-5 w-5" />
                ) : generationOutcome === 'error' ? (
                  <AlertTriangle className="h-5 w-5" />
                ) : (
                  <Loader2 className="h-5 w-5 animate-spin" />
                )}
              </div>
              <div>
                <div className="text-sm font-semibold text-white">
                  {generationOutcome === 'cancelling'
                    ? 'A cancelar geração...'
                    : generationOutcome === 'cancelled'
                      ? 'Geração cancelada'
                      : generationOutcome === 'error'
                        ? 'Falha na geração do workflow'
                        : 'A construir o Workflow validado...'}
                </div>
                <p className="text-xs text-slate-400 mt-0.5">
                  {generationOutcome === 'cancelled'
                    ? 'Pedido interrompido de forma segura. Nenhum grafo parcial foi gravado na base de dados.'
                    : generationOutcome === 'error'
                      ? (modalError || 'Ocorreu um erro durante a geração do grafo.')
                      : (generationProgress?.message || 'A iniciar preparação do pedido...')}
                </p>
              </div>
            </div>
          </div>

          {/* Real 4-stage progress telemetry (no invented percentages) */}
          <div className="rounded-xl border border-slate-800/90 bg-[#0b111a] p-3.5 space-y-2.5">
            {GENERATION_STAGES.map((st) => {
              const evForReq =
                generationProgress &&
                (!generateReqIdRef.current || generationProgress.request_id === generateReqIdRef.current)
                  ? generationProgress
                  : null;
              const currentIdx = evForReq?.stage_index ?? (buildingGraph ? 1 : 0);
              const isCompleted =
                evForReq &&
                (evForReq.stage_index > st.index ||
                  (evForReq.stage_index === st.index && evForReq.status === 'completed'));
              const isCurrent = evForReq
                ? evForReq.stage_index === st.index && evForReq.status === 'active'
                : buildingGraph && st.index === 1;
              const isCancelledHere =
                evForReq?.stage_index === st.index && evForReq?.status === 'cancelled';
              const isFailedHere =
                evForReq?.stage_index === st.index && evForReq?.status === 'failed';

              const showQuantifiable =
                isCurrent &&
                evForReq?.progress_kind === 'quantifiable' &&
                evForReq.percent !== null &&
                evForReq.percent !== undefined;

              const nodesDetected =
                st.id === 'ai_inference' &&
                evForReq?.stage === 'ai_inference' &&
                typeof evForReq.metrics?.nodes_detected === 'number' &&
                evForReq.metrics.nodes_detected > 0
                  ? evForReq.metrics.nodes_detected
                  : null;

              return (
                <div
                  key={st.id}
                  data-testid={`gen-stage-${st.id}`}
                  className={`flex items-center justify-between rounded-lg border px-3 py-2 text-xs transition ${
                    isCompleted
                      ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200'
                      : isCancelledHere
                        ? 'border-amber-500/35 bg-amber-500/10 text-amber-200'
                        : isFailedHere
                          ? 'border-rose-500/35 bg-rose-500/10 text-rose-200'
                          : isCurrent
                            ? 'border-sky-400/40 bg-sky-500/10 text-sky-100'
                            : 'border-slate-800/70 bg-[#080c12] text-slate-500'
                  }`}
                >
                  <div className="flex items-center gap-2">
                    {isCompleted ? (
                      <Check className="h-3.5 w-3.5 text-emerald-400 shrink-0" />
                    ) : isCancelledHere ? (
                      <Ban className="h-3.5 w-3.5 text-amber-300 shrink-0" />
                    ) : isFailedHere ? (
                      <AlertTriangle className="h-3.5 w-3.5 text-rose-400 shrink-0" />
                    ) : isCurrent ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin text-sky-300 shrink-0" />
                    ) : (
                      <span className="h-2 w-2 rounded-full bg-slate-700 mx-0.5 shrink-0" />
                    )}
                    <span className="font-medium">{st.label}</span>
                  </div>

                  <div className="text-[11px] font-mono">
                    {isCompleted ? (
                      <span className="text-emerald-300">Concluído</span>
                    ) : isCancelledHere ? (
                      <span className="text-amber-300">Cancelado</span>
                    ) : isFailedHere ? (
                      <span className="text-rose-300">Falhou</span>
                    ) : showQuantifiable ? (
                      <span className="text-sky-300">
                        {evForReq?.completed_units ?? 0}/{evForReq?.total_units ?? 0} ({evForReq?.percent?.toFixed(0)}%)
                      </span>
                    ) : nodesDetected !== null ? (
                      <span className="text-sky-300">{nodesDetected} nó(s) gerados...</span>
                    ) : isCurrent ? (
                      <span className="text-sky-300">Em curso...</span>
                    ) : currentIdx > st.index ? null : (
                      <span>A aguardar</span>
                    )}
                  </div>
                </div>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
            {buildingGraph ? (
              <button
                type="button"
                data-testid="cancel-workflow-generation-btn"
                disabled={generationOutcome === 'cancelling'}
                onClick={() => void triggerCancelGeneration()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-400/45 bg-rose-500/20 px-3.5 py-2 text-xs font-semibold text-rose-100 hover:bg-rose-500/30 disabled:opacity-50 cursor-pointer"
              >
                <Ban className="h-3.5 w-3.5" />
                <span>{generationOutcome === 'cancelling' ? 'A cancelar...' : 'Cancelar'}</span>
              </button>
            ) : (
              <>
                <button
                  type="button"
                  onClick={() => {
                    resetAll();
                    onClose();
                  }}
                  className="rounded-lg border border-slate-700 bg-[#0f1722] px-3 py-2 text-xs font-medium text-slate-300 hover:text-white cursor-pointer"
                >
                  Fechar
                </button>
                {readyInterviewId && (
                  <button
                    type="button"
                    data-testid="retry-workflow-generation-btn"
                    onClick={() => {
                      inFlightRef.current = true;
                      setBusy(true);
                      void runTrackedGeneration(readyInterviewId).then((ok) => {
                        if (ok) {
                          resetAll();
                          onClose();
                        }
                      });
                    }}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-sky-400/45 bg-sky-500/20 px-4 py-2 text-xs font-semibold text-sky-100 hover:bg-sky-500/30 cursor-pointer"
                  >
                    <RotateCcw className="h-3.5 w-3.5" />
                    <span>Tentar Novamente</span>
                  </button>
                )}
              </>
            )}
          </div>
        </div>
      ) : !interview ? (
        <div className="space-y-4">
          {ollamaOnboarding.supported &&
            ((ollamaOnboarding.diagnostic && ollamaOnboarding.diagnostic.state !== 'installed_and_ready') ||
              ollamaOnboarding.pullStatus?.active) && (
              <OllamaOnboardingPanel onboarding={ollamaOnboarding} compact />
            )}

          <div>
            <label className="mb-1.5 block text-xs font-semibold text-slate-200">
              Nome do Workflow
            </label>
            <input
              type="text"
              data-testid="new-workflow-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Ex: Auditoria Semanal GitHub + Devon"
              className="w-full rounded-lg border border-slate-800 bg-[#0f1722] px-3 py-2 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-400/60 focus:outline-none"
            />
          </div>

          <div>
            <div className="mb-1.5 flex items-center justify-between">
              <label className="text-xs font-semibold text-slate-200">Descrição do objetivo</label>
              <button
                type="button"
                onClick={() => {
                  if (!name.trim()) setName('Auditoria Semanal Repositórios GitHub');
                  setDescription(EXAMPLE_PROMPT);
                }}
                className="text-[11px] text-sky-400 hover:text-sky-300 cursor-pointer"
              >
                Usar exemplo
              </button>
            </div>
            <textarea
              rows={5}
              data-testid="new-workflow-description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Descreve o que pretendes que este Workflow faça..."
              className="w-full rounded-lg border border-slate-800 bg-[#0f1722] px-3 py-2.5 text-xs leading-relaxed text-slate-100 placeholder:text-slate-500 focus:border-sky-400/60 focus:outline-none"
            />
          </div>

          {resumableInterviews.length > 0 && (
            <div className="rounded-lg border border-sky-500/30 bg-sky-500/10 p-2.5 space-y-1.5">
              <div className="flex items-center gap-1.5 text-[11px] font-medium text-sky-300">
                <History className="h-3.5 w-3.5" />
                <span>Sessões anteriores em curso</span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {resumableInterviews.slice(0, 2).map((saved) => (
                  <button
                    key={saved.id}
                    type="button"
                    disabled={busy}
                    onClick={() => void handleResumeSavedInterview(saved)}
                    className="rounded-md border border-sky-400/35 bg-[#0f1722] px-2.5 py-1 text-[11px] text-slate-200 hover:border-sky-400/70 hover:text-white cursor-pointer"
                  >
                    Retomar: {saved.name} ({saved.history.length} resp.)
                  </button>
                ))}
              </div>
            </div>
          )}

          {modalError && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              {modalError}
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-2 pt-2">
            <button
              type="button"
              disabled={busy}
              onClick={handleCreateBlank}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#0f1722] px-3 py-2 text-xs font-medium text-slate-300 hover:border-slate-600 hover:text-white disabled:opacity-45 cursor-pointer"
            >
              <Workflow className="h-3.5 w-3.5" />
              <span>Criar Canvas Vazio</span>
            </button>

            <button
              type="button"
              data-testid="new-workflow-start-btn"
              disabled={busy}
              onClick={handleStartWithJarvis}
              className="inline-flex items-center gap-2 rounded-lg border border-sky-400/45 bg-sky-500/20 px-4 py-2 text-xs font-semibold text-sky-100 hover:bg-sky-500/30 disabled:opacity-45 cursor-pointer"
            >
              {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5 text-sky-300" />}
              <span>{busy && busyMessage ? busyMessage : 'Iniciar Criação'}</span>
            </button>
          </div>
        </div>
      ) : (
        <div className="space-y-4">
          <div className="flex items-center justify-between text-[11px] text-slate-400">
            <span>Pergunta {interview.history.length + 1}</span>
            <span>Esclarecimento contextual do pedido</span>
          </div>

          {interview.current_question && (
            <div className="space-y-3 rounded-xl border border-slate-800/90 bg-[#0b111a] p-4">
              <p
                data-testid="interview-question-prompt"
                className="text-sm font-medium leading-relaxed text-white"
              >
                {interview.current_question.prompt}
              </p>
              {interview.current_question.help_text && (
                <p className="text-[11px] text-slate-400">{interview.current_question.help_text}</p>
              )}
              {renderQuestionField(interview.current_question)}
            </div>
          )}

          {interview.clarification_state &&
            interview.clarification_state.technical_decisions.length > 0 && (
              <div className="rounded-lg border border-emerald-500/25 bg-emerald-500/5 px-3 py-2 text-[11px] text-emerald-200/90">
                <span className="font-semibold text-emerald-300">Decisões autónomas JARVIS: </span>
                {interview.clarification_state.technical_decisions
                  .slice(0, 2)
                  .map((td) => td.decision)
                  .join(' • ')}
              </div>
            )}

          {modalError && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              {modalError}
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-2 pt-2">
            <button
              type="button"
              disabled={busy || interview.history.length === 0}
              onClick={handleGoBack}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#0f1722] px-3 py-2 text-xs font-medium text-slate-300 hover:text-white disabled:opacity-40 cursor-pointer"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              <span>Anterior</span>
            </button>

            <div className="flex items-center gap-2">
              <button
                type="button"
                data-testid="interview-delegate-btn"
                disabled={busy}
                onClick={() => void handleDelegateToJarvis()}
                title="Deixa o JARVIS escolher a opção técnica mais segura"
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#0f1722] px-3 py-2 text-xs font-medium text-slate-300 hover:border-sky-400/50 hover:text-white disabled:opacity-45 cursor-pointer"
              >
                <span>Não sei / Escolhe tu</span>
              </button>

              <button
                type="button"
                data-testid="interview-continue-btn"
                disabled={busy}
                onClick={handleSubmitQuestion}
                className="inline-flex items-center gap-2 rounded-lg border border-sky-400/45 bg-sky-500/20 px-4 py-2 text-xs font-semibold text-sky-100 hover:bg-sky-500/30 disabled:opacity-45 cursor-pointer"
              >
                {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ArrowRight className="h-3.5 w-3.5" />}
                <span>{busy && busyMessage ? busyMessage : 'Continuar'}</span>
              </button>
            </div>
          </div>
        </div>
      )}
    </Modal>
  );
};
