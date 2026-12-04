import React from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  ExternalLink,
  Loader2,
  Play,
  RefreshCw,
  Square,
  Wrench,
  X,
} from 'lucide-react';
import {
  describeDiagnosticState,
  formatBytesCompact,
  type OllamaDiagnosticSnapshot,
  type OllamaPullStatus,
} from './ollamaApi.ts';
import type { UseOllamaOnboardingResult } from './useOllamaOnboarding.ts';

interface OllamaStatusBadgeProps {
  diagnostic: OllamaDiagnosticSnapshot | null;
  pullStatus: OllamaPullStatus | null;
  loading: boolean;
  onClick: () => void;
}

export const OllamaStatusBadge: React.FC<OllamaStatusBadgeProps> = ({
  diagnostic,
  pullStatus,
  loading,
  onClick,
}) => {
  if (pullStatus?.active) {
    const pctLabel =
      pullStatus.percent !== null ? `${pullStatus.percent.toFixed(0)}%` : '...';
    return (
      <button
        type="button"
        data-testid="ollama-status-badge"
        onClick={onClick}
        className="inline-flex items-center gap-1.5 rounded-lg border border-sky-400/40 bg-sky-500/15 px-2.5 py-1 text-[11px] font-semibold text-sky-200 hover:bg-sky-500/25 cursor-pointer"
        title={pullStatus.status_text}
      >
        <Loader2 className="h-3.5 w-3.5 animate-spin text-sky-300" />
        <span>
          {pullStatus.model}: {pctLabel}
        </span>
      </button>
    );
  }

  if (!diagnostic) {
    return (
      <button
        type="button"
        data-testid="ollama-status-badge"
        onClick={onClick}
        className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#0f1722] px-2.5 py-1 text-[11px] font-medium text-slate-300 hover:border-slate-600 cursor-pointer"
      >
        {loading ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin text-sky-300" />
        ) : (
          <Wrench className="h-3.5 w-3.5 text-slate-400" />
        )}
        <span>IA Local</span>
      </button>
    );
  }

  const meta = describeDiagnosticState(diagnostic.state);
  const styleByTone = {
    emerald: 'border-emerald-400/35 bg-emerald-500/10 text-emerald-200 hover:bg-emerald-500/20',
    amber: 'border-amber-400/40 bg-amber-500/15 text-amber-200 hover:bg-amber-500/25',
    rose: 'border-rose-400/40 bg-rose-500/15 text-rose-200 hover:bg-rose-500/25',
  }[meta.tone];

  return (
    <button
      type="button"
      data-testid="ollama-status-badge"
      onClick={onClick}
      title={diagnostic.summary}
      className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-semibold transition cursor-pointer ${styleByTone}`}
    >
      {meta.tone === 'emerald' ? (
        <CheckCircle2 className="h-3.5 w-3.5" />
      ) : (
        <AlertTriangle className="h-3.5 w-3.5" />
      )}
      <span>{meta.shortLabel}</span>
    </button>
  );
};

interface OllamaOnboardingPanelProps {
  onboarding: UseOllamaOnboardingResult;
  compact?: boolean;
  onClose?: () => void;
}

export const OllamaOnboardingPanel: React.FC<OllamaOnboardingPanelProps> = ({
  onboarding,
  compact = false,
  onClose,
}) => {
  const {
    supported,
    loading,
    busyAction,
    diagnostic,
    pullStatus,
    error,
    refreshDiagnostic,
    startService,
    openOfficialDownload,
    startModelPull,
    cancelModelPull,
  } = onboarding;

  if (!supported) {
    return null;
  }

  const state = diagnostic?.state ?? 'service_unresponsive';
  const isPullActive = Boolean(pullStatus?.active);
  const isCancelled = Boolean(pullStatus && !pullStatus.active && pullStatus.phase === 'cancelled');
  const pct =
    pullStatus?.percent !== null && pullStatus?.percent !== undefined
      ? Math.max(0, Math.min(100, pullStatus.percent))
      : null;

  const showInstallButton = diagnostic?.state === 'not_installed';
  const showStartServiceButton =
    diagnostic?.state === 'installed_not_running' ||
    diagnostic?.state === 'service_unresponsive';
  const showPullButton =
    !isPullActive &&
    diagnostic !== null &&
    (diagnostic.state === 'model_missing' ||
      diagnostic.state === 'model_unavailable' ||
      diagnostic.state === 'model_load_failed' ||
      isCancelled);

  const meta = diagnostic ? describeDiagnosticState(diagnostic.state) : null;
  const borderClass =
    meta?.tone === 'emerald'
      ? 'border-emerald-500/30 bg-emerald-500/5'
      : meta?.tone === 'amber'
        ? 'border-amber-500/35 bg-amber-500/10'
        : 'border-rose-500/35 bg-rose-500/10';

  return (
    <div
      data-testid="ollama-onboarding-panel"
      className={`rounded-xl border p-4 space-y-3 ${borderClass} ${compact ? 'text-xs' : 'text-xs'}`}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="space-y-1">
          <div className="flex items-center gap-2 font-semibold text-white">
            {meta?.tone === 'emerald' ? (
              <CheckCircle2 className="h-4 w-4 text-emerald-300 shrink-0" />
            ) : (
              <AlertTriangle className="h-4 w-4 text-amber-300 shrink-0" />
            )}
            <span>{meta ? meta.title : 'Diagnóstico do Runtime IA (Ollama)'}</span>
          </div>
          <p className="text-[11px] leading-relaxed text-slate-300">
            {diagnostic?.summary || 'A verificar serviço local Ollama e modelo qwen3.5:9b...'}
          </p>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <button
            type="button"
            disabled={loading}
            onClick={() => void refreshDiagnostic(diagnostic?.state === 'installed_and_ready' || diagnostic?.state === 'model_load_failed')}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-[#0b111a] px-2.5 py-1 text-[11px] text-slate-200 hover:border-slate-500 disabled:opacity-50 cursor-pointer"
            title="Verificar novamente estado do Ollama e do modelo"
          >
            <RefreshCw className={`h-3 w-3 ${loading ? 'animate-spin' : ''}`} />
            <span>Verificar</span>
          </button>
          {onClose && (
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-slate-800 bg-[#0b111a] p-1 text-slate-400 hover:text-white cursor-pointer"
              aria-label="Fechar diagnóstico Ollama"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      </div>

      {/* Diagnostic Telemetry Summary */}
      {diagnostic && !compact && (
        <div className="grid grid-cols-3 gap-2 rounded-lg border border-slate-800/80 bg-[#080d14] p-2.5 text-[11px]">
          <div>
            <div className="text-slate-500">Binário Ollama</div>
            <div className="font-medium text-slate-200">
              {diagnostic.binary_installed ? 'Instalado' : 'Em falta'}
            </div>
          </div>
          <div>
            <div className="text-slate-500">Serviço Local</div>
            <div className="font-medium text-slate-200">
              {diagnostic.service_responsive
                ? 'Ativo'
                : diagnostic.service_running
                  ? 'Sem resposta'
                  : 'Parado'}
            </div>
          </div>
          <div>
            <div className="text-slate-500">Modelo ({diagnostic.target_model})</div>
            <div className="font-medium text-slate-200">
              {state === 'installed_and_ready'
                ? diagnostic.model_loaded
                  ? 'Carregado'
                  : 'Disponível'
                : state === 'model_load_failed'
                  ? 'Erro de Carga'
                  : diagnostic.model_present
                    ? 'Incompleto'
                    : 'Não instalado'}
            </div>
          </div>
        </div>
      )}

      {diagnostic?.detail && (
        <div className="rounded-lg border border-slate-800 bg-[#070b11] px-2.5 py-1.5 text-[11px] text-slate-400 break-words">
          {diagnostic.detail}
        </div>
      )}

      {/* Pull Progress Bar */}
      {pullStatus && (isPullActive || isCancelled || pullStatus.phase === 'failed' || (pullStatus.phase === 'completed' && !compact)) && (
        <div className="rounded-lg border border-slate-800 bg-[#080d14] p-3 space-y-2">
          <div className="flex items-center justify-between text-[11px]">
            <span className="font-medium text-slate-200 truncate">{pullStatus.status_text}</span>
            <span className="font-mono text-sky-300 shrink-0 ml-2">
              {pct !== null ? `${pct.toFixed(1)}%` : isPullActive ? 'A preparar...' : ''}
            </span>
          </div>
          <div className="h-2 w-full overflow-hidden rounded-full bg-slate-800">
            <div
              className={`h-full transition-all duration-300 ${
                pullStatus.phase === 'failed'
                  ? 'bg-rose-500'
                  : pullStatus.phase === 'cancelled'
                    ? 'bg-amber-500'
                    : pullStatus.verified_ready
                      ? 'bg-emerald-500'
                      : 'bg-sky-500'
              }`}
              style={{ width: `${pct ?? (isPullActive ? 25 : 100)}%` }}
            />
          </div>
          {pullStatus.total_bytes > 0 && (
            <div className="flex items-center justify-between text-[10px] text-slate-400">
              <span>
                {formatBytesCompact(pullStatus.completed_bytes)} / {formatBytesCompact(pullStatus.total_bytes)}
              </span>
              {pullStatus.digest && <span className="font-mono truncate max-w-[160px]">{pullStatus.digest}</span>}
            </div>
          )}
        </div>
      )}

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-[11px] text-rose-200">
          {error}
        </div>
      )}

      {/* Guided Actions */}
      <div className="flex flex-wrap items-center gap-2 pt-0.5">
        {showInstallButton && (
          <button
            type="button"
            data-testid="ollama-open-download-btn"
            disabled={busyAction !== null}
            onClick={() => void openOfficialDownload()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-sky-400/50 bg-sky-500/20 px-3 py-1.5 text-[11px] font-semibold text-sky-100 hover:bg-sky-500/30 disabled:opacity-50 cursor-pointer"
          >
            <ExternalLink className="h-3.5 w-3.5" />
            <span>Descarregar Ollama Oficial (ollama.com)</span>
          </button>
        )}

        {showStartServiceButton && (
          <button
            type="button"
            data-testid="ollama-start-service-btn"
            disabled={busyAction !== null || isPullActive}
            onClick={() => void startService()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-amber-400/50 bg-amber-500/20 px-3 py-1.5 text-[11px] font-semibold text-amber-100 hover:bg-amber-500/30 disabled:opacity-50 cursor-pointer"
          >
            {busyAction === 'start_service' ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Play className="h-3.5 w-3.5" />
            )}
            <span>Iniciar Serviço Ollama</span>
          </button>
        )}

        {showPullButton && (
          <button
            type="button"
            data-testid="ollama-pull-model-btn"
            disabled={busyAction !== null}
            onClick={() => void startModelPull()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-sky-400/50 bg-sky-500/20 px-3 py-1.5 text-[11px] font-semibold text-sky-100 hover:bg-sky-500/30 disabled:opacity-50 cursor-pointer"
          >
            {busyAction === 'start_pull' ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Download className="h-3.5 w-3.5" />
            )}
            <span>
              {isCancelled
                ? `Retomar Descarga (${diagnostic?.target_model ?? 'qwen3.5:9b'})`
                : `Instalar Modelo ${diagnostic?.target_model ?? 'qwen3.5:9b'}`}
            </span>
          </button>
        )}

        {isPullActive && (
          <button
            type="button"
            data-testid="ollama-cancel-pull-btn"
            disabled={busyAction === 'cancel_pull'}
            onClick={() => void cancelModelPull()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-400/45 bg-rose-500/20 px-3 py-1.5 text-[11px] font-semibold text-rose-100 hover:bg-rose-500/30 disabled:opacity-50 cursor-pointer"
          >
            <Square className="h-3.5 w-3.5" />
            <span>Cancelar Descarga</span>
          </button>
        )}

        {diagnostic?.state === 'installed_and_ready' && !isPullActive && (
          <button
            type="button"
            data-testid="ollama-verify-load-btn"
            disabled={loading}
            onClick={() => void refreshDiagnostic(true)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/40 bg-emerald-500/15 px-3 py-1.5 text-[11px] font-semibold text-emerald-100 hover:bg-emerald-500/25 disabled:opacity-50 cursor-pointer"
          >
            {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <CheckCircle2 className="h-3.5 w-3.5" />}
            <span>Testar Carregamento em Memória</span>
          </button>
        )}
      </div>
    </div>
  );
};
