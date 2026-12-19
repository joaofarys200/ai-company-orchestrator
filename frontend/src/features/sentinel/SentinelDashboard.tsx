import React, { useState, useEffect, useCallback } from 'react';
import {
  ShieldAlert,
  ShieldCheck,
  RefreshCw,
  Search,
  CheckCircle,
  AlertTriangle,
  Lock,
  Clock,
  ChevronRight,
  Info,
  Check,
  X,
  RotateCcw,
  Eye,
  UserCheck,
  Loader2,
} from 'lucide-react';
import { useAppSession } from '../../context/AppSessionContext';
import { usePermissionStore } from '../permissions/PermissionStore';
import { Modal } from '../../components/Modal';

export const SentinelDashboard: React.FC = () => {
  const {
    isConnected,
    sentinelStatus,
    sentinelEvents,
    sentinelBaseline,
    sentinelActions,
    isSentinelAuditing,
    getSentinelStatus,
    runSentinelAudit,
    getSentinelBaseline,
    acceptSentinelKnownGood,
    getSentinelActions,
    approveSentinelAction,
    rejectSentinelAction,
    rollbackSentinelAction,
    submitSentinelReview,
    runtimeWorkerHealth,
    isRefreshingRuntimeDiagnostics,
    refreshRuntimeDiagnostics,
    approvePermissionRequest,
    denyPermissionRequest,
    getPendingPermissions,
  } = useAppSession();
  const { pendingRequests, historyRequests, decisionErrors } = usePermissionStore();

  const [activeTab, setActiveTab] = useState<'overview' | 'permissions' | 'system' | 'audit'>('overview');
  const [systemSubTab, setSystemSubTab] = useState<'processes' | 'network' | 'persistence' | 'browser'>('processes');
  const [auditSubTab, setAuditSubTab] = useState<'events' | 'evidence'>('events');
  const [submittingPermissionIds, setSubmittingPermissionIds] = useState<Record<string, boolean>>({});

  const [searchFilter, setSearchFilter] = useState('');
  const [processFilter, setProcessFilter] = useState<'all' | 'temp' | 'unsigned'>('all');
  const [networkFilter, setNetworkFilter] = useState<'all' | 'listen' | 'active'>('all');
  const [actionFilter, setActionFilter] = useState<'all' | 'pending' | 'completed' | 'rolled_back'>('all');
  const [selectedEvidence, setSelectedEvidence] = useState<Record<string, unknown> | null>(null);
  const [knownGoodModalItem, setKnownGoodModalItem] = useState<string | null>(null);
  const [knownGoodReason, setKnownGoodReason] = useState('');
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const [actionConfirmModal, setActionConfirmModal] = useState<any | null>(null);
  const [rejectReasonModal, setRejectReasonModal] = useState<string | null>(null);
  const [rejectReasonText, setRejectReasonText] = useState('');
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const [reviewModalEvent, setReviewModalEvent] = useState<any | null>(null);
  const [reviewClass, setReviewClass] = useState<string>('BENIGN');
  const [reviewReason, setReviewReason] = useState<string>('');

  useEffect(() => {
    getSentinelStatus();
    getSentinelBaseline();
    getSentinelActions();
    getPendingPermissions();
    void refreshRuntimeDiagnostics();
  }, [getSentinelStatus, getSentinelBaseline, getSentinelActions, getPendingPermissions, refreshRuntimeDiagnostics]);

  const handlePermissionDecision = useCallback(
    async (requestId: string, decision: 'approve' | 'deny') => {
      setSubmittingPermissionIds((prev) => ({ ...prev, [requestId]: true }));
      try {
        if (decision === 'approve') {
          await approvePermissionRequest(requestId);
        } else {
          await denyPermissionRequest(requestId, 'Rejeitado no Sentinel');
        }
      } finally {
        setSubmittingPermissionIds((prev) => ({ ...prev, [requestId]: false }));
      }
    },
    [approvePermissionRequest, denyPermissionRequest]
  );

  const posture = sentinelStatus?.posture || 'MONITORING';
  const postureBadge =
    posture === 'GOOD'
      ? { cls: 'text-[#6ee7b7] border-[#30d158]/30 bg-[#30d158]/12', dot: 'bg-[#30d158]' }
      : posture === 'MONITORING'
        ? { cls: 'text-[#f8dec7] border-[#e2a878]/30 bg-[#e2a878]/12', dot: 'bg-[#e2a878]' }
        : posture === 'ATTENTION'
          ? { cls: 'text-[#ffd599] border-[#ff9f0a]/35 bg-[#ff9f0a]/12', dot: 'bg-[#ff9f0a]' }
          : posture === 'HIGH_RISK'
            ? { cls: 'text-[#ffb3ae] border-[#ff453a]/35 bg-[#ff453a]/12', dot: 'bg-[#ff453a]' }
            : { cls: 'text-[#aeaeb2] border-white/[0.10] bg-white/[0.04]', dot: 'bg-[#8e8e93]' };

  const processes = (sentinelBaseline?.processes as Array<Record<string, unknown>>) || [];
  const network = (sentinelBaseline?.network as Array<Record<string, unknown>>) || [];
  const persistence = (sentinelBaseline?.persistence as Array<Record<string, unknown>>) || [];
  const browserExts = (sentinelBaseline?.browser_extensions as Array<Record<string, unknown>>) || [];
  const winSec = (sentinelBaseline?.windows_security as Record<string, unknown>) || {};
  const hostsInfo = (sentinelBaseline?.hosts_info as Record<string, unknown>) || {};

  const filteredProcesses = processes.filter((p) => {
    const name = String(p.name || '').toLowerCase();
    const pid = String(p.pid || '');
    const exe = String(p.exe_path || '').toLowerCase();
    const matchesSearch = name.includes(searchFilter.toLowerCase()) || pid.includes(searchFilter) || exe.includes(searchFilter.toLowerCase());

    if (!matchesSearch) return false;
    if (processFilter === 'temp') return Boolean(p.is_temp_dir);
    if (processFilter === 'unsigned') return p.is_signed === false;
    return true;
  });

  const filteredNetwork = network.filter((n) => {
    const local = `${n.local_address}:${n.local_port}`.toLowerCase();
    const remote = `${n.remote_address || ''}:${n.remote_port || ''}`.toLowerCase();
    const proc = String(n.process_name || '').toLowerCase();
    const pid = String(n.pid || '');
    const matchesSearch =
      local.includes(searchFilter.toLowerCase()) ||
      remote.includes(searchFilter.toLowerCase()) ||
      proc.includes(searchFilter.toLowerCase()) ||
      pid.includes(searchFilter);

    if (!matchesSearch) return false;
    if (networkFilter === 'listen') return n.status === 'LISTEN';
    if (networkFilter === 'active') return n.status !== 'LISTEN';
    return true;
  });

  const handleConfirmKnownGood = () => {
    if (knownGoodModalItem) {
      acceptSentinelKnownGood(knownGoodModalItem, knownGoodReason || 'Validado e aprovado pelo utilizador');
      setKnownGoodModalItem(null);
      setKnownGoodReason('');
    }
  };

  const pendingSentinelActionsCount =
    sentinelActions?.filter((a) => a.status === 'WAITING_APPROVAL' || a.status === 'PROPOSED').length || 0;
  const totalPendingApprovals = pendingRequests.length + pendingSentinelActionsCount;
  const healthyWorkers = runtimeWorkerHealth
    ? runtimeWorkerHealth.filter((w) => w.running && w.health !== 'unhealthy')
    : [];
  const totalWorkers = runtimeWorkerHealth ? runtimeWorkerHealth.length : 0;
  const hasBaselineSecurity = Object.keys(winSec).length > 0;

  return (
    <div className="flex flex-col h-full bg-[#090a0d] text-[#f5f5f7] overflow-hidden font-sans">
      {/* Single Consolidated Apple Glass Topbar (52px) */}
      <header className="h-[52px] shrink-0 glass-bar border-b hairline px-5 flex items-center justify-between gap-4">
        <div className="flex items-center gap-3 min-w-0">
          <span className="text-[13.5px] font-semibold text-[#f5f5f7] whitespace-nowrap">Sentinel</span>
          <span
            className={`inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full border text-[11px] font-medium whitespace-nowrap ${postureBadge.cls}`}
          >
            <span className={`h-1.5 w-1.5 rounded-full ${postureBadge.dot}`} />
            <span>Postura: {posture}</span>
          </span>
          {sentinelStatus?.shadow_mode !== false && (
            <span className="hidden xl:inline-flex items-center gap-1 text-[10.5px] px-2 py-0.5 rounded-full border border-white/[0.08] bg-white/[0.03] text-[#8e8e93]">
              <Eye className="w-3 h-3 text-[#e2a878]" />
              <span>Watchdog Read-Only</span>
            </span>
          )}
        </div>

        {/* 4 Apple Segmented Tabs */}
        <nav className="segmented" aria-label="Secções do Sentinel">
          {[
            { id: 'overview' as const, label: 'Visão Geral', badge: 0 },
            { id: 'permissions' as const, label: 'Permissões', badge: totalPendingApprovals },
            { id: 'system' as const, label: 'Processos & Rede', badge: 0 },
            { id: 'audit' as const, label: 'Auditoria', badge: sentinelEvents.length },
          ].map((tab) => (
            <button
              key={tab.id}
              type="button"
              onClick={() => setActiveTab(tab.id)}
              className={`seg-item ${activeTab === tab.id ? 'active' : ''}`}
            >
              <span>{tab.label}</span>
              {tab.badge > 0 && (
                <span
                  className={`ml-1 rounded-full px-1.5 py-0.2 text-[10px] font-semibold ${
                    tab.id === 'permissions'
                      ? 'bg-[#ff9f0a]/25 text-[#ffd599]'
                      : 'bg-white/[0.12] text-[#e5e5ea]'
                  }`}
                >
                  {tab.badge}
                </span>
              )}
            </button>
          ))}
        </nav>

        <button
          type="button"
          onClick={() => {
            runSentinelAudit();
            void refreshRuntimeDiagnostics();
          }}
          disabled={isSentinelAuditing}
          className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-[#e2a878] hover:bg-[#ebb78d] text-[#0c0d10] font-semibold text-[12px] transition disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer whitespace-nowrap shrink-0"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${isSentinelAuditing ? 'animate-spin' : ''}`} />
          <span>{isSentinelAuditing ? 'A auditar...' : 'Executar Auditoria'}</span>
        </button>
      </header>

      {/* Main Content Area */}
      <div className="flex-1 overflow-y-auto p-6">
        <div className="mx-auto max-w-6xl space-y-6">
        {/* OVERVIEW TAB */}
        {activeTab === 'overview' && (
          <div className="space-y-6">
            {/* Startup Lifecycle / Degraded Mode Banners */}
            {sentinelStatus?.lifecycle_state === 'BASELINE_RUNNING' && (
              <div className="p-4 rounded-2xl bg-[#e2a878]/10 border border-[#e2a878]/30 flex items-center justify-between gap-3 text-[#f8dec7]">
                <div className="flex items-center gap-3">
                  <RefreshCw className="w-5 h-5 animate-spin text-[#e2a878]" />
                  <div>
                    <h4 className="text-xs font-semibold text-[#f5f5f7]">
                      Captura de Baseline Inicial em Background
                    </h4>
                    <p className="text-xs text-[#aeaeb2]">
                      O Sentinel está a mapear processos, conexões de rede e persistência sem bloquear o sistema.
                    </p>
                  </div>
                </div>
                <span className="text-[10px] px-2.5 py-1 rounded-full bg-[#e2a878]/15 font-mono text-[#e2a878] font-semibold">
                  BASELINE_RUNNING
                </span>
              </div>
            )}

            {sentinelStatus?.lifecycle_state === 'DEGRADED' && (
              <div className="p-4 rounded-2xl bg-[#ff9f0a]/10 border border-[#ff9f0a]/30 flex items-center justify-between gap-3 text-[#ffe2b3]">
                <div className="flex items-center gap-3">
                  <AlertTriangle className="w-5 h-5 text-[#ff9f0a] shrink-0" />
                  <div>
                    <h4 className="text-xs font-semibold text-[#f5f5f7]">
                      Sentinel em Modo Degradado
                    </h4>
                    <p className="text-xs text-[#ffd599]/80">
                      {sentinelStatus?.degraded_reason || 'Alguns coletores de telemetria falharam.'}
                    </p>
                  </div>
                </div>
                {sentinelStatus?.degraded_collectors && sentinelStatus.degraded_collectors.length > 0 && (
                  <div className="flex gap-1 flex-wrap">
                    {sentinelStatus.degraded_collectors.map((c) => (
                      <span key={c} className="text-[9.5px] px-2 py-0.5 rounded bg-[#ff9f0a]/20 font-mono text-[#ffe2b3]">
                        {c}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            )}

            {sentinelStatus?.lifecycle_state === 'FAILED' && (
              <div className="p-4 rounded-2xl bg-[#ff453a]/10 border border-[#ff453a]/30 flex items-center justify-between gap-3 text-[#ffb3ae]">
                <div className="flex items-center gap-3">
                  <ShieldAlert className="w-5 h-5 text-[#ff453a] shrink-0" />
                  <div>
                    <h4 className="text-xs font-semibold text-[#f5f5f7]">
                      Falha Crítica no Sentinel
                    </h4>
                    <p className="text-xs text-[#ffb3ae]/80">
                      {sentinelStatus?.degraded_reason || 'Erro irrecuperável durante a inicialização.'}
                    </p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => runSentinelAudit()}
                  className="text-xs px-3 py-1.5 rounded-lg bg-[#ff453a]/20 hover:bg-[#ff453a]/30 text-[#ffd3d0] font-semibold cursor-pointer"
                >
                  Tentar Reiniciar
                </button>
              </div>
            )}

            {/* 4 Clean Apple KPI Cards (100% Real Telemetry) */}
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3.5">
              <div className="p-4 rounded-2xl glass-card flex flex-col justify-between">
                <div className="flex items-center justify-between text-[11.5px] text-[#8e8e93]">
                  <span>Workers Ativos</span>
                  <button
                    type="button"
                    onClick={() => void refreshRuntimeDiagnostics()}
                    title="Atualizar estado dos workers"
                    className="text-[#8e8e93] hover:text-[#f5f5f7] cursor-pointer"
                  >
                    <RefreshCw className={`w-3.5 h-3.5 ${isRefreshingRuntimeDiagnostics ? 'animate-spin text-[#e2a878]' : ''}`} />
                  </button>
                </div>
                <div className="mt-1.5 flex items-baseline gap-2">
                  <span
                    className={`text-[22px] font-semibold ${
                      totalWorkers > 0
                        ? healthyWorkers.length === totalWorkers
                          ? 'text-[#30d158]'
                          : 'text-[#ff9f0a]'
                        : 'text-[#8e8e93]'
                    }`}
                  >
                    {totalWorkers > 0 ? `${healthyWorkers.length} / ${totalWorkers}` : 'Indisponível'}
                  </span>
                </div>
                <div className="mt-1 text-[11px] text-[#636366] truncate">
                  {totalWorkers > 0
                    ? runtimeWorkerHealth!.map((w) => w.role).join(' · ')
                    : 'Sem telemetria de workers ativa'}
                </div>
              </div>

              <button
                type="button"
                onClick={() => setActiveTab('permissions')}
                className="p-4 rounded-2xl glass-card text-left flex flex-col justify-between hover:border-[#e2a878]/35 transition cursor-pointer"
              >
                <div className="flex items-center justify-between text-[11.5px] text-[#8e8e93]">
                  <span>Aprovações Pendentes</span>
                  <ShieldCheck className="w-4 h-4 text-[#e2a878]" />
                </div>
                <div className="mt-1.5">
                  <span
                    className={`text-[22px] font-semibold ${
                      totalPendingApprovals > 0 ? 'text-[#ff9f0a]' : 'text-[#f5f5f7]'
                    }`}
                  >
                    {totalPendingApprovals}
                  </span>
                </div>
                <div className="mt-1 text-[11px] text-[#636366]">
                  PermissionGateway ({pendingRequests.length}) · Sentinel ({pendingSentinelActionsCount})
                </div>
              </button>

              <div className="p-4 rounded-2xl glass-card flex flex-col justify-between">
                <div className="flex items-center justify-between text-[11.5px] text-[#8e8e93]">
                  <span>Windows Defender</span>
                  <ShieldCheck className="w-4 h-4 text-[#30d158]" />
                </div>
                <div className="mt-1.5">
                  <span
                    className={`text-[22px] font-semibold ${
                      !hasBaselineSecurity
                        ? 'text-[#8e8e93]'
                        : winSec.defender_realtime_enabled !== false
                          ? 'text-[#30d158]'
                          : 'text-[#ff453a]'
                    }`}
                  >
                    {!hasBaselineSecurity
                      ? 'A aguardar'
                      : winSec.defender_realtime_enabled !== false
                        ? 'Ativo'
                        : 'Desativado'}
                  </span>
                </div>
                <div className="mt-1 text-[11px] text-[#636366]">
                  Proteção em tempo real
                </div>
              </div>

              <div className="p-4 rounded-2xl glass-card flex flex-col justify-between">
                <div className="flex items-center justify-between text-[11.5px] text-[#8e8e93]">
                  <span>Windows Firewall</span>
                  <Lock className="w-4 h-4 text-[#30d158]" />
                </div>
                <div className="mt-1.5">
                  <span
                    className={`text-[22px] font-semibold ${
                      !hasBaselineSecurity
                        ? 'text-[#8e8e93]'
                        : winSec.firewall_public_enabled !== false
                          ? 'text-[#30d158]'
                          : 'text-[#ff453a]'
                    }`}
                  >
                    {!hasBaselineSecurity
                      ? 'A aguardar'
                      : winSec.firewall_public_enabled !== false
                        ? 'Ativo'
                        : 'Desativado'}
                  </span>
                </div>
                <div className="mt-1 text-[11px] text-[#636366]">
                  Perfis domínio, privado e público
                </div>
              </div>
            </div>

            {/* 2-Column Apple Detail Row: Baseline Integrity + Workers / Recent Events */}
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              {/* Baseline Integrity & Watchdog Telemetry */}
              <div className="p-5 rounded-2xl glass-card space-y-3.5">
                <div className="flex items-center justify-between">
                  <h3 className="text-[13px] font-semibold text-[#f5f5f7]">Integridade do Baseline</h3>
                  <span className="text-[11px] font-mono text-[#8e8e93]">
                    {sentinelStatus?.status || 'OFFLINE'}
                  </span>
                </div>
                <div className="space-y-2 text-[12px]">
                  <div className="flex items-center justify-between py-2 border-b hairline">
                    <span className="text-[#8e8e93]">Baseline ID</span>
                    <span className="font-mono text-[#e2a878] truncate max-w-[240px]">
                      {String(sentinelBaseline?.baseline_id || 'A aguardar auditoria')}
                    </span>
                  </div>
                  <div className="flex items-center justify-between py-2 border-b hairline">
                    <span className="text-[#8e8e93]">SHA-256</span>
                    <span className="font-mono text-[11px] text-[#d1d1d6] truncate max-w-[240px]">
                      {String(sentinelBaseline?.integrity_hash || '—')}
                    </span>
                  </div>
                  <div className="flex items-center justify-between py-2 border-b hairline">
                    <span className="text-[#8e8e93]">Processos / Rede / Persistência</span>
                    <span className="font-mono text-[#e5e5ea]">
                      {processes.length} · {network.length} · {persistence.length}
                    </span>
                  </div>
                  <div className="flex items-center justify-between py-2 border-b hairline">
                    <span className="text-[#8e8e93]">Recursos Watchdog</span>
                    <span className="font-mono text-[#d1d1d6]">
                      {sentinelStatus ? `${sentinelStatus.memory_mb || 0} MB · CPU ${sentinelStatus.cpu_percent || 0}%` : 'Indisponível'}
                    </span>
                  </div>
                  <div className="flex items-center justify-between pt-1">
                    <span className="text-[#8e8e93]">Hosts / Extensões</span>
                    <span className="font-mono text-[#d1d1d6]">
                      {String(hostsInfo.line_count ?? 0)} linhas · {browserExts.length} ext.
                    </span>
                  </div>
                </div>
              </div>

              {/* Real Workers Status & Recent Security Activity */}
              <div className="p-5 rounded-2xl glass-card space-y-3.5">
                <div className="flex items-center justify-between">
                  <h3 className="text-[13px] font-semibold text-[#f5f5f7]">Estado dos Workers & Eventos</h3>
                  <button
                    type="button"
                    onClick={() => setActiveTab('audit')}
                    className="text-[11px] text-[#e2a878] hover:text-[#f0c097] cursor-pointer"
                  >
                    Ver auditoria ({sentinelEvents.length})
                  </button>
                </div>

                {runtimeWorkerHealth && runtimeWorkerHealth.length > 0 ? (
                  <div className="grid grid-cols-2 gap-2">
                    {runtimeWorkerHealth.map((w) => (
                      <div
                        key={w.role}
                        className="rounded-xl border border-white/[0.07] bg-white/[0.025] px-3 py-2 flex items-center justify-between gap-2"
                      >
                        <div className="min-w-0">
                          <div className="text-[12px] font-semibold text-[#f5f5f7] capitalize">{w.role}</div>
                          <div className="text-[10.5px] font-mono text-[#8e8e93]">
                            {w.pid ? `PID ${w.pid}` : 'Parado'} · {Math.round(w.rss_memory_mb)} MB
                          </div>
                        </div>
                        <span
                          className={`h-2 w-2 rounded-full shrink-0 ${
                            w.running ? 'bg-[#30d158]' : 'bg-[#ff453a]'
                          }`}
                        />
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-2.5 text-[11.5px] text-[#8e8e93]">
                    Telemetria direta dos 4 workers disponível quando executado no runtime desktop Tauri.
                  </div>
                )}

                {sentinelEvents.length === 0 ? (
                  <div className="p-5 rounded-xl bg-white/[0.02] border border-white/[0.06] text-center">
                    <CheckCircle className="w-6 h-6 text-[#30d158]/70 mx-auto mb-1.5" />
                    <p className="text-[12.5px] font-medium text-[#e5e5ea]">Nenhuma anomalia crítica detetada.</p>
                    <p className="text-[11px] text-[#8e8e93] mt-0.5">
                      O sistema mantém a integridade face ao baseline ativo.
                    </p>
                  </div>
                ) : (
                  <div className="space-y-2">
                    {sentinelEvents.slice(0, 3).map((ev) => (
                      <div
                        key={ev.event_id}
                        className="p-3 rounded-xl bg-white/[0.025] border border-white/[0.07] hover:border-[#e2a878]/35 transition flex items-center justify-between gap-3"
                      >
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <span
                              className={`text-[9.5px] font-semibold px-2 py-0.5 rounded-full border uppercase ${
                                ev.severity === 'HIGH_RISK'
                                  ? 'bg-[#ff453a]/15 text-[#ffb3ae] border-[#ff453a]/30'
                                  : ev.severity === 'SUSPICIOUS'
                                    ? 'bg-[#ff9f0a]/15 text-[#ffd599] border-[#ff9f0a]/30'
                                    : 'bg-[#e2a878]/15 text-[#fae1ca] border-[#e2a878]/30'
                              }`}
                            >
                              {ev.severity}
                            </span>
                            <span className="text-[12px] font-medium text-[#f5f5f7] truncate">{ev.event_id}</span>
                          </div>
                          <p className="text-[11px] text-[#8e8e93] truncate mt-1">{ev.rationale}</p>
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0">
                          {!ev.is_known_good && (
                            <button
                              type="button"
                              onClick={() => setKnownGoodModalItem(ev.fingerprint)}
                              className="px-2.5 py-1 rounded-lg bg-white/[0.05] hover:bg-[#30d158]/20 border border-white/[0.08] text-[11px] text-[#d1d1d6] cursor-pointer"
                            >
                              Benigno
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedEvidence(ev as unknown as Record<string, unknown>);
                              setAuditSubTab('evidence');
                              setActiveTab('audit');
                            }}
                            className="p-1.5 rounded-lg hover:bg-white/[0.08] text-[#8e8e93] hover:text-white cursor-pointer"
                          >
                            <ChevronRight className="w-4 h-4" />
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </div>
        )}

        {/* PERMISSIONS & CONTAINMENT TAB */}
        {activeTab === 'permissions' && (
          <div className="space-y-6">
            {/* Live PermissionGateway HITL Queue */}
            <div className="p-5 rounded-2xl glass-card space-y-4">
              <div className="flex items-center justify-between gap-3">
                <div>
                  <h3 className="text-[13.5px] font-semibold text-[#f5f5f7]">
                    PermissionGateway — Aprovações HITL em Tempo Real
                  </h3>
                  <p className="text-[11.5px] text-[#8e8e93] mt-0.5">
                    Ações de risco médio ou elevado de todos os módulos aguardam autorização explícita aqui.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => getPendingPermissions()}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-white/[0.08] bg-white/[0.04] hover:bg-white/[0.08] text-[11.5px] text-[#d1d1d6] cursor-pointer"
                >
                  <RefreshCw className="w-3.5 h-3.5" />
                  <span>Atualizar</span>
                </button>
              </div>

              {pendingRequests.length === 0 ? (
                <div className="p-5 rounded-xl bg-white/[0.02] border border-white/[0.06] text-[12px] text-[#8e8e93] flex items-center gap-2.5">
                  <ShieldCheck className="w-4 h-4 text-[#30d158] shrink-0" />
                  <span>Sem pedidos de permissão pendentes no PermissionGateway.</span>
                </div>
              ) : (
                <div className="space-y-2.5">
                  {pendingRequests.map((req) => {
                    const busy = Boolean(submittingPermissionIds[req.request_id]);
                    const err = decisionErrors[req.request_id];
                    return (
                      <div
                        key={req.request_id}
                        className="p-4 rounded-xl bg-[#ff9f0a]/8 border border-[#ff9f0a]/30 flex flex-col md:flex-row md:items-center justify-between gap-3"
                      >
                        <div className="space-y-1 min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="text-[12.5px] font-semibold text-[#ffe2b3] font-mono">
                              {req.tool_name}
                            </span>
                            <span className="text-[10px] px-2 py-0.5 rounded-full bg-[#ff9f0a]/20 text-[#ffd599] font-mono">
                              {req.risk_level}
                            </span>
                          </div>
                          <p className="text-[12px] text-[#d1d1d6]">{req.reason}</p>
                          {err && <p className="text-[11px] text-[#ffb3ae]">{err}</p>}
                        </div>
                        <div className="flex items-center gap-2 shrink-0">
                          <button
                            type="button"
                            disabled={busy || !isConnected}
                            onClick={() => void handlePermissionDecision(req.request_id, 'deny')}
                            className="px-3 py-1.5 rounded-lg border border-white/[0.10] bg-white/[0.05] hover:bg-[#ff453a]/20 text-[12px] text-[#d1d1d6] cursor-pointer disabled:opacity-45"
                          >
                            Rejeitar
                          </button>
                          <button
                            type="button"
                            disabled={busy || !isConnected}
                            onClick={() => void handlePermissionDecision(req.request_id, 'approve')}
                            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-[#e2a878] hover:bg-[#ebb78d] text-[#0c0d10] font-semibold text-[12px] cursor-pointer disabled:opacity-45"
                          >
                            {busy && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                            <span>Aprovar</span>
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}

              {historyRequests.length > 0 && (
                <div className="pt-2 border-t hairline space-y-1.5">
                  <div className="text-[10.5px] font-semibold uppercase tracking-wider text-[#636366]">
                    Decisões Recentes ({historyRequests.length})
                  </div>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                    {historyRequests.slice(0, 4).map((h) => (
                      <div
                        key={h.request_id}
                        className="px-3 py-2 rounded-lg bg-white/[0.02] border border-white/[0.06] flex items-center justify-between gap-2 text-[11.5px]"
                      >
                        <span className="font-mono text-[#d1d1d6] truncate">{h.tool_name}</span>
                        <span className="font-mono text-[10.5px] text-[#8e8e93] shrink-0">{h.status}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>

            {/* Sentinel Containment Filter Bar */}
            <div className="flex flex-wrap items-center justify-between gap-4 p-3 rounded-xl glass-card">
              <div className="flex items-center gap-2 flex-wrap">
                <span className="text-xs text-[#8e8e93] font-medium">Ações Sentinel:</span>
                {(['all', 'pending', 'completed', 'rolled_back'] as const).map((filter) => (
                  <button
                    key={filter}
                    type="button"
                    onClick={() => setActionFilter(filter)}
                    className={`px-3 py-1 text-xs rounded-lg border transition cursor-pointer ${
                      actionFilter === filter
                        ? 'bg-[#e2a878]/18 border-[#e2a878]/40 text-[#fae1ca] font-medium'
                        : 'border-white/[0.06] bg-white/[0.02] text-[#8e8e93] hover:text-white'
                    }`}
                  >
                    {filter === 'all'
                      ? `Todas (${sentinelActions?.length || 0})`
                      : filter === 'pending'
                        ? `Pendentes (${pendingSentinelActionsCount})`
                        : filter === 'completed'
                          ? `Concluídas (${sentinelActions?.filter((a) => a.status === 'COMPLETED').length || 0})`
                          : `Revertidas (${sentinelActions?.filter((a) => a.status === 'ROLLED_BACK').length || 0})`}
                  </button>
                ))}
              </div>

              <button
                type="button"
                onClick={() => getSentinelActions()}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white/[0.05] hover:bg-white/[0.09] text-xs text-[#d1d1d6] cursor-pointer"
              >
                <RefreshCw className="w-3.5 h-3.5" />
                <span>Atualizar Ações</span>
              </button>
            </div>

            {/* Actions List */}
            {(!sentinelActions || sentinelActions.length === 0) ? (
              <div className="p-12 text-center rounded-lg bg-white/[0.01] border border-white/5 text-gray-500 space-y-2">
                <ShieldCheck className="w-10 h-10 mx-auto text-cyan-400/40" />
                <h4 className="text-sm font-semibold text-gray-300">Nenhuma ação de contenção registada</h4>
                <p className="text-xs text-gray-500 max-w-md mx-auto">
                  O sistema está em operação passiva e nenhum incidente exigiu propostas de mitigação até ao momento.
                </p>
              </div>
            ) : (
              <div className="space-y-4">
                {sentinelActions
                  .filter((a) => {
                    if (actionFilter === 'pending') return a.status === 'PROPOSED' || a.status === 'WAITING_APPROVAL';
                    if (actionFilter === 'completed') return a.status === 'COMPLETED';
                    if (actionFilter === 'rolled_back') return a.status === 'ROLLED_BACK';
                    return true;
                  })
                  .map((action) => {
                    const isPending = action.status === 'PROPOSED' || action.status === 'WAITING_APPROVAL';
                    const isExecuting = action.status === 'APPROVED' || action.status === 'EXECUTING' || action.status === 'VERIFYING';
                    const isCompleted = action.status === 'COMPLETED';
                    const isRolledBack = action.status === 'ROLLED_BACK';
                    const isFailed = action.status === 'FAILED';

                    const actionTypeColor =
                      action.action_type === 'TERMINATE_PROCESS'
                        ? 'bg-rose-500/20 text-rose-300 border-rose-500/40'
                        : action.action_type === 'DISABLE_SCHEDULED_TASK'
                        ? 'bg-amber-500/20 text-amber-300 border-amber-500/40'
                        : action.action_type === 'BLOCK_NETWORK_ENDPOINT'
                        ? 'bg-cyan-500/20 text-cyan-300 border-cyan-500/40'
                        : action.action_type === 'QUARANTINE_FILE'
                        ? 'bg-purple-500/20 text-purple-300 border-purple-500/40'
                        : 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40';

                    return (
                      <div
                        key={action.action_id}
                        className={`p-5 rounded-xl border transition-all space-y-4 ${
                          isPending
                            ? 'bg-amber-500/[0.03] border-amber-500/30 shadow-lg shadow-amber-500/5'
                            : isCompleted
                            ? 'bg-emerald-500/[0.02] border-emerald-500/20'
                            : isFailed
                            ? 'bg-rose-500/[0.03] border-rose-500/30'
                            : 'bg-white/[0.02] border-white/8'
                        }`}
                      >
                        {/* Header */}
                        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/5 pb-3">
                          <div className="flex items-center gap-3">
                            <span className={`px-2.5 py-1 rounded-md text-xs font-bold border font-mono ${actionTypeColor}`}>
                              {action.action_type}
                            </span>
                            <span className="text-xs font-mono text-gray-400">{action.action_id}</span>
                            <span className="text-[10px] text-gray-500 font-mono">
                              Nível: {action.permission_level}
                            </span>
                          </div>

                          <div className="flex items-center gap-2">
                            <span
                              className={`text-[10px] px-2.5 py-1 rounded font-bold font-mono uppercase tracking-wider ${
                                isPending
                                  ? 'bg-amber-500/20 text-amber-300 animate-pulse border border-amber-500/30'
                                  : isExecuting
                                  ? 'bg-blue-500/20 text-blue-300 border border-blue-500/30'
                                  : isCompleted
                                  ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/30'
                                  : isRolledBack
                                  ? 'bg-gray-500/20 text-gray-400 border border-gray-500/30'
                                  : 'bg-rose-500/20 text-rose-300 border border-rose-500/30'
                              }`}
                            >
                              {action.status}
                            </span>
                            <span className="text-[10px] text-gray-500 font-mono">
                              {new Date(action.created_at * 1000).toLocaleTimeString()}
                            </span>
                          </div>
                        </div>

                        {/* Body Details */}
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs">
                          <div>
                            <span className="text-gray-500 uppercase tracking-wider text-[10px] font-mono">Alvo da Ação:</span>
                            <div className="mt-1 font-mono font-bold text-white bg-black/40 px-3 py-2 rounded border border-white/5 break-all">
                              {action.target}
                            </div>
                          </div>

                          <div>
                            <span className="text-gray-500 uppercase tracking-wider text-[10px] font-mono">Motivo / Racional:</span>
                            <p className="mt-1 text-gray-300 leading-relaxed bg-black/40 px-3 py-2 rounded border border-white/5">
                              {action.rationale}
                            </p>
                          </div>
                        </div>

                        {/* Evidence & Rollback Plan */}
                        <div className="flex flex-wrap items-center justify-between gap-3 text-xs pt-1">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span className="text-[10px] text-gray-500 uppercase font-mono">Evidências:</span>
                            {action.evidence_ids.map((evId) => (
                              <button
                                key={evId}
                                onClick={() => {
                                  setSelectedEvidence({ evidence_id: evId, action_id: action.action_id, target: action.target });
                                  setAuditSubTab('evidence');
                                  setActiveTab('audit');
                                }}
                                className="px-2 py-0.5 rounded bg-cyan-500/10 hover:bg-cyan-500/20 border border-cyan-500/30 font-mono text-[10px] text-cyan-300 flex items-center gap-1 cursor-pointer"
                              >
                                <Eye className="w-2.5 h-2.5" />
                                {evId}
                              </button>
                            ))}
                          </div>

                          {action.rollback_available && (
                            <div className="text-[11px] text-gray-400 font-mono flex items-center gap-1.5">
                              <RotateCcw className="w-3 h-3 text-cyan-400" />
                              <span>Rollback: {action.rollback_plan}</span>
                            </div>
                          )}
                        </div>

                        {/* Error message box if failed */}
                        {action.error_message && (
                          <div className="p-3 rounded bg-rose-500/10 border border-rose-500/30 text-rose-300 text-xs font-mono">
                            ⚠️ {action.error_message}
                          </div>
                        )}

                        {/* Actions Control Footer */}
                        <div className="flex items-center justify-between pt-2 border-t border-white/5 gap-3">
                          <div className="text-[10px] text-gray-500 font-mono">
                            {action.approved_by ? `Aprovado por: ${action.approved_by}` : 'Aguardando Operador Humano'}
                          </div>

                          <div className="flex items-center gap-2">
                            {isPending && (
                              <>
                                <button
                                  onClick={() => setRejectReasonModal(action.action_id)}
                                  className="flex items-center gap-1.5 px-3 py-1.5 rounded bg-white/[0.05] hover:bg-rose-500/20 border border-white/10 hover:border-rose-500/30 text-xs text-gray-300 hover:text-rose-200 transition-all cursor-pointer font-semibold"
                                >
                                  <X className="w-3.5 h-3.5" />
                                  <span>Rejeitar</span>
                                </button>
                                <button
                                  onClick={() => setActionConfirmModal(action)}
                                  className="flex items-center gap-1.5 px-4 py-1.5 rounded bg-emerald-500 hover:bg-emerald-400 text-black font-bold text-xs shadow-md transition-all cursor-pointer active:scale-98"
                                >
                                  <Check className="w-3.5 h-3.5" />
                                  <span>Aprovar e Executar</span>
                                </button>
                              </>
                            )}

                            {isCompleted && action.rollback_available && (
                              <button
                                onClick={() => rollbackSentinelAction(action.action_id)}
                                className="flex items-center gap-1.5 px-3 py-1.5 rounded bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 text-amber-200 text-xs font-semibold cursor-pointer transition-all active:scale-98"
                              >
                                <RotateCcw className="w-3.5 h-3.5" />
                                <span>Executar Rollback</span>
                              </button>
                            )}

                            <button
                              onClick={() => {
                                setSelectedEvidence(action as unknown as Record<string, unknown>);
                                setAuditSubTab('evidence');
                                setActiveTab('audit');
                              }}
                              className="px-3 py-1.5 rounded bg-white/[0.05] hover:bg-white/10 text-xs text-gray-400 hover:text-white cursor-pointer"
                            >
                              Inspecionar Ação
                            </button>
                          </div>
                        </div>
                      </div>
                    );
                  })}
              </div>
            )}
          </div>
        )}

        {/* SYSTEM TAB: Processes / Network / Persistence / Extensions */}
        {activeTab === 'system' && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="segmented">
                {[
                  { id: 'processes' as const, label: `Processos (${processes.length})` },
                  { id: 'network' as const, label: `Rede & Portas (${network.length})` },
                  { id: 'persistence' as const, label: `Persistência (${persistence.length})` },
                  { id: 'browser' as const, label: `Extensões (${browserExts.length})` },
                ].map((sub) => (
                  <button
                    key={sub.id}
                    type="button"
                    onClick={() => setSystemSubTab(sub.id)}
                    className={`seg-item ${systemSubTab === sub.id ? 'active' : ''}`}
                  >
                    {sub.label}
                  </button>
                ))}
              </div>
            </div>

        {/* PROCESSES SUB-TAB */}
        {systemSubTab === 'processes' && (
          <div className="space-y-4">
            {/* Search & Filter Bar */}
            <div className="flex flex-wrap items-center justify-between gap-4 p-3 rounded-lg bg-white/[0.02] border border-white/8">
              <div className="relative flex-1 min-w-[240px]">
                <Search className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-gray-500" />
                <input
                  type="text"
                  placeholder="Pesquisar por processo, PID ou caminho do executável..."
                  value={searchFilter}
                  onChange={(e) => setSearchFilter(e.target.value)}
                  className="w-full pl-9 pr-4 py-1.5 bg-black/40 border border-white/10 rounded-md text-xs text-white placeholder-gray-500 outline-none focus:border-cyan-400"
                />
              </div>

              <div className="flex gap-2">
                {(['all', 'temp', 'unsigned'] as const).map((mode) => (
                  <button
                    key={mode}
                    onClick={() => setProcessFilter(mode)}
                    className={`px-3 py-1.5 text-xs rounded-md border transition-all cursor-pointer ${
                      processFilter === mode
                        ? 'bg-cyan-500/20 border-cyan-400 text-cyan-200'
                        : 'bg-white/[0.02] border-white/8 text-gray-400 hover:text-white'
                    }`}
                  >
                    {mode === 'all' ? 'Todos' : mode === 'temp' ? '⚠️ Pastas %TEMP%' : 'Não Assinados'}
                  </button>
                ))}
              </div>
            </div>

            {/* Process Table */}
            <div className="border border-white/8 rounded-lg overflow-hidden bg-white/[0.01]">
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs border-collapse">
                  <thead>
                    <tr className="border-b border-white/8 bg-white/[0.03] text-gray-400 font-mono">
                      <th className="p-3">PID</th>
                      <th className="p-3">Processo</th>
                      <th className="p-3">Caminho Executável</th>
                      <th className="p-3">Assinatura / Signer</th>
                      <th className="p-3">Utilizador</th>
                      <th className="p-3">Hash SHA-256</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/5 font-sans">
                    {filteredProcesses.slice(0, 100).map((p, idx) => (
                      <tr key={idx} className="hover:bg-white/[0.02] transition-colors">
                        <td className="p-3 font-mono text-cyan-300 font-semibold">{p.pid as number}</td>
                        <td className="p-3 font-medium text-white flex items-center gap-2">
                          {String(p.name || '')}
                          {Boolean(p.is_temp_dir) && (
                            <span className="text-[9px] bg-rose-500/20 border border-rose-500/40 text-rose-300 px-1.5 py-0.2 rounded font-mono">
                              %TEMP%
                            </span>
                          )}
                        </td>
                        <td className="p-3 text-gray-400 font-mono text-[11px] max-w-xs truncate" title={p.exe_path as string}>
                          {p.exe_path as string || '-'}
                        </td>
                        <td className="p-3">
                          {p.is_signed === true ? (
                            <span className="text-emerald-400 font-mono text-[10px]">🟢 Assinado</span>
                          ) : p.is_signed === false ? (
                            <span className="text-amber-400 font-mono text-[10px]">⚠️ Não Assinado</span>
                          ) : (
                            <span className="text-gray-500 font-mono text-[10px]">-</span>
                          )}
                        </td>
                        <td className="p-3 text-gray-400">{p.username as string || '-'}</td>
                        <td className="p-3 font-mono text-[10px] text-gray-500 max-w-[140px] truncate" title={p.sha256 as string}>
                          {p.sha256 as string || '-'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}

        {/* NETWORK SUB-TAB */}
        {systemSubTab === 'network' && (
          <div className="space-y-4">
            {/* Filter Bar */}
            <div className="flex flex-wrap items-center justify-between gap-4 p-3 rounded-lg bg-white/[0.02] border border-white/8">
              <div className="relative flex-1 min-w-[240px]">
                <Search className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-gray-500" />
                <input
                  type="text"
                  placeholder="Pesquisar por endereço local, remoto, porta ou PID..."
                  value={searchFilter}
                  onChange={(e) => setSearchFilter(e.target.value)}
                  className="w-full pl-9 pr-4 py-1.5 bg-black/40 border border-white/10 rounded-md text-xs text-white placeholder-gray-500 outline-none focus:border-cyan-400"
                />
              </div>

              <div className="flex gap-2">
                {(['all', 'listen', 'active'] as const).map((mode) => (
                  <button
                    key={mode}
                    onClick={() => setNetworkFilter(mode)}
                    className={`px-3 py-1.5 text-xs rounded-md border transition-all cursor-pointer ${
                      networkFilter === mode
                        ? 'bg-cyan-500/20 border-cyan-400 text-cyan-200'
                        : 'bg-white/[0.02] border-white/8 text-gray-400 hover:text-white'
                    }`}
                  >
                    {mode === 'all' ? 'Todos' : mode === 'listen' ? 'Portas LISTEN' : 'Conexões Ativas'}
                  </button>
                ))}
              </div>
            </div>

            {/* Network Table */}
            <div className="border border-white/8 rounded-lg overflow-hidden bg-white/[0.01]">
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs border-collapse">
                  <thead>
                    <tr className="border-b border-white/8 bg-white/[0.03] text-gray-400 font-mono">
                      <th className="p-3">Protocolo</th>
                      <th className="p-3">Endereço Local</th>
                      <th className="p-3">Porta Local</th>
                      <th className="p-3">Endereço Remoto</th>
                      <th className="p-3">Estado</th>
                      <th className="p-3">PID / Processo</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/5 font-sans">
                    {filteredNetwork.slice(0, 100).map((n, idx) => (
                      <tr key={idx} className="hover:bg-white/[0.02] transition-colors">
                        <td className="p-3 font-mono text-cyan-300 font-bold">{n.protocol as string}</td>
                        <td className="p-3 font-mono text-gray-300">{n.local_address as string}</td>
                        <td className="p-3 font-mono font-bold text-white">{n.local_port as number}</td>
                        <td className="p-3 font-mono text-gray-400">
                          {n.remote_address ? `${n.remote_address}:${n.remote_port}` : '-'}
                        </td>
                        <td className="p-3 font-mono">
                          <span
                            className={`px-2 py-0.5 rounded text-[10px] font-bold ${
                              n.status === 'LISTEN'
                                ? 'bg-emerald-500/10 text-emerald-300 border border-emerald-500/30'
                                : 'bg-cyan-500/10 text-cyan-300 border border-cyan-500/30'
                            }`}
                          >
                            {n.status as string}
                          </span>
                        </td>
                        <td className="p-3 font-medium text-gray-200">
                          {n.process_name ? `${n.process_name} (PID ${n.pid})` : `PID ${n.pid || '-'}`}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}

        {/* PERSISTENCE SUB-TAB */}
        {systemSubTab === 'persistence' && (
          <div className="space-y-4">
            <div className="border border-white/8 rounded-lg overflow-hidden bg-white/[0.01]">
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs border-collapse">
                  <thead>
                    <tr className="border-b border-white/8 bg-white/[0.03] text-gray-400 font-mono">
                      <th className="p-3">Mecanismo</th>
                      <th className="p-3">Nome / Chave</th>
                      <th className="p-3">Destino / Executável</th>
                      <th className="p-3">Localização</th>
                      <th className="p-3">Estado</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/5 font-sans">
                    {persistence.slice(0, 100).map((p, idx) => (
                      <tr key={idx} className="hover:bg-white/[0.02] transition-colors">
                        <td className="p-3 font-mono text-cyan-300 font-semibold">{p.kind as string}</td>
                        <td className="p-3 font-medium text-white">{p.name as string}</td>
                        <td className="p-3 text-gray-400 font-mono text-[11px] max-w-sm truncate" title={p.target_path as string}>
                          {p.target_path as string || '-'}
                        </td>
                        <td className="p-3 text-gray-500 font-mono text-[10px] max-w-xs truncate">{p.location as string || '-'}</td>
                        <td className="p-3">
                          <span className="px-2 py-0.5 rounded text-[10px] font-mono bg-emerald-500/10 text-emerald-300 border border-emerald-500/30">
                            {p.status_label as string || 'KNOWN_GOOD'}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}

        {/* BROWSER EXTENSIONS SUB-TAB */}
        {systemSubTab === 'browser' && (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            {browserExts.map((ext, idx) => {
              const perms = (ext.permissions as string[]) || [];
              const hasSensitive = perms.some((p) =>
                ['cookies', 'webRequest', 'webRequestBlocking', '<all_urls>', '*://*/*'].includes(p)
              );
              return (
                <div
                  key={idx}
                  className="p-4 rounded-lg bg-white/[0.02] border border-white/8 hover:border-cyan-500/30 transition-all flex flex-col justify-between"
                >
                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-mono font-bold text-cyan-400">{ext.browser as string}</span>
                      <span className="text-[10px] font-mono text-gray-500">v{ext.version as string}</span>
                    </div>
                    <h4 className="text-sm font-bold text-white">{ext.name as string}</h4>
                    <p className="text-xs text-gray-400 line-clamp-2">{ext.description as string || 'Sem descrição disponível.'}</p>
                  </div>

                  <div className="mt-4 pt-3 border-t border-white/5 space-y-2">
                    <div className="flex items-center justify-between text-[10px] text-gray-500">
                      <span>Permissões: {perms.length}</span>
                      {hasSensitive && (
                        <span className="text-amber-400 font-bold">⚠️ Permissões Elevadas</span>
                      )}
                    </div>
                    <div className="flex flex-wrap gap-1">
                      {perms.slice(0, 4).map((p, pIdx) => (
                        <span
                          key={pIdx}
                          className="px-1.5 py-0.5 rounded bg-white/[0.04] text-[9px] font-mono text-gray-400"
                        >
                          {p}
                        </span>
                      ))}
                      {perms.length > 4 && (
                        <span className="text-[9px] text-gray-600 font-mono">+{perms.length - 4} mais</span>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        </div>
        )}

        {/* AUDIT TAB: Security Events + Evidence Inspector */}
        {activeTab === 'audit' && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="segmented">
                <button
                  type="button"
                  onClick={() => setAuditSubTab('events')}
                  className={`seg-item ${auditSubTab === 'events' ? 'active' : ''}`}
                >
                  Eventos de Segurança ({sentinelEvents.length})
                </button>
                <button
                  type="button"
                  onClick={() => setAuditSubTab('evidence')}
                  className={`seg-item ${auditSubTab === 'evidence' ? 'active' : ''}`}
                >
                  Evidence Inspector
                </button>
              </div>
            </div>

        {/* SECURITY EVENTS SUB-TAB */}
        {auditSubTab === 'events' && (
          <div className="space-y-4">
            {sentinelEvents.length === 0 ? (
              <div className="p-12 text-center rounded-xl bg-white/[0.02] border border-white/8 space-y-3">
                <ShieldCheck className="w-12 h-12 mx-auto text-emerald-400/70" />
                <h3 className="text-base font-bold text-white">Nenhum Incidente Ativo ou Anomalia Detetada</h3>
                <p className="text-xs text-gray-400 max-w-md mx-auto leading-relaxed">
                  A postura do sistema encontra-se segura. Todos os processos, conexões e entradas de persistência observados estão em conformidade com o baseline de integridade.
                </p>
              </div>
            ) : (
              sentinelEvents.map((ev) => (
                <div
                  key={ev.event_id}
                  className="p-5 rounded-lg bg-white/[0.03] border border-white/8 space-y-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="flex items-center gap-2">
                      <span
                        className={`text-xs font-bold px-2.5 py-0.5 rounded border uppercase ${
                          ev.severity === 'HIGH_RISK'
                            ? 'bg-rose-500/20 text-rose-300 border-rose-500/30'
                            : ev.severity === 'SUSPICIOUS'
                            ? 'bg-amber-500/20 text-amber-300 border-amber-500/30'
                            : ev.severity === 'UNKNOWN'
                            ? 'bg-purple-500/20 text-purple-300 border-purple-500/30'
                            : 'bg-cyan-500/20 text-cyan-300 border-cyan-500/30'
                        }`}
                      >
                        {ev.severity}
                      </span>
                      <span className="text-sm font-bold text-white font-mono">{ev.event_id}</span>
                      <span className="text-xs text-gray-400 font-mono">[{ev.category}]</span>
                      {ev.confidence !== undefined && (
                        <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-white/5 border border-white/10 text-cyan-200">
                          Confiança: {(ev.confidence * 100).toFixed(0)}%
                        </span>
                      )}
                    </div>

                    <div className="text-xs font-mono text-gray-500">
                      Observações: {ev.occurrence_count}x | Primeira: {new Date(ev.first_seen * 1000).toLocaleTimeString()}
                    </div>
                  </div>

                  <p className="text-sm text-gray-200 font-medium">{ev.rationale}</p>

                  <div className="p-3 rounded bg-black/30 border border-white/5 text-xs text-cyan-300">
                    <span className="font-semibold text-white">Recomendação Defensiva:</span> {ev.recommended_action}
                  </div>

                  {/* Human Review Banner if already reviewed */}
                  {ev.human_review && (
                    <div className="p-3 rounded bg-emerald-500/10 border border-emerald-500/30 text-xs text-emerald-300 font-mono flex flex-wrap items-center justify-between gap-2">
                      <span>✓ Revisto por <strong>{ev.human_review.operator}</strong>: <span className="px-2 py-0.5 rounded bg-emerald-500/20 text-emerald-200 uppercase font-bold">{ev.human_review.final_classification}</span> ({ev.human_review.reason})</span>
                      {ev.human_review.is_false_positive && (
                        <span className="px-2 py-0.5 rounded bg-amber-500/20 text-amber-300 border border-amber-500/30 text-[10px] font-bold">
                          FALSO POSITIVO IDENTIFICADO
                        </span>
                      )}
                    </div>
                  )}

                  {/* Observation Timeline */}
                  {ev.observation_timeline && ev.observation_timeline.length > 0 && (
                    <div className="pt-2 border-t border-white/5 space-y-1">
                      <span className="text-[10px] text-gray-500 uppercase tracking-wider font-mono">
                        Linha do Tempo de Observações:
                      </span>
                      <div className="space-y-1">
                        {ev.observation_timeline.map((ot, otIdx) => (
                          <div key={otIdx} className="text-xs text-gray-400 flex items-center gap-2 font-mono">
                            <Clock className="w-3 h-3 text-cyan-400" />
                            <span>{new Date(ot.timestamp * 1000).toLocaleTimeString()}</span>
                            <span className="text-gray-500">—</span>
                            <span>{ot.note}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Human Review Footer Action */}
                  <div className="flex items-center justify-between pt-2 border-t border-white/5 gap-3">
                    <div className="text-[10px] text-gray-500 font-mono">
                      {ev.human_review
                        ? `Classificação Inicial: ${ev.model_classification || ev.severity} | Revisto em ${new Date(ev.human_review.timestamp * 1000).toLocaleTimeString()}`
                        : 'Aguardando Revisão Humana Opcional'}
                    </div>

                    <button
                      onClick={() => {
                        setReviewModalEvent(ev);
                        setReviewClass(ev.severity === 'HIGH_RISK' ? 'BENIGN' : 'KNOWN_GOOD');
                        setReviewReason('');
                      }}
                      className="flex items-center gap-1.5 px-3 py-1.5 rounded bg-purple-500/20 hover:bg-purple-500/30 border border-purple-500/40 text-purple-200 text-xs font-semibold cursor-pointer transition-all active:scale-98"
                    >
                      <UserCheck className="w-3.5 h-3.5 text-purple-400" />
                      <span>Rever Incidente (Human Review)</span>
                    </button>
                  </div>
                </div>
              ))
            )}
          </div>
        )}

        {/* EVIDENCE INSPECTOR SUB-TAB */}
        {auditSubTab === 'evidence' && (
          <div className="space-y-4">
            <div className="p-4 rounded-lg bg-white/[0.02] border border-white/8">
              <h4 className="text-sm font-bold text-white mb-2">Evidence Metadata & Cryptographic Integrity</h4>
              <p className="text-xs text-gray-400 mb-4">
                Todas as evidências recolhidas pelo Sentinel são 100% não-destrutivas, higienizadas contra credenciais e assinadas criptograficamente por SHA-256.
              </p>

              {selectedEvidence ? (
                <div className="p-4 rounded bg-black/40 border border-white/10 font-mono text-xs text-gray-300 overflow-x-auto">
                  <pre>{JSON.stringify(selectedEvidence, null, 2)}</pre>
                </div>
              ) : (
                <div className="p-8 text-center text-gray-500">
                  <Info className="w-8 h-8 mx-auto mb-2 text-cyan-400/50" />
                  <p className="text-xs">Seleciona um evento ou processo para inspecionar os metadados brutos normalizados.</p>
                </div>
              )}
            </div>
          </div>
        )}
          </div>
        )}
        </div>
      </div>

      {/* Accept Known Good Modal */}
      <Modal
        isOpen={Boolean(knownGoodModalItem)}
        onClose={() => setKnownGoodModalItem(null)}
        title={(
          <span className="inline-flex items-center gap-2 text-emerald-300">
            <CheckCircle className="w-4 h-4" />
            <span className="text-slate-100">Aceitar como Known Good</span>
          </span>
        )}
        size="md"
        footer={(
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setKnownGoodModalItem(null)}
              className="px-3.5 py-1.5 rounded-md bg-[#0f1722] border border-slate-700 hover:bg-slate-800 text-xs text-slate-300 cursor-pointer"
            >
              Cancelar
            </button>
            <button
              type="button"
              onClick={handleConfirmKnownGood}
              className="px-4 py-1.5 rounded-md bg-emerald-500 hover:bg-emerald-400 text-slate-950 font-semibold text-xs cursor-pointer"
            >
              Aprovar Alteração
            </button>
          </div>
        )}
      >
        <div className="space-y-3">
          <p className="text-xs text-slate-400">Marca esta alteração como comportamento legítimo.</p>
          <div className="space-y-1.5">
            <label className="text-xs text-slate-300 font-medium block">Motivo da Aprovação:</label>
            <input
              type="text"
              placeholder="Ex: Atualização legítima do Chrome / VS Code..."
              value={knownGoodReason}
              onChange={(e) => setKnownGoodReason(e.target.value)}
              className="w-full px-3 py-2 bg-[#080c12] border border-slate-800 rounded-md text-xs text-white placeholder-slate-500 outline-none focus:border-sky-400"
            />
          </div>
        </div>
      </Modal>

      {/* Action Confirmation & Human Approval Modal */}
      <Modal
        isOpen={Boolean(actionConfirmModal)}
        onClose={() => setActionConfirmModal(null)}
        title={(
          <span className="inline-flex items-center gap-2 text-amber-300">
            <ShieldAlert className="w-4 h-4" />
            <span className="text-slate-100">Autorização de Resposta Defensiva</span>
          </span>
        )}
        size="lg"
        footer={actionConfirmModal && (
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setActionConfirmModal(null)}
              className="px-3.5 py-1.5 rounded-md bg-[#0f1722] border border-slate-700 hover:bg-slate-800 text-xs text-slate-300 cursor-pointer"
            >
              Cancelar
            </button>
            <button
              type="button"
              onClick={() => {
                approveSentinelAction(
                  actionConfirmModal.action_id,
                  'human_operator',
                  'web_session',
                  actionConfirmModal.incident_id
                );
                setActionConfirmModal(null);
              }}
              className="px-4 py-1.5 rounded-md bg-emerald-500 hover:bg-emerald-400 text-slate-950 font-semibold text-xs cursor-pointer"
            >
              Confirmar e Executar
            </button>
          </div>
        )}
      >
        {actionConfirmModal && (
          <div className="space-y-4">
            <div className="text-xs font-mono text-amber-300">
              Ação ID: {actionConfirmModal.action_id}
            </div>
            <div className="p-3 rounded-lg bg-amber-500/12 border border-amber-500/35 text-amber-200 text-xs font-semibold flex items-center gap-2">
              <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0" />
              <span>ESTA AÇÃO ALTERARÁ O SISTEMA (REQUER AUTORIZAÇÃO EXPLÍCITA)</span>
            </div>

            <div className="space-y-2.5 bg-[#080c12] p-4 rounded-lg border border-slate-800 text-xs font-mono">
              <div className="flex justify-between">
                <span className="text-slate-500">Tipo de Ação:</span>
                <span className="text-sky-300 font-bold">{actionConfirmModal.action_type}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">Nível de Risco:</span>
                <span className="text-amber-300">{actionConfirmModal.permission_level}</span>
              </div>
              <div>
                <span className="text-slate-500 block mb-1">Alvo Identificado:</span>
                <div className="bg-[#0f1722] p-2 rounded text-white break-all">{actionConfirmModal.target}</div>
              </div>
              <div>
                <span className="text-slate-500 block mb-1">Racional Defensivo:</span>
                <p className="text-slate-300 font-sans text-xs">{actionConfirmModal.rationale}</p>
              </div>
              {actionConfirmModal.rollback_available && (
                <div className="pt-2 border-t border-slate-800 flex items-center gap-2 text-slate-400 font-sans text-[11px]">
                  <RotateCcw className="w-3.5 h-3.5 text-sky-400" />
                  <span>Plano de Rollback: {actionConfirmModal.rollback_plan}</span>
                </div>
              )}
            </div>

            <div className="text-[11px] text-slate-400">
              A aprovação será auditada e assinada com a identidade da sessão do operador humano.
            </div>
          </div>
        )}
      </Modal>

      {/* Reject Reason Modal */}
      <Modal
        isOpen={Boolean(rejectReasonModal)}
        onClose={() => {
          setRejectReasonModal(null);
          setRejectReasonText('');
        }}
        title={(
          <span className="inline-flex items-center gap-2 text-rose-300">
            <X className="w-4 h-4" />
            <span className="text-slate-100">Rejeitar Proposta de Resposta</span>
          </span>
        )}
        size="md"
        footer={(
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => {
                setRejectReasonModal(null);
                setRejectReasonText('');
              }}
              className="px-3.5 py-1.5 rounded-md bg-[#0f1722] border border-slate-700 hover:bg-slate-800 text-xs text-slate-300 cursor-pointer"
            >
              Voltar
            </button>
            <button
              type="button"
              onClick={() => {
                if (rejectReasonModal) {
                  rejectSentinelAction(rejectReasonModal, rejectReasonText || 'Rejeitado pelo operador');
                  setRejectReasonModal(null);
                  setRejectReasonText('');
                }
              }}
              className="px-4 py-1.5 rounded-md bg-rose-500 hover:bg-rose-400 text-white font-semibold text-xs cursor-pointer"
            >
              Confirmar Rejeição
            </button>
          </div>
        )}
      >
        <div className="space-y-3">
          <p className="text-xs text-slate-400">A ação será cancelada e registada como rejeitada.</p>
          <div className="space-y-1.5">
            <label className="text-xs text-slate-300 font-medium block">Motivo da Rejeição:</label>
            <input
              type="text"
              placeholder="Ex: Falso positivo / processo legítimo de manutenção..."
              value={rejectReasonText}
              onChange={(e) => setRejectReasonText(e.target.value)}
              className="w-full px-3 py-2 bg-[#080c12] border border-slate-800 rounded-md text-xs text-white placeholder-slate-500 outline-none focus:border-rose-400"
            />
          </div>
        </div>
      </Modal>

      {/* HUMAN REVIEW MODAL */}
      <Modal
        isOpen={Boolean(reviewModalEvent)}
        onClose={() => {
          setReviewModalEvent(null);
          setReviewReason('');
        }}
        title={(
          <span className="inline-flex items-center gap-2 text-sky-300">
            <UserCheck className="w-4 h-4" />
            <span className="text-slate-100">Revisão Humana de Incidente</span>
          </span>
        )}
        size="lg"
        footer={reviewModalEvent && (
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => {
                setReviewModalEvent(null);
                setReviewReason('');
              }}
              className="px-3.5 py-1.5 rounded-md bg-[#0f1722] border border-slate-700 hover:bg-slate-800 text-xs text-slate-300 cursor-pointer"
            >
              Cancelar
            </button>
            <button
              type="button"
              onClick={() => {
                submitSentinelReview(
                  reviewModalEvent.event_id,
                  reviewClass,
                  reviewReason || 'Revisão manual concluída pelo operador',
                  'human_operator'
                );
                setReviewModalEvent(null);
                setReviewReason('');
              }}
              className="px-4 py-1.5 rounded-md bg-sky-500 hover:bg-sky-400 text-slate-950 font-semibold text-xs cursor-pointer"
            >
              Confirmar Revisão Humana
            </button>
          </div>
        )}
      >
        {reviewModalEvent && (
          <div className="space-y-4">
            <p className="text-xs text-slate-400">Classificação e verificação manual por operador de segurança.</p>

            <div className="p-3.5 rounded-lg bg-[#080c12] border border-slate-800 space-y-1.5 font-mono text-xs">
              <div className="flex justify-between text-slate-400">
                <span>ID do Incidente:</span>
                <span className="text-white font-bold">{reviewModalEvent.event_id}</span>
              </div>
              <div className="flex justify-between text-slate-400">
                <span>Classificação do Modelo:</span>
                <span className="text-amber-300 font-bold">{reviewModalEvent.model_classification || reviewModalEvent.severity}</span>
              </div>
              <div className="flex justify-between text-slate-400">
                <span>Categoria:</span>
                <span className="text-sky-300">{reviewModalEvent.category}</span>
              </div>
            </div>

            <div className="space-y-2">
              <label className="text-xs text-slate-300 font-medium block">Classificação Final do Operador:</label>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                {['BENIGN', 'KNOWN_GOOD', 'SUSPICIOUS', 'HIGH_RISK', 'UNKNOWN'].map((cls) => (
                  <button
                    key={cls}
                    type="button"
                    onClick={() => setReviewClass(cls)}
                    className={`px-3 py-2 rounded border text-xs font-bold font-mono transition-all cursor-pointer ${
                      reviewClass === cls
                        ? 'border-sky-400 bg-sky-500/20 text-sky-200'
                        : 'border-slate-800 bg-[#0f1722] text-slate-400 hover:border-slate-700 hover:text-white'
                    }`}
                  >
                    {cls}
                  </button>
                ))}
              </div>
            </div>

            <div className="space-y-1.5">
              <label className="text-xs text-slate-300 font-medium block">Justificativa / Motivo da Decisão:</label>
              <textarea
                rows={3}
                placeholder="Ex: Falso positivo verificado. Trata-se de script de build interno ou processo autorizado."
                value={reviewReason}
                onChange={(e) => setReviewReason(e.target.value)}
                className="w-full px-3 py-2 bg-[#080c12] border border-slate-800 rounded-md text-xs text-white placeholder-slate-500 outline-none focus:border-sky-400 resize-none font-sans"
              />
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
};
