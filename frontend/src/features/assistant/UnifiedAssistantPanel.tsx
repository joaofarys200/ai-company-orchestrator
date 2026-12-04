import React from 'react';
import { Bot, Sparkles, X } from 'lucide-react';
import { ChatPanel } from '../chat';
import {
  CANONICAL_AGENTS,
  type CanonicalAgentId,
  type DomainContextSummary,
} from '../workspace/unifiedNavigation.ts';

interface UnifiedAssistantPanelProps {
  contextSummary: DomainContextSummary;
  selectedAgentId: CanonicalAgentId | null;
  onSelectAgent: (id: CanonicalAgentId | null) => void;
  onQuickPrompt: (prompt: string, agentId?: CanonicalAgentId) => void;
  onClose: () => void;
  onExpandChange?: (wide: boolean) => void;
}

/**
 * Single contextual right-hand JARVIS Assistant panel consolidating active domain context,
 * canonical specialist selection (Alex, Clara, Devon, Quinn), full Chat/History/Voice,
 * and technical system logs inside one unified chrome.
 */
export const UnifiedAssistantPanel: React.FC<UnifiedAssistantPanelProps> = ({
  contextSummary,
  selectedAgentId,
  onSelectAgent,
  onQuickPrompt,
  onClose,
  onExpandChange,
}) => {
  const activeAgent = selectedAgentId
    ? CANONICAL_AGENTS.find((a) => a.id === selectedAgentId) ?? null
    : null;

  const contextStrip = (
    <div className="border-b border-slate-800/80 bg-[#0b111a] px-3.5 py-2.5 shrink-0">
      <div className="flex items-center justify-between gap-2">
        <div className="min-w-0">
          <div className="text-xs font-semibold text-slate-100 truncate">
            {contextSummary.domainLabel} • {contextSummary.activeEntityLabel}
          </div>
          <div className="mt-0.5 text-xs text-slate-400 truncate">
            {contextSummary.contextHint}
          </div>
        </div>
      </div>

      {/* Quick Canonical Specialist Selector: Alex, Clara, Devon, Quinn */}
      <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
        <span className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-400 mr-0.5">
          <Bot className="h-3.5 w-3.5 text-sky-400" />
        </span>
        {CANONICAL_AGENTS.map((agent) => {
          const isSelected = selectedAgentId === agent.id;
          return (
            <button
              key={agent.id}
              type="button"
              data-testid={`agent-pill-${agent.id}`}
              onClick={() => onSelectAgent(isSelected ? null : agent.id)}
              title={`${agent.name} — ${agent.role}`}
              className={`rounded-md border px-2 py-0.5 text-[11px] font-semibold transition cursor-pointer whitespace-nowrap ${
                isSelected
                  ? agent.badgeClasses
                  : 'border-slate-700/80 bg-[#0f1722] text-slate-300 hover:border-slate-600 hover:text-white'
              }`}
            >
              {agent.name}
            </button>
          );
        })}
        {activeAgent && (
          <span className="ml-1 text-[11px] text-slate-300 truncate">
            {activeAgent.role}
          </span>
        )}
      </div>

      {contextSummary.quickPrompts.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {contextSummary.quickPrompts.map((item, idx) => (
            <button
              key={`${item.label}-${idx}`}
              type="button"
              onClick={() => onQuickPrompt(item.prompt, item.preferredAgent)}
              className="rounded-md border border-slate-700/80 bg-[#0f1722] px-2.5 py-0.5 text-[11px] font-medium text-slate-200 transition hover:border-sky-400/40 hover:text-sky-100 cursor-pointer whitespace-nowrap"
            >
              {item.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );

  return (
    <div className="flex h-full w-full flex-col overflow-hidden bg-[#080c12]">
      <div className="flex h-10 shrink-0 items-center justify-between border-b border-slate-800/80 bg-[#0b111a] px-3.5">
        <div className="flex items-center gap-2 text-xs font-semibold text-sky-200">
          <Sparkles className="h-3.5 w-3.5 text-sky-400" />
          <span>Assistente JARVIS</span>
          {activeAgent && (
            <span className={`rounded border px-1.5 py-0.5 text-[11px] font-medium ${activeAgent.badgeClasses}`}>
              {activeAgent.name}
            </span>
          )}
        </div>
        <button
          type="button"
          onClick={onClose}
          className="rounded-md p-1 text-slate-300 transition hover:bg-slate-800 hover:text-white cursor-pointer"
          title="Fechar assistente (Ctrl+J)"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      </div>

      <div className="min-h-0 flex-1 overflow-hidden">
        <ChatPanel
          embedded
          topSlot={contextStrip}
          selectedAgentId={selectedAgentId}
          contextSummary={contextSummary}
          onExpandChange={onExpandChange}
        />
      </div>
    </div>
  );
};
