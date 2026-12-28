import React, { useState, useEffect, useRef } from 'react';
import { useAppSession } from '../../context/AppSessionContext';
import { useTransportSystem } from '../../transport';
import {
  Bot,
  Brain,
  User,
  Trash2,
  Sparkles,
  Terminal,
  MessageSquare,
  PanelLeftClose,
  PanelLeft,
  Plus,
  Maximize2,
  Minimize2,
  Copy,
  Check,
  Users,
  Globe,
  Loader2,
  XCircle,
} from 'lucide-react';
import { motion, AnimatePresence } from 'framer-motion';
import { ChatSidebar } from './ChatSidebar';
import { SystemConsolePanel } from './SystemConsolePanel';
import { ChatPromptInput } from './ChatPromptInput';
import { ChatAttachmentBar } from './ChatAttachmentBar';
import { ChatStudyResultCard } from './ChatStudyResultCard';
import { ChatVaultSourcesCard } from './ChatVaultSourcesCard';
import { ChatWebSourcesCard } from './ChatWebSourcesCard';
import { GenerativeWidgetRenderer } from '../genui/GenerativeWidgetRenderer';
import { extractGenerativeWidgets } from '../genui/widgetSchema';
import { PersonalMemoryDrawer } from '../memory/PersonalMemoryDrawer';
import { invokeMemoryList } from '../memory/memoryApi';
import { AgentLibrary } from '../settings/AgentLibrary';
import type { ChatMessage } from '../../protocol/websocket';
import type { ChatAttachment } from './types';
import {
  buildCanonicalAgentDirective,
  type CanonicalAgentId,
  type DomainContextSummary,
} from '../workspace/unifiedNavigation.ts';

interface ChatPanelProps {
  embedded?: boolean;
  topSlot?: React.ReactNode;
  selectedAgentId?: CanonicalAgentId | null;
  contextSummary?: DomainContextSummary;
  onExpandChange?: (wide: boolean) => void;
}

const escapeHtml = (value: string) =>
  value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#039;');

