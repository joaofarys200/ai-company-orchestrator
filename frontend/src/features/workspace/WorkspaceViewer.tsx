import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { motion } from 'framer-motion';
import {
  Activity,
  AlertCircle,
  BookOpen,
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  Code2,
  Cpu,
  FileCode,
  FolderOpen,
  Database,
  GitPullRequest,
  History,
  KanbanSquare,
  Layers,
  Loader2,
  MessageSquare,
  Monitor,
  PanelBottomClose,
  PanelBottomOpen,
  Play,
  Plug,
  Plus,
  Radio,
  RefreshCw,
  Rocket,
  Search,
  Shield,
  ShieldAlert,
  Sparkles,
  Square,
  Terminal,
  Trash2,
  Undo2,
  WandSparkles,
  PanelRightClose,
  PanelRightOpen,
  Workflow,
  type LucideIcon,
} from 'lucide-react';
import { useAppSession } from '../../context/AppSessionContext';
import { OllamaOnboardingPanel, useOllamaOnboarding } from '../ollama';
import { Modal } from '../../components/Modal';
import { ResizableHandle, usePersistedPaneSize } from '../../components/ui';
import { UnifiedDashboardView } from '../dashboard/UnifiedDashboardView';
import { UnifiedAssistantPanel } from '../assistant/UnifiedAssistantPanel';
import { SidebarOrbIndicator } from './SidebarOrbIndicator';
import {
  RAIL_DOMAINS,
  buildCanonicalAgentDirective,
  buildDomainContextSummary,
  getDomainLabel,
  humanizeCodingErrorMessage,
  resolveDomainFromTab,
  type CanonicalAgentId,
  type UnifiedDomain,
  type UnifiedTabType,
} from './unifiedNavigation.ts';
import { ProjectsLandingView } from './ProjectsLandingView';
import { recordRecentProject } from './projectStorage';
import { useWorkspaceNavStore, workspaceNavStore } from './workspaceNavStore';

interface WorkspaceViewerProps {
  onClose?: () => void;
}

type TabType = UnifiedTabType;

const PANEL = 'bg-[#0b111a]/95 border border-slate-800/90 rounded-lg shadow-[0_12px_36px_rgba(0,0,0,0.35)]';
const SUBTLE_PANEL = 'bg-[#0f1722] border border-slate-800/80 rounded-lg';
const BUTTON_BASE = 'inline-flex items-center justify-center gap-2 rounded-md border px-3 py-2 text-xs font-semibold transition-all disabled:cursor-not-allowed disabled:opacity-45 cursor-pointer';
const ICON_BUTTON = 'inline-flex h-8 w-8 items-center justify-center rounded-md border border-slate-800 bg-[#0f1722] text-slate-400 transition-all hover:border-slate-700 hover:bg-slate-800/70 hover:text-slate-100 cursor-pointer';

const KANBAN_COLUMNS = [
  { id: 'backlog', label: 'Backlog', tone: 'border-slate-600/40', dot: 'bg-slate-400' },
  { id: 'progress', label: 'Em execucao', tone: 'border-sky-400/35', dot: 'bg-sky-400' },
  { id: 'review', label: 'Revisao QA', tone: 'border-amber-400/35', dot: 'bg-amber-400' },
  { id: 'done', label: 'Concluido', tone: 'border-emerald-400/35', dot: 'bg-emerald-400' },
] as const;

const TECHNICAL_PROJECT_PATTERN = /(benchmark|fixture|flight-recorder|health-attempt|mission-validation|validation-|stress|scratch|diagnostic)/i;
const CodeEditor = React.lazy(() => import('./CodeEditor').then((module) => ({ default: module.CodeEditor })));
const StudyContainer = React.lazy(() => import('../study/StudyContainer').then((module) => ({ default: module.StudyContainer })));
const ObsidianVaultView = React.lazy(() => import('./ObsidianVaultView').then((module) => ({ default: module.ObsidianVaultView })));
const ProjectArchitectureView = React.lazy(() => import('./ProjectArchitectureView').then((module) => ({ default: module.ProjectArchitectureView })));
const MissionPlanner = React.lazy(() => import('../planner/MissionPlanner').then((module) => ({ default: module.MissionPlanner })));
const MissionControlCenter = React.lazy(() => import('../missions/MissionControlCenter').then((module) => ({ default: module.MissionControlCenter })));
const MissionListView = React.lazy(() => import('../missions/components/MissionListView').then((module) => ({ default: module.MissionListView })));
const SentinelDashboard = React.lazy(() => import('../sentinel/SentinelDashboard').then((module) => ({ default: module.SentinelDashboard })));
const WorkflowStudioView = React.lazy(() => import('../workflows/WorkflowStudioView').then((module) => ({ default: module.WorkflowStudioView })));
const ComputerAgentView = React.lazy(() => import('../computer/ComputerAgentView').then((module) => ({ default: module.ComputerAgentView })));
const AgentSwarmView = React.lazy(() => import('../swarm/AgentSwarmView').then((module) => ({ default: module.AgentSwarmView })));
const ProactiveAgentsView = React.lazy(() => import('../proactive/ProactiveAgentsView').then((module) => ({ default: module.ProactiveAgentsView })));
const ConnectorsMcpView = React.lazy(() => import('../mcp/ConnectorsMcpView').then((module) => ({ default: module.ConnectorsMcpView })));

function codingStatusMeta(status: string) {
  const normalized = status.toUpperCase();
  if (normalized === 'PROPOSED') return { label: 'Pronta para rever', tone: 'bg-cyan-300/10 text-cyan-100' };
  if (normalized === 'SUCCEEDED' || normalized === 'PRODUCT_ACCEPTED') return { label: 'Produto Aceite', tone: 'bg-emerald-300/10 text-emerald-200' };
  if (normalized === 'TECHNICALLY_VALIDATED') return { label: 'Validação Técnica', tone: 'bg-blue-300/10 text-blue-200' };
  if (normalized === 'VISUALLY_VALIDATED') return { label: 'Validação Visual', tone: 'bg-indigo-300/10 text-indigo-200' };
  if (normalized === 'BLOCKED_INTEGRITY_REGRESSION') return { label: 'Regressão Detetada', tone: 'bg-rose-400/20 text-rose-200 border border-rose-500/30' };
  if (normalized === 'ACCEPTANCE_FAILED') return { label: 'Falha de Aceitação', tone: 'bg-rose-300/10 text-rose-200' };
  if (normalized === 'AWAITING_HUMAN_APPROVAL' || normalized === 'HUMAN_REVIEW') return { label: 'Revisão Humana Necessária', tone: 'bg-amber-300/10 text-amber-200 border border-amber-500/30' };
  if (normalized === 'INSUFFICIENT_EVIDENCE') return { label: 'Evidência Insuficiente', tone: 'bg-amber-300/10 text-amber-200' };
  if (normalized === 'ROLLED_BACK') return { label: 'Revertida', tone: 'bg-gray-300/10 text-gray-300' };
  if (normalized === 'ERROR_ROLLED_BACK') return { label: 'Erro revertido', tone: 'bg-amber-300/10 text-amber-200' };
  if (normalized === 'VALIDATION_FAILED') return { label: 'Validação falhou', tone: 'bg-rose-300/10 text-rose-200' };
  if (normalized === 'ROLLBACK_FAILED') return { label: 'Falha ao reverter', tone: 'bg-rose-300/10 text-rose-200' };
  if (normalized === 'ERROR') return { label: 'Erro', tone: 'bg-rose-300/10 text-rose-200' };
  return { label: status.replaceAll('_', ' ').toLowerCase(), tone: 'bg-white/[0.06] text-gray-300' };
}

function EmptyState({ icon: Icon, title }: { icon: LucideIcon; title: string }) {
  return (
    <div className="flex h-full min-h-48 flex-col items-center justify-center gap-3 text-center text-gray-500">
      <div className="flex h-11 w-11 items-center justify-center rounded-md border border-white/8 bg-white/[0.04]">
        <Icon className="h-5 w-5 text-gray-400" />
      </div>
      <p className="max-w-sm text-sm">{title}</p>
    </div>
  );
}

function ViewFrame({
  children,
  className = '',
}: {
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <motion.div
      initial={{ opacity: 0, x: 8 }}
      animate={{ opacity: 1, x: 0 }}
      exit={{ opacity: 0, x: -6 }}
      transition={{ duration: 0.16, ease: 'easeOut' }}
      className={`workspace-view h-full overflow-hidden ${className}`}
    >
      <React.Suspense fallback={<EmptyState icon={Loader2} title="A carregar vista..." />}>
        {children}
      </React.Suspense>
    </motion.div>
  );
}

export { resolvePreviewIframeSandbox } from '../uiGuards.ts';
import { resolvePreviewIframeSandbox } from '../uiGuards.ts';

