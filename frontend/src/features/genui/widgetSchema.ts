/**
 * Safe, zero-eval Generative UI widget schema, chat block parser, and MCP auto-visualizer.
 * Renders exclusively through declarative native React components (zero innerHTML/eval).
 */

export interface KpiGridItem {
  label: string;
  value: string;
  delta?: string;
  tone?: 'good' | 'warn' | 'bad' | 'neutral';
}

export interface KpiGridWidgetSpec {
  type: 'kpi_grid';
  title: string;
  subtitle?: string;
  items: KpiGridItem[];
}

export interface ChartPoint {
  label: string;
  value: number;
  highlight?: boolean;
}

export interface ChartWidgetSpec {
  type: 'chart';
  title: string;
  subtitle?: string;
  kind?: 'bar' | 'line';
  unit?: string;
  points: ChartPoint[];
}

export interface DataTableColumn {
  key: string;
  label: string;
}

export interface DataTableWidgetSpec {
  type: 'data_table';
  title: string;
  subtitle?: string;
  columns: DataTableColumn[];
  rows: Array<Record<string, string | number | boolean | null>>;
}

export interface ChecklistItem {
  id: string;
  label: string;
  detail?: string;
  checked?: boolean;
  priority?: 'alta' | 'media' | 'baixa';
}

export interface ChecklistWidgetSpec {
  type: 'checklist';
  title: string;
  subtitle?: string;
  items: ChecklistItem[];
}

export interface DesignPreviewWidgetSpec {
  type: 'design_preview';
  title: string;
  subtitle?: string;
  provider?: string;
  format?: string;
  dimensions?: string;
  url?: string;
  preview_url?: string;
  palette?: string[];
  tags?: string[];
}

export interface CodeDiffWidgetSpec {
  type: 'code_diff';
  title: string;
  file_path?: string;
  language?: string;
  before: string;
  after: string;
}

export type GenerativeWidgetSpec =
  | KpiGridWidgetSpec
  | ChartWidgetSpec
  | DataTableWidgetSpec
  | ChecklistWidgetSpec
  | DesignPreviewWidgetSpec
  | CodeDiffWidgetSpec;

function isSafeHttpsUrl(raw: unknown): string | undefined {
  if (typeof raw !== 'string') return undefined;
  const trimmed = raw.trim();
  if (!trimmed) return undefined;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol === 'https:' || parsed.protocol === 'http:') {
      return parsed.toString();
    }
  } catch {
    return undefined;
  }
  return undefined;
}