export const ChatPanel: React.FC<ChatPanelProps> = ({
  embedded = false,
  topSlot,
  selectedAgentId = null,
  contextSummary,
  onExpandChange,
}) => {
  const {
    chatMessages,
    systemLogs,
    clearSystemLogs,
    chatSessions,
    activeSessionId,
    switchChatSession,
    createNewChatSession,
    deleteChatSession,
    renameChatSession,
    promptHistory,
    projectFiles,
    activeTemplate,
    voiceStatus,
    voiceMode,
    voiceLanguage,
    voiceError,
    voiceTtsEnabled,
    sendDirective,
    toggleVoice,
    setVoiceLanguage,
    setVoiceTtsEnabled,
    cancelVoiceOperation,
    stopVoiceSpeaking,
    clearChat,
    isConnected,
    studyOperations,
    navigateToStudyTarget,
    cancelStudyOperation,
    openVaultNoteFromChat,
    webResearchOperations,
    cancelWebResearch,
    dismissWebResearchStatus,
  } = useAppSession();
  const transportSystem = useTransportSystem();

  const [activeTab, setActiveTab] = useState<'chat' | 'system'>('chat');
  const [showSidebar, setShowSidebar] = useState(false);
  const [isWide, setIsWide] = useState(false);
  const [agentLibraryOpen, setAgentLibraryOpen] = useState<boolean>(false);
  const [memoryDrawerOpen, setMemoryDrawerOpen] = useState<boolean>(false);
  const [memoryCount, setMemoryCount] = useState<number>(0);

  useEffect(() => {
    if (!transportSystem.isNativeDesktop()) return;
    let cancelled = false;
    void invokeMemoryList({ limit: 200 })
      .then((list) => {
        if (!cancelled) setMemoryCount(list.length);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [transportSystem]);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const handleCopy = (id: string, text: string) => {
    try {
      navigator.clipboard.writeText(text);
      setCopiedId(id);
      setTimeout(() => setCopiedId(null), 2000);
    } catch (err) {
      console.warn('[ChatPanel] Falha ao copiar texto:', err);
    }
  };

  const logRef = useRef<HTMLDivElement>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const audioObjectUrlRef = useRef<string | null>(null);
  const playedAudioIds = useRef<Set<string>>(new Set());

  useEffect(() => {
    return () => {
      if (audioRef.current) {
        audioRef.current.pause();
      }
      if (audioObjectUrlRef.current) {
        URL.revokeObjectURL(audioObjectUrlRef.current);
        audioObjectUrlRef.current = null;
      }
    };
  }, []);

  // Auto-scroll to bottom of chat on new messages
  useEffect(() => {
    if (activeTab === 'chat' && logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight;
    }
  }, [chatMessages, activeTab]);

  // Autoplay TTS audio when a message arrives with base64 audio (Blob URL compatible with media-src 'self' blob:)
  useEffect(() => {
    const lastMsg = chatMessages[chatMessages.length - 1];
    if (lastMsg && lastMsg.audio && !playedAudioIds.current.has(lastMsg.id)) {
      playedAudioIds.current.add(lastMsg.id);
      try {
        if (audioRef.current) {
          audioRef.current.pause();
        }
        if (audioObjectUrlRef.current) {
          URL.revokeObjectURL(audioObjectUrlRef.current);
          audioObjectUrlRef.current = null;
        }
        const binary = atob(lastMsg.audio);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i++) {
          bytes[i] = binary.charCodeAt(i);
        }
        const blob = new Blob([bytes], { type: 'audio/mp3' });
        const audioUrl = URL.createObjectURL(blob);
        audioObjectUrlRef.current = audioUrl;
        audioRef.current = new Audio(audioUrl);
        audioRef.current.play().catch((err) => {
          console.warn('[TTS] Autoplay blocked or failed:', err);
        });
      } catch (e) {
        console.error('[TTS] Error playing audio:', e);
      }
    }
  }, [chatMessages]);

  const activeSession = chatSessions.find((s) => s.id === activeSessionId);
  const isHandsFree = voiceStatus !== 'offline' && voiceStatus !== 'error';

  const handleSendMessage = (text: string, attachments: ChatAttachment[]): boolean => {
    const formatted = selectedAgentId
      ? buildCanonicalAgentDirective(selectedAgentId, text, contextSummary)
      : text;
    return sendDirective(formatted, attachments);
  };

  const renderMessageContent = (msg: ChatMessage) => {
    const { cleanText, widgets } = extractGenerativeWidgets(msg.content || '');
    let text = escapeHtml(cleanText);
    // Format markdown bold, italics, code, and newlines
    text = text
      .replace(/\*\*(.*?)\*\*/g, '<strong class="text-white font-semibold">$1</strong>')
      .replace(/\*(.*?)\*/g, '<em class="text-cyan-200/90">$1</em>')
      .replace(
        /`([^`]+)`/g,
        '<code class="px-1.5 py-0.5 rounded bg-black/50 border border-white/10 text-cyan-300 font-mono text-xs select-text">$1</code>'
      )
      .replace(/\n/g, '<br />');

    return (
      <>
        {cleanText && <span dangerouslySetInnerHTML={{ __html: text }} />}
        {widgets.length > 0 && (
          <GenerativeWidgetRenderer
            widgets={widgets}
            onOpenUrl={
              transportSystem.isNativeDesktop()
                ? (url) => transportSystem.openPath(url)
                : undefined
            }
          />
        )}
      </>
    );
  };

  return (
    <div
      className={`flex h-full w-full overflow-hidden bg-[#080c12] transition-all duration-200 ${!embedded && isWide ? 'lg:min-w-[820px]' : ''
        }`}
    >
      {/* ── SIDEBAR DE HISTÓRICO DE CONVERSAS (ESTILO CHATGPT) ── */}
      <AnimatePresence>
        {showSidebar && (
          <motion.div
            initial={{ width: 0, opacity: 0 }}
            animate={{ width: 280, opacity: 1 }}
            exit={{ width: 0, opacity: 0 }}
            transition={{ type: 'spring', damping: 28, stiffness: 220 }}
            className="h-full shrink-0 overflow-hidden z-20 border-r border-slate-800/80 bg-[#0b111a]"
          >
            <div className="w-[280px] h-full">
              <ChatSidebar
                sessions={chatSessions}
                activeSessionId={activeSessionId}
                onSelectSession={(id) => {
                  switchChatSession(id);
                  if (window.innerWidth < 640) setShowSidebar(false);
                }}
                onNewSession={() => {
                  createNewChatSession();
                  if (window.innerWidth < 640) setShowSidebar(false);
                }}
                onDeleteSession={deleteChatSession}
                onRenameSession={renameChatSession}
                onCloseSidebar={() => setShowSidebar(false)}
              />
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* ── CONTEÚDO PRINCIPAL (CHAT OU CONSOLA CENTRAL) ── */}
      <div className="@container flex flex-col flex-1 h-full min-w-0 overflow-hidden bg-transparent">
        {/* Top Navigation & Channel Switcher: two-tier hierarchy prevents collision across 320px-680px */}
        <div
          data-testid="chat-panel-header"
          className="flex flex-col gap-2 px-3 py-2.5 border-b border-slate-800/90 bg-[#0b111a] shrink-0"
        >
          {/* Row 1: Session History, New Chat & Panel Actions */}
          <div className="flex items-center justify-between gap-2 min-w-0">
            <div className="flex items-center gap-1.5 min-w-0">
              <button
                type="button"
                onClick={() => setShowSidebar((prev) => !prev)}
                className={`inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium whitespace-nowrap shrink-0 transition-colors cursor-pointer ${showSidebar
                  ? 'bg-sky-500/15 border-sky-400/40 text-sky-100'
                  : 'bg-[#0f1722] border-slate-700/80 text-slate-200 hover:border-slate-600 hover:text-white'
                  }`}
                title={showSidebar ? 'Ocultar histórico de conversas' : 'Ver histórico de conversas'}
              >
                {showSidebar ? <PanelLeftClose className="w-3.5 h-3.5 shrink-0" /> : <PanelLeft className="w-3.5 h-3.5 shrink-0" />}
                <span>Histórico</span>
              </button>

              <button
                type="button"
                onClick={() => createNewChatSession()}
                className="inline-flex h-8 items-center gap-1.5 rounded-md border border-slate-700/80 bg-[#0f1722] px-2.5 text-xs font-medium text-slate-200 hover:text-sky-100 hover:border-sky-400/40 whitespace-nowrap shrink-0 transition-colors cursor-pointer"
                title="Nova conversa"
              >
                <Plus className="w-3.5 h-3.5 shrink-0" />
                <span>Novo chat</span>
              </button>
            </div>

            <div className="flex items-center gap-1.5 shrink-0">
              <button
                type="button"
                onClick={() => {
                  setIsWide((prev) => {
                    const next = !prev;
                    onExpandChange?.(next);
                    return next;
                  });
                }}
                className="inline-flex h-8 w-8 items-center justify-center rounded-md border border-slate-700/80 bg-[#0f1722] text-slate-300 hover:text-white hover:border-slate-600 transition-colors cursor-pointer shrink-0"
                title={isWide ? 'Largura normal' : 'Expandir largura'}
                aria-label={isWide ? 'Largura normal' : 'Expandir largura'}
              >
                {isWide ? <Minimize2 className="w-3.5 h-3.5" /> : <Maximize2 className="w-3.5 h-3.5" />}
              </button>

              <button
                type="button"
                onClick={activeTab === 'chat' ? clearChat : clearSystemLogs}
                className="inline-flex h-8 w-8 items-center justify-center rounded-md border border-slate-700/80 bg-[#0f1722] text-slate-300 hover:text-rose-200 hover:bg-rose-950/40 hover:border-rose-500/40 transition-colors cursor-pointer shrink-0"
                title={activeTab === 'chat' ? 'Limpar mensagens da conversa' : 'Limpar consola central'}
                aria-label={activeTab === 'chat' ? 'Limpar mensagens da conversa' : 'Limpar consola central'}
              >
                <Trash2 className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>

          {/* Row 2: Conversa IA / Consola Central Switcher & Specialists Access */}
          <div className="flex flex-wrap items-center justify-between gap-1.5 min-w-0">
            <div className="inline-flex items-center rounded-lg bg-[#070b11] border border-slate-800 p-0.5 max-w-full min-w-0">
              <button
                type="button"
                onClick={() => setActiveTab('chat')}
                className={`inline-flex h-7 items-center gap-1 px-2 rounded-md text-xs font-semibold whitespace-nowrap shrink-0 transition-colors cursor-pointer ${activeTab === 'chat'
                  ? 'bg-sky-500/15 border border-sky-400/35 text-sky-100 shadow-sm'
                  : 'text-slate-300 hover:text-white border border-transparent'
                  }`}
              >
                <Sparkles className="w-3 h-3 text-sky-400 shrink-0" />
                <span>Conversa IA</span>
                <span className="text-[11px] text-slate-300 font-mono">({chatMessages.length})</span>
              </button>

              <button
                type="button"
                onClick={() => setActiveTab('system')}
                className={`inline-flex h-7 items-center gap-1 px-2 rounded-md text-xs font-semibold whitespace-nowrap shrink-0 transition-colors cursor-pointer ${activeTab === 'system'
                  ? 'bg-slate-800 border border-slate-600/60 text-white shadow-sm'
                  : 'text-slate-300 hover:text-white border border-transparent'
                  }`}
              >
                <Terminal className="w-3 h-3 text-amber-400 shrink-0" />
                <span>Consola Central</span>
                <span
                  className={`text-[11px] font-mono px-1 rounded ${systemLogs.length > 0 ? 'bg-amber-500/20 text-amber-200' : 'text-slate-300'
                    }`}
                >
                  {systemLogs.length}
                </span>
              </button>
            </div>

            <button
              type="button"
              data-testid="chat-memory-btn"
              onClick={() => setMemoryDrawerOpen(true)}
              className="inline-flex h-7.5 items-center gap-1.5 rounded-md border border-slate-700/80 bg-[#0f1722] px-2 text-xs font-medium text-slate-200 hover:text-amber-200 hover:border-amber-400/40 whitespace-nowrap shrink-0 transition-colors cursor-pointer"
              title="Memória Pessoal Contínua (SQLite local)"
            >
              <Brain className="w-3.5 h-3.5 shrink-0 text-[#e2a878]" />
              <span>Memória</span>
              {memoryCount > 0 && (
                <span className="rounded bg-[#e2a878]/20 px-1 text-[10px] font-mono text-[#fae1ca]">
                  {memoryCount}
                </span>
              )}
            </button>

            <button
              type="button"
              onClick={() => setAgentLibraryOpen(true)}
              className="inline-flex h-7.5 items-center gap-1.5 rounded-md border border-slate-700/80 bg-[#0f1722] px-2 text-xs font-medium text-slate-200 hover:text-sky-200 hover:border-sky-400/40 whitespace-nowrap shrink-0 transition-colors cursor-pointer"
              title="Biblioteca de subagentes especializados"
            >
              <Users className="w-3.5 h-3.5 shrink-0 text-sky-400" />
              <span>Especialistas</span>
            </button>
          </div>
        </div>

        {/* Optional Unified Context + Canonical Agents Slot */}
        {topSlot}

        {/* ── TAB 1: CONVERSA IA (DIALOGO LIMPO + ANEXOS) ── */}
        {activeTab === 'chat' && (
          <div className="flex flex-col flex-1 h-full min-h-0 overflow-hidden">
            {/* Active Session Title Sub-header */}
            <div className="px-3.5 py-2 border-b border-slate-800/80 bg-[#0b111a] flex items-center justify-between gap-2 text-xs text-slate-300">
              <div className="flex items-center gap-2 min-w-0 truncate">
                <MessageSquare className="w-3.5 h-3.5 text-sky-400 shrink-0" />
                <span className="font-semibold text-slate-100 truncate">
                  {activeSession?.title || 'Conversa ativa'}
                </span>
              </div>
              <span className="text-[11px] text-slate-400 font-mono shrink-0 whitespace-nowrap">
                Jarvis AI Assistant
              </span>
            </div>

            {(() => {
              const allWebOps = Object.values(webResearchOperations || {});
              const activeWebOp =
                allWebOps.find((op) =>
                  op.status === 'SEARCHING' || op.status === 'FETCHING_PAGES' || op.status === 'SYNTHESIZING'
                ) ||
                [...allWebOps].reverse().find((op) => op.status === 'FAILED' || op.status === 'CANCELLED');
              if (!activeWebOp) return null;
              const isRunningWeb =
                activeWebOp.status === 'SEARCHING' ||
                activeWebOp.status === 'FETCHING_PAGES' ||
                activeWebOp.status === 'SYNTHESIZING';
              const isFailedWeb = activeWebOp.status === 'FAILED';
              return (
                <div
                  data-testid="chat-web-research-banner"
                  className={`mx-3 mt-2.5 rounded-lg border px-3 py-2 text-xs space-y-1.5 ${isFailedWeb
                    ? 'border-rose-500/35 bg-rose-950/30 text-rose-100'
                    : activeWebOp.status === 'CANCELLED'
                      ? 'border-amber-500/35 bg-amber-950/25 text-amber-100'
                      : 'border-cyan-500/30 bg-[#091522] text-cyan-100'
                    }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      {isRunningWeb ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin text-cyan-300 shrink-0" />
                      ) : (
                        <Globe className="h-3.5 w-3.5 text-cyan-300 shrink-0" />
                      )}
                      <span className="font-medium truncate">
                        {activeWebOp.message || activeWebOp.stage}
                      </span>
                    </div>
                    {isRunningWeb ? (
                      <button
                        type="button"
                        data-testid="chat-web-research-cancel-btn"
                        onClick={() => cancelWebResearch(activeWebOp.operation_id)}
                        className="inline-flex items-center gap-1 rounded border border-rose-500/35 bg-rose-950/40 px-2 py-0.5 text-[11px] font-medium text-rose-200 hover:bg-rose-900/50 cursor-pointer shrink-0 whitespace-nowrap"
                      >
                        <XCircle className="h-3 w-3" />
                        <span>Cancelar</span>
                      </button>
                    ) : (
                      <button
                        type="button"
                        onClick={() => dismissWebResearchStatus(activeWebOp.operation_id)}
                        className="text-[11px] text-slate-300 hover:text-white cursor-pointer shrink-0"
                      >
                        Fechar
                      </button>
                    )}
                  </div>
                  {activeWebOp.pages_consulted && activeWebOp.pages_consulted.length > 0 && (
                    <div className="flex flex-wrap gap-1.5 pt-0.5">
                      {activeWebOp.pages_consulted.map((p, pIdx) => (
                        <span
                          key={`${p.url}:${pIdx}`}
                          className="inline-flex items-center gap-1 rounded border border-slate-700/80 bg-[#0d1929] px-1.5 py-0.5 text-[10px] font-mono text-slate-300 max-w-[200px] truncate"
                          title={p.url}
                        >
                          <span
                            className={`h-1.5 w-1.5 rounded-full shrink-0 ${p.status === 'fetched'
                              ? 'bg-emerald-400'
                              : p.status === 'failed'
                                ? 'bg-rose-400'
                                : 'bg-cyan-400'
                              }`}
                          />
                          <span className="truncate">{p.domain || p.title}</span>
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              );
            })()}

            {/* Dialogue Bubbles Stream */}
            <div
              ref={logRef}
              className="flex-1 p-4 overflow-y-auto space-y-4 scroll-smooth bg-[#080c12] select-text"
              style={{ scrollbarWidth: 'thin' }}
            >
              {chatMessages.length === 0 ? (
                <div className="text-slate-300 text-center py-20 text-sm flex flex-col items-center justify-center gap-3 select-none">
                  <div className="h-14 w-14 rounded-xl border border-sky-400/25 bg-sky-500/10 flex items-center justify-center">
                    <Bot className="w-7 h-7 text-sky-300" />
                  </div>
                  <span className="text-slate-100 font-semibold text-base">Olá, em que posso ajudar hoje?</span>
                  <p className="text-slate-400 text-xs max-w-sm leading-relaxed">
                    Podes dar instruções por voz, escrever tarefas de código, anexar fotos e documentos para contexto, ou referenciar ficheiros com <kbd className="bg-slate-800/90 border border-slate-700 px-1.5 py-0.5 rounded text-slate-200 font-mono">@ficheiro</kbd>.
                  </p>
                </div>
              ) : (
                <AnimatePresence initial={false}>
                  {chatMessages.map((msg) => {
                    const displaySender = msg.sender.toUpperCase() === 'OPENCLAW' ? 'JARVIS' : msg.sender;
                    const isSystem = displaySender === 'SISTEMA';
                    const isUser = displaySender === 'CLIENTE' || displaySender === 'USER';
                    const isMission =
                      msg.role === 'Missão' ||
                      msg.role === 'Mission' ||
                      msg.content.includes('Missão criada:') ||
                      msg.content.includes('Missão concluída:');
                    const isSafety = msg.role === 'Segurança' || msg.content.includes('⛔ Pedido recusado');
                    const isError = msg.content.includes('❌ A missão') || msg.content.includes('falhou:');

                    if (isSystem) {
                      return (
                        <motion.div
                          initial={{ opacity: 0, y: 4 }}
                          animate={{ opacity: 1, y: 0 }}
                          key={msg.id}
                          className="text-cyan-200 leading-relaxed text-xs text-center py-1 px-3 rounded-full bg-cyan-950/30 border border-cyan-400/20 max-w-[85%] mx-auto select-text"
                        >
                          <span className="text-slate-400 mr-1.5 font-mono">[{msg.timestamp}]</span>
                          {msg.content}
                        </motion.div>
                      );
                    }

                    return (
                      <motion.div
                        initial={{ opacity: 0, scale: 0.97, y: 6 }}
                        animate={{ opacity: 1, scale: 1, y: 0 }}
                        transition={{ duration: 0.18 }}
                        key={msg.id}
                        className={`flex ${isUser ? 'justify-end' : 'justify-start'} w-full group`}
                      >
                        <div className="flex flex-col max-w-[88%] gap-1.5">
                          {/* Bubble Header */}
                          <div
                            className={`flex items-center gap-1.5 px-1 text-[11px] text-slate-400 ${isUser ? 'justify-end' : 'justify-start'
                              }`}
                          >
                            {isUser ? (
                              <>
                                <button
                                  onClick={() => handleCopy(msg.id, msg.content)}
                                  className="opacity-0 group-hover:opacity-100 hover:text-cyan-200 px-1 py-0.5 rounded transition-all cursor-pointer flex items-center gap-1 text-[11px] text-slate-400 hover:bg-white/10 mr-1 select-none"
                                  title="Copiar mensagem"
                                >
                                  {copiedId === msg.id ? (
                                    <>
                                      <Check className="w-3 h-3 text-emerald-400" />
                                      <span className="text-emerald-300">Copiado</span>
                                    </>
                                  ) : (
                                    <>
                                      <Copy className="w-3 h-3" />
                                      <span>Copiar</span>
                                    </>
                                  )}
                                </button>
                                <span className="font-mono">{msg.timestamp}</span>
                                <span className="text-sky-300 font-bold uppercase">{displaySender}</span>
                                <User className="w-3 h-3 text-sky-400" />
                              </>
                            ) : (
                              <>
                                <Bot className="w-3 h-3 text-cyan-300" />
                                <span className="text-cyan-300 font-bold uppercase">{displaySender}</span>
                                <span className="text-[11px] text-slate-400">({msg.role})</span>
                                <span className="font-mono">{msg.timestamp}</span>
                                <button
                                  onClick={() => handleCopy(msg.id, msg.content)}
                                  className="opacity-0 group-hover:opacity-100 hover:text-cyan-200 px-1 py-0.5 rounded transition-all cursor-pointer flex items-center gap-1 text-[11px] text-slate-400 hover:bg-white/10 ml-1 select-none"
                                  title="Copiar mensagem"
                                >
                                  {copiedId === msg.id ? (
                                    <>
                                      <Check className="w-3 h-3 text-emerald-400" />
                                      <span className="text-emerald-300">Copiado</span>
                                    </>
                                  ) : (
                                    <>
                                      <Copy className="w-3 h-3" />
                                      <span>Copiar</span>
                                    </>
                                  )}
                                </button>
                              </>
                            )}
                          </div>

                          {/* Bubble Body */}
                          <div
                            className={`p-3.5 rounded-lg shadow-sm border text-sm leading-relaxed transition-all font-sans select-text cursor-text ${isUser
                              ? 'bg-sky-500/10 border-sky-400/25 text-sky-50'
                              : isSafety
                                ? 'bg-rose-950/25 border-rose-500/35 text-rose-100'
                                : isError
                                  ? 'bg-red-950/25 border-red-500/35 text-red-100'
                                  : isMission
                                    ? 'bg-[#0f1722] border-sky-500/30 text-slate-100'
                                    : 'bg-[#0f1722]/90 border-slate-800/90 text-slate-100'
                              }`}
                          >
                            {/* Attached Media/Docs in Message */}
                            {msg.attachments && msg.attachments.length > 0 && (
                              <div className="mb-2 select-none">
                                <ChatAttachmentBar attachments={msg.attachments} readOnly />
                              </div>
                            )}

                            <div className="select-text cursor-text">{renderMessageContent(msg)}</div>
                            {msg.study_card && (
                              <ChatStudyResultCard
                                card={msg.study_card}
                                liveOp={studyOperations[msg.study_card.operation_id]}
                                onNavigate={navigateToStudyTarget}
                                onCancelOperation={cancelStudyOperation}
                              />
                            )}
                            {msg.rag_sources && msg.rag_sources.length > 0 && (
                              <ChatVaultSourcesCard
                                sources={msg.rag_sources}
                                onOpenNote={openVaultNoteFromChat}
                              />
                            )}
                            {msg.web_sources && msg.web_sources.length > 0 && (
                              <ChatWebSourcesCard
                                sources={msg.web_sources}
                                onOpenUrl={
                                  transportSystem.isNativeDesktop()
                                    ? (url) => transportSystem.openPath(url)
                                    : undefined
                                }
                              />
                            )}
                          </div>
                        </div>
                      </motion.div>
                    );
                  })}
                </AnimatePresence>
              )}
            </div>

            {/* Template Suggestions */}
            {activeTemplate?.suggestions && activeTemplate.suggestions.length > 0 && (
              <div className="flex flex-wrap gap-1.5 px-4 py-2 border-t border-white/8 bg-white/[0.015] shrink-0">
                {activeTemplate.suggestions.map((s, idx) => (
                  <button
                    key={idx}
                    onClick={() => sendDirective(s.prompt)}
                    className="flex items-center gap-1 px-2.5 py-1 text-xs rounded-md bg-white/[0.035] border border-white/8 hover:bg-cyan-300/10 hover:border-cyan-300/25 text-cyan-100 transition-all cursor-pointer"
                  >
                    <span>{s.label}</span>
                  </button>
                ))}
              </div>
            )}

            {/* Remodeled Large Context-Aware Prompt Input */}
            <ChatPromptInput
              onSendMessage={handleSendMessage}
              promptHistory={promptHistory}
              projectFiles={projectFiles}
              isHandsFree={isHandsFree}
              voiceStatus={voiceStatus}
              voiceMode={voiceMode}
              voiceLanguage={voiceLanguage}
              voiceError={voiceError}
              voiceTtsEnabled={voiceTtsEnabled}
              onToggleHandsFree={() =>
                toggleVoice(voiceStatus === 'offline' || voiceStatus === 'error', { mode: 'hands_free' })
              }
              onStartSingleVoice={() => toggleVoice(true, { mode: 'single' })}
              onSetVoiceLanguage={setVoiceLanguage}
              onToggleTts={setVoiceTtsEnabled}
              onCancelVoice={cancelVoiceOperation}
              onStopSpeaking={stopVoiceSpeaking}
            />
          </div>
        )}

        {/* ── TAB 2: CONSOLA CENTRAL DE SISTEMA (SENTINEL & LOGS) ── */}
        {activeTab === 'system' && (
          <div className="flex-1 h-full min-h-0 overflow-hidden">
            <SystemConsolePanel
              logs={systemLogs}
              onClear={clearSystemLogs}
              isConnected={isConnected}
            />
          </div>
        )}
      </div>

      <AgentLibrary isOpen={agentLibraryOpen} onClose={() => setAgentLibraryOpen(false)} />
      <PersonalMemoryDrawer
        open={memoryDrawerOpen}
        onClose={() => setMemoryDrawerOpen(false)}
        onCountChange={setMemoryCount}
      />
    </div>
  );
};
