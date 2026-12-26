import React, { useMemo, useState } from 'react';
import {
  ArrowUpDown,
  BarChart3,
  Check,
  CheckSquare,
  Copy,
  Download,
  ExternalLink,
  FileDiff,
  Palette,
  Search,
  Sparkles,
  Square,
  Table2,
  TrendingUp,
} from 'lucide-react';
import type {
  ChartWidgetSpec,
  ChecklistWidgetSpec,
  CodeDiffWidgetSpec,
  DataTableWidgetSpec,
  DesignPreviewWidgetSpec,
  GenerativeWidgetSpec,
  KpiGridWidgetSpec,
} from './widgetSchema';

interface GenerativeWidgetRendererProps {
  widgets: GenerativeWidgetSpec[];
  onOpenUrl?: (url: string) => void;
}

const CARD_SHELL =
  'rounded-xl border border-white/[0.09] bg-[#0e1016]/95 p-3.5 shadow-[0_10px_28px_rgba(0,0,0,0.32)] space-y-3';

const KpiGridWidget: React.FC<{ spec: KpiGridWidgetSpec }> = ({ spec }) => (
  <div data-testid="genui-kpi-grid" className={CARD_SHELL}>
    <div className="flex items-center justify-between gap-2">
      <div>
        <div className="flex items-center gap-1.5 text-[12px] font-semibold text-[#f5f5f7]">
          <Sparkles className="h-3.5 w-3.5 text-[#e2a878]" />
          <span>{spec.title}</span>
        </div>
        {spec.subtitle && <p className="mt-0.5 text-[11px] text-[#8e8e93]">{spec.subtitle}</p>}
      </div>
    </div>
    <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
      {spec.items.map((item, idx) => {
        const toneClass =
          item.tone === 'good'
            ? 'text-[#6ee7b7]'
            : item.tone === 'warn'
              ? 'text-[#ffd599]'
              : item.tone === 'bad'
                ? 'text-[#ffb3ae]'
                : 'text-[#f5f5f7]';
        return (
          <div
            key={`${item.label}-${idx}`}
            className="rounded-lg border border-white/[0.07] bg-white/[0.03] px-3 py-2"
          >
            <div className="text-[10.5px] uppercase tracking-wide text-[#8e8e93] truncate">
              {item.label}
            </div>
            <div className={`mt-1 text-[15px] font-semibold truncate ${toneClass}`}>
              {item.value}
            </div>
            {item.delta && (
              <div className="mt-0.5 font-mono text-[10px] text-[#aeaeb2] truncate">
                {item.delta}
              </div>
            )}
          </div>
        );
      })}
    </div>
  </div>
);

