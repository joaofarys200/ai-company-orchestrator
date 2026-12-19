import React, { useEffect, useMemo, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  BookOpen,
  Database,
  Eye,
  FileText,
  FolderOpen,
  Link2,
  Loader2,
  Lock,
  Maximize2,
  Network,
  PanelRightClose,
  PanelRightOpen,
  RefreshCw,
  Search,
  Shield,
  Sparkles,
  Trash2,
  Unlink,
  X,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import type {
  ArchitectureMemory,
  EngineeringDecision,
  NoteEnrichmentResultMessage,
  NoteImprovementItem,
  NoteQualityAuditMessage,
  ObsidianVaultStatus,
  RuleMemory,
  VaultDiagnosticsData,
  VaultRagSource,
  VaultRagStatusData,
} from '../../protocol/websocket';
import type { StudyDocument } from '../study/types';
import { ResizableHandle, usePersistedPaneSize } from '../../components/ui';

export interface ObsidianVaultViewProps {
  notes: string[];
  currentNote: { filename: string; content: string } | null;
  vaultStatus?: ObsidianVaultStatus | null;
  isVaultLoading?: boolean;
  vaultActionError?: string | null;
  onClearVaultError?: () => void;
  onAssociateVault?: () => void | Promise<void>;
  onRemoveVault?: () => void | Promise<void>;
  ragStatus?: VaultRagStatusData | null;
  ragSearchResults?: VaultRagSource[];
  isRagIndexing?: boolean;
  isRagSearching?: boolean;
  ragError?: string | null;
  onClearRagError?: () => void;
  onRefreshRagStatus?: () => void;
  onReindexVault?: (force?: boolean) => void;
  onCancelRagReindex?: () => void;
  onSearchRag?: (query: string) => void;
  pendingNoteToOpen?: string | null;
  onConsumePendingNote?: () => void;
  vaultDiagnostics: VaultDiagnosticsData | null;
  vaultImprovementQueue?: NoteImprovementItem[];
  noteQualityAudit: NoteQualityAuditMessage['audit'] | null;
  noteEnrichmentProposal?: NoteEnrichmentResultMessage['proposal'] | null;
  isAuditingNote: boolean;
  isEnrichingNote?: boolean;
  onRefreshNotes: () => void;
  onReadNote: (filename: string) => Promise<string>;
  onSaveNote?: (filename: string, content: string) => void;
  onRefreshDiagnostics: () => void;
  onAuditNoteQuality: (filename: string) => void;
  onEnrichNote?: (filename: string, autoApply?: boolean) => void;
  onRollbackNote?: (filename: string, backupPath?: string) => void;
  onPauseQueueWorker?: () => void;
  onResumeQueueWorker?: () => void;
  onStartImprovementBatch?: (batchSize?: number) => void;
  onGetQueueStatus?: () => void;
  onAskAssistant?: (prompt: string) => void;
  rules?: RuleMemory[];
  architecture?: ArchitectureMemory[];
  decisions?: EngineeringDecision[];
  onDeleteRule?: (key: string) => void;
  onDeleteArchitecture?: (module: string) => void;
  onDeleteDecision?: (decision: string) => void;
  initialSubTab?: 'vault' | 'graph' | 'rules';
  studyDocuments?: StudyDocument[];
  onOpenStudyDocument?: (docId: string) => void;
}

export const ObsidianVaultView: React.FC<ObsidianVaultViewProps> = ({
  notes,
  currentNote,
  vaultStatus,
  isVaultLoading = false,
  vaultActionError = null,
  onClearVaultError,
  onAssociateVault,
  onRemoveVault,
  ragStatus = null,
  ragSearchResults = [],
  isRagIndexing = false,
  isRagSearching = false,
  ragError = null,
  onClearRagError,
  onRefreshRagStatus,
  onReindexVault,
  onCancelRagReindex,
  onSearchRag,
  pendingNoteToOpen = null,
  onConsumePendingNote,
  vaultDiagnostics,
  noteQualityAudit,
  isAuditingNote,
  onRefreshNotes,
  onReadNote,
  onRefreshDiagnostics,
  onAuditNoteQuality,
  rules = [],
  architecture = [],
  decisions = [],
  onDeleteRule,
  onDeleteArchitecture,
  onDeleteDecision,
  initialSubTab = 'vault',
  studyDocuments = [],
  onOpenStudyDocument,
}) => {
  const effectiveStatus: ObsidianVaultStatus = vaultStatus ?? {
    state: 'unconfigured',
    configured: false,
    source: 'none',
    vault_name: null,
    display_location: null,
    notes_count: 0,
    error_code: null,
    error_message: null,
  };

  const isConnected = effectiveStatus.state === 'connected';
  const isError = effectiveStatus.state === 'error';
  const isUnconfigured = effectiveStatus.state === 'unconfigured';
  const vaultScopeKey = isConnected
    ? `${effectiveStatus.vault_name ?? ''}:${effectiveStatus.display_location ?? ''}`
    : 'disconnected';

  const [searchQuery, setSearchQuery] = useState('');
  const [ragQuery, setRagQuery] = useState('');
  const [noteSelection, setNoteSelection] = useState<{
    scopeKey: string;
    filename: string;
    content: string;
    error: string | null;
  }>({ scopeKey: vaultScopeKey, filename: '', content: '', error: null });
  const [isReadingNote, setIsReadingNote] = useState(false);
  const [inspectorOpen, setInspectorOpen] = useState(true);
  const [inspectorTab, setInspectorTab] = useState<'overview' | 'audit'>('overview');
  const [tabOverride, setTabOverride] = useState<{
    base: 'vault' | 'graph' | 'rules';
    tab: 'vault' | 'graph' | 'rules';
  } | null>(null);
  const [graphFilter, setGraphFilter] = useState<'all' | 'hubs' | 'orphans'>('all');
  const [graphZoom, setGraphZoom] = useState<number>(1);
  const [selectedGraphNodeId, setSelectedGraphNodeId] = useState<string | null>(null);
  const [leftWidth, setLeftWidth, resetLeftWidth] = usePersistedPaneSize('jarvis.obsidian.left_width', 272, 200, 420);
  const [rightWidth, setRightWidth, resetRightWidth] = usePersistedPaneSize('jarvis.obsidian.right_width', 340, 260, 520);

  const activeViewTab = tabOverride && tabOverride.base === initialSubTab ? tabOverride.tab : initialSubTab;
  const setActiveViewTab = (tab: 'vault' | 'graph' | 'rules') => {
    setTabOverride({ base: initialSubTab, tab });
  };

  const selectedNote = noteSelection.scopeKey === vaultScopeKey ? noteSelection.filename : '';
  const noteContent = noteSelection.scopeKey === vaultScopeKey ? noteSelection.content : '';
  const noteReadError = noteSelection.scopeKey === vaultScopeKey ? noteSelection.error : null;

  const activeNoteName = isConnected ? selectedNote || currentNote?.filename || '' : '';
  const activeContent =
    currentNote && currentNote.filename === activeNoteName ? noteContent || currentNote.content : noteContent;

  const filteredNotes = useMemo(() => {
    if (!isConnected) return [];
    const q = searchQuery.trim().toLowerCase();
    if (!q) return notes;
    return notes.filter((n) => n.toLowerCase().includes(q));
  }, [isConnected, notes, searchQuery]);

  const orphanSet = useMemo(
    () => new Set((vaultDiagnostics?.genuine_orphans_list || []).map((n) => n.toLowerCase())),
    [vaultDiagnostics]
  );

  const handleSelectNote = async (filename: string) => {
    setNoteSelection({
      scopeKey: vaultScopeKey,
      filename,
      content: '',
      error: null,
    });
    setIsReadingNote(true);
    try {
      const content = await onReadNote(filename);
      setNoteSelection({
        scopeKey: vaultScopeKey,
        filename,
        content,
        error: null,
      });
    } catch (err) {
      setNoteSelection({
        scopeKey: vaultScopeKey,
        filename,
        content: '',
        error: err instanceof Error ? err.message : 'Não foi possível ler a nota selecionada.',
      });
    } finally {
      setIsReadingNote(false);
    }
  };

  const handleWikilinkClick = (target: string) => {
    const normalized = target.trim().toLowerCase();
    const match = notes.find((n) => {
      const bare = n.replace(/\.md$/i, '').toLowerCase();
      return bare === normalized || bare.endsWith(`/${normalized}`) || n.toLowerCase() === normalized;
    });
    if (match) {
      void handleSelectNote(match);
    }
  };

  useEffect(() => {
    if (isConnected && !ragStatus && onRefreshRagStatus) {
      onRefreshRagStatus();
    }
  }, [isConnected, onRefreshRagStatus, ragStatus]);

  useEffect(() => {
    if (!isConnected || !pendingNoteToOpen) return;
    const norm = pendingNoteToOpen.trim().toLowerCase();
    const match = notes.find((n) => n.toLowerCase() === norm) || pendingNoteToOpen;
    setTabOverride({ base: initialSubTab, tab: 'vault' });
    void handleSelectNote(match);
    onConsumePendingNote?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isConnected, pendingNoteToOpen, notes.length]);

  const renderMarkdownPreview = (content: string) => {
    const lines = content.split('\n');
    return lines.map((line, idx) => {
      const h1 = line.match(/^#\s+(.*)/);
      if (h1) {
        return (
          <h1 key={idx} className="mt-4 mb-2 border-b border-slate-800 pb-1.5 text-lg font-bold text-slate-50">
            {h1[1]}
          </h1>
        );
      }
      const h2 = line.match(/^##\s+(.*)/);
      if (h2) {
        return (
          <h2 key={idx} className="mt-3 mb-1.5 text-sm font-bold text-sky-200">
            {h2[1]}
          </h2>
        );
      }
      const h3 = line.match(/^###\s+(.*)/);
      if (h3) {
        return (
          <h3 key={idx} className="mt-2.5 mb-1 text-xs font-semibold uppercase tracking-wide text-slate-300">
            {h3[1]}
          </h3>
        );
      }

      const parts = line.split(/(\[\[[^\]]+\]\])/g);
      return (
        <p key={idx} className="min-h-[1.25rem] text-xs leading-relaxed text-slate-300">
          {parts.map((part, pIdx) => {
            const linkMatch = part.match(/^\[\[([^\]|]+)(?:\|([^\]]+))?\]\]$/);
            if (linkMatch) {
              const target = linkMatch[1];
              const label = linkMatch[2] || target;
              return (
                <button
                  key={pIdx}
                  type="button"
                  onClick={() => handleWikilinkClick(target)}
                  className="mx-0.5 inline-flex items-center gap-1 rounded border border-sky-500/25 bg-sky-500/10 px-1.5 py-0.5 text-[11px] font-medium text-sky-300 hover:bg-sky-500/20 cursor-pointer"
                  title={`Abrir [[${target}]]`}
                >
                  <Link2 className="h-2.5 w-2.5" />
                  {label}
                </button>
              );
            }
            return <React.Fragment key={pIdx}>{part}</React.Fragment>;
          })}
        </p>
      );
    });
  };

  const dist = vaultDiagnostics?.quality_distribution;

  const graphLayout = useMemo(() => {
    const rawNodes = isConnected ? vaultDiagnostics?.graph_nodes ?? [] : [];
    const filteredNodes = rawNodes.filter((n) => {
      if (graphFilter === 'hubs') return Boolean(n.is_hub);
      if (graphFilter === 'orphans') return Boolean(n.is_orphan);
      return true;
    });
    const limited = filteredNodes.slice(0, 60);
    const ids = new Set(limited.map((n) => n.id));
    const sorted = [...limited].sort((a, b) => (b.degree || 0) - (a.degree || 0));
    const cx = 430;
    const cy = 270;
    const positioned = sorted.map((node, idx) => {
      if (idx === 0 && sorted.length > 3) {
        return { ...node, x: cx, y: cy };
      }
      const angle = idx * 2.399963229728653;
      const radius = 55 + Math.sqrt(idx) * 34;
      return {
        ...node,
        x: Math.round(cx + Math.cos(angle) * Math.min(radius, 360)),
        y: Math.round(cy + Math.sin(angle) * Math.min(radius * 0.65, 225)),
      };
    });
    const byId = new Map(positioned.map((n) => [n.id, n]));
    const edges = (vaultDiagnostics?.graph_edges ?? []).filter((e) => ids.has(e.source) && ids.has(e.target));
    return { nodes: positioned, edges, byId };
  }, [graphFilter, isConnected, vaultDiagnostics?.graph_edges, vaultDiagnostics?.graph_nodes]);

  const selectedGraphNode = useMemo(
    () => graphLayout.nodes.find((n) => n.id === selectedGraphNodeId) || null,
    [graphLayout.nodes, selectedGraphNodeId]
  );

  const openNoteFromGraph = (nodeLabelOrId: string) => {
    const lower = nodeLabelOrId.toLowerCase();
    const match = notes.find((n) => {
      const bare = n.replace(/\.md$/i, '').toLowerCase();
      return bare === lower || n.toLowerCase() === lower || bare.endsWith(`/${lower}`);
    });
    if (match) {
      setActiveViewTab('vault');
      void handleSelectNote(match);
    }
  };

  return (
    <div data-testid="obsidian-vault-view" className="flex h-full min-h-0 overflow-hidden bg-[#090a0d] text-[#f5f5f7]">
      {/* Left: Vault Notes Explorer */}
      <aside style={{ width: leftWidth }} className="flex shrink-0 flex-col border-r hairline glass-surface">
        <div className="flex h-[52px] shrink-0 items-center justify-between gap-2 border-b hairline glass-bar px-3.5">
          <div className="flex min-w-0 items-center gap-2">
            <Database className="h-4 w-4 shrink-0 text-[#e2a878]" />
            <span className="truncate text-[13px] font-semibold text-[#f5f5f7]">
              {isConnected ? effectiveStatus.vault_name || 'Obsidian Vault' : 'Obsidian Vault'}
            </span>
            {isConnected ? (
              <span className="shrink-0 rounded-full bg-white/[0.07] px-2 py-0.5 text-[10.5px] font-mono text-[#d1d1d6]">
                {notes.length}
              </span>
            ) : (
              <span
                className={`shrink-0 rounded-full px-2 py-0.5 text-[10.5px] font-medium ${isError
                  ? 'bg-[#ff453a]/15 text-[#ffb3ae]'
                  : 'bg-[#ff9f0a]/15 text-[#ffd599]'
                  }`}
              >
                {isError ? 'Erro' : 'Livre'}
              </span>
            )}
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {onAssociateVault && (
              <button
                type="button"
                onClick={() => void onAssociateVault()}
                disabled={isVaultLoading}
                className="rounded p-1 text-slate-300 hover:bg-slate-800 hover:text-sky-300 disabled:opacity-50 cursor-pointer"
                title={isConnected ? 'Alterar Vault associado' : 'Associar pasta do Vault'}
              >
                <FolderOpen className="h-3.5 w-3.5" />
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                onRefreshNotes();
                if (isConnected) {
                  onRefreshDiagnostics();
                }
              }}
              disabled={isVaultLoading}
              className="rounded p-1 text-slate-300 hover:bg-slate-800 hover:text-white disabled:opacity-50 cursor-pointer"
              title="Atualizar estado do Vault"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${isVaultLoading ? 'animate-spin' : ''}`} />
            </button>
          </div>
        </div>

        {/* Connected Vault Metadata Card in Explorer */}
        {isConnected && (
          <div className="border-b border-slate-800/70 bg-[#0b111a] px-3 py-2 text-[11px] space-y-1">
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1 font-medium text-emerald-300">
                <Lock className="h-3 w-3" />
                <span>Só leitura</span>
              </span>
              <span className="font-mono text-slate-300">
                {notes.length === 1 ? '1 nota' : `${notes.length} notas`}
              </span>
            </div>
            {effectiveStatus.display_location && (
              <p
                className="truncate font-mono text-[11px] text-slate-400"
                title={effectiveStatus.display_location}
              >
                {effectiveStatus.display_location}
              </p>
            )}
          </div>
        )}

        {isConnected && notes.length > 0 && (
          <div className="border-b border-slate-800/70 p-2.5">
            <div className="relative flex items-center">
              <Search className="absolute left-2.5 h-3.5 w-3.5 text-slate-400" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Filtrar notas..."
                className="w-full rounded-lg border border-slate-800 bg-[#0f1722] py-1.5 pl-8 pr-2.5 text-xs text-slate-100 placeholder-slate-400 focus:border-sky-400/50 focus:outline-none"
              />
            </div>
          </div>
        )}

        <div className="flex-1 overflow-y-auto p-2 space-y-0.5">
          {isVaultLoading && !isConnected ? (
            <div className="flex flex-col items-center gap-2 px-3 py-8 text-center text-xs text-slate-300">
              <Loader2 className="h-4 w-4 animate-spin text-sky-400" />
              <span>A verificar Vault...</span>
            </div>
          ) : isUnconfigured ? (
            <div className="rounded-lg border border-slate-800/90 bg-[#0b111a] p-3 text-xs text-slate-300 space-y-2">
              <p className="font-semibold text-slate-100">Sem Vault associado</p>
              <p className="text-[11px] leading-relaxed text-slate-400">
                Seleciona a tua pasta do Obsidian para listar e consultar notas Markdown originais.
              </p>
            </div>
          ) : isError ? (
            <div className="rounded-lg border border-rose-500/30 bg-rose-950/20 p-3 text-xs text-rose-200 space-y-2">
              <p className="font-semibold">Vault inacessível</p>
              <p className="text-[11px] leading-relaxed text-rose-200/80">
                {effectiveStatus.error_message || 'A pasta configurada não está disponível.'}
              </p>
            </div>
          ) : notes.length === 0 ? (
            <div className="px-3 py-8 text-center text-xs text-slate-400 space-y-2">
              <p>Este Vault está vazio (0 notas `.md`).</p>
              {onAssociateVault && (
                <button
                  type="button"
                  onClick={() => void onAssociateVault()}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#0f1722] px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-sky-400/40 hover:text-sky-200 cursor-pointer whitespace-nowrap shrink-0"
                >
                  <FolderOpen className="h-3 w-3" />
                  <span>Escolher outro Vault</span>
                </button>
              )}
            </div>
          ) : filteredNotes.length === 0 ? (
            <div className="px-3 py-8 text-center text-xs text-slate-400">
              Nenhuma nota corresponde ao filtro.
            </div>
          ) : (
            filteredNotes.map((note) => {
              const isActive = note === activeNoteName;
              const isOrphan = orphanSet.has(note.toLowerCase());
              return (
                <button
                  key={note}
                  type="button"
                  onClick={() => void handleSelectNote(note)}
                  className={`flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition cursor-pointer ${isActive
                    ? 'border border-sky-500/35 bg-sky-500/15 text-sky-100'
                    : 'border border-transparent text-slate-200 hover:bg-slate-800/60'
                    }`}
                >
                  <span className="flex items-center gap-2 truncate">
                    <FileText className={`h-3.5 w-3.5 shrink-0 ${isActive ? 'text-sky-400' : 'text-slate-400'}`} />
                    <span className="truncate">{note.replace(/\.md$/i, '')}</span>
                  </span>
                  {isOrphan && (
                    <span
                      className="shrink-0 rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-amber-300"
                      title="Nota órfã no grafo"
                    >
                      órfã
                    </span>
                  )}
                </button>
              );
            })
          )}
        </div>
      </aside>
      <ResizableHandle
        direction="horizontal"
        value={leftWidth}
        min={200}
        max={420}
        onChange={setLeftWidth}
        onReset={resetLeftWidth}
        ariaLabel="Redimensionar explorador de notas"
      />

      {/* Center: Vault Status / Onboarding / Reader / Graph / Rules */}
      <main className="flex min-w-0 flex-1 flex-col overflow-hidden bg-[#090a0d]">
        <div className="flex h-[52px] shrink-0 items-center justify-between gap-2 border-b hairline glass-bar px-4 overflow-hidden">
          <div className="flex items-center gap-2 min-w-0 overflow-x-auto no-scrollbar">
            <div className="segmented shrink-0">
              <button
                type="button"
                data-testid="obsidian-tab-vault"
                onClick={() => setActiveViewTab('vault')}
                className={`seg-item inline-flex items-center gap-1.5 whitespace-nowrap ${activeViewTab === 'vault' ? 'active' : ''}`}
              >
                <FileText className="h-3.5 w-3.5" />
                <span>Notas</span>
              </button>
              <button
                type="button"
                data-testid="obsidian-tab-graph"
                onClick={() => setActiveViewTab('graph')}
                className={`seg-item inline-flex items-center gap-1.5 whitespace-nowrap ${activeViewTab === 'graph' ? 'active' : ''}`}
              >
                <Network className="h-3.5 w-3.5" />
                <span>Grafo</span>
              </button>
              <button
                type="button"
                data-testid="obsidian-tab-rules"
                onClick={() => setActiveViewTab('rules')}
                className={`seg-item inline-flex items-center gap-1.5 whitespace-nowrap ${activeViewTab === 'rules' ? 'active' : ''}`}
              >
                <Shield className="h-3.5 w-3.5" />
                <span>Regras & Memória</span>
              </button>
            </div>
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            {isConnected && (
              <>
                <span className="hidden 2xl:inline-flex items-center gap-1 rounded-full border border-[#30d158]/25 bg-[#30d158]/10 px-2.5 py-1 text-[11px] font-medium text-[#6ee7b7] whitespace-nowrap shrink-0">
                  <Eye className="h-3 w-3" />
                  <span>Só leitura</span>
                </span>

                {activeViewTab === 'vault' && activeNoteName && (
                  <button
                    type="button"
                    onClick={() => {
                      onAuditNoteQuality(activeNoteName);
                      setInspectorOpen(true);
                      setInspectorTab('audit');
                    }}
                    disabled={isAuditingNote}
                    title="Auditar nota em 10 dimensões"
                    className="inline-flex items-center gap-1 rounded-lg border border-white/[0.08] bg-white/[0.04] px-2.5 py-1.5 text-[11.5px] font-medium text-[#d1d1d6] hover:bg-white/[0.08] hover:text-white cursor-pointer disabled:opacity-50 whitespace-nowrap shrink-0"
                  >
                    {isAuditingNote ? <Loader2 className="h-3 w-3 animate-spin" /> : <Activity className="h-3 w-3 text-[#e2a878]" />}
                    <span className="hidden xl:inline">Auditar 10D</span>
                  </button>
                )}

                {onAssociateVault && (
                  <button
                    type="button"
                    data-testid="obsidian-change-vault-btn"
                    onClick={() => void onAssociateVault()}
                    disabled={isVaultLoading}
                    title="Alterar Vault do Obsidian"
                    aria-label="Alterar Vault"
                    className="inline-flex items-center gap-1.5 rounded-lg border border-white/[0.08] bg-white/[0.04] px-2.5 py-1.5 text-[11.5px] font-medium text-[#d1d1d6] hover:bg-white/[0.08] hover:text-white cursor-pointer disabled:opacity-50 whitespace-nowrap shrink-0"
                  >
                    <FolderOpen className="h-3.5 w-3.5 text-[#e2a878]" />
                    <span className="hidden 2xl:inline">Alterar Vault</span>
                  </button>
                )}

                {onRemoveVault && (
                  <button
                    type="button"
                    data-testid="obsidian-remove-vault-btn"
                    onClick={() => void onRemoveVault()}
                    disabled={isVaultLoading}
                    title="Remover associação do Vault"
                    aria-label="Remover associação"
                    className="inline-flex items-center gap-1.5 rounded-lg border border-white/[0.08] bg-white/[0.04] px-2.5 py-1.5 text-[11.5px] font-medium text-[#aeaeb2] hover:border-[#ff453a]/40 hover:text-[#ffb3ae] cursor-pointer disabled:opacity-50 whitespace-nowrap shrink-0"
                  >
                    <Unlink className="h-3.5 w-3.5" />
                    <span className="hidden 2xl:inline">Remover associação</span>
                  </button>
                )}
              </>
            )}

            <button
              type="button"
              onClick={() => setInspectorOpen((v) => !v)}
              className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1.5 text-[11px] cursor-pointer whitespace-nowrap shrink-0 transition ${inspectorOpen
                ? 'border-sky-400/35 bg-sky-500/15 text-sky-200'
                : 'border-slate-800 bg-[#0f1722] text-slate-300 hover:text-white'
                }`}
              title="Alternar Inspetor de Diagnóstico"
              aria-label="Alternar Inspetor de Diagnóstico"
            >
              {inspectorOpen ? <PanelRightClose className="h-3.5 w-3.5" /> : <PanelRightOpen className="h-3.5 w-3.5" />}
              <span className="hidden 2xl:inline">Inspetor</span>
            </button>
          </div>
        </div>

        {/* Connected Vault Metadata Sub-header */}
        {activeViewTab === 'vault' && isConnected && (
          <div className="flex h-8.5 shrink-0 items-center justify-between gap-4 border-b border-slate-800/70 bg-[#080c12] px-4 text-xs">
            <span className="truncate font-semibold text-slate-100" title={activeNoteName || undefined}>
              {activeNoteName || `${effectiveStatus.vault_name || 'Obsidian Vault'} — Seleciona uma nota`}
            </span>
            <div className="flex shrink-0 items-center gap-3 text-[11px] text-slate-400">
              {effectiveStatus.display_location && (
                <span data-testid="obsidian-vault-location" className="hidden md:inline font-mono">
                  {effectiveStatus.display_location}
                </span>
              )}
              <span className="font-mono text-slate-300">
                {notes.length === 1 ? '1 nota' : `${notes.length} notas`}
              </span>
            </div>
          </div>
        )}

        {/* Inline Error Alert Banner when picking an invalid / blocked Vault while state remains intact */}
        {vaultActionError && (
          <div
            data-testid="obsidian-vault-action-error"
            className="mx-4 mt-3 flex items-start justify-between gap-3 rounded-lg border border-rose-500/35 bg-rose-950/25 px-3.5 py-2.5 text-xs text-rose-200"
          >
            <div className="flex items-start gap-2">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
              <div>
                <p className="font-semibold text-rose-100">Não foi possível associar a pasta selecionada</p>
                <p className="mt-0.5 text-[11px] text-rose-200/85">{vaultActionError}</p>
              </div>
            </div>
            {onClearVaultError && (
              <button
                type="button"
                onClick={onClearVaultError}
                className="rounded p-1 text-rose-300 hover:bg-rose-500/20 cursor-pointer"
                aria-label="Fechar aviso"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        )}

        <div className="flex-1 overflow-y-auto p-6">
          {activeViewTab === 'rules' ? (
            <div data-testid="obsidian-rules-panel" className="mx-auto max-w-4xl space-y-6">
              {studyDocuments.length > 0 && (
                <section className="rounded-xl border border-slate-800 bg-[#0b111a] p-5">
                  <div className="mb-3 flex items-center justify-between">
                    <h3 className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-sky-300">
                      <BookOpen className="h-4 w-4" />
                      <span>Materiais de Estudo Ligados ({studyDocuments.length})</span>
                    </h3>
                  </div>
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                    {studyDocuments.slice(0, 6).map((doc) => (
                      <button
                        key={doc.document_id}
                        type="button"
                        onClick={() => onOpenStudyDocument?.(doc.document_id)}
                        className="flex items-center justify-between rounded-lg border border-slate-800 bg-[#080c12] px-3 py-2 text-left text-xs transition hover:border-sky-400/40 cursor-pointer"
                      >
                        <span className="truncate font-medium text-white">{doc.title}</span>
                        <span className="ml-2 shrink-0 text-[10px] font-mono text-sky-300">{doc.source_type}</span>
                      </button>
                    ))}
                  </div>
                </section>
              )}

              <section className="rounded-xl border border-slate-800 bg-[#0b111a] p-5">
                <h3 className="mb-3 text-xs font-semibold uppercase tracking-wider text-amber-300">
                  Regras & Memória Operacional ({rules.length})
                </h3>
                {rules.length === 0 ? (
                  <p className="text-xs text-slate-400">Sem regras persistidas neste projeto.</p>
                ) : (
                  <div className="space-y-2">
                    {rules.map((rule) => (
                      <div key={rule.rule_key} className="flex items-start justify-between gap-3 rounded-lg border border-slate-800 bg-[#080c12] p-3 text-xs">
                        <div>
                          <div className="font-mono text-[11px] font-semibold text-sky-300">{rule.rule_key}</div>
                          <p className="mt-0.5 text-slate-200">{rule.description}</p>
                          {rule.correction && <p className="mt-1 text-[11px] text-emerald-300">Correção: {rule.correction}</p>}
                        </div>
                        {onDeleteRule && (
                          <button
                            type="button"
                            onClick={() => onDeleteRule(rule.rule_key)}
                            className="rounded p-1 text-slate-400 hover:bg-rose-500/10 hover:text-rose-400 cursor-pointer"
                            title="Remover regra"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </section>

              <section className="rounded-xl border border-slate-800 bg-[#0b111a] p-5">
                <h3 className="mb-3 text-xs font-semibold uppercase tracking-wider text-sky-300">
                  Memória de Arquitetura ({architecture.length})
                </h3>
                {architecture.length === 0 ? (
                  <p className="text-xs text-slate-400">Sem módulos registados na memória arquitetural.</p>
                ) : (
                  <div className="space-y-2">
                    {architecture.map((arch) => (
                      <div key={arch.module} className="flex items-start justify-between gap-3 rounded-lg border border-slate-800 bg-[#080c12] p-3 text-xs">
                        <div>
                          <div className="font-mono font-semibold text-white">{arch.module}</div>
                          {arch.purpose && <p className="mt-0.5 text-slate-300">{arch.purpose}</p>}
                          {arch.constraints && <p className="mt-0.5 text-[11px] text-amber-300">Restrições: {arch.constraints}</p>}
                        </div>
                        {onDeleteArchitecture && (
                          <button
                            type="button"
                            onClick={() => onDeleteArchitecture(arch.module)}
                            className="rounded p-1 text-slate-400 hover:bg-rose-500/10 hover:text-rose-400 cursor-pointer"
                            title="Remover memória arquitetural"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </section>

              <section className="rounded-xl border border-slate-800 bg-[#0b111a] p-5">
                <h3 className="mb-3 text-xs font-semibold uppercase tracking-wider text-emerald-300">
                  Decisões de Engenharia ({decisions.length})
                </h3>
                {decisions.length === 0 ? (
                  <p className="text-xs text-slate-400">Sem decisões de engenharia registadas.</p>
                ) : (
                  <div className="space-y-2">
                    {decisions.map((dec, idx) => (
                      <div key={`${dec.decision}-${idx}`} className="flex items-start justify-between gap-3 rounded-lg border border-slate-800 bg-[#080c12] p-3 text-xs">
                        <div>
                          <div className="font-semibold text-white">{dec.decision}</div>
                          <p className="mt-0.5 text-slate-300">{dec.reason}</p>
                          {dec.impact && <p className="mt-0.5 text-[11px] text-sky-300">Impacto: {dec.impact}</p>}
                        </div>
                        {onDeleteDecision && (
                          <button
                            type="button"
                            onClick={() => onDeleteDecision(dec.decision)}
                            className="rounded p-1 text-slate-400 hover:bg-rose-500/10 hover:text-rose-400 cursor-pointer"
                            title="Remover decisão"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </section>
            </div>
          ) : isVaultLoading && !isConnected ? (
            <div className="mx-auto flex h-full max-w-md flex-col items-center justify-center text-center gap-3">
              <Loader2 className="h-7 w-7 animate-spin text-sky-400" />
              <p className="text-sm font-semibold text-slate-100">A carregar Vault do Obsidian...</p>
              <p className="text-xs text-slate-400">A validar a pasta associada e a listar notas Markdown.</p>
            </div>
          ) : isUnconfigured ? (
            <div
              data-testid="obsidian-unconfigured-state"
              className="mx-auto flex h-full max-w-xl flex-col items-center justify-center text-center"
            >
              <div className="w-full rounded-2xl border border-slate-800 bg-[#0b111a] p-7 shadow-lg space-y-5">
                <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-xl border border-sky-500/25 bg-sky-500/10 text-sky-400">
                  <Database className="h-6 w-6" />
                </div>

                <div className="space-y-2">
                  <span className="inline-flex items-center rounded-full border border-amber-400/30 bg-amber-500/10 px-2.5 py-0.5 text-[11px] font-semibold text-amber-200">
                    Vault não configurado
                  </span>
                  <h2 className="text-lg font-semibold text-slate-50">
                    Associa o teu Vault do Obsidian
                  </h2>
                  <p className="mx-auto max-w-md text-xs leading-relaxed text-slate-300">
                    Liga a pasta onde guardas as tuas notas Markdown do Obsidian para consultá-las, seguir ligações `[[wikilinks]]` e explorar o grafo diretamente no JARVIS OS.
                  </p>
                </div>

                <div className="rounded-xl border border-emerald-500/25 bg-emerald-950/20 px-4 py-3 text-left text-xs text-emerald-200 flex items-start gap-2.5">
                  <Lock className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
                  <p className="leading-relaxed">
                    <strong>Só leitura · Sem cópias nem alterações:</strong> o JARVIS lê diretamente a pasta original autorizada. Nenhuma nota será copiada, movida, renomeada ou modificada.
                  </p>
                </div>

                {onAssociateVault && (
                  <div className="flex justify-center">
                    <button
                      type="button"
                      data-testid="obsidian-associate-vault-btn"
                      onClick={() => void onAssociateVault()}
                      disabled={isVaultLoading}
                      className="inline-flex items-center gap-2 rounded-xl bg-sky-500 px-5 py-2.5 text-xs font-semibold text-slate-950 hover:bg-sky-400 disabled:opacity-50 cursor-pointer whitespace-nowrap shrink-0 transition"
                    >
                      {isVaultLoading ? <Loader2 className="h-4 w-4 animate-spin" /> : <FolderOpen className="h-4 w-4" />}
                      <span>Associar Vault do Obsidian</span>
                    </button>
                  </div>
                )}
              </div>
            </div>
          ) : isError ? (
            <div
              data-testid="obsidian-error-state"
              className="mx-auto flex h-full max-w-xl flex-col items-center justify-center text-center"
            >
              <div className="w-full rounded-2xl border border-rose-500/30 bg-[#0b111a] p-7 shadow-lg space-y-5">
                <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-xl border border-rose-500/30 bg-rose-500/10 text-rose-400">
                  <AlertTriangle className="h-6 w-6" />
                </div>

                <div className="space-y-2">
                  <span className="inline-flex items-center gap-1.5 rounded-full border border-rose-500/30 bg-rose-500/15 px-2.5 py-0.5 text-[11px] font-semibold text-rose-200">
                    <span>Vault inacessível</span>
                    {effectiveStatus.error_code && (
                      <span className="font-mono text-[10px] opacity-80">({effectiveStatus.error_code})</span>
                    )}
                  </span>
                  <h2 className="text-lg font-semibold text-slate-50">
                    Não foi possível abrir o Vault associado
                  </h2>
                  {effectiveStatus.vault_name && (
                    <p className="text-xs font-medium text-slate-200">
                      {effectiveStatus.vault_name}
                      {effectiveStatus.display_location && (
                        <span className="ml-2 font-mono text-slate-400">({effectiveStatus.display_location})</span>
                      )}
                    </p>
                  )}
                  <p className="mx-auto max-w-md text-xs leading-relaxed text-rose-200/90">
                    {effectiveStatus.error_message ||
                      'A pasta selecionada deixou de existir, foi movida ou não tem permissões de leitura.'}
                  </p>
                </div>

                <div className="flex flex-wrap items-center justify-center gap-2.5">
                  {onAssociateVault && (
                    <button
                      type="button"
                      onClick={() => void onAssociateVault()}
                      disabled={isVaultLoading}
                      className="inline-flex items-center gap-1.5 rounded-xl bg-sky-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-sky-400 disabled:opacity-50 cursor-pointer whitespace-nowrap shrink-0"
                    >
                      <FolderOpen className="h-3.5 w-3.5" />
                      <span>Selecionar outra pasta</span>
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={onRefreshNotes}
                    disabled={isVaultLoading}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700 bg-[#0f1722] px-4 py-2 text-xs font-medium text-slate-200 hover:border-sky-400/40 cursor-pointer whitespace-nowrap shrink-0"
                  >
                    <RefreshCw className="h-3.5 w-3.5" />
                    <span>Tentar novamente</span>
                  </button>
                  {onRemoveVault && (
                    <button
                      type="button"
                      onClick={() => void onRemoveVault()}
                      disabled={isVaultLoading}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-rose-500/30 bg-rose-950/30 px-4 py-2 text-xs font-medium text-rose-200 hover:bg-rose-900/40 cursor-pointer whitespace-nowrap shrink-0"
                    >
                      <Unlink className="h-3.5 w-3.5" />
                      <span>Remover associação</span>
                    </button>
                  )}
                </div>
              </div>
            </div>
          ) : activeViewTab === 'graph' ? (
            <div className="flex h-full flex-col gap-3">
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-[#0b111a] px-4 py-2.5 text-xs">
                <div className="flex items-center gap-1.5">
                  {[
                    { id: 'all' as const, label: `Tudo (${vaultDiagnostics?.graph_nodes?.length ?? 0})` },
                    { id: 'hubs' as const, label: 'Hubs' },
                    { id: 'orphans' as const, label: 'Órfãs' },
                  ].map((f) => (
                    <button
                      key={f.id}
                      type="button"
                      onClick={() => setGraphFilter(f.id)}
                      className={`rounded-md px-2.5 py-1 transition cursor-pointer ${graphFilter === f.id ? 'bg-sky-500/20 text-sky-200 font-semibold' : 'text-slate-400 hover:text-white'
                        }`}
                    >
                      {f.label}
                    </button>
                  ))}
                </div>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setGraphZoom((z) => Math.max(0.6, +(z - 0.15).toFixed(2)))}
                    className="rounded border border-slate-700 bg-[#080c12] p-1 text-slate-300 hover:text-white cursor-pointer"
                    title="Reduzir zoom"
                  >
                    <ZoomOut className="h-3.5 w-3.5" />
                  </button>
                  <span className="w-11 text-center font-mono text-[11px] text-slate-300">
                    {Math.round(graphZoom * 100)}%
                  </span>
                  <button
                    type="button"
                    onClick={() => setGraphZoom((z) => Math.min(2, +(z + 0.15).toFixed(2)))}
                    className="rounded border border-slate-700 bg-[#080c12] p-1 text-slate-300 hover:text-white cursor-pointer"
                    title="Aumentar zoom"
                  >
                    <ZoomIn className="h-3.5 w-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={() => setGraphZoom(1)}
                    className="rounded border border-slate-700 bg-[#080c12] p-1 text-slate-300 hover:text-white cursor-pointer"
                    title="Repor zoom"
                  >
                    <Maximize2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>

              {graphLayout.nodes.length === 0 ? (
                <div className="flex flex-1 flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 bg-[#0b111a]/60 p-8 text-center">
                  <Network className="mb-3 h-8 w-8 text-slate-400" />
                  <p className="text-sm font-semibold text-white">Sem nós disponíveis neste filtro</p>
                  <p className="mt-1 text-xs text-slate-400">
                    {notes.length === 0
                      ? 'Este Vault ainda não possui notas Markdown.'
                      : 'Clica em Atualizar Diagnóstico ou seleciona outro filtro para visualizar ligações entre notas.'}
                  </p>
                </div>
              ) : (
                <div className="relative flex-1 min-h-[380px] overflow-hidden rounded-xl border border-slate-800 bg-[#070a10]">
                  <svg
                    data-testid="obsidian-graph-canvas"
                    viewBox="0 0 860 540"
                    className="h-full w-full select-none"
                  >
                    <g transform={`translate(430 270) scale(${graphZoom}) translate(-430 -270)`}>
                      {graphLayout.edges.map((edge, idx) => {
                        const s = graphLayout.byId.get(edge.source);
                        const t = graphLayout.byId.get(edge.target);
                        if (!s || !t) return null;
                        const highlighted =
                          selectedGraphNodeId === edge.source || selectedGraphNodeId === edge.target;
                        return (
                          <line
                            key={`${edge.source}-${edge.target}-${idx}`}
                            x1={s.x}
                            y1={s.y}
                            x2={t.x}
                            y2={t.y}
                            stroke={highlighted ? '#38bdf8' : '#1e293b'}
                            strokeOpacity={highlighted ? 0.85 : 0.65}
                            strokeWidth={highlighted ? 1.8 : 1}
                          />
                        );
                      })}
                      {graphLayout.nodes.map((node) => {
                        const isSelected = node.id === selectedGraphNodeId;
                        const radius = Math.min(18, 7 + (node.degree || 0) * 1.4);
                        const fill = node.is_orphan
                          ? '#f59e0b'
                          : node.is_hub
                            ? '#38bdf8'
                            : (node.score ?? 100) < 60
                              ? '#f43f5e'
                              : '#10b981';
                        return (
                          <g
                            key={node.id}
                            transform={`translate(${node.x}, ${node.y})`}
                            onClick={() => setSelectedGraphNodeId(node.id)}
                            onDoubleClick={() => openNoteFromGraph(node.label || node.id)}
                            className="cursor-pointer"
                          >
                            <circle
                              r={radius + (isSelected ? 4 : 0)}
                              fill={fill}
                              fillOpacity={isSelected ? 0.95 : 0.78}
                              stroke={isSelected ? '#ffffff' : '#0b111a'}
                              strokeWidth={isSelected ? 2.5 : 1.5}
                            />
                            <text
                              y={radius + 13}
                              textAnchor="middle"
                              className="fill-slate-300 text-[10px] font-medium pointer-events-none"
                            >
                              {(node.label || node.id).slice(0, 22)}
                            </text>
                          </g>
                        );
                      })}
                    </g>
                  </svg>

                  {selectedGraphNode && (
                    <div className="absolute bottom-3 left-3 right-3 sm:right-auto sm:w-80 rounded-xl border border-slate-700/90 bg-[#0d141f] p-3 text-xs shadow-2xl">
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate font-semibold text-white">{selectedGraphNode.label}</span>
                        <span className="font-mono text-[11px] text-sky-300">grau {selectedGraphNode.degree}</span>
                      </div>
                      <div className="mt-1 flex items-center gap-3 text-[11px] text-slate-300">
                        <span>Entrada: {selectedGraphNode.in_degree}</span>
                        <span>Saída: {selectedGraphNode.out_degree}</span>
                        {selectedGraphNode.score !== null && selectedGraphNode.score !== undefined && (
                          <span>Score: {selectedGraphNode.score.toFixed(0)}%</span>
                        )}
                      </div>
                      <div className="mt-2.5 flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => openNoteFromGraph(selectedGraphNode.label || selectedGraphNode.id)}
                          className="rounded-lg bg-sky-600 px-3 py-1 text-[11px] font-semibold text-white hover:bg-sky-500 cursor-pointer"
                        >
                          Abrir Nota
                        </button>
                        <button
                          type="button"
                          onClick={() => setSelectedGraphNodeId(null)}
                          className="rounded-lg px-2 py-1 text-[11px] text-slate-400 hover:text-white cursor-pointer"
                        >
                          Fechar
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          ) : isReadingNote ? (
            <div className="mx-auto flex h-full max-w-md flex-col items-center justify-center text-center gap-2">
              <Loader2 className="h-6 w-6 animate-spin text-sky-400" />
              <p className="text-xs text-slate-300">A ler nota selecionada...</p>
            </div>
          ) : noteReadError ? (
            <div className="mx-auto max-w-lg rounded-xl border border-rose-500/30 bg-rose-950/20 p-5 text-xs text-rose-200 space-y-2">
              <p className="font-semibold text-rose-100">Erro ao abrir nota</p>
              <p>{noteReadError}</p>
            </div>
          ) : !activeNoteName ? (
            notes.length === 0 ? (
              <div
                data-testid="obsidian-empty-vault-state"
                className="mx-auto flex h-full max-w-lg flex-col items-center justify-center text-center space-y-3"
              >
                <div className="flex h-12 w-12 items-center justify-center rounded-xl border border-slate-700 bg-[#0b111a] text-slate-300">
                  <FileText className="h-6 w-6" />
                </div>
                <h2 className="text-sm font-semibold text-slate-100">
                  Vault "{effectiveStatus.vault_name}" associado sem notas Markdown
                </h2>
                <p className="text-xs leading-relaxed text-slate-400">
                  Não foram encontrados ficheiros `.md` nesta pasta (pastas internas como `.obsidian` são ignoradas). Podes atualizar ou associar outro Vault.
                </p>
                <div className="flex items-center gap-2 pt-1">
                  {onAssociateVault && (
                    <button
                      type="button"
                      onClick={() => void onAssociateVault()}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#0f1722] px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-sky-400/40 cursor-pointer whitespace-nowrap shrink-0"
                    >
                      <FolderOpen className="h-3.5 w-3.5 text-sky-400" />
                      <span>Alterar Vault</span>
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={onRefreshNotes}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-[#0b111a] px-3 py-1.5 text-xs font-medium text-slate-300 hover:text-white cursor-pointer whitespace-nowrap shrink-0"
                  >
                    <RefreshCw className="h-3.5 w-3.5" />
                    <span>Atualizar</span>
                  </button>
                </div>
              </div>
            ) : (
              <div className="mx-auto flex h-full max-w-lg flex-col items-center justify-center text-center space-y-2">
                <div className="mb-1 flex h-12 w-12 items-center justify-center rounded-xl border border-sky-500/25 bg-sky-500/10 text-sky-400">
                  <Database className="h-6 w-6" />
                </div>
                <h2 className="text-sm font-semibold text-white">
                  {effectiveStatus.vault_name || 'Obsidian Vault'} · {notes.length} {notes.length === 1 ? 'nota' : 'notas'}
                </h2>
                <p className="text-xs text-slate-300">
                  Seleciona uma nota à esquerda para ler o conteúdo Markdown, navegar `[[wikilinks]]` ou consultar a saúde do grafo.
                </p>
              </div>
            )
          ) : (
            <article className="mx-auto max-w-3xl rounded-xl border border-slate-800/80 bg-[#0b111a] p-6 shadow-lg space-y-1.5">
              {renderMarkdownPreview(activeContent || '')}
            </article>
          )}
        </div>
      </main>

      {/* Right: Read-only Graph Health & Audit Inspector */}
      {inspectorOpen && (
        <>
          <ResizableHandle
            direction="horizontal"
            reverse
            value={rightWidth}
            min={260}
            max={520}
            onChange={setRightWidth}
            onReset={resetRightWidth}
            ariaLabel="Redimensionar inspetor Obsidian"
          />
          <aside style={{ width: rightWidth }} className="flex shrink-0 flex-col border-l border-slate-800/80 bg-[#090e15]">
            <div className="flex items-center gap-1 border-b border-slate-800/80 bg-[#0b1016] p-2 text-[11px]">
              {[
                { id: 'overview', label: 'Saúde do Grafo' },
                { id: 'audit', label: 'Auditoria 10D' },
              ].map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setInspectorTab(tab.id as 'overview' | 'audit')}
                  className={`flex-1 rounded-md px-2 py-1.5 font-medium transition cursor-pointer ${inspectorTab === tab.id
                    ? 'bg-sky-500/20 text-sky-200'
                    : 'text-slate-400 hover:text-white'
                    }`}
                >
                  {tab.label}
                </button>
              ))}
            </div>

            <div className="flex-1 overflow-y-auto p-3.5 space-y-4">
              {!isConnected ? (
                <div className="rounded-lg border border-slate-800 bg-[#0b111a] p-4 text-center text-xs text-slate-400">
                  Associa um Vault do Obsidian para inspecionar métricas locais do grafo e auditoria de notas.
                </div>
              ) : inspectorTab === 'overview' ? (
                <>
                  {/* RAG Index & Semantic Vault Search Panel */}
                  <div
                    data-testid="obsidian-rag-panel"
                    className="rounded-lg border border-sky-500/25 bg-[#0b131e] p-3 space-y-2.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5 text-[11px] font-semibold text-sky-200">
                        <Sparkles className="h-3.5 w-3.5 text-sky-400 shrink-0" />
                        <span>Índice RAG Obsidian</span>
                      </div>
                      <span
                        data-testid="obsidian-rag-status-badge"
                        className={`rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${isRagIndexing
                          ? 'bg-sky-500/20 text-sky-300'
                          : ragStatus?.index_status === 'indexed'
                            ? 'bg-emerald-500/15 text-emerald-300'
                            : ragStatus?.index_status === 'stale'
                              ? 'bg-amber-500/15 text-amber-300'
                              : ragStatus?.index_status === 'error'
                                ? 'bg-rose-500/15 text-rose-300'
                                : 'bg-slate-800 text-slate-300'
                          }`}
                      >
                        {isRagIndexing
                          ? 'A indexar'
                          : ragStatus?.index_status === 'indexed'
                            ? 'Indexado'
                            : ragStatus?.index_status === 'stale'
                              ? 'Desatualizado'
                              : ragStatus?.index_status === 'cancelled'
                                ? 'Cancelado'
                                : ragStatus?.index_status === 'error'
                                  ? 'Erro'
                                  : 'Por indexar'}
                      </span>
                    </div>

                    <div className="grid grid-cols-2 gap-1.5 text-[11px]">
                      <div className="rounded border border-slate-800/80 bg-[#0d1624] px-2 py-1.5">
                        <div className="text-[10px] text-slate-400">Notas / Chunks</div>
                        <div className="font-mono font-semibold text-slate-100">
                          {ragStatus ? `${ragStatus.indexed_notes}/${ragStatus.total_vault_notes} · ${ragStatus.indexed_chunks}` : '—'}
                        </div>
                      </div>
                      <div className="rounded border border-slate-800/80 bg-[#0d1624] px-2 py-1.5">
                        <div className="text-[10px] text-slate-400">Modo Vetorial</div>
                        <div className="truncate font-mono text-sky-300" title={ragStatus?.embedding_mode || 'local_ngram_v1'}>
                          {ragStatus?.embedding_model || ragStatus?.embedding_mode || 'local_ngram_v1'}
                        </div>
                      </div>
                    </div>

                    {ragError && (
                      <div className="flex items-start justify-between gap-2 rounded border border-rose-500/30 bg-rose-950/30 px-2.5 py-2 text-[11px] text-rose-200">
                        <span className="leading-snug">{ragError}</span>
                        {onClearRagError && (
                          <button
                            type="button"
                            onClick={onClearRagError}
                            className="shrink-0 text-rose-300 hover:text-white cursor-pointer"
                            title="Dispensar erro"
                          >
                            <X className="h-3 w-3" />
                          </button>
                        )}
                      </div>
                    )}

                    <div className="flex flex-wrap items-center gap-1.5">
                      {onReindexVault && (
                        <button
                          type="button"
                          data-testid="obsidian-rag-reindex-btn"
                          onClick={() => onReindexVault(true)}
                          disabled={isRagIndexing}
                          className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg border border-sky-500/35 bg-sky-500/15 px-2.5 py-1.5 text-[11px] font-semibold text-sky-200 hover:bg-sky-500/25 disabled:opacity-50 cursor-pointer whitespace-nowrap shrink-0"
                        >
                          <RefreshCw className={`h-3 w-3 ${isRagIndexing ? 'animate-spin' : ''}`} />
                          <span>{isRagIndexing ? 'A reindexar...' : 'Reindexar Vault'}</span>
                        </button>
                      )}
                      {isRagIndexing && onCancelRagReindex && (
                        <button
                          type="button"
                          data-testid="obsidian-rag-cancel-btn"
                          onClick={onCancelRagReindex}
                          className="inline-flex items-center gap-1 rounded-lg border border-rose-500/35 bg-rose-950/30 px-2.5 py-1.5 text-[11px] font-medium text-rose-200 hover:bg-rose-900/40 cursor-pointer whitespace-nowrap shrink-0"
                        >
                          <X className="h-3 w-3" />
                          <span>Cancelar</span>
                        </button>
                      )}
                    </div>

                    {onSearchRag && (
                      <form
                        onSubmit={(e) => {
                          e.preventDefault();
                          onSearchRag(ragQuery);
                        }}
                        className="pt-1 space-y-2 border-t border-slate-800/80"
                      >
                        <div className="flex items-center gap-1.5">
                          <div className="relative flex-1">
                            <Search className="absolute left-2 top-1/2 -translate-y-1/2 h-3 w-3 text-slate-400" />
                            <input
                              type="text"
                              data-testid="obsidian-rag-search-input"
                              value={ragQuery}
                              onChange={(e) => setRagQuery(e.target.value)}
                              placeholder="Pesquisa semântica nas notas..."
                              className="w-full rounded-lg border border-slate-800 bg-[#0d1624] py-1.5 pl-7 pr-2 text-[11px] text-slate-100 placeholder-slate-400 focus:border-sky-400/50 focus:outline-none"
                            />
                          </div>
                          <button
                            type="submit"
                            data-testid="obsidian-rag-search-btn"
                            disabled={isRagSearching || !ragQuery.trim()}
                            className="rounded-lg border border-sky-500/35 bg-sky-500/20 px-2.5 py-1.5 text-[11px] font-semibold text-sky-200 hover:bg-sky-500/30 disabled:opacity-50 cursor-pointer whitespace-nowrap shrink-0"
                          >
                            {isRagSearching ? <Loader2 className="h-3 w-3 animate-spin" /> : 'Pesquisar'}
                          </button>
                        </div>

                        {ragSearchResults.length > 0 && (
                          <div data-testid="obsidian-rag-results" className="space-y-1.5 max-h-56 overflow-y-auto pr-0.5">
                            {ragSearchResults.map((hit, idx) => (
                              <button
                                key={`${hit.rel_path}:${hit.section_heading}:${idx}`}
                                type="button"
                                onClick={() => {
                                  setActiveViewTab('vault');
                                  void handleSelectNote(hit.rel_path);
                                }}
                                className="w-full rounded-md border border-slate-800/90 bg-[#0d1624] p-2 text-left hover:border-sky-500/40 cursor-pointer space-y-1"
                              >
                                <div className="flex items-center justify-between gap-2 text-[11px]">
                                  <span className="truncate font-semibold text-sky-200">{hit.note_title}</span>
                                  <span className="shrink-0 font-mono text-[10px] text-slate-400">
                                    {Math.round(Math.min(1, Math.max(0, hit.score)) * 100)}% · {hit.match_kind}
                                  </span>
                                </div>
                                <div className="truncate font-mono text-[10px] text-slate-400">
                                  {hit.rel_path}{hit.section_heading ? ` · ${hit.section_heading}` : ''}
                                </div>
                                <p className="text-[11px] leading-snug text-slate-300 line-clamp-2">{hit.excerpt}</p>
                              </button>
                            ))}
                          </div>
                        )}
                      </form>
                    )}
                  </div>

                  <div className="grid grid-cols-2 gap-2">
                    <div className="rounded-lg border border-slate-800 bg-[#0d131a] p-2.5">
                      <div className="text-[11px] uppercase text-slate-400">Qualidade Média</div>
                      <div className="mt-0.5 text-base font-bold text-sky-300">
                        {vaultDiagnostics ? `${vaultDiagnostics.quality_average.toFixed(1)}%` : '—'}
                      </div>
                    </div>
                    <div className="rounded-lg border border-slate-800 bg-[#0d131a] p-2.5">
                      <div className="text-[11px] uppercase text-slate-400">Órfãs Genuínas</div>
                      <div className="mt-0.5 text-base font-bold text-amber-300">
                        {vaultDiagnostics?.genuine_orphans ?? 0}
                      </div>
                    </div>
                    <div className="rounded-lg border border-slate-800 bg-[#0d131a] p-2.5">
                      <div className="text-[11px] uppercase text-slate-400">Links Quebrados</div>
                      <div className="mt-0.5 text-base font-bold text-rose-300">
                        {vaultDiagnostics?.broken_links ?? 0}
                      </div>
                    </div>
                    <div className="rounded-lg border border-slate-800 bg-[#0d131a] p-2.5">
                      <div className="text-[11px] uppercase text-slate-400">Por Melhorar</div>
                      <div className="mt-0.5 text-base font-bold text-slate-100">
                        {vaultDiagnostics?.notes_requiring_improvement ?? 0}
                      </div>
                    </div>
                  </div>

                  {dist && (
                    <div className="rounded-lg border border-slate-800 bg-[#0d131a] p-3 space-y-2">
                      <div className="flex items-center justify-between text-[11px] font-semibold text-slate-200">
                        <span>Distribuição Epistémica</span>
                        <span className="font-mono text-slate-400">{dist.total_audited} auditadas</span>
                      </div>
                      {[
                        { label: 'Excelente (≥ 80)', val: dist.ge_80, color: 'bg-emerald-400' },
                        { label: 'Boa (70–79)', val: dist.between_70_79, color: 'bg-sky-400' },
                        { label: 'Média (60–69)', val: dist.between_60_69, color: 'bg-amber-400' },
                        { label: 'Fraca (< 60)', val: dist.lt_60, color: 'bg-rose-400' },
                      ].map((row) => (
                        <div key={row.label} className="space-y-1">
                          <div className="flex justify-between text-[11px] text-slate-300">
                            <span>{row.label}</span>
                            <span className="font-mono text-slate-200">{row.val}</span>
                          </div>
                          <div className="h-1.5 rounded-full bg-slate-800">
                            <div
                              className={`h-full rounded-full ${row.color}`}
                              style={{
                                width: `${dist.total_audited ? Math.min(100, (row.val / dist.total_audited) * 100) : 0}%`,
                              }}
                            />
                          </div>
                        </div>
                      ))}
                    </div>
                  )}

                  {vaultDiagnostics?.genuine_orphans_list && vaultDiagnostics.genuine_orphans_list.length > 0 && (
                    <div className="rounded-lg border border-amber-500/25 bg-amber-950/15 p-3 space-y-2">
                      <div className="flex items-center gap-1.5 text-[11px] font-semibold text-amber-300">
                        <span>Notas Órfãs ({vaultDiagnostics.genuine_orphans_list.length})</span>
                      </div>
                      <div className="space-y-1 max-h-40 overflow-y-auto">
                        {vaultDiagnostics.genuine_orphans_list.slice(0, 12).map((orphan) => (
                          <button
                            key={orphan}
                            type="button"
                            onClick={() => void handleSelectNote(orphan)}
                            className="block w-full truncate rounded px-2 py-1 text-left text-[11px] text-slate-300 hover:bg-slate-800 hover:text-sky-300 cursor-pointer"
                          >
                            {orphan}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </>
              ) : (
                <>
                  {noteQualityAudit ? (
                    <div className="space-y-3">
                      <div className="rounded-lg border border-slate-800 bg-[#0d131a] p-3">
                        <div className="flex items-center justify-between">
                          <span className="text-xs font-semibold text-white truncate">{noteQualityAudit.stem}</span>
                          <span className="rounded bg-sky-500/15 px-2 py-0.5 text-xs font-bold text-sky-300">
                            {noteQualityAudit.overall_score.toFixed(0)}%
                          </span>
                        </div>
                        <div className="mt-1 flex items-center gap-2 text-[11px] text-slate-400">
                          <span>{noteQualityAudit.epistemic_classification}</span>
                          <span>•</span>
                          <span>{noteQualityAudit.word_count} palavras</span>
                          <span>•</span>
                          <span>{noteQualityAudit.outgoing_links_count} links</span>
                        </div>
                      </div>

                      <div className="rounded-lg border border-slate-800 bg-[#0d131a] p-3 space-y-2">
                        <div className="text-[11px] font-semibold text-slate-200">Dimensões Avaliadas</div>
                        {Object.entries(noteQualityAudit.dimension_scores || {}).map(([dim, score]) => (
                          <div key={dim} className="space-y-1">
                            <div className="flex justify-between text-[11px] text-slate-300">
                              <span className="capitalize">{dim.replace(/_/g, ' ')}</span>
                              <span className="font-mono text-slate-200">{Number(score).toFixed(0)}</span>
                            </div>
                            <div className="h-1.5 rounded-full bg-slate-800">
                              <div
                                className="h-full rounded-full bg-sky-400"
                                style={{ width: `${Math.min(100, Math.max(0, Number(score)))}%` }}
                              />
                            </div>
                          </div>
                        ))}
                      </div>

                      {noteQualityAudit.findings?.length > 0 && (
                        <div className="space-y-2">
                          <div className="text-[11px] font-semibold text-slate-300">Oportunidades de Melhoria</div>
                          {noteQualityAudit.findings.map((f, idx) => (
                            <div key={idx} className="rounded-lg border border-slate-800 bg-[#0d131a] p-2.5 text-[11px] space-y-1">
                              <div className="font-semibold text-amber-300 capitalize">{f.dimension.replace(/_/g, ' ')}</div>
                              <p className="text-slate-300">{f.what_is_missing}</p>
                              <p className="text-sky-300/90">{f.recommended_improvement}</p>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  ) : (
                    <div className="rounded-lg border border-slate-800 bg-[#0d131a] p-5 text-center text-xs text-slate-400">
                      Seleciona uma nota e clica em <strong className="text-sky-300">Auditar 10D</strong> para avaliar a qualidade localmente (só leitura).
                    </div>
                  )}
                </>
              )}
            </div>
          </aside>
        </>
      )}
    </div>
  );
};
