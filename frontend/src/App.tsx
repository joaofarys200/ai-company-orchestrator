import { useEffect, useState } from 'react';
import { useAppSession } from './context/AppSessionContext';
import { HologramCore, WorkspaceViewer } from './features/workspace';
import { UnifiedAssistantPanel } from './features/assistant/UnifiedAssistantPanel';
import {
  buildCanonicalAgentDirective,
  buildDomainContextSummary,
  type CanonicalAgentId,
} from './features/workspace/unifiedNavigation.ts';
import { PermissionApprovalModal } from './features/permissions';
import { OllamaHudWatcher } from './features/ollama';
import { motion, AnimatePresence } from 'framer-motion';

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
  const fullWorkspaceNavActive = Boolean(
    studyNavigationTarget && dismissedNavNonce !== studyNavigationTarget.nonce
  );
  const workspaceOpen = Boolean(activeBoard) || fullWorkspaceNavActive;

  // Global shortcut: Ctrl+J to toggle JARVIS Chat & Central Console, Escape to unfocus
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && (e.key === 'j' || e.key === 'J')) {
        e.preventDefault();
        setChatPanelOpen(!chatPanelOpen);
      } else if (e.key === 'Escape' && focusedCardId) {
        focusSpatialCard(null);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [chatPanelOpen, setChatPanelOpen, focusedCardId, focusSpatialCard]);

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
    <div className="h-screen w-screen bg-[#080c12] text-slate-200 flex flex-col relative font-sans overflow-hidden">
      <main className="flex-1 min-h-0 flex relative overflow-hidden">
        <AnimatePresence mode="wait">
          {workspaceOpen ? (
            <motion.div
              key="unified-workspace"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.16 }}
              className="h-full w-full overflow-hidden"
            >
              <WorkspaceViewer
                onClose={() => {
                  closeSpatialBoard();
                  if (studyNavigationTarget) {
                    setDismissedNavNonce(studyNavigationTarget.nonce);
                  }
                }}
              />
            </motion.div>
          ) : (
            <motion.div
              key="standby-orb"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.16 }}
              className="flex flex-1 items-center justify-center overflow-hidden"
            >
              <HologramCore
                docked={false}
                onToggleBoard={() => openSpatialBoard('study')}
              />
            </motion.div>
          )}
        </AnimatePresence>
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
    </div>
  );
}

export default App;
