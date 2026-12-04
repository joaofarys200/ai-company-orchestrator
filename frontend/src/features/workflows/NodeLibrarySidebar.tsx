import React, { useMemo, useState } from 'react';
import {
  Bot,
  Database,
  FileOutput,
  GitBranch,
  Globe,
  Plus,
  Rocket,
  Search,
  ShieldCheck,
  Sparkles,
  Zap,
} from 'lucide-react';
import type { NodeCategory, NodeTypeContract } from './types';

interface NodeLibrarySidebarProps {
  contracts: NodeTypeContract[];
  onAddNode: (nodeType: string) => void;
  onOpenProposeCustomNode: () => void;
}

const CATEGORY_ORDER: Array<{ id: NodeCategory; label: string; icon: React.ReactNode }> = [
  { id: 'trigger', label: '1. Triggers', icon: <Zap className="h-3.5 w-3.5 text-sky-400" /> },
  { id: 'ai_agent', label: '2. AI & Agents', icon: <Bot className="h-3.5 w-3.5 text-indigo-400" /> },
  { id: 'mission', label: '3. Missions', icon: <Rocket className="h-3.5 w-3.5 text-violet-400" /> },
  { id: 'logic', label: '4. Logic', icon: <GitBranch className="h-3.5 w-3.5 text-amber-400" /> },
  { id: 'integration', label: '5. Integrations', icon: <Globe className="h-3.5 w-3.5 text-cyan-400" /> },
  { id: 'data', label: '6. Data', icon: <Database className="h-3.5 w-3.5 text-teal-400" /> },
  { id: 'approval', label: '7. Human Approval', icon: <ShieldCheck className="h-3.5 w-3.5 text-orange-400" /> },
  { id: 'output', label: '8. Outputs', icon: <FileOutput className="h-3.5 w-3.5 text-emerald-400" /> },
  { id: 'custom', label: '9. Nós Personalizados', icon: <Sparkles className="h-3.5 w-3.5 text-fuchsia-400" /> },
];

export const NodeLibrarySidebar: React.FC<NodeLibrarySidebarProps> = ({
  contracts,
  onAddNode,
  onOpenProposeCustomNode,
}) => {
  const [search, setSearch] = useState('');

  const grouped = useMemo(() => {
    const q = search.trim().toLowerCase();
    const map: Record<string, NodeTypeContract[]> = {};
    for (const item of contracts) {
      const matches =
        !q ||
        item.name.toLowerCase().includes(q) ||
        item.description.toLowerCase().includes(q) ||
        item.type_id.toLowerCase().includes(q);
      if (!matches) continue;
      map[item.category] = map[item.category] || [];
      map[item.category].push(item);
    }
    return map;
  }, [contracts, search]);

  return (
    <aside
      data-testid="workflow-node-library"
      className="flex h-full w-64 shrink-0 flex-col border-r border-slate-800/80 bg-[#0b111a]"
    >
      <div className="border-b border-slate-800/80 p-3">
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-xs font-semibold tracking-wide text-slate-200">Biblioteca de Nós</h3>
          <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-mono text-slate-400">
            {contracts.length}
          </span>
        </div>
        <div className="relative mt-2">
          <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filtrar nós..."
            className="w-full rounded-md border border-slate-800 bg-[#0f1722] py-1.5 pl-8 pr-2.5 text-xs text-slate-200 placeholder:text-slate-500 focus:border-sky-400/50 focus:outline-none"
          />
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-2.5 space-y-4">
        {CATEGORY_ORDER.map((cat) => {
          const items = grouped[cat.id];
          if (!items || items.length === 0) return null;
          return (
            <section key={cat.id}>
              <div className="mb-1.5 flex items-center gap-1.5 px-1 text-[11px] font-semibold text-slate-300">
                {cat.icon}
                <span>{cat.label}</span>
              </div>
              <div className="space-y-1">
                {items.map((node) => (
                  <button
                    key={node.type_id}
                    type="button"
                    draggable
                    onDragStart={(e) => {
                      e.dataTransfer.setData('application/jarvis-workflow-node', node.type_id);
                      e.dataTransfer.effectAllowed = 'copy';
                    }}
                    onClick={() => onAddNode(node.type_id)}
                    title={`${node.description} (Arrasta para o canvas ou clica para adicionar)`}
                    className="group flex w-full items-start justify-between gap-2 rounded-lg border border-slate-800/80 bg-[#0f1722]/70 p-2 text-left transition hover:border-sky-400/40 hover:bg-[#141e2e] cursor-pointer"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[11px] font-semibold text-slate-100 group-hover:text-sky-200">
                        {node.name}
                      </div>
                      <div className="mt-0.5 line-clamp-2 text-[10px] leading-snug text-slate-400">
                        {node.description}
                      </div>
                    </div>
                    <Plus className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-500 group-hover:text-sky-300" />
                  </button>
                ))}
              </div>
            </section>
          );
        })}
      </div>

      <div className="border-t border-slate-800/80 p-2.5">
        <button
          type="button"
          onClick={onOpenProposeCustomNode}
          className="flex w-full items-center justify-center gap-1.5 rounded-lg border border-fuchsia-400/35 bg-fuchsia-500/10 px-3 py-2 text-[11px] font-semibold text-fuchsia-200 hover:bg-fuchsia-500/20 cursor-pointer"
        >
          <Sparkles className="h-3.5 w-3.5" />
          <span>Propor Novo Tipo de Nó</span>
        </button>
      </div>
    </aside>
  );
};
