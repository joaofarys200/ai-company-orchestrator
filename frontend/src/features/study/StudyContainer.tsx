import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import {
  BookOpen,
  Bookmark,
  HelpCircle,
  Layers,
  Brain,
  Activity,
  Mic,
  ChevronDown,
  Search,
} from 'lucide-react';
import { StudyLandingView } from './StudyLandingView';
import { StudyLibraryView } from './StudyLibraryView';
import type { StudyReaderToolbarBridge } from './StudyReaderView';
import { StudyVideoReaderView } from './StudyVideoReaderView';

const StudyReaderView = React.lazy(() =>
  import('./StudyReaderView').then((module) => ({ default: module.StudyReaderView }))
);
import { StudySummaryView } from './StudySummaryView';
import { StudyNotesView } from './StudyNotesView';
import { StudyQuizView } from './StudyQuizView';
import { StudyFlashcardsView } from './StudyFlashcardsView';
import { StudyActiveRecallView } from './StudyActiveRecallView';
import { StudyAdaptiveHubView } from './StudyAdaptiveHubView';
import { StudyGeneratedDocumentView } from './StudyGeneratedDocumentView';
import { LecturesPanel } from '../lectures/LecturesPanel';
import {
  getCurrentSessionItem,
  isSessionAllItemsCompleted,
  resolveTabForSessionItem,
} from './dailyReviewSession';
import type {
  StudyDocument,
  StudyReadingNote,
  StudyHighlight,
  ExplanationLevel,
  SummaryMode,
  StudyQuiz,
  QuizEvaluationResult,
  CornellNotesData,
  StudyCollection,
  EditorialStudyPlan,
  EditorialPlanStatus,
  StudyDocumentGenerationStatus,
  StudyDocumentGenerationResult,
  StudyDocumentFilePayload,
  StudyModesBridge,
  StudySessionState,
} from './types';

import type {
  StudyNavigatePayload,
  StudyUiContextPayload,
} from '../../protocol/websocket';
import { useTransportSystem } from '../../transport';
import {
  basenameFromPath,
  inferContainerSourceType,
  readBrowserFileAsBase64,
} from './uploadHelpers';

export type StudyTab =
  | 'overview'
  | 'library'
  | 'reader'
  | 'generated_doc'
  | 'summary'
  | 'notes'
  | 'flashcards'
  | 'active_recall'
  | 'quiz'
  | 'adaptive'
  | 'lectures'
  | 'knowledge';

export interface StudyUploadPayload {
  filename: string;
  file_path?: string;
  import_token?: string;
  content_base64?: string;
  content_text?: string;
  video_url?: string;
  collection_id?: string;
  subject?: string;
  source_type?: string;
  title?: string;
}

interface StudyContainerProps {
  documents?: StudyDocument[];
  initialActiveDocumentId?: string;
  notes?: Array<{ filename: string; content?: string }>;
  isRecording?: boolean;
  onStartRecording?: () => void;
  onStopRecording?: () => void;
  onUploadDocument?: (payload: StudyUploadPayload) => Promise<void> | void;
  onTranslate?: (text: string, docId?: string) => Promise<string>;
  onExplain?: (
    text: string,
    level: ExplanationLevel,
    docId?: string
  ) => Promise<{ literal: string; simple: string; context_importance: string }>;
  onSummarizeSection?: (sectionId: string, docId?: string) => Promise<{
    main_idea: string;
    key_points: string[];
    terms: string[];
    doubts: string[];
  }>;
  onExplainMedia?: (mediaId: string, docId?: string) => Promise<string>;
  onAskPaper?: (query: string, docId?: string) => Promise<{ answer: string; sources: string[] }>;
  onGetDocumentFile?: (docId: string) => Promise<{ contentBase64?: string; filename?: string; error?: string }>;
  onGenerateSummary?: (documentId: string, mode: SummaryMode, forceRegenerate?: boolean) => Promise<any>;
  onCancelGeneration?: (documentId: string) => void;
  pipelineStage?: string;
  lastDocumentError?: { filename: string; error: string; ts: number } | null;
  onSynthesizeDocuments?: (documentIds: string[]) => Promise<{
    common_points: string[];
    differences: string[];
    shared_concepts: string[];
    contradictions: string[];
    idea_evolution: string[];
  }>;
  onSaveToVault?: (data: {
    title: string;
    markdown_content: string;
    source_document_ids: string[];
    source_hash: string;
  }) => Promise<boolean>;
  activeStudyQuiz?: StudyQuiz | null;
  studyQuizResult?: QuizEvaluationResult | null;
  onGenerateQuiz?: (documentId: string, count: number) => Promise<StudyQuiz>;
  onSubmitQuiz?: (
    quizId: string,
    answers: Record<string, number | string>,
    transferAnswer: string
  ) => Promise<QuizEvaluationResult>;
  onReviewFlashcard?: (cardId: string, rating: 'Again' | 'Hard' | 'Good' | 'Easy') => void;
  onPrepareForExam?: (documentId: string) => Promise<void>;
  onGenerateCornell?: (documentId: string) => Promise<CornellNotesData>;
  onSearchRag?: (query: string, docId?: string) => Promise<Array<{ text: string; source: string; score?: number; title?: string }>>;
  onReadNote?: (filename: string) => Promise<string>;
  onSaveNoteToObsidian?: (filename: string, content: string) => void;
  onRefreshDocuments?: () => void;
  onDeleteDocument?: (docId: string) => Promise<boolean> | void;
  collections?: StudyCollection[];
  onRefreshCollections?: () => void;
  onCreateCollection?: (name: string, subject?: string) => Promise<any> | void;
  onLinkFolder?: (collectionId: string, folderPath: string, syncEnabled?: boolean, recursive?: boolean) => Promise<any>;
  onUnlinkFolder?: (collectionId: string, folderPath: string, removeMaterials?: boolean) => Promise<any>;
  onSyncFolder?: (collectionId: string, folderPath?: string) => Promise<any>;
  onAskCourse?: (collectionId: string, question: string) => Promise<{ answer: string; citations: string[]; sources: string[] }>;
  onRetryDocument?: (documentId: string) => Promise<any>;
  onGetEditorialPlan?: (documentId: string) => Promise<{
    plan: EditorialStudyPlan | null;
    plan_status: EditorialPlanStatus | null;
  }>;
  onGenerateEditorialPlan?: (
    documentId: string,
    forceRecompute?: boolean,
    autoGenerateDossier?: boolean
  ) => Promise<{
    plan: EditorialStudyPlan | null;
    plan_status: EditorialPlanStatus | null;
  }>;
  onGetGeneratedDocumentStatus?: (documentId: string) => Promise<StudyDocumentGenerationStatus | null>;
  onGenerateStudyDocument?: (
    documentId: string,
    options?: {
      forceRecompute?: boolean;
      autoGeneratePlan?: boolean;
      designProfileId?: string;
      exportDocx?: boolean;
    }
  ) => Promise<{
    result: StudyDocumentGenerationResult | null;
    status: StudyDocumentGenerationStatus | null;
  }>;
  onGetGeneratedDocumentFile?: (
    documentId: string,
    format?: 'pdf' | 'docx',
    version?: number
  ) => Promise<StudyDocumentFilePayload | null>;
  studyModesApi?: StudyModesBridge;
  externalNavigationTarget?: (StudyNavigatePayload & { nonce?: number }) | null;
  onStudyContextChange?: (ctx: StudyUiContextPayload) => void;
  onActiveDocumentChange?: (docId: string | null) => void;
  onActiveTabChange?: (tab: StudyTab) => void;
  readingNotesByDoc?: Record<string, StudyReadingNote[]>;
  highlightsByDoc?: Record<string, StudyHighlight[]>;
  onRequestDocumentDetails?: (docId: string) => void;
  onAddReadingNote?: (docId: string, page: number, note: string, selection?: string, sectionId?: string) => void;
  onAddHighlight?: (docId: string, page: number, selectedText: string, context?: string, color?: string) => void;
  globalAssistantOpen?: boolean;
  onToggleGlobalAssistant?: () => void;
}

