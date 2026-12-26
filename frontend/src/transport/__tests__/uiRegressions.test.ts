import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';
import { fileURLToPath } from 'node:url';

import {
  deriveVideoStreamUiState,
  handleTreeRowDeleteKeyDown,
  resolvePreviewIframeSandbox,
  shouldTriggerTreeRowKeyboardSelect,
} from '../../features/uiGuards.ts';
import {
  buildCanonicalAgentDirective,
  buildDomainContextSummary,
  CANONICAL_AGENTS,
  humanizeCodingErrorMessage,
  RAIL_DOMAINS,
  resolveDomainFromTab,
  resolveInitialWorkspaceTab,
} from '../../features/workspace/unifiedNavigation.ts';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SRC_ROOT = path.resolve(__dirname, '../..');

describe('Pre-Merge UI & Security Regression Guards', () => {
  it('WorkspaceViewer preview iframes preserve browser storage on isolated preview origins while blocking same-origin escape', () => {
    // 1. Ephemeral preview origin distinct from Tauri host origin -> includes allow-same-origin
    const tauriPreviewPolicy = resolvePreviewIframeSandbox(
      'http://127.0.0.1:54322/index.html',
      'http://tauri.localhost'
    );
    assert.equal(
      tauriPreviewPolicy,
      'allow-scripts allow-forms allow-same-origin allow-modals'
    );
    assert.ok(!tauriPreviewPolicy.includes('allow-top-navigation'));
    assert.ok(!tauriPreviewPolicy.includes('allow-popups'));

    // 2. Ephemeral preview port distinct from Vite dev server port -> includes allow-same-origin
    const vitePreviewPolicy = resolvePreviewIframeSandbox(
      'http://127.0.0.1:59123/',
      'http://127.0.0.1:5173'
    );
    assert.equal(
      vitePreviewPolicy,
      'allow-scripts allow-forms allow-same-origin allow-modals'
    );

    // 3. Same-origin or about:blank or non-http URL -> omits allow-same-origin to prevent sandbox escape
    assert.equal(
      resolvePreviewIframeSandbox('http://tauri.localhost/malicious', 'http://tauri.localhost'),
      'allow-scripts allow-forms allow-modals'
    );
    assert.equal(
      resolvePreviewIframeSandbox('about:blank', 'http://tauri.localhost'),
      'allow-scripts allow-forms allow-modals'
    );
    assert.equal(
      resolvePreviewIframeSandbox('javascript:alert(1)', 'http://tauri.localhost'),
      'allow-scripts allow-forms allow-modals'
    );

    // 4. Verify WorkspaceViewer.tsx wires resolvePreviewIframeSandbox into both preview iframes
    const viewerSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/workspace/WorkspaceViewer.tsx'),
      'utf8'
    );
    assert.ok(
      viewerSrc.includes('sandbox={resolvePreviewIframeSandbox(previewUrl)}'),
      'WorkspaceViewer.tsx must use resolvePreviewIframeSandbox(previewUrl)'
    );
    assert.ok(
      !viewerSrc.includes('sandbox="allow-scripts allow-forms"'),
      'WorkspaceViewer.tsx must not hardcode sandbox without allow-same-origin'
    );
  });

  it('CodeEditor TreeRow Delete button handles Enter and Space without triggering parent row selection', () => {
    const rowElement = { tag: 'div' };
    const deleteButtonElement = { tag: 'button' };

    let deletedPath: string | null = null;
    let selectedPath: string | null = null;

    for (const key of ['Enter', ' ']) {
      deletedPath = null;
      selectedPath = null;
      let defaultPrevented = false;
      let propagationStopped = false;

      // Child delete button receives keydown first
      const handledByDelete = handleTreeRowDeleteKeyDown(
        {
          key,
          preventDefault: () => {
            defaultPrevented = true;
          },
          stopPropagation: () => {
            propagationStopped = true;
          },
        },
        'src/App.tsx',
        (p) => {
          deletedPath = p;
        }
      );

      assert.equal(handledByDelete, true);
      assert.equal(deletedPath, 'src/App.tsx');
      assert.equal(defaultPrevented, true);
      assert.equal(propagationStopped, true);

      // Even if a synthetic event bubbled to parent row, target !== currentTarget blocks selection
      const shouldSelect = shouldTriggerTreeRowKeyboardSelect({
        key,
        target: deleteButtonElement,
        currentTarget: rowElement,
        defaultPrevented,
      });
      if (shouldSelect) {
        selectedPath = 'src/App.tsx';
      }
      assert.equal(shouldSelect, false);
      assert.equal(selectedPath, null);
    }

    // Pressing Enter/Space directly on the row itself still triggers selection
    assert.equal(
      shouldTriggerTreeRowKeyboardSelect({
        key: 'Enter',
        target: rowElement,
        currentTarget: rowElement,
        defaultPrevented: false,
      }),
      true
    );
    assert.equal(
      shouldTriggerTreeRowKeyboardSelect({
        key: ' ',
        target: rowElement,
        currentTarget: rowElement,
        defaultPrevented: false,
      }),
      true
    );

    const editorSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/workspace/CodeEditor.tsx'),
      'utf8'
    );
    assert.ok(editorSrc.includes('shouldTriggerTreeRowKeyboardSelect(event)'));
    assert.ok(editorSrc.includes('handleTreeRowDeleteKeyDown(event, node.path, onDelete)'));
  });

  it('StudyVideoReaderView derives explicit loading, ready, error, and missing_media states', () => {
    // 1. Native desktop while mediaTicket is being fetched -> loading
    const loadingState = deriveVideoStreamUiState({
      isNativeDesktop: true,
      isTicketLoading: true,
      mediaTicket: null,
      mediaTicketError: false,
      videoStreamError: false,
      videoStreamUrl: undefined,
    });
    assert.equal(loadingState.status, 'loading');
    assert.equal(loadingState.showErrorBanner, false);
    assert.ok(loadingState.message?.includes('stream de vídeo'));

    // 2. Native desktop when getMediaTicket fails or returns null -> error
    const ticketErrorState = deriveVideoStreamUiState({
      isNativeDesktop: true,
      isTicketLoading: false,
      mediaTicket: null,
      mediaTicketError: true,
      videoStreamError: false,
      videoStreamUrl: undefined,
    });
    assert.equal(ticketErrorState.status, 'error');
    assert.equal(ticketErrorState.showErrorBanner, true);

    // 3. Missing media URL when not loading and no ticket error -> missing_media
    const missingMediaState = deriveVideoStreamUiState({
      isNativeDesktop: false,
      isTicketLoading: false,
      mediaTicket: null,
      mediaTicketError: false,
      videoStreamError: false,
      videoStreamUrl: undefined,
    });
    assert.equal(missingMediaState.status, 'missing_media');
    assert.equal(missingMediaState.showErrorBanner, true);

    // 4. Valid ticket and URL -> ready
    const readyState = deriveVideoStreamUiState({
      isNativeDesktop: true,
      isTicketLoading: false,
      mediaTicket: 'ticket_ok_123',
      mediaTicketError: false,
      videoStreamError: false,
      videoStreamUrl: 'http://127.0.0.1:54321/api/study/document/doc1/video?ticket=ticket_ok_123',
    });
    assert.equal(readyState.status, 'ready');
    assert.equal(readyState.showErrorBanner, false);
    assert.equal(readyState.message, null);

    // 5. Verify StudyVideoReaderView.tsx renders loading, error, missing_media, and retry testids
    const videoViewSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/study/StudyVideoReaderView.tsx'),
      'utf8'
    );
    assert.ok(videoViewSrc.includes('deriveVideoStreamUiState('));
    assert.ok(videoViewSrc.includes('data-testid="study-video-loading-state"'));
    assert.ok(videoViewSrc.includes('data-testid="study-video-retry-button"'));
  });

  it('Unified shell navigation resolves every domain without workflow tab flash and includes Swarms, Proativos, MCP Conectores, and Computer Agent in the Apple workspaces', () => {
    assert.deepEqual(
      RAIL_DOMAINS.map((d) => d.id),
      ['study', 'project', 'swarm', 'proactive', 'mcp', 'computer', 'obsidian', 'workflow', 'sentinel']
    );
    assert.equal(resolveInitialWorkspaceTab('dashboard'), 'dashboard');
    assert.equal(resolveInitialWorkspaceTab('study'), 'study');
    assert.equal(resolveInitialWorkspaceTab('project'), 'files');
    assert.equal(resolveInitialWorkspaceTab('swarm'), 'swarms');
    assert.equal(resolveInitialWorkspaceTab('proactive'), 'proactive');
    assert.equal(resolveInitialWorkspaceTab('mcp'), 'mcp');
    assert.equal(resolveInitialWorkspaceTab('computer'), 'computer');
    assert.equal(resolveInitialWorkspaceTab('obsidian'), 'knowledge');
    assert.equal(resolveInitialWorkspaceTab('workflow'), 'workflows');
    assert.equal(resolveInitialWorkspaceTab('missions'), 'mission_control');
    assert.equal(resolveInitialWorkspaceTab('sentinel'), 'sentinel');
    assert.equal(resolveDomainFromTab('planner'), 'missions');
    assert.equal(resolveDomainFromTab('debates'), 'missions');
    assert.equal(resolveDomainFromTab('mission_control'), 'missions');
    assert.equal(resolveDomainFromTab('coding'), 'project');
    assert.equal(resolveDomainFromTab('swarms'), 'swarm');
    assert.equal(resolveDomainFromTab('proactive'), 'proactive');
    assert.equal(resolveDomainFromTab('mcp'), 'mcp');
    assert.equal(resolveDomainFromTab('computer'), 'computer');
    assert.equal(resolveDomainFromTab('workflows'), 'workflow');
  });

  it('Canonical specialist roster highlights Alex, Clara, Devon, and Quinn with context-aware directives', () => {
    assert.deepEqual(
      CANONICAL_AGENTS.map((a) => a.id),
      ['alex', 'clara', 'devon', 'quinn']
    );

    const studyCtx = buildDomainContextSummary({
      domain: 'study',
      studyDocTitle: 'Gestão de Projetos Cap. 4',
      studyPageNumber: 12,
    });
    assert.equal(studyCtx.domainLabel, 'Estudos');
    assert.equal(studyCtx.activeEntityLabel, 'Gestão de Projetos Cap. 4');
    assert.ok(studyCtx.contextHint.includes('12'));

    const taggedPrompt = buildCanonicalAgentDirective('devon', 'Corrige o bug de layout', studyCtx);
    assert.equal(
      taggedPrompt,
      '[DEVON] Corrige o bug de layout [Contexto: Estudos — Gestão de Projetos Cap. 4]'
    );

    // Explicit slash commands are passed verbatim without double tagging
    assert.equal(buildCanonicalAgentDirective('quinn', '/review', studyCtx), '/review');

    // Empty prompt with selected agent generates valid /spawn Name | Specialty | Task syntax
    const spawnCmd = buildCanonicalAgentDirective('clara', '', studyCtx);
    assert.ok(spawnCmd.startsWith('/spawn Clara | '));
    assert.ok(spawnCmd.includes('Estudos — Gestão de Projetos Cap. 4'));
  });

  it('Unified design system enforces non-blur transitions, single assistant slot, and unified Modal usage', () => {
    const viewerSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/workspace/WorkspaceViewer.tsx'),
      'utf8'
    );
    assert.ok(!viewerSrc.includes("filter: 'blur(4px)'"), 'ViewFrame must not animate blur filter');
    assert.ok(!viewerSrc.includes('toggle-spatial-overview'), 'Topbar must not render competing Vista Espacial button');
    assert.ok(!viewerSrc.includes('open-global-chat-btn'), 'Topbar must use single toggle-context-assistant button');

    const codeHudSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/workspace/CodeIntelligenceHud.tsx'),
      'utf8'
    );
    assert.ok(
      !codeHudSrc.includes("bg-emerald-400 animate-pulse"),
      'Static FRESH status dot must not pulse'
    );

    const studyLibSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/study/StudyLibraryView.tsx'),
      'utf8'
    );
    assert.ok(
      !studyLibSrc.includes('fixed inset-0 z-50'),
      'StudyLibraryView dialogs must use shared Modal component'
    );

    const sentinelSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/sentinel/SentinelDashboard.tsx'),
      'utf8'
    );
    assert.ok(
      !sentinelSrc.includes('fixed inset-0'),
      'SentinelDashboard dialogs must use shared Modal component'
    );
  });

  it('Code domain humanizes internal ModelHarness errors and Mission barrel omits unmounted legacy views', () => {
    const humanized = humanizeCodingErrorMessage('Plano rejeitado pelo contrato do ModelHarness: STOPPED');
    assert.ok(!humanized.summary.includes('ModelHarness'));
    assert.equal(humanized.detail, 'Plano rejeitado pelo contrato do ModelHarness: STOPPED');

    const missionIndexSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/missions/index.ts'),
      'utf8'
    );
    assert.ok(!missionIndexSrc.includes('CheckpointTimelineView'));
    assert.ok(!missionIndexSrc.includes('RealUserMissionView'));
  });

  it('Obsidian, Sentinel, and Workflow Studio enforce clean hierarchy and non-wrapping actions', () => {
    const obsidianSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/workspace/ObsidianVaultView.tsx'),
      'utf8'
    );
    assert.ok(obsidianSrc.includes('whitespace-nowrap shrink-0'), 'Obsidian action buttons must not wrap onto two lines');

    const sentinelSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/sentinel/SentinelDashboard.tsx'),
      'utf8'
    );
    assert.ok(!sentinelSrc.includes('FASE S2: CONTINUOUS WATCHDOG'), 'Sentinel must not surface internal phase jargon in primary header');

    const studioSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/workflows/WorkflowStudioView.tsx'),
      'utf8'
    );
    assert.ok(!studioSrc.includes('<OllamaStatusBadge'), 'WorkflowStudioView relies on single topbar OllamaStatusBadge');
  });

  it('Phase 1 visual clarity enforces non-overlapping ChatPanel header, native HologramCore sizing, and clean layer compositing', () => {
    const chatPanelSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/chat/ChatPanel.tsx'),
      'utf8'
    );
    assert.ok(chatPanelSrc.includes('data-testid="chat-panel-header"'));
    assert.ok(!chatPanelSrc.includes('hidden lg:inline'), 'ChatPanel header controls must not depend on viewport breakpoints');
    assert.ok(!chatPanelSrc.includes('backdrop-blur-sm'), 'ChatPanel header must remain crisp without backdrop-blur');

    const dashboardSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/dashboard/UnifiedDashboardView.tsx'),
      'utf8'
    );
    assert.ok(!dashboardSrc.includes('scale-[0.72]'), 'Dashboard must not fractally scale HologramCore HTML/text');

    const hologramSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/workspace/HologramCore.tsx'),
      'utf8'
    );
    assert.ok(hologramSrc.includes("embedded ? 'w-[228px] h-[228px]' : 'w-[360px] h-[360px]'"));
    assert.ok(!hologramSrc.includes('backdrop-blur-md') && !hologramSrc.includes('backdrop-blur-xl'));

    const indexCss = fs.readFileSync(path.join(SRC_ROOT, 'index.css'), 'utf8');
    assert.ok(!indexCss.includes('will-change: opacity, transform'), 'Avoid persistent GPU layer promotion on static views');
  });

  it('Phase 2A ObsidianVaultView provides unconfigured, error, connected, and read-only vault states without write actions', () => {
    const obsidianSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/workspace/ObsidianVaultView.tsx'),
      'utf8'
    );
    assert.ok(obsidianSrc.includes('data-testid="obsidian-unconfigured-state"'));
    assert.ok(obsidianSrc.includes('data-testid="obsidian-error-state"'));
    assert.ok(obsidianSrc.includes('data-testid="obsidian-associate-vault-btn"'));
    assert.ok(obsidianSrc.includes('data-testid="obsidian-change-vault-btn"'));
    assert.ok(obsidianSrc.includes('data-testid="obsidian-remove-vault-btn"'));
    assert.ok(!obsidianSrc.includes('onSaveNote('), 'Phase 2A must remain strictly read-only on original Vault files');
    assert.ok(!obsidianSrc.includes('onEnrichNote('), 'Phase 2A must not mutate or send Vault notes to models');
  });

  it('Phase 3A normalizes chat rag_sources and obsidian_rag_* events and wires Obsidian RAG UI cleanly', async () => {
    const { normalizeServerMessage } = await import('../../protocol/websocket.ts');

    const chatWithSources = normalizeServerMessage({
      type: 'chat',
      sender: 'JARVIS',
      role: 'Assistant',
      content: 'Segundo a nota de arquitetura, usa SQLite WAL.',
      rag_sources: [
        {
          note_title: 'Decisoes Arquitetura',
          rel_path: 'Arquitetura/Decisoes.md',
          section_heading: 'Persistência',
          excerpt: 'Usar SQLite WAL.',
          score: 0.91,
          match_kind: 'hybrid',
          source_origin: 'vault_associado',
          line_start: 10,
          line_end: 20,
        },
      ],
    });
    assert.ok(chatWithSources && chatWithSources.type === 'chat');
    assert.strictEqual(chatWithSources.rag_sources?.length, 1);
    assert.strictEqual(chatWithSources.rag_sources?.[0].rel_path, 'Arquitetura/Decisoes.md');

    const ragStatusMsg = normalizeServerMessage({
      type: 'obsidian_rag_status_result',
      status: {
        vault_state: 'connected',
        vault_name: 'MeuVault',
        display_location: 'D:\\Notas\\MeuVault',
        vault_key: 'abc123',
        index_status: 'indexed',
        indexed_notes: 12,
        total_vault_notes: 12,
        indexed_chunks: 45,
        embedding_mode: 'local_ngram_v1',
        needs_reindex: false,
        read_only: true,
      },
    });
    assert.ok(ragStatusMsg && ragStatusMsg.type === 'obsidian_rag_status_result');
    assert.strictEqual(ragStatusMsg.status.index_status, 'indexed');
    assert.strictEqual(ragStatusMsg.status.indexed_chunks, 45);

    const obsidianSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/workspace/ObsidianVaultView.tsx'),
      'utf8'
    );
    assert.ok(obsidianSrc.includes('data-testid="obsidian-rag-panel"'));
    assert.ok(obsidianSrc.includes('data-testid="obsidian-rag-reindex-btn"'));
    assert.ok(obsidianSrc.includes('data-testid="obsidian-rag-search-input"'));

    const chatSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/chat/ChatPanel.tsx'),
      'utf8'
    );
    assert.ok(chatSrc.includes('ChatVaultSourcesCard'));
    assert.ok(chatSrc.includes('openVaultNoteFromChat'));
    assert.ok(!chatSrc.includes('hidden lg:inline'));
    assert.ok(!chatSrc.includes('backdrop-blur-sm'));
  });

  it('Phase 3B normalizes web_sources, web_research_status, and renders ChatWebSourcesCard + cancel banner cleanly', async () => {
    const { normalizeServerMessage } = await import('../../protocol/websocket.ts');

    const chatCombined = normalizeServerMessage({
      type: 'chat',
      sender: 'JARVIS',
      role: 'Assistant',
      content: 'Conhecimento do Obsidian comparado com Web.',
      rag_sources: [
        {
          note_title: 'Tauri Arquitetura',
          rel_path: 'Arquitetura/Tauri.md',
          excerpt: 'Base Tauri + Rust.',
          score: 0.88,
          match_kind: 'hybrid',
          source_origin: 'vault_associado',
        },
      ],
      web_sources: [
        {
          title: 'Tauri 2.0 Release Notes',
          url: 'https://v2.tauri.app/start/',
          domain: 'v2.tauri.app',
          excerpt: 'Tauri 2.0 multiplatform documentation.',
          published_at: '2026-11-18',
          provider: 'bing_rss',
          fetched: true,
        },
      ],
    });
    assert.ok(chatCombined && chatCombined.type === 'chat');
    assert.strictEqual(chatCombined.rag_sources?.length, 1);
    assert.strictEqual(chatCombined.web_sources?.length, 1);
    assert.strictEqual(chatCombined.web_sources?.[0].domain, 'v2.tauri.app');
    assert.strictEqual(chatCombined.web_sources?.[0].fetched, true);

    const statusEv = normalizeServerMessage({
      type: 'web_research_status',
      operation_id: 'web_123',
      status: 'FETCHING_PAGES',
      stage: 'FETCHING_PAGES',
      message: 'A consultar 2 páginas...',
      pages_consulted: [
        { url: 'https://v2.tauri.app/', domain: 'v2.tauri.app', title: 'Tauri', status: 'fetching' },
      ],
      sources_count: 1,
    });
    assert.ok(statusEv && statusEv.type === 'web_research_status');
    assert.strictEqual(statusEv.operation_id, 'web_123');
    assert.strictEqual(statusEv.pages_consulted.length, 1);

    const chatSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/chat/ChatPanel.tsx'),
      'utf8'
    );
    assert.ok(chatSrc.includes('ChatWebSourcesCard'));
    assert.ok(chatSrc.includes('openPath'));
    assert.ok(chatSrc.includes('chat-web-research-banner'));
    assert.ok(chatSrc.includes('chat-web-research-cancel-btn'));
    assert.ok(!chatSrc.includes('hidden lg:inline'));
    assert.ok(!chatSrc.includes('backdrop-blur-sm'));

    const cardSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/chat/ChatWebSourcesCard.tsx'),
      'utf8'
    );
    assert.ok(cardSrc.includes('onOpenUrl'));
    assert.ok(cardSrc.includes('handleOpenExternal'));

    const indexHtml = fs.readFileSync(path.resolve(SRC_ROOT, '../index.html'), 'utf8');
    assert.ok(indexHtml.includes('rel="icon"'));
  });

  it('Phase 4A normalizes rich voice_status events and wires Voice UI + controls cleanly', async () => {
    const { normalizeServerMessage } = await import('../../protocol/websocket.ts');
    const { getVoiceVisualMeta } = await import('../../features/workspace/voiceUi.ts');

    const vs = normalizeServerMessage({
      type: 'voice_status',
      status: 'transcribed',
      text: 'Verifica as minhas notas',
      mode: 'hands_free',
      language: 'auto',
      detected_language: 'pt',
      model: 'tiny',
      vad_backend: 'webrtcvad',
      tts_available: true,
      tts_backend: 'winrt:Microsoft Helia',
      device_name: 'Microfone',
      auto_send: true,
      hands_free: true,
      speaking: false,
    });
    assert.ok(vs && vs.type === 'voice_status');
    assert.strictEqual(vs.status, 'transcribed');
    assert.strictEqual(vs.detected_language, 'pt');
    assert.strictEqual(vs.vad_backend, 'webrtcvad');
    assert.strictEqual(vs.tts_available, true);
    assert.strictEqual(vs.auto_send, true);

    for (const status of [
      'offline',
      'preparing',
      'listening',
      'capturing',
      'transcribing',
      'thinking',
      'speaking',
      'error',
    ]) {
      const meta = getVoiceVisualMeta(status, status === 'error' ? 'Microfone indisponível' : null);
      assert.ok(meta.label.length > 0);
      assert.ok(meta.orbLabel.length > 0);
      if (status === 'error') {
        assert.ok(meta.label.includes('Microfone indisponível'));
      }
    }

    const dashSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/dashboard/UnifiedDashboardView.tsx'),
      'utf8'
    );
    assert.ok(dashSrc.includes('data-testid="voice-handsfree-btn"'));
    assert.ok(dashSrc.includes('data-testid="voice-single-btn"'));
    assert.ok(dashSrc.includes('data-testid="voice-error-banner"'));
    assert.ok(dashSrc.includes('getVoiceVisualMeta'));
  });

  it('Phase 1 Gemini Live normalizes connecting, engine, capture_backend and session_resumable metadata', async () => {
    const { normalizeServerMessage } = await import('../../protocol/websocket.ts');
    const { getVoiceVisualMeta } = await import('../../features/workspace/voiceUi.ts');

    const vs = normalizeServerMessage({
      type: 'voice_status',
      status: 'connecting',
      engine: 'gemini_live',
      mode: 'hands_free',
      language: 'pt',
      model: 'models/gemini-3.1-flash-live-preview',
      vad_backend: 'webrtcvad+gemini_server_vad',
      capture_backend: 'sounddevice',
      tts_available: false,
      tts_backend: 'gemini_live_native',
      session_resumable: true,
    });
    assert.ok(vs && vs.type === 'voice_status');
    assert.strictEqual(vs.status, 'connecting');
    assert.strictEqual(vs.engine, 'gemini_live');
    assert.strictEqual(vs.capture_backend, 'sounddevice');
    assert.strictEqual(vs.tts_available, false);
    assert.strictEqual(vs.session_resumable, true);

    const meta = getVoiceVisualMeta('connecting');
    assert.strictEqual(meta.label, 'A ligar ao Gemini Live...');
    assert.strictEqual(meta.orbLabel, 'A LIGAR AO GEMINI LIVE...');
  });

  it('Apple UI evolution enforces 1-click Orb dock navigation, direct return to standby, native PDF preservation, and separate Obsidian vault', async () => {
    const { workspaceNavStore } = await import('../../features/workspace/workspaceNavStore.ts');

    // Simulate 1-click navigation from Standby Orb directly into each of the 6 workspaces
    const expectedTabs: Array<[Parameters<typeof workspaceNavStore.syncFromBoardDomain>[0], string]> = [
      ['workflow', 'workflows'],
      ['study', 'study'],
      ['project', 'files'],
      ['computer', 'computer'],
      ['obsidian', 'knowledge'],
      ['sentinel', 'sentinel'],
    ];

    for (const [domain, expectedTab] of expectedTabs) {
      workspaceNavStore.setActiveTab('dashboard');
      workspaceNavStore.syncFromBoardDomain(domain);
      assert.equal(
        workspaceNavStore.getSnapshot().activeTab,
        expectedTab,
        `1-click syncFromBoardDomain(${domain}) must land directly on ${expectedTab} (never dashboard)`
      );
    }

    const viewerSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/workspace/WorkspaceViewer.tsx'),
      'utf8'
    );
    assert.ok(
      !viewerSrc.includes('useRef<string | undefined>(activeBoard?.domain)'),
      'WorkspaceViewer must NOT pre-seed lastSyncedBoardDomainRef with activeBoard?.domain (causes 1-click dock mount trap in dashboard)'
    );
    assert.ok(
      viewerSrc.includes('workspaceNavStore.syncFromBoardDomain(nextDomain)'),
      'WorkspaceViewer must sync activeBoard domain via workspaceNavStore.syncFromBoardDomain'
    );
    assert.ok(
      viewerSrc.includes('<ComputerAgentView />'),
      'WorkspaceViewer must mount live ComputerAgentView for computer tab'
    );
    assert.ok(
      viewerSrc.includes('<ObsidianVaultView'),
      'WorkspaceViewer must keep Obsidian Vault in its own dedicated view'
    );

    const studyContainerSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/study/StudyContainer.tsx'),
      'utf8'
    );
    assert.ok(
      studyContainerSrc.includes('<StudyReaderView'),
      'StudyContainer must preserve native StudyReaderView PDF reader'
    );
    assert.ok(
      !studyContainerSrc.includes('<ObsidianVaultView'),
      'StudyContainer must NOT mix ObsidianVaultView over the PDF reader'
    );

    const hologramSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/workspace/HologramCore.tsx'),
      'utf8'
    );
    assert.ok(
      hologramSrc.includes('data-testid="orb-quick-chat-bar"'),
      'HologramCore standby screen must expose the Spotlight quick chat/voice bar'
    );
    assert.ok(
      !hologramSrc.includes("id: 'missions'"),
      'HologramCore standby dock must not include legacy Missions item'
    );
  });

  it('ComputerAgentView enforces 1:1 Set-of-Mark aspect-ratio stage and anti-mirror quick-focus pills, while HologramCore provides PTT pill and Alt+Space shortcut guard', async () => {
    const { shouldTriggerOrbVoiceShortcut } = await import('../../features/workspace/voiceUi.ts');

    // Alt+Space triggers outside editable fields
    assert.equal(
      shouldTriggerOrbVoiceShortcut({
        altKey: true,
        ctrlKey: false,
        metaKey: false,
        code: 'Space',
        key: ' ',
        target: { tagName: 'BODY', isContentEditable: false },
      }),
      true
    );
    // Alt+Space does NOT hijack typing inside input, textarea, select, or contentEditable
    for (const tagName of ['INPUT', 'TEXTAREA', 'SELECT']) {
      assert.equal(
        shouldTriggerOrbVoiceShortcut({
          altKey: true,
          ctrlKey: false,
          metaKey: false,
          code: 'Space',
          key: ' ',
          target: { tagName, isContentEditable: false },
        }),
        false
      );
    }
    assert.equal(
      shouldTriggerOrbVoiceShortcut({
        altKey: true,
        ctrlKey: false,
        metaKey: false,
        code: 'Space',
        key: ' ',
        target: { tagName: 'DIV', isContentEditable: true },
      }),
      false
    );
    // Ignores Space without Alt, AltGr (Ctrl+Alt+Space), and key repeat
    assert.equal(
      shouldTriggerOrbVoiceShortcut({ altKey: false, ctrlKey: false, metaKey: false, code: 'Space', key: ' ' }),
      false
    );
    assert.equal(
      shouldTriggerOrbVoiceShortcut({ altKey: true, ctrlKey: true, metaKey: false, code: 'Space', key: ' ' }),
      false
    );
    assert.equal(
      shouldTriggerOrbVoiceShortcut({ altKey: true, ctrlKey: false, metaKey: false, repeat: true, code: 'Space', key: ' ' }),
      false
    );

    const computerSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/computer/ComputerAgentView.tsx'),
      'utf8'
    );
    assert.ok(computerSrc.includes('data-testid="computer-som-stage"'));
    assert.ok(computerSrc.includes('aspectRatio: `${screenWidth} / ${screenHeight}`'));
    assert.ok(computerSrc.includes('className="block h-full w-full"'));
    assert.ok(!computerSrc.includes('className="h-full w-full object-contain"'));
    assert.ok(computerSrc.includes('data-testid="computer-anti-mirror-strip"'));
    assert.ok(computerSrc.includes('observed?.visible_windows'));
    assert.ok(computerSrc.includes('sendDirective(`foca ${cleaned}`'));

    const hologramSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/workspace/HologramCore.tsx'),
      'utf8'
    );
    assert.ok(hologramSrc.includes('data-testid="orb-voice-mode-toggle"'));
    assert.ok(hologramSrc.includes('data-testid="orb-voice-mode-handsfree"'));
    assert.ok(hologramSrc.includes('data-testid="orb-voice-mode-ptt"'));
    assert.ok(hologramSrc.includes('shouldTriggerOrbVoiceShortcut'));
    assert.ok(hologramSrc.includes('setVoiceMode'));
  });
});
