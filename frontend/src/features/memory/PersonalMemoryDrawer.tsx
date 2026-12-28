import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Brain,
  Check,
  Edit3,
  Loader2,
  Pin,
  Plus,
  Search,
  ShieldCheck,
  Trash2,
  X,
} from 'lucide-react';
import {
  invokeMemoryClearAll,
  invokeMemoryDelete,
  invokeMemoryGetSettings,
  invokeMemoryList,
  invokeMemorySetSettings,
  invokeMemoryTogglePin,
  invokeMemoryUpsert,
  MEMORY_CATEGORY_META,
  type PersonalMemoryCategory,
  type PersonalMemoryRecord,
  type PersonalMemorySettings,
} from './memoryApi';

interface PersonalMemoryDrawerProps {
  open: boolean;
  onClose: () => void;
  onCountChange?: (count: number) => void;
}

const CATEGORIES: Array<{ id: 'all' | PersonalMemoryCategory; label: string }> = [
  { id: 'all', label: 'Todas' },
  { id: 'preference', label: 'Preferências' },
  { id: 'project', label: 'Projetos' },
  { id: 'study', label: 'Estudo' },
  { id: 'workflow', label: 'Rotinas' },
  { id: 'fact', label: 'Factos' },
];

export const PersonalMemoryDrawer: React.FC<PersonalMemoryDrawerProps> = ({
  open,
  onClose,
  onCountChange,
}) => {
  const [memories, setMemories] = useState<PersonalMemoryRecord[]>([]);
  const [settings, setSettings] = useState<PersonalMemorySettings>({
    auto_recall_enabled: true,
    auto_capture_enabled: true,
    allow_cloud_context: false,
  });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [categoryFilter, setCategoryFilter] = useState<'all' | PersonalMemoryCategory>('all');
  const [searchQuery, setSearchQuery] = useState('');

  // Create / Edit Form
  const [editorOpen, setEditorOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | undefined>(undefined);
  const [title, setTitle] = useState('');
  const [content, setContent] = useState('');
  const [category, setCategory] = useState<PersonalMemoryCategory>('fact');
  const [tagsText, setTagsText] = useState('');
  const [importance, setImportance] = useState(3);
  const [pinned, setPinned] = useState(false);
  const [saving, setSaving] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [list, cfg] = await Promise.all([
        invokeMemoryList({ limit: 200 }),
        invokeMemoryGetSettings(),
      ]);
      setMemories(list);
      setSettings(cfg);
      onCountChange?.(list.length);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Falha ao carregar memória pessoal.');
    } finally {
      setLoading(false);
    }
  }, [onCountChange]);

  useEffect(() => {
    if (open) {
      void loadAll();
    }
  }, [open, loadAll]);

  const filtered = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return memories.filter((m) => {
      if (categoryFilter !== 'all' && m.category !== categoryFilter) return false;
      if (!q) return true;
      return (
        m.title.toLowerCase().includes(q) ||
        m.content.toLowerCase().includes(q) ||
        m.tags.some((t) => t.toLowerCase().includes(q))
      );
    });
  }, [memories, categoryFilter, searchQuery]);

  const openCreateForm = () => {
    setEditingId(undefined);
    setTitle('');
    setContent('');
    setCategory('preference');
    setTagsText('');
    setImportance(4);
    setPinned(false);
    setEditorOpen(true);
  };

  const openEditForm = (rec: PersonalMemoryRecord) => {
    setEditingId(rec.id);
    setTitle(rec.title);
    setContent(rec.content);
    setCategory(
      (rec.category in MEMORY_CATEGORY_META ? rec.category : 'fact') as PersonalMemoryCategory
    );
    setTagsText(rec.tags.join(', '));
    setImportance(rec.importance);
    setPinned(rec.pinned);
    setEditorOpen(true);
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!title.trim() || !content.trim()) return;
    setSaving(true);
    setError(null);
    try {
      const tags = tagsText
        .split(/[,\s]+/)
        .map((t) => t.replace(/^#/, '').trim())
        .filter(Boolean)
        .slice(0, 8);
      await invokeMemoryUpsert({
        id: editingId,
        category,
        title: title.trim(),
        content: content.trim(),
        tags,
        importance,
        pinned,
        source: 'manual',
      });
      setEditorOpen(false);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Erro ao guardar memória.');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (id: string) => {
    try {
      await invokeMemoryDelete(id);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Erro ao apagar memória.');
    }
  };

  const handleTogglePin = async (rec: PersonalMemoryRecord) => {
    try {
      await invokeMemoryTogglePin(rec.id, !rec.pinned);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Erro ao fixar memória.');
    }
  };

  const handleToggleSetting = async (key: keyof PersonalMemorySettings) => {
    const next = { ...settings, [key]: !settings[key] };
    setSettings(next);
    try {
      const saved = await invokeMemorySetSettings(next);
      setSettings(saved);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Erro ao atualizar privacidade.');
    }
  };

  const handleClearAll = async () => {
    try {
      await invokeMemoryClearAll();
      setConfirmClear(false);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Erro ao limpar memórias.');
    }
  };

  if (!open) return null;

  return (
    <div
      data-testid="personal-memory-drawer"
      className="fixed inset-0 z-[80] flex justify-end bg-black/65 backdrop-blur-sm"
      onClick={onClose}
    >
      <div
        className="flex h-full w-full max-w-xl flex-col border-l border-white/[0.10] bg-[#0b0d12]/98 text-[#f5f5f7] shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <header className="flex items-center justify-between gap-3 border-b border-white/[0.08] px-5 py-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl border border-[#e2a878]/35 bg-[#e2a878]/14 text-[#e2a878]">
              <Brain className="h-4 w-4" />
            </div>
            <div>
              <h2 className="text-[14px] font-semibold text-[#f5f5f7]">
                Memória Pessoal Contínua
              </h2>
              <p className="text-[11px] text-[#8e8e93]">
                SQLite 100% local · {memories.length} memória(s) ativa(s) entre sessões
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              data-testid="memory-add-btn"
              onClick={openCreateForm}
              className="inline-flex items-center gap-1.5 rounded-xl bg-[#e2a878] hover:bg-[#ebb78d] px-3 py-1.5 text-[11.5px] font-semibold text-[#0c0d10] cursor-pointer"
            >
              <Plus className="h-3.5 w-3.5" />
              <span>Nova Memória</span>
            </button>
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg p-1.5 text-[#8e8e93] hover:bg-white/[0.08] hover:text-white cursor-pointer"
              aria-label="Fechar Memória Pessoal"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </header>

        {/* Privacy & Behavior Toggles */}
        <div className="border-b border-white/[0.07] bg-[#0f1118]/90 px-5 py-3 space-y-2">
          <div className="flex items-center gap-1.5 text-[10.5px] font-semibold uppercase tracking-wider text-[#8e8e93]">
            <ShieldCheck className="h-3.5 w-3.5 text-[#30d158]" />
            <span>Privacidade &amp; Comportamento</span>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
            {(
              [
                ['auto_recall_enabled', 'Auto-Recall', 'Injeta contexto relevante no Chat/Voz'],
                ['auto_capture_enabled', 'Auto-Captura', 'Guarda "lembra-te que..." automaticamente'],
                ['allow_cloud_context', 'Enviar p/ Cloud', 'Partilhar memórias com Gemini/Claude'],
              ] as Array<[keyof PersonalMemorySettings, string, string]>
            ).map(([key, label, hint]) => {
              const active = settings[key];
              return (
                <button
                  key={key}
                  type="button"
                  role="switch"
                  aria-checked={active}
                  onClick={() => void handleToggleSetting(key)}
                  title={hint}
                  className={`flex items-center justify-between gap-2 rounded-xl border px-2.5 py-2 text-left transition cursor-pointer ${
                    active
                      ? 'border-[#30d158]/35 bg-[#30d158]/10 text-[#d1fae5]'
                      : 'border-white/[0.08] bg-white/[0.02] text-[#8e8e93] hover:bg-white/[0.05]'
                  }`}
                >
                  <span className="text-[11px] font-medium truncate">{label}</span>
                  <span
                    className={`h-2 w-2 rounded-full shrink-0 ${
                      active ? 'bg-[#30d158]' : 'bg-[#636366]'
                    }`}
                  />
                </button>
              );
            })}
          </div>
        </div>

        {/* Search & Category Tabs */}
        <div className="border-b border-white/[0.07] px-5 py-3 space-y-2.5">
          <div className="relative">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#636366]" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Pesquisar memórias, exames, projetos ou #tags…"
              className="w-full rounded-xl border border-white/[0.09] bg-black/35 py-2 pl-9 pr-3 text-[12px] text-[#f5f5f7] outline-none focus:border-[#e2a878]/50"
            />
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            {CATEGORIES.map((c) => (
              <button
                key={c.id}
                type="button"
                onClick={() => setCategoryFilter(c.id)}
                className={`rounded-full border px-2.5 py-1 text-[11px] font-medium transition cursor-pointer ${
                  categoryFilter === c.id
                    ? 'border-[#e2a878]/45 bg-[#e2a878]/16 text-[#fae1ca]'
                    : 'border-white/[0.08] bg-white/[0.03] text-[#8e8e93] hover:text-white'
                }`}
              >
                {c.label}
              </button>
            ))}
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 min-h-0 overflow-y-auto px-5 py-4 space-y-3">
          {error && (
            <div className="rounded-xl border border-[#ff453a]/35 bg-[#ff453a]/12 px-3.5 py-2 text-[12px] text-[#ffb3ae]">
              {error}
            </div>
          )}

          {editorOpen && (
            <form
              onSubmit={handleSave}
              data-testid="memory-editor-form"
              className="rounded-2xl border border-[#e2a878]/35 bg-[#12151e] p-4 space-y-3"
            >
              <div className="flex items-center justify-between">
                <span className="text-[12.5px] font-semibold text-[#fae1ca]">
                  {editingId ? 'Editar Memória' : 'Guardar Nova Memória Pessoal'}
                </span>
                <button
                  type="button"
                  onClick={() => setEditorOpen(false)}
                  className="text-[#8e8e93] hover:text-white cursor-pointer"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
              <input
                type="text"
                required
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="Título curto (ex.: Exame de Sistemas Distribuídos)"
                className="w-full rounded-xl border border-white/[0.10] bg-black/40 px-3 py-2 text-[12px] text-[#f5f5f7] outline-none focus:border-[#e2a878]/50"
              />
              <textarea
                required
                rows={3}
                value={content}
                onChange={(e) => setContent(e.target.value)}
                placeholder="Detalhe a recordar entre sessões (ex.: Exame dia 14, focar consenso Raft e Paxos)."
                className="w-full rounded-xl border border-white/[0.10] bg-black/40 px-3 py-2 text-[12px] text-[#f5f5f7] outline-none focus:border-[#e2a878]/50 resize-none"
              />
              <div className="grid grid-cols-2 gap-2.5">
                <select
                  value={category}
                  onChange={(e) => setCategory(e.target.value as PersonalMemoryCategory)}
                  className="rounded-xl border border-white/[0.10] bg-[#0b0d12] px-3 py-1.5 text-[11.5px] text-[#f5f5f7] outline-none"
                >
                  <option value="preference">Preferência</option>
                  <option value="project">Projeto</option>
                  <option value="study">Estudo</option>
                  <option value="workflow">Rotina</option>
                  <option value="fact">Facto</option>
                </select>
                <input
                  type="text"
                  value={tagsText}
                  onChange={(e) => setTagsText(e.target.value)}
                  placeholder="Tags (ex.: exame, raft)"
                  className="rounded-xl border border-white/[0.10] bg-black/40 px-3 py-1.5 text-[11.5px] text-[#f5f5f7] outline-none"
                />
              </div>
              <div className="flex items-center justify-between gap-3 pt-1">
                <label className="inline-flex items-center gap-2 text-[11.5px] text-[#d1d1d6] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={pinned}
                    onChange={(e) => setPinned(e.target.checked)}
                    className="accent-[#e2a878]"
                  />
                  <span>Fixar sempre no contexto</span>
                </label>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setEditorOpen(false)}
                    className="rounded-lg border border-white/[0.10] px-3 py-1.5 text-[11.5px] text-[#aeaeb2] hover:bg-white/[0.06] cursor-pointer"
                  >
                    Cancelar
                  </button>
                  <button
                    type="submit"
                    disabled={saving}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-[#e2a878] hover:bg-[#ebb78d] px-3.5 py-1.5 text-[11.5px] font-semibold text-[#0c0d10] disabled:opacity-50 cursor-pointer"
                  >
                    {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
                    <span>Guardar</span>
                  </button>
                </div>
              </div>
            </form>
          )}

          {loading ? (
            <div className="flex items-center justify-center py-12 text-[12px] text-[#8e8e93] gap-2">
              <Loader2 className="h-4 w-4 animate-spin text-[#e2a878]" />
              <span>A ler memória local…</span>
            </div>
          ) : filtered.length === 0 ? (
            <div className="rounded-2xl border border-dashed border-white/[0.10] bg-white/[0.02] p-8 text-center space-y-2">
              <Brain className="mx-auto h-7 w-7 text-[#e2a878]/50" />
              <div className="text-[13px] font-medium text-[#e5e5ea]">
                Ainda não existem memórias pessoais nesta vista
              </div>
              <p className="text-[11.5px] text-[#8e8e93] max-w-sm mx-auto">
                Adiciona uma memória acima ou diz no Chat/Voz{' '}
                <span className="text-[#fae1ca]">&ldquo;lembra-te que o meu exame de Redes é dia 14&rdquo;</span>.
              </p>
            </div>
          ) : (
            filtered.map((rec) => {
              const meta =
                MEMORY_CATEGORY_META[rec.category as PersonalMemoryCategory] ||
                MEMORY_CATEGORY_META.fact;
              return (
                <article
                  key={rec.id}
                  data-testid={`memory-card-${rec.id}`}
                  className={`rounded-2xl border p-3.5 space-y-2 transition ${
                    rec.pinned
                      ? 'border-[#e2a878]/35 bg-[#12141c]'
                      : 'border-white/[0.08] bg-[#0f1117]/90'
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span
                          className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${meta.badgeClass}`}
                        >
                          {meta.label}
                        </span>
                        {rec.pinned && (
                          <span className="rounded-full border border-[#e2a878]/35 bg-[#e2a878]/14 px-2 py-0.5 text-[10px] font-semibold text-[#fae1ca]">
                            Fixada
                          </span>
                        )}
                        <span className="text-[12.5px] font-semibold text-[#f5f5f7] truncate">
                          {rec.title}
                        </span>
                      </div>
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      <button
                        type="button"
                        onClick={() => void handleTogglePin(rec)}
                        title={rec.pinned ? 'Desafixar memória' : 'Fixar sempre no contexto'}
                        className={`rounded-lg p-1.5 transition cursor-pointer ${
                          rec.pinned
                            ? 'text-[#e2a878] bg-[#e2a878]/12'
                            : 'text-[#8e8e93] hover:bg-white/[0.06] hover:text-white'
                        }`}
                      >
                        <Pin className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        onClick={() => openEditForm(rec)}
                        title="Editar memória"
                        className="rounded-lg p-1.5 text-[#8e8e93] hover:bg-white/[0.06] hover:text-white cursor-pointer"
                      >
                        <Edit3 className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleDelete(rec.id)}
                        title="Apagar memória"
                        className="rounded-lg p-1.5 text-[#8e8e93] hover:bg-[#ff453a]/15 hover:text-[#ffb3ae] cursor-pointer"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>

                  <p className="text-[12px] leading-relaxed text-[#d1d1d6] whitespace-pre-wrap">
                    {rec.content}
                  </p>

                  <div className="flex flex-wrap items-center justify-between gap-2 pt-1 text-[10.5px] text-[#636366]">
                    <div className="flex flex-wrap items-center gap-1.5">
                      {rec.tags.map((tag) => (
                        <span
                          key={tag}
                          className="rounded-md border border-white/[0.06] bg-white/[0.03] px-1.5 py-0.5 text-[#8e8e93]"
                        >
                          #{tag}
                        </span>
                      ))}
                    </div>
                    <span>
                      usada {rec.recall_count}× · origem: {rec.source}
                    </span>
                  </div>
                </article>
              );
            })
          )}
        </div>

        {/* Footer */}
        {memories.length > 0 && (
          <footer className="flex items-center justify-between border-t border-white/[0.08] px-5 py-3 text-[11px] text-[#8e8e93]">
            <span>Dica: diz &ldquo;lembra-te que…&rdquo; no Chat ou por Voz.</span>
            {confirmClear ? (
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => setConfirmClear(false)}
                  className="rounded-lg border border-white/10 px-2.5 py-1 text-[#aeaeb2] hover:bg-white/[0.06] cursor-pointer"
                >
                  Cancelar
                </button>
                <button
                  type="button"
                  onClick={() => void handleClearAll()}
                  className="rounded-lg bg-[#ff453a] px-2.5 py-1 font-semibold text-white cursor-pointer"
                >
                  Confirmar Limpeza
                </button>
              </div>
            ) : (
              <button
                type="button"
                onClick={() => setConfirmClear(true)}
                className="text-[#ff6961] hover:underline cursor-pointer"
              >
                Limpar tudo
              </button>
            )}
          </footer>
        )}
      </div>
    </div>
  );
};
