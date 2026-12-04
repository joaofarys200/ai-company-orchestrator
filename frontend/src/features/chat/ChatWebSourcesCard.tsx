import React, { useState } from 'react';
import { Calendar, Check, ChevronDown, ChevronUp, Copy, ExternalLink, Globe } from 'lucide-react';
import type { WebSourceCitation } from '../../protocol/websocket';

interface ChatWebSourcesCardProps {
  sources: WebSourceCitation[];
  onOpenUrl?: (url: string) => Promise<{ ok: boolean; error?: string } | null | void> | void;
}

const isSafeHttpUrl = (rawUrl: string): boolean => {
  try {
    const parsed = new URL(rawUrl);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:';
  } catch {
    return false;
  }
};

export const ChatWebSourcesCard: React.FC<ChatWebSourcesCardProps> = ({ sources, onOpenUrl }) => {
  const [expanded, setExpanded] = useState(sources.length <= 3);
  const [copiedUrl, setCopiedUrl] = useState<string | null>(null);
  const [openError, setOpenError] = useState<string | null>(null);

  if (!sources || sources.length === 0) {
    return null;
  }

  const handleCopyUrl = (url: string) => {
    try {
      navigator.clipboard.writeText(url);
      setCopiedUrl(url);
      setTimeout(() => setCopiedUrl(null), 1800);
    } catch {
      // Ignore clipboard permission denial
    }
  };

  const handleOpenExternal = async (e: React.MouseEvent<HTMLAnchorElement>, url: string) => {
    if (!onOpenUrl) {
      return;
    }
    e.preventDefault();
    setOpenError(null);
    try {
      const res = await onOpenUrl(url);
      if (res && typeof res === 'object' && 'ok' in res && res.ok === false) {
        setOpenError(res.error || 'Não foi possível abrir o link no navegador.');
      }
    } catch (err) {
      setOpenError(err instanceof Error ? err.message : 'Falha ao abrir URL externo.');
    }
  };

  return (
    <div
      data-testid="chat-web-sources-card"
      className="mt-3 rounded-lg border border-cyan-500/25 bg-[#081523]/90 p-2.5 text-xs text-slate-200"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-1.5">
          <Globe className="h-3.5 w-3.5 shrink-0 text-cyan-400" />
          <span className="font-semibold text-cyan-100 truncate">
            Fontes Web Consultadas ({sources.length})
          </span>
          <span
            className="inline-flex items-center rounded bg-cyan-500/15 px-1.5 py-0.5 text-[10px] font-medium text-cyan-200 shrink-0"
            title="Conhecimento externo obtido da Internet pública"
          >
            Web Externa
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

      {openError && (
        <p className="mt-1.5 text-[11px] text-rose-300">{openError}</p>
      )}

      {expanded && (
        <div className="mt-2 space-y-1.5">
          {sources.map((src, idx) => {
            const safeUrl = isSafeHttpUrl(src.url) ? src.url : '';
            const wasCopied = copiedUrl === src.url;
            return (
              <div
                key={`${src.url}:${idx}`}
                className="rounded-md border border-slate-800/90 bg-[#0d1929] px-2.5 py-2 space-y-1"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="min-w-0 flex items-center gap-1.5">
                    <span className="truncate font-semibold text-slate-100" title={src.title}>
                      {src.title}
                    </span>
                  </div>
                  <div className="flex items-center gap-1 shrink-0">
                    <button
                      type="button"
                      onClick={() => handleCopyUrl(src.url)}
                      className="inline-flex items-center gap-1 rounded border border-slate-700/80 bg-slate-900/60 px-1.5 py-0.5 text-[10px] text-slate-300 hover:text-white cursor-pointer"
                      title="Copiar URL"
                    >
                      {wasCopied ? (
                        <Check className="h-2.5 w-2.5 text-emerald-400" />
                      ) : (
                        <Copy className="h-2.5 w-2.5" />
                      )}
                    </button>
                    {safeUrl && (
                      <a
                        href={safeUrl}
                        target={onOpenUrl ? undefined : '_blank'}
                        rel={onOpenUrl ? undefined : 'noopener noreferrer'}
                        onClick={(e) => {
                          void handleOpenExternal(e, safeUrl);
                        }}
                        data-testid={`chat-web-source-link-${idx}`}
                        className="inline-flex items-center gap-1 rounded border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 text-[11px] font-medium text-cyan-200 hover:bg-cyan-500/20 whitespace-nowrap cursor-pointer"
                        title={safeUrl}
                      >
                        <span>Abrir</span>
                        <ExternalLink className="h-2.5 w-2.5" />
                      </a>
                    )}
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-slate-400 font-mono">
                  <span className="text-cyan-300">{src.domain || src.provider}</span>
                  <span>·</span>
                  <span>{src.fetched ? 'Página consultada' : 'Excerto pesquisa'}</span>
                  {src.published_at && (
                    <>
                      <span>·</span>
                      <span className="inline-flex items-center gap-1 text-slate-300">
                        <Calendar className="h-2.5 w-2.5" />
                        <span>{src.published_at}</span>
                      </span>
                    </>
                  )}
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
