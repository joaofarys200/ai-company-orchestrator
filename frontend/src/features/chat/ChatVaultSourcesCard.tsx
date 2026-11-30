import React, { useState } from 'react';
import { BookOpen, ChevronDown, ChevronUp, ExternalLink, Lock, Sparkles } from 'lucide-react';
import type { VaultRagSource } from '../../protocol/websocket';

interface ChatVaultSourcesCardProps {
  sources: VaultRagSource[];
  onOpenNote: (relPath: string) => void;
}

const MATCH_KIND_LABELS: Record<string, string> = {
  hybrid: 'Híbrido',
  fts5_bm25: 'FTS5',
  vector_semantic: 'Semântico',
  wikilink_graph: 'Grafo [[Link]]',
  metadata: 'Metadados',
};

export const ChatVaultSourcesCard: React.FC<ChatVaultSourcesCardProps> = ({
  sources,
  onOpenNote,
}) => {
  const [expanded, setExpanded] = useState(sources.length <= 2);

  if (!sources || sources.length === 0) {
    return null;
  }

  return (
    <div
      data-testid="chat-vault-sources-card"
      className="mt-3 rounded-lg border border-sky-500/25 bg-[#0a1320]/90 p-2.5 text-xs text-slate-200"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-1.5">
          <BookOpen className="h-3.5 w-3.5 shrink-0 text-sky-400" />
          <span className="font-semibold text-sky-200 truncate">
            Fontes do Vault Obsidian ({sources.length})
          </span>
          <span
            className="inline-flex items-center gap-1 rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300 shrink-0"
            title="Vault consultado em modo estritamente só de leitura"
          >
            <Lock className="h-2.5 w-2.5" />
            <span>Só leitura</span>
          </span>
        </div>
        <button
          type="button"
          onClick={() => setExpanded((prev) => !prev)}
          className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-slate-300 hover:bg-slate-800 hover:text-white cursor-pointer shrink-0"
        >
          <span>{expanded ? 'Ocultar' : 'Mostrar'}</span>
          {expanded ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
        </button>
      </div>

      {expanded && (
        <div className="mt-2 space-y-1.5">
          {sources.map((src, idx) => {
            const kindLabel = MATCH_KIND_LABELS[src.match_kind] || src.match_kind;
            const originLabel = src.source_origin === 'vault_interno' ? 'Vault interno' : 'Vault associado';
            return (
              <div
                key={`${src.rel_path}:${src.section_heading}:${idx}`}
                className="rounded-md border border-slate-800/90 bg-[#0d1726] px-2.5 py-2 space-y-1"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="min-w-0 flex items-center gap-1.5">
                    <Sparkles className="h-3 w-3 shrink-0 text-sky-400" />
                    <span className="truncate font-semibold text-slate-100" title={src.rel_path}>
                      {src.note_title}
                    </span>
                    {src.section_heading && src.section_heading !== src.note_title && (
                      <span className="truncate text-[11px] text-slate-400">
                        · {src.section_heading}
                      </span>
                    )}
                  </div>
                  <button
                    type="button"
                    data-testid={`chat-vault-open-note-${idx}`}
                    onClick={() => onOpenNote(src.rel_path)}
                    className="inline-flex items-center gap-1 rounded border border-sky-500/30 bg-sky-500/10 px-2 py-0.5 text-[11px] font-medium text-sky-200 hover:bg-sky-500/20 cursor-pointer shrink-0 whitespace-nowrap"
                    title={`Abrir ${src.rel_path} no módulo Obsidian`}
                  >
                    <span>Abrir nota</span>
                    <ExternalLink className="h-2.5 w-2.5" />
                  </button>
                </div>

                <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-slate-400 font-mono">
                  <span className="truncate max-w-[220px]" title={src.rel_path}>
                    {src.rel_path}
                  </span>
                  <span>·</span>
                  <span className="text-sky-300">{kindLabel}</span>
                  <span>·</span>
                  <span>{originLabel}</span>
                  <span>·</span>
                  <span>{Math.round(Math.min(1, Math.max(0, src.score)) * 100)}%</span>
                </div>

                {src.excerpt && (
                  <p className="text-[11px] leading-relaxed text-slate-300 line-clamp-2">
                    {src.excerpt}
                  </p>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