export const WorkspaceViewer: React.FC<WorkspaceViewerProps> = ({ onClose }) => {
  const {
    kanban,
    debateMessages,
    projectFiles,
    projectFileSaveState,
    isSavingProjectFile,
    saveProjectFile,
    projectOutput,
    isProjectRunning,
    previewUrl,
    runProject,
    stopProject,
    notes,
    obsidianVaultStatus,
    isObsidianVaultLoading,
    obsidianVaultError,
    clearObsidianVaultError,
    refreshObsidianVaultStatus,
    associateObsidianVault,
    removeObsidianVault,
    obsidianRagStatus,
    obsidianRagSearchResults,
    isObsidianRagIndexing,
    isObsidianRagSearching,
    obsidianRagError,
    clearObsidianRagError,
    pendingVaultNoteRelPath,
    consumePendingVaultNote,
    getObsidianRagStatus,
    reindexObsidianVault,
    cancelObsidianVaultReindex,
    searchObsidianRag,
    rules,
    architecture,
    decisions,
    currentNote,
    getNotes,
    readNote,
    saveNote,
    deleteRule,
    deleteArchitecture,
    deleteDecision,
    astState,
    getAstState,
    projects,
    projectContext,
    sandboxStatus,
    projectReferences,
    semanticResults,
    isIndexingProject,
    listProjects,
    openProject,
    createProject,
    deleteProject,
    createProjectFile,
    renameProjectFile,
    deleteProjectFile,
    reindexProject,
    findReferences,
    semanticSearch,
    codingSession,
    isCodingSessionBusy,
    safetyRefusal,
    clearSafetyRefusal,
    codingSessionError,
    clearCodingSessionError,
    createCodingSession,
    applyCodingSession,
    rollbackCodingSession,
    architectureSnapshot,
    openMission,
    isRecordingLecture,
    startLectureRecording,
    stopLectureRecording,
    studyDocuments,
    activeStudyQuiz,
    studyQuizResult,
    generateStudyQuiz,
    submitStudyQuiz,
    searchStudyRag,
    listStudyDocuments,
    uploadStudyDocument,
    ingestStudyVideoUrl,
    deleteStudyDocument,
    contextualAssist,
    askStudyPaper,
    getStudyDocumentFile,
    generateStudyCornell,
    generateStudySummary,
    synthesizeStudyDocuments,
    saveToStudyVault,
    studyCollections,
    listStudyCollections,
    createStudyCollection,
    linkStudyFolder,
    unlinkStudyFolder,
    syncStudyFolder,
    askStudyCourse,
    retryStudyDocument,
    cancelStudyGeneration,
    getStudyEditorialPlan,
    generateStudyEditorialPlan,
    getGeneratedStudyDocumentStatus,
    generateStudyDocument,
    getGeneratedStudyDocumentFile,
    studyModesApi,
    studyPipelineStage,
    lastStudyDocumentError,
    studyNavigationTarget,
    studyReadingNotes,
    studyHighlights,
    getStudyDocumentDetails,
    addStudyReadingNote,
    addStudyHighlight,
    navigateToStudyTarget,
    updateActiveStudyContext,
    sendDirective,
    chatPanelOpen,
    setChatPanelOpen,
    activeBoard,
    openSpatialBoard,
    closeSpatialBoard,
    setActiveDomain: syncGlobalDomain,
    missions,
    isConnected,
    systemStatus,
    voiceStatus,
    voiceMode,
    voiceLanguage,
    voiceError,
    voiceTtsEnabled,
    toggleVoice,
    setVoiceLanguage,
    setVoiceTtsEnabled,
    cancelVoiceOperation,
    stopVoiceSpeaking,
    clearVoiceError,
    vaultDiagnostics,
    vaultImprovementQueue,
    noteQualityAudit,
    noteEnrichmentProposal,
    isAuditingNote,
    isEnrichingNote,
    getVaultDiagnostics,
    auditNoteQuality,
    enrichNote,
    rollbackNote,
    pauseQueueWorker,
    resumeQueueWorker,
    startImprovementBatch,
    getQueueStatus,
    sentinelStatus,
  } = useAppSession();

  const { activeTab } = useWorkspaceNavStore();
  const setActiveTab = useCallback((tab: TabType) => {
    workspaceNavStore.setActiveTab(tab);
  }, []);
  const lastSyncedBoardDomainRef = useRef<string | undefined>(undefined);
  const [selectedAgentId, setSelectedAgentId] = useState<CanonicalAgentId | null>(null);
  const [assistantExpanded, setAssistantExpanded] = useState<boolean>(false);
  const [ollamaModalOpen, setOllamaModalOpen] = useState<boolean>(false);
  const ollamaOnboarding = useOllamaOnboarding();
  const [assistantWidth, setAssistantWidth] = usePersistedPaneSize('jarvis.assistant.width', 380, 300, 640);
  const [ideDockOpen, setIdeDockOpen] = useState<boolean>(false);
  const [ideDockTab, setIdeDockTab] = useState<'console' | 'preview' | 'problems'>('console');
  const [ideDockHeight, setIdeDockHeight] = usePersistedPaneSize('jarvis.ide.dock.height', 230, 140, 440);
  const [showProjectsLanding, setShowProjectsLanding] = useState<boolean>(false);
  const [createFileSignal, setCreateFileSignal] = useState<number>(0);
  const [rightCodingPanelOpen, setRightCodingPanelOpen] = useState<boolean>(true);
  const [selectedFile, setSelectedFile] = useState('');
  const [selectedLine, setSelectedLine] = useState<number | undefined>(undefined);
  const [previewKey, setPreviewKey] = useState(0);
  const [viewingMissionControlId, setViewingMissionControlId] = useState<string | null>(null);
  const [selectedNoteName, setSelectedNoteName] = useState('');
  const [codeSearch, setCodeSearch] = useState('');
  const [codingObjective, setCodingObjective] = useState('');
  const [codingObjectiveHistory, setCodingObjectiveHistory] = useState<string[]>(() => {
    try {
      const raw = localStorage.getItem('jarvis_coding_objectives_history');
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed) && parsed.length > 0) return parsed;
      }
    } catch {}
    return [
      'e porque nao fazer uma varedura ativa da rede?',
      'Adicionar autenticação JWT com rotas protegidas',
      'Implementar pesquisa em tempo real com filtros',
      'Criar dashboard com métricas do sistema',
    ];
  });
  const [showObjectiveHistory, setShowObjectiveHistory] = useState(false);
  const [projectPickerOpen, setProjectPickerOpen] = useState(false);
  const [projectSearch, setProjectSearch] = useState('');
  const [showTechnicalProjects, setShowTechnicalProjects] = useState(false);
  const [fileSelectionProjectId, setFileSelectionProjectId] = useState('');

  // Project Creation Modal State
  const [createProjectModalOpen, setCreateProjectModalOpen] = useState(false);
  const [newProjectId, setNewProjectId] = useState('');
  const [newProjectName, setNewProjectName] = useState('');
  const [newProjectTemplate, setNewProjectTemplate] = useState('web-app');
  const [projectToDelete, setProjectToDelete] = useState<{ id: string; name: string } | null>(null);

  // Confirmation Modal State
  const [confirmRollbackOpen, setConfirmRollbackOpen] = useState(false);

  // Automatically synchronize study catalogue when entering study workspace
  useEffect(() => {
    if (activeTab === 'study' || activeTab === 'lectures') {
      listStudyDocuments();
    }
    (window as any).__jarvisRefreshStudy = listStudyDocuments;
    (window as any).__jarvisUploadStudy = uploadStudyDocument;
    return () => {
      delete (window as any).__jarvisRefreshStudy;
      delete (window as any).__jarvisUploadStudy;
    };
  }, [activeTab, listStudyDocuments, uploadStudyDocument]);

  useEffect(() => {
    if (!studyNavigationTarget) return;
    setActiveTab('study');
  }, [studyNavigationTarget]);

  const activeDomain: UnifiedDomain = useMemo(() => resolveDomainFromTab(activeTab), [activeTab]);

  useEffect(() => {
    syncGlobalDomain(activeDomain);
  }, [activeDomain, syncGlobalDomain]);

  useEffect(() => {
    const nextDomain = activeBoard?.domain as UnifiedDomain | undefined;
    if (!nextDomain || nextDomain === lastSyncedBoardDomainRef.current) return;
    lastSyncedBoardDomainRef.current = nextDomain;
    workspaceNavStore.syncFromBoardDomain(nextDomain);
    if (nextDomain === 'obsidian') {
      void refreshObsidianVaultStatus();
      if (obsidianVaultStatus.state === 'connected') {
        getVaultDiagnostics();
      }
    } else if (nextDomain === 'project') {
      getAstState();
    }
  }, [activeBoard?.domain, getAstState, getVaultDiagnostics, obsidianVaultStatus.state, refreshObsidianVaultStatus]);

  const handleSwitchUnifiedDomain = useCallback(
    (domain: UnifiedDomain) => {
      setProjectPickerOpen(false);
      lastSyncedBoardDomainRef.current = domain;
      openSpatialBoard(domain);
      workspaceNavStore.switchDomain(domain);
      if (domain === 'obsidian') {
        void refreshObsidianVaultStatus();
        if (obsidianVaultStatus.state === 'connected') {
          getVaultDiagnostics();
        }
      } else if (domain === 'project') {
        getAstState();
      }
    },
    [getAstState, getVaultDiagnostics, obsidianVaultStatus.state, openSpatialBoard, refreshObsidianVaultStatus]
  );

  const activeStudyDoc = useMemo(
    () =>
      studyDocuments.find((d) => d.document_id === activeBoard?.documentId) ||
      studyDocuments[0] ||
      null,
    [activeBoard?.documentId, studyDocuments]
  );

  const assistantContextSummary = useMemo(
    () =>
      buildDomainContextSummary({
        domain: activeDomain,
        studyDocTitle: activeStudyDoc?.title,
        activeProjectName: projectContext?.project_name,
        activeFile: selectedFile,
        activeNote: selectedNoteName,
        sentinelPosture: sentinelStatus?.posture,
      }),
    [
      activeDomain,
      activeStudyDoc?.title,
      projectContext?.project_name,
      selectedFile,
      selectedNoteName,
      sentinelStatus?.posture,
    ]
  );

  const handleSendContextualPrompt = useCallback(
    (rawPrompt?: string, preferredAgent?: CanonicalAgentId) => {
      const prompt = (rawPrompt ?? '').trim();
      if (!prompt) return;
      const agentTarget = preferredAgent ?? selectedAgentId;
      if (preferredAgent) {
        setSelectedAgentId(preferredAgent);
      }
      sendDirective(buildCanonicalAgentDirective(agentTarget, prompt, assistantContextSummary));
      setChatPanelOpen(true);
    },
    [assistantContextSummary, selectedAgentId, sendDirective, setChatPanelOpen]
  );

  const filenames = useMemo(() => Object.keys(projectFiles), [projectFiles]);
  const filenamesKey = filenames.join('|');
  const workItems = useMemo(
    () => KANBAN_COLUMNS.flatMap((column) => (kanban[column.id] ?? []).map((card) => ({ ...card, column }))),
    [kanban],
  );

  const totalAstSymbols = useMemo<number>(() => {
    if (typeof architectureSnapshot?.symbols?.total_count === 'number') {
      return architectureSnapshot.symbols.total_count;
    }
    const candidate = projectContext?.ast_index?.symbol_count;
    if (typeof candidate === 'number') {
      return candidate;
    }
    if (astState) {
      return Object.values(astState).reduce((acc, file) => {
        return acc + (file.classes?.length || 0) + (file.functions?.length || 0);
      }, 0);
    }
    return 0;
  }, [architectureSnapshot, projectContext, astState]);
  const normalizeSearch = (text: string) => (
    text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim()
  );
  const projectFilter = normalizeSearch(projectSearch);
  const filteredProjects = projects.filter((project) => (
    normalizeSearch(`${project.project_name} ${project.project_id}`).includes(projectFilter)
  ));
  const regularProjects = filteredProjects.filter((project) => !TECHNICAL_PROJECT_PATTERN.test(`${project.project_name} ${project.project_id}`));
  const technicalProjects = filteredProjects.filter((project) => TECHNICAL_PROJECT_PATTERN.test(`${project.project_name} ${project.project_id}`));
  const codingStatus = codingSession ? codingStatusMeta(codingSession.status) : null;

  useEffect(() => {
    void refreshObsidianVaultStatus();
  }, [refreshObsidianVaultStatus]);

  useEffect(() => {
    listProjects();
  }, [listProjects]);

  useEffect(() => {
    listStudyDocuments();
  }, [listStudyDocuments]);

  useEffect(() => {
    if (activeTab === 'study' || activeTab === 'lectures') {
      listStudyDocuments();
    }
  }, [activeTab, listStudyDocuments]);

  useEffect(() => {
    const timeoutId = window.setTimeout(() => setPreviewKey((key) => key + 1), 0);
    return () => window.clearTimeout(timeoutId);
  }, [projectFiles]);

  useEffect(() => {
    const firstFile = filenames[0] ?? '';
    const currentProjectId = projectContext?.project_id ?? '';
    if (!firstFile) {
      if (selectedFile) {
        const timeoutId = window.setTimeout(() => setSelectedFile(''), 0);
        return () => window.clearTimeout(timeoutId);
      }
      return;
    }

    if (currentProjectId && currentProjectId !== fileSelectionProjectId) {
      const timeoutId = window.setTimeout(() => {
        setSelectedFile(firstFile);
        setFileSelectionProjectId(currentProjectId);
      }, 0);
      return () => window.clearTimeout(timeoutId);
    }

    if (selectedFile && !projectFiles[selectedFile]) {
      const timeoutId = window.setTimeout(() => setSelectedFile(firstFile), 0);
      return () => window.clearTimeout(timeoutId);
    }
  }, [fileSelectionProjectId, filenames, filenamesKey, projectContext?.project_id, projectFiles, selectedFile]);

  const activateTab = useCallback((tab: TabType) => {
    setActiveTab(tab);
    if (tab === 'knowledge') getNotes();
    if (tab === 'files' || tab === 'architecture') {
      getAstState();
    }
  }, [getAstState, getNotes]);

  useEffect(() => {
    const win = window as unknown as Record<string, unknown>;
    win.__setActiveTab = activateTab;
    return () => {
      delete win.__setActiveTab;
    };
  }, [activateTab]);

  const handleProjectSelect = (projectId: string) => {
    recordRecentProject(projectId);
    openProject(projectId);
    setShowProjectsLanding(false);
    setProjectPickerOpen(false);
    setProjectSearch('');
  };

  const handleFileSelect = useCallback((filename: string, line?: number) => {
    setSelectedFile(filename);
    setSelectedLine(line);
    setActiveTab('files');
  }, []);

  const renderCodeInsights = () => (
    <aside className={`${PANEL} flex min-h-0 w-full flex-col overflow-hidden xl:w-80 xl:shrink-0`}>
      <div className="flex items-center gap-2 border-b border-white/8 px-3 py-3">
        <Search className="h-4 w-4 text-violet-300" />
        <h3 className="min-w-0 flex-1 truncate text-sm font-semibold text-gray-100">Símbolos e referências</h3>
        <button
          onClick={reindexProject}
          disabled={!projectContext || isIndexingProject}
          className={ICON_BUTTON}
          title="Reindexar projeto"
        >
          <RefreshCw className={`h-4 w-4 ${isIndexingProject ? 'animate-spin' : ''}`} />
        </button>
      </div>

      <div className="border-b border-white/8 p-3">
        <div className="relative">
          <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-gray-600" />
          <input
            value={codeSearch}
            onChange={(event) => setCodeSearch(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') findReferences(codeSearch);
            }}
            placeholder="Procurar símbolo"
            className="h-9 w-full rounded-md border border-white/8 bg-black/25 pl-9 pr-20 text-xs text-gray-200 outline-none focus:border-cyan-300/30"
          />
          <div className="absolute right-1 top-1 flex gap-1">
            <button
              onClick={() => findReferences(codeSearch)}
              className="flex h-7 w-7 items-center justify-center rounded text-gray-500 hover:bg-white/[0.06] hover:text-cyan-200"
              title="Localizar referências"
            >
              <FileCode className="h-3.5 w-3.5" />
            </button>
            <button
              onClick={() => semanticSearch(codeSearch)}
              className="flex h-7 w-7 items-center justify-center rounded text-gray-500 hover:bg-white/[0.06] hover:text-violet-200"
              title="Pesquisa semântica"
            >
              <Brain className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
        <div className="mt-2 flex items-center justify-between text-[11px] text-gray-600">
          <span>{String(projectContext?.ast_index.status ?? 'Sem índice')}</span>
          <span>{projectContext?.last_indexed_at ? new Date(projectContext.last_indexed_at).toLocaleDateString('pt-PT') : 'Nunca indexado'}</span>
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto p-3">
        {projectReferences && (
          <section className="mb-3 border-b border-white/8 pb-3 text-xs">
            <h4 className="mb-2 font-semibold text-gray-200">Referências de {projectReferences.symbol}</h4>
            {[...projectReferences.definitions, ...projectReferences.references].length === 0 ? (
              <p className="text-gray-600">Nenhuma ocorrência.</p>
            ) : (
              <div className="space-y-1">
                {[...projectReferences.definitions, ...projectReferences.references].map((reference, index) => (
                  <button
                    key={`${reference.file}-${reference.line}-${index}`}
                    onClick={() => handleFileSelect(reference.file)}
                    className="flex w-full items-center gap-2 rounded px-1 py-1 text-left text-gray-400 hover:bg-white/[0.04] hover:text-cyan-100"
                    title={reference.text}
                  >
                    <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${reference.confirmed ? 'bg-emerald-300' : 'bg-amber-300'}`} />
                    <span className="truncate">{reference.file}:{reference.line}</span>
                  </button>
                ))}
              </div>
            )}
          </section>
        )}

        {semanticResults && (
          <pre className="mb-3 max-h-32 overflow-auto whitespace-pre-wrap border-b border-white/8 pb-3 text-xs text-gray-400">{semanticResults}</pre>
        )}

        {!astState ? (
          <EmptyState icon={FileCode} title="Reindexe o projeto para ver símbolos." />
        ) : (
          <div className="space-y-3">
            {Object.entries(astState).map(([filename, symbols]) => (
              <section key={filename}>
                <button
                  onClick={() => handleFileSelect(filename)}
                  className="mb-1.5 block w-full truncate text-left text-xs font-semibold text-gray-300 hover:text-cyan-100"
                  title={filename}
                >
                  {filename}
                </button>
                <div className="space-y-1 border-l border-white/10 pl-2.5 text-xs">
                  {symbols.classes?.map((symbol, index) => (
                    <button
                      key={`class-${index}`}
                      onClick={() => {
                        setCodeSearch(symbol.name);
                        findReferences(symbol.name);
                      }}
                      className="block max-w-full truncate text-left text-sky-200/80 hover:text-sky-100"
                    >
                      class {symbol.name}
                    </button>
                  ))}
                  {symbols.functions?.map((symbol, index) => (
                    <button
                      key={`function-${index}`}
                      onClick={() => {
                        setCodeSearch(symbol.name);
                        findReferences(symbol.name);
                      }}
                      className="block max-w-full truncate text-left text-violet-200/80 hover:text-violet-100"
                    >
                      {symbol.name}()
                    </button>
                  ))}
                  {!symbols.classes?.length && !symbols.functions?.length && (
                    <p className="text-gray-700">Sem símbolos</p>
                  )}
                </div>
              </section>
            ))}
          </div>
        )}
      </div>
    </aside>
  );

  const domainTitle = getDomainLabel(activeDomain);

  const projectSegmentedTabs: Array<{ id: TabType; label: string }> = [
    { id: 'files', label: 'Editor' },
    { id: 'preview', label: 'Live Preview' },
    { id: 'architecture', label: 'Arquitetura AST' },
    { id: 'kanban', label: 'Kanban' },
  ];

  const missionModeTabs: Array<{ id: TabType; label: string; icon: LucideIcon }> = [
    { id: 'mission_control', label: 'Missões', icon: Activity },
    { id: 'planner', label: 'Plano & DAG', icon: Sparkles },
    { id: 'debates', label: 'Debates', icon: MessageSquare },
  ];

  const validationSummary = useMemo(() => {
    const results = codingSession?.validation_results ?? [];
    if (results.length === 0) return null;
    const passed = results.filter((r) => r.exit_code === 0).length;
    return { passed, total: results.length, allOk: passed === results.length };
  }, [codingSession?.validation_results]);

  const handleProposeCodingObjective = useCallback(() => {
    const obj = codingObjective.trim();
    if (!obj) return;
    setCodingObjectiveHistory((prev) => {
      const next = [obj, ...prev.filter((p) => p !== obj)].slice(0, 30);
      try {
        localStorage.setItem('jarvis_coding_objectives_history', JSON.stringify(next));
      } catch {}
      return next;
    });
    createCodingSession(obj);
  }, [codingObjective, createCodingSession]);

  const renderHeader = () => {
    // Spaces with their own dedicated single 52px Apple glass-bar omit the outer header completely
    if (
      activeDomain === 'study' ||
      activeDomain === 'swarm' ||
      activeDomain === 'proactive' ||
      activeDomain === 'mcp' ||
      activeDomain === 'workflow' ||
      activeDomain === 'computer' ||
      activeDomain === 'sentinel' ||
      activeDomain === 'obsidian'
    ) {
      return null;
    }

    if (activeDomain === 'project') {
      const inProjectEditor = Boolean(projectContext && !showProjectsLanding);
      return (
        <header className="workspace-header h-[52px] shrink-0 glass-bar border-b hairline px-5 flex items-center justify-between gap-4">
          {/* Left: Project Selector + New File/Project + Real Save Status */}
          <div className="relative flex min-w-0 items-center gap-2.5">
            <button
              type="button"
              onClick={() => {
                setProjectPickerOpen((current) => {
                  const next = !current;
                  if (next) listProjects();
                  return next;
                });
              }}
              aria-expanded={projectPickerOpen}
              className="inline-flex h-8 max-w-[260px] items-center gap-2 rounded-lg border border-white/[0.08] bg-white/[0.045] px-3 text-[12.5px] font-medium text-[#f5f5f7] hover:bg-white/[0.08] transition cursor-pointer"
            >
              <span
                className={`h-1.5 w-1.5 rounded-full shrink-0 ${
                  projectContext ? 'bg-[#30d158]' : 'bg-[#8e8e93]'
                }`}
              />
              <span className="truncate">
                {projectContext?.project_name || 'Selecionar projeto'}
              </span>
              {projectContext && (
                <span className="hidden xl:inline text-[11px] text-[#8e8e93] shrink-0">
                  · {filenames.length} ficheiros
                </span>
              )}
              <ChevronDown
                className={`h-3.5 w-3.5 shrink-0 text-[#8e8e93] transition-transform ${
                  projectPickerOpen ? 'rotate-180' : ''
                }`}
              />
            </button>

            {projectPickerOpen && (
              <>
                <button
                  type="button"
                  aria-label="Fechar seletor de projetos"
                  onClick={() => setProjectPickerOpen(false)}
                  className="fixed inset-0 z-20 cursor-default"
                />
                <div className="absolute left-0 top-10 z-30 w-[min(22rem,calc(100vw-2rem))] overflow-hidden rounded-xl border border-white/[0.11] bg-[#111318] shadow-2xl">
                  <div className="border-b hairline p-2.5 space-y-2">
                    <div className="flex gap-1.5">
                      <button
                        type="button"
                        onClick={() => {
                          setCreateProjectModalOpen(true);
                          setProjectPickerOpen(false);
                        }}
                        className="flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-[#e2a878] hover:bg-[#ebb78d] py-1.5 text-xs font-semibold text-[#0c0d10] transition cursor-pointer"
                      >
                        <Plus className="h-3.5 w-3.5" />
                        <span>Criar novo projeto</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setShowProjectsLanding(true);
                          setActiveTab('files');
                          setProjectPickerOpen(false);
                        }}
                        className="rounded-lg border border-white/[0.08] bg-white/[0.04] px-2.5 text-[11px] text-[#d1d1d6] hover:bg-white/[0.08] cursor-pointer"
                        title="Ver todos os projetos"
                      >
                        Todos
                      </button>
                      <button
                        type="button"
                        onClick={() => listProjects()}
                        className="flex h-8 w-8 items-center justify-center rounded-lg border border-white/[0.08] bg-white/[0.04] text-[#8e8e93] hover:text-white transition cursor-pointer"
                        title="Recarregar lista de projetos"
                      >
                        <RefreshCw className="h-3.5 w-3.5" />
                      </button>
                    </div>
                    <div className="relative">
                      <Search className="absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#636366]" />
                      <input
                        autoFocus
                        value={projectSearch}
                        onChange={(event) => setProjectSearch(event.target.value)}
                        placeholder="Pesquisar projetos..."
                        className="h-8 w-full rounded-lg border border-white/[0.08] bg-black/35 pl-8 pr-3 text-xs text-[#f5f5f7] outline-none focus:border-[#e2a878]/45"
                      />
                    </div>
                  </div>
                  <div className="max-h-80 overflow-y-auto p-1.5 space-y-0.5">
                    {regularProjects.map((project) => (
                      <div
                        key={project.project_id}
                        className={`group flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors ${
                          project.project_id === projectContext?.project_id
                            ? 'bg-[#e2a878]/14 text-[#fae1ca]'
                            : 'text-[#aeaeb2] hover:bg-white/[0.05] hover:text-[#f5f5f7]'
                        }`}
                      >
                        <button
                          type="button"
                          onClick={() => handleProjectSelect(project.project_id)}
                          className="flex min-w-0 flex-1 items-center gap-2 text-left cursor-pointer"
                        >
                          <FolderOpen className="h-3.5 w-3.5 shrink-0 text-[#8e8e93]" />
                          <span className="truncate">{project.project_name}</span>
                          {project.project_id === projectContext?.project_id && (
                            <Check className="ml-1 h-3.5 w-3.5 text-[#e2a878] shrink-0" />
                          )}
                        </button>
                        <button
                          type="button"
                          onClick={(event) => {
                            event.stopPropagation();
                            setProjectToDelete({ id: project.project_id, name: project.project_name });
                          }}
                          className="opacity-0 group-hover:opacity-100 p-1 text-[#8e8e93] hover:text-[#ffb3ae] hover:bg-[#ff453a]/15 rounded transition shrink-0 cursor-pointer"
                          title={`Eliminar projeto ${project.project_name}`}
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    ))}

                    {regularProjects.length === 0 && !showTechnicalProjects && (
                      <p className="px-3 py-4 text-center text-xs text-[#636366]">Nenhum projeto encontrado.</p>
                    )}

                    {technicalProjects.length > 0 && (
                      <>
                        <button
                          type="button"
                          onClick={() => setShowTechnicalProjects((current) => !current)}
                          className="mt-1 flex w-full items-center gap-2 border-t hairline px-3 py-2 text-left text-[11px] font-medium text-[#636366] hover:text-[#aeaeb2] cursor-pointer"
                        >
                          <ChevronRight className={`h-3.5 w-3.5 transition-transform ${showTechnicalProjects ? 'rotate-90' : ''}`} />
                          <span>{showTechnicalProjects ? 'Ocultar' : 'Mostrar'} {technicalProjects.length} projetos técnicos</span>
                        </button>
                        {showTechnicalProjects && technicalProjects.map((project) => (
                          <div
                            key={project.project_id}
                            className={`group flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors ${
                              project.project_id === projectContext?.project_id
                                ? 'bg-[#e2a878]/14 text-[#fae1ca]'
                                : 'text-[#8e8e93] hover:bg-white/[0.05] hover:text-[#e5e5ea]'
                            }`}
                          >
                            <button
                              type="button"
                              onClick={() => handleProjectSelect(project.project_id)}
                              className="flex min-w-0 flex-1 items-center gap-2 text-left cursor-pointer"
                            >
                              <FolderOpen className="h-3.5 w-3.5 shrink-0" />
                              <span className="truncate">{project.project_name}</span>
                              {project.project_id === projectContext?.project_id && (
                                <Check className="ml-1 h-3.5 w-3.5 text-[#e2a878] shrink-0" />
                              )}
                            </button>
                            <button
                              type="button"
                              onClick={(event) => {
                                event.stopPropagation();
                                setProjectToDelete({ id: project.project_id, name: project.project_name });
                              }}
                              className="opacity-0 group-hover:opacity-100 p-1 text-[#8e8e93] hover:text-[#ffb3ae] hover:bg-[#ff453a]/15 rounded transition shrink-0 cursor-pointer"
                              title={`Eliminar projeto técnico ${project.project_name}`}
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          </div>
                        ))}
                      </>
                    )}
                  </div>
                </div>
              </>
            )}

            {inProjectEditor ? (
              <button
                type="button"
                onClick={() => {
                  activateTab('files');
                  setCreateFileSignal((n) => n + 1);
                }}
                className="inline-flex h-8 items-center gap-1 rounded-lg border border-white/[0.08] bg-white/[0.04] px-2.5 text-[11.5px] font-medium text-[#d1d1d6] hover:bg-white/[0.08] hover:text-white transition cursor-pointer whitespace-nowrap"
              >
                <Plus className="h-3.5 w-3.5" />
                <span>Ficheiro</span>
              </button>
            ) : (
              <button
                type="button"
                onClick={() => setCreateProjectModalOpen(true)}
                className="inline-flex h-8 items-center gap-1 rounded-lg bg-[#e2a878] hover:bg-[#ebb78d] px-3 text-[11.5px] font-semibold text-[#0c0d10] transition cursor-pointer whitespace-nowrap"
              >
                <Plus className="h-3.5 w-3.5" />
                <span>Novo Projeto</span>
              </button>
            )}

            {inProjectEditor && (
              <span className="hidden 2xl:inline-flex items-center gap-1.5 text-[11px] text-[#8e8e93] whitespace-nowrap">
                {isSavingProjectFile ? (
                  <>
                    <Loader2 className="h-3 w-3 animate-spin text-[#e2a878]" />
                    <span>A guardar...</span>
                  </>
                ) : projectFileSaveState?.error ? (
                  <span className="text-[#ffb3ae]">Erro ao guardar</span>
                ) : (
                  <>
                    <span className="h-1.5 w-1.5 rounded-full bg-[#30d158]" />
                    <span>Guardado</span>
                  </>
                )}
              </span>
            )}
          </div>

          {/* Center: Apple Segmented Tabs (Editor | Live Preview | Arquitetura AST | Kanban) */}
          {inProjectEditor ? (
            <nav className="segmented" aria-label="Modos do workspace de Código">
              {projectSegmentedTabs.map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => activateTab(tab.id)}
                  className={`seg-item ${activeTab === tab.id ? 'active' : ''}`}
                >
                  {tab.label}
                </button>
              ))}
            </nav>
          ) : (
            <span className="text-[12.5px] font-medium text-[#8e8e93]">Projetos & Código</span>
          )}

          {/* Right: Real Validation/AST Pill + Run/Stop + Assisted Change Toggle + Assistant */}
          <div className="flex items-center gap-2 shrink-0">
            {inProjectEditor && validationSummary && (
              <span
                className={`hidden xl:inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${
                  validationSummary.allOk
                    ? 'border-[#30d158]/30 bg-[#30d158]/12 text-[#6ee7b7]'
                    : 'border-[#ff453a]/30 bg-[#ff453a]/12 text-[#ffb3ae]'
                }`}
              >
                <span>
                  {validationSummary.passed}/{validationSummary.total} validações
                </span>
              </span>
            )}
            {inProjectEditor && !validationSummary && totalAstSymbols > 0 && (
              <button
                type="button"
                onClick={() => activateTab('architecture')}
                className="hidden xl:inline-flex items-center gap-1 rounded-full border border-white/[0.08] bg-white/[0.04] px-2.5 py-0.5 text-[11px] font-mono text-[#aeaeb2] hover:text-white cursor-pointer"
                title="Símbolos indexados no grafo AST"
              >
                <span>AST · {totalAstSymbols}</span>
              </button>
            )}

            {inProjectEditor && sandboxStatus && !sandboxStatus.is_docker && (
              <span
                className="hidden 2xl:inline-flex items-center gap-1 rounded-full border border-[#ff9f0a]/30 bg-[#ff9f0a]/10 px-2 py-0.5 text-[10.5px] font-medium text-[#ffd599]"
                title="Preview em servidor local de fallback"
              >
                <Shield className="h-3 w-3 text-[#ff9f0a]" />
                <span>Local</span>
              </span>
            )}

            {inProjectEditor && projectContext?.project_id && (
              isProjectRunning ? (
                <button
                  type="button"
                  onClick={() => stopProject()}
                  className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#ff453a]/35 bg-[#ff453a]/15 px-3 text-[12px] font-semibold text-[#ffb3ae] hover:bg-[#ff453a]/25 transition cursor-pointer whitespace-nowrap"
                >
                  <Square className="h-3 w-3 fill-current" />
                  <span>Parar</span>
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => {
                    runProject(projectContext.project_id);
                    setActiveTab('files');
                    setIdeDockTab('preview');
                    setIdeDockOpen(true);
                  }}
                  className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-[#e2a878] hover:bg-[#ebb78d] px-3.5 text-[12px] font-semibold text-[#0c0d10] transition cursor-pointer whitespace-nowrap"
                >
                  <Play className="h-3 w-3 fill-current" />
                  <span>Executar</span>
                </button>
              )
            )}

            {inProjectEditor && (
              <button
                type="button"
                onClick={() => {
                  if (activeTab === 'files') {
                    setRightCodingPanelOpen((v) => !v);
                  } else {
                    activateTab('coding');
                  }
                }}
                className={`hidden md:inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-[11.5px] font-medium transition cursor-pointer whitespace-nowrap ${
                  (activeTab === 'files' && rightCodingPanelOpen) || activeTab === 'coding'
                    ? 'border-[#e2a878]/35 bg-[#e2a878]/14 text-[#fae1ca]'
                    : 'border-white/[0.08] bg-white/[0.04] text-[#d1d1d6] hover:bg-white/[0.08]'
                }`}
                title="Alternar painel Alteração Assistida"
              >
                <GitPullRequest className="h-3.5 w-3.5" />
                <span>Alteração IA</span>
              </button>
            )}

            <button
              type="button"
              data-testid="toggle-context-assistant"
              onClick={() => setChatPanelOpen(!chatPanelOpen)}
              className={`inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-[11.5px] font-medium transition cursor-pointer whitespace-nowrap ${
                chatPanelOpen
                  ? 'border-[#e2a878]/40 bg-[#e2a878]/15 text-[#fae1ca]'
                  : 'border-white/[0.08] bg-white/[0.04] text-[#d1d1d6] hover:bg-white/[0.08] hover:text-white'
              }`}
              title="Alternar Assistente & Consola JARVIS (Ctrl+J)"
            >
              {chatPanelOpen ? <PanelRightClose className="h-3.5 w-3.5 text-[#e2a878]" /> : <PanelRightOpen className="h-3.5 w-3.5 text-[#e2a878]" />}
              <span className="hidden lg:inline">Assistente</span>
            </button>
          </div>
        </header>
      );
    }

    // Fallback single glass header for legacy missions / dashboard views
    return (
      <header className="workspace-header h-[52px] shrink-0 glass-bar border-b hairline px-5 flex items-center justify-between gap-4">
        <div className="flex items-center gap-2 text-[13.5px] font-semibold text-[#f5f5f7]">
          <span>{domainTitle}</span>
        </div>

        {activeDomain === 'missions' && (
          <nav className="segmented" aria-label="Secções de Missões">
            {missionModeTabs.map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => activateTab(tab.id)}
                className={`seg-item ${activeTab === tab.id ? 'active' : ''}`}
              >
                {tab.label}
              </button>
            ))}
          </nav>
        )}

        <button
          type="button"
          data-testid="toggle-context-assistant"
          onClick={() => setChatPanelOpen(!chatPanelOpen)}
          className={`inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-[11.5px] font-medium transition cursor-pointer ${
            chatPanelOpen
              ? 'border-[#e2a878]/40 bg-[#e2a878]/15 text-[#fae1ca]'
              : 'border-white/[0.08] bg-white/[0.04] text-[#d1d1d6] hover:bg-white/[0.08] hover:text-white'
          }`}
          title="Alternar Assistente & Consola JARVIS (Ctrl+J)"
        >
          {chatPanelOpen ? <PanelRightClose className="h-3.5 w-3.5 text-[#e2a878]" /> : <PanelRightOpen className="h-3.5 w-3.5 text-[#e2a878]" />}
          <span className="hidden md:inline">Assistente</span>
        </button>
      </header>
    );
  };

  const fullBleedCanvas =
    activeDomain === 'dashboard' ||
    activeDomain === 'study' ||
    activeDomain === 'swarm' ||
    activeDomain === 'proactive' ||
    activeDomain === 'mcp' ||
    activeDomain === 'workflow' ||
    activeDomain === 'computer' ||
    activeDomain === 'sentinel' ||
    activeTab === 'knowledge' ||
    activeTab === 'rules' ||
    activeTab === 'files' ||
    activeTab === 'architecture' ||
    activeTab === 'preview';
  const showOuterAssistant = chatPanelOpen;

  const domainIconMap: Record<Exclude<UnifiedDomain, 'dashboard'>, LucideIcon> = {
    study: BookOpen,
    project: Code2,
    swarm: Layers,
    proactive: Radio,
    mcp: Plug,
    computer: Monitor,
    obsidian: Database,
    workflow: Workflow,
    missions: Activity,
    sentinel: Shield,
  };

  const ollamaReady = Boolean(ollamaOnboarding.diagnostic?.service_running);

  return (
    <div data-testid="unified-workspace-shell" className="workspace-shell flex h-full w-full overflow-hidden bg-[#090a0d] text-[#f5f5f7]">
      {/* Left 72px Apple Navigation Rail with Micro-Labels */}
      <aside className="flex w-[72px] shrink-0 flex-col items-center justify-between border-r hairline glass-bar py-3 select-none">
        <div className="flex flex-col items-center gap-2 w-full">
          <SidebarOrbIndicator
            active={false}
            systemStatus={systemStatus}
            voiceStatus={voiceStatus}
            onClick={() => {
              closeSpatialBoard();
              onClose?.();
            }}
          />

          <div className="w-8 h-px bg-white/[0.07] my-1" />

          <div className="flex flex-col items-center gap-1 w-full px-1.5">
            {RAIL_DOMAINS.filter((item) => item.id !== 'dashboard').map((item) => {
              const Icon = domainIconMap[item.id as Exclude<UnifiedDomain, 'dashboard'>];
              const active = activeDomain === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  data-testid={`rail-domain-${item.id}`}
                  onClick={() => handleSwitchUnifiedDomain(item.id)}
                  title={item.title}
                  className={`rail-item w-14 py-2 rounded-xl flex flex-col items-center gap-1 cursor-pointer ${
                    active ? 'active' : ''
                  }`}
                >
                  <Icon className="h-[17px] w-[17px]" strokeWidth={1.7} />
                  <span className="text-[10px] font-medium leading-none truncate max-w-[54px]">
                    {item.label}
                  </span>
                </button>
              );
            })}
          </div>
        </div>

        {/* Quiet Bottom Status Dot (opens Ollama / Runtime modal) */}
        <div className="flex flex-col items-center gap-2">
          <button
            type="button"
            data-testid="workspace-status-dot"
            onClick={() => setOllamaModalOpen(true)}
            className="flex h-8 w-8 items-center justify-center rounded-full border border-white/[0.08] bg-white/[0.04] hover:bg-white/[0.09] transition cursor-pointer"
            title={
              isConnected
                ? ollamaReady
                  ? 'JARVIS Online · Ollama Ativo (clica para diagnósticos)'
                  : 'JARVIS Online (clica para configurar IA Local)'
                : `Sem ligação (${systemStatus})`
            }
          >
            <span
              className={`h-2 w-2 rounded-full ${
                !isConnected
                  ? 'bg-[#ff9f0a]'
                  : ollamaReady
                    ? 'bg-[#30d158]'
                    : 'bg-[#e2a878]'
              }`}
            />
          </button>
        </div>
      </aside>

      {/* Main Column: Single Header + Center Canvas + Unified Right JARVIS Panel */}
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        {renderHeader()}

        <div className="flex min-h-0 flex-1 overflow-hidden">
          <div className={`min-w-0 flex-1 flex flex-col overflow-hidden ${fullBleedCanvas ? 'p-0' : 'p-3'}`}>
            <div className="min-h-0 flex-1 overflow-hidden">
          {activeTab === 'dashboard' && (
            <ViewFrame key="dashboard" className="h-full">
              <UnifiedDashboardView
                isConnected={isConnected}
                studyDocuments={studyDocuments}
                projectContext={projectContext}
                projectFilesCount={filenames.length}
                notesCount={notes.length}
                obsidianVaultStatus={obsidianVaultStatus}
                vaultDiagnostics={vaultDiagnostics}
                missionsCount={missions.length}
                activeMissionsCount={missions.filter((m) => String(m.status).toUpperCase() === 'RUNNING').length}
                sentinelStatus={sentinelStatus}
                voiceStatus={voiceStatus}
                voiceMode={voiceMode}
                voiceLanguage={voiceLanguage}
                voiceError={voiceError}
                voiceTtsEnabled={voiceTtsEnabled}
                onToggleVoice={() =>
                  toggleVoice(voiceStatus === 'offline' || voiceStatus === 'error', { mode: 'hands_free' })
                }
                onStartSingleVoice={() => toggleVoice(true, { mode: 'single' })}
                onSetVoiceLanguage={setVoiceLanguage}
                onToggleTts={setVoiceTtsEnabled}
                onCancelVoice={cancelVoiceOperation}
                onStopSpeaking={stopVoiceSpeaking}
                onClearVoiceError={clearVoiceError}
                onSelectDomain={(domain) => handleSwitchUnifiedDomain(domain)}
                onOpenAssistant={(prompt, agentId) => {
                  if (agentId) setSelectedAgentId(agentId);
                  if (prompt) handleSendContextualPrompt(prompt, agentId);
                  else setChatPanelOpen(true);
                }}
                onOpenOllamaModal={() => setOllamaModalOpen(true)}
              />
            </ViewFrame>
          )}
          {activeTab === 'kanban' && (
            <ViewFrame key="kanban" className="overflow-y-auto">
              <div className="mx-auto grid w-full max-w-[1500px] gap-3 lg:grid-cols-[minmax(0,1fr)_320px]">
                <section className={`${PANEL} min-w-0 overflow-hidden`}>
                  <div className="flex flex-col gap-4 border-b border-white/8 p-4 sm:flex-row sm:items-center">
                    <div className="min-w-0 flex-1">
                      <div className="mb-1 flex items-center gap-2">
                        <FolderOpen className="h-4 w-4 text-cyan-300" />
                        <h2 className="truncate text-base font-semibold text-white">
                          {projectContext?.project_name || 'Nenhum projeto selecionado'}
                        </h2>
                      </div>
                      <p className="truncate text-xs text-gray-500">
                        {projectContext
                          ? [...projectContext.stack, ...projectContext.frameworks].join(' · ') || projectContext.root_path
                          : 'Selecione um projeto para começar.'}
                      </p>
                    </div>
                    <div className="flex gap-2">
                      <button
                        onClick={() => activateTab('files')}
                        disabled={!projectContext}
                        className={`${BUTTON_BASE} border-white/8 bg-white/[0.04] text-gray-300 hover:bg-white/[0.08] hover:text-white`}
                      >
                        <Code2 className="h-4 w-4" />
                        <span>Abrir código</span>
                      </button>
                      <button
                        onClick={() => activateTab('preview')}
                        disabled={!projectContext}
                        className={`${BUTTON_BASE} border-cyan-300/25 bg-cyan-300/10 text-cyan-100 hover:bg-cyan-300/15`}
                      >
                        <Play className="h-4 w-4" />
                        <span>Preview</span>
                      </button>
                    </div>
                  </div>

                  <div className="grid grid-cols-2 border-b border-white/8 sm:grid-cols-4">
                    {KANBAN_COLUMNS.map((column, index) => (
                      <div
                        key={column.id}
                        className={`flex items-center gap-3 px-4 py-3 ${index > 0 ? 'border-l border-white/8' : ''}`}
                      >
                        <span className={`h-2 w-2 shrink-0 rounded-full ${column.dot}`} />
                        <div className="min-w-0">
                          <p className="truncate text-[11px] text-gray-500">{column.label}</p>
                          <p className="text-base font-semibold text-gray-100">{kanban[column.id]?.length ?? 0}</p>
                        </div>
                      </div>
                    ))}
                  </div>

                  <div className="flex items-center justify-between border-b border-white/8 px-4 py-3">
                    <div>
                      <h3 className="text-sm font-semibold text-gray-100">Trabalho atual</h3>
                      <p className="mt-0.5 text-xs text-gray-600">{workItems.length} tarefas no projeto</p>
                    </div>
                    <KanbanSquare className="h-4 w-4 text-gray-600" />
                  </div>

                  {workItems.length === 0 ? (
                    <EmptyState icon={KanbanSquare} title="Ainda não existem tarefas neste projeto." />
                  ) : (
                    <div className="divide-y divide-white/[0.06]">
                      {workItems.map((card) => (
                        <article key={`${card.column.id}-${card.id}`} className="flex items-center gap-3 px-4 py-3 transition-colors hover:bg-white/[0.025]">
                          <span className={`h-2 w-2 shrink-0 rounded-full ${card.column.dot}`} />
                          <p className="min-w-0 flex-1 truncate text-sm font-medium text-gray-200">{card.title}</p>
                          <span className="hidden text-xs text-gray-600 sm:block">{card.agent}</span>
                          <span className="rounded bg-white/[0.05] px-2 py-1 text-[10px] text-gray-400">{card.column.label}</span>
                        </article>
                      ))}
                    </div>
                  )}
                </section>

                <aside className="space-y-3">
                  <section className={`${PANEL} overflow-hidden`}>
                    <div className="border-b border-white/8 px-4 py-3">
                      <h3 className="text-sm font-semibold text-gray-100">Projeto</h3>
                    </div>
                    <dl className="divide-y divide-white/[0.06] text-xs">
                      <div className="flex items-start justify-between gap-3 px-4 py-3">
                        <dt className="text-gray-500">Ficheiros</dt>
                        <dd className="font-medium text-gray-200">{filenames.length}</dd>
                      </div>
                      <div className="flex items-start justify-between gap-3 px-4 py-3">
                        <dt className="text-gray-500">Entradas</dt>
                        <dd className="max-w-44 text-right text-gray-300">
                          {projectContext?.entrypoints.join(', ') || 'Não detetadas'}
                        </dd>
                      </div>
                      <div className="flex items-start justify-between gap-3 px-4 py-3">
                        <dt className="text-gray-500">Índice</dt>
                        <dd className="text-gray-300">{String(projectContext?.ast_index.status ?? 'indisponível')}</dd>
                      </div>
                      <div className="flex items-start justify-between gap-3 px-4 py-3">
                        <dt className="text-gray-500">Validações</dt>
                        <dd className="font-medium text-gray-200">{projectContext?.suggested_commands.length ?? 0}</dd>
                      </div>
                    </dl>
                  </section>

                  <button
                    onClick={() => activateTab('coding')}
                    disabled={!projectContext}
                    className="flex w-full items-center gap-3 rounded-md border border-white/8 bg-white/[0.025] p-4 text-left transition-colors hover:border-cyan-300/20 hover:bg-cyan-300/[0.04] disabled:opacity-45"
                  >
                    <GitPullRequest className="h-4 w-4 text-cyan-300" />
                    <span className="min-w-0 flex-1">
                      <span className="block text-sm font-semibold text-gray-200">Nova alteração</span>
                      <span className="mt-0.5 block text-xs text-gray-600">Planear, rever e validar</span>
                    </span>
                    <ChevronRight className="h-4 w-4 text-gray-600" />
                  </button>
                </aside>
              </div>
            </ViewFrame>
          )}

          {activeTab === 'debates' && (
            <ViewFrame key="debates" className={`${PANEL} flex flex-col`}>
              <div className="flex items-center justify-between border-b border-white/8 px-4 py-3">
                <h3 className="text-sm font-semibold text-gray-100">Debates internos</h3>
                <span className="text-xs text-gray-500">{debateMessages.length} mensagens</span>
              </div>
              <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
                {debateMessages.length === 0 ? (
                  <div className="flex flex-col items-center justify-center p-8 text-center">
                    <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-full border border-cyan-400/20 bg-cyan-500/10 text-cyan-300">
                      <MessageSquare className="h-6 w-6" />
                    </div>
                    <h4 className="text-sm font-semibold text-gray-200">Canal de Debates Multi-Agente</h4>
                    <p className="mt-1 max-w-md text-xs leading-relaxed text-gray-400">
                      Este canal regista a comunicação direta entre subagentes de desenvolvimento (Devon, Quinn, Swarm, etc.) quando discutem decisões de arquitetura, validações ou planos de execução de missões.
                    </p>
                    <div className="mt-4 space-y-1 rounded-md border border-white/10 bg-white/[0.03] p-3 text-left text-xs text-gray-400">
                      <p className="font-medium text-gray-300">💡 Como acionar um debate:</p>
                      <p>• Executa uma missão complexa que exija colaboração entre múltiplos especialistas.</p>
                      <p>• Escreve no chat: <code className="font-mono text-cyan-300">"Pede a Quinn e Devon para debaterem o plano de testes"</code>.</p>
                    </div>
                  </div>
                ) : (
                  debateMessages.map((message) => (
                    <article key={message.id} className={`${SUBTLE_PANEL} p-3`}>
                      <div className="mb-2 flex items-center gap-2 text-xs">
                        <span className="font-semibold text-cyan-200">{message.sender}</span>
                        <span className="text-gray-600">{message.role}</span>
                        <span className="ml-auto text-gray-600">{message.timestamp}</span>
                      </div>
                      <p className="whitespace-pre-wrap text-sm leading-relaxed text-gray-300">{message.content}</p>
                    </article>
                  ))
                )}
              </div>
            </ViewFrame>
          )}

          {activeTab === 'files' && (
            <ViewFrame key="files" className="flex flex-col overflow-hidden">
              {!projectContext || showProjectsLanding ? (
                <ProjectsLandingView
                  projects={projects}
                  activeProjectId={projectContext?.project_id}
                  onOpenProject={(pId) => {
                    handleProjectSelect(pId);
                  }}
                  onCreateNewProject={(tpl) => {
                    if (tpl) setNewProjectTemplate(tpl);
                    setCreateProjectModalOpen(true);
                  }}
                  onDeleteProject={(proj) => setProjectToDelete(proj)}
                  onRefreshProjects={listProjects}
                />
              ) : (
                <div className="flex min-h-0 flex-1 overflow-hidden">
                  <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
                    <div className="min-h-0 flex-1 overflow-hidden">
                      <React.Suspense fallback={<EmptyState icon={Code2} title="A abrir o editor..." />}>
                        <CodeEditor
                          key={projectContext.project_id}
                          projectId={projectContext.project_id}
                          projectName={projectContext.project_name}
                          rootPath={projectContext.root_path}
                          files={projectFiles}
                          selectedFile={selectedFile}
                          onSelectFile={handleFileSelect}
                          onSaveFile={saveProjectFile}
                          onCreateFile={createProjectFile}
                          onRenameFile={renameProjectFile}
                          onDeleteFile={deleteProjectFile}
                          onOpenChanges={() => setRightCodingPanelOpen(true)}
                          onOpenPreview={() => {
                            setIdeDockOpen(true);
                            setIdeDockTab('preview');
                          }}
                          onOpenArchitecture={() => activateTab('architecture')}
                          isSaving={isSavingProjectFile}
                          saveState={projectFileSaveState}
                          insights={renderCodeInsights()}
                          entrypoints={projectContext.entrypoints || []}
                          astState={astState}
                          initialLine={selectedLine}
                          architectureSnapshot={architectureSnapshot}
                          projectContext={projectContext}
                          onReindex={reindexProject}
                          isIndexing={isIndexingProject}
                          hideIntelligenceHud={true}
                          createFileSignal={createFileSignal}
                        />
                      </React.Suspense>
                    </div>

                    {/* Bottom IDE Dock Toggle Bar */}
                    <div className="flex h-8 shrink-0 items-center justify-between border-t hairline bg-[#111318] px-3 text-[11px]">
                      <div className="flex items-center gap-1">
                        {(
                          [
                            { id: 'console', label: 'Consola & Execução', icon: Terminal },
                            { id: 'preview', label: 'Preview Ao Vivo', icon: Play },
                            { id: 'problems', label: 'Problemas & Validação', icon: AlertCircle },
                          ] as const
                        ).map((dt) => {
                          const DIcon = dt.icon;
                          const activeDock = ideDockOpen && ideDockTab === dt.id;
                          return (
                            <button
                              key={dt.id}
                              type="button"
                              data-testid={`ide-dock-tab-${dt.id}`}
                              onClick={() => {
                                if (activeDock) {
                                  setIdeDockOpen(false);
                                } else {
                                  setIdeDockTab(dt.id);
                                  setIdeDockOpen(true);
                                }
                              }}
                              className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 font-medium transition cursor-pointer ${
                                activeDock
                                  ? 'bg-[#e2a878]/15 text-[#fae1ca] border border-[#e2a878]/35'
                                  : 'text-[#8e8e93] hover:bg-white/[0.05] hover:text-[#e5e5ea] border border-transparent'
                              }`}
                            >
                              <DIcon className="h-3 w-3" />
                              <span>{dt.label}</span>
                              {dt.id === 'problems' && (codingSession?.errors?.length || 0) > 0 && (
                                <span className="rounded bg-[#ff453a]/20 px-1 font-mono text-[10px] text-[#ffb3ae]">
                                  {codingSession?.errors.length}
                                </span>
                              )}
                            </button>
                          );
                        })}
                      </div>

                      <div className="flex items-center gap-2">
                        {isProjectRunning && (
                          <span className="inline-flex items-center gap-1.5 text-[10.5px] text-[#30d158]">
                            <span className="h-2 w-2 rounded-full bg-[#30d158] animate-pulse" />
                            Em execução
                          </span>
                        )}
                        <button
                          type="button"
                          onClick={() => setIdeDockOpen((v) => !v)}
                          className="rounded p-1 text-[#8e8e93] hover:bg-white/[0.07] hover:text-white cursor-pointer"
                          title={ideDockOpen ? 'Recolher painel inferior' : 'Expandir painel inferior'}
                        >
                          {ideDockOpen ? <PanelBottomClose className="h-3.5 w-3.5" /> : <PanelBottomOpen className="h-3.5 w-3.5" />}
                        </button>
                      </div>
                    </div>

                    {/* Resizable Bottom IDE Dock Panel */}
                    {ideDockOpen && (
                      <>
                        <ResizableHandle
                          direction="vertical"
                          reverse
                          value={ideDockHeight}
                          min={140}
                          max={440}
                          onChange={setIdeDockHeight}
                          ariaLabel="Redimensionar consola do IDE"
                        />
                        <div
                          data-testid="ide-bottom-dock"
                          style={{ height: ideDockHeight }}
                          className="flex shrink-0 flex-col overflow-hidden border-t hairline bg-[#0c0d11]"
                        >
                          {ideDockTab === 'console' && (
                            <div className="flex min-h-0 flex-1 flex-col">
                              {projectContext.suggested_commands?.length > 0 && (
                                <div className="flex flex-wrap items-center gap-1.5 border-b hairline bg-[#111318] px-3 py-1.5 text-[11px]">
                                  <span className="text-[#8e8e93] font-medium mr-1">Validações:</span>
                                  {projectContext.suggested_commands.map((cmd) => (
                                    <button
                                      key={`${cmd.kind}-${cmd.command}`}
                                      type="button"
                                      onClick={() => {
                                        try {
                                          navigator.clipboard?.writeText(cmd.command);
                                        } catch {}
                                        sendDirective(`Executa validação no projeto '${projectContext.project_id}': ${cmd.command}`);
                                      }}
                                      className="rounded-lg border border-white/[0.08] bg-white/[0.04] px-2 py-0.5 font-mono text-[10px] text-[#e2a878] hover:border-[#e2a878]/40 hover:bg-[#e2a878]/12 cursor-pointer"
                                      title={`${cmd.source} — Clica para enviar ao Jarvis e copiar`}
                                    >
                                      $ {cmd.command}
                                    </button>
                                  ))}
                                </div>
                              )}
                              <pre className="min-h-0 flex-1 overflow-auto bg-[#08090c] p-3 font-mono text-xs leading-relaxed text-[#6ee7b7] select-text">
                                <code>{projectOutput || '[Consola IDE] Sem output de execução.'}</code>
                              </pre>
                            </div>
                          )}

                          {ideDockTab === 'preview' && (
                            <div className="relative min-h-0 flex-1 bg-white">
                              {previewUrl && previewUrl !== 'about:blank' ? (
                                <iframe key={previewKey} src={previewUrl} sandbox={resolvePreviewIframeSandbox(previewUrl)} className="h-full w-full border-none" title="IDE Dock Preview" />
                              ) : (
                                <div className="flex h-full flex-col items-center justify-center gap-2 bg-[#090a0d] p-4 text-center text-[#8e8e93]">
                                  <Rocket className="h-7 w-7 text-[#e2a878]/70" />
                                  <p className="text-xs text-[#d1d1d6]">
                                    {isProjectRunning ? 'A aguardar servidor na porta local...' : 'Nenhum servidor de preview ativo.'}
                                  </p>
                                  {!isProjectRunning && (
                                    <button
                                      type="button"
                                      onClick={() => runProject(projectContext.project_id)}
                                      className="inline-flex items-center gap-1.5 rounded-lg bg-[#e2a878] hover:bg-[#ebb78d] px-3 py-1.5 text-xs font-semibold text-[#0c0d10] cursor-pointer"
                                    >
                                      <Play className="h-3 w-3 fill-current" />
                                      <span>Iniciar Preview</span>
                                    </button>
                                  )}
                                </div>
                              )}
                            </div>
                          )}

                          {ideDockTab === 'problems' && (
                            <div className="min-h-0 flex-1 overflow-y-auto p-3 text-xs space-y-2">
                              {(!codingSession?.errors?.length && !codingSession?.validation_results?.length && !projectFileSaveState?.error) ? (
                                <p className="text-[#8e8e93]">Sem erros de compilação, gravação ou validação detetados neste momento.</p>
                              ) : (
                                <>
                                  {projectFileSaveState?.error && (
                                    <div className="rounded-xl border border-[#ff453a]/30 bg-[#ff453a]/10 px-3 py-2 text-[#ffb3ae]">
                                      Erro ao guardar {projectFileSaveState.filename}: {projectFileSaveState.error}
                                    </div>
                                  )}
                                  {codingSession?.errors?.map((err) => (
                                    <div key={err} className="rounded-xl border border-[#ff453a]/30 bg-[#ff453a]/10 px-3 py-2 text-[#ffb3ae]">
                                      {err}
                                    </div>
                                  ))}
                                  {codingSession?.validation_results?.map((vr) => (
                                    <div key={vr.command} className="rounded-xl border border-white/[0.08] bg-[#111318] px-3 py-2">
                                      <div className="flex items-center justify-between gap-2">
                                        <code className="font-mono text-[#e5e5ea]">{vr.command}</code>
                                        <span className={vr.exit_code === 0 ? 'text-[#6ee7b7]' : 'text-[#ffb3ae]'}>
                                          exit {vr.exit_code}
                                        </span>
                                      </div>
                                      {vr.stderr && <pre className="mt-1 max-h-24 overflow-auto text-[11px] text-[#ffb3ae]/90">{vr.stderr}</pre>}
                                    </div>
                                  ))}
                                </>
                              )}
                            </div>
                          )}
                        </div>
                      </>
                    )}
                  </div>

                  {/* Right Apple Assisted Change Panel (mirrors apple_05_codigo.png) */}
                  {rightCodingPanelOpen && !showOuterAssistant && (
                    <aside className="hidden lg:flex w-[324px] shrink-0 flex-col border-l hairline glass-surface overflow-hidden">
                      <div className="flex items-center justify-between gap-2 border-b hairline px-4 py-3">
                        <div className="flex items-center gap-2 min-w-0">
                          <span className="text-[12.5px] font-semibold text-[#f5f5f7] truncate">Alteração Assistida</span>
                          {codingStatus && (
                            <span className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${codingStatus.tone}`}>
                              {codingStatus.label}
                            </span>
                          )}
                        </div>
                        <button
                          type="button"
                          onClick={() => activateTab('coding')}
                          className="text-[11px] text-[#8e8e93] hover:text-[#e2a878] transition cursor-pointer shrink-0"
                          title="Abrir vista completa de alterações e diffs"
                        >
                          Expandir
                        </button>
                      </div>

                      <div className="flex-1 min-h-0 overflow-y-auto p-4 space-y-3">
                        <div className="text-[11px] text-[#8e8e93]">
                          Descreve uma alteração cirúrgica — o JARVIS planeia no grafo AST, gera o diff e valida antes de aplicar.
                        </div>

                        <textarea
                          value={codingObjective}
                          onChange={(event) => setCodingObjective(event.target.value)}
                          placeholder="Ex: Adicionar validação de entrada ao formulário principal..."
                          rows={4}
                          className="w-full resize-none rounded-xl border border-white/[0.08] bg-white/[0.04] p-3 text-[12px] leading-relaxed text-[#f5f5f7] placeholder:text-[#636366] outline-none focus:border-[#e2a878]/45"
                        />

                        <button
                          type="button"
                          onClick={handleProposeCodingObjective}
                          disabled={!projectContext || !codingObjective.trim() || isCodingSessionBusy}
                          className="w-full inline-flex items-center justify-center gap-2 rounded-xl bg-[#e2a878] hover:bg-[#ebb78d] py-2 text-[12px] font-semibold text-[#0c0d10] transition disabled:opacity-45 cursor-pointer"
                        >
                          {isCodingSessionBusy ? (
                            <>
                              <Loader2 className="h-3.5 w-3.5 animate-spin" />
                              <span>A planear alteração...</span>
                            </>
                          ) : (
                            <>
                              <WandSparkles className="h-3.5 w-3.5" />
                              <span>Propor Alteração</span>
                            </>
                          )}
                        </button>

                        {codingSession ? (
                          <div className="space-y-3 pt-2 border-t hairline">
                            <div className="flex items-center justify-between gap-2">
                              <div className="text-[11px] font-semibold uppercase tracking-wider text-[#636366]">
                                Diffs Propostos ({codingSession.proposed_changes.length})
                              </div>
                              {codingSession.patch_metrics && (
                                <div className="flex items-center gap-1.5 text-[10.5px] font-mono">
                                  {typeof codingSession.patch_metrics.lines_added === 'number' && (
                                    <span className="text-[#6ee7b7]">+{codingSession.patch_metrics.lines_added}</span>
                                  )}
                                  {typeof codingSession.patch_metrics.lines_removed === 'number' && (
                                    <span className="text-[#ffb3ae]">-{codingSession.patch_metrics.lines_removed}</span>
                                  )}
                                  {typeof codingSession.patch_metrics.context_tokens_estimated === 'number' &&
                                    codingSession.patch_metrics.context_tokens_estimated > 0 && (
                                      <span className="text-[#8e8e93]" title="Tokens de contexto AST enviados ao modelo local">
                                        · ~{codingSession.patch_metrics.context_tokens_estimated} tok
                                      </span>
                                    )}
                                  {typeof codingSession.patch_metrics.validation_total === 'number' &&
                                    codingSession.patch_metrics.validation_total > 0 && (
                                      <span className="text-[#93c5fd]" title="Validações executadas">
                                        · {codingSession.patch_metrics.validation_passed ?? 0}/{codingSession.patch_metrics.validation_total}
                                      </span>
                                    )}
                                </div>
                              )}
                            </div>
                            {codingSession.proposed_changes.slice(0, 4).map((change) => (
                              <div
                                key={`${change.file}-${change.symbol ?? change.operation}`}
                                className="rounded-xl border border-white/[0.08] bg-white/[0.03] p-3 space-y-1.5"
                              >
                                <div className="flex items-center justify-between gap-2 text-[11.5px]">
                                  <span className="font-mono font-medium text-[#f5f5f7] truncate">{change.file}</span>
                                  {change.symbol && (
                                    <span className="text-[10px] font-mono text-[#e2a878] shrink-0">{change.symbol}</span>
                                  )}
                                </div>
                                <p className="text-[11px] text-[#8e8e93] leading-relaxed">{change.reason}</p>
                                {change.unified_diff && (
                                  <pre className="max-h-28 overflow-auto rounded-lg bg-[#08090c] p-2 font-mono text-[10px] text-[#d1d1d6] border border-white/[0.06]">
                                    {change.unified_diff}
                                  </pre>
                                )}
                              </div>
                            ))}

                            <div className="flex gap-2">
                              <button
                                type="button"
                                onClick={applyCodingSession}
                                disabled={codingSession.status !== 'PROPOSED' || isCodingSessionBusy}
                                className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-xl bg-[#30d158]/20 hover:bg-[#30d158]/30 border border-[#30d158]/35 py-2 text-[12px] font-semibold text-[#6ee7b7] disabled:opacity-45 cursor-pointer"
                              >
                                <Check className="h-3.5 w-3.5" />
                                <span>Aplicar</span>
                              </button>
                              <button
                                type="button"
                                onClick={() => setConfirmRollbackOpen(true)}
                                disabled={!Object.keys(codingSession.checkpoint).length || ['ROLLED_BACK', 'ERROR_ROLLED_BACK'].includes(codingSession.status) || isCodingSessionBusy}
                                className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-xl bg-white/[0.05] hover:bg-[#ff453a]/15 border border-white/[0.08] py-2 text-[12px] text-[#d1d1d6] disabled:opacity-45 cursor-pointer"
                              >
                                <Undo2 className="h-3.5 w-3.5" />
                                <span>Reverter</span>
                              </button>
                            </div>
                          </div>
                        ) : (
                          codingObjectiveHistory.length > 0 && (
                            <div className="space-y-1.5 pt-2 border-t hairline">
                              <div className="text-[10.5px] font-semibold uppercase tracking-wider text-[#636366]">
                                Pedidos Recentes
                              </div>
                              {codingObjectiveHistory.slice(0, 3).map((item, idx) => (
                                <button
                                  key={idx}
                                  type="button"
                                  onClick={() => setCodingObjective(item)}
                                  className="w-full text-left rounded-xl border border-white/[0.07] bg-white/[0.025] hover:bg-white/[0.06] px-3 py-2 text-[11px] text-[#aeaeb2] hover:text-[#f5f5f7] truncate transition cursor-pointer"
                                  title={item}
                                >
                                  {item}
                                </button>
                              ))}
                            </div>
                          )
                        )}
                      </div>
                    </aside>
                  )}
                </div>
              )}
            </ViewFrame>
          )}

          {activeTab === 'architecture' && (
            <ViewFrame key="architecture" className="h-full overflow-hidden">
              <ProjectArchitectureView
                onNavigateToFile={(file, line) => {
                  handleFileSelect(file, line);
                }}
                onOpenChanges={() => activateTab('coding')}
              />
            </ViewFrame>
          )}

          {activeTab === 'preview' && (
            <ViewFrame key="preview" className={`${PANEL} flex flex-col`}>
              <div className="flex items-center gap-3 border-b border-white/8 px-4 py-3">
                <Play className="h-4 w-4 text-emerald-300" />
                <div className="min-w-0 flex-1">
                  <h3 className="text-sm font-semibold text-gray-100">Preview do projeto</h3>
                  {projectContext && <p className="truncate text-[11px] text-gray-500">{projectContext.root_path}</p>}
                </div>
                <button onClick={() => setPreviewKey((key) => key + 1)} className={ICON_BUTTON} title="Atualizar preview">
                  <RefreshCw className="h-4 w-4" />
                </button>
              </div>
              <div className="relative min-h-0 flex-1 bg-white">
                {isProjectRunning && (!previewUrl || previewUrl === 'about:blank') ? (
                  <div className="flex h-full flex-col items-center justify-center gap-3 bg-[#070a10] p-6 text-center text-gray-300">
                    <Loader2 className="h-8 w-8 text-cyan-400 animate-spin" />
                    <h4 className="text-sm font-semibold text-white">A Iniciar Servidor</h4>
                    <p className="max-w-sm text-xs text-gray-400">A compilar projeto e a aguardar escuta ativa na porta de rede...</p>
                  </div>
                ) : previewUrl && previewUrl !== 'about:blank' ? (
                  <iframe key={previewKey} src={previewUrl} sandbox={resolvePreviewIframeSandbox(previewUrl)} className="h-full w-full border-none" title="Project Preview" />
                ) : (
                  <div className="flex h-full flex-col items-center justify-center gap-3 bg-[#070a10] p-6 text-center text-gray-400">
                    <Rocket className="h-10 w-10 text-cyan-300/60" />
                    <h4 className="text-sm font-semibold text-white">Preview Não Iniciado</h4>
                    <p className="max-w-sm text-xs text-gray-500">Inicie a execução do projeto para visualizar a aplicação em tempo real.</p>
                    <button
                      onClick={() => runProject()}
                      disabled={isProjectRunning || !projectContext}
                      className={`${BUTTON_BASE} border-emerald-400/30 bg-emerald-400/10 text-emerald-200 hover:bg-emerald-400/20`}
                    >
                      <Play className="h-4 w-4" />
                      <span>Iniciar Aplicação</span>
                    </button>
                  </div>
                )}
              </div>
            </ViewFrame>
          )}

          {activeTab === 'terminal' && (
            <ViewFrame key="terminal" className={`${PANEL} flex flex-col`}>
              <div className="flex flex-col gap-3 border-b border-white/8 px-4 py-3 sm:flex-row sm:items-center">
                <div className="flex flex-1 items-center gap-2">
                  <span className={`h-2.5 w-2.5 rounded-full ${isProjectRunning ? 'bg-emerald-400 shadow-[0_0_10px_rgba(52,211,153,0.7)]' : 'bg-gray-600'}`} />
                  <h3 className="text-sm font-semibold text-gray-100">Consola</h3>
                </div>
                <div className="flex gap-2">
                  <button onClick={() => runProject()} disabled={isProjectRunning || !projectContext} className={`${BUTTON_BASE} border-emerald-400/25 bg-emerald-400/10 text-emerald-200 hover:bg-emerald-400/15`}>
                    <Play className="h-4 w-4" />
                    <span>Iniciar</span>
                  </button>
                  <button onClick={stopProject} disabled={!isProjectRunning} className={`${BUTTON_BASE} border-rose-400/25 bg-rose-400/10 text-rose-200 hover:bg-rose-400/15`}>
                    <Square className="h-4 w-4" />
                    <span>Parar</span>
                  </button>
                </div>
              </div>
              {projectContext?.suggested_commands.length ? (
                <div className="border-b border-white/8 bg-black/20 px-4 py-3">
                  <p className="mb-2 text-xs font-semibold text-gray-300">Validacoes sugeridas</p>
                  <div className="flex flex-wrap gap-2">
                    {projectContext.suggested_commands.map((command) => (
                      <code key={`${command.kind}-${command.command}`} className="rounded bg-white/[0.05] px-2 py-1 text-[11px] text-cyan-100" title={command.source}>
                        {command.command}
                      </code>
                    ))}
                  </div>
                </div>
              ) : null}
              <pre className="min-h-0 flex-1 overflow-auto bg-[#030503] p-4 font-mono text-xs leading-relaxed text-emerald-300">
                <code>{projectOutput || '[Consola] Sem output.'}</code>
              </pre>
            </ViewFrame>
          )}

          {activeTab === 'coding' && (
            <ViewFrame key="coding" className="grid grid-cols-1 gap-3 overflow-y-auto lg:grid-cols-[minmax(320px,0.72fr)_minmax(0,1.28fr)]">
              <section className={`${PANEL} flex min-h-0 flex-col overflow-hidden`}>
                <div className="flex items-center gap-3 border-b border-white/8 px-4 py-3">
                  <GitPullRequest className="h-4 w-4 text-cyan-300" />
                  <h3 className="flex-1 text-sm font-semibold text-gray-100">Alteração assistida</h3>
                  {codingStatus && (
                    <span className={`rounded px-2 py-1 text-[10px] font-semibold ${codingStatus.tone}`}>{codingStatus.label}</span>
                  )}
                </div>
                <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
                  <div className="flex items-center justify-between">
                    <label htmlFor="coding-objective" className="block text-xs font-medium text-gray-300">
                      Objetivo
                    </label>
                    <button
                      type="button"
                      onClick={() => setShowObjectiveHistory((prev) => !prev)}
                      className={`flex items-center gap-1.5 px-2 py-0.5 rounded border text-[11px] font-medium transition-all cursor-pointer ${
                        showObjectiveHistory
                          ? 'border-cyan-300/40 bg-cyan-300/15 text-cyan-200'
                          : 'border-white/10 bg-white/[0.04] text-cyan-300 hover:bg-white/[0.08] hover:text-white'
                      }`}
                      title="Ver e reutilizar objetivos pedidos anteriormente"
                    >
                      <History className="h-3 w-3 text-cyan-300" />
                      <span>Histórico de pedidos ({codingObjectiveHistory.length})</span>
                    </button>
                  </div>

                  {/* Sugestões rápidas em chips */}
                  {codingObjectiveHistory.length > 0 && !codingObjective && (
                    <div className="flex flex-wrap gap-1.5 pt-0.5">
                      {codingObjectiveHistory.slice(0, 3).map((item, idx) => (
                        <button
                          key={idx}
                          type="button"
                          onClick={() => setCodingObjective(item)}
                          className="px-2 py-1 rounded bg-white/[0.03] hover:bg-cyan-300/10 border border-white/8 hover:border-cyan-300/30 text-[10px] text-gray-400 hover:text-cyan-200 font-mono text-left truncate max-w-full transition-all cursor-pointer"
                          title={`Usar: ${item}`}
                        >
                          ↳ {item}
                        </button>
                      ))}
                    </div>
                  )}

                  {showObjectiveHistory && (
                    <div className="rounded-md border border-cyan-400/35 bg-[#0b111a] p-2.5 text-xs space-y-1.5 max-h-52 overflow-y-auto shadow-xl">
                      <div className="flex items-center justify-between pb-1 mb-1 border-b border-slate-800 text-[11px] text-slate-300 font-mono">
                        <span className="font-semibold text-slate-100">Pedidos Anteriores</span>
                        <button
                          type="button"
                          onClick={() => {
                            setCodingObjectiveHistory([]);
                            try { localStorage.removeItem('jarvis_coding_objectives_history'); } catch {}
                          }}
                          className="hover:text-rose-300 cursor-pointer text-slate-400"
                        >
                          Limpar tudo
                        </button>
                      </div>
                      {codingObjectiveHistory.length === 0 ? (
                        <div className="text-slate-400 text-xs py-2 text-center">Nenhum pedido anterior guardado.</div>
                      ) : (
                        codingObjectiveHistory.map((prevObj, idx) => (
                          <div
                            key={idx}
                            onClick={() => {
                              setCodingObjective(prevObj);
                              setShowObjectiveHistory(false);
                            }}
                            className="p-1.5 rounded hover:bg-cyan-400/10 cursor-pointer text-slate-200 hover:text-cyan-100 font-mono text-xs transition-colors flex items-center justify-between group"
                            title={prevObj}
                          >
                            <span className="truncate flex-1">{prevObj}</span>
                            <span className="text-[11px] text-cyan-300/80 opacity-0 group-hover:opacity-100 transition-opacity ml-2 shrink-0">Usar ↵</span>
                          </div>
                        ))
                      )}
                    </div>
                  )}

                  <textarea
                    id="coding-objective"
                    value={codingObjective}
                    onChange={(event) => setCodingObjective(event.target.value)}
                    placeholder="Descreva a alteração pretendida de forma detalhada..."
                    className="min-h-[160px] w-full resize-y rounded-md border border-white/12 bg-black/45 p-3.5 text-sm leading-relaxed text-gray-100 placeholder:text-gray-600 outline-none focus:border-cyan-300/50 focus:ring-1 focus:ring-cyan-300/25 shadow-inner transition-all font-sans"
                  />
                  <div className="flex gap-2">
                    <button
                      onClick={() => {
                        const obj = codingObjective.trim();
                        if (!obj) return;
                        setCodingObjectiveHistory((prev) => {
                          const next = [obj, ...prev.filter((p) => p !== obj)].slice(0, 30);
                          try {
                            localStorage.setItem('jarvis_coding_objectives_history', JSON.stringify(next));
                          } catch {}
                          return next;
                        });
                        createCodingSession(obj);
                      }}
                      disabled={!projectContext || !codingObjective.trim() || isCodingSessionBusy}
                      className={`${BUTTON_BASE} flex-1 border-cyan-300/30 bg-cyan-300/10 text-cyan-100 hover:bg-cyan-300/20 ${isCodingSessionBusy ? 'cursor-wait bg-cyan-300/20' : ''}`}
                    >
                      {isCodingSessionBusy ? (
                        <>
                          <Loader2 className="h-4 w-4 animate-spin text-cyan-300" />
                          <span>A planear alteração...</span>
                        </>
                      ) : (
                        <>
                          <WandSparkles className="h-4 w-4" />
                          <span>Criar plano</span>
                        </>
                      )}
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        if (codingObjective.trim()) {
                          sendDirective(`[Objetivo de Alteração]: ${codingObjective.trim()}`);
                        }
                        setChatPanelOpen(true);
                      }}
                      className="px-3 border border-white/10 bg-white/[0.04] hover:bg-white/[0.08] text-gray-300 hover:text-cyan-200 text-xs rounded-md flex items-center gap-1.5 transition-all cursor-pointer"
                      title="Abrir no Chat com IA"
                    >
                      <MessageSquare className="h-3.5 w-3.5 text-cyan-300" />
                      <span className="hidden sm:inline">Discutir no Chat</span>
                    </button>
                  </div>

                  {codingSession && (
                    <div className="space-y-3 border-t border-white/8 pt-3 text-xs">
                      <div>
                        <p className="mb-1 font-semibold text-gray-200">Objetivo</p>
                        <p className="leading-relaxed text-gray-400">{codingSession.change_plan.objective}</p>
                      </div>
                      <div>
                        <p className="mb-1 font-semibold text-gray-200">Ficheiros</p>
                        {codingSession.affected_files.map((file) => <code key={file} className="block py-0.5 text-cyan-200">{file}</code>)}
                      </div>
                      {codingSession.change_plan.affected_symbols.length > 0 && (
                        <div>
                          <p className="mb-1 font-semibold text-gray-200">Simbolos</p>
                          <p className="text-violet-200">{codingSession.change_plan.affected_symbols.join(', ')}</p>
                        </div>
                      )}
                      {codingSession.change_plan.risks.length > 0 && (
                        <div>
                          <p className="mb-1 font-semibold text-amber-200">Riscos</p>
                          {codingSession.change_plan.risks.map((risk) => <p key={risk} className="py-0.5 text-amber-100/75">{risk}</p>)}
                        </div>
                      )}
                      <div>
                        <p className="mb-1 font-semibold text-gray-200">Validacoes</p>
                        {codingSession.change_plan.validations.map((validation) => (
                          <code key={validation.command} className="block break-all py-0.5 text-gray-400">{validation.command}</code>
                        ))}
                      </div>
                      {Object.keys(codingSession.checkpoint).length > 0 && (
                        <p className="text-gray-500">Checkpoint: {String(codingSession.checkpoint.type ?? 'criado')}</p>
                      )}
                    </div>
                  )}
                </div>
                {codingSession && (
                  <div className="flex gap-2 border-t border-white/8 p-3">
                    <button
                      onClick={applyCodingSession}
                      disabled={codingSession.status !== 'PROPOSED' || isCodingSessionBusy}
                      className={`${BUTTON_BASE} flex-1 border-emerald-300/25 bg-emerald-300/10 text-emerald-100 hover:bg-emerald-300/15`}
                    >
                      {isCodingSessionBusy ? (
                        <>
                          <Loader2 className="h-4 w-4 animate-spin text-emerald-300" />
                          <span>A aplicar...</span>
                        </>
                      ) : (
                        <>
                          <Play className="h-4 w-4" />
                          <span>Aplicar</span>
                        </>
                      )}
                    </button>
                    <button
                      onClick={() => setConfirmRollbackOpen(true)}
                      disabled={!Object.keys(codingSession.checkpoint).length || ['ROLLED_BACK', 'ERROR_ROLLED_BACK'].includes(codingSession.status) || isCodingSessionBusy}
                      className={`${BUTTON_BASE} flex-1 border-rose-300/25 bg-rose-300/10 text-rose-100 hover:bg-rose-300/15`}
                    >
                      <Undo2 className="h-4 w-4" />
                      <span>Reverter</span>
                    </button>
                  </div>
                )}
              </section>

              <section className={`${PANEL} min-h-0 overflow-y-auto p-4`}>
                {isCodingSessionBusy ? (
                  <div className="flex h-full min-h-80 flex-col items-center justify-center gap-5 p-8 text-center animate-in fade-in duration-300">
                    <div className="relative flex items-center justify-center">
                      <div className="absolute h-20 w-20 animate-ping rounded-full border border-cyan-400/20 bg-cyan-400/5 duration-1000" />
                      <div className="relative flex h-16 w-16 items-center justify-center rounded-2xl border border-cyan-400/40 bg-gradient-to-br from-cyan-950/80 to-[#0f1b20] shadow-[0_0_30px_rgba(6,182,212,0.25)]">
                        <Cpu className="h-8 w-8 animate-pulse text-cyan-300" />
                      </div>
                    </div>
                    <div className="space-y-1.5">
                      <h4 className="text-sm font-semibold tracking-wide text-cyan-100 flex items-center justify-center gap-2">
                        <Sparkles className="h-4 w-4 text-cyan-300 animate-spin" />
                        <span>A Orquestrar Alteração de Código...</span>
                      </h4>
                      <p className="max-w-md text-xs text-gray-400 leading-relaxed">
                        O agente de engenharia está a analisar a árvore de sintaxe (AST), a mapear dependências e a produzir diffs atómicos de forma transacional.
                      </p>
                    </div>

                    <div className="w-full max-w-sm space-y-2 rounded-lg border border-white/8 bg-black/40 p-3.5 text-left text-xs">
                      <div className="flex items-center gap-2 text-cyan-200">
                        <Loader2 className="h-3.5 w-3.5 animate-spin text-cyan-400" />
                        <span className="font-medium">1. Mapeamento de contexto e grafos do projeto</span>
                      </div>
                      <div className="flex items-center gap-2 text-cyan-200/80 pl-5.5">
                        <span className="h-1.5 w-1.5 rounded-full bg-cyan-400 animate-ping" />
                        <span>2. Raciocínio de Código (Gemini / Qwen 3.5 9B)</span>
                      </div>
                      <div className="flex items-center gap-2 text-gray-500 pl-5.5">
                        <span className="h-1.5 w-1.5 rounded-full bg-gray-600" />
                        <span>3. Geração de Diffs unificados e validações</span>
                      </div>
                    </div>

                    <div className="h-1.5 w-full max-w-xs overflow-hidden rounded-full bg-white/10">
                      <div className="h-full w-full animate-pulse bg-gradient-to-r from-cyan-500 via-teal-300 to-cyan-500" />
                    </div>
                  </div>
                ) : !codingSession ? (
                  safetyRefusal ? (
                    <div className="flex h-full min-h-64 flex-col items-center justify-center gap-3 text-center p-6">
                      <div className="flex h-12 w-12 items-center justify-center rounded-full border border-rose-500/30 bg-rose-950/30 text-rose-400">
                        <ShieldAlert className="h-6 w-6" />
                      </div>
                      <h4 className="text-sm font-semibold text-rose-200">Alteração bloqueada por política de segurança</h4>
                      <p className="max-w-md text-xs text-slate-300 leading-relaxed">{safetyRefusal.reason}</p>
                      <details className="text-[11px] text-slate-400">
                        <summary className="cursor-pointer hover:text-slate-200">Detalhes técnicos</summary>
                        <div className="mt-1.5 rounded border border-slate-800 bg-[#080c12] px-3 py-2 font-mono">
                          {safetyRefusal.status} · Política: {safetyRefusal.policy_rule} · Ref: {safetyRefusal.request_id}
                        </div>
                      </details>
                      <button
                        type="button"
                        onClick={clearSafetyRefusal}
                        className="rounded-md border border-slate-700 bg-[#0f1722] px-3 py-1 text-xs text-slate-300 hover:text-white cursor-pointer"
                      >
                        Dispensar aviso
                      </button>
                    </div>
                  ) : codingSessionError ? (() => {
                    const humanizedErr = humanizeCodingErrorMessage(codingSessionError);
                    return (
                    <div className="flex h-full min-h-64 flex-col items-center justify-center gap-3 text-center p-6">
                      <div className="flex h-12 w-12 items-center justify-center rounded-full border border-amber-500/30 bg-amber-950/30 text-amber-400">
                        <CircleAlert className="h-6 w-6" />
                      </div>
                      <h4 className="text-sm font-semibold text-amber-200">Não foi possível criar o plano</h4>
                      <p className="max-w-md text-xs text-slate-300 leading-relaxed">{humanizedErr.summary}</p>
                      {humanizedErr.detail && (
                        <details className="text-[11px] text-slate-400">
                          <summary className="cursor-pointer hover:text-slate-200">Detalhes técnicos</summary>
                          <div className="mt-1.5 rounded border border-slate-800 bg-[#080c12] px-3 py-1.5 font-mono">
                            {humanizedErr.detail}
                          </div>
                        </details>
                      )}
                      <div className="mt-1 flex items-center gap-2">
                        <button
                          type="button"
                          onClick={clearCodingSessionError}
                          className="rounded-md border border-slate-700 bg-[#0f1722] px-3 py-1.5 text-xs text-slate-300 hover:text-white cursor-pointer"
                        >
                          Limpar
                        </button>
                        <button
                          type="button"
                          onClick={() => createCodingSession(codingObjective)}
                          className="inline-flex items-center gap-2 rounded-md border border-sky-400/35 bg-sky-500/15 px-3 py-1.5 text-xs text-sky-200 hover:bg-sky-500/25 cursor-pointer"
                        >
                          <RefreshCw className="h-3.5 w-3.5" />
                          <span>Tentar novamente</span>
                        </button>
                      </div>
                    </div>
                    );
                  })() : (
                    <EmptyState icon={GitPullRequest} title="Nenhuma alteracao preparada." />
                  )
                ) : (
                  <div className="space-y-4">
                    {codingSession.proposed_changes.map((change) => (
                      <article key={`${change.file}-${change.symbol ?? change.operation}`} className="border-b border-white/8 pb-4 last:border-0">
                        <div className="mb-2 flex flex-wrap items-center gap-2">
                          <h4 className="font-mono text-sm font-semibold text-gray-100">{change.file}</h4>
                          {change.symbol && <span className="rounded bg-violet-300/10 px-2 py-1 text-[10px] text-violet-200">{change.symbol}</span>}
                        </div>
                        <p className="mb-3 text-xs leading-relaxed text-gray-400">{change.reason}</p>
                        <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-md border border-white/8 bg-black/30 p-3 font-mono text-xs leading-relaxed text-gray-300">{change.unified_diff}</pre>
                        <details className="mt-2 rounded-md border border-white/8 bg-white/[0.02]">
                          <summary className="cursor-pointer px-3 py-2 text-xs font-medium text-gray-400 hover:text-gray-200">Comparar versões</summary>
                          <div className="grid gap-2 border-t border-white/8 p-2 xl:grid-cols-2">
                            <pre className="max-h-40 overflow-auto whitespace-pre-wrap rounded-md border border-rose-300/10 bg-rose-300/[0.04] p-3 text-xs text-rose-100/75">{change.previous_excerpt || '(novo ficheiro)'}</pre>
                            <pre className="max-h-40 overflow-auto whitespace-pre-wrap rounded-md border border-emerald-300/10 bg-emerald-300/[0.04] p-3 text-xs text-emerald-100/75">{change.proposed_excerpt}</pre>
                          </div>
                        </details>
                      </article>
                    ))}

                    {codingSession.validation_results.length > 0 && (
                      <div>
                        <h4 className="mb-2 text-sm font-semibold text-gray-100">Resultados de validacao</h4>
                        <div className="space-y-2">
                          {codingSession.validation_results.map((result) => (
                            <div key={result.command} className={`${SUBTLE_PANEL} p-3 text-xs`}>
                              <div className="flex items-center gap-2">
                                {result.exit_code === 0
                                  ? <Check className="h-4 w-4 text-emerald-300" />
                                  : <CircleAlert className="h-4 w-4 text-rose-300" />}
                                <code className="min-w-0 flex-1 break-all text-gray-200">{result.command}</code>
                                <span className={result.exit_code === 0 ? 'text-emerald-300' : 'text-rose-300'}>exit {result.exit_code}</span>
                                <span className="text-gray-600">{result.duration_seconds}s</span>
                              </div>
                              {(result.stdout || result.stderr) && (
                                <details className="mt-2 border-t border-white/[0.06] pt-2">
                                  <summary className="cursor-pointer text-gray-500 hover:text-gray-300">Ver output</summary>
                                  <pre className="mt-2 max-h-36 overflow-auto whitespace-pre-wrap bg-black/20 p-2 text-gray-500">{result.stderr || result.stdout}</pre>
                                </details>
                              )}
                            </div>
                          ))}
                        </div>
                      </div>
                    )}

                    {codingSession.errors.length > 0 && (
                      <div className="rounded-md border border-rose-300/20 bg-rose-300/8 p-3 text-xs text-rose-100">
                        {codingSession.errors.map((error) => <p key={error}>{error}</p>)}
                      </div>
                    )}
                  </div>
                )}
              </section>
            </ViewFrame>
          )}

          {(activeTab === 'knowledge' || activeTab === 'rules') && (
            <ViewFrame key="knowledge" className="h-full">
              <ObsidianVaultView
                notes={notes}
                currentNote={currentNote}
                vaultStatus={obsidianVaultStatus}
                isVaultLoading={isObsidianVaultLoading}
                vaultActionError={obsidianVaultError}
                onClearVaultError={clearObsidianVaultError}
                onAssociateVault={associateObsidianVault}
                onRemoveVault={removeObsidianVault}
                ragStatus={obsidianRagStatus}
                ragSearchResults={obsidianRagSearchResults}
                isRagIndexing={isObsidianRagIndexing}
                isRagSearching={isObsidianRagSearching}
                ragError={obsidianRagError}
                onClearRagError={clearObsidianRagError}
                onRefreshRagStatus={getObsidianRagStatus}
                onReindexVault={reindexObsidianVault}
                onCancelRagReindex={cancelObsidianVaultReindex}
                onSearchRag={searchObsidianRag}
                pendingNoteToOpen={pendingVaultNoteRelPath}
                onConsumePendingNote={consumePendingVaultNote}
                vaultDiagnostics={vaultDiagnostics}
                vaultImprovementQueue={vaultImprovementQueue}
                noteQualityAudit={noteQualityAudit}
                noteEnrichmentProposal={noteEnrichmentProposal}
                isAuditingNote={isAuditingNote}
                isEnrichingNote={isEnrichingNote}
                onRefreshNotes={getNotes}
                onReadNote={async (filename) => {
                  setSelectedNoteName(filename);
                  return readNote(filename);
                }}
                onSaveNote={saveNote}
                onRefreshDiagnostics={getVaultDiagnostics}
                onAuditNoteQuality={auditNoteQuality}
                onEnrichNote={enrichNote}
                onRollbackNote={rollbackNote}
                onPauseQueueWorker={pauseQueueWorker}
                onResumeQueueWorker={resumeQueueWorker}
                onStartImprovementBatch={startImprovementBatch}
                onGetQueueStatus={getQueueStatus}
                rules={rules}
                architecture={architecture}
                decisions={decisions}
                onDeleteRule={deleteRule}
                onDeleteArchitecture={deleteArchitecture}
                onDeleteDecision={deleteDecision}
                initialSubTab={activeTab === 'rules' ? 'rules' : undefined}
                studyDocuments={studyDocuments}
                onOpenStudyDocument={(docId) => {
                  handleSwitchUnifiedDomain('study');
                  navigateToStudyTarget({ tab: 'reader', document_id: docId });
                }}
                onAskAssistant={(prompt) => {
                  setChatPanelOpen(true);
                  handleSendContextualPrompt(prompt);
                }}
              />
            </ViewFrame>
          )}

          {activeTab === 'mission_control' && (
            <ViewFrame key="mission_control" className="overflow-hidden">
              {viewingMissionControlId ? (
                <MissionControlCenter
                  activeMissionId={viewingMissionControlId}
                  onBackToList={() => setViewingMissionControlId(null)}
                  onOpenInCode={(filePath, line) => {
                    setSelectedFile(filePath);
                    if (line !== undefined) setSelectedLine(line);
                    setActiveTab('files');
                  }}
                  onOpenArchitecture={() => {
                    setActiveTab('architecture');
                  }}
                />
              ) : (
                <MissionListView
                  selectedProjectId={projectContext?.project_id}
                  onSelectProject={(pId) => {
                    if (pId !== 'ALL') openProject(pId);
                  }}
                  onOpenMission={(mId, pId) => {
                    if (pId && pId !== projectContext?.project_id) {
                      openProject(pId);
                    }
                    openMission(mId);
                    setViewingMissionControlId(mId);
                  }}
                />
              )}
            </ViewFrame>
          )}

          {activeTab === 'planner' && (
            <ViewFrame key="planner" className="overflow-hidden">
              <MissionPlanner />
            </ViewFrame>
          )}

          {(activeTab === 'study' || activeTab === 'lectures') && (
            <ViewFrame key="study" className="h-full">
              <StudyContainer
                documents={studyDocuments}
                initialActiveDocumentId={activeBoard?.domain === 'study' ? activeBoard.documentId : undefined}
                onActiveDocumentChange={(docId) => {
                  if (docId && activeBoard?.domain === 'study' && activeBoard.documentId !== docId) {
                    openSpatialBoard('study', docId);
                  }
                }}
                notes={notes.map((n) => ({ filename: n }))}
                isRecording={isRecordingLecture}
                onStartRecording={startLectureRecording}
                onStopRecording={stopLectureRecording}
                onSaveNoteToObsidian={saveNote}
                onRefreshDocuments={listStudyDocuments}
                onUploadDocument={async (payload) => {
                  const candidateVideoUrl =
                    payload.video_url ||
                    (payload.source_type === 'VIDEO' &&
                    /^https?:\/\//i.test(payload.content_text || payload.filename || '')
                      ? (payload.content_text || payload.filename)
                      : undefined);
                  if (candidateVideoUrl) {
                    await ingestStudyVideoUrl(
                      candidateVideoUrl,
                      payload.title,
                      payload.subject,
                      payload.collection_id
                    );
                    return;
                  }
                  uploadStudyDocument(
                    payload.filename,
                    payload.title,
                    payload.subject,
                    payload.content_base64,
                    payload.content_text,
                    payload.source_type,
                    payload.file_path,
                    payload.import_token
                  );
                }}
                onTranslate={async (text, docId) => {
                  if (!docId) return text;
                  const res = await contextualAssist(docId, 'translate', text, { targetLanguage: 'pt-PT' });
                  return res?.translation || text;
                }}
                onExplain={async (text, level, docId) => {
                  if (!docId) return { literal: text, simple: text, context_importance: '' };
                  const res = await contextualAssist(docId, 'explain', text, { level });
                  return {
                    literal: res?.translation || text,
                    simple: res?.simple_explanation || '',
                    context_importance: res?.contextual_importance || '',
                  };
                }}
                onSummarizeSection={async (sectionId, docId) => {
                  if (!docId) return { main_idea: '', key_points: [], terms: [], doubts: [] };
                  const res = await contextualAssist(docId, 'summarize_section', '', { sectionId });
                  return {
                    main_idea: res?.main_idea || '',
                    key_points: res?.key_points || [],
                    terms: res?.terms || [],
                    doubts: res?.open_questions || [],
                  };
                }}
                onExplainMedia={async (mediaId, docId) => {
                  if (!docId) return '';
                  const res = await contextualAssist(docId, 'explain_figure', '', { mediaId });
                  return res?.media_explanation || res?.explanation || '';
                }}
                onAskPaper={async (query, docId) => {
                  if (!docId) return { answer: '', sources: [] };
                  return askStudyPaper(docId, query);
                }}
                onGetDocumentFile={async (docId) => {
                  return getStudyDocumentFile(docId);
                }}
                onGenerateCornell={generateStudyCornell}
                onDeleteDocument={deleteStudyDocument}
                activeStudyQuiz={activeStudyQuiz}
                studyQuizResult={studyQuizResult}
                onGenerateQuiz={generateStudyQuiz}
                onSubmitQuiz={submitStudyQuiz}
                onSearchRag={async (query, docId) => searchStudyRag(query, docId)}
                onReadNote={readNote}
                onGenerateSummary={(docId, mode, forceRegenerate) => generateStudySummary(docId, mode, Boolean(forceRegenerate))}
                onSynthesizeDocuments={synthesizeStudyDocuments}
                onSaveToVault={saveToStudyVault}
                collections={studyCollections}
                onRefreshCollections={listStudyCollections}
                onCreateCollection={createStudyCollection}
                onLinkFolder={linkStudyFolder}
                onUnlinkFolder={unlinkStudyFolder}
                onSyncFolder={syncStudyFolder}
                onAskCourse={askStudyCourse}
                onRetryDocument={retryStudyDocument}
                onCancelGeneration={cancelStudyGeneration}
                onGetEditorialPlan={getStudyEditorialPlan}
                onGenerateEditorialPlan={generateStudyEditorialPlan}
                onGetGeneratedDocumentStatus={getGeneratedStudyDocumentStatus}
                onGenerateStudyDocument={generateStudyDocument}
                onGetGeneratedDocumentFile={getGeneratedStudyDocumentFile}
                studyModesApi={studyModesApi}
                pipelineStage={studyPipelineStage}
                lastDocumentError={lastStudyDocumentError}
                externalNavigationTarget={studyNavigationTarget}
                readingNotesByDoc={studyReadingNotes}
                highlightsByDoc={studyHighlights}
                onRequestDocumentDetails={getStudyDocumentDetails}
                onAddReadingNote={addStudyReadingNote}
                onAddHighlight={addStudyHighlight}
                onStudyContextChange={updateActiveStudyContext}
                globalAssistantOpen={chatPanelOpen}
                onToggleGlobalAssistant={() => setChatPanelOpen(!chatPanelOpen)}
              />
            </ViewFrame>
          )}

          {activeTab === 'swarms' && (
            <ViewFrame key="swarms" className="h-full">
              <AgentSwarmView />
            </ViewFrame>
          )}

          {activeTab === 'proactive' && (
            <ViewFrame key="proactive" className="h-full">
              <ProactiveAgentsView />
            </ViewFrame>
          )}

          {activeTab === 'mcp' && (
            <ViewFrame key="mcp" className="h-full">
              <ConnectorsMcpView />
            </ViewFrame>
          )}

          {activeTab === 'computer' && (
            <ViewFrame key="computer" className="h-full">
              <ComputerAgentView />
            </ViewFrame>
          )}

          {activeTab === 'sentinel' && (
            <ViewFrame key="sentinel" className="h-full">
              <SentinelDashboard />
            </ViewFrame>
          )}

          {activeTab === 'workflows' && (
            <ViewFrame key="workflows" className="h-full">
              <WorkflowStudioView />
            </ViewFrame>
          )}
            </div>
            {!isConnected && (
              <div
                data-testid="workspace-offline-banner"
                className="flex shrink-0 items-center justify-between gap-2 border-t hairline bg-[#131110] px-4 py-1.5 text-[11px] text-[#ffd599]"
              >
                <div className="flex items-center gap-2 min-w-0">
                  <AlertCircle className="h-3.5 w-3.5 shrink-0 text-[#ff9f0a]" />
                  <span className="truncate">
                    Sem ligação ao runtime JARVIS ({systemStatus}). As operações remotas aguardam reconexão.
                  </span>
                </div>
              </div>
            )}
          </div>

          {showOuterAssistant && (
            <>
              <ResizableHandle
                direction="horizontal"
                reverse
                value={assistantWidth}
                min={300}
                max={640}
                onChange={setAssistantWidth}
                ariaLabel="Redimensionar assistente JARVIS"
              />
              <aside
                data-testid="contextual-jarvis-panel"
                style={{ width: assistantExpanded ? 680 : assistantWidth }}
                className="flex shrink-0 flex-col border-l border-slate-800/80 bg-[#080c12] transition-[width] duration-150"
              >
                <UnifiedAssistantPanel
                  contextSummary={assistantContextSummary}
                  selectedAgentId={selectedAgentId}
                  onSelectAgent={setSelectedAgentId}
                  onQuickPrompt={(prompt, preferredAgent) => handleSendContextualPrompt(prompt, preferredAgent)}
                  onClose={() => setChatPanelOpen(false)}
                  onExpandChange={setAssistantExpanded}
                />
              </aside>
            </>
          )}
        </div>
      </div>

      {/* Ollama Local AI Diagnostics Modal */}
      <Modal
        isOpen={ollamaModalOpen}
        onClose={() => setOllamaModalOpen(false)}
        title="Assistente IA Local (Ollama)"
        maxWidth="max-w-lg"
      >
        <OllamaOnboardingPanel
          onboarding={ollamaOnboarding}
          onClose={() => setOllamaModalOpen(false)}
        />
      </Modal>

      {/* Create Project Modal */}
      <Modal
        isOpen={createProjectModalOpen}
        onClose={() => setCreateProjectModalOpen(false)}
        title="Criar Novo Projeto"
        footer={(
          <>
            <button onClick={() => setCreateProjectModalOpen(false)} className={`${BUTTON_BASE} border-white/10 text-gray-400`}>Cancelar</button>
            <button
              onClick={() => {
                const rawId = newProjectId.trim() || newProjectName.trim();
                if (!rawId) return;
                const cleanId = rawId
                  .normalize('NFD')
                  .replace(/[\u0300-\u036f]/g, '')
                  .replace(/[^a-zA-Z0-9._-]/g, '-')
                  .replace(/-+/g, '-')
                  .replace(/^-|-$/g, '')
                  .toLowerCase();
                const displayName = newProjectName.trim() || rawId;
                if (cleanId) {
                  createProject(cleanId, displayName, newProjectTemplate);
                  setCreateProjectModalOpen(false);
                  setNewProjectId('');
                  setNewProjectName('');
                }
              }}
              disabled={!newProjectId.trim() && !newProjectName.trim()}
              className={`${BUTTON_BASE} border-cyan-300/30 bg-cyan-300/10 text-cyan-100 hover:bg-cyan-300/20`}
            >
              Criar Projeto
            </button>
          </>
        )}
      >
        <div className="space-y-3">
          <div>
            <label className="mb-1 block text-xs font-medium text-gray-300">Nome de exibição</label>
            <input
              value={newProjectName}
              onChange={(e) => {
                const name = e.target.value;
                setNewProjectName(name);
                if (!newProjectId || newProjectId === newProjectName.normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[^a-zA-Z0-9._-]/g, '-').toLowerCase()) {
                  setNewProjectId(
                    name
                      .normalize('NFD')
                      .replace(/[\u0300-\u036f]/g, '')
                      .replace(/[^a-zA-Z0-9._-]/g, '-')
                      .replace(/-+/g, '-')
                      .replace(/^-|-$/g, '')
                      .toLowerCase()
                  );
                }
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  const rawId = newProjectId.trim() || newProjectName.trim();
                  if (rawId) {
                    const cleanId = rawId.normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[^a-zA-Z0-9._-]/g, '-').replace(/-+/g, '-').replace(/^-|-$/g, '').toLowerCase();
                    const displayName = newProjectName.trim() || rawId;
                    if (cleanId) {
                      createProject(cleanId, displayName, newProjectTemplate);
                      setCreateProjectModalOpen(false);
                      setNewProjectId('');
                      setNewProjectName('');
                    }
                  }
                }
              }}
              placeholder="ex: Meu Novo App"
              className="h-9 w-full rounded-md border border-white/10 bg-black/40 px-3 text-xs text-gray-200 outline-none focus:border-cyan-300/40"
              autoFocus
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium text-gray-300">ID do projeto (diretório) *</label>
            <input
              value={newProjectId}
              onChange={(e) => setNewProjectId(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  const rawId = newProjectId.trim() || newProjectName.trim();
                  if (rawId) {
                    const cleanId = rawId.normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[^a-zA-Z0-9._-]/g, '-').replace(/-+/g, '-').replace(/^-|-$/g, '').toLowerCase();
                    const displayName = newProjectName.trim() || rawId;
                    if (cleanId) {
                      createProject(cleanId, displayName, newProjectTemplate);
                      setCreateProjectModalOpen(false);
                      setNewProjectId('');
                      setNewProjectName('');
                    }
                  }
                }
              }}
              placeholder="ex: meu-novo-app"
              className="h-9 w-full rounded-md border border-white/10 bg-black/40 px-3 text-xs text-gray-200 outline-none focus:border-cyan-300/40"
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium text-gray-300">Template inicial</label>
            <select
              value={newProjectTemplate}
              onChange={(e) => setNewProjectTemplate(e.target.value)}
              className="h-9 w-full rounded-md border border-white/10 bg-[#070a10] px-3 text-xs text-gray-200 outline-none focus:border-cyan-300/40"
            >
              <option value="web-app">Web App (HTML/CSS/JS + package.json)</option>
              <option value="blank">Projeto Limpo (README.md)</option>
            </select>
          </div>
        </div>
      </Modal>

      {/* Confirm Rollback Modal */}
      <Modal
        isOpen={confirmRollbackOpen}
        onClose={() => setConfirmRollbackOpen(false)}
        title="Confirmar Reversão"
        footer={(
          <>
            <button onClick={() => setConfirmRollbackOpen(false)} className={`${BUTTON_BASE} border-white/10 text-gray-400`}>Cancelar</button>
            <button
              onClick={() => {
                rollbackCodingSession();
                setConfirmRollbackOpen(false);
              }}
              className={`${BUTTON_BASE} border-rose-300/30 bg-rose-300/10 text-rose-100 hover:bg-rose-300/20`}
            >
              Reverter Alterações
            </button>
          </>
        )}
      >
        <p className="text-xs text-gray-300">Tem a certeza que pretende reverter apenas os ficheiros alterados por esta sessão de código?</p>
      </Modal>

      {/* Confirm Delete Project Modal */}
      {projectToDelete && (
        <Modal
          isOpen={Boolean(projectToDelete)}
          onClose={() => setProjectToDelete(null)}
          title="Eliminar Projeto"
          footer={(
            <>
              <button
                type="button"
                onClick={() => setProjectToDelete(null)}
                className={`${BUTTON_BASE} border-white/10 text-gray-400`}
              >
                Cancelar
              </button>
              <button
                type="button"
                onClick={() => {
                  deleteProject(projectToDelete.id);
                  setProjectToDelete(null);
                }}
                className={`${BUTTON_BASE} border-rose-500/30 bg-rose-500/20 text-rose-200 hover:bg-rose-500/30 font-semibold`}
              >
                Eliminar Projeto
              </button>
            </>
          )}
        >
          <div className="space-y-3 text-xs text-gray-300">
            <div className="flex items-center gap-3 text-rose-400">
              <div className="flex h-10 w-10 items-center justify-center rounded-full bg-rose-500/10 border border-rose-500/20 shrink-0">
                <Trash2 className="h-5 w-5" />
              </div>
              <div className="min-w-0 flex-1">
                <h4 className="text-sm font-semibold text-white">Eliminar Projeto Permanentemente</h4>
                <p className="text-xs text-rose-300/80 font-mono mt-0.5 truncate">{projectToDelete.name} ({projectToDelete.id})</p>
              </div>
            </div>
            <p className="leading-relaxed">
              Tem a certeza de que deseja eliminar o projeto <strong className="text-white">{projectToDelete.name}</strong>?
              Todos os ficheiros de código, histórico e tarefas associadas serão removidos do disco.
            </p>
          </div>
        </Modal>
      )}
    </div>
  );
};
