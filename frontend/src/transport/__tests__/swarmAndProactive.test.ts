import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';
import { fileURLToPath } from 'node:url';

import {
  buildProactiveSpatialBoard,
  buildSwarmSpatialBoard,
} from '../../features/board/boardBuilders.ts';
import {
  deriveSwarmRunMetrics,
  describeSwarmEnginePolicy,
  groupSwarmStepsByWave,
  SWARM_ROLE_OPTIONS,
} from '../../features/swarm/swarmApi.ts';
import {
  formatProactiveTimestamp,
  summarizeProactiveState,
} from '../../features/proactive/proactiveApi.ts';
import { OperationSyncStoreManager } from '../../features/sync/operationSyncStore.ts';
import type { OrchestrationRunData } from '../../protocol/websocket.ts';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SRC_ROOT = path.resolve(__dirname, '../..');

describe('Agent Swarms & Proactive Background Agents Contracts', () => {
  it('groups parallel swarm steps into deterministic DAG waves and preserves isolated subagent metadata in OperationSyncStore', () => {
    const sampleRun: OrchestrationRunData = {
      run_id: 'run_swarm_001',
      status: 'RUNNING',
      progress_percentage: 50,
      execution_mode: 'parallel_swarm',
      max_concurrency: 4,
      active_wave: 0,
      total_waves: 2,
      active_subagents: 2,
      final_summary: null,
      plan: {
        goal: 'Auditar projeto, validar browser e sintetizar relatório',
      },
      steps: [
        {
          step_id: 'sub_research',
          title: 'Pesquisa de Conhecimento',
          owner_agent: 'alex',
          module: 'knowledge',
          action: 'knowledge.search',
          status: 'SUCCEEDED',
          depends_on: [],
          mutating: false,
          risk_level: 'READ_ONLY',
          attempt_count: 1,
          wave_index: 0,
          subagent_id: 'swarm_research_01',
          context_scope: 'isolated:research',
          duration_ms: 410,
        },
        {
          step_id: 'sub_coding',
          title: 'Inspeção de Código',
          owner_agent: 'devon',
          module: 'project',
          action: 'project.list',
          status: 'RUNNING',
          depends_on: [],
          mutating: false,
          risk_level: 'READ_ONLY',
          attempt_count: 1,
          wave_index: 0,
          subagent_id: 'swarm_coding_02',
          context_scope: 'isolated:coding',
        },
        {
          step_id: 'sub_browser_qa',
          title: 'Validação Browser QA',
          owner_agent: 'quinn',
          module: 'computer',
          action: 'computer.perceive',
          status: 'RUNNING',
          depends_on: [],
          mutating: false,
          risk_level: 'READ_ONLY',
          attempt_count: 1,
          wave_index: 0,
          subagent_id: 'swarm_qa_03',
          context_scope: 'isolated:browser_qa',
        },
        {
          step_id: 'sub_document',
          title: 'Documento Final',
          owner_agent: 'clara',
          module: 'mission',
          action: 'mission.query',
          status: 'PENDING',
          depends_on: ['sub_research', 'sub_coding', 'sub_browser_qa'],
          mutating: false,
          risk_level: 'READ_ONLY',
          attempt_count: 0,
          wave_index: 1,
          subagent_id: 'swarm_doc_04',
          context_scope: 'isolated:document',
        },
      ],
    };

    const waves = groupSwarmStepsByWave(sampleRun.steps);
    assert.equal(waves.length, 2);
    assert.equal(waves[0].waveIndex, 0);
    assert.equal(waves[0].steps.length, 3);
    assert.equal(waves[0].isParallelWave, true);
    assert.equal(waves[0].runningCount, 2);
    assert.equal(waves[0].succeededCount, 1);

    assert.equal(waves[1].waveIndex, 1);
    assert.equal(waves[1].steps.length, 1);
    assert.equal(waves[1].isParallelWave, false);

    const metrics = deriveSwarmRunMetrics(sampleRun);
    assert.equal(metrics.totalSteps, 4);
    assert.equal(metrics.runningSteps, 2);
    assert.equal(metrics.succeededSteps, 1);
    assert.equal(metrics.totalWaves, 2);
    assert.equal(metrics.isParallelSwarm, true);
    assert.equal(metrics.progressPct, 50);

    const store = new OperationSyncStoreManager();
    assert.equal(store.ingestOrchestrationStatus(sampleRun), 'applied');
    const saved = store.getSnapshot().orchestrationRunsById['run_swarm_001'];
    assert.equal(saved.execution_mode, 'parallel_swarm');
    assert.equal(saved.steps[0].context_scope, 'isolated:research');
    assert.equal(SWARM_ROLE_OPTIONS.length, 5);
  });

  it('summarizes proactive daemon state honestly and builds swarm/proactive spatial boards', () => {
    const unavailable = summarizeProactiveState(null);
    assert.equal(unavailable.daemonModeLabel, 'UNAVAILABLE');
    assert.equal(unavailable.activeAgentsCount, 0);

    const active = summarizeProactiveState({
      close_to_tray: true,
      paused: false,
      global_shortcut: 'Alt+Space',
      active_agents_count: 3,
      unread_briefings_count: 2,
      agents: [
        {
          id: 'daily_briefing',
          name: 'Briefing Diário',
          description: 'desc',
          trigger_kind: 'schedule',
          enabled: true,
          interval_minutes: 360,
          schedule_cron: '30 8 * * *',
          watch_target: null,
          last_run_at: null,
          last_status: 'idle',
          runs_count: 0,
        },
      ],
      briefings: [
        {
          id: 'brf_1',
          agent_id: 'sentinel_patrol',
          agent_name: 'Patrulha Sentinel',
          title: 'Alerta',
          summary: 'Memória elevada',
          details: {},
          severity: 'warning',
          read: false,
          created_at: '2026-12-20T08:30:00Z',
        },
        {
          id: 'brf_2',
          agent_id: 'daily_briefing',
          agent_name: 'Briefing Diário',
          title: 'Resumo',
          summary: 'Tudo ok',
          details: {},
          severity: 'info',
          read: true,
          created_at: '2026-12-20T08:00:00Z',
        },
      ],
    });
    assert.equal(active.daemonModeLabel, 'SYSTEM TRAY ATIVO');
    assert.equal(active.warningBriefingsCount, 1);
    assert.equal(formatProactiveTimestamp(null), 'Ainda não executado');

    assert.equal(buildSwarmSpatialBoard().domain, 'swarm');
    assert.equal(buildProactiveSpatialBoard().domain, 'proactive');
  });

  it('enforces native IPC wiring and zero simulated/legacy patterns across Swarm, Proactive, and Quick Hub UI', () => {
    const swarmApiSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/swarm/swarmApi.ts'),
      'utf8'
    );
    const swarmViewSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/swarm/AgentSwarmView.tsx'),
      'utf8'
    );
    const proactiveApiSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/proactive/proactiveApi.ts'),
      'utf8'
    );
    const proactiveViewSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/proactive/ProactiveAgentsView.tsx'),
      'utf8'
    );
    const quickHubSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/proactive/GlobalQuickHubModal.tsx'),
      'utf8'
    );
    const appSrc = fs.readFileSync(path.join(SRC_ROOT, 'App.tsx'), 'utf8');

    const combined = [
      swarmApiSrc,
      swarmViewSrc,
      proactiveApiSrc,
      proactiveViewSrc,
      quickHubSrc,
    ].join('\n');

    assert.doesNotMatch(combined, /127\.0\.0\.1:8000/);
    assert.doesNotMatch(combined, /NOT_IMPLEMENTED/);
    assert.match(swarmApiSrc, /swarm_launch/);
    assert.match(swarmApiSrc, /swarm_list_runs/);
    assert.match(swarmApiSrc, /swarm_cancel_run/);
    assert.match(swarmApiSrc, /swarm_llm_status/);
    assert.match(swarmViewSrc, /swarm-engine-policy-pill/);
    assert.match(swarmViewSrc, /swarm-mode-\$\{opt\.id\}/);

    const cloudPolicy = describeSwarmEnginePolicy({
      requested_reasoning_mode: 'auto',
      reasoning_mode: 'deep',
      requested_provider: 'auto',
      resolved_provider: 'gemini',
      resolved_model: 'gemini-2.5-flash',
      llm_concurrency: 4,
      vram_guard_active: false,
      gemini_configured: true,
      gemini_model: 'gemini-2.5-flash',
      ollama_model: 'qwen3.5:9b',
    });
    assert.equal(cloudPolicy.tone, 'cloud');
    assert.ok(cloudPolicy.label.includes('Paralelo 4x'));

    const localPolicy = describeSwarmEnginePolicy({
      requested_reasoning_mode: 'auto',
      reasoning_mode: 'fast',
      requested_provider: 'ollama',
      resolved_provider: 'ollama',
      resolved_model: 'qwen3.5:9b',
      llm_concurrency: 1,
      vram_guard_active: true,
      gemini_configured: false,
      gemini_model: 'gemini-2.5-flash',
      ollama_model: 'qwen3.5:9b',
    });
    assert.equal(localPolicy.tone, 'local');
    assert.ok(localPolicy.label.includes('Proteção VRAM 1x'));
    assert.equal(describeSwarmEnginePolicy(null).tone, 'muted');
    assert.match(proactiveApiSrc, /proactive_get_state/);
    assert.match(proactiveApiSrc, /proactive_run_agent_now/);
    assert.match(proactiveApiSrc, /proactive_set_settings/);
    assert.match(proactiveViewSrc, /jarvis:proactive_briefing/);
    assert.match(proactiveViewSrc, /proactive-close-to-tray-switch/);
    assert.match(appSrc, /jarvis:global_shortcut/);
    assert.match(appSrc, /jarvis:tray_action/);
    assert.match(appSrc, /GlobalQuickHubModal/);
  });
});
