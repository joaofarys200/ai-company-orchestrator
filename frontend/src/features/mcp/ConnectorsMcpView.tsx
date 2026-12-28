import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Copy,
  ExternalLink,
  Globe,
  KeyRound,
  Loader2,
  Palette,
  PanelRightClose,
  PanelRightOpen,
  Play,
  Plug,
  Plus,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Terminal,
  Trash2,
  Wrench,
  X,
} from 'lucide-react';
import { useAppSession } from '../../context/AppSessionContext';
import { useTransportSystem } from '../../transport';
import {
  GenerativeWidgetRenderer,
} from '../genui/GenerativeWidgetRenderer';
import {
  deriveWidgetsFromMcpResult,
  type GenerativeWidgetSpec,
} from '../genui/widgetSchema';
import {
  buildSampleArgsFromSchema,
  invokeMcpCallTool,
  invokeMcpListCatalog,
  invokeMcpListConnectors,
  invokeMcpOAuthStart,
  invokeMcpRemoveConnector,
  invokeMcpTestAndDiscover,
  invokeMcpToggleConnector,
  invokeMcpUpsertConnector,
  type McpCatalogPreset,
  type McpConnectorSummary,
  type McpDiscoveredTool,
  type McpOAuthCompletedEvent,
  type McpToolExecutionResponse,
  type McpTransportKind,
} from './mcpApi';
import { isTauriRuntime } from '../../transport/JarvisTransport';

type McpSectionTab = 'connectors' | 'playground' | 'genui';

const GENUI_SHOWCASE_WIDGETS: GenerativeWidgetSpec[] = [
  {
    type: 'design_preview',
    title: 'Apresentação — Arquitetura JARVIS OS',
    subtitle: 'Canva MCP · Pré-visualização interativa de design',
    provider: 'Canva',
    url: 'https://www.canva.com/',
    format: 'Apresentação 16:9',
    dimensions: '1920 × 1080 px',
    palette: ['#090a0d', '#e2a878', '#30d158', '#38bdf8', '#f5f5f7'],
    tags: ['canva', 'deck', 'estudo'],
  },
  {
    type: 'chart',
    title: 'Velocidade de Execução por Onda',
    subtitle: 'Comparação interativa (Barras / Linha)',
    kind: 'bar',
    unit: 's',
    points: [
      { label: 'Pesquisa', value: 10.2 },
      { label: 'Código', value: 8.1, highlight: true },
      { label: 'QA', value: 14.5 },
      { label: 'Síntese', value: 11.4 },
    ],
  },
  {
    type: 'checklist',
    title: 'Checklist Interativa na Conversa',
    subtitle: 'Progresso editável diretamente dentro da mensagem do Assistente',
    items: [
      {
        id: 'g1',
        label: 'Associar conector Canva ou GitHub via MCP',
        detail: 'Descoberta automática de ferramentas via JSON-RPC 2.0',
        checked: true,
        priority: 'alta',
      },
      {
        id: 'g2',
        label: 'Validar fronteiras de segurança PermissionGateway (HITL)',
        detail: 'Qualquer ferramenta mutável pede confirmação explícita',
        checked: true,
        priority: 'alta',
      },
      {
        id: 'g3',
        label: 'Pedir ao Assistente um gráfico ou tabela filtrável',
        detail: 'Renderizado nativamente sem HTML inseguro',
        checked: false,
        priority: 'media',
      },
    ],
  },
  {
    type: 'data_table',
    title: 'Tabela Filtrável & Exportável (CSV)',
    subtitle: 'Pesquisa instantânea e ordenação por coluna',
    columns: [
      { key: 'connector', label: 'Conector' },
      { key: 'transport', label: 'Transporte' },
      { key: 'security', label: 'Política' },
    ],
    rows: [
      { connector: 'Canva', transport: 'Streamable HTTP', security: 'HTTPS + SSRF + HITL' },
      { connector: 'GitHub', transport: 'Streamable HTTP', security: 'HTTPS + SSRF + HITL' },
      { connector: 'Notion', transport: 'Streamable HTTP', security: 'HTTPS + SSRF + HITL' },
      { connector: 'Google Workspace', transport: 'Stdio Local', security: 'Allowlist + HITL' },
    ],
  },
];

