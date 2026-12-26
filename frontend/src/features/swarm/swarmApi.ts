/**
 * Pure helpers & Tauri IPC wrappers for Parallel Agent Swarms.
 * All execution flows through the authoritative Rust ActionBus & PermissionGateway.
 */

import type {
  OrchestrationRunData,
  OrchestrationStepData,
} from '../../protocol/websocket.ts';
import { isTauriRuntime } from '../../transport/JarvisTransport.ts';

export type SwarmRoleKey =
  | 'research'
  | 'coding'
  | 'browser_qa'
  | 'computer_inspect'
  | 'document';

export type SwarmReasoningMode = 'auto' | 'fast' | 'deep' | 'off';
export type SwarmLlmProvider = 'auto' | 'gemini' | 'ollama';

export interface SwarmLlmStatus {
  requested_reasoning_mode: string;
  reasoning_mode: SwarmReasoningMode | string;
  requested_provider: string;
  resolved_provider: 'gemini' | 'ollama' | 'none' | string;
  resolved_model: string | null;
  llm_concurrency: number;
  vram_guard_active: boolean;
  gemini_configured: boolean;
  gemini_model: string;
  ollama_model: string;
}

export function describeSwarmEnginePolicy(
  status: SwarmLlmStatus | null | undefined
): { label: string; detail: string; tone: 'cloud' | 'local' | 'muted' } {
  if (!status) {
    return {
      label: 'Motor LLM: UNAVAILABLE',
      detail: 'Aguarda ligação ao runtime Tauri.',
      tone: 'muted',
    };
  }
  if (status.reasoning_mode === 'off' || status.resolved_provider === 'none') {
    return {
      label: 'Só Recolha Factual',
      detail: 'Sem chamadas LLM — apenas ferramentas paralelas determinísticas.',
      tone: 'muted',
    };
  }
  if (status.resolved_provider === 'gemini') {
    const modeLabel = status.reasoning_mode === 'deep' ? 'Profundo (Especialistas)' : 'Rápido (1 Síntese)';
    return {
      label: `Gemini Cloud · ${status.resolved_model || status.gemini_model} · Paralelo ${status.llm_concurrency}x`,
      detail: `${modeLabel} com paralelismo real na cloud.`,
      tone: 'cloud',
    };
  }
  const modeLabel = status.reasoning_mode === 'deep' ? 'Profundo (1x GPU)' : 'Rápido (1 Síntese)';
  return {
    label: `Ollama Local · ${status.resolved_model || status.ollama_model} · Proteção VRAM 1x`,
    detail: `${modeLabel} com semáforo de VRAM para evitar offload em GPUs de 8 GB.`,
    tone: 'local',
  };
}

export interface SwarmRoleOption {
  id: SwarmRoleKey;
  label: string;
  agentLabel: string;
  description: string;
  waveHint: string;
  defaultSelected: boolean;
}

export const SWARM_ROLE_OPTIONS: readonly SwarmRoleOption[] = [
  {
    id: 'research',
    label: 'Pesquisa & Conhecimento',
    agentLabel: 'Alex · Vault / Estudos',
    description: 'Pesquisa notas, documentos e requisitos num contexto isolado.',
    waveHint: 'Onda 1 (Paralelo)',
    defaultSelected: true,
  },
  {
    id: 'coding',
    label: 'Código & Arquitetura',
    agentLabel: 'Devon · Workspace',
    description: 'Inspeciona projetos, estrutura e dependências em simultâneo.',
    waveHint: 'Onda 1 (Paralelo)',
    defaultSelected: true,
  },
  {
    id: 'browser_qa',
    label: 'Validação Browser / QA',
    agentLabel: 'Quinn · Browser & UIA',
    description: 'Observa o estado visual/DOM e valida critérios sem interferir nos pares.',
    waveHint: 'Onda 1 (Paralelo)',
    defaultSelected: true,
  },
  {
    id: 'computer_inspect',
    label: 'Perceção de Ecrã',
    agentLabel: 'Computer Agent · Win32',
    description: 'Captura janelas ativas e alvos UIA read-only como evidência.',
    waveHint: 'Onda 1 (Paralelo)',
    defaultSelected: false,
  },
  {
    id: 'document',
    label: 'Síntese & Documento Final',
    agentLabel: 'Clara · Consolidação',
    description: 'Agrega os outputs de todos os subagentes num entregável estruturado.',
    waveHint: 'Onda 2 (Agregação)',
    defaultSelected: true,
  },
] as const;