export const StudyContainer: React.FC<StudyContainerProps> = ({
  documents: initialDocuments = [],
  initialActiveDocumentId,
  notes: _notes = [],
  isRecording = false,
  activeStudyQuiz,
  studyQuizResult,
  onStartRecording,
  onStopRecording,
  onUploadDocument,
  onTranslate,
  onExplain,
  onSummarizeSection,
  onExplainMedia,
  onAskPaper,
  onGenerateSummary,
  onCancelGeneration,
  pipelineStage,
  lastDocumentError,
  onSynthesizeDocuments,
  onSaveToVault,
  onGenerateQuiz,
  onSubmitQuiz,
  onReviewFlashcard,
  onPrepareForExam,
  onGenerateCornell,
  onSearchRag,
  onReadNote: _onReadNote,
  onSaveNoteToObsidian: _onSaveNoteToObsidian,
  onRefreshDocuments,
  onGetDocumentFile,
  onDeleteDocument,
  collections = [],
  onRefreshCollections,
  onCreateCollection,
  onLinkFolder,
  onUnlinkFolder,
  onSyncFolder,
  onAskCourse,
  onRetryDocument,
  onGetEditorialPlan,
  onGenerateEditorialPlan,
  onGetGeneratedDocumentStatus,
  onGenerateStudyDocument,
  onGetGeneratedDocumentFile,
  studyModesApi,
  externalNavigationTarget,
  onStudyContextChange,
  onActiveDocumentChange,
  onActiveTabChange,
  readingNotesByDoc,
  highlightsByDoc,
  onRequestDocumentDetails,
  onAddReadingNote,
  onAddHighlight,
  globalAssistantOpen = false,
  onToggleGlobalAssistant,
}) => {
  const transportSystem = useTransportSystem();
  // Navigation — PDF/Video-first when an active or initial document exists, otherwise Library
  const [activeTab, setActiveTab] = useState<StudyTab>(
    initialActiveDocumentId || initialDocuments.length > 0 ? 'reader' : 'library'
  );
  const [readerBridge, setReaderBridge] = useState<StudyReaderToolbarBridge | null>(null);
  const [practiceMenuOpen, setPracticeMenuOpen] = useState<boolean>(false);
  const practiceMenuRef = useRef<HTMLDivElement | null>(null);
  const [ragQuickQuery, setRagQuickQuery] = useState<string>('');
  const [ragQuickResults, setRagQuickResults] = useState<Array<{ text: string; source: string; score?: number; title?: string }>>([]);
  const [ragSearching, setRagSearching] = useState<boolean>(false);
  const [topicFilterHint, setTopicFilterHint] = useState<string>('');
  const [activeDailySession, setActiveDailySession] = useState<StudySessionState | null>(null);
  const [documents, setDocuments] = useState<StudyDocument[]>(initialDocuments);
  const [activeDocumentId, setActiveDocumentId] = useState<string | null>(
    initialActiveDocumentId || (initialDocuments[0]?.document_id ?? null)
  );
  const prevInitialDocIdRef = React.useRef<string | undefined>(initialActiveDocumentId);

  useEffect(() => {
    if (!practiceMenuOpen) return;
    const handleOutside = (event: MouseEvent) => {
      if (practiceMenuRef.current && !practiceMenuRef.current.contains(event.target as Node)) {
        setPracticeMenuOpen(false);
      }
    };
    window.addEventListener('mousedown', handleOutside);
    return () => window.removeEventListener('mousedown', handleOutside);
  }, [practiceMenuOpen]);

  useEffect(() => {
    if (activeDocumentId && onRequestDocumentDetails) {
      onRequestDocumentDetails(activeDocumentId);
    }
  }, [activeDocumentId, onRequestDocumentDetails]);

  useEffect(() => {
    if (
      initialActiveDocumentId &&
      initialActiveDocumentId !== prevInitialDocIdRef.current
    ) {
      prevInitialDocIdRef.current = initialActiveDocumentId;
      setActiveDocumentId(initialActiveDocumentId);
    }
  }, [initialActiveDocumentId]);

  useEffect(() => {
    onActiveDocumentChange?.(activeDocumentId);
  }, [activeDocumentId, onActiveDocumentChange]);

  useEffect(() => {
    onActiveTabChange?.(activeTab);
  }, [activeTab, onActiveTabChange]);

  // Reset active mixed daily session when switching document
  useEffect(() => {
    setActiveDailySession((prev) =>
      prev && prev.document_id === activeDocumentId ? prev : null
    );
  }, [activeDocumentId]);

  const handleStartOrResumeDailySession = useCallback((session: StudySessionState) => {
    setActiveDailySession(session);
    const curItem = getCurrentSessionItem(session);
    const targetTab = resolveTabForSessionItem(curItem, session.mode);
    setTopicFilterHint('');
    setActiveTab(targetTab);
  }, []);

  const handleDailySessionUpdated = useCallback(
    async (session: StudySessionState, options?: { navigateNext?: boolean }) => {
      const shouldNavigate = options?.navigateNext !== false;
      if (isSessionAllItemsCompleted(session) && shouldNavigate) {
        if (studyModesApi && session.status !== 'COMPLETED') {
          await studyModesApi.completeSession(session.session_id);
        }
        setActiveDailySession(null);
        setActiveTab('adaptive');
        return;
      }
      setActiveDailySession(session);
      if (shouldNavigate) {
        const nextItem = getCurrentSessionItem(session);
        const targetTab = resolveTabForSessionItem(nextItem, session.mode);
        setTopicFilterHint('');
        setActiveTab(targetTab);
      }
    },
    [studyModesApi]
  );

  const handlePauseDailySession = useCallback(
    async (draft?: { itemId: string; response: string }) => {
      if (!activeDailySession || !studyModesApi) return;
      if (draft?.itemId && draft.response.trim()) {
        await studyModesApi.updateSession(activeDailySession.session_id, {
          item_id: draft.itemId,
          partial_response: draft.response,
          mark_completed: false,
        });
      }
      await studyModesApi.pauseSession(activeDailySession.session_id);
      setActiveDailySession(null);
      setActiveTab('adaptive');
    },
    [activeDailySession, studyModesApi]
  );

  const handleCompleteDailySession = useCallback(async () => {
    if (!activeDailySession || !studyModesApi) return;
    await studyModesApi.completeSession(activeDailySession.session_id);
    setActiveDailySession(null);
    setActiveTab('adaptive');
  }, [activeDailySession, studyModesApi]);

  // Upload progress state
  const [isUploading, setIsUploading] = useState<boolean>(false);
  const [uploadStatus, setUploadStatus] = useState<string>('');
  const uploadTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (uploadTimeoutRef.current) {
        clearTimeout(uploadTimeoutRef.current);
      }
    };
  }, []);

  // Report light active study context to JARVIS chat orchestration
  useEffect(() => {
    if (!onStudyContextChange) return;
    onStudyContextChange({
      document_id: activeDocumentId,
      tab: activeTab,
      session_id: activeDailySession?.session_id || null,
    });
  }, [activeDocumentId, activeTab, activeDailySession?.session_id, onStudyContextChange]);

  // Apply external validated deep-link navigation from JARVIS conversation
  const lastHandledNavNonceRef = React.useRef<number | undefined>(undefined);
  const retriedNavNonceRef = React.useRef<number | undefined>(undefined);
  useEffect(() => {
    if (!externalNavigationTarget) return;
    const navNonce = externalNavigationTarget.nonce;
    if (navNonce !== undefined && lastHandledNavNonceRef.current === navNonce) return;

    const validTabs = new Set<StudyTab>([
      'overview',
      'library',
      'reader',
      'generated_doc',
      'summary',
      'notes',
      'flashcards',
      'active_recall',
      'quiz',
      'adaptive',
      'lectures',
      'knowledge',
    ]);
    const rawRequested = externalNavigationTarget.tab === 'home' ? 'overview' : externalNavigationTarget.tab;
    const requestedTab: StudyTab = validTabs.has(rawRequested as StudyTab)
      ? (rawRequested as StudyTab)
      : 'overview';

    const targetDocId = externalNavigationTarget.document_id;
    if (targetDocId) {
      const exists = documents.some((d) => d.document_id === targetDocId);
      if (exists) {
        setActiveDocumentId(targetDocId);
      } else {
        setTopicFilterHint('');
        setActiveTab('library');
        if (retriedNavNonceRef.current !== navNonce) {
          retriedNavNonceRef.current = navNonce;
          onRefreshDocuments?.();
          return;
        }
        lastHandledNavNonceRef.current = navNonce;
        return;
      }
    }
    lastHandledNavNonceRef.current = navNonce;

    if (externalNavigationTarget.topic) {
      setTopicFilterHint(externalNavigationTarget.topic);
    } else {
      setTopicFilterHint('');
    }

    if (externalNavigationTarget.session_id && studyModesApi && targetDocId) {
      let cancelled = false;
      studyModesApi
        .listSessions(targetDocId)
        .then((res) => {
          if (cancelled) return;
          const sessions = Array.isArray(res) ? res : [];
          const found = sessions.find(
            (s) => s.session_id === externalNavigationTarget.session_id
          );
          if (found) {
            handleStartOrResumeDailySession(found);
            return;
          }
          setActiveTab(requestedTab);
        })
        .catch(() => {
          if (!cancelled) setActiveTab(requestedTab);
        });
      return () => {
        cancelled = true;
      };
    }

    setActiveTab(requestedTab);
  }, [
    externalNavigationTarget,
    documents,
    studyModesApi,
    onRefreshDocuments,
    handleStartOrResumeDailySession,
  ]);

  // Synced documents prop
  useEffect(() => {
    if (initialDocuments) {
      setDocuments(initialDocuments);
      setActiveDocumentId((current) => current || initialDocuments[0]?.document_id || null);
      if (uploadTimeoutRef.current) {
        clearTimeout(uploadTimeoutRef.current);
        uploadTimeoutRef.current = null;
      }
      setIsUploading(false);
      setUploadStatus('');
    }
  }, [initialDocuments]);

  useEffect(() => {
    if (!lastDocumentError) return;
    if (uploadTimeoutRef.current) {
      clearTimeout(uploadTimeoutRef.current);
      uploadTimeoutRef.current = null;
    }
    setIsUploading(false);
    setUploadStatus(
      `Erro: ${lastDocumentError.error || `Falha ao processar ${lastDocumentError.filename}`}`
    );
  }, [lastDocumentError]);

  // Reading Notes & Highlights state (persisted backend records + optimistic local additions)
  const [localReadingNotes, setLocalReadingNotes] = useState<StudyReadingNote[]>([]);
  const [localHighlights, setLocalHighlights] = useState<StudyHighlight[]>([]);

  const readingNotes = useMemo(() => {
    const persisted = activeDocumentId ? readingNotesByDoc?.[activeDocumentId] ?? [] : [];
    const seen = new Set(persisted.map((n) => `${n.page}:${n.note}`));
    const extras = localReadingNotes.filter(
      (n) => (!activeDocumentId || n.document_id === activeDocumentId) && !seen.has(`${n.page}:${n.note}`)
    );
    return [...persisted, ...extras];
  }, [activeDocumentId, localReadingNotes, readingNotesByDoc]);

  const highlights = useMemo(() => {
    const persisted = activeDocumentId ? highlightsByDoc?.[activeDocumentId] ?? [] : [];
    const seen = new Set(persisted.map((h) => `${h.page}:${h.selected_text}`));
    const extras = localHighlights.filter(
      (h) => (!activeDocumentId || h.document_id === activeDocumentId) && !seen.has(`${h.page}:${h.selected_text}`)
    );
    return [...persisted, ...extras];
  }, [activeDocumentId, highlightsByDoc, localHighlights]);

  // Find active document
  const activeDocument = documents.find((d) => d.document_id === activeDocumentId) || null;

  // Handler: Select Document from Library
  const handleSelectDocument = useCallback((doc: StudyDocument) => {
    setActiveDocumentId(doc.document_id);
    setActiveTab('reader');
  }, []);

  const handleDeleteDocument = useCallback(
    async (docId: string) => {
      if (activeDocumentId === docId) {
        setActiveDocumentId(null);
        setActiveTab('library');
      }
      setDocuments((prev) => prev.filter((d) => d.document_id !== docId));
      if (onDeleteDocument) {
        await onDeleteDocument(docId);
      }
    },
    [activeDocumentId, onDeleteDocument]
  );

  // Handler: Update progress (stabilized with no-op check to prevent infinite re-renders)
  const handleUpdateProgress = useCallback((page: number, section: string, percent: number) => {
    setActiveDocumentId((currentDocId) => {
      if (!currentDocId) return currentDocId;
      setDocuments((prev) => {
        const target = prev.find((d) => d.document_id === currentDocId);
        if (
          target &&
          target.reading_progress?.current_page === page &&
          target.reading_progress?.current_section === section &&
          target.reading_progress?.progress_percent === percent
        ) {
          return prev;
        }
        return prev.map((d) => {
          if (d.document_id === currentDocId) {
            return {
              ...d,
              reading_progress: {
                ...d.reading_progress,
                current_page: page,
                current_section: section,
                progress_percent: percent,
                last_read_at: new Date().toISOString(),
              },
            };
          }
          return d;
        });
      });
      return currentDocId;
    });
  }, []);

  // Handler: Save Highlight
  const handleSaveHighlight = (page: number, text: string, color?: string) => {
    if (!activeDocumentId) return;
    const newHighlight: StudyHighlight = {
      highlight_id: `hl-${Date.now()}`,
      document_id: activeDocumentId,
      page,
      selected_text: text,
      color: color || '#fef08a',
      created_at: new Date().toISOString().replace('T', ' ').slice(0, 19),
    };
    setLocalHighlights((prev) => [newHighlight, ...prev]);
    onAddHighlight?.(activeDocumentId, page, text, undefined, color);
  };

  // Handler: Save Note
  const handleSaveNote = (page: number, text: string, note: string) => {
    if (!activeDocumentId) return;
    const newNote: StudyReadingNote = {
      note_id: `note-${Date.now()}`,
      document_id: activeDocumentId,
      page,
      selection: text,
      note,
      created_at: new Date().toISOString().replace('T', ' ').slice(0, 19),
    };
    setLocalReadingNotes((prev) => [newNote, ...prev]);
    onAddReadingNote?.(activeDocumentId, page, note, text);
  };

  // Handler: Delete Note
  const handleDeleteNote = (noteId: string) => {
    setLocalReadingNotes((prev) => prev.filter((n) => n.note_id !== noteId));
  };

  const handleDropUploadFiles = useCallback(
    async (fileList: FileList) => {
      if (!onUploadDocument || !fileList?.length) return;
      for (const file of Array.from(fileList)) {
        const nativePath = transportSystem.getPathForFile(file);
        const inferredType = inferContainerSourceType(file.name);
        setIsUploading(true);
        setUploadStatus(`A processar ${file.name}...`);
        if (nativePath && transportSystem.isNativeDesktop() && transportSystem.stageDroppedStudyDocument) {
          try {
            const staged = await transportSystem.stageDroppedStudyDocument(nativePath);
            await onUploadDocument({
              filename: staged.filename,
              import_token: staged.import_token,
              subject: 'Estudos',
              source_type: staged.source_type || inferredType,
            });
          } catch (err) {
            setIsUploading(false);
            setUploadStatus(`Erro: ${err instanceof Error ? err.message : String(err)}`);
            return;
          }
        } else if (nativePath) {
          await onUploadDocument({
            filename: file.name,
            file_path: nativePath,
            subject: 'Estudos',
            source_type: inferredType,
          });
        } else {
          const base64 = await readBrowserFileAsBase64(file);
          await onUploadDocument({
            filename: file.name,
            content_base64: base64,
            subject: 'Estudos',
            source_type: inferredType,
          });
        }
      }
      setActiveTab('library');
    },
    [onUploadDocument, transportSystem]
  );

  // Tauri native OS file-drop handler when viewing the Study Overview dropzone
  useEffect(() => {
    if (activeTab !== 'overview' || !onUploadDocument || !transportSystem.onFileDrop) {
      return;
    }
    return transportSystem.onFileDrop((paths) => {
      void (async () => {
        for (const filePath of paths) {
          const filename = basenameFromPath(filePath);
          setIsUploading(true);
          setUploadStatus(`A processar ${filename}...`);
          if (transportSystem.isNativeDesktop() && transportSystem.stageDroppedStudyDocument) {
            try {
              const staged = await transportSystem.stageDroppedStudyDocument(filePath);
              await onUploadDocument({
                filename: staged.filename,
                import_token: staged.import_token,
                subject: 'Estudos',
                source_type: staged.source_type || inferContainerSourceType(staged.filename),
              });
            } catch (err) {
              setIsUploading(false);
              setUploadStatus(`Erro: ${err instanceof Error ? err.message : String(err)}`);
              setActiveTab('library');
              return;
            }
          } else {
            await onUploadDocument({
              filename,
              file_path: filePath,
              subject: 'Estudos',
              source_type: inferContainerSourceType(filename),
            });
          }
        }
        setActiveTab('library');
      })();
    });
  }, [activeTab, onUploadDocument, transportSystem]);

  // Handler: Stabilized document file fetcher
  const handleGetDocumentFile = useCallback(() => {
    if (onGetDocumentFile && activeDocumentId) {
      return onGetDocumentFile(activeDocumentId);
    }
    return Promise.resolve({ error: 'Nenhum documento ativo' });
  }, [onGetDocumentFile, activeDocumentId]);

  const isPracticeTabActive =
    activeTab === 'notes' ||
    activeTab === 'flashcards' ||
    activeTab === 'active_recall' ||
    activeTab === 'quiz' ||
    activeTab === 'adaptive' ||
    activeTab === 'lectures';

  const practiceTabLabel: Record<string, string> = {
    notes: 'Notas Cornell',
    flashcards: 'Flashcards',
    active_recall: 'Recordação',
    quiz: 'Avaliações',
    adaptive: 'Progresso',
    lectures: 'Gravar Aula',
  };

  return (
    <div className="flex h-full flex-col overflow-hidden bg-[#090a0d] text-[#f5f5f7]">
      {/* ============================================================ */}
      {/* SINGLE 52px UNIFIED APPLE FROSTED STUDY TOOLBAR              */}
      {/* ============================================================ */}
      <header
        data-testid="study-unified-header"
        className="relative z-30 flex h-[52px] shrink-0 items-center justify-between gap-3 glass-bar border-b px-4"
      >
        {/* Left: Document Switcher + Inline PDF Pagination & Zoom */}
        <div className="flex items-center gap-2 min-w-0">
          {documents.length > 0 ? (
            <div className="flex items-center gap-2 rounded-lg bg-white/[0.055] border border-white/[0.08] px-2.5 py-1 max-w-[300px] min-w-0">
              <span className="text-[#e2a878] text-[10px] font-semibold px-1.5 py-0.5 rounded bg-[#e2a878]/15 shrink-0">
                {String(activeDocument?.source_type || 'PDF').slice(0, 5)}
              </span>
              <select
                aria-label="Selecionar documento de estudo ativo"
                data-testid="study-document-switcher"
                value={activeDocumentId || ''}
                onChange={(e) => {
                  const nextId = e.target.value;
                  if (nextId) {
                    setActiveDocumentId(nextId);
                    if (activeTab === 'library' || activeTab === 'overview') {
                      setActiveTab('reader');
                    }
                  }
                }}
                className="min-w-0 flex-1 bg-transparent text-[12.5px] font-medium text-[#f5f5f7] outline-none cursor-pointer truncate [&>option]:bg-[#111318] [&>option]:text-[#f5f5f7]"
              >
                {documents.map((doc) => (
                  <option key={doc.document_id} value={doc.document_id}>
                    {doc.title}
                  </option>
                ))}
              </select>
            </div>
          ) : (
            <span className="text-[12.5px] font-medium text-[#8e8e93]">Biblioteca vazia</span>
          )}

          {activeTab === 'reader' && readerBridge && (
            <div
              data-testid="study-pdf-inline-controls"
              className="hidden lg:flex items-center gap-1 px-2 py-1 rounded-lg bg-white/[0.04] border border-white/[0.06] text-[11.5px] text-[#aeaeb2] font-mono shrink-0"
            >
              <button
                type="button"
                onClick={readerBridge.onPrevPage}
                disabled={readerBridge.currentPage <= 1}
                className="px-1 text-[#aeaeb2] hover:text-white disabled:opacity-30 cursor-pointer"
                title="Página anterior"
              >
                ‹
              </button>
              <span className="text-[#f5f5f7]">{readerBridge.currentPage}</span>
              <span className="text-[#636366]">/ {readerBridge.numPages}</span>
              <button
                type="button"
                onClick={readerBridge.onNextPage}
                disabled={readerBridge.currentPage >= readerBridge.numPages}
                className="px-1 text-[#aeaeb2] hover:text-white disabled:opacity-30 cursor-pointer"
                title="Página seguinte"
              >
                ›
              </button>
              <span className="mx-1 text-white/15">|</span>
              <button
                type="button"
                onClick={readerBridge.onZoomOut}
                className="px-0.5 hover:text-white cursor-pointer"
                title="Diminuir zoom"
              >
                −
              </button>
              <button
                type="button"
                onClick={readerBridge.onZoomReset}
                className="px-1 text-[#d1d1d6] hover:text-white cursor-pointer"
                title="Repor zoom 100%"
              >
                {readerBridge.zoomPercent}%
              </button>
              <button
                type="button"
                onClick={readerBridge.onZoomIn}
                className="px-0.5 hover:text-white cursor-pointer"
                title="Aumentar zoom"
              >
                +
              </button>
            </div>
          )}
        </div>

        {/* Center: Apple Segmented Study Modes */}
        <nav aria-label="Navegação do módulo de estudo" className="segmented">
          <button
            id="study-nav-library-btn"
            type="button"
            onClick={() => {
              setActiveTab('library');
              if (onRefreshDocuments) onRefreshDocuments();
            }}
            className={`seg-item ${activeTab === 'library' || activeTab === 'overview' ? 'active' : ''}`}
          >
            Biblioteca
          </button>

          <button
            id="study-nav-reader-btn"
            type="button"
            onClick={() => setActiveTab('reader')}
            className={`seg-item ${activeTab === 'reader' ? 'active' : ''}`}
          >
            Leitura
          </button>

          <button
            id="study-nav-generated-doc-btn"
            type="button"
            onClick={() => setActiveTab('generated_doc')}
            className={`seg-item ${activeTab === 'generated_doc' ? 'active' : ''}`}
            title="Compor documento de estudo aprofundado com IA"
          >
            Documento IA
          </button>

          <button
            id="study-nav-summary-btn"
            type="button"
            onClick={() => setActiveTab('summary')}
            className={`seg-item ${activeTab === 'summary' ? 'active' : ''}`}
          >
            Síntese
          </button>

          {/* Purpose-Grouped Practice Menu */}
          <div className="relative" ref={practiceMenuRef}>
            <button
              id="study-nav-practice-btn"
              data-testid="study-nav-practice-btn"
              type="button"
              onClick={() => setPracticeMenuOpen((v) => !v)}
              aria-expanded={practiceMenuOpen}
              className={`seg-item inline-flex items-center gap-1 ${isPracticeTabActive ? 'active' : ''}`}
            >
              <span>{isPracticeTabActive ? practiceTabLabel[activeTab] || 'Praticar' : 'Praticar'}</span>
              <ChevronDown className="h-3 w-3 opacity-70" />
            </button>

            {practiceMenuOpen && (
              <div
                data-testid="study-practice-dropdown"
                className="absolute right-0 top-full mt-2 w-60 rounded-xl border border-white/[0.11] bg-[#14161c] p-2 shadow-2xl z-40"
              >
                <div className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wider text-[#636366]">
                  Estudar
                </div>
                <button
                  id="study-nav-notes-btn"
                  type="button"
                  onClick={() => {
                    setActiveTab('notes');
                    setPracticeMenuOpen(false);
                  }}
                  className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition cursor-pointer ${
                    activeTab === 'notes' ? 'bg-[#e2a878]/15 text-[#f9e1cb] font-semibold' : 'text-[#d1d1d6] hover:bg-white/[0.06]'
                  }`}
                >
                  <Bookmark className="h-3.5 w-3.5 text-[#e2a878]" />
                  <span>Notas Cornell</span>
                </button>
                <button
                  id="study-nav-flashcards-btn"
                  type="button"
                  onClick={() => {
                    setTopicFilterHint('');
                    setActiveTab('flashcards');
                    setPracticeMenuOpen(false);
                  }}
                  className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition cursor-pointer ${
                    activeTab === 'flashcards' ? 'bg-[#e2a878]/15 text-[#f9e1cb] font-semibold' : 'text-[#d1d1d6] hover:bg-white/[0.06]'
                  }`}
                >
                  <Layers className="h-3.5 w-3.5 text-[#e2a878]" />
                  <span>Flashcards</span>
                </button>
                <button
                  id="study-nav-recall-btn"
                  type="button"
                  onClick={() => {
                    setActiveTab('active_recall');
                    setPracticeMenuOpen(false);
                  }}
                  className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition cursor-pointer ${
                    activeTab === 'active_recall' ? 'bg-[#e2a878]/15 text-[#f9e1cb] font-semibold' : 'text-[#d1d1d6] hover:bg-white/[0.06]'
                  }`}
                >
                  <Brain className="h-3.5 w-3.5 text-[#e2a878]" />
                  <span>Recordação Ativa</span>
                </button>

                <div className="my-1.5 border-t hairline" />
                <div className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wider text-[#636366]">
                  Avaliar
                </div>
                <button
                  id="study-nav-quiz-btn"
                  type="button"
                  onClick={() => {
                    setTopicFilterHint('');
                    setActiveTab('quiz');
                    setPracticeMenuOpen(false);
                  }}
                  className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition cursor-pointer ${
                    activeTab === 'quiz' ? 'bg-[#e2a878]/15 text-[#f9e1cb] font-semibold' : 'text-[#d1d1d6] hover:bg-white/[0.06]'
                  }`}
                >
                  <HelpCircle className="h-3.5 w-3.5 text-[#ff9f0a]" />
                  <span>Avaliações & Quizzes</span>
                </button>
                <button
                  id="study-nav-adaptive-btn"
                  type="button"
                  onClick={() => {
                    setActiveTab('adaptive');
                    setPracticeMenuOpen(false);
                  }}
                  className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition cursor-pointer ${
                    activeTab === 'adaptive' ? 'bg-[#e2a878]/15 text-[#f9e1cb] font-semibold' : 'text-[#d1d1d6] hover:bg-white/[0.06]'
                  }`}
                >
                  <Activity className="h-3.5 w-3.5 text-[#30d158]" />
                  <span>Progresso & Plano Diário</span>
                </button>

                <div className="my-1.5 border-t hairline" />
                <div className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wider text-[#636366]">
                  Criar & Registar
                </div>
                <button
                  id="study-nav-lectures-btn"
                  type="button"
                  onClick={() => {
                    setActiveTab('lectures');
                    setPracticeMenuOpen(false);
                  }}
                  className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition cursor-pointer ${
                    activeTab === 'lectures' ? 'bg-[#e2a878]/15 text-[#f9e1cb] font-semibold' : 'text-[#d1d1d6] hover:bg-white/[0.06]'
                  }`}
                >
                  <Mic className="h-3.5 w-3.5 text-[#ff453a]" />
                  <span>Gravar Aula & Lição</span>
                </button>
              </div>
            )}
          </div>
        </nav>

        {/* Right: + PDF / Aula + Single Contextual Assistant Toggle */}
        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={() => {
              setActiveTab('library');
              if (onRefreshDocuments) onRefreshDocuments();
            }}
            className="px-2.5 py-1.5 rounded-lg bg-white/[0.05] border border-white/[0.08] text-[12px] text-[#d1d1d6] hover:text-white hover:bg-white/[0.09] transition cursor-pointer whitespace-nowrap"
          >
            + PDF / Aula
          </button>
          <button
            type="button"
            data-testid="study-assistant-toggle"
            onClick={() => {
              if (activeTab === 'reader' && readerBridge) {
                readerBridge.onToggleAssistant();
              } else {
                onToggleGlobalAssistant?.();
              }
            }}
            className={`px-2.5 py-1.5 rounded-lg border text-[12px] font-medium transition cursor-pointer whitespace-nowrap ${
              (activeTab === 'reader' && readerBridge ? readerBridge.assistantOpen : globalAssistantOpen)
                ? 'bg-[#e2a878]/15 border-[#e2a878]/32 text-[#f8dec7]'
                : 'bg-white/[0.05] border-white/[0.08] text-[#d1d1d6] hover:text-white'
            }`}
          >
            Assistente
          </button>
        </div>
      </header>

      {/* ============================================================ */}
      {/* ACTIVE TAB VIEWPORT                                          */}
      {/* ============================================================ */}
      <main className="flex-1 overflow-hidden min-h-0">
        {activeTab === 'overview' && (
          <StudyLandingView
            documents={documents}
            collections={collections}
            activeDocument={activeDocument}
            onSelectDocument={(doc, targetTab) => {
              setActiveDocumentId(doc.document_id);
              setActiveTab(targetTab || 'reader');
            }}
            onNavigateTab={(tab) => setActiveTab(tab)}
            onDropFiles={handleDropUploadFiles}
          />
        )}

        {activeTab === 'library' && (
          <StudyLibraryView
            documents={documents}
            onOpenDocument={(docId, initialTab) => {
              const doc = documents.find((d) => d.document_id === docId);
              if (doc) handleSelectDocument(doc);
              if (initialTab) setActiveTab(initialTab);
            }}
            onUpload={async (payload) => {
              if (uploadTimeoutRef.current) {
                clearTimeout(uploadTimeoutRef.current);
                uploadTimeoutRef.current = null;
              }
              setIsUploading(true);
              setUploadStatus(`A processar ${payload.filename}...`);
              if (onUploadDocument) {
                try {
                  await onUploadDocument(payload);
                } catch (err: any) {
                  setIsUploading(false);
                  setUploadStatus(`Erro: ${err?.message || 'Falha ao processar'}`);
                  return;
                }
              }
              // Timeout de segurança: resetar estado de upload se não houver resposta em 300s
              uploadTimeoutRef.current = setTimeout(() => {
                setIsUploading((prev) => {
                  if (prev) {
                    setUploadStatus('');
                    return false;
                  }
                  return prev;
                });
                uploadTimeoutRef.current = null;
              }, 300000);
            }}
            isUploading={isUploading}
            uploadStatus={uploadStatus}
            onStartLectureRecording={onStartRecording}
            isRecording={isRecording}
            onStopRecording={onStopRecording}
            onRefresh={onRefreshDocuments}
            onDeleteDocument={handleDeleteDocument}
            collections={collections}
            onRefreshCollections={onRefreshCollections}
            onCreateCollection={onCreateCollection}
            onLinkFolder={onLinkFolder}
            onUnlinkFolder={onUnlinkFolder}
            onSyncFolder={onSyncFolder}
            onAskCourse={onAskCourse}
            onRetryDocument={onRetryDocument}
          />
        )}

        {activeTab === 'reader' && (
          activeDocument ? (
            String(activeDocument.source_type || (activeDocument as any).doc_type || '').toUpperCase() === 'VIDEO' ? (
              <StudyVideoReaderView
                key={activeDocument.document_id}
                document={activeDocument}
                onRetryDocument={onRetryDocument}
                onUpdateProgress={handleUpdateProgress}
                onSaveHighlight={handleSaveHighlight}
                onSaveNote={handleSaveNote}
                readingNotes={readingNotes}
                highlights={highlights}
                onTranslate={onTranslate ? (text) => onTranslate(text, activeDocument.document_id) : undefined}
                onExplain={onExplain ? (text, level) => onExplain(text, level, activeDocument.document_id) : undefined}
              />
            ) : (
              <React.Suspense
                fallback={
                  <div className="flex h-full items-center justify-center bg-[#080c12] text-xs text-slate-400">
                    A carregar leitor PDF...
                  </div>
                }
              >
                <StudyReaderView
                  key={activeDocument.document_id}
                  document={activeDocument}
                  hideInternalHeader={true}
                  onToolbarBridgeChange={setReaderBridge}
                  onUpdateProgress={handleUpdateProgress}
                  onSaveHighlight={handleSaveHighlight}
                  onSaveNote={handleSaveNote}
                  readingNotes={readingNotes}
                  highlights={highlights}
                  onTranslate={onTranslate ? (text) => onTranslate(text, activeDocument.document_id) : undefined}
                  onExplain={onExplain ? (text, level) => onExplain(text, level, activeDocument.document_id) : undefined}
                  onSummarizeSection={onSummarizeSection ? (secId) => onSummarizeSection(secId, activeDocument.document_id) : undefined}
                  onExplainMedia={onExplainMedia ? (mId) => onExplainMedia(mId, activeDocument.document_id) : undefined}
                  onAskPaper={onAskPaper ? (q) => onAskPaper(q, activeDocument.document_id) : undefined}
                  onGetDocumentFile={onGetDocumentFile ? handleGetDocumentFile : undefined}
                />
              </React.Suspense>
            )
          ) : (
            <div className="flex h-full flex-col items-center justify-center p-8 text-center bg-[#080c12]">
              <div className="flex h-12 w-12 items-center justify-center rounded-xl border border-sky-400/20 bg-sky-400/10 mb-3 text-sky-400">
                <BookOpen className="h-6 w-6" />
              </div>
              <h3 className="text-sm font-semibold text-white">Nenhum documento aberto no leitor</h3>
              <p className="mt-1 max-w-sm text-xs text-slate-400 mb-4">
                Começa por carregar um artigo, slides ou gravação na Biblioteca.
              </p>
              <button
                onClick={() => setActiveTab('library')}
                className="rounded-md bg-sky-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-sky-400 cursor-pointer"
              >
                Abrir Biblioteca
              </button>
            </div>
          )
        )}

        {activeTab === 'generated_doc' && (
          <div className="h-full overflow-y-auto bg-[#080c12] p-6">
            <div className="mx-auto max-w-5xl">
              {activeDocument ? (
                <StudyGeneratedDocumentView
                  document={activeDocument}
                  onGetGeneratedDocumentStatus={onGetGeneratedDocumentStatus}
                  onGenerateStudyDocument={onGenerateStudyDocument}
                  onGetGeneratedDocumentFile={onGetGeneratedDocumentFile}
                  onCancelGeneration={onCancelGeneration}
                  pipelineStage={pipelineStage}
                />
              ) : (
                <div className="rounded-xl border border-slate-800 bg-[#0b111a] p-8 text-center text-xs text-slate-400">
                  Seleciona um documento na Biblioteca ou no seletor superior para gerar e ler o Documento IA.
                </div>
              )}
            </div>
          </div>
        )}

        {activeTab === 'summary' && (
          <StudySummaryView
            document={activeDocument}
            allDocuments={documents}
            onGenerateSummary={onGenerateSummary}
            onCancelGeneration={onCancelGeneration}
            pipelineStage={pipelineStage}
            onSynthesizeDocuments={onSynthesizeDocuments}
            onGetEditorialPlan={onGetEditorialPlan}
            onGenerateEditorialPlan={onGenerateEditorialPlan}
            onOpenGeneratedDocument={() => setActiveTab('generated_doc')}
          />
        )}

        {activeTab === 'notes' && (
          <StudyNotesView
            document={activeDocument}
            readingNotes={readingNotes}
            highlights={highlights}
            studyModes={studyModesApi}
            onGoToSummary={() => setActiveTab('summary')}
            onSaveToVault={onSaveToVault}
            onDeleteNote={handleDeleteNote}
            onGenerateCornell={onGenerateCornell}
          />
        )}

        {activeTab === 'flashcards' && (
          <StudyFlashcardsView
            document={activeDocument}
            studyModes={studyModesApi}
            onGoToSummary={() => setActiveTab('summary')}
            initialFilterTopic={topicFilterHint}
            activeDailySession={activeDailySession}
            onDailySessionUpdated={handleDailySessionUpdated}
            onPauseDailySession={() => handlePauseDailySession()}
            onCompleteDailySession={handleCompleteDailySession}
          />
        )}

        {activeTab === 'active_recall' && (
          <StudyActiveRecallView
            document={activeDocument}
            studyModes={studyModesApi}
            onGoToSummary={() => setActiveTab('summary')}
            activeDailySession={activeDailySession}
            onDailySessionUpdated={handleDailySessionUpdated}
            onPauseDailySession={handlePauseDailySession}
            onCompleteDailySession={handleCompleteDailySession}
          />
        )}

        {activeTab === 'quiz' && (
          <StudyQuizView
            document={activeDocument}
            studyModes={studyModesApi}
            onGoToSummary={() => setActiveTab('summary')}
            initialTopicFilter={topicFilterHint}
            quiz={activeStudyQuiz?.document_id === activeDocument?.document_id ? activeStudyQuiz : null}
            evaluationResult={studyQuizResult}
            onGenerateQuiz={onGenerateQuiz}
            onSubmitQuiz={onSubmitQuiz}
            onReviewFlashcard={onReviewFlashcard}
            onPrepareForExam={onPrepareForExam}
          />
        )}

        {activeTab === 'adaptive' && (
          <StudyAdaptiveHubView
            document={activeDocument}
            studyModes={studyModesApi}
            onStartOrResumeSession={handleStartOrResumeDailySession}
            onNavigateTab={(tab, topicHint) => {
              setTopicFilterHint(topicHint || '');
              setActiveTab(tab);
            }}
          />
        )}

        {activeTab === 'lectures' && (
          <div className="h-full overflow-y-auto bg-[#080c12] p-5">
            <div className="mx-auto max-w-5xl">
              <LecturesPanel />
            </div>
          </div>
        )}

        {activeTab === 'knowledge' && (
          <div className="h-full overflow-y-auto bg-[#080c12] p-6">
            <div className="mx-auto max-w-3xl space-y-4">
              <div className="rounded-xl border border-slate-800 bg-[#0d141f] p-5">
                <h2 className="text-sm font-semibold text-white">Pesquisa Semântica RAG nos Materiais</h2>
                <p className="mt-1 text-xs text-slate-400">
                  O repositório Obsidian e o grafo de conhecimento ficam centralizados no domínio <strong className="text-slate-200">Obsidian</strong> da barra lateral esquerda. Aqui podes pesquisar rapidamente passagens no índice RAG de estudo.
                </p>
                <form
                  onSubmit={async (e) => {
                    e.preventDefault();
                    if (!onSearchRag || !ragQuickQuery.trim()) return;
                    setRagSearching(true);
                    try {
                      const hits = await onSearchRag(ragQuickQuery.trim(), activeDocument?.document_id);
                      setRagQuickResults(Array.isArray(hits) ? hits : []);
                    } finally {
                      setRagSearching(false);
                    }
                  }}
                  className="mt-3 flex gap-2"
                >
                  <input
                    type="text"
                    value={ragQuickQuery}
                    onChange={(e) => setRagQuickQuery(e.target.value)}
                    placeholder="Pesquisar conceitos ou citações nos documentos indexados..."
                    className="flex-1 rounded-lg border border-slate-700 bg-[#080c12] px-3 py-2 text-xs text-white outline-none focus:border-sky-400/60"
                  />
                  <button
                    type="submit"
                    disabled={ragSearching || !ragQuickQuery.trim()}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-sky-500 disabled:opacity-50 cursor-pointer"
                  >
                    <Search className="h-3.5 w-3.5" />
                    <span>{ragSearching ? 'A pesquisar...' : 'Pesquisar RAG'}</span>
                  </button>
                </form>
              </div>
              {ragQuickResults.length > 0 && (
                <div className="space-y-2">
                  {ragQuickResults.map((hit, idx) => (
                    <div key={`${hit.source}-${idx}`} className="rounded-xl border border-slate-800 bg-[#0c121b] p-4 text-xs">
                      <div className="flex items-center justify-between text-[11px] text-sky-300 font-medium mb-1">
                        <span>{hit.title || hit.source}</span>
                        {hit.score !== undefined && <span>Relevância: {(hit.score * 100).toFixed(0)}%</span>}
                      </div>
                      <p className="text-slate-300 leading-relaxed">{hit.text}</p>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
      </main>
    </div>
  );
};
