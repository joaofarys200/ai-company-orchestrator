import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';
import { fileURLToPath } from 'node:url';

import { buildMcpSpatialBoard } from '../../features/board/boardBuilders.ts';
import {
  deriveWidgetsFromMcpResult,
  extractGenerativeWidgets,
  normalizeGenerativeWidget,
} from '../../features/genui/widgetSchema.ts';
import { buildSampleArgsFromSchema } from '../../features/mcp/mcpApi.ts';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SRC_ROOT = path.resolve(__dirname, '../..');

describe('MCP Ecosystem & Generative UI Contracts', () => {
  it('extracts valid jarvis-widget blocks cleanly while stripping javascript: URLs and preserving malformed blocks safely', () => {
    const msg = [
      'Aqui está o plano de ação interativo:',
      '```jarvis-widget',
      JSON.stringify({
        type: 'checklist',
        title: 'Lançamento JARVIS OS',
        items: [
          { id: 'c1', label: 'Configurar Canva MCP', checked: true, priority: 'alta' },
          { id: 'c2', label: 'Validar testes CI', checked: false, priority: 'media' },
        ],
      }),
      '```',
      '```jarvis-widget',
      JSON.stringify({
        type: 'design_preview',
        title: 'Flyer Evento IA',
        provider: 'Canva',
        url: 'javascript:alert(1)',
        palette: ['#090a0d', '#e2a878', 'not-a-color'],
      }),
      '```',
      '```jarvis-widget',
      '{malformed-json',
      '```',
    ].join('\n');

    const { cleanText, widgets } = extractGenerativeWidgets(msg);
    assert.ok(cleanText.includes('Aqui está o plano de ação interativo:'));
    assert.ok(cleanText.includes('{malformed-json'));
    assert.equal(widgets.length, 2);
    assert.equal(widgets[0].type, 'checklist');
    assert.equal(widgets[1].type, 'design_preview');
    if (widgets[1].type === 'design_preview') {
      assert.equal(widgets[1].url, undefined, 'javascript: URL must be stripped');
      assert.deepEqual(widgets[1].palette, ['#090a0d', '#e2a878']);
    }

    const chart = normalizeGenerativeWidget({
      type: 'chart',
      title: 'Latência',
      points: [
        { label: 'Wave 1', value: 12 },
        { label: 'Wave 2', value: 8 },
      ],
    });
    assert.equal(chart?.type, 'chart');
  });

  it('auto-derives design_preview, data_table, and kpi_grid widgets from real MCP tool responses', () => {
    // 1. Canva designs payload -> design_preview
    const canvaWidgets = deriveWidgetsFromMcpResult('Canva', 'search_designs', [
      {
        type: 'text',
        text: JSON.stringify({
          designs: [
            {
              id: 'DAF123',
              title: 'Deck Arquitetura JARVIS',
              urls: { edit_url: 'https://www.canva.com/design/DAF123/edit' },
              thumbnail: { width: 1920, height: 1080, url: 'https://cdn.canva.com/t.png' },
            },
          ],
        }),
      },
    ]);
    assert.equal(canvaWidgets.length, 1);
    assert.equal(canvaWidgets[0].type, 'design_preview');
    if (canvaWidgets[0].type === 'design_preview') {
      assert.equal(canvaWidgets[0].url, 'https://www.canva.com/design/DAF123/edit');
      assert.equal(canvaWidgets[0].dimensions, '1920 × 1080 px');
    }

    // 2. GitHub issues payload -> data_table
    const ghWidgets = deriveWidgetsFromMcpResult('GitHub', 'list_issues', [
      {
        type: 'text',
        text: JSON.stringify({
          issues: [
            { number: 42, title: 'Suporte MCP', state: 'open' },
            { number: 43, title: 'UI Generativa', state: 'closed' },
          ],
        }),
      },
    ]);
    assert.equal(ghWidgets.length, 1);
    assert.equal(ghWidgets[0].type, 'data_table');

    // 3. Flat structured metrics -> kpi_grid
    const kpiWidgets = deriveWidgetsFromMcpResult('Notion', 'workspace_status', [], {
      status: 'ok',
      pages_indexed: 128,
      latency_ms: 42,
    });
    assert.equal(kpiWidgets.length, 1);
    assert.equal(kpiWidgets[0].type, 'kpi_grid');

    assert.deepEqual(
      buildSampleArgsFromSchema({
        type: 'object',
        properties: { query: { type: 'string' }, limit: { type: 'integer' }, dry_run: { type: 'boolean' } },
      }),
      { query: '', limit: 0, dry_run: false }
    );
    assert.equal(buildMcpSpatialBoard().domain, 'mcp');
  });

  it('enforces native Tauri MCP IPC wiring, ChatPanel Generative UI integration, and zero eval/legacy patterns', () => {
    const mcpApiSrc = fs.readFileSync(path.join(SRC_ROOT, 'features/mcp/mcpApi.ts'), 'utf8');
    const mcpViewSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/mcp/ConnectorsMcpView.tsx'),
      'utf8'
    );
    const genUiSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/genui/GenerativeWidgetRenderer.tsx'),
      'utf8'
    );
    const chatSrc = fs.readFileSync(path.join(SRC_ROOT, 'features/chat/ChatPanel.tsx'), 'utf8');

    const combined = `${mcpApiSrc}\n${mcpViewSrc}\n${genUiSrc}`;
    assert.doesNotMatch(combined, /\beval\s*\(/);
    assert.doesNotMatch(combined, /dangerouslySetInnerHTML/);
    assert.doesNotMatch(combined, /127\.0\.0\.1:8000/);
    assert.doesNotMatch(combined, /NOT_IMPLEMENTED/);

    assert.match(mcpApiSrc, /mcp_list_catalog/);
    assert.match(mcpApiSrc, /mcp_test_and_discover/);
    assert.match(mcpApiSrc, /mcp_call_tool/);
    assert.match(chatSrc, /extractGenerativeWidgets/);
    assert.match(chatSrc, /GenerativeWidgetRenderer/);
    assert.match(chatSrc, /PersonalMemoryDrawer/);
    assert.match(mcpApiSrc, /mcp_oauth_start/);
    assert.match(mcpViewSrc, /jarvis:mcp_oauth_completed/);
    assert.match(mcpViewSrc, /Entrar \(OAuth\)/);

    const memoryApiSrc = fs.readFileSync(path.join(SRC_ROOT, 'features/memory/memoryApi.ts'), 'utf8');
    const memoryDrawerSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'features/memory/PersonalMemoryDrawer.tsx'),
      'utf8'
    );
    for (const cmd of [
      'memory_list',
      'memory_upsert',
      'memory_delete',
      'memory_toggle_pin',
      'memory_get_settings',
      'memory_set_settings',
    ]) {
      assert.match(memoryApiSrc, new RegExp(cmd));
    }
    assert.doesNotMatch(memoryDrawerSrc, /dangerouslySetInnerHTML|127\.0\.0\.1:8000/);
  });
});