export interface SwarmWaveGroup {
  waveIndex: number;
  label: string;
  steps: OrchestrationStepData[];
  runningCount: number;
  succeededCount: number;
  failedCount: number;
  isParallelWave: boolean;
}

/**
 * Groups swarm steps deterministically by `wave_index` (falling back to dependency depth).
 */
export function groupSwarmStepsByWave(
  steps: readonly OrchestrationStepData[]
): SwarmWaveGroup[] {
  const byWave = new Map<number, OrchestrationStepData[]>();

  for (const step of steps) {
    const inferredWave =
      typeof step.wave_index === 'number' && Number.isFinite(step.wave_index)
        ? Math.max(0, Math.floor(step.wave_index))
        : (step.depends_on?.length ?? 0) > 0
          ? 1
          : 0;
    const list = byWave.get(inferredWave) ?? [];
    list.push(step);
    byWave.set(inferredWave, list);
  }

  return Array.from(byWave.entries())
    .sort(([a], [b]) => a - b)
    .map(([waveIndex, waveSteps]) => {
      let runningCount = 0;
      let succeededCount = 0;
      let failedCount = 0;
      for (const s of waveSteps) {
        const st = String(s.status || '').toUpperCase();
        if (st === 'RUNNING' || st === 'ACCEPTED') runningCount += 1;
        else if (st === 'SUCCEEDED') succeededCount += 1;
        else if (st === 'FAILED' || st === 'REJECTED') failedCount += 1;
      }
      return {
        waveIndex,
        label:
          waveIndex === 0
            ? 'Onda 1 · Execução Paralela'
            : `Onda ${waveIndex + 1} · Síntese & Continuação`,
        steps: waveSteps,
        runningCount,
        succeededCount,
        failedCount,
        isParallelWave: waveSteps.length > 1,
      };
    });
}

export interface SwarmRunSummaryMetrics {
  totalSteps: number;
  runningSteps: number;
  succeededSteps: number;
  failedSteps: number;
  cancelledSteps: number;
  waitingApprovalSteps: number;
  totalWaves: number;
  isParallelSwarm: boolean;
  progressPct: number;
}

export function deriveSwarmRunMetrics(
  run: OrchestrationRunData | null | undefined
): SwarmRunSummaryMetrics {
  if (!run || !Array.isArray(run.steps)) {
    return {
      totalSteps: 0,
      runningSteps: 0,
      succeededSteps: 0,
      failedSteps: 0,
      cancelledSteps: 0,
      waitingApprovalSteps: 0,
      totalWaves: 0,
      isParallelSwarm: false,
      progressPct: 0,
    };
  }
  const waves = groupSwarmStepsByWave(run.steps);
  let runningSteps = 0;
  let succeededSteps = 0;
  let failedSteps = 0;
  let cancelledSteps = 0;
  let waitingApprovalSteps = 0;
  for (const s of run.steps) {
    const st = String(s.status || '').toUpperCase();
    if (st === 'RUNNING' || st === 'ACCEPTED') runningSteps += 1;
    else if (st === 'SUCCEEDED') succeededSteps += 1;
    else if (st === 'FAILED' || st === 'REJECTED') failedSteps += 1;
    else if (st === 'CANCELLED') cancelledSteps += 1;
    else if (st === 'WAITING_APPROVAL') waitingApprovalSteps += 1;
  }
  return {
    totalSteps: run.steps.length,
    runningSteps,
    succeededSteps,
    failedSteps,
    cancelledSteps,
    waitingApprovalSteps,
    totalWaves: Math.max(waves.length, run.total_waves ?? 0),
    isParallelSwarm:
      run.execution_mode === 'parallel_swarm' || waves.some((w) => w.isParallelWave),
    progressPct:
      typeof run.progress_percentage === 'number'
        ? Math.max(0, Math.min(100, Math.round(run.progress_percentage)))
        : run.steps.length > 0
          ? Math.round((succeededSteps / run.steps.length) * 100)
          : 0,
  };
}