export const ConnectorsMcpView: React.FC = () => {
  const { chatPanelOpen, setChatPanelOpen, sendDirective } = useAppSession();
  const transportSystem = useTransportSystem();
  const [section, setSection] = useState<McpSectionTab>('connectors');
  const [catalog, setCatalog] = useState<McpCatalogPreset[]>([]);
  const [connectors, setConnectors] = useState<McpConnectorSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [discoveringId, setDiscoveringId] = useState<string | null>(null);
  const [banner, setBanner] = useState<{ tone: 'info' | 'warning' | 'error'; text: string } | null>(
    null
  );

  // Add / Edit Modal State
  const [modalOpen, setModalOpen] = useState(false);
  const [formId, setFormId] = useState('');
  const [formPresetId, setFormPresetId] = useState<string | null>(null);
  const [formName, setFormName] = useState('');
  const [formCategory, setFormCategory] = useState('Personalizado');
  const [formDescription, setFormDescription] = useState('');
  const [formTransport, setFormTransport] = useState<McpTransportKind>('http');
  const [formUrl, setFormUrl] = useState('');
  const [formLoopback, setFormLoopback] = useState(false);
  const [formAuthHeader, setFormAuthHeader] = useState('Authorization');
  const [formAuthToken, setFormAuthToken] = useState('');
  const [formCommand, setFormCommand] = useState('npx');
  const [formArgsText, setFormArgsText] = useState('');
  const [savingForm, setSavingForm] = useState(false);

  // Playground State
  const [toolSearch, setToolSearch] = useState('');
  const [selectedToolRef, setSelectedToolRef] = useState<{
    connectorId: string;
    connectorName: string;
    tool: McpDiscoveredTool;
  } | null>(null);
  const [argsJsonText, setArgsJsonText] = useState('{}');
  const [runningTool, setRunningTool] = useState(false);
  const [lastExecution, setLastExecution] = useState<McpToolExecutionResponse | null>(null);

  // 1-Click OAuth 2.0 PKCE State
  const [oauthBusyId, setOauthBusyId] = useState<string | null>(null);
  const [oauthPrompt, setOauthPrompt] = useState<{
    connectorId: string;
    providerName: string;
    redirectUri: string;
    scopes: string;
    message: string;
  } | null>(null);
  const [oauthClientId, setOauthClientId] = useState('');
  const [oauthClientSecret, setOauthClientSecret] = useState('');
  const [copiedRedirect, setCopiedRedirect] = useState(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
    const [catRes, connRes] = await Promise.all([
      invokeMcpListCatalog(),
      invokeMcpListConnectors(),
    ]);
    if (catRes.ok) {
      setCatalog(catRes.catalog);
    } else if (catRes.error) {
      setBanner({ tone: 'warning', text: catRes.error });
    }
    if (connRes.ok) {
      setConnectors(connRes.connectors);
    }
    setLoading(false);
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  useEffect(() => {
    if (!isTauriRuntime()) return;
    let active = true;
    let unlisten: (() => void) | null = null;
    void import('@tauri-apps/api/event').then(async ({ listen }) => {
      if (!active) return;
      unlisten = await listen<McpOAuthCompletedEvent>('jarvis:mcp_oauth_completed', (ev) => {
        if (!active || !ev.payload) return;
        setOauthBusyId(null);
        setOauthPrompt(null);
        setBanner({
          tone: ev.payload.ok ? 'info' : 'error',
          text: ev.payload.message,
        });
        void loadAll();
      });
    });
    return () => {
      active = false;
      if (unlisten) unlisten();
    };
  }, [loadAll]);

  const handleStartOAuth = async (
    connectorId: string,
    opts?: { clientId?: string; clientSecret?: string; scopes?: string }
  ) => {
    setOauthBusyId(connectorId);
    setBanner(null);
    const res = await invokeMcpOAuthStart({
      connectorId,
      clientId: opts?.clientId?.trim() || null,
      clientSecret: opts?.clientSecret?.trim() || null,
      scopes: opts?.scopes?.trim() || null,
      openBrowser: true,
    });
    setOauthBusyId(null);
    if (!res.ok || !res.response) {
      setBanner({ tone: 'error', text: res.error || 'Falha ao iniciar autenticação OAuth.' });
      return;
    }
    if (res.response.status === 'needs_client_id') {
      setOauthClientId(opts?.clientId || '');
      setOauthClientSecret(opts?.clientSecret || '');
      setOauthPrompt({
        connectorId: res.response.connector_id,
        providerName: res.response.provider_name,
        redirectUri: res.response.redirect_uri,
        scopes: res.response.scopes || '',
        message:
          res.response.message ||
          'Indica o Client ID da tua aplicação OAuth com este Redirect URI local.',
      });
      return;
    }
    setOauthPrompt(null);
    setBanner({
      tone: 'info',
      text:
        res.response.message ||
        'Browser aberto para OAuth 2.0 PKCE. Conclui o login no browser para ligar automaticamente.',
    });
  };

  const allDiscoveredTools = useMemo(() => {
    const q = toolSearch.trim().toLowerCase();
    const list: Array<{
      connectorId: string;
      connectorName: string;
      tool: McpDiscoveredTool;
    }> = [];
    for (const conn of connectors) {
      if (!conn.enabled) continue;
      for (const tool of conn.tools) {
        if (
          !q ||
          tool.name.toLowerCase().includes(q) ||
          tool.description.toLowerCase().includes(q) ||
          conn.name.toLowerCase().includes(q)
        ) {
          list.push({ connectorId: conn.id, connectorName: conn.name, tool });
        }
      }
    }
    return list;
  }, [connectors, toolSearch]);

  const connectedCount = useMemo(
    () => connectors.filter((c) => c.status === 'connected' && c.enabled).length,
    [connectors]
  );
  const totalToolsCount = useMemo(
    () => connectors.reduce((acc, c) => acc + c.tools_count, 0),
    [connectors]
  );

  const openNewFromPreset = (preset: McpCatalogPreset) => {
    const existing = connectors.find((c) => c.id === preset.id || c.preset_id === preset.id);
    setFormId(existing?.id || preset.id);
    setFormPresetId(preset.id);
    setFormName(existing?.name || preset.name);
    setFormCategory(existing?.category || preset.category);
    setFormDescription(existing?.description || preset.description);
    setFormTransport(existing?.transport || preset.transport);
    setFormUrl(existing?.url || preset.default_url || '');
    setFormLoopback(existing?.allow_local_loopback || false);
    setFormAuthHeader(existing?.auth_header_name || preset.auth_header_name || 'Authorization');
    setFormAuthToken('');
    setFormCommand(existing?.command || preset.default_command || 'npx');
    setFormArgsText((existing?.args ?? preset.default_args).join(' '));
    setModalOpen(true);
  };

  const openCustomModal = () => {
    setFormId('');
    setFormPresetId(null);
    setFormName('');
    setFormCategory('Personalizado');
    setFormDescription('');
    setFormTransport('http');
    setFormUrl('https://');
    setFormLoopback(false);
    setFormAuthHeader('Authorization');
    setFormAuthToken('');
    setFormCommand('npx');
    setFormArgsText('-y @modelcontextprotocol/server-filesystem workspace');
    setModalOpen(true);
  };

  const handleSaveConnector = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingForm(true);
    setBanner(null);
    try {
      const cleanId =
        formId.trim() ||
        formName
          .trim()
          .toLowerCase()
          .replace(/[^a-z0-9_-]+/g, '-');
      const argsList = formArgsText
        .trim()
        .split(/\s+/)
        .filter(Boolean);
      const res = await invokeMcpUpsertConnector({
        id: cleanId,
        presetId: formPresetId,
        name: formName.trim(),
        category: formCategory.trim() || 'Personalizado',
        description: formDescription.trim(),
        transport: formTransport,
        enabled: true,
        url: formTransport === 'http' ? formUrl.trim() : null,
        allowLocalLoopback: formTransport === 'http' ? formLoopback : false,
        authHeaderName: formTransport === 'http' ? formAuthHeader.trim() : null,
        authToken: formTransport === 'http' && formAuthToken.trim() ? formAuthToken.trim() : null,
        command: formTransport === 'stdio' ? formCommand.trim() : null,
        args: formTransport === 'stdio' ? argsList : [],
      });
      if (!res.ok) {
        setBanner({ tone: 'error', text: res.error || 'Falha ao guardar conector MCP.' });
        return;
      }
      setModalOpen(false);
      setBanner({
        tone: 'info',
        text: `Conector "${res.connector?.name}" guardado. Clica em "Testar & Descobrir" para listar as ferramentas reais.`,
      });
      await loadAll();
    } finally {
      setSavingForm(false);
    }
  };

  const handleDiscover = async (connectorId: string) => {
    setDiscoveringId(connectorId);
    setBanner(null);
    try {
      const res = await invokeMcpTestAndDiscover(connectorId);
      if (!res.ok) {
        setBanner({
          tone: 'error',
          text: res.error || 'Falha no handshake MCP.',
        });
      } else {
        setBanner({
          tone: 'info',
          text: `Handshake MCP concluído (${res.latencyMs ?? 0} ms) — ${res.connector?.tools_count ?? 0} ferramentas descobertas.`,
        });
      }
      await loadAll();
    } finally {
      setDiscoveringId(null);
    }
  };

  const handleToggle = async (conn: McpConnectorSummary) => {
    const res = await invokeMcpToggleConnector(conn.id, !conn.enabled);
    if (!res.ok) {
      setBanner({ tone: 'error', text: res.error || 'Falha ao alternar conector.' });
    } else {
      await loadAll();
    }
  };

  const handleRemove = async (conn: McpConnectorSummary) => {
    const res = await invokeMcpRemoveConnector(conn.id);
    if (!res.ok) {
      setBanner({ tone: 'error', text: res.error || 'Falha ao remover conector.' });
    } else {
      setBanner({ tone: 'info', text: `Conector "${conn.name}" removido.` });
      await loadAll();
    }
  };

  const handleSelectTool = (ref: {
    connectorId: string;
    connectorName: string;
    tool: McpDiscoveredTool;
  }) => {
    setSelectedToolRef(ref);
    setArgsJsonText(JSON.stringify(buildSampleArgsFromSchema(ref.tool.input_schema), null, 2));
    setLastExecution(null);
  };

  const handleExecuteTool = async (approvedRequestId?: string | null) => {
    if (!selectedToolRef) return;
    let parsedArgs: Record<string, unknown> = {};
    try {
      const parsed = JSON.parse(argsJsonText || '{}');
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        parsedArgs = parsed as Record<string, unknown>;
      } else {
        setBanner({ tone: 'error', text: 'Os argumentos têm de ser um objeto JSON válido.' });
        return;
      }
    } catch {
      setBanner({ tone: 'error', text: 'JSON de argumentos inválido.' });
      return;
    }

    setRunningTool(true);
    setBanner(null);
    try {
      const res = await invokeMcpCallTool({
        connectorId: selectedToolRef.connectorId,
        toolName: selectedToolRef.tool.name,
        arguments: parsedArgs,
        permissionRequestId: approvedRequestId ?? null,
      });
      if (!res.ok || !res.response) {
        setBanner({ tone: 'error', text: res.error || 'Erro ao executar ferramenta MCP.' });
        return;
      }
      setLastExecution(res.response);
      if (res.response.awaiting_approval) {
        setBanner({
          tone: 'warning',
          text:
            res.response.message ||
            'Aprovação Human-in-the-Loop pendente no PermissionGateway. Aprova no modal e clica em "Re-executar após Aprovação".',
        });
      }
    } finally {
      setRunningTool(false);
    }
  };

  const derivedWidgets = useMemo(() => {
    if (!lastExecution?.result || !selectedToolRef) return [];
    return deriveWidgetsFromMcpResult(
      selectedToolRef.connectorName,
      selectedToolRef.tool.name,
      lastExecution.result.content,
      lastExecution.result.structured_content
    );
  }, [lastExecution, selectedToolRef]);

  const openSafeExternal = transportSystem.isNativeDesktop()
    ? (url: string) => {
        void transportSystem.openPath(url);
      }
    : undefined;

  return (
    <div
      data-testid="connectors-mcp-view"
      className="flex h-full w-full flex-col overflow-hidden bg-[#090a0d] text-[#f5f5f7]"
    >
      {/* Dedicated 52px Apple Glass Header */}
      <header className="h-[52px] shrink-0 glass-bar border-b hairline px-5 flex items-center justify-between gap-4">
        <div className="flex items-center gap-2.5 min-w-0">
          <div className="flex h-7 w-7 items-center justify-center rounded-lg border border-[#e2a878]/35 bg-[#e2a878]/14 text-[#e2a878] shrink-0">
            <Plug className="h-4 w-4" />
          </div>
          <h1 className="text-[13.5px] font-semibold text-[#f5f5f7] truncate">
            Conectores & MCP
          </h1>
          <span className="hidden md:inline-flex items-center gap-1.5 rounded-full border border-white/[0.08] bg-white/[0.04] px-2.5 py-0.5 text-[11px] text-[#aeaeb2]">
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                connectedCount > 0 ? 'bg-[#30d158]' : 'bg-[#8e8e93]'
              }`}
            />
            <span>
              {connectedCount} ligados · {totalToolsCount} ferramentas
            </span>
          </span>
        </div>

        {/* Center Segmented Control */}
        <nav className="segmented" aria-label="Secções de Conectores MCP">
          {(
            [
              { id: 'connectors', label: 'Catálogo & Ligados' },
              { id: 'playground', label: `Ferramentas (${totalToolsCount})` },
              { id: 'genui', label: 'UI Generativa' },
            ] as const
          ).map((tab) => (
            <button
              key={tab.id}
              type="button"
              data-testid={`mcp-tab-${tab.id}`}
              onClick={() => setSection(tab.id)}
              className={`seg-item ${section === tab.id ? 'active' : ''}`}
            >
              {tab.label}
            </button>
          ))}
        </nav>

        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            data-testid="mcp-add-custom-btn"
            onClick={openCustomModal}
            className="inline-flex h-8 items-center gap-1 rounded-lg bg-[#e2a878] hover:bg-[#ebb78d] px-3 text-[11.5px] font-semibold text-[#0c0d10] transition cursor-pointer"
          >
            <Plus className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">MCP Personalizado</span>
          </button>

          <button
            type="button"
            onClick={() => void loadAll()}
            disabled={loading}
            className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-white/[0.08] bg-white/[0.04] text-[#d1d1d6] hover:bg-white/[0.08] cursor-pointer disabled:opacity-45"
            title="Atualizar conectores"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
          </button>

          <button
            type="button"
            data-testid="toggle-context-assistant"
            onClick={() => setChatPanelOpen(!chatPanelOpen)}
            className={`inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-[11.5px] font-medium transition cursor-pointer ${
              chatPanelOpen
                ? 'border-[#e2a878]/40 bg-[#e2a878]/15 text-[#fae1ca]'
                : 'border-white/[0.08] bg-white/[0.04] text-[#d1d1d6] hover:bg-white/[0.08]'
            }`}
          >
            {chatPanelOpen ? (
              <PanelRightClose className="h-3.5 w-3.5 text-[#e2a878]" />
            ) : (
              <PanelRightOpen className="h-3.5 w-3.5 text-[#e2a878]" />
            )}
            <span className="hidden lg:inline">Assistente</span>
          </button>
        </div>
      </header>

      {/* Scrollable Body */}
      <div className="flex-1 min-h-0 overflow-y-auto px-5 py-5 space-y-5">
        {banner && (
          <div
            className={`rounded-xl border px-4 py-2.5 text-[12px] flex items-center gap-2 ${
              banner.tone === 'error'
                ? 'border-[#ff453a]/35 bg-[#ff453a]/12 text-[#ffb3ae]'
                : banner.tone === 'warning'
                  ? 'border-[#ff9f0a]/35 bg-[#ff9f0a]/12 text-[#ffd599]'
                  : 'border-[#30d158]/30 bg-[#30d158]/10 text-[#6ee7b7]'
            }`}
          >
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>{banner.text}</span>
          </div>
        )}

        {/* TAB 1: CONNECTORS & CURATED CATALOG */}
        {section === 'connectors' && (
          <div className="space-y-6">
            {/* Installed / Configured Servers */}
            {connectors.length > 0 && (
              <section className="space-y-3">
                <h2 className="text-[11.5px] font-semibold uppercase tracking-wider text-[#8e8e93]">
                  Servidores MCP Configurados ({connectors.length})
                </h2>
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-3.5">
                  {connectors.map((conn) => {
                    const isBusy = discoveringId === conn.id;
                    return (
                      <div
                        key={conn.id}
                        data-testid={`mcp-connector-${conn.id}`}
                        className="rounded-2xl border border-white/[0.09] bg-[#0f1117]/95 p-4 space-y-3"
                      >
                        <div className="flex items-start justify-between gap-3">
                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="text-[13.5px] font-semibold text-[#f5f5f7]">
                                {conn.name}
                              </span>
                              <span
                                className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                                  conn.status === 'connected'
                                    ? 'border-[#30d158]/35 bg-[#30d158]/14 text-[#6ee7b7]'
                                    : conn.status === 'error'
                                      ? 'border-[#ff453a]/35 bg-[#ff453a]/14 text-[#ffb3ae]'
                                      : 'border-white/10 bg-white/[0.05] text-[#aeaeb2]'
                                }`}
                              >
                                {conn.status === 'connected'
                                  ? `Ligado · ${conn.tools_count} ferramentas`
                                  : conn.status === 'error'
                                    ? 'Erro'
                                    : 'Configurado'}
                              </span>
                            </div>
                            <p className="mt-1 text-[11.5px] text-[#8e8e93] line-clamp-2">
                              {conn.description || conn.category}
                            </p>
                          </div>

                          <button
                            type="button"
                            role="switch"
                            aria-checked={conn.enabled}
                            onClick={() => void handleToggle(conn)}
                            className={`shrink-0 rounded-full border px-2.5 py-1 text-[10.5px] font-semibold cursor-pointer ${
                              conn.enabled
                                ? 'border-[#30d158]/40 bg-[#30d158]/14 text-[#6ee7b7]'
                                : 'border-white/10 bg-white/[0.04] text-[#8e8e93]'
                            }`}
                          >
                            {conn.enabled ? 'Ativo' : 'Desligado'}
                          </button>
                        </div>

                        <div className="flex flex-wrap items-center gap-2 text-[10.5px] font-mono text-[#98989f]">
                          <span className="inline-flex items-center gap-1 rounded-md border border-white/[0.08] bg-white/[0.03] px-2 py-0.5 text-[#d1d1d6]">
                            {conn.transport === 'http' ? (
                              <Globe className="h-3 w-3 text-sky-300" />
                            ) : (
                              <Terminal className="h-3 w-3 text-[#e2a878]" />
                            )}
                            {conn.transport === 'http' ? 'Streamable HTTP' : 'Stdio Local'}
                          </span>
                          <span className="truncate max-w-[260px]">
                            {conn.transport === 'http'
                              ? conn.url
                              : `${conn.command || ''} ${conn.args.join(' ')}`}
                          </span>
                          {conn.has_auth_token && (
                            <span className="inline-flex items-center gap-1 rounded-md border border-[#30d158]/25 bg-[#30d158]/10 px-1.5 py-0.5 text-[#6ee7b7]">
                              <KeyRound className="h-2.5 w-2.5" />
                              Token guardado
                            </span>
                          )}
                        </div>

                        {conn.last_error && (
                          <div className="rounded-lg border border-[#ff453a]/30 bg-[#ff453a]/10 px-2.5 py-1.5 text-[11px] text-[#ffb3ae]">
                            {conn.last_error}
                          </div>
                        )}

                        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.06] pt-2.5">
                          <div className="flex flex-wrap items-center gap-2">
                            <button
                              type="button"
                              disabled={isBusy}
                              onClick={() => void handleDiscover(conn.id)}
                              className="inline-flex items-center gap-1.5 rounded-lg border border-[#e2a878]/35 bg-[#e2a878]/14 px-3 py-1 text-[11px] font-semibold text-[#fae1ca] hover:bg-[#e2a878]/22 cursor-pointer disabled:opacity-45"
                            >
                              {isBusy ? (
                                <Loader2 className="h-3 w-3 animate-spin" />
                              ) : (
                                <RefreshCw className="h-3 w-3" />
                              )}
                              <span>Testar & Descobrir</span>
                            </button>
                            {conn.transport === 'http' && (
                              <button
                                type="button"
                                data-testid={`mcp-oauth-btn-${conn.id}`}
                                disabled={oauthBusyId === conn.id}
                                onClick={() => void handleStartOAuth(conn.id)}
                                className="inline-flex items-center gap-1.5 rounded-lg border border-[#38bdf8]/35 bg-[#38bdf8]/12 px-2.5 py-1 text-[11px] font-semibold text-[#bae6fd] hover:bg-[#38bdf8]/20 cursor-pointer disabled:opacity-45"
                                title="Autenticar no browser via OAuth 2.0 PKCE com callback local em Rust"
                              >
                                {oauthBusyId === conn.id ? (
                                  <Loader2 className="h-3 w-3 animate-spin" />
                                ) : (
                                  <ExternalLink className="h-3 w-3" />
                                )}
                                <span>Entrar (OAuth)</span>
                              </button>
                            )}
                            {conn.tools_count > 0 && (
                              <button
                                type="button"
                                onClick={() => setSection('playground')}
                                className="inline-flex items-center gap-1 rounded-lg border border-white/[0.08] bg-white/[0.04] px-2.5 py-1 text-[11px] text-[#d1d1d6] hover:bg-white/[0.08] cursor-pointer"
                              >
                                <Wrench className="h-3 w-3" />
                                <span>Usar Ferramentas</span>
                              </button>
                            )}
                          </div>

                          <button
                            type="button"
                            onClick={() => void handleRemove(conn)}
                            className="inline-flex items-center gap-1 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2 py-1 text-[11px] text-[#8e8e93] hover:border-[#ff453a]/35 hover:text-[#ffb3ae] cursor-pointer"
                          >
                            <Trash2 className="h-3 w-3" />
                            <span>Remover</span>
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </section>
            )}

            {/* Curated Ecosystem Catalog (Canva, GitHub, Notion, Figma, Google Workspace, Filesystem) */}
            <section className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="text-[11.5px] font-semibold uppercase tracking-wider text-[#8e8e93]">
                    Ecossistema Oficial MCP — Liga o JARVIS às Tuas Ferramentas
                  </h2>
                  <p className="mt-0.5 text-[12px] text-[#636366]">
                    Todos os conectores respeitam validação SSRF, allowlist de executáveis{' '}
                    <code className="rounded bg-white/[0.06] px-1 py-0.5 text-[11px] text-[#aeaeb2]">
                      stdio
                    </code>
                    , segredos isolados e aprovação HITL no PermissionGateway.
                  </p>
                </div>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3.5">
                {catalog.map((preset) => {
                  const installed = connectors.find(
                    (c) => c.id === preset.id || c.preset_id === preset.id
                  );
                  return (
                    <div
                      key={preset.id}
                      data-testid={`mcp-catalog-${preset.id}`}
                      className="flex flex-col justify-between rounded-2xl border border-white/[0.08] bg-[#0e1015]/95 p-4 space-y-3 hover:border-[#e2a878]/35 transition"
                    >
                      <div className="space-y-2">
                        <div className="flex items-start justify-between gap-2">
                          <div>
                            <div className="flex items-center gap-2">
                              <span className="text-[13.5px] font-semibold text-[#f5f5f7]">
                                {preset.name}
                              </span>
                              <span className="rounded-md border border-white/[0.08] bg-white/[0.04] px-1.5 py-0.5 text-[10px] text-[#aeaeb2]">
                                {preset.category}
                              </span>
                            </div>
                            <p className="mt-1 text-[11.5px] font-medium text-[#d1d1d6]">
                              {preset.tagline}
                            </p>
                          </div>
                          {installed && (
                            <CheckCircle2 className="h-4 w-4 text-[#30d158] shrink-0" />
                          )}
                        </div>

                        <p className="text-[11.5px] leading-relaxed text-[#8e8e93]">
                          {preset.description}
                        </p>

                        <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                          <span className="rounded-md border border-white/[0.07] bg-white/[0.03] px-1.5 py-0.5 font-mono text-[#aeaeb2]">
                            {preset.transport === 'http' ? 'Streamable HTTP' : 'Stdio MCP'}
                          </span>
                          {preset.supports_generative_cards && (
                            <span className="inline-flex items-center gap-1 rounded-md border border-[#e2a878]/30 bg-[#e2a878]/10 px-1.5 py-0.5 text-[#fae1ca]">
                              <Sparkles className="h-2.5 w-2.5" />
                              UI Generativa
                            </span>
                          )}
                        </div>
                      </div>

                      <div className="flex items-center justify-between border-t border-white/[0.06] pt-3">
                        <span className="text-[10.5px] text-[#636366] truncate max-w-[160px]">
                          {preset.default_url || preset.default_command}
                        </span>
                        <button
                          type="button"
                          onClick={() => openNewFromPreset(preset)}
                          className={`rounded-lg px-3 py-1.5 text-[11.5px] font-semibold transition cursor-pointer ${
                            installed
                              ? 'border border-white/[0.10] bg-white/[0.05] text-[#f5f5f7] hover:bg-white/[0.10]'
                              : 'bg-[#e2a878] hover:bg-[#ebb78d] text-[#0c0d10]'
                          }`}
                        >
                          {installed ? 'Configurar' : 'Conectar'}
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </section>
          </div>
        )}

        {/* TAB 2: DISCOVERED TOOLS & LIVE PLAYGROUND */}
        {section === 'playground' && (
          <div className="grid grid-cols-1 xl:grid-cols-12 gap-5">
            <aside className="xl:col-span-4 space-y-3">
              <div className="relative">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#636366]" />
                <input
                  type="text"
                  value={toolSearch}
                  onChange={(e) => setToolSearch(e.target.value)}
                  placeholder="Pesquisar ferramentas MCP…"
                  className="h-9 w-full rounded-xl border border-white/[0.08] bg-black/35 pl-9 pr-3 text-[12px] text-[#f5f5f7] outline-none focus:border-[#e2a878]/45"
                />
              </div>

              {allDiscoveredTools.length === 0 ? (
                <div className="rounded-xl border border-white/[0.07] bg-[#0e1015]/80 p-5 text-[12px] text-[#8e8e93]">
                  Nenhuma ferramenta MCP descoberta ainda. Configura um conector (ex.: Canva, GitHub ou MCP Filesystem Local) e clica em &ldquo;Testar & Descobrir&rdquo;.
                </div>
              ) : (
                <div className="space-y-2 max-h-[65vh] overflow-y-auto pr-1">
                  {allDiscoveredTools.map((item) => {
                    const selected =
                      selectedToolRef?.connectorId === item.connectorId &&
                      selectedToolRef?.tool.name === item.tool.name;
                    return (
                      <button
                        key={`${item.connectorId}:${item.tool.name}`}
                        type="button"
                        onClick={() => handleSelectTool(item)}
                        className={`w-full rounded-xl border p-3 text-left transition cursor-pointer ${
                          selected
                            ? 'border-[#e2a878]/45 bg-[#e2a878]/10'
                            : 'border-white/[0.07] bg-[#0e1015]/90 hover:bg-white/[0.04]'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-mono text-[11.5px] font-semibold text-[#f5f5f7] truncate">
                            {item.tool.name}
                          </span>
                          <span
                            className={`shrink-0 rounded-full border px-1.5 py-0.5 text-[9.5px] font-semibold ${
                              item.tool.read_only
                                ? 'border-[#30d158]/30 bg-[#30d158]/10 text-[#6ee7b7]'
                                : 'border-[#ff9f0a]/35 bg-[#ff9f0a]/12 text-[#ffd599]'
                            }`}
                          >
                            {item.tool.read_only ? 'Read-Only' : 'HITL'}
                          </span>
                        </div>
                        <div className="mt-1 text-[10.5px] text-[#8e8e93] line-clamp-2">
                          {item.tool.description || 'Ferramenta MCP descoberta.'}
                        </div>
                        <div className="mt-1.5 text-[10px] text-[#636366]">
                          {item.connectorName}
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </aside>

            <section className="xl:col-span-8 space-y-4">
              {!selectedToolRef ? (
                <div className="rounded-2xl border border-dashed border-white/[0.10] bg-[#0e1015]/60 p-10 text-center space-y-2">
                  <Wrench className="mx-auto h-7 w-7 text-[#e2a878]/55" />
                  <h3 className="text-[13.5px] font-semibold text-[#f5f5f7]">
                    Playground MCP & Pré-Visualização Interativa
                  </h3>
                  <p className="mx-auto max-w-md text-[12px] text-[#8e8e93]">
                    Seleciona uma ferramenta descoberta à esquerda para inspecionar o esquema JSON, executar sob governação do PermissionGateway e renderizar automaticamente widgets de UI Generativa.
                  </p>
                </div>
              ) : (
                <div className="rounded-2xl border border-white/[0.08] bg-[#0e1015]/95 p-5 space-y-4">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-[14px] font-semibold text-[#f5f5f7]">
                          {selectedToolRef.tool.name}
                        </span>
                        <span
                          className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                            selectedToolRef.tool.read_only
                              ? 'border-[#30d158]/30 bg-[#30d158]/10 text-[#6ee7b7]'
                              : 'border-[#ff9f0a]/35 bg-[#ff9f0a]/12 text-[#ffd599]'
                          }`}
                        >
                          {selectedToolRef.tool.read_only ? (
                            <ShieldCheck className="h-3 w-3" />
                          ) : (
                            <ShieldAlert className="h-3 w-3" />
                          )}
                          {selectedToolRef.tool.risk_level}
                        </span>
                      </div>
                      <p className="mt-1 text-[12px] text-[#8e8e93]">
                        {selectedToolRef.tool.description}
                      </p>
                    </div>

                    <div className="flex items-center gap-2">
                      {lastExecution?.awaiting_approval && lastExecution.permission_request_id && (
                        <button
                          type="button"
                          disabled={runningTool}
                          onClick={() => void handleExecuteTool(lastExecution.permission_request_id)}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-[#30d158]/40 bg-[#30d158]/15 px-3 py-1.5 text-[11.5px] font-semibold text-[#6ee7b7] hover:bg-[#30d158]/25 cursor-pointer"
                        >
                          <ShieldCheck className="h-3.5 w-3.5" />
                          <span>Re-executar após Aprovação</span>
                        </button>
                      )}
                      <button
                        type="button"
                        disabled={runningTool}
                        onClick={() => void handleExecuteTool(null)}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-[#e2a878] hover:bg-[#ebb78d] px-4 py-1.5 text-[12px] font-semibold text-[#0c0d10] cursor-pointer disabled:opacity-45"
                      >
                        {runningTool ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Play className="h-3.5 w-3.5 fill-current" />
                        )}
                        <span>Executar</span>
                      </button>
                    </div>
                  </div>

                  <div>
                    <label className="mb-1.5 block text-[11px] font-semibold uppercase tracking-wider text-[#8e8e93]">
                      Argumentos (JSON)
                    </label>
                    <textarea
                      rows={5}
                      value={argsJsonText}
                      onChange={(e) => setArgsJsonText(e.target.value)}
                      className="w-full rounded-xl border border-white/[0.09] bg-black/45 p-3 font-mono text-[11.5px] text-[#e5e5ea] outline-none focus:border-[#e2a878]/50"
                    />
                  </div>

                  {derivedWidgets.length > 0 && (
                    <div className="space-y-2">
                      <div className="text-[11px] font-semibold uppercase tracking-wider text-[#e2a878]">
                        UI Generativa Auto-Renderizada
                      </div>
                      <GenerativeWidgetRenderer
                        widgets={derivedWidgets}
                        onOpenUrl={openSafeExternal}
                      />
                    </div>
                  )}

                  {lastExecution && (
                    <div className="space-y-1.5">
                      <div className="text-[11px] font-semibold uppercase tracking-wider text-[#8e8e93]">
                        Resposta Bruta MCP
                      </div>
                      <pre className="max-h-64 overflow-auto rounded-xl border border-white/[0.07] bg-black/50 p-3 font-mono text-[10.5px] text-[#aeaeb2]">
                        {JSON.stringify(lastExecution, null, 2)}
                      </pre>
                    </div>
                  )}
                </div>
              )}
            </section>
          </div>
        )}

        {/* TAB 3: GENERATIVE UI IN-CHAT WIDGETS */}
        {section === 'genui' && (
          <div className="space-y-5">
            <div className="rounded-2xl border border-white/[0.08] bg-[#0e1015]/95 p-5 flex flex-wrap items-center justify-between gap-4">
              <div className="space-y-1">
                <h2 className="text-[14px] font-semibold text-[#f5f5f7] flex items-center gap-2">
                  <Palette className="h-4 w-4 text-[#e2a878]" />
                  <span>UI Generativa & Mini-Apps Interativas na Conversa</span>
                </h2>
                <p className="text-[12px] text-[#8e8e93] max-w-2xl">
                  O Assistente JARVIS e as ferramentas MCP podem devolver blocos estruturados{' '}
                  <code className="rounded bg-white/[0.07] px-1.5 py-0.5 text-[#fae1ca]">
                    ```jarvis-widget
                  </code>{' '}
                  que são renderizados automaticamente em React nativo dentro da conversa (sem{' '}
                  <code className="rounded bg-white/[0.06] px-1 py-0.5 text-[11px] text-[#d1d1d6]">
                    eval
                  </code>{' '}
                  nem HTML inseguro).
                </p>
              </div>
              <button
                type="button"
                onClick={() => {
                  sendDirective(
                    'Responde com um plano de estudo semanal e inclui um bloco ```jarvis-widget do tipo checklist e outro do tipo chart para eu acompanhar o progresso interativamente.'
                  );
                  setChatPanelOpen(true);
                }}
                className="inline-flex items-center gap-1.5 rounded-xl bg-[#e2a878] hover:bg-[#ebb78d] px-4 py-2 text-[12px] font-semibold text-[#0c0d10] cursor-pointer"
              >
                <Sparkles className="h-3.5 w-3.5" />
                <span>Testar no Assistente</span>
              </button>
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              {GENUI_SHOWCASE_WIDGETS.map((w, idx) => (
                <GenerativeWidgetRenderer
                  key={idx}
                  widgets={[w]}
                  onOpenUrl={openSafeExternal}
                />
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Add / Configure MCP Connector Modal */}
      {modalOpen && (
        <div
          data-testid="mcp-config-modal"
          className="fixed inset-0 z-[70] flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
          onClick={() => setModalOpen(false)}
        >
          <form
            onSubmit={handleSaveConnector}
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-lg rounded-2xl border border-white/[0.12] bg-[#101218] p-5 shadow-2xl space-y-4"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-[14px] font-semibold text-[#f5f5f7]">
                {formPresetId ? `Configurar ${formName}` : 'Novo Servidor MCP Personalizado'}
              </h3>
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                className="rounded-lg p-1 text-[#8e8e93] hover:bg-white/[0.08] hover:text-white cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block text-[11px] font-medium text-[#aeaeb2]">
                  Nome
                </label>
                <input
                  required
                  value={formName}
                  onChange={(e) => setFormName(e.target.value)}
                  placeholder="ex: Canva"
                  className="h-9 w-full rounded-lg border border-white/[0.09] bg-black/40 px-3 text-[12px] text-[#f5f5f7] outline-none focus:border-[#e2a878]/50"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] font-medium text-[#aeaeb2]">
                  ID
                </label>
                <input
                  value={formId}
                  onChange={(e) => setFormId(e.target.value)}
                  placeholder="ex: canva"
                  className="h-9 w-full rounded-lg border border-white/[0.09] bg-black/40 px-3 font-mono text-[12px] text-[#f5f5f7] outline-none focus:border-[#e2a878]/50"
                />
              </div>
            </div>

            <div>
              <label className="mb-1 block text-[11px] font-medium text-[#aeaeb2]">
                Transporte MCP
              </label>
              <div className="grid grid-cols-2 gap-2">
                <button
                  type="button"
                  onClick={() => setFormTransport('http')}
                  className={`rounded-lg border px-3 py-2 text-[12px] font-medium cursor-pointer ${
                    formTransport === 'http'
                      ? 'border-[#e2a878]/45 bg-[#e2a878]/14 text-[#fae1ca]'
                      : 'border-white/[0.08] bg-white/[0.03] text-[#8e8e93]'
                  }`}
                >
                  Streamable HTTP (HTTPS)
                </button>
                <button
                  type="button"
                  onClick={() => setFormTransport('stdio')}
                  className={`rounded-lg border px-3 py-2 text-[12px] font-medium cursor-pointer ${
                    formTransport === 'stdio'
                      ? 'border-[#e2a878]/45 bg-[#e2a878]/14 text-[#fae1ca]'
                      : 'border-white/[0.08] bg-white/[0.03] text-[#8e8e93]'
                  }`}
                >
                  Stdio Local (npx / python)
                </button>
              </div>
            </div>

            {formTransport === 'http' ? (
              <>
                <div>
                  <label className="mb-1 block text-[11px] font-medium text-[#aeaeb2]">
                    URL do Servidor MCP
                  </label>
                  <input
                    required
                    value={formUrl}
                    onChange={(e) => setFormUrl(e.target.value)}
                    placeholder="https://mcp.canva.com/mcp"
                    className="h-9 w-full rounded-lg border border-white/[0.09] bg-black/40 px-3 font-mono text-[12px] text-[#f5f5f7] outline-none focus:border-[#e2a878]/50"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] font-medium text-[#aeaeb2]">
                    Token Bearer / API Key (guardado isoladamente em SQLite; opcional se já guardado)
                  </label>
                  <input
                    type="password"
                    value={formAuthToken}
                    onChange={(e) => setFormAuthToken(e.target.value)}
                    placeholder="Deixa vazio para manter token atual ou sem auth"
                    className="h-9 w-full rounded-lg border border-white/[0.09] bg-black/40 px-3 font-mono text-[12px] text-[#f5f5f7] outline-none focus:border-[#e2a878]/50"
                  />
                </div>
                <label className="flex items-center gap-2 text-[11.5px] text-[#aeaeb2] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={formLoopback}
                    onChange={(e) => setFormLoopback(e.target.checked)}
                  />
                  <span>Permitir servidor local em loopback (`127.0.0.1` / `localhost`)</span>
                </label>
              </>
            ) : (
              <>
                <div>
                  <label className="mb-1 block text-[11px] font-medium text-[#aeaeb2]">
                    Executável (allowlist: npx, node, python, uvx, canva, gh, docker)
                  </label>
                  <input
                    required
                    value={formCommand}
                    onChange={(e) => setFormCommand(e.target.value)}
                    placeholder="npx"
                    className="h-9 w-full rounded-lg border border-white/[0.09] bg-black/40 px-3 font-mono text-[12px] text-[#f5f5f7] outline-none focus:border-[#e2a878]/50"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] font-medium text-[#aeaeb2]">
                    Argumentos (separados por espaço)
                  </label>
                  <input
                    value={formArgsText}
                    onChange={(e) => setFormArgsText(e.target.value)}
                    placeholder="-y @modelcontextprotocol/server-filesystem workspace"
                    className="h-9 w-full rounded-lg border border-white/[0.09] bg-black/40 px-3 font-mono text-[12px] text-[#f5f5f7] outline-none focus:border-[#e2a878]/50"
                  />
                </div>
              </>
            )}

            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                className="rounded-lg border border-white/[0.08] bg-white/[0.04] px-3.5 py-1.5 text-[12px] text-[#aeaeb2] hover:bg-white/[0.08] cursor-pointer"
              >
                Cancelar
              </button>
              <button
                type="submit"
                disabled={savingForm}
                className="inline-flex items-center gap-1.5 rounded-lg bg-[#e2a878] hover:bg-[#ebb78d] px-4 py-1.5 text-[12px] font-semibold text-[#0c0d10] cursor-pointer disabled:opacity-45"
              >
                {savingForm && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                <span>Guardar Conector</span>
              </button>
            </div>
          </form>
        </div>
      )}

      {/* OAuth 2.0 PKCE Client ID Sheet (shown only when provider does not support anonymous DCR) */}
      {oauthPrompt && (
        <div
          data-testid="mcp-oauth-modal"
          className="fixed inset-0 z-[75] flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
          onClick={() => setOauthPrompt(null)}
        >
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (!oauthClientId.trim()) return;
              void handleStartOAuth(oauthPrompt.connectorId, {
                clientId: oauthClientId,
                clientSecret: oauthClientSecret,
                scopes: oauthPrompt.scopes,
              });
            }}
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-lg rounded-2xl border border-white/[0.12] bg-[#101218] p-5 shadow-2xl space-y-4"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-[14px] font-semibold text-[#f5f5f7]">
                OAuth 2.0 PKCE — {oauthPrompt.providerName}
              </h3>
              <button
                type="button"
                onClick={() => setOauthPrompt(null)}
                className="rounded-lg p-1 text-[#8e8e93] hover:bg-white/[0.08] hover:text-white cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <p className="text-[12px] text-[#aeaeb2]">{oauthPrompt.message}</p>
            <div className="space-y-1">
              <label className="block text-[11px] font-medium text-[#8e8e93]">
                Redirect URI local (regista este endereço na app OAuth)
              </label>
              <div className="flex items-center gap-2">
                <input
                  readOnly
                  value={oauthPrompt.redirectUri}
                  className="h-9 flex-1 rounded-lg border border-white/[0.09] bg-black/45 px-3 font-mono text-[11.5px] text-[#bae6fd] outline-none"
                />
                <button
                  type="button"
                  onClick={() => {
                    void navigator.clipboard?.writeText(oauthPrompt.redirectUri);
                    setCopiedRedirect(true);
                    window.setTimeout(() => setCopiedRedirect(false), 1600);
                  }}
                  className="inline-flex h-9 items-center gap-1 rounded-lg border border-white/[0.10] bg-white/[0.05] px-2.5 text-[11px] text-[#e5e5ea] hover:bg-white/[0.10] cursor-pointer"
                >
                  {copiedRedirect ? <Check className="h-3.5 w-3.5 text-[#30d158]" /> : <Copy className="h-3.5 w-3.5" />}
                  <span>{copiedRedirect ? 'Copiado' : 'Copiar'}</span>
                </button>
              </div>
            </div>
            <div>
              <label className="mb-1 block text-[11px] font-medium text-[#aeaeb2]">
                Client ID (obrigatório)
              </label>
              <input
                required
                value={oauthClientId}
                onChange={(e) => setOauthClientId(e.target.value)}
                placeholder="ex.: Ov23li... ou client_id da app"
                className="h-9 w-full rounded-lg border border-white/[0.09] bg-black/40 px-3 font-mono text-[12px] text-[#f5f5f7] outline-none focus:border-[#38bdf8]/50"
              />
            </div>
            <div>
              <label className="mb-1 block text-[11px] font-medium text-[#aeaeb2]">
                Client Secret (opcional — só se o fornecedor exigir)
              </label>
              <input
                type="password"
                value={oauthClientSecret}
                onChange={(e) => setOauthClientSecret(e.target.value)}
                placeholder="Opcional em apps PKCE públicas"
                className="h-9 w-full rounded-lg border border-white/[0.09] bg-black/40 px-3 font-mono text-[12px] text-[#f5f5f7] outline-none focus:border-[#38bdf8]/50"
              />
            </div>
            <div className="flex justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => setOauthPrompt(null)}
                className="rounded-lg border border-white/[0.08] bg-white/[0.04] px-3.5 py-1.5 text-[12px] text-[#aeaeb2] hover:bg-white/[0.08] cursor-pointer"
              >
                Cancelar
              </button>
              <button
                type="submit"
                className="inline-flex items-center gap-1.5 rounded-lg bg-[#38bdf8] hover:bg-[#7dd3fc] px-4 py-1.5 text-[12px] font-semibold text-[#06111a] cursor-pointer"
              >
                <ExternalLink className="h-3.5 w-3.5" />
                <span>Abrir Browser &amp; Autenticar</span>
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
};
