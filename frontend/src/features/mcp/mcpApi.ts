/**
 * Native Tauri IPC client for the JARVIS OS Model Context Protocol (MCP) Hub.
 * Mirrors `src-tauri/src/commands/mcp.rs` strictly without exposing auth secrets.
 */

import { isTauriRuntime } from '../../transport/JarvisTransport.ts';

export type McpTransportKind = 'stdio' | 'http';

export interface McpCatalogPreset {
  id: string;
  name: string;
  category: string;
  tagline: string;
  description: string;
  transport: McpTransportKind;
  default_url: string | null;
  default_command: string | null;
  default_args: string[];
  auth_header_name: string | null;
  auth_hint: string;
  docs_url: string;
  example_prompts: string[];
  supports_generative_cards: boolean;
}

export interface McpDiscoveredTool {
  name: string;
  description: string;
  input_schema: Record<string, unknown>;
  risk_level: string;
  read_only: boolean;
}

export interface McpDiscoveredResource {
  uri: string;
  name: string;
  description: string | null;
  mime_type: string | null;
}

export interface McpConnectorSummary {
  id: string;
  preset_id: string | null;
  name: string;
  category: string;
  description: string;
  transport: McpTransportKind;
  enabled: boolean;
  url: string | null;
  allow_local_loopback: boolean;
  auth_header_name: string | null;
  has_auth_token: boolean;
  command: string | null;
  args: string[];
  env_keys: string[];
  status: 'configured' | 'connected' | 'error' | string;
  last_error: string | null;
  last_connected_at: string | null;
  server_name: string | null;
  server_version: string | null;
  tools_count: number;
  resources_count: number;
  tools: McpDiscoveredTool[];
  resources: McpDiscoveredResource[];
}

export interface McpUnifiedToolItem {
  connector_id: string;
  connector_name: string;
  category: string;
  transport: McpTransportKind;
  tool: McpDiscoveredTool;
}

export interface McpConnectorUpsertInput {
  id: string;
  presetId?: string | null;
  name: string;
  category?: string | null;
  description?: string | null;
  transport: McpTransportKind;
  enabled?: boolean;
  url?: string | null;
  allowLocalLoopback?: boolean;
  authHeaderName?: string | null;
  authToken?: string | null;
  clearAuthToken?: boolean;
  command?: string | null;
  args?: string[];
  envVars?: Record<string, string>;
}

export interface McpToolExecutionResponse {
  connector_id: string;
  tool_name: string;
  risk_level: string;
  read_only: boolean;
  awaiting_approval: boolean;
  permission_request_id: string | null;
  result: {
    ok: boolean;
    is_error: boolean;
    content: unknown[];
    structured_content: unknown;
    latency_ms: number;
  } | null;
  message: string | null;
}

export function buildSampleArgsFromSchema(
  schema?: Record<string, unknown> | null
): Record<string, unknown> {
  const props =
    schema && typeof schema.properties === 'object' && schema.properties !== null
      ? (schema.properties as Record<string, Record<string, unknown>>)
      : {};
  const out: Record<string, unknown> = {};
  for (const [key, def] of Object.entries(props)) {
    const t = String(def?.type || 'string');
    if (t === 'number' || t === 'integer') out[key] = 0;
    else if (t === 'boolean') out[key] = false;
    else if (t === 'array') out[key] = [];
    else if (t === 'object') out[key] = {};
    else out[key] = '';
  }
  return out;
}

async function tauriInvoke<T>(
  command: string,
  args?: Record<string, unknown>
): Promise<T> {
  const { invoke } = await import('@tauri-apps/api/core');
  return invoke<T>(command, args);
}

function extractError(err: unknown): string {
  if (typeof err === 'object' && err !== null && 'message' in err) {
    return String((err as { message?: unknown }).message);
  }
  return String(err);
}

export async function invokeMcpListCatalog(): Promise<{
  ok: boolean;
  catalog: McpCatalogPreset[];
  error?: string;
}> {
  if (!isTauriRuntime()) {
    return {
      ok: false,
      catalog: [],
      error: 'Hub MCP nativo indisponível fora do runtime desktop Tauri.',
    };
  }
  try {
    const catalog = await tauriInvoke<McpCatalogPreset[]>('mcp_list_catalog');
    return { ok: true, catalog: Array.isArray(catalog) ? catalog : [] };
  } catch (err) {
    return { ok: false, catalog: [], error: extractError(err) };
  }
}

export async function invokeMcpListConnectors(): Promise<{
  ok: boolean;
  connectors: McpConnectorSummary[];
  error?: string;
}> {
  if (!isTauriRuntime()) {
    return { ok: false, connectors: [], error: 'Runtime Tauri indisponível.' };
  }
  try {
    const connectors = await tauriInvoke<McpConnectorSummary[]>('mcp_list_connectors');
    return { ok: true, connectors: Array.isArray(connectors) ? connectors : [] };
  } catch (err) {
    return { ok: false, connectors: [], error: extractError(err) };
  }
}

