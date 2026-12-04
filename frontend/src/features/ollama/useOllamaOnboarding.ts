import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  OllamaOnboardingClient,
  type OllamaClientRuntime,
  type OllamaDiagnosticSnapshot,
  type OllamaPullStatus,
} from './ollamaApi.ts';

export interface OllamaOnboardingControllerState {
  supported: boolean;
  loading: boolean;
  busyAction: 'diagnose' | 'start_service' | 'open_download' | 'start_pull' | 'cancel_pull' | null;
  diagnostic: OllamaDiagnosticSnapshot | null;
  pullStatus: OllamaPullStatus | null;
  error: string | null;
}

export interface OllamaOnboardingActions {
  refreshDiagnostic: (verifyLoad?: boolean) => Promise<OllamaDiagnosticSnapshot | null>;
  startService: () => Promise<OllamaDiagnosticSnapshot | null>;
  openOfficialDownload: () => Promise<string | null>;
  startModelPull: () => Promise<OllamaPullStatus | null>;
  cancelModelPull: () => Promise<OllamaPullStatus | null>;
  clearError: () => void;
}

export type UseOllamaOnboardingResult = OllamaOnboardingControllerState & OllamaOnboardingActions;

export type OllamaOnboardingController = ReturnType<typeof createOllamaOnboardingController>;

/**
 * Coordinates Ollama diagnostic checks, safe local service startup, single-flight
 * model pulls with live progress events, cancellation, and resume.
 */
export function createOllamaOnboardingController(client: OllamaOnboardingClient) {
  let state: OllamaOnboardingControllerState = {
    supported: client.isSupported(),
    loading: false,
    busyAction: null,
    diagnostic: null,
    pullStatus: null,
    error: null,
  };
  let pullLock = false;
  let actionLock = false;
  let diagInFlight: Promise<OllamaDiagnosticSnapshot | null> | null = null;
  let eventListeningStarted = false;
  let autoChecked = false;

  const listeners = new Set<(next: OllamaOnboardingControllerState) => void>();
  const setState = (patch: Partial<OllamaOnboardingControllerState>) => {
    state = { ...state, ...patch };
    for (const listener of listeners) {
      listener(state);
    }
  };

  const formatError = (err: unknown): string => {
    if (err && typeof err === 'object') {
      const rec = err as { message?: unknown; code?: unknown };
      if (typeof rec.message === 'string' && rec.message.trim()) {
        return rec.message;
      }
    }
    return err instanceof Error ? err.message : String(err);
  };

  const refreshDiagnostic = async (verifyLoad = false): Promise<OllamaDiagnosticSnapshot | null> => {
    if (!client.isSupported()) {
      setState({ supported: false, loading: false });
      return null;
    }
    if (diagInFlight && !verifyLoad) {
      return diagInFlight;
    }
    setState({ loading: true, busyAction: 'diagnose', error: null });
    let currentReq: Promise<OllamaDiagnosticSnapshot | null> | null = null;
    currentReq = (async () => {
      try {
        const [diag, pull] = await Promise.all([
          client.diagnose(verifyLoad),
          client.getPullStatus().catch(() => state.pullStatus),
        ]);
        setState({
          supported: true,
          loading: false,
          busyAction: null,
          diagnostic: diag,
          pullStatus: pull ?? state.pullStatus,
        });
        return diag;
      } catch (err) {
        setState({
          loading: false,
          busyAction: null,
          error: formatError(err),
        });
        return null;
      } finally {
        if (diagInFlight === currentReq) {
          diagInFlight = null;
        }
      }
    })();
    if (!verifyLoad) {
      diagInFlight = currentReq;
    }
    return currentReq;
  };

  const startService = async (): Promise<OllamaDiagnosticSnapshot | null> => {
    if (!client.isSupported() || actionLock) {
      return state.diagnostic;
    }
    actionLock = true;
    setState({ busyAction: 'start_service', error: null });
    try {
      const diag = await client.startService();
      setState({ busyAction: null, diagnostic: diag });
      return diag;
    } catch (err) {
      setState({ busyAction: null, error: formatError(err) });
      return null;
    } finally {
      actionLock = false;
    }
  };

  const openOfficialDownload = async (): Promise<string | null> => {
    if (!client.isSupported() || actionLock) {
      return null;
    }
    actionLock = true;
    setState({ busyAction: 'open_download', error: null });
    try {
      const url = await client.openOfficialDownload();
      setState({ busyAction: null });
      return url;
    } catch (err) {
      setState({ busyAction: null, error: formatError(err) });
      return null;
    } finally {
      actionLock = false;
    }
  };

  const startModelPull = async (): Promise<OllamaPullStatus | null> => {
    if (!client.isSupported()) {
      return null;
    }
    // Single-flight guard prevents overlapping pull triggers from double-clicks.
    if (pullLock || state.pullStatus?.active) {
      return state.pullStatus;
    }
    pullLock = true;
    setState({ busyAction: 'start_pull', error: null });
    try {
      const pull = await client.startModelPull();
      setState({
        busyAction: null,
        pullStatus: pull,
      });
      if (!pull.active && pull.verified_ready) {
        const diag = await client.diagnose(false).catch(() => state.diagnostic);
        setState({ diagnostic: diag });
      }
      return pull;
    } catch (err) {
      setState({ busyAction: null, error: formatError(err) });
      return null;
    } finally {
      pullLock = false;
    }
  };

  const cancelModelPull = async (): Promise<OllamaPullStatus | null> => {
    if (!client.isSupported()) {
      return null;
    }
    setState({ busyAction: 'cancel_pull', error: null });
    try {
      const pull = await client.cancelModelPull();
      setState({ busyAction: null, pullStatus: pull });
      return pull;
    } catch (err) {
      setState({ busyAction: null, error: formatError(err) });
      return null;
    }
  };

  const applyPullProgress = (pull: OllamaPullStatus) => {
    const prevActive = state.pullStatus?.active ?? false;
    setState({
      pullStatus: pull,
      error: pull.error ?? (pull.phase === 'cancelled' ? null : state.error),
    });
    if (prevActive && !pull.active && pull.verified_ready) {
      void client
        .diagnose(false)
        .then((diag) => setState({ diagnostic: diag }))
        .catch(() => {});
    }
  };

  const ensureSubscribedAndChecked = (autoCheck: boolean) => {
    if (!client.isSupported()) {
      return;
    }
    if (!eventListeningStarted) {
      eventListeningStarted = true;
      void client
        .subscribePullProgress((pull) => applyPullProgress(pull))
        .catch(() => {
          eventListeningStarted = false;
        });
    }
    if (autoCheck && !autoChecked) {
      autoChecked = true;
      void refreshDiagnostic(false);
    }
  };

  return {
    getState: () => state,
    subscribe: (listener: (next: OllamaOnboardingControllerState) => void) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    ensureSubscribedAndChecked,
    refreshDiagnostic,
    startService,
    openOfficialDownload,
    startModelPull,
    cancelModelPull,
    applyPullProgress,
    clearError: () => setState({ error: null }),
  };
}

