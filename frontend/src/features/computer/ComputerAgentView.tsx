import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Eye,
  Loader2,
  Monitor,
  Pause,
  Play,
  Send,
  ShieldAlert,
  ShieldCheck,
  Square,
  Target,
} from 'lucide-react';
import { useAppSession } from '../../context/AppSessionContext';
import { useOperationSyncStore } from '../sync/operationSyncStore';
import { usePermissionStore } from '../permissions/PermissionStore';

interface NormalizedTarget {
  index: number;
  label: string;
  role: string;
  identifier: string;
  bounds?: { left: number; top: number; width: number; height: number };
}

function extractTargetBounds(
  el: Record<string, unknown>,
  screenWidth: number,
  screenHeight: number
): NormalizedTarget['bounds'] | undefined {
  const rawRect = (el.rect ?? el.bounds ?? el.bbox ?? el.bounding_rect) as
    | Record<string, unknown>
    | undefined;
  const x = Number(rawRect?.x ?? rawRect?.left ?? el.x ?? el.left);
  const y = Number(rawRect?.y ?? rawRect?.top ?? el.y ?? el.top);
  const w = Number(rawRect?.width ?? rawRect?.w ?? el.width);
  const h = Number(rawRect?.height ?? rawRect?.h ?? el.height);
  if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(w) || !Number.isFinite(h)) {
    return undefined;
  }
  if (w <= 0 || h <= 0 || screenWidth <= 0 || screenHeight <= 0) {
    return undefined;
  }
  return {
    left: Math.max(0, Math.min(96, (x / screenWidth) * 100)),
    top: Math.max(0, Math.min(94, (y / screenHeight) * 100)),
    width: Math.max(2, Math.min(100, (w / screenWidth) * 100)),
    height: Math.max(2, Math.min(100, (h / screenHeight) * 100)),
  };
}