const InteractiveChartWidget: React.FC<{ spec: ChartWidgetSpec }> = ({ spec }) => {
  const [kind, setKind] = useState<'bar' | 'line'>(spec.kind ?? 'bar');
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  const maxVal = Math.max(...spec.points.map((p) => p.value), 1);
  const minVal = Math.min(...spec.points.map((p) => p.value), 0);
  const span = Math.max(maxVal - minVal, 1);
  const activePoint = hoveredIdx !== null ? spec.points[hoveredIdx] : null;

  return (
    <div data-testid="genui-chart" className={CARD_SHELL}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="flex items-center gap-1.5 text-[12px] font-semibold text-[#f5f5f7]">
            {kind === 'line' ? (
              <TrendingUp className="h-3.5 w-3.5 text-[#e2a878]" />
            ) : (
              <BarChart3 className="h-3.5 w-3.5 text-[#e2a878]" />
            )}
            <span>{spec.title}</span>
          </div>
          {spec.subtitle && <p className="mt-0.5 text-[11px] text-[#8e8e93]">{spec.subtitle}</p>}
        </div>

        <div className="flex items-center gap-2">
          {activePoint && (
            <span className="rounded-full border border-[#e2a878]/35 bg-[#e2a878]/14 px-2 py-0.5 font-mono text-[10.5px] text-[#fae1ca]">
              {activePoint.label}: {activePoint.value}
              {spec.unit ? ` ${spec.unit}` : ''}
            </span>
          )}
          <div className="inline-flex rounded-lg border border-white/[0.08] bg-black/35 p-0.5 text-[10.5px]">
            <button
              type="button"
              onClick={() => setKind('bar')}
              className={`rounded-md px-2 py-0.5 cursor-pointer ${
                kind === 'bar' ? 'bg-white/[0.12] text-white' : 'text-[#8e8e93]'
              }`}
            >
              Barras
            </button>
            <button
              type="button"
              onClick={() => setKind('line')}
              className={`rounded-md px-2 py-0.5 cursor-pointer ${
                kind === 'line' ? 'bg-white/[0.12] text-white' : 'text-[#8e8e93]'
              }`}
            >
              Linha
            </button>
          </div>
        </div>
      </div>

      {kind === 'bar' ? (
        <div className="flex h-36 items-end gap-2 pt-2">
          {spec.points.map((pt, idx) => {
            const pct = Math.max(8, Math.round(((pt.value - minVal) / span) * 100));
            const isActive = hoveredIdx === idx || pt.highlight;
            return (
              <button
                key={`${pt.label}-${idx}`}
                type="button"
                onMouseEnter={() => setHoveredIdx(idx)}
                onMouseLeave={() => setHoveredIdx(null)}
                onFocus={() => setHoveredIdx(idx)}
                className="group flex h-full flex-1 flex-col items-center justify-end gap-1.5 cursor-pointer"
              >
                <span className="font-mono text-[10px] text-[#aeaeb2] group-hover:text-white">
                  {pt.value}
                </span>
                <div className="flex w-full flex-1 items-end">
                  <div
                    className={`w-full rounded-t-md transition-all ${
                      isActive
                        ? 'bg-gradient-to-t from-[#d99a6c] to-[#f2c69e]'
                        : 'bg-gradient-to-t from-sky-500/45 to-sky-300/75 group-hover:from-[#d99a6c] group-hover:to-[#e2a878]'
                    }`}
                    style={{ height: `${pct}%` }}
                  />
                </div>
                <span className="max-w-full truncate text-[10px] text-[#8e8e93]">
                  {pt.label}
                </span>
              </button>
            );
          })}
        </div>
      ) : (
        <div className="space-y-1.5">
          <svg viewBox="0 0 360 120" className="h-32 w-full overflow-visible">
            <polyline
              fill="none"
              stroke="#e2a878"
              strokeWidth="2.5"
              strokeLinecap="round"
              strokeLinejoin="round"
              points={spec.points
                .map((pt, idx) => {
                  const x =
                    spec.points.length === 1
                      ? 180
                      : 16 + (idx / (spec.points.length - 1)) * 328;
                  const y = 104 - ((pt.value - minVal) / span) * 88;
                  return `${x},${y}`;
                })
                .join(' ')}
            />
            {spec.points.map((pt, idx) => {
              const x =
                spec.points.length === 1
                  ? 180
                  : 16 + (idx / (spec.points.length - 1)) * 328;
              const y = 104 - ((pt.value - minVal) / span) * 88;
              return (
                <circle
                  key={`${pt.label}-${idx}`}
                  cx={x}
                  cy={y}
                  r={hoveredIdx === idx ? 5 : 3.5}
                  fill={hoveredIdx === idx ? '#fae1ca' : '#e2a878'}
                  className="cursor-pointer"
                  onMouseEnter={() => setHoveredIdx(idx)}
                  onMouseLeave={() => setHoveredIdx(null)}
                />
              );
            })}
          </svg>
          <div className="flex justify-between text-[10px] text-[#8e8e93]">
            {spec.points.map((pt, idx) => (
              <span key={`${pt.label}-${idx}`} className="truncate px-0.5">
                {pt.label}
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};

const InteractiveTableWidget: React.FC<{ spec: DataTableWidgetSpec }> = ({ spec }) => {
  const [query, setQuery] = useState('');
  const [sortCol, setSortCol] = useState<string | null>(null);
  const [sortAsc, setSortAsc] = useState(true);

  const filteredRows = useMemo(() => {
    const q = query.trim().toLowerCase();
    let rows = spec.rows;
    if (q) {
      rows = rows.filter((r) =>
        Object.values(r).some((v) => String(v ?? '').toLowerCase().includes(q))
      );
    }
    if (sortCol) {
      rows = [...rows].sort((a, b) => {
        const av = a[sortCol];
        const bv = b[sortCol];
        if (typeof av === 'number' && typeof bv === 'number') {
          return sortAsc ? av - bv : bv - av;
        }
        return sortAsc
          ? String(av ?? '').localeCompare(String(bv ?? ''))
          : String(bv ?? '').localeCompare(String(av ?? ''));
      });
    }
    return rows;
  }, [spec.rows, query, sortCol, sortAsc]);

  const handleExportCsv = () => {
    const header = spec.columns.map((c) => `"${c.label.replaceAll('"', '""')}"`).join(',');
    const body = filteredRows
      .map((r) =>
        spec.columns
          .map((c) => `"${String(r[c.key] ?? '').replaceAll('"', '""')}"`)
          .join(',')
      )
      .join('\n');
    const blob = new Blob([`${header}\n${body}`], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${spec.title.toLowerCase().replace(/[^a-z0-9]+/g, '-')}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div data-testid="genui-data-table" className={CARD_SHELL}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="flex items-center gap-1.5 text-[12px] font-semibold text-[#f5f5f7]">
            <Table2 className="h-3.5 w-3.5 text-[#e2a878]" />
            <span>{spec.title}</span>
            <span className="font-mono text-[10px] text-[#8e8e93]">
              ({filteredRows.length}/{spec.rows.length})
            </span>
          </div>
          {spec.subtitle && <p className="mt-0.5 text-[11px] text-[#8e8e93]">{spec.subtitle}</p>}
        </div>

        <div className="flex items-center gap-1.5">
          <div className="relative">
            <Search className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-[#636366]" />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filtrar…"
              className="h-7 w-32 rounded-lg border border-white/[0.08] bg-black/35 pl-6 pr-2 text-[11px] text-[#f5f5f7] outline-none focus:border-[#e2a878]/45"
            />
          </div>
          <button
            type="button"
            onClick={handleExportCsv}
            className="inline-flex h-7 items-center gap-1 rounded-lg border border-white/[0.08] bg-white/[0.04] px-2 text-[10.5px] text-[#d1d1d6] hover:bg-white/[0.08] cursor-pointer"
            title="Exportar tabela em CSV"
          >
            <Download className="h-3 w-3" />
            <span>CSV</span>
          </button>
        </div>
      </div>

      <div className="max-h-56 overflow-auto rounded-lg border border-white/[0.07]">
        <table className="w-full border-collapse text-left text-[11px]">
          <thead className="sticky top-0 bg-[#141720] text-[#aeaeb2]">
            <tr>
              {spec.columns.map((col) => (
                <th key={col.key} className="border-b border-white/[0.07] px-2.5 py-1.5 font-semibold">
                  <button
                    type="button"
                    onClick={() => {
                      if (sortCol === col.key) setSortAsc((v) => !v);
                      else {
                        setSortCol(col.key);
                        setSortAsc(true);
                      }
                    }}
                    className="inline-flex items-center gap-1 hover:text-white cursor-pointer"
                  >
                    <span>{col.label}</span>
                    <ArrowUpDown className="h-2.5 w-2.5 opacity-60" />
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-white/[0.05] text-[#e5e5ea]">
            {filteredRows.map((row, idx) => (
              <tr key={idx} className="hover:bg-white/[0.03]">
                {spec.columns.map((col) => (
                  <td key={col.key} className="max-w-[200px] truncate px-2.5 py-1.5">
                    {row[col.key] === null ? '—' : String(row[col.key])}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
};

const InteractiveChecklistWidget: React.FC<{ spec: ChecklistWidgetSpec }> = ({ spec }) => {
  const [checkedMap, setCheckedMap] = useState<Record<string, boolean>>(() => {
    const init: Record<string, boolean> = {};
    for (const item of spec.items) init[item.id] = Boolean(item.checked);
    return init;
  });

  const doneCount = spec.items.filter((i) => checkedMap[i.id]).length;
  const pct = Math.round((doneCount / Math.max(1, spec.items.length)) * 100);

  return (
    <div data-testid="genui-checklist" className={CARD_SHELL}>
      <div className="flex items-center justify-between gap-2">
        <div>
          <div className="flex items-center gap-1.5 text-[12px] font-semibold text-[#f5f5f7]">
            <CheckSquare className="h-3.5 w-3.5 text-[#30d158]" />
            <span>{spec.title}</span>
          </div>
          {spec.subtitle && <p className="mt-0.5 text-[11px] text-[#8e8e93]">{spec.subtitle}</p>}
        </div>
        <span className="font-mono text-[11px] text-[#6ee7b7]">
          {doneCount}/{spec.items.length} ({pct}%)
        </span>
      </div>

      <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/[0.06]">
        <div
          className="h-full rounded-full bg-[#30d158] transition-all duration-200"
          style={{ width: `${pct}%` }}
        />
      </div>

      <div className="space-y-1.5">
        {spec.items.map((item) => {
          const isChecked = Boolean(checkedMap[item.id]);
          return (
            <button
              key={item.id}
              type="button"
              onClick={() =>
                setCheckedMap((prev) => ({ ...prev, [item.id]: !prev[item.id] }))
              }
              className={`flex w-full items-start gap-2.5 rounded-lg border px-2.5 py-2 text-left transition cursor-pointer ${
                isChecked
                  ? 'border-[#30d158]/25 bg-[#30d158]/8 text-[#8e8e93]'
                  : 'border-white/[0.07] bg-white/[0.025] text-[#f5f5f7] hover:bg-white/[0.05]'
              }`}
            >
              {isChecked ? (
                <CheckSquare className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#30d158]" />
              ) : (
                <Square className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#8e8e93]" />
              )}
              <div className="min-w-0 flex-1">
                <div className={`text-[12px] font-medium ${isChecked ? 'line-through' : ''}`}>
                  {item.label}
                </div>
                {item.detail && (
                  <div className="mt-0.5 text-[11px] text-[#8e8e93]">{item.detail}</div>
                )}
              </div>
              {item.priority && (
                <span
                  className={`shrink-0 rounded-full border px-2 py-0.5 text-[9.5px] font-semibold uppercase ${
                    item.priority === 'alta'
                      ? 'border-[#ff453a]/35 bg-[#ff453a]/12 text-[#ffb3ae]'
                      : item.priority === 'media'
                        ? 'border-[#ff9f0a]/35 bg-[#ff9f0a]/12 text-[#ffd599]'
                        : 'border-white/10 bg-white/[0.04] text-[#aeaeb2]'
                  }`}
                >
                  {item.priority}
                </span>
              )}
            </button>
          );
        })}
      </div>
    </div>
  );
};

const DesignPreviewWidget: React.FC<{
  spec: DesignPreviewWidgetSpec;
  onOpenUrl?: (url: string) => void;
}> = ({ spec, onOpenUrl }) => (
  <div data-testid="genui-design-preview" className={CARD_SHELL}>
    <div className="flex items-start justify-between gap-3">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-1.5">
          <Palette className="h-3.5 w-3.5 text-[#e2a878] shrink-0" />
          <span className="text-[12.5px] font-semibold text-[#f5f5f7] truncate">
            {spec.title}
          </span>
          {spec.provider && (
            <span className="rounded-full border border-[#e2a878]/35 bg-[#e2a878]/14 px-2 py-0.5 text-[10px] font-semibold text-[#fae1ca]">
              {spec.provider}
            </span>
          )}
        </div>
        {spec.subtitle && <p className="mt-0.5 text-[11px] text-[#8e8e93]">{spec.subtitle}</p>}
      </div>

      {spec.url && (
        <button
          type="button"
          onClick={() => {
            if (onOpenUrl) onOpenUrl(spec.url!);
            else window.open(spec.url!, '_blank', 'noopener,noreferrer');
          }}
          className="inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-[#e2a878] hover:bg-[#ebb78d] px-2.5 py-1 text-[11px] font-semibold text-[#0c0d10] cursor-pointer"
        >
          <ExternalLink className="h-3 w-3" />
          <span>Abrir</span>
        </button>
      )}
    </div>

    {spec.preview_url ? (
      <div className="overflow-hidden rounded-lg border border-white/[0.08] bg-black/40">
        <img
          src={spec.preview_url}
          alt={spec.title}
          className="max-h-48 w-full object-contain"
          loading="lazy"
        />
      </div>
    ) : (
      <div className="relative overflow-hidden rounded-xl border border-white/[0.08] bg-gradient-to-br from-[#161923] via-[#101219] to-[#0b0d12] px-4 py-4">
        <div
          className="pointer-events-none absolute -right-8 -top-8 h-28 w-28 rounded-full opacity-20 blur-2xl"
          style={{ backgroundColor: spec.palette?.[1] || '#e2a878' }}
        />
        <div className="relative flex items-center justify-between gap-3">
          <div className="space-y-1">
            <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-[#e2a878]">
              {spec.provider || 'Design'} · {spec.format || 'Canvas'}
            </div>
            <div className="text-[14px] font-semibold text-[#f5f5f7] leading-snug">
              {spec.title}
            </div>
            {spec.dimensions && (
              <div className="font-mono text-[10.5px] text-[#8e8e93]">{spec.dimensions}</div>
            )}
          </div>
          {spec.palette && spec.palette.length > 0 && (
            <div className="flex items-center gap-1.5 rounded-xl border border-white/[0.08] bg-black/35 px-2.5 py-2">
              {spec.palette.map((hex) => (
                <div
                  key={`swatch-${hex}`}
                  title={hex}
                  className="h-6 w-3.5 rounded-md border border-white/20"
                  style={{ backgroundColor: hex }}
                />
              ))}
            </div>
          )}
        </div>
      </div>
    )}

    <div className="flex flex-wrap items-center gap-2 text-[10.5px] text-[#aeaeb2]">
      {spec.format && (
        <span className="rounded-md border border-white/[0.08] bg-white/[0.04] px-2 py-0.5">
          {spec.format}
        </span>
      )}
      {spec.dimensions && (
        <span className="rounded-md border border-white/[0.08] bg-white/[0.04] px-2 py-0.5 font-mono">
          {spec.dimensions}
        </span>
      )}
      {spec.palette && spec.palette.length > 0 && (
        <div className="inline-flex items-center gap-1 rounded-md border border-white/[0.08] bg-white/[0.03] px-2 py-0.5">
          {spec.palette.map((hex) => (
            <span
              key={hex}
              title={hex}
              className="h-3 w-3 rounded-full border border-white/25"
              style={{ backgroundColor: hex }}
            />
          ))}
        </div>
      )}
      {spec.tags?.map((t) => (
        <span
          key={t}
          className="rounded-md border border-white/[0.06] bg-white/[0.02] px-1.5 py-0.5 text-[10px] text-[#8e8e93]"
        >
          #{t}
        </span>
      ))}
    </div>
  </div>
);

const CodeDiffWidget: React.FC<{ spec: CodeDiffWidgetSpec }> = ({ spec }) => {
  const [copied, setCopied] = useState(false);
  const beforeLines = spec.before.split('\n');
  const afterLines = spec.after.split('\n');

  const handleCopyAfter = async () => {
    try {
      await navigator.clipboard.writeText(spec.after);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      // Ignore in headless
    }
  };

  return (
    <div data-testid="genui-code-diff" className={CARD_SHELL}>
      <div className="flex items-center justify-between gap-2">
        <div className="min-w-0">
          <div className="flex items-center gap-1.5 text-[12px] font-semibold text-[#f5f5f7]">
            <FileDiff className="h-3.5 w-3.5 text-[#e2a878]" />
            <span className="truncate">{spec.title}</span>
          </div>
          {spec.file_path && (
            <div className="mt-0.5 font-mono text-[10.5px] text-[#8e8e93] truncate">
              {spec.file_path}
            </div>
          )}
        </div>
        <button
          type="button"
          onClick={() => void handleCopyAfter()}
          className="inline-flex items-center gap-1 rounded-lg border border-white/[0.08] bg-white/[0.04] px-2 py-1 text-[10.5px] text-[#d1d1d6] hover:bg-white/[0.08] cursor-pointer"
        >
          {copied ? <Check className="h-3 w-3 text-[#30d158]" /> : <Copy className="h-3 w-3" />}
          <span>{copied ? 'Copiado' : 'Copiar novo'}</span>
        </button>
      </div>

      <div className="max-h-52 overflow-auto rounded-lg border border-white/[0.07] bg-black/50 p-2 font-mono text-[10.5px] leading-relaxed">
        {beforeLines.map((line, i) => (
          <div key={`b-${i}`} className="bg-[#ff453a]/10 px-2 text-[#ffb3ae]">
            - {line}
          </div>
        ))}
        {afterLines.map((line, i) => (
          <div key={`a-${i}`} className="bg-[#30d158]/10 px-2 text-[#6ee7b7]">
            + {line}
          </div>
        ))}
      </div>
    </div>
  );
};

export const GenerativeWidgetRenderer: React.FC<GenerativeWidgetRendererProps> = ({
  widgets,
  onOpenUrl,
}) => {
  if (!widgets || widgets.length === 0) return null;
  return (
    <div data-testid="genui-widgets-container" className="mt-2.5 space-y-2.5">
      {widgets.map((widget, idx) => {
        switch (widget.type) {
          case 'kpi_grid':
            return <KpiGridWidget key={idx} spec={widget} />;
          case 'chart':
            return <InteractiveChartWidget key={idx} spec={widget} />;
          case 'data_table':
            return <InteractiveTableWidget key={idx} spec={widget} />;
          case 'checklist':
            return <InteractiveChecklistWidget key={idx} spec={widget} />;
          case 'design_preview':
            return <DesignPreviewWidget key={idx} spec={widget} onOpenUrl={onOpenUrl} />;
          case 'code_diff':
            return <CodeDiffWidget key={idx} spec={widget} />;
        }
      })}
    </div>
  );
};
