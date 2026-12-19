import { isTauriRuntime, type JarvisTransport } from './JarvisTransport.ts';
import {
  TauriTransportAdapter,
  type TauriTransportAdapterConfig,
} from './TauriTransportAdapter.ts';
// Non-Tauri browser & Playwright E2E test harness fallback; never instantiated inside Tauri WebView2.
import {
  WebSocketTransportAdapter,
  type WebSocketTransportAdapterConfig,
} from './WebSocketTransportAdapter.ts';

export type DefaultTransportConfig = WebSocketTransportAdapterConfig &
  TauriTransportAdapterConfig & {
    forceBackend?: 'auto' | 'tauri' | 'websocket';
  };

export function createDefaultTransport(config: DefaultTransportConfig = {}): JarvisTransport {
  const mode = config.forceBackend ?? 'auto';
  const explicitTestHarness = Boolean(config.createWebSocket || config.wsUrl);
  const useWebSocketHarness =
    mode === 'websocket' || (mode === 'auto' && !isTauriRuntime() && explicitTestHarness);
  if (useWebSocketHarness) {
    return new WebSocketTransportAdapter(config);
  }
  return new TauriTransportAdapter(config);
}