export async function invokeMcpUpsertConnector(
  payload: McpConnectorUpsertInput
): Promise<{ ok: boolean; connector?: McpConnectorSummary; error?: string }> {
  if (!isTauriRuntime()) {
    return { ok: false, error: 'Runtime Tauri indisponível.' };
  }
  try {
    const connector = await tauriInvoke<McpConnectorSummary>('mcp_upsert_connector', {
      payload,
    });
    return { ok: true, connector };
  } catch (err) {
    return { ok: false, error: extractError(err) };
  }
}

export async function invokeMcpRemoveConnector(
  connectorId: string
): Promise<{ ok: boolean; error?: string }> {
  if (!isTauriRuntime()) {
    return { ok: false, error: 'Runtime Tauri indisponível.' };
  }
  try {
    await tauriInvoke('mcp_remove_connector', { connectorId });
    return { ok: true };
  } catch (err) {
    return { ok: false, error: extractError(err) };
  }
}

export async function invokeMcpToggleConnector(
  connectorId: string,
  enabled: boolean
): Promise<{ ok: boolean; connector?: McpConnectorSummary; error?: string }> {
  if (!isTauriRuntime()) {
    return { ok: false, error: 'Runtime Tauri indisponível.' };
  }
  try {
    const connector = await tauriInvoke<McpConnectorSummary>('mcp_toggle_connector', {
      connectorId,
      enabled,
    });
    return { ok: true, connector };
  } catch (err) {
    return { ok: false, error: extractError(err) };
  }
}

export async function invokeMcpTestAndDiscover(connectorId: string): Promise<{
  ok: boolean;
  connector?: McpConnectorSummary;
  latencyMs?: number;
  error?: string;
}> {
  if (!isTauriRuntime()) {
    return { ok: false, error: 'Runtime Tauri indisponível.' };
  }
  try {
    const res = await tauriInvoke<{
      connector: McpConnectorSummary;
      discovery: { latency_ms: number };
    }>('mcp_test_and_discover', { connectorId });
    return {
      ok: true,
      connector: res.connector,
      latencyMs: res.discovery?.latency_ms ?? 0,
    };
  } catch (err) {
    return { ok: false, error: extractError(err) };
  }
}

export async function invokeMcpCallTool(params: {
  connectorId: string;
  toolName: string;
  arguments: Record<string, unknown>;
  permissionRequestId?: string | null;
}): Promise<{ ok: boolean; response?: McpToolExecutionResponse; error?: string }> {
  if (!isTauriRuntime()) {
    return { ok: false, error: 'Runtime Tauri indisponível.' };
  }
  try {
    const response = await tauriInvoke<McpToolExecutionResponse>('mcp_call_tool', {
      connectorId: params.connectorId,
      toolName: params.toolName,
      arguments: params.arguments,
      permissionRequestId: params.permissionRequestId ?? null,
    });
    return { ok: true, response };
  } catch (err) {
    return { ok: false, error: extractError(err) };
  }
}

export async function invokeMcpListAllTools(): Promise<{
  ok: boolean;
  tools: McpUnifiedToolItem[];
  error?: string;
}> {
  if (!isTauriRuntime()) {
    return { ok: false, tools: [], error: 'Runtime Tauri indisponível.' };
  }
  try {
    const tools = await tauriInvoke<McpUnifiedToolItem[]>('mcp_list_all_tools');
    return { ok: true, tools: Array.isArray(tools) ? tools : [] };
  } catch (err) {
    return { ok: false, tools: [], error: extractError(err) };
  }
}

export interface McpOAuthStartResponse {
  status: 'ready' | 'needs_client_id';
  connector_id: string;
  provider_name: string;
  redirect_uri: string;
  auth_url?: string;
  authorization_endpoint?: string;
  token_endpoint?: string;
  scopes?: string;
  message?: string;
}

export interface McpOAuthCompletedEvent {
  connector_id: string;
  ok: boolean;
  message: string;
  tools_count: number;
}

export async function invokeMcpOAuthRedirectUri(): Promise<{
  ok: boolean;
  redirectUri?: string;
  error?: string;
}> {
  if (!isTauriRuntime()) {
    return { ok: false, error: 'Runtime Tauri indisponível.' };
  }
  try {
    const redirectUri = await tauriInvoke<string>('mcp_oauth_redirect_uri');
    return { ok: true, redirectUri };
  } catch (err) {
    return { ok: false, error: extractError(err) };
  }
}

export async function invokeMcpOAuthStart(params: {
  connectorId: string;
  clientId?: string | null;
  clientSecret?: string | null;
  scopes?: string | null;
  openBrowser?: boolean;
}): Promise<{ ok: boolean; response?: McpOAuthStartResponse; error?: string }> {
  if (!isTauriRuntime()) {
    return { ok: false, error: 'Runtime Tauri indisponível.' };
  }
  try {
    const response = await tauriInvoke<McpOAuthStartResponse>('mcp_oauth_start', {
      connectorId: params.connectorId,
      clientId: params.clientId ?? null,
      clientSecret: params.clientSecret ?? null,
      scopes: params.scopes ?? null,
      openBrowser: params.openBrowser ?? true,
    });
    return { ok: true, response };
  } catch (err) {
    return { ok: false, error: extractError(err) };
  }
}
