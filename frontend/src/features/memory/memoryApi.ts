/**
 * Native Tauri IPC bindings for JARVIS OS Continuous Personal Memory.
 * All memories are stored locally in Rust SQLite (`personal_memories`).
 */

import { isTauriRuntime } from '../../transport/JarvisTransport';

export type PersonalMemoryCategory =
  | 'preference'
  | 'project'
  | 'study'
  | 'workflow'
  | 'fact';

export interface PersonalMemoryRecord {
  id: string;
  category: PersonalMemoryCategory | string;
  title: string;
  content: string;
  tags: string[];
  source: string;
  importance: number;
  pinned: boolean;
  recall_count: number;
  last_recalled_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface PersonalMemoryUpsertInput {
  id?: string;
  category?: PersonalMemoryCategory;
  title: string;
  content: string;
  tags?: string[];
  source?: string;
  importance?: number;
  pinned?: boolean;
}

export interface PersonalMemorySettings {
  auto_recall_enabled: boolean;
  auto_capture_enabled: boolean;
  allow_cloud_context: boolean;
}

export const MEMORY_CATEGORY_META: Record<
  PersonalMemoryCategory,
  { label: string; badgeClass: string }
> = {
  preference: {
    label: 'Preferência',
    badgeClass: 'border-[#e2a878]/35 bg-[#e2a878]/14 text-[#fae1ca]',
  },
  project: {
    label: 'Projeto',
    badgeClass: 'border-[#38bdf8]/35 bg-[#38bdf8]/14 text-[#bae6fd]',
  },
  study: {
    label: 'Estudo',
    badgeClass: 'border-[#30d158]/35 bg-[#30d158]/14 text-[#bbf7d0]',
  },
  workflow: {
    label: 'Rotina',
    badgeClass: 'border-[#bf5af2]/35 bg-[#bf5af2]/14 text-[#e9d5ff]',
  },
  fact: {
    label: 'Facto',
    badgeClass: 'border-white/15 bg-white/[0.06] text-[#d1d1d6]',
  },
};

async function tauriInvoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T> {
  if (!isTauriRuntime()) {
    throw new Error('Memória Pessoal requer o runtime nativo Tauri 2.');
  }
  const { invoke } = await import('@tauri-apps/api/core');
  return invoke<T>(cmd, args);
}

export async function invokeMemoryList(options?: {
  category?: string;
  query?: string;
  limit?: number;
}): Promise<PersonalMemoryRecord[]> {
  return tauriInvoke<PersonalMemoryRecord[]>('memory_list', {
    category: options?.category ?? null,
    query: options?.query ?? null,
    limit: options?.limit ?? 150,
  });
}

export async function invokeMemoryUpsert(
  input: PersonalMemoryUpsertInput
): Promise<PersonalMemoryRecord> {
  return tauriInvoke<PersonalMemoryRecord>('memory_upsert', {
    input: {
      id: input.id ?? null,
      category: input.category ?? 'fact',
      title: input.title,
      content: input.content,
      tags: input.tags ?? [],
      source: input.source ?? 'manual',
      importance: input.importance ?? 3,
      pinned: input.pinned ?? false,
    },
  });
}

export async function invokeMemoryDelete(memoryId: string): Promise<boolean> {
  return tauriInvoke<boolean>('memory_delete', { memoryId });
}

export async function invokeMemoryTogglePin(
  memoryId: string,
  pinned: boolean
): Promise<PersonalMemoryRecord | null> {
  return tauriInvoke<PersonalMemoryRecord | null>('memory_toggle_pin', {
    memoryId,
    pinned,
  });
}

export async function invokeMemoryGetSettings(): Promise<PersonalMemorySettings> {
  return tauriInvoke<PersonalMemorySettings>('memory_get_settings');
}

export async function invokeMemorySetSettings(
  settings: PersonalMemorySettings
): Promise<PersonalMemorySettings> {
  return tauriInvoke<PersonalMemorySettings>('memory_set_settings', {
    settings: {
      autoRecallEnabled: settings.auto_recall_enabled,
      autoCaptureEnabled: settings.auto_capture_enabled,
      allowCloudContext: settings.allow_cloud_context,
    },
  });
}

export async function invokeMemoryClearAll(): Promise<number> {
  return tauriInvoke<number>('memory_clear_all');
}
