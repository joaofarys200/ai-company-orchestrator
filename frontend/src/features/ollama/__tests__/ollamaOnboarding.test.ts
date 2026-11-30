import assert from 'node:assert/strict';
import test from 'node:test';
import {
  OFFICIAL_OLLAMA_DOWNLOAD_URL,
  OllamaOnboardingClient,
  describeDiagnosticState,
  formatBytesCompact,
  type OllamaClientRuntime,
  type OllamaDiagnosticSnapshot,
  type OllamaDiagnosticState,
  type OllamaPullStatus,
} from '../ollamaApi.ts';
import { createOllamaOnboardingController } from '../useOllamaOnboarding.ts';

function makeSnapshot(state: OllamaDiagnosticState, overrides?: Partial<OllamaDiagnosticSnapshot>): OllamaDiagnosticSnapshot {
  return {
    state,
    binary_installed: state !== 'not_installed',
    binary_path: state === 'not_installed' ? null : 'C:\\Users\\test\\AppData\\Local\\Programs\\Ollama\\ollama.exe',
    service_running: state === 'installed_and_ready' || state === 'model_missing' || state === 'model_unavailable' || state === 'model_load_failed' || state === 'service_unresponsive',
    service_responsive: state === 'installed_and_ready' || state === 'model_missing' || state === 'model_unavailable' || state === 'model_load_failed',
    endpoint: 'http://127.0.0.1:11434',
    target_model: 'qwen3.5:9b',
    model_present: state === 'installed_and_ready' || state === 'model_unavailable' || state === 'model_load_failed',
    model_available: state === 'installed_and_ready' || state === 'model_load_failed',
    model_loaded: state === 'installed_and_ready',
    installed_models: state === 'installed_and_ready' ? ['qwen3.5:9b'] : [],
    summary: `Estado: ${state}`,
    detail: null,
    recommended_action: 'ready',
    official_download_url: OFFICIAL_OLLAMA_DOWNLOAD_URL,
    ...overrides,
  };
}

function createMockRuntime(initialState: OllamaDiagnosticState) {
  let diagState = initialState;
  let pullStatus: OllamaPullStatus = {
    phase: 'idle',
    active: false,
    model: 'qwen3.5:9b',
    status_text: 'A aguardar ação do utilizador.',
    digest: null,
    completed_bytes: 0,
    total_bytes: 0,
    percent: null,
    verified_ready: false,
    cancelled: false,
    error: null,
  };
  let startPullCount = 0;
  let startServiceCount = 0;
  let openDownloadCount = 0;
  const listeners = new Set<(payload: Record<string, unknown>) => void>();

  const emitProgress = (status: OllamaPullStatus) => {
    pullStatus = status;
    for (const fn of listeners) {
      fn({ type: 'ollama_pull_progress', pull: status });
    }
  };

  const runtime: OllamaClientRuntime = {
    isDesktop: () => true,
    listenJarvisEvent: async (handler) => {
      listeners.add(handler);
      return () => listeners.delete(handler);
    },
    invoke: async <T>(command: string, _args?: Record<string, unknown>): Promise<T> => {
      switch (command) {
        case 'ollama_diagnose_status':
          return makeSnapshot(diagState) as T;
        case 'ollama_start_service':
          startServiceCount += 1;
          diagState = 'model_missing';
          return makeSnapshot(diagState) as T;
        case 'ollama_open_official_download':
          openDownloadCount += 1;
          return OFFICIAL_OLLAMA_DOWNLOAD_URL as T;
        case 'ollama_start_model_pull':
          startPullCount += 1;
          if (diagState === 'installed_and_ready') {
            pullStatus = {
              ...pullStatus,
              phase: 'completed',
              active: false,
              percent: 100,
              verified_ready: true,
              cancelled: false,
            };
            return pullStatus as T;
          }
          pullStatus = {
            ...pullStatus,
            phase: 'downloading',
            active: true,
            status_text: 'pulling manifest',
            completed_bytes: 250,
            total_bytes: 1000,
            percent: 25,
            cancelled: false,
          };
          return pullStatus as T;
        case 'ollama_cancel_model_pull':
          pullStatus = {
            ...pullStatus,
            phase: 'cancelled',
            active: false,
            cancelled: true,
            status_text: 'Descarga cancelada.',
          };
          return pullStatus as T;
        case 'ollama_get_pull_status':
          return pullStatus as T;
        default:
          throw new Error(`Unexpected command: ${command}`);
      }
    },
  };

  return {
    runtime,
    setDiagState: (next: OllamaDiagnosticState) => {
      diagState = next;
    },
    emitProgress,
    getCounts: () => ({ startPullCount, startServiceCount, openDownloadCount }),
  };
}

