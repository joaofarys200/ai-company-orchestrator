import { lazy, Suspense, useEffect, useState } from 'react';
import { useAppSession } from './context/AppSessionContext';
import { HologramCore } from './features/workspace/HologramCore';
import { UnifiedAssistantPanel } from './features/assistant/UnifiedAssistantPanel';
import {
  buildCanonicalAgentDirective,
  buildDomainContextSummary,
  type CanonicalAgentId,
} from './features/workspace/unifiedNavigation.ts';
import { PermissionApprovalModal } from './features/permissions';
import { OllamaHudWatcher } from './features/ollama';
import { GlobalQuickHubModal } from './features/proactive/GlobalQuickHubModal';
import { isTauriRuntime } from './transport/JarvisTransport';
import { motion, AnimatePresence } from 'framer-motion';

const WorkspaceViewer = lazy(() =>
  import('./features/workspace/WorkspaceViewer').then((module) => ({
    default: module.WorkspaceViewer,
  }))
);

function App() {
  const {
    chatPanelOpen,
    setChatPanelOpen,
    devPanelOpen,
    setDevPanelOpen,
    activeBoard,
    focusedCardId,
    openSpatialBoard,
    closeSpatialBoard,
    focusSpatialCard,
    studyNavigationTarget,
    setActiveDomain,
    sendDirective,
    sentinelStatus,
  } = useAppSession();

  const [dismissedNavNonce, setDismissedNavNonce] = useState<number | null>(null);
  const [standbyAgentId, setStandbyAgentId] = useState<CanonicalAgentId | null>(null);
  const [standbyAssistantWide, setStandbyAssistantWide] = useState(false);
  const [quickHubOpen, setQuickHubOpen] = useState(false);
  const fullWorkspaceNavActive = Boolean(
    studyNavigationTarget && dismissedNavNonce !== studyNavigationTarget.nonce
  );
  const workspaceOpen = Boolean(activeBoard) || fullWorkspaceNavActive;

  // Global shortcuts: Ctrl+J (Chat), Ctrl+Shift+Space (Quick Hub), Escape (unfocus)
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.code === 'Space') {
        e.preventDefault();
        setQuickHubOpen((prev) => !prev);
      } else if ((e.ctrlKey || e.metaKey) && (e.key === 'j' || e.key === 'J')) {
        e.preventDefault();
        setChatPanelOpen(!chatPanelOpen);
      } else if (e.key === 'Escape' && focusedCardId) {
        focusSpatialCard(null);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [chatPanelOpen, setChatPanelOpen, focusedCardId, focusSpatialCard]);

  // Listen to native Tauri Global Shortcut (Alt+Space) and System Tray actions
  useEffect(() => {
    if (!isTauriRuntime()) return;
    let disposed = false;
    const unlisteners: Array<() => void> = [];

    void import('@tauri-apps/api/event')
      .then(async ({ listen }) => {
        const unShortcut = await listen<{ action?: string }>(
          'jarvis:global_shortcut',
          (ev) => {
            if (!disposed && ev.payload?.action === 'quick_hub') {
              setQuickHubOpen(true);
            }
          }
        );
        const unTray = await listen<{ action?: string; domain?: string }>(
          'jarvis:tray_action',
          (ev) => {
            if (!disposed && ev.payload?.action === 'navigate') {
              if (ev.payload.domain === 'proactive') {
                openSpatialBoard('proactive');
              } else if (ev.payload.domain === 'swarm') {
                openSpatialBoard('swarm');
              }
            }
          }
        );
        if (disposed) {
          unShortcut();
          unTray();
        } else {
          unlisteners.push(unShortcut, unTray);
        }
      })
      .catch(() => {
        // Non-fatal in stubbed/browser environments
      });

    return () => {
      disposed = true;
      for (const fn of unlisteners) fn();
    };
  }, [openSpatialBoard]);

  // Route any legacy devPanelOpen trigger directly into the unified Workspace shell
  useEffect(() => {
    if (devPanelOpen) {
      if (!activeBoard) {
        openSpatialBoard('project');
      } else {
        setActiveDomain('project');
      }
      setDevPanelOpen(false);
    }
  }, [devPanelOpen, activeBoard, openSpatialBoard, setActiveDomain, setDevPanelOpen]);

  return (
    <div className="h-screen w-screen bg-[#08090c] text-[#f5f5f7] flex flex-col relative font-sans overflow-hidden">
      <main className="flex-1 min-h-0 flex relative overflow-hidden">
        {workspaceOpen ? (
          <motion.div
            key="unified-workspace"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            transition={{ duration: 0.14, ease: 'easeOut' }}
            className="h-full w-full overflow-hidden"
          >
            <Suspense
              fallback={
                <div className="flex h-full w-full items-center justify-center bg-[#08090c] text-xs text-slate-400">
                  A abrir área de trabalho...
                </div>
              }
            >
              <WorkspaceViewer
                onClose={() => {
                  closeSpatialBoard();
                  if (studyNavigationTarget) {
                    setDismissedNavNonce(studyNavigationTarget.nonce);
                  }
                }}
              />
            </Suspense>
          </motion.div>
        ) : (
          <motion.div
            key="standby-orb"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            transition={{ duration: 0.14, ease: 'easeOut' }}
            className="flex h-full w-full flex-1 items-stretch justify-center overflow-hidden"
          >
            <HologramCore
              docked={false}
              onToggleBoard={() => openSpatialBoard('study')}
            />
          </motion.div>
        )}
      </main>

      {/* Standby Mode Right-Docked Unified JARVIS Assistant Drawer */}
      <AnimatePresence>
        {chatPanelOpen && !workspaceOpen && (
          <>
            <motion.div
              initial={{ opacity: 0 }}
              animate={{ opacity: 0.45 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.16 }}
              onClick={() => setChatPanelOpen(false)}
              className="fixed inset-0 bg-black/70 z-[55] backdrop-blur-xs"
            />

            <motion.div
              initial={{ x: '100%', opacity: 0 }}
              animate={{ x: 0, opacity: 1 }}
              exit={{ x: '100%', opacity: 0 }}
              transition={{ duration: 0.16, ease: 'easeOut' }}
              className={`fixed inset-y-0 right-0 z-[60] flex w-full flex-col border-l border-slate-800 bg-[#080c12]/98 shadow-[-20px_0_70px_rgba(0,0,0,0.8)] ${
                standbyAssistantWide ? 'sm:w-[680px] lg:w-[780px]' : 'sm:w-[440px] lg:w-[460px]'
              }`}
            >
              <UnifiedAssistantPanel
                contextSummary={buildDomainContextSummary({
                  domain: 'dashboard',
                  sentinelPosture: sentinelStatus?.posture,
                })}
                selectedAgentId={standbyAgentId}
                onSelectAgent={setStandbyAgentId}
                onQuickPrompt={(prompt, preferredAgent) => {
                  const ctx = buildDomainContextSummary({
                    domain: 'dashboard',
                    sentinelPosture: sentinelStatus?.posture,
                  });
                  sendDirective(
                    buildCanonicalAgentDirective(preferredAgent ?? standbyAgentId, prompt, ctx)
                  );
                }}
                onClose={() => setChatPanelOpen(false)}
                onExpandChange={setStandbyAssistantWide}
              />
            </motion.div>
          </>
        )}
      </AnimatePresence>

      {/* Ollama Standby HUD Watcher (hidden when Unified Topbar hosts single badge) */}
      <OllamaHudWatcher hidden={workspaceOpen} />

      {/* Global Human-in-the-Loop Permission Gateway Modal */}
      <PermissionApprovalModal />

      {/* Global Quick Hub & Briefings Palette (Alt+Space / Ctrl+Shift+Space) */}
      <GlobalQuickHubModal
        isOpen={quickHubOpen}
        onClose={() => setQuickHubOpen(false)}
      />
    </div>
  );
}

export default App;