export interface SwarmLaunchInput {
  goal: string;
  roles?: SwarmRoleKey[];
  maxConcurrency?: number;
  includeBrowserQa?: boolean;
  includeDocumentSynthesis?: boolean;
  autoExecute?: boolean;
  reasoningMode?: SwarmReasoningMode;
  llmProvider?: SwarmLlmProvider;
}

export interface SwarmLaunchResult {
  ok: boolean;
  run_id?: string;
  status?: string;
  operation_id?: string | null;
  run?: OrchestrationRunData;
  execution_started?: boolean;
  awaiting_approval?: boolean;
  error?: string;
}

async function tauriInvoke<T>(
  command: string,
  args?: Record<string, unknown>
): Promise<T> {
  const { invoke } = await import('@tauri-apps/api/core');
  return invoke<T>(command, args);
}

export async function invokeSwarmLaunch(
  input: SwarmLaunchInput
): Promise<SwarmLaunchResult> {
  if (!isTauriRuntime()) {
    return {
      ok: false,
      error:
        'Runtime desktop Tauri indisponível neste navegador. Inicia o JARVIS OS nativo para executar Agent Swarms reais.',
    };
  }
  try {
    const res = await tauriInvoke<{
      run_id: string;
      status: string;
      operation_id?: string | null;
      run: OrchestrationRunData;
      execution_started: boolean;
      awaiting_approval: boolean;
    }>('swarm_launch', {
      payload: {
        goal: input.goal,
        roles: input.roles,
        maxConcurrency: input.maxConcurrency ?? 4,
        includeBrowserQa: input.includeBrowserQa ?? true,
        includeDocumentSynthesis: input.includeDocumentSynthesis ?? true,
        autoExecute: input.autoExecute ?? true,
        reasoningMode: input.reasoningMode ?? 'auto',
        llmProvider: input.llmProvider ?? 'auto',
      },
    });
    return { ok: true, ...res };
  } catch (err: unknown) {
    const msg =
      typeof err === 'object' && err !== null && 'message' in err
        ? String((err as { message?: unknown }).message)
        : String(err);
    return { ok: false, error: msg };
  }
}

export async function invokeSwarmListRuns(
  limit = 20
): Promise<{ ok: boolean; runs: OrchestrationRunData[]; error?: string }> {
  if (!isTauriRuntime()) {
    return { ok: false, runs: [], error: 'Runtime Tauri indisponível.' };
  }
  try {
    const res = await tauriInvoke<{ runs?: OrchestrationRunData[] }>('swarm_list_runs', {
      limit,
    });
    return { ok: true, runs: Array.isArray(res?.runs) ? res.runs : [] };
  } catch (err: unknown) {
    return { ok: false, runs: [], error: String(err) };
  }
}

export async function invokeSwarmCancelRun(
  runId: string,
  stepId?: string,
  reason?: string
): Promise<{ ok: boolean; error?: string }> {
  if (!isTauriRuntime()) {
    return { ok: false, error: 'Runtime Tauri indisponível.' };
  }
  try {
    await tauriInvoke('swarm_cancel_run', {
      runId,
      stepId: stepId ?? null,
      reason: reason ?? null,
    });
    return { ok: true };
  } catch (err: unknown) {
    return { ok: false, error: String(err) };
  }
}

export async function invokeSwarmLlmStatus(params?: {
  reasoningMode?: SwarmReasoningMode;
  llmProvider?: SwarmLlmProvider;
  maxConcurrency?: number;
}): Promise<{ ok: boolean; status?: SwarmLlmStatus; error?: string }> {
  if (!isTauriRuntime()) {
    return { ok: false, error: 'Runtime Tauri indisponível.' };
  }
  try {
    const status = await tauriInvoke<SwarmLlmStatus>('swarm_llm_status', {
      reasoningMode: params?.reasoningMode ?? 'auto',
      llmProvider: params?.llmProvider ?? 'auto',
      maxConcurrency: params?.maxConcurrency ?? 4,
    });
    return { ok: true, status };
  } catch (err: unknown) {
    return { ok: false, error: String(err) };
  }
}