test('describes all 7 diagnostic states with distinct titles and tones', () => {
  const states: OllamaDiagnosticState[] = [
    'installed_and_ready',
    'installed_not_running',
    'not_installed',
    'model_missing',
    'model_unavailable',
    'service_unresponsive',
    'model_load_failed',
  ];

  const titles = new Set<string>();
  for (const s of states) {
    const desc = describeDiagnosticState(s);
    assert.ok(desc.title.length > 0);
    assert.ok(desc.shortLabel.length > 0);
    titles.add(desc.title);
  }
  assert.equal(titles.size, 7);
});

test('handles NotInstalled -> OpenOfficialDownload -> InstalledNotRunning -> StartService flow', async () => {
  const mock = createMockRuntime('not_installed');
  const controller = createOllamaOnboardingController(new OllamaOnboardingClient(mock.runtime));

  const d1 = await controller.refreshDiagnostic();
  assert.equal(d1?.state, 'not_installed');

  const dlUrl = await controller.openOfficialDownload();
  assert.equal(dlUrl, OFFICIAL_OLLAMA_DOWNLOAD_URL);
  assert.equal(mock.getCounts().openDownloadCount, 1);

  mock.setDiagState('installed_not_running');
  const d2 = await controller.refreshDiagnostic();
  assert.equal(d2?.state, 'installed_not_running');

  const d3 = await controller.startService();
  assert.equal(d3?.state, 'model_missing');
  assert.equal(mock.getCounts().startServiceCount, 1);
});

test('supports model pull single-flight guard, cancel, resume, and ready confirmation', async () => {
  const mock = createMockRuntime('model_missing');
  const client = new OllamaOnboardingClient(mock.runtime);
  const controller = createOllamaOnboardingController(client);
  await controller.refreshDiagnostic();

  // Trigger two concurrent pull calls -> second call reuses active state without re-invoking pull.
  const p1 = await controller.startModelPull();
  assert.equal(p1?.active, true);
  assert.equal(p1?.phase, 'downloading');

  const pDup = await controller.startModelPull();
  assert.equal(pDup?.active, true);
  assert.equal(mock.getCounts().startPullCount, 1);

  // Cancel pull cleanly
  const pCancel = await controller.cancelModelPull();
  assert.equal(pCancel?.active, false);
  assert.equal(pCancel?.phase, 'cancelled');

  // Resume pull
  const pResume = await controller.startModelPull();
  assert.equal(pResume?.active, true);
  assert.equal(mock.getCounts().startPullCount, 2);

  // Simulate completion + verification event
  mock.setDiagState('installed_and_ready');
  controller.applyPullProgress({
    phase: 'completed',
    active: false,
    model: 'qwen3.5:9b',
    status_text: 'Modelo verificado e pronto.',
    digest: 'sha256:abc',
    completed_bytes: 1000,
    total_bytes: 1000,
    percent: 100,
    verified_ready: true,
    cancelled: false,
    error: null,
  });

  // Allow background diagnose refresh triggered on completion to settle
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(controller.getState().diagnostic?.state, 'installed_and_ready');
  assert.equal(controller.getState().pullStatus?.verified_ready, true);
});

test('formats compact byte sizes accurately', () => {
  assert.equal(formatBytesCompact(0), '0 B');
  assert.equal(formatBytesCompact(512), '512 B');
  assert.equal(formatBytesCompact(1024 * 1024 * 2.5), '2.5 MB');
});