let sharedDesktopController: OllamaOnboardingController | null = null;

function getSharedDesktopController(): OllamaOnboardingController {
  if (!sharedDesktopController) {
    sharedDesktopController = createOllamaOnboardingController(new OllamaOnboardingClient());
  }
  return sharedDesktopController;
}

export function useOllamaOnboarding(
  runtime?: OllamaClientRuntime,
  options?: { autoCheck?: boolean },
): UseOllamaOnboardingResult {
  const controller = useMemo(
    () =>
      runtime
        ? createOllamaOnboardingController(new OllamaOnboardingClient(runtime))
        : getSharedDesktopController(),
    [runtime],
  );
  const [snap, setSnap] = useState<OllamaOnboardingControllerState>(() => controller.getState());
  const autoCheckTriggeredRef = useRef(false);

  useEffect(() => {
    setSnap(controller.getState());
    const unsubState = controller.subscribe(setSnap);
    if (!autoCheckTriggeredRef.current) {
      autoCheckTriggeredRef.current = true;
      controller.ensureSubscribedAndChecked(options?.autoCheck !== false);
    }
    return () => {
      unsubState();
    };
  }, [controller, options?.autoCheck]);

  const refreshDiagnostic = useCallback(
    (verifyLoad = false) => controller.refreshDiagnostic(verifyLoad),
    [controller],
  );
  const startService = useCallback(() => controller.startService(), [controller]);
  const openOfficialDownload = useCallback(() => controller.openOfficialDownload(), [controller]);
  const startModelPull = useCallback(() => controller.startModelPull(), [controller]);
  const cancelModelPull = useCallback(() => controller.cancelModelPull(), [controller]);
  const clearError = useCallback(() => controller.clearError(), [controller]);

  return {
    ...snap,
    refreshDiagnostic,
    startService,
    openOfficialDownload,
    startModelPull,
    cancelModelPull,
    clearError,
  };
}
