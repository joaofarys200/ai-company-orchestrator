export const OFFICIAL_OLLAMA_DOWNLOAD_URL = 'https://ollama.com/download';

export type OllamaDiagnosticState =
  | 'installed_and_ready'
  | 'installed_not_running'
  | 'not_installed'
  | 'model_missing'
  | 'model_unavailable'
  | 'service_unresponsive'
  | 'model_load_failed';

export type OllamaPullPhase =
  | 'idle'
  | 'starting_service'
  | 'downloading'
  | 'verifying'
  | 'completed'
  | 'cancelled'
  | 'failed';

export interface OllamaDiagnosticSnapshot {
  state: OllamaDiagnosticState;
  binary_installed: boolean;
  binary_path: string | null;
  service_running: boolean;
  service_responsive: boolean;
  endpoint: string;
  target_model: string;
  model_present: boolean;
  model_available: boolean;
  model_loaded: boolean;
  installed_models: string[];
  summary: string;
  detail: string | null;
  recommended_action: string;
  official_download_url: string;
}

export interface OllamaPullStatus {
  phase: OllamaPullPhase;
  active: boolean;
  model: string;
  status_text: string;
  digest: string | null;
  completed_bytes: number;
  total_bytes: number;
  percent: number | null;
  verified_ready: boolean;
  cancelled: boolean;
  error: string | null;
}

export interface OllamaClientRuntime {
  isDesktop: () => boolean;
  invoke: <T>(command: string, args?: Record<string, unknown>) => Promise<T>;
  listenJarvisEvent: (
    handler: (payload: Record<string, unknown>) => void,
  ) => Promise<() => void>;
}

function detectDesktopRuntime(): boolean {
  if (typeof globalThis === 'undefined') {
    return false;
  }
  const g = globalThis as {
    __TAURI_INTERNALS__?: unknown;
    __TAURI__?: unknown;
    location?: { protocol?: string; hostname?: string };
    window?: {
      __TAURI_INTERNALS__?: unknown;
      __TAURI__?: unknown;
      location?: { protocol?: string; hostname?: string };
    };
  };
  if (
    Boolean(g.__TAURI_INTERNALS__) ||
    Boolean(g.__TAURI__) ||
    Boolean(g.window?.__TAURI_INTERNALS__) ||
    Boolean(g.window?.__TAURI__)
  ) {
    return true;
  }
  const loc = g.window?.location ?? g.location;
  const protocol = loc?.protocol?.toLowerCase() ?? '';
  const hostname = loc?.hostname?.toLowerCase() ?? '';
  return (
    protocol === 'tauri:' ||
    protocol === 'ipc:' ||
    hostname === 'tauri.localhost' ||
    hostname === 'ipc.localhost' ||
    hostname.endsWith('.tauri.localhost')
  );
}

export function createDefaultOllamaRuntime(): OllamaClientRuntime {
  return {
    isDesktop: detectDesktopRuntime,
    invoke: async <T>(command: string, args?: Record<string, unknown>): Promise<T> => {
      const mod = await import('@tauri-apps/api/core');
      return mod.invoke<T>(command, args);
    },
    listenJarvisEvent: async (handler) => {
      const mod = await import('@tauri-apps/api/event');
      const unlisten = await mod.listen<unknown>('jarvis:event', (ev) => {
        if (ev.payload && typeof ev.payload === 'object' && !Array.isArray(ev.payload)) {
          handler(ev.payload as Record<string, unknown>);
        }
      });
      return unlisten;
    },
  };
}

export class OllamaOnboardingClient {
  private readonly runtime: OllamaClientRuntime;

  constructor(runtime: OllamaClientRuntime = createDefaultOllamaRuntime()) {
    this.runtime = runtime;
  }

  isSupported(): boolean {
    return this.runtime.isDesktop();
  }

  async diagnose(verifyLoad = false): Promise<OllamaDiagnosticSnapshot> {
    return this.runtime.invoke<OllamaDiagnosticSnapshot>('ollama_diagnose_status', {
      verifyLoad,
    });
  }

  async startService(): Promise<OllamaDiagnosticSnapshot> {
    return this.runtime.invoke<OllamaDiagnosticSnapshot>('ollama_start_service');
  }

  async openOfficialDownload(): Promise<string> {
    return this.runtime.invoke<string>('ollama_open_official_download');
  }

  async startModelPull(): Promise<OllamaPullStatus> {
    return this.runtime.invoke<OllamaPullStatus>('ollama_start_model_pull');
  }

  async cancelModelPull(): Promise<OllamaPullStatus> {
    return this.runtime.invoke<OllamaPullStatus>('ollama_cancel_model_pull');
  }

  async getPullStatus(): Promise<OllamaPullStatus> {
    return this.runtime.invoke<OllamaPullStatus>('ollama_get_pull_status');
  }

  async subscribePullProgress(
    onProgress: (status: OllamaPullStatus) => void,
  ): Promise<() => void> {
    return this.runtime.listenJarvisEvent((payload) => {
      if (
        payload.type === 'ollama_pull_progress' &&
        payload.pull &&
        typeof payload.pull === 'object'
      ) {
        onProgress(payload.pull as OllamaPullStatus);
      }
    });
  }
}

export function formatBytesCompact(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return '0 B';
  }
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let idx = 0;
  let value = bytes;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return `${value >= 10 || idx === 0 ? value.toFixed(0) : value.toFixed(1)} ${units[idx]}`;
}

export function describeDiagnosticState(state: OllamaDiagnosticState): {
  title: string;
  tone: 'emerald' | 'amber' | 'rose';
  shortLabel: string;
} {
  switch (state) {
    case 'installed_and_ready':
      return {
        title: 'Ollama e modelo local prontos',
        tone: 'emerald',
        shortLabel: 'IA Local Pronta',
      };
    case 'installed_not_running':
      return {
        title: 'Ollama instalado, serviço desligado',
        tone: 'amber',
        shortLabel: 'Iniciar Ollama',
      };
    case 'not_installed':
      return {
        title: 'Ollama não instalado',
        tone: 'rose',
        shortLabel: 'Instalar Ollama',
      };
    case 'model_missing':
      return {
        title: 'Modelo qwen3.5:9b em falta',
        tone: 'amber',
        shortLabel: 'Descarregar Modelo',
      };
    case 'model_unavailable':
      return {
        title: 'Modelo local incompleto ou indisponível',
        tone: 'amber',
        shortLabel: 'Reparar Modelo',
      };
    case 'service_unresponsive':
      return {
        title: 'Serviço Ollama sem resposta',
        tone: 'rose',
        shortLabel: 'Ollama Sem Resposta',
      };
    case 'model_load_failed':
      return {
        title: 'Falha ao carregar o modelo em memória/GPU',
        tone: 'rose',
        shortLabel: 'Erro de Carga IA',
      };
  }
}
