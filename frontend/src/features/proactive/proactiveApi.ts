/**
 * Native Tauri IPC wrappers & pure state helpers for Proactive Background Agents.
 * Mirrors `src-tauri/src/commands/proactive.rs` strictly — zero simulated briefings.
 */

import { isTauriRuntime } from '../../transport/JarvisTransport.ts';

export interface ProactiveAgentConfig {
  id: string;
  name: string;
  description: string;
  trigger_kind: 'schedule' | 'file_watch' | 'interval' | string;
  enabled: boolean;
  interval_minutes: number;
  schedule_cron: string | null;
  watch_target: string | null;
  last_run_at: string | null;
  last_status: string;
  runs_count: number;
}

export interface ProactiveBriefingItem {
  id: string;
  agent_id: string;
  agent_name: string;
  title: string;
  summary: string;
  details: Record<string, unknown>;
  severity: 'info' | 'warning' | 'alert' | string;
  read: boolean;
  created_at: string;
}

export interface ProactiveStatePayload {
  close_to_tray: boolean;
  paused: boolean;
  global_shortcut: string;
  active_agents_count: number;
  unread_briefings_count: number;
  agents: ProactiveAgentConfig[];
  briefings: ProactiveBriefingItem[];
}

export interface ProactiveHealthSummary {
  daemonModeLabel: string;
  activeAgentsCount: number;
  totalAgentsCount: number;
  unreadBriefingsCount: number;
  warningBriefingsCount: number;
}

export function summarizeProactiveState(
  state: ProactiveStatePayload | null | undefined
): ProactiveHealthSummary {
  if (!state) {
    return {
      daemonModeLabel: 'UNAVAILABLE',
      activeAgentsCount: 0,
      totalAgentsCount: 0,
      unreadBriefingsCount: 0,
      warningBriefingsCount: 0,
    };
  }
  const warningBriefingsCount = state.briefings.filter(
    (b) => !b.read && (b.severity === 'warning' || b.severity === 'alert')
  ).length;
  return {
    daemonModeLabel: state.paused
      ? 'EM PAUSA'
      : state.close_to_tray
        ? 'SYSTEM TRAY ATIVO'
        : 'ATIVO (JANELA)',
    activeAgentsCount: state.active_agents_count,
    totalAgentsCount: state.agents.length,
    unreadBriefingsCount: state.unread_briefings_count,
    warningBriefingsCount,
  };
}

export function formatProactiveTimestamp(iso?: string | null): string {
  if (!iso) return 'Ainda não executado';
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleString('pt-PT', {
    day: '2-digit',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
  });
}

async function tauriInvoke<T>(
  command: string,
  args?: Record<string, unknown>
): Promise<T> {
  const { invoke } = await import('@tauri-apps/api/core');
  return invoke<T>(command, args);
}

export async function invokeProactiveGetState(
  limit = 40
): Promise<{ ok: boolean; state?: ProactiveStatePayload; error?: string }> {
  if (!isTauriRuntime()) {
    return {
      ok: false,
      error:
        'Daemon nativo de Agentes Proativos indisponível fora do runtime desktop Tauri.',
    };
  }
  try {
    const state = await tauriInvoke<ProactiveStatePayload>('proactive_get_state', {
      limit,
    });
    return { ok: true, state };
  } catch (err: unknown) {
    return { ok: false, error: String(err) };
  }
}

export async function invokeProactiveToggleAgent(params: {
  agentId: string;
  enabled: boolean;
  intervalMinutes?: number;
  scheduleCron?: string | null;
}): Promise<{ ok: boolean; state?: ProactiveStatePayload; error?: string }> {
  if (!isTauriRuntime()) {
    return { ok: false, error: 'Runtime Tauri indisponível.' };
  }
  try {
    const state = await tauriInvoke<ProactiveStatePayload>('proactive_toggle_agent', {
      agentId: params.agentId,
      enabled: params.enabled,
      intervalMinutes: params.intervalMinutes ?? null,
      scheduleCron: params.scheduleCron ?? null,
    });
    return { ok: true, state };
  } catch (err: unknown) {
    return { ok: false, error: String(err) };
  }
}

export async function invokeProactiveRunAgentNow(
  agentId: string
): Promise<{
  ok: boolean;
  briefing?: ProactiveBriefingItem | null;
  error?: string;
}> {
  if (!isTauriRuntime()) {
    return { ok: false, error: 'Runtime Tauri indisponível.' };
  }
  try {
    const briefing = await tauriInvoke<ProactiveBriefingItem | null>(
      'proactive_run_agent_now',
      { agentId }
    );
    return { ok: true, briefing };
  } catch (err: unknown) {
    return { ok: false, error: String(err) };
  }
}

export async function invokeProactiveMarkBriefingRead(
  briefingId: string
): Promise<{ ok: boolean; state?: ProactiveStatePayload; error?: string }> {
  if (!isTauriRuntime()) {
    return { ok: false, error: 'Runtime Tauri indisponível.' };
  }
  try {
    const state = await tauriInvoke<ProactiveStatePayload>(
      'proactive_mark_briefing_read',
      { briefingId }
    );
    return { ok: true, state };
  } catch (err: unknown) {
    return { ok: false, error: String(err) };
  }
}

export async function invokeProactiveMarkAllBriefingsRead(): Promise<{
  ok: boolean;
  state?: ProactiveStatePayload;
  error?: string;
}> {
  if (!isTauriRuntime()) {
    return { ok: false, error: 'Runtime Tauri indisponível.' };
  }
  try {
    const state = await tauriInvoke<ProactiveStatePayload>(
      'proactive_mark_all_briefings_read'
    );
    return { ok: true, state };
  } catch (err: unknown) {
    return { ok: false, error: String(err) };
  }
}

export async function invokeProactiveSetSettings(settings: {
  closeToTray?: boolean;
  paused?: boolean;
}): Promise<{ ok: boolean; state?: ProactiveStatePayload; error?: string }> {
  if (!isTauriRuntime()) {
    return { ok: false, error: 'Runtime Tauri indisponível.' };
  }
  try {
    const state = await tauriInvoke<ProactiveStatePayload>('proactive_set_settings', {
      closeToTray: settings.closeToTray ?? null,
      paused: settings.paused ?? null,
    });
    return { ok: true, state };
  } catch (err: unknown) {
    return { ok: false, error: String(err) };
  }
}