export function normalizeGenerativeWidget(raw: unknown): GenerativeWidgetSpec | null {
  if (!raw || typeof raw !== 'object') return null;
  const obj = raw as Record<string, unknown>;
  const type = String(obj.type || '').trim().toLowerCase();
  const title = String(obj.title || '').trim();
  if (!title) return null;
  const subtitle = typeof obj.subtitle === 'string' && obj.subtitle.trim() ? obj.subtitle.trim() : undefined;

  if (type === 'kpi_grid' && Array.isArray(obj.items)) {
    const items: KpiGridItem[] = obj.items
      .filter((x): x is Record<string, unknown> => Boolean(x && typeof x === 'object'))
      .map((x) => {
        const toneRaw = String(x.tone || 'neutral').toLowerCase();
        const tone: KpiGridItem['tone'] =
          toneRaw === 'good' || toneRaw === 'warn' || toneRaw === 'bad' ? toneRaw : 'neutral';
        return {
          label: String(x.label || '').trim(),
          value: String(x.value ?? '').trim(),
          delta: typeof x.delta === 'string' && x.delta.trim() ? x.delta.trim() : undefined,
          tone,
        };
      })
      .filter((x) => x.label && x.value)
      .slice(0, 12);
    if (items.length === 0) return null;
    return { type: 'kpi_grid', title, subtitle, items };
  }

  if (type === 'chart' && Array.isArray(obj.points)) {
    const points: ChartPoint[] = obj.points
      .filter((x): x is Record<string, unknown> => Boolean(x && typeof x === 'object'))
      .map((x) => ({
        label: String(x.label || '').trim(),
        value: Number(x.value),
        highlight: Boolean(x.highlight),
      }))
      .filter((x) => x.label && Number.isFinite(x.value))
      .slice(0, 24);
    if (points.length === 0) return null;
    return {
      type: 'chart',
      title,
      subtitle,
      kind: obj.kind === 'line' ? 'line' : 'bar',
      unit: typeof obj.unit === 'string' && obj.unit.trim() ? obj.unit.trim() : undefined,
      points,
    };
  }

  if (type === 'data_table' && Array.isArray(obj.rows)) {
    const validRows = obj.rows
      .filter((r): r is Record<string, unknown> => Boolean(r && typeof r === 'object' && !Array.isArray(r)))
      .slice(0, 100);
    if (validRows.length === 0) return null;
    let columns: DataTableColumn[] = [];
    if (Array.isArray(obj.columns) && obj.columns.length > 0) {
      columns = obj.columns
        .map((c) => {
          if (typeof c === 'string') return { key: c, label: c };
          if (c && typeof c === 'object') {
            const co = c as Record<string, unknown>;
            const key = String(co.key || '').trim();
            if (key) return { key, label: String(co.label || key).trim() };
          }
          return null;
        })
        .filter((c): c is DataTableColumn => c !== null)
        .slice(0, 10);
    }
    if (columns.length === 0) {
      const keys = Object.keys(validRows[0]).slice(0, 8);
      columns = keys.map((k) => ({ key: k, label: k }));
    }
    const rows = validRows.map((r) => {
      const out: Record<string, string | number | boolean | null> = {};
      for (const col of columns) {
        const val = r[col.key];
        if (val === null || val === undefined) out[col.key] = null;
        else if (typeof val === 'string' || typeof val === 'number' || typeof val === 'boolean') {
          out[col.key] = val;
        } else {
          out[col.key] = JSON.stringify(val);
        }
      }
      return out;
    });
    return { type: 'data_table', title, subtitle, columns, rows };
  }

  if (type === 'checklist' && Array.isArray(obj.items)) {
    const items: ChecklistItem[] = obj.items
      .filter((x): x is Record<string, unknown> => Boolean(x && typeof x === 'object'))
      .map((x, idx) => {
        const pr = String(x.priority || '').toLowerCase();
        const priority: ChecklistItem['priority'] =
          pr === 'alta' || pr === 'media' || pr === 'baixa' ? pr : undefined;
        return {
          id: String(x.id || `chk_${idx + 1}`),
          label: String(x.label || '').trim(),
          detail: typeof x.detail === 'string' && x.detail.trim() ? x.detail.trim() : undefined,
          checked: Boolean(x.checked),
          priority,
        };
      })
      .filter((x) => x.label)
      .slice(0, 30);
    if (items.length === 0) return null;
    return { type: 'checklist', title, subtitle, items };
  }

  if (type === 'design_preview') {
    const palette = Array.isArray(obj.palette)
      ? obj.palette
          .map((c) => String(c || '').trim())
          .filter((c) => /^#[0-9a-fA-F]{3,8}$/.test(c))
          .slice(0, 8)
      : undefined;
    const tags = Array.isArray(obj.tags)
      ? obj.tags.map((t) => String(t || '').trim()).filter(Boolean).slice(0, 8)
      : undefined;
    return {
      type: 'design_preview',
      title,
      subtitle,
      provider: typeof obj.provider === 'string' ? obj.provider.trim() : undefined,
      format: typeof obj.format === 'string' ? obj.format.trim() : undefined,
      dimensions: typeof obj.dimensions === 'string' ? obj.dimensions.trim() : undefined,
      url: isSafeHttpsUrl(obj.url),
      preview_url: isSafeHttpsUrl(obj.preview_url),
      palette,
      tags,
    };
  }

  if (type === 'code_diff' && typeof obj.before === 'string' && typeof obj.after === 'string') {
    return {
      type: 'code_diff',
      title,
      file_path: typeof obj.file_path === 'string' ? obj.file_path.trim() : undefined,
      language: typeof obj.language === 'string' ? obj.language.trim() : undefined,
      before: obj.before,
      after: obj.after,
    };
  }

  return null;
}

const WIDGET_FENCE_REGEX = /```(?:jarvis-widget|jarvis-ui)\s*\r?\n([\s\S]*?)```/gi;

/**
 * Extracts validated `jarvis-widget` / `jarvis-ui` JSON blocks from assistant message content,
 * returning clean prose without raw widget JSON alongside structured interactive widget specs.
 */
export function extractGenerativeWidgets(rawContent: string): {
  cleanText: string;
  widgets: GenerativeWidgetSpec[];
} {
  if (!rawContent || (!rawContent.includes('jarvis-widget') && !rawContent.includes('jarvis-ui'))) {
    return { cleanText: rawContent || '', widgets: [] };
  }

  const widgets: GenerativeWidgetSpec[] = [];
  const cleanText = rawContent
    .replace(WIDGET_FENCE_REGEX, (fullMatch, jsonBody: string) => {
      try {
        const parsed: unknown = JSON.parse(jsonBody.trim());
        const list = Array.isArray(parsed) ? parsed : [parsed];
        let added = 0;
        for (const item of list) {
          const normalized = normalizeGenerativeWidget(item);
          if (normalized) {
            widgets.push(normalized);
            added += 1;
          }
        }
        return added > 0 ? '' : fullMatch;
      } catch {
        return fullMatch;
      }
    })
    .replace(/\n{3,}/g, '\n\n')
    .trim();

  return { cleanText, widgets };
}

/**
 * Automatically derives interactive Generative UI widgets from real MCP tool call responses
 * (Canva designs, GitHub PRs/issues, Notion pages, tabular data, or structured KPIs).
 */
export function deriveWidgetsFromMcpResult(
  connectorName: string,
  toolName: string,
  content: unknown[],
  structuredContent?: unknown
): GenerativeWidgetSpec[] {
  const widgets: GenerativeWidgetSpec[] = [];
  let parsedData: unknown = structuredContent ?? null;

  if (!parsedData && Array.isArray(content)) {
    for (const block of content) {
      if (block && typeof block === 'object' && (block as Record<string, unknown>).type === 'text') {
        const txt = String((block as Record<string, unknown>).text || '').trim();
        if (!txt) continue;
        // First check if the MCP server emitted explicit jarvis-widget blocks
        const extracted = extractGenerativeWidgets(txt);
        if (extracted.widgets.length > 0) {
          widgets.push(...extracted.widgets);
        }
        if ((txt.startsWith('{') && txt.endsWith('}')) || (txt.startsWith('[') && txt.endsWith(']'))) {
          try {
            parsedData = JSON.parse(txt);
            break;
          } catch {
            // Plain text response
          }
        }
      }
    }
  }

  if (widgets.length > 0 || !parsedData) {
    return widgets;
  }

  // 1. Direct valid widget JSON returned by tool
  const direct = normalizeGenerativeWidget(parsedData);
  if (direct) {
    return [direct];
  }

  // 2. Design objects (Canva / Figma)
  if (typeof parsedData === 'object' && !Array.isArray(parsedData)) {
    const obj = parsedData as Record<string, unknown>;
    const designList =
      (Array.isArray(obj.designs) && obj.designs) ||
      (Array.isArray(obj.items) &&
        obj.items.some(
          (i) =>
            i &&
            typeof i === 'object' &&
            ('edit_url' in (i as Record<string, unknown>) ||
              'thumbnail' in (i as Record<string, unknown>) ||
              String((i as Record<string, unknown>).url || '').includes('canva.com'))
        ) &&
        obj.items) ||
      null;

    if (designList && designList.length > 0) {
      for (const item of designList.slice(0, 4)) {
        if (!item || typeof item !== 'object') continue;
        const d = item as Record<string, unknown>;
        const urlsObj = d.urls && typeof d.urls === 'object' ? (d.urls as Record<string, unknown>) : {};
        const thumbObj =
          d.thumbnail && typeof d.thumbnail === 'object' ? (d.thumbnail as Record<string, unknown>) : {};
        const widget = normalizeGenerativeWidget({
          type: 'design_preview',
          title: String(d.title || d.name || d.id || 'Design'),
          subtitle: `${connectorName} · ${toolName}`,
          provider: connectorName,
          format: typeof d.doc_type === 'string' ? d.doc_type : undefined,
          dimensions:
            thumbObj.width && thumbObj.height
              ? `${thumbObj.width} × ${thumbObj.height} px`
              : undefined,
          url: urlsObj.edit_url || d.edit_url || d.url,
          preview_url: thumbObj.url || d.preview_url,
          tags: [connectorName, toolName],
        });
        if (widget) widgets.push(widget);
      }
      if (widgets.length > 0) return widgets;
    }

    // 3. Nested array of tabular records (issues, pull_requests, pages, files, results, items)
    for (const key of ['items', 'results', 'issues', 'pull_requests', 'pages', 'files', 'runs', 'rows', 'data']) {
      const candidate = obj[key];
      if (
        Array.isArray(candidate) &&
        candidate.length > 0 &&
        candidate.every((el) => el && typeof el === 'object' && !Array.isArray(el))
      ) {
        const tbl = normalizeGenerativeWidget({
          type: 'data_table',
          title: `${connectorName} · ${toolName}`,
          subtitle: `${candidate.length} registos devolvidos (${key})`,
          rows: candidate,
        });
        if (tbl) return [tbl];
      }
    }

    // 4. Flat scalar metrics object -> KPI Grid
    const scalarItems: KpiGridItem[] = Object.entries(obj)
      .filter(([, v]) => typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean')
      .slice(0, 8)
      .map(([k, v]) => ({
        label: k.replaceAll('_', ' '),
        value: String(v),
        tone: k === 'status' && String(v).toLowerCase() === 'ok' ? 'good' : 'neutral',
      }));
    if (scalarItems.length >= 2) {
      return [
        {
          type: 'kpi_grid',
          title: `${connectorName} · ${toolName}`,
          subtitle: 'Resultado estruturado MCP',
          items: scalarItems,
        },
      ];
    }
  }

  // 5. Top-level array of objects -> Data Table
  if (
    Array.isArray(parsedData) &&
    parsedData.length > 0 &&
    parsedData.every((el) => el && typeof el === 'object' && !Array.isArray(el))
  ) {
    const tbl = normalizeGenerativeWidget({
      type: 'data_table',
      title: `${connectorName} · ${toolName}`,
      subtitle: `${parsedData.length} itens`,
      rows: parsedData,
    });
    if (tbl) return [tbl];
  }

  return widgets;
}
