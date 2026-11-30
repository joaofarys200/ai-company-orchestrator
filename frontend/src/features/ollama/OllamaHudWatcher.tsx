import React, { useState } from 'react';
import { Modal } from '../../components/Modal.tsx';
import { OllamaOnboardingPanel, OllamaStatusBadge } from './OllamaOnboardingPanel.tsx';
import { useOllamaOnboarding } from './useOllamaOnboarding.ts';

interface OllamaHudWatcherProps {
  hidden?: boolean;
}

/**
 * Non-blocking global HUD indicator that surfaces Ollama/model readiness issues
 * when in Standby mode and opens the guided setup modal on click. Inside the
 * unified workspace shell, Ollama status lives cleanly in the single topbar.
 */
export const OllamaHudWatcher: React.FC<OllamaHudWatcherProps> = ({ hidden = false }) => {
  const onboarding = useOllamaOnboarding();
  const [modalOpen, setModalOpen] = useState(false);

  if (!onboarding.supported || hidden) {
    return null;
  }

  const isIssue =
    onboarding.diagnostic !== null && onboarding.diagnostic.state !== 'installed_and_ready';
  const isPulling = Boolean(onboarding.pullStatus?.active);

  if (!isIssue && !isPulling && !modalOpen) {
    return null;
  }

  return (
    <>
      {(isIssue || isPulling) && (
        <div className="fixed bottom-5 left-5 z-30">
          <OllamaStatusBadge
            diagnostic={onboarding.diagnostic}
            pullStatus={onboarding.pullStatus}
            loading={onboarding.loading}
            onClick={() => setModalOpen(true)}
          />
        </div>
      )}

      <Modal
        isOpen={modalOpen}
        onClose={() => setModalOpen(false)}
        title="Assistente IA Local (Ollama)"
        maxWidth="max-w-lg"
      >
        <OllamaOnboardingPanel
          onboarding={onboarding}
          onClose={() => setModalOpen(false)}
        />
      </Modal>
    </>
  );
};