export const ComputerAgentView: React.FC = () => {
  const {
    isConnected,
    computerContext,
    refreshComputerContext,
    cancelActionOperation,
    approvePermissionRequest,
    denyPermissionRequest,
    sendDirective,
  } = useAppSession();
  const syncState = useOperationSyncStore();
  const { pendingRequests, decisionErrors } = usePermissionStore();

  const [instruction, setInstruction] = useState('');
  const [selectedTargetIdx, setSelectedTargetIdx] = useState<number | null>(null);
  const [actionBusyMessage, setActionBusyMessage] = useState<string | null>(null);
  const [stopNotice, setStopNotice] = useState<string | null>(null);
  const [submittingIds, setSubmittingIds] = useState<Record<string, boolean>>({});

  const handlePermissionDecision = useCallback(
    async (requestId: string, decision: 'approve' | 'deny') => {
      setSubmittingIds((prev) => ({ ...prev, [requestId]: true }));
      try {
        if (decision === 'approve') {
          await approvePermissionRequest(requestId);
        } else {
          await denyPermissionRequest(requestId, 'Rejeitado na vista Ecrã');
        }
      } finally {
        setSubmittingIds((prev) => ({ ...prev, [requestId]: false }));
      }
    },
    [approvePermissionRequest, denyPermissionRequest]
  );

  const liveContext = computerContext ?? syncState.computerContext;
  const observed = liveContext?.observed_state ?? null;
  const inferred = liveContext?.inferred_state ?? null;
  const expected = liveContext?.expected_state ?? null;
  const perceptionLoop = liveContext?.perception_loop ?? null;

  const isContinuousRunning = Boolean(perceptionLoop?.running && !perceptionLoop?.paused);

  const computerOperations = useMemo(
    () =>
      syncState.operations
        .filter((op) => op.action.startsWith('computer.') || op.action.includes('computer'))
        .slice(0, 12),
    [syncState.operations]
  );

  const activeComputerOps = useMemo(
    () =>
      computerOperations.filter(
        (op) => op.state === 'ACCEPTED' || op.state === 'RUNNING' || op.state === 'WAITING_APPROVAL'
      ),
    [computerOperations]
  );

  const screenWidth = Math.max(1, observed?.screen_size?.width || 1920);
  const screenHeight = Math.max(1, observed?.screen_size?.height || 1080);

  const isJarvisWindowFocused = Boolean(
    observed?.active_window_title && observed.active_window_title.toUpperCase().includes('JARVIS')
  );

  const otherVisibleWindows = useMemo(() => {
    const raw = Array.isArray(observed?.visible_windows) ? observed.visible_windows : [];
    const seen = new Set<string>();
    const filtered: string[] = [];
    for (const item of raw) {
      const title = String(item || '').trim();
      if (!title) continue;
      const upper = title.toUpperCase();
      if (upper === 'JARVIS OS' || upper.includes('JARVIS OS')) continue;
      if (seen.has(upper)) continue;
      seen.add(upper);
      filtered.push(title);
      if (filtered.length >= 6) break;
    }
    return filtered;
  }, [observed?.visible_windows]);

  const targets = useMemo<NormalizedTarget[]>(() => {
    const numbered = Array.isArray(observed?.numbered_targets) ? observed.numbered_targets : [];
    if (numbered.length > 0) {
      return numbered.slice(0, 40).map((el, idx) => {
        const tid = typeof el.target_id === 'number' && el.target_id > 0 ? el.target_id : idx + 1;
        const label = String(el.label || el.name || el.selector || `Alvo ${tid}`).trim();
        const role = String(el.role || el.control_type || 'controlo').trim();
        const identifier = String(el.automation_id || el.selector || '').trim();
        return {
          index: tid,
          label,
          role,
          identifier,
          bounds: extractTargetBounds(el as unknown as Record<string, unknown>, screenWidth, screenHeight),
        };
      });
    }
    const rawList: Record<string, unknown>[] = [
      ...(Array.isArray(observed?.ui_elements) ? observed.ui_elements : []),
      ...(Array.isArray(observed?.dom_elements) ? observed.dom_elements : []),
    ];
    return rawList.slice(0, 40).map((el, idx) => {
      const label = String(
        el.name || el.label || el.text || el.title || el.aria_label || el.selector || `Alvo ${idx + 1}`
      ).trim();
      const role = String(el.control_type || el.role || el.tag || 'controlo').trim();
      const identifier = String(el.automation_id || el.selector || el.id || '').trim();
      return {
        index: idx + 1,
        label,
        role,
        identifier,
        bounds: extractTargetBounds(el, screenWidth, screenHeight),
      };
    });
  }, [observed?.dom_elements, observed?.numbered_targets, observed?.ui_elements, screenHeight, screenWidth]);

  const observedRecord = observed as (Record<string, unknown> | null);
  const previewImageSrc =
    typeof observedRecord?.screenshot_data_url === 'string' && observedRecord.screenshot_data_url
      ? observedRecord.screenshot_data_url
      : typeof observedRecord?.frame_data_url === 'string' && observedRecord.frame_data_url
        ? observedRecord.frame_data_url
        : null;

  const handleObserveOnce = useCallback(() => {
    setStopNotice(null);
    setActionBusyMessage('A solicitar perceção real do ecrã (computer.perceive)...');
    refreshComputerContext('auto', undefined, false);
    window.setTimeout(() => setActionBusyMessage(null), 900);
  }, [refreshComputerContext]);

  const handleTogglePauseOrContinuous = useCallback(() => {
    setStopNotice(null);
    refreshComputerContext('auto', undefined, !isContinuousRunning);
  }, [isContinuousRunning, refreshComputerContext]);

  const handleEmergencyStopAll = useCallback(async () => {
    setActionBusyMessage('A interromper observação e operações de ecrã...');
    refreshComputerContext('auto', undefined, false);
    let cancelledCount = 0;
    for (const op of activeComputerOps) {
      if (op.operation_id) {
        const res = await cancelActionOperation(op.operation_id, 'Paragem de emergência (Esc) na vista Ecrã');
        if (res.ok) cancelledCount += 1;
      }
    }
    setActionBusyMessage(null);
    setStopNotice(
      cancelledCount > 0
        ? `Paragem executada: ${cancelledCount} operação(ões) cancelada(s) e observação pausada.`
        : 'Observação pausada. Nenhuma operação ativa pendente.'
    );
  }, [activeComputerOps, cancelActionOperation, refreshComputerContext]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        void handleEmergencyStopAll();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [handleEmergencyStopAll]);

  const handleFocusWindow = useCallback(
    (windowTitle: string) => {
      const cleaned = windowTitle.trim();
      if (!cleaned || !isConnected) return;
      setStopNotice(null);
      setActionBusyMessage(`A focar janela "${cleaned}" via ação governada...`);
      sendDirective(`foca ${cleaned}`, undefined, {
        active_domain: 'screen',
        selected_target_id: null,
        selected_target_label: cleaned,
        active_window_title: observed?.active_window_title ?? null,
      });
      window.setTimeout(() => setActionBusyMessage(null), 2400);
    },
    [isConnected, observed?.active_window_title, sendDirective]
  );

  const handleSubmitInstruction = (event: React.FormEvent) => {
    event.preventDefault();
    const trimmed = instruction.trim();
    if (!trimmed) return;
    const selectedTarget =
      selectedTargetIdx !== null ? targets.find((t) => t.index === selectedTargetIdx) : null;
    const targetSuffix =
      selectedTargetIdx !== null
        ? ` [Alvo selecionado #${selectedTargetIdx}: ${selectedTarget?.label ?? ''}]`
        : '';
    setStopNotice(null);
    setActionBusyMessage('A observar o ecrã e a planear a próxima ação governada...');
    sendDirective(`${trimmed}${targetSuffix}`, undefined, {
      active_domain: 'screen',
      selected_target_id: selectedTargetIdx,
      selected_target_label: selectedTarget?.label ?? null,
      active_window_title: observed?.active_window_title ?? null,
    });
    window.setTimeout(() => setActionBusyMessage(null), 2400);
    setInstruction('');
  };

  const surfaceBadgeText = observed
    ? `${observed.surface || 'auto'} · ${observed.capture_method || 'indisponível'}`
    : 'Desktop Win32 · UIA / Browser';

  const statusMeta = !isConnected
    ? { label: 'Sem ligação', tone: 'text-[#ff453a]' }
    : pendingRequests.length > 0
      ? { label: `A aguardar aprovação (${pendingRequests.length})`, tone: 'text-[#ff9f0a]' }
      : observed && !observed.capture_available
        ? { label: 'Captura indisponível', tone: 'text-[#ff9f0a]' }
        : isContinuousRunning
          ? { label: `A observar (${perceptionLoop?.frames_captured_total ?? 0} frames)`, tone: 'text-[#30d158]' }
          : perceptionLoop?.paused
            ? { label: 'Em pausa', tone: 'text-[#ffd599]' }
            : observed
              ? { label: 'Contexto observado', tone: 'text-[#30d158]' }
              : { label: 'Pronto para observar', tone: 'text-[#8e8e93]' };

  return (
    <div
      data-testid="computer-agent-view"
      className="flex h-full w-full flex-col overflow-hidden bg-[#090a0d] text-[#f5f5f7]"
    >
      {/* Single 52px Apple Frosted Top Bar */}
      <header className="h-[52px] shrink-0 px-5 glass-bar border-b flex items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <span className="text-[13.5px] font-semibold text-[#f5f5f7] whitespace-nowrap">
            Ecrã &amp; Ações
          </span>
          <span className="hidden sm:inline-flex items-center px-2.5 py-0.5 rounded-full bg-white/[0.05] border border-white/[0.08] text-[11px] text-[#aeaeb2] truncate max-w-[260px]">
            {surfaceBadgeText}
          </span>
          <span className={`text-[11.5px] font-medium whitespace-nowrap ${statusMeta.tone}`}>
            ● {statusMeta.label}
          </span>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            data-testid="computer-observe-btn"
            disabled={!isConnected}
            onClick={handleObserveOnce}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white/[0.055] border border-white/[0.08] text-[12px] text-[#e5e5ea] hover:bg-white/[0.10] hover:text-white transition cursor-pointer disabled:opacity-45"
          >
            <Eye className="h-3.5 w-3.5 text-[#e2a878]" />
            <span>Observar</span>
          </button>

          <button
            type="button"
            data-testid="computer-pause-btn"
            disabled={!isConnected}
            onClick={handleTogglePauseOrContinuous}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white/[0.055] border border-white/[0.08] text-[12px] text-[#ffd599] hover:bg-white/[0.10] transition cursor-pointer disabled:opacity-45"
          >
            {isContinuousRunning ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
            <span>{isContinuousRunning ? 'Pausar' : 'Contínuo'}</span>
          </button>

          <button
            type="button"
            data-testid="computer-stop-all-btn"
            onClick={() => void handleEmergencyStopAll()}
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-[#ff453a]/18 border border-[#ff453a]/40 text-[12px] font-semibold text-[#ffb3ae] hover:bg-[#ff453a]/28 transition cursor-pointer whitespace-nowrap"
            title="Interromper imediatamente todas as ações do Computer Agent (Esc)"
          >
            <Square className="h-3 w-3 fill-current" />
            <span>Parar Tudo (Esc)</span>
          </button>
        </div>
      </header>

      {(actionBusyMessage || stopNotice) && (
        <div className="shrink-0 flex items-center justify-between gap-2 border-b hairline bg-[#111318] px-5 py-1.5 text-[11.5px] text-[#d1d1d6]">
          <span>{actionBusyMessage || stopNotice}</span>
          {stopNotice && (
            <button
              type="button"
              onClick={() => setStopNotice(null)}
              className="text-[#8e8e93] hover:text-white cursor-pointer"
            >
              Fechar
            </button>
          )}
        </div>
      )}

      {/* Main Split: Observed Surface Viewport + Verified Action Plan */}
      <div className="flex-1 min-h-0 flex overflow-hidden">
        {/* Center Observed Screen & UIA/DOM Targets */}
        <div className="flex-1 min-w-0 p-5 flex flex-col gap-3.5 overflow-hidden">
          <div className="flex-1 min-h-0 rounded-2xl glass-card p-3.5 flex flex-col gap-2.5 overflow-hidden">
            <div className="flex items-center justify-between gap-3 text-[11.5px] text-[#8e8e93] px-1">
              <span className="truncate">
                Janela observada:{' '}
                <strong className="text-[#f5f5f7] font-medium">
                  {observed?.active_window_title || observed?.browser_title || 'Nenhuma captura ativa'}
                </strong>
              </span>
              <span className="font-mono shrink-0">
                {targets.length} alvo(s) detetado(s)
                {observed?.last_observed_iso
                  ? ` · ${new Date(observed.last_observed_iso).toLocaleTimeString('pt-PT')}`
                  : ''}
              </span>
            </div>

            {/* Anti-mirror hint strip when JARVIS OS itself is the active foreground window */}
            {observed && isJarvisWindowFocused && (
              <div
                data-testid="computer-anti-mirror-strip"
                className="shrink-0 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[#e2a878]/25 bg-[#e2a878]/[0.07] px-3 py-1.5 text-[11.5px]"
              >
                <span className="text-[#f5d7bc] flex items-center gap-1.5 min-w-0">
                  <Monitor className="h-3.5 w-3.5 shrink-0 text-[#e2a878]" />
                  <span className="truncate">
                    {otherVisibleWindows.length > 0
                      ? 'Modo anti-espelho · Foca outra janela para observar sem reflexo:'
                      : 'Modo anti-espelho · Alterna para outra janela e clica em Observar.'}
                  </span>
                </span>
                {otherVisibleWindows.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5">
                    {otherVisibleWindows.map((win) => (
                      <button
                        key={`focus-win-${win}`}
                        type="button"
                        data-testid="computer-anti-mirror-pill"
                        disabled={!isConnected}
                        onClick={() => handleFocusWindow(win)}
                        title={`Enviar diretiva governada: foca ${win}`}
                        className="inline-flex items-center rounded-full border border-white/[0.10] bg-white/[0.06] px-2.5 py-0.5 text-[11px] font-medium text-[#f5f5f7] hover:border-[#e2a878]/45 hover:bg-[#e2a878]/18 hover:text-[#fbe5d1] transition cursor-pointer whitespace-nowrap max-w-[180px] truncate disabled:opacity-45"
                      >
                        {win}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* Real Observed Viewport or Honest Ready/Unavailable State */}
            {!observed ? (
              <div
                data-testid="computer-ready-empty-state"
                className="flex-1 min-h-0 rounded-xl border border-white/[0.08] bg-[#0c0d11] flex flex-col items-center justify-center p-8 text-center gap-3"
              >
                <div className="h-12 w-12 rounded-2xl bg-[#e2a878]/12 border border-[#e2a878]/28 flex items-center justify-center text-[#e2a878]">
                  <Monitor className="h-6 w-6" />
                </div>
                <div className="space-y-1 max-w-md">
                  <h3 className="text-[14px] font-semibold text-[#f5f5f7]">
                    {isConnected ? 'Pronto para observar o ecrã' : 'Indisponível (sem ligação ao runtime)'}
                  </h3>
                  <p className="text-[12px] text-[#8e8e93] leading-relaxed">
                    Clica em <strong className="text-[#d1d1d6]">Observar</strong> para recolher a janela ativa e os alvos reais Windows UIA / Win32 através do ActionBus. Nenhuma interação é executada sem verificação e aprovação HITL.
                  </p>
                </div>
                <button
                  type="button"
                  disabled={!isConnected}
                  onClick={handleObserveOnce}
                  className="mt-1 inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-[#e2a878] hover:bg-[#ebb78d] text-[#0c0d10] font-semibold text-[12px] transition cursor-pointer disabled:opacity-45"
                >
                  <Eye className="h-3.5 w-3.5" />
                  <span>Observar Agora</span>
                </button>
              </div>
            ) : !observed.capture_available ? (
              <div
                data-testid="computer-unavailable-state"
                className="flex-1 min-h-0 rounded-xl border border-[#ff9f0a]/30 bg-[#0c0d11] flex flex-col items-center justify-center p-8 text-center gap-3"
              >
                <AlertTriangle className="h-8 w-8 text-[#ff9f0a]" />
                <div className="space-y-1 max-w-md">
                  <h3 className="text-[14px] font-semibold text-[#ffe2b3]">
                    Captura de superfície indisponível
                  </h3>
                  <p className="text-[12px] text-[#aeaeb2]">
                    {observed.unavailable_reason || 'O backend de perceção reportou indisponibilidade nesta superfície.'}
                  </p>
                  {inferred?.limitations && inferred.limitations.length > 0 && (
                    <p className="text-[11px] font-mono text-[#8e8e93]">
                      {inferred.limitations.join(' · ')}
                    </p>
                  )}
                </div>
              </div>
            ) : (
              <div className="flex-1 min-h-0 flex flex-col gap-3 overflow-hidden">
                {/* Visual Surface + Real Set-of-Mark Pins */}
                <div
                  className="relative flex-1 min-h-[210px] rounded-xl overflow-hidden border border-white/10 bg-[#0c0d11] flex items-center justify-center"
                  style={{ containerType: 'size' }}
                >
                  <div
                    data-testid="computer-som-stage"
                    className="relative max-h-full max-w-full flex items-center justify-center"
                    style={{
                      aspectRatio: `${screenWidth} / ${screenHeight}`,
                      width: `min(100cqw, calc(100cqh * ${screenWidth} / ${screenHeight}))`,
                      height: `min(100cqh, calc(100cqw * ${screenHeight} / ${screenWidth}))`,
                    }}
                  >
                    {previewImageSrc ? (
                      <img
                        src={previewImageSrc}
                        alt="Último frame observado pelo Computer Agent"
                        className="block h-full w-full"
                      />
                    ) : (
                      <div className="flex flex-col items-center gap-1.5 text-center px-6">
                        <span className="text-[12.5px] font-medium text-[#e5e5ea]">
                          {observed.active_window_title || observed.browser_title || 'Superfície Desktop'}
                        </span>
                        {observed.browser_url && (
                          <span className="text-[11px] font-mono text-[#8e8e93]">{observed.browser_url}</span>
                        )}
                        <span className="text-[11px] text-[#636366]">
                          Resolução {screenWidth}×{screenHeight} · {observed.input_available ? 'Input autorizado' : 'Somente leitura'}
                          {observed.frame_sha256 ? ` · SHA ${observed.frame_sha256.slice(0, 10)}` : ''}
                        </span>
                      </div>
                    )}

                    {/* Real Set-of-Mark Bounding Pins when targets include coordinates */}
                    {targets.map((target) => {
                      if (!target.bounds) return null;
                      const isSelected = selectedTargetIdx === target.index;
                      return (
                        <div
                          key={`pin-${target.index}`}
                          style={{
                            left: `${target.bounds.left}%`,
                            top: `${target.bounds.top}%`,
                            width: `${target.bounds.width}%`,
                            height: `${target.bounds.height}%`,
                            ...(isSelected
                              ? {
                                  borderColor: 'rgba(48, 209, 88, 0.95)',
                                  backgroundColor: 'rgba(48, 209, 88, 0.14)',
                                }
                              : {}),
                          }}
                          className="som-box"
                        >
                          <span
                            className="som-pin"
                            style={
                              isSelected
                                ? { borderColor: '#30d158', color: '#a7f3d0' }
                                : undefined
                            }
                          >
                            {target.index}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                </div>

                {/* Detected Real UIA / DOM Targets Strip */}
                <div className="shrink-0 max-h-[156px] overflow-y-auto rounded-xl border hairline bg-[#0c0d11] p-2.5">
                  <div className="flex items-center justify-between px-1 pb-2 text-[10.5px] font-semibold uppercase tracking-wider text-[#636366]">
                    <span className="flex items-center gap-1.5">
                      <Target className="h-3 w-3 text-[#e2a878]" />
                      Alvos UIA / DOM detetados ({targets.length})
                    </span>
                    {inferred?.summary && (
                      <span className="normal-case font-normal text-[#8e8e93] truncate max-w-[340px]">
                        {inferred.summary}
                      </span>
                    )}
                  </div>
                  {targets.length === 0 ? (
                    <p className="px-1 py-2 text-[11.5px] text-[#636366]">
                      Sem controlos interativos listados neste snapshot.
                    </p>
                  ) : (
                    <div className="flex flex-wrap gap-1.5">
                      {targets.map((t) => (
                        <button
                          key={`target-chip-${t.index}`}
                          type="button"
                          onClick={() =>
                            setSelectedTargetIdx((prev) => (prev === t.index ? null : t.index))
                          }
                          className={`inline-flex items-center gap-1.5 rounded-lg border px-2 py-1 text-[11px] transition cursor-pointer ${
                            selectedTargetIdx === t.index
                              ? 'border-[#e2a878]/50 bg-[#e2a878]/15 text-[#fbe5d1]'
                              : 'border-white/[0.08] bg-white/[0.03] text-[#d1d1d6] hover:bg-white/[0.07]'
                          }`}
                          title={t.identifier ? `${t.role} · ${t.identifier}` : t.role}
                        >
                          <span className="font-mono text-[10px] font-bold text-[#e2a878]">
                            [{t.index}]
                          </span>
                          <span className="truncate max-w-[180px]">{t.label}</span>
                          <span className="text-[10px] text-[#636366]">{t.role}</span>
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Right Panel: Verified Action Plan, Inline HITL Approvals & Screen Instruction */}
        <aside className="w-[348px] shrink-0 glass-surface border-l p-4 flex flex-col justify-between overflow-hidden">
          <div className="min-h-0 flex-1 overflow-y-auto space-y-4 pr-0.5">
            <div className="flex items-center justify-between">
              <h2 className="text-[12.5px] font-semibold text-[#f5f5f7]">
                Plano de Ação Verificado
              </h2>
              {inferred && (
                <span className="text-[10.5px] font-mono text-[#8e8e93]">
                  conf. {Math.round(inferred.confidence * 100)}%
                </span>
              )}
            </div>

            {/* Real Pending HITL Approvals from PermissionGateway */}
            {pendingRequests.length > 0 && (
              <div className="space-y-2.5">
                {pendingRequests.map((req) => {
                  const isSubmitting = Boolean(submittingIds[req.request_id]);
                  const errMsg = decisionErrors[req.request_id];
                  return (
                    <div
                      key={req.request_id}
                      data-testid={`computer-approval-card-${req.request_id}`}
                      className="p-3.5 rounded-2xl bg-[#ff9f0a]/10 border border-[#ff9f0a]/35 space-y-2.5"
                    >
                      <div className="flex items-center justify-between gap-2 text-[12px]">
                        <span className="font-semibold text-[#ffe2b3] flex items-center gap-1.5 truncate">
                          <ShieldAlert className="h-3.5 w-3.5 shrink-0 text-[#ff9f0a]" />
                          <span className="truncate">{req.tool_name}</span>
                        </span>
                        <span className="text-[10.5px] font-semibold text-[#ff9f0a] shrink-0">
                          Aprovar
                        </span>
                      </div>
                      <p className="text-[11.5px] text-[#d1d1d6] leading-relaxed m-0">
                        {req.reason}
                      </p>
                      {errMsg && (
                        <div className="rounded-lg border border-[#ff453a]/35 bg-[#ff453a]/10 px-2.5 py-1.5 text-[11px] text-[#ffb3ae]">
                          {errMsg}
                        </div>
                      )}
                      <div className="flex gap-2">
                        <button
                          type="button"
                          disabled={isSubmitting || !isConnected}
                          onClick={() => void handlePermissionDecision(req.request_id, 'approve')}
                          className="flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 rounded-xl bg-[#e2a878] hover:bg-[#ebb78d] text-[#0c0d10] font-semibold text-[12px] transition cursor-pointer disabled:opacity-45"
                        >
                          {isSubmitting && <Loader2 className="h-3 w-3 animate-spin" />}
                          <span>Aprovar</span>
                        </button>
                        <button
                          type="button"
                          disabled={isSubmitting || !isConnected}
                          onClick={() => void handlePermissionDecision(req.request_id, 'deny')}
                          className="px-3.5 py-1.5 rounded-xl bg-white/[0.07] hover:bg-white/[0.12] text-[#d1d1d6] text-[12px] transition cursor-pointer disabled:opacity-45"
                        >
                          Rejeitar
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            {/* Post-condition Verification State */}
            {expected && expected.verification_status && expected.verification_status !== 'UNCHECKED' && (
              <div className="p-3 rounded-xl bg-white/[0.035] border border-white/[0.07] space-y-1 text-[11.5px]">
                <div className="flex items-center justify-between">
                  <span className="font-medium text-[#e5e5ea] flex items-center gap-1.5">
                    <ShieldCheck className="h-3.5 w-3.5 text-[#30d158]" />
                    Verificação de Pós-condição
                  </span>
                  <span className="font-mono text-[10.5px] text-[#aeaeb2]">
                    {expected.verification_status}
                  </span>
                </div>
                {expected.divergences.length > 0 && (
                  <p className="text-[11px] text-[#ffb3ae] m-0">
                    {expected.divergences.join('; ')}
                  </p>
                )}
              </div>
            )}

            {/* Real ActionBus Computer Operations & Recent Actions */}
            <div className="space-y-2">
              {computerOperations.length === 0 && !(liveContext?.recent_actions?.length) ? (
                <div className="p-3.5 rounded-2xl glass-card text-[12px] text-[#8e8e93] leading-relaxed">
                  Sem ações de ecrã executadas nesta sessão. Usa <strong className="text-[#d1d1d6]">Observar</strong> ou descreve abaixo a tarefa pretendida.
                </div>
              ) : (
                <>
                  {computerOperations.map((op) => {
                    const isOk = op.state === 'SUCCEEDED';
                    const isErr = op.state === 'FAILED' || op.state === 'REJECTED';
                    return (
                      <div
                        key={op.key}
                        className="p-3 rounded-xl bg-white/[0.035] border border-white/[0.07] space-y-1"
                      >
                        <div className="flex items-center justify-between gap-2 text-[12px]">
                          <span className="font-medium text-[#f5f5f7] truncate">{op.action}</span>
                          <span
                            className={`text-[10.5px] font-semibold font-mono shrink-0 ${
                              isOk
                                ? 'text-[#30d158]'
                                : isErr
                                  ? 'text-[#ff453a]'
                                  : 'text-[#e2a878]'
                            }`}
                          >
                            {op.state}
                          </span>
                        </div>
                        {op.error?.message && (
                          <div className="text-[11px] text-[#ffb3ae]">{op.error.message}</div>
                        )}
                        {op.timestamp && (
                          <div className="text-[10.5px] font-mono text-[#636366]">
                            {new Date(op.timestamp).toLocaleTimeString('pt-PT')}
                          </div>
                        )}
                      </div>
                    );
                  })}

                  {(liveContext?.recent_actions ?? []).slice(0, 6).map((act, idx) => (
                    <div
                      key={`recent-act-${idx}`}
                      className="p-3 rounded-xl bg-white/[0.03] border border-white/[0.06] space-y-1"
                    >
                      <div className="flex items-center justify-between text-[11.5px]">
                        <span className="font-medium text-[#e5e5ea] flex items-center gap-1.5">
                          <CheckCircle2 className="h-3.5 w-3.5 text-[#30d158]" />
                          {String(act.operation || act.action || `Ação ${idx + 1}`)}
                        </span>
                        <span className="text-[10.5px] font-mono text-[#8e8e93]">
                          {String(act.status || (act.ok ? 'OK' : 'REGISTADA'))}
                        </span>
                      </div>
                      {typeof act.summary === 'string' && act.summary && (
                        <div className="text-[11px] text-[#8e8e93]">{act.summary}</div>
                      )}
                    </div>
                  ))}
                </>
              )}
            </div>
          </div>

          {/* Screen Instruction Input */}
          <form onSubmit={handleSubmitInstruction} className="flex gap-2 pt-3 border-t hairline shrink-0">
            <input
              type="text"
              aria-label="Pedir ação no ecrã"
              value={instruction}
              onChange={(e) => setInstruction(e.target.value)}
              placeholder="Pedir ação no ecrã…"
              className="flex-1 min-w-0 h-9 px-3 rounded-xl bg-white/[0.05] border border-white/[0.08] text-[12px] text-[#f5f5f7] placeholder:text-[#8e8e93] outline-none focus:border-[#e2a878]/50"
            />
            <button
              type="submit"
              disabled={!isConnected || !instruction.trim()}
              className="h-9 px-3.5 rounded-xl bg-[#e2a878] hover:bg-[#ebb78d] text-[#0c0d10] font-semibold text-[12px] inline-flex items-center gap-1.5 transition cursor-pointer disabled:opacity-45 shrink-0"
            >
              <Send className="h-3.5 w-3.5" />
              <span>Enviar</span>
            </button>
          </form>
        </aside>
      </div>
    </div>
  );
};
