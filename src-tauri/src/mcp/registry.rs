//! Persistent SQLite-backed MCP Connector Registry & HITL Tool Execution Engine.
//!
//! Security guarantees:
//! - Connector auth tokens & env secrets are stored separately in SQLite `app_settings`
//!   (`mcp.secrets_v1`) and NEVER returned in plaintext to the frontend.
//! - `stdio` commands pass strict executable allowlisting and metacharacter blocking.
//! - Remote `http` MCP servers pass `ssrf_guard::validate_and_resolve_remote_url` + HTTPS enforcement.
//! - Every non-read-only MCP tool requires explicit Human-in-the-Loop approval in `PermissionGateway`
//!   (single-use scoped grant), failing closed before any external call executes.

use std::collections::BTreeMap;
use std::sync::Arc;

use chrono::{SecondsFormat, Utc};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tokio::sync::Mutex;

use crate::error::AppError;
use crate::mcp::stdio_client::{
    call_stdio_tool, discover_stdio_server, parse_discovered_resources, parse_discovered_tools,
};
use crate::mcp::{
    classify_mcp_tool_risk, default_connector_catalog, validate_mcp_http_url,
    validate_stdio_command, McpCatalogPreset, McpDiscoveredResource, McpDiscoveredTool,
    McpDiscoveryResult, McpToolCallResult, McpTransportKind, MCP_PROTOCOL_VERSION,
};
use crate::permissions::gateway::PermissionGateway;
use crate::permissions::policy::PermissionRiskLevel;
use crate::storage::sqlite::{read_app_setting_sync, SqliteDatabase};
use crate::workers::supervisor::{WorkerPoolRole, WorkerSupervisor};

const SETTING_MCP_CONNECTORS: &str = "mcp.connectors_v1";
const SETTING_MCP_SECRETS: &str = "mcp.secrets_v1";

fn utc_now_iso() -> String {
    Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true)
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpConnectorStored {
    pub id: String,
    pub preset_id: Option<String>,
    pub name: String,
    pub category: String,
    pub description: String,
    pub transport: McpTransportKind,
    pub enabled: bool,
    pub url: Option<String>,
    pub allow_local_loopback: bool,
    pub auth_header_name: Option<String>,
    pub command: Option<String>,
    pub args: Vec<String>,
    pub env_keys: Vec<String>,
    pub status: String, // "configured" | "connected" | "error"
    pub last_error: Option<String>,
    pub last_connected_at: Option<String>,
    pub server_name: Option<String>,
    pub server_version: Option<String>,
    pub tools: Vec<McpDiscoveredTool>,
    pub resources: Vec<McpDiscoveredResource>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
struct McpSecretEntry {
    auth_token: Option<String>,
    #[serde(default)]
    refresh_token: Option<String>,
    env_vars: BTreeMap<String, String>,
}

/// Redacted view sent safely over Tauri IPC to the frontend (never contains tokens/secrets).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpConnectorSummary {
    pub id: String,
    pub preset_id: Option<String>,
    pub name: String,
    pub category: String,
    pub description: String,
    pub transport: McpTransportKind,
    pub enabled: bool,
    pub url: Option<String>,
    pub allow_local_loopback: bool,
    pub auth_header_name: Option<String>,
    pub has_auth_token: bool,
    pub command: Option<String>,
    pub args: Vec<String>,
    pub env_keys: Vec<String>,
    pub status: String,
    pub last_error: Option<String>,
    pub last_connected_at: Option<String>,
    pub server_name: Option<String>,
    pub server_version: Option<String>,
    pub tools_count: usize,
    pub resources_count: usize,
    pub tools: Vec<McpDiscoveredTool>,
    pub resources: Vec<McpDiscoveredResource>,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct McpConnectorUpsertInput {
    pub id: String,
    #[serde(default)]
    pub preset_id: Option<String>,
    pub name: String,
    #[serde(default)]
    pub category: Option<String>,
    #[serde(default)]
    pub description: Option<String>,
    pub transport: McpTransportKind,
    #[serde(default)]
    pub enabled: Option<bool>,
    #[serde(default)]
    pub url: Option<String>,
    #[serde(default)]
    pub allow_local_loopback: Option<bool>,
    #[serde(default)]
    pub auth_header_name: Option<String>,
    #[serde(default)]
    pub auth_token: Option<String>,
    #[serde(default)]
    pub clear_auth_token: Option<bool>,
    #[serde(default)]
    pub command: Option<String>,
    #[serde(default)]
    pub args: Option<Vec<String>>,
    #[serde(default)]
    pub env_vars: Option<BTreeMap<String, String>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpUnifiedToolItem {
    pub connector_id: String,
    pub connector_name: String,
    pub category: String,
    pub transport: McpTransportKind,
    pub tool: McpDiscoveredTool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpToolExecutionResponse {
    pub connector_id: String,
    pub tool_name: String,
    pub risk_level: String,
    pub read_only: bool,
    pub awaiting_approval: bool,
    pub permission_request_id: Option<String>,
    pub result: Option<McpToolCallResult>,
    pub message: Option<String>,
}

pub struct McpHubState {
    db: Arc<SqliteDatabase>,
    permissions: Arc<PermissionGateway>,
    workers: Arc<WorkerSupervisor>,
    connectors: Mutex<BTreeMap<String, McpConnectorStored>>,
    secrets: Mutex<BTreeMap<String, McpSecretEntry>>,
}

impl McpHubState {
    pub fn open(
        db: Arc<SqliteDatabase>,
        permissions: Arc<PermissionGateway>,
        workers: Arc<WorkerSupervisor>,
    ) -> Arc<Self> {
        let db_path = db.database_path();
        let connectors: BTreeMap<String, McpConnectorStored> =
            read_app_setting_sync(db_path, SETTING_MCP_CONNECTORS)
                .ok()
                .flatten()
                .and_then(|raw| serde_json::from_str(&raw).ok())
                .unwrap_or_default();
        let secrets: BTreeMap<String, McpSecretEntry> =
            read_app_setting_sync(db_path, SETTING_MCP_SECRETS)
                .ok()
                .flatten()
                .and_then(|raw| serde_json::from_str(&raw).ok())
                .unwrap_or_default();

        Arc::new(Self {
            db,
            permissions,
            workers,
            connectors: Mutex::new(connectors),
            secrets: Mutex::new(secrets),
        })
    }

    pub fn catalog(&self) -> Vec<McpCatalogPreset> {
        default_connector_catalog()
    }

    pub fn workers(&self) -> &Arc<WorkerSupervisor> {
        &self.workers
    }

    pub async fn get_connector_for_oauth(
        &self,
        connector_id: &str,
    ) -> Result<McpConnectorStored, AppError> {
        let conns = self.connectors.lock().await;
        conns.get(connector_id).cloned().ok_or_else(|| {
            AppError::new(
                "MCP_CONNECTOR_NOT_FOUND",
                format!("Conector MCP não encontrado: {connector_id}"),
            )
        })
    }

    pub async fn set_connector_oauth_token(
        &self,
        connector_id: &str,
        access_token: &str,
        refresh_token: Option<&str>,
    ) -> Result<McpConnectorSummary, AppError> {
        let clean_token = access_token.trim();
        if clean_token.is_empty() {
            return Err(AppError::new(
                "MCP_INVALID_TOKEN",
                "Token OAuth vazio não pode ser guardado.",
            ));
        }
        let mut conns = self.connectors.lock().await;
        let mut secs = self.secrets.lock().await;
        let Some(conn) = conns.get_mut(connector_id) else {
            return Err(AppError::new(
                "MCP_CONNECTOR_NOT_FOUND",
                format!("Conector MCP não encontrado: {connector_id}"),
            ));
        };
        if conn.auth_header_name.as_deref().unwrap_or("").trim().is_empty() {
            conn.auth_header_name = Some("Authorization".to_string());
        }
        conn.enabled = true;
        let entry = secs.entry(connector_id.to_string()).or_default();
        entry.auth_token = Some(clean_token.to_string());
        if let Some(rt) = refresh_token.map(str::trim).filter(|s| !s.is_empty()) {
            entry.refresh_token = Some(rt.to_string());
        }
        self.persist_locked(&conns, &secs).await?;
        let summary = Self::to_summary(&conns[connector_id], secs.get(connector_id));
        let _ = self
            .db
            .append_event_log(
                "mcp.oauth_token_saved",
                Some(format!("connector={connector_id}")),
            )
            .await;
        Ok(summary)
    }

    fn to_summary(
        stored: &McpConnectorStored,
        secret: Option<&McpSecretEntry>,
    ) -> McpConnectorSummary {
        let has_auth_token = secret
            .and_then(|s| s.auth_token.as_deref())
            .map(|t| !t.trim().is_empty())
            .unwrap_or(false);
        McpConnectorSummary {
            id: stored.id.clone(),
            preset_id: stored.preset_id.clone(),
            name: stored.name.clone(),
            category: stored.category.clone(),
            description: stored.description.clone(),
            transport: stored.transport.clone(),
            enabled: stored.enabled,
            url: stored.url.clone(),
            allow_local_loopback: stored.allow_local_loopback,
            auth_header_name: stored.auth_header_name.clone(),
            has_auth_token,
            command: stored.command.clone(),
            args: stored.args.clone(),
            env_keys: stored.env_keys.clone(),
            status: stored.status.clone(),
            last_error: stored.last_error.clone(),
            last_connected_at: stored.last_connected_at.clone(),
            server_name: stored.server_name.clone(),
            server_version: stored.server_version.clone(),
            tools_count: stored.tools.len(),
            resources_count: stored.resources.len(),
            tools: stored.tools.clone(),
            resources: stored.resources.clone(),
        }
    }

    async fn persist_locked(
        &self,
        connectors: &BTreeMap<String, McpConnectorStored>,
        secrets: &BTreeMap<String, McpSecretEntry>,
    ) -> Result<(), AppError> {
        let c_json = serde_json::to_string(connectors)
            .map_err(|e| AppError::new("MCP_SERIALIZE_ERROR", e.to_string()))?;
        let s_json = serde_json::to_string(secrets)
            .map_err(|e| AppError::new("MCP_SERIALIZE_ERROR", e.to_string()))?;
        self.db
            .set_app_setting(SETTING_MCP_CONNECTORS, c_json)
            .await
            .map_err(|e| AppError::new("MCP_DB_ERROR", e))?;
        self.db
            .set_app_setting(SETTING_MCP_SECRETS, s_json)
            .await
            .map_err(|e| AppError::new("MCP_DB_ERROR", e))?;
        Ok(())
    }

    pub async fn list_connectors(&self) -> Vec<McpConnectorSummary> {
        let conns = self.connectors.lock().await;
        let secs = self.secrets.lock().await;
        conns
            .values()
            .map(|c| Self::to_summary(c, secs.get(&c.id)))
            .collect()
    }

    pub async fn list_all_enabled_tools(&self) -> Vec<McpUnifiedToolItem> {
        let conns = self.connectors.lock().await;
        let mut out = Vec::new();
        for c in conns.values().filter(|c| c.enabled) {
            for tool in &c.tools {
                out.push(McpUnifiedToolItem {
                    connector_id: c.id.clone(),
                    connector_name: c.name.clone(),
                    category: c.category.clone(),
                    transport: c.transport.clone(),
                    tool: tool.clone(),
                });
            }
        }
        out
    }

    pub async fn upsert_connector(
        &self,
        input: McpConnectorUpsertInput,
    ) -> Result<McpConnectorSummary, AppError> {
        let id = input
            .id
            .trim()
            .to_ascii_lowercase()
            .chars()
            .filter(|c| c.is_ascii_alphanumeric() || *c == '_' || *c == '-')
            .collect::<String>();
        if id.len() < 2 || id.len() > 64 {
            return Err(AppError::new(
                "MCP_INVALID_ID",
                "O identificador do conector MCP deve ter entre 2 e 64 caracteres alfanuméricos.",
            ));
        }
        let name = input.name.trim().to_string();
        if name.is_empty() {
            return Err(AppError::new(
                "MCP_INVALID_NAME",
                "O nome do conector MCP é obrigatório.",
            ));
        }

        let allow_loopback = input.allow_local_loopback.unwrap_or(false);
        let validated_url = match input.transport {
            McpTransportKind::Http => {
                let raw = input.url.as_deref().unwrap_or("");
                Some(validate_mcp_http_url(raw, allow_loopback).await?)
            }
            McpTransportKind::Stdio => None,
        };
        let (validated_cmd, validated_args) = match input.transport {
            McpTransportKind::Stdio => {
                let cmd = input.command.as_deref().unwrap_or("").trim().to_string();
                let args = input.args.clone().unwrap_or_default();
                validate_stdio_command(&cmd, &args)?;
                (Some(cmd), args)
            }
            McpTransportKind::Http => (None, Vec::new()),
        };

        let mut conns = self.connectors.lock().await;
        let mut secs = self.secrets.lock().await;

        let existing = conns.get(&id).cloned();
        let mut sec_entry = secs.get(&id).cloned().unwrap_or_default();
        if input.clear_auth_token.unwrap_or(false) {
            sec_entry.auth_token = None;
        } else if let Some(raw_tok) = input.auth_token {
            let trimmed = raw_tok.trim().to_string();
            if !trimmed.is_empty() {
                sec_entry.auth_token = Some(trimmed);
            }
        }
        if let Some(env_map) = input.env_vars {
            for (k, v) in env_map {
                let clean_k = k.trim().to_string();
                if clean_k.is_empty() {
                    continue;
                }
                if v.trim().is_empty() {
                    sec_entry.env_vars.remove(&clean_k);
                } else {
                    sec_entry.env_vars.insert(clean_k, v);
                }
            }
        }

        let stored = McpConnectorStored {
            id: id.clone(),
            preset_id: input
                .preset_id
                .or_else(|| existing.as_ref().and_then(|e| e.preset_id.clone())),
            name,
            category: input
                .category
                .filter(|s| !s.trim().is_empty())
                .unwrap_or_else(|| {
                    existing
                        .as_ref()
                        .map(|e| e.category.clone())
                        .unwrap_or_else(|| "Personalizado".to_string())
                }),
            description: input
                .description
                .unwrap_or_else(|| {
                    existing
                        .as_ref()
                        .map(|e| e.description.clone())
                        .unwrap_or_default()
                }),
            transport: input.transport,
            enabled: input
                .enabled
                .unwrap_or_else(|| existing.as_ref().map(|e| e.enabled).unwrap_or(true)),
            url: validated_url,
            allow_local_loopback: allow_loopback,
            auth_header_name: input
                .auth_header_name
                .filter(|s| !s.trim().is_empty())
                .or_else(|| Some("Authorization".to_string())),
            command: validated_cmd,
            args: validated_args,
            env_keys: sec_entry.env_vars.keys().cloned().collect(),
            status: existing
                .as_ref()
                .map(|e| e.status.clone())
                .unwrap_or_else(|| "configured".to_string()),
            last_error: None,
            last_connected_at: existing.as_ref().and_then(|e| e.last_connected_at.clone()),
            server_name: existing.as_ref().and_then(|e| e.server_name.clone()),
            server_version: existing.as_ref().and_then(|e| e.server_version.clone()),
            tools: existing.as_ref().map(|e| e.tools.clone()).unwrap_or_default(),
            resources: existing
                .as_ref()
                .map(|e| e.resources.clone())
                .unwrap_or_default(),
        };

        let summary = Self::to_summary(&stored, Some(&sec_entry));
        conns.insert(id.clone(), stored);
        secs.insert(id.clone(), sec_entry);
        self.persist_locked(&conns, &secs).await?;

        let _ = self
            .db
            .append_event_log("mcp.connector_saved", Some(format!("connector={id}")))
            .await;

        Ok(summary)
    }

    pub async fn remove_connector(&self, connector_id: &str) -> Result<bool, AppError> {
        let mut conns = self.connectors.lock().await;
        let mut secs = self.secrets.lock().await;
        let existed = conns.remove(connector_id).is_some();
        secs.remove(connector_id);
        if existed {
            self.persist_locked(&conns, &secs).await?;
            let _ = self
                .db
                .append_event_log("mcp.connector_removed", Some(format!("connector={connector_id}")))
                .await;
        }
        Ok(existed)
    }

    pub async fn toggle_connector(
        &self,
        connector_id: &str,
        enabled: bool,
    ) -> Result<McpConnectorSummary, AppError> {
        let mut conns = self.connectors.lock().await;
        let secs = self.secrets.lock().await;
        let Some(conn) = conns.get_mut(connector_id) else {
            return Err(AppError::new(
                "MCP_CONNECTOR_NOT_FOUND",
                format!("Conector MCP não encontrado: {connector_id}"),
            ));
        };
        conn.enabled = enabled;
        let summary = Self::to_summary(conn, secs.get(connector_id));
        self.persist_locked(&conns, &secs).await?;
        Ok(summary)
    }

    fn build_http_headers(
        conn: &McpConnectorStored,
        secret: Option<&McpSecretEntry>,
    ) -> BTreeMap<String, String> {
        let mut headers = BTreeMap::new();
        if let Some(tok) = secret.and_then(|s| s.auth_token.as_deref()) {
            let clean = tok.trim();
            if !clean.is_empty() {
                let header_name = conn
                    .auth_header_name
                    .as_deref()
                    .unwrap_or("Authorization")
                    .trim();
                let value = if header_name.eq_ignore_ascii_case("authorization")
                    && !clean.to_ascii_lowercase().starts_with("bearer ")
                    && !clean.to_ascii_lowercase().starts_with("basic ")
                {
                    format!("Bearer {clean}")
                } else {
                    clean.to_string()
                };
                headers.insert(header_name.to_string(), value);
            }
        }
        headers
    }

    pub async fn test_and_discover(
        &self,
        connector_id: &str,
    ) -> Result<(McpConnectorSummary, McpDiscoveryResult), AppError> {
        let (conn, secret) = {
            let conns = self.connectors.lock().await;
            let secs = self.secrets.lock().await;
            let Some(c) = conns.get(connector_id).cloned() else {
                return Err(AppError::new(
                    "MCP_CONNECTOR_NOT_FOUND",
                    format!("Conector MCP não encontrado: {connector_id}"),
                ));
            };
            (c, secs.get(connector_id).cloned().unwrap_or_default())
        };

        let discovery_res: Result<McpDiscoveryResult, AppError> = match conn.transport {
            McpTransportKind::Stdio => {
                let cmd = conn.command.as_deref().unwrap_or("");
                discover_stdio_server(cmd, &conn.args, &secret.env_vars).await
            }
            McpTransportKind::Http => {
                let raw_url = conn.url.as_deref().unwrap_or("");
                let safe_url = validate_mcp_http_url(raw_url, conn.allow_local_loopback).await?;
                let headers = Self::build_http_headers(&conn, Some(&secret));
                let rpc_val = self
                    .workers
                    .call(
                        WorkerPoolRole::Ai,
                        "mcp.http_rpc",
                        json!({
                            "operation": "discover",
                            "url": safe_url,
                            "headers": headers,
                            "timeout_seconds": 20.0,
                        }),
                        std::time::Duration::from_secs(28),
                    )
                    .await
                    .map_err(|e| AppError::new("MCP_HTTP_RPC_FAILED", e.to_string()))?;
                let raw_tools = rpc_val
                    .get("tools")
                    .and_then(Value::as_array)
                    .cloned()
                    .unwrap_or_default();
                let raw_resources = rpc_val
                    .get("resources")
                    .and_then(Value::as_array)
                    .cloned()
                    .unwrap_or_default();
                let server_info = rpc_val.get("server_info");
                Ok(McpDiscoveryResult {
                    protocol_version: rpc_val
                        .get("protocol_version")
                        .and_then(Value::as_str)
                        .unwrap_or(MCP_PROTOCOL_VERSION)
                        .to_string(),
                    server_name: server_info
                        .and_then(|s| s.get("name"))
                        .and_then(Value::as_str)
                        .map(String::from),
                    server_version: server_info
                        .and_then(|s| s.get("version"))
                        .and_then(Value::as_str)
                        .map(String::from),
                    tools: parse_discovered_tools(&raw_tools),
                    resources: parse_discovered_resources(&raw_resources),
                    latency_ms: rpc_val
                        .get("latency_ms")
                        .and_then(Value::as_u64)
                        .unwrap_or(0),
                })
            }
        };

        let mut conns = self.connectors.lock().await;
        let secs = self.secrets.lock().await;
        match discovery_res {
            Ok(disc) => {
                if let Some(entry) = conns.get_mut(connector_id) {
                    entry.status = "connected".to_string();
                    entry.last_error = None;
                    entry.last_connected_at = Some(utc_now_iso());
                    entry.server_name = disc.server_name.clone();
                    entry.server_version = disc.server_version.clone();
                    entry.tools = disc.tools.clone();
                    entry.resources = disc.resources.clone();
                }
                self.persist_locked(&conns, &secs).await?;
                let summary = Self::to_summary(&conns[connector_id], secs.get(connector_id));
                let _ = self
                    .db
                    .append_event_log(
                        "mcp.tools_discovered",
                        Some(format!("connector={connector_id} tools={}", disc.tools.len())),
                    )
                    .await;
                Ok((summary, disc))
            }
            Err(err) => {
                if let Some(entry) = conns.get_mut(connector_id) {
                    entry.status = "error".to_string();
                    entry.last_error = Some(err.message.clone());
                }
                let _ = self.persist_locked(&conns, &secs).await;
                Err(err)
            }
        }
    }

    pub async fn call_tool(
        &self,
        connector_id: &str,
        tool_name: &str,
        arguments: Value,
        permission_request_id: Option<&str>,
    ) -> Result<McpToolExecutionResponse, AppError> {
        self.call_tool_for_caller(
            "ui",
            connector_id,
            tool_name,
            arguments,
            permission_request_id,
        )
        .await
    }

    pub async fn call_tool_for_caller(
        &self,
        caller_role: &str,
        connector_id: &str,
        tool_name: &str,
        arguments: Value,
        permission_request_id: Option<&str>,
    ) -> Result<McpToolExecutionResponse, AppError> {
        let caller = if caller_role.trim().is_empty() {
            "ui"
        } else {
            caller_role.trim()
        };
        let (conn, secret) = {
            let conns = self.connectors.lock().await;
            let secs = self.secrets.lock().await;
            let Some(c) = conns.get(connector_id).cloned() else {
                return Err(AppError::new(
                    "MCP_CONNECTOR_NOT_FOUND",
                    format!("Conector MCP não encontrado: {connector_id}"),
                ));
            };
            if !c.enabled {
                return Err(AppError::new(
                    "MCP_CONNECTOR_DISABLED",
                    format!("O conector `{}` está desativado.", c.name),
                ));
            }
            (c, secs.get(connector_id).cloned().unwrap_or_default())
        };

        let cached_tool = conn.tools.iter().find(|t| t.name == tool_name);
        let (risk_level, read_only) = if let Some(t) = cached_tool {
            let parsed = PermissionRiskLevel::parse_lossy(&t.risk_level)
                .unwrap_or(PermissionRiskLevel::LowRiskMutation);
            (parsed, t.read_only && parsed == PermissionRiskLevel::ReadOnly)
        } else {
            classify_mcp_tool_risk(tool_name, None)
        };

        let bound_params = json!({
            "connector_id": connector_id,
            "tool_name": tool_name,
            "arguments": arguments,
        });

        // Fail-closed HITL PermissionGateway enforcement for ANY mutating MCP tool!
        if !read_only {
            let mut authorized = false;
            if let Some(req_id) = permission_request_id.map(str::trim).filter(|s| !s.is_empty()) {
                if self
                    .permissions
                    .authorize_action_dispatch(
                        caller,
                        "mcp.call_tool",
                        &bound_params,
                        Some(req_id),
                        None,
                    )
                    .await
                    .is_ok()
                {
                    authorized = true;
                }
            }

            if !authorized {
                let (req_rec, _) = self
                    .permissions
                    .create_scoped_request(
                        "mcp.call_tool",
                        format!("{connector_id}:{tool_name}"),
                        format!(
                            "Executar ferramenta MCP mutável `{tool_name}` no conector `{}` (origem: {caller}).",
                            conn.name
                        ),
                        risk_level.as_str(),
                        vec![format!("mcp:{connector_id}:{tool_name}")],
                        None,
                        None,
                        Some(caller.to_string()),
                        Some(caller.to_string()),
                        Some("mcp.call_tool".to_string()),
                        None,
                        None,
                        Some(&bound_params),
                        None,
                    )
                    .await
                    .map_err(|e| AppError::new("PERMISSION_REQUEST_FAILED", e))?;

                let _ = self
                    .db
                    .append_event_log(
                        "mcp.tool_blocked_hitl",
                        Some(format!(
                            "connector={connector_id} tool={tool_name} risk={} req={}",
                            risk_level.as_str(),
                            req_rec.request_id
                        )),
                    )
                    .await;

                return Ok(McpToolExecutionResponse {
                    connector_id: connector_id.to_string(),
                    tool_name: tool_name.to_string(),
                    risk_level: risk_level.as_str().to_string(),
                    read_only: false,
                    awaiting_approval: true,
                    permission_request_id: Some(req_rec.request_id),
                    result: None,
                    message: Some(format!(
                        "A ferramenta `{tool_name}` ({}) exige aprovação humana explícita no PermissionGateway antes de executar.",
                        risk_level.as_str()
                    )),
                });
            }
        }

        self.execute_verified_tool_call(
            &conn,
            &secret,
            connector_id,
            tool_name,
            arguments,
            risk_level,
            read_only,
            permission_request_id,
        )
        .await
    }

    /// Executes an MCP tool call whose single-use PermissionGateway grant was already verified and
    /// consumed by `ActionBus` on the exact same call path.
    pub async fn call_tool_preauthorized(
        &self,
        connector_id: &str,
        tool_name: &str,
        arguments: Value,
        permission_request_id: Option<&str>,
    ) -> Result<McpToolExecutionResponse, AppError> {
        let (conn, secret) = {
            let conns = self.connectors.lock().await;
            let secs = self.secrets.lock().await;
            let Some(c) = conns.get(connector_id).cloned() else {
                return Err(AppError::new(
                    "MCP_CONNECTOR_NOT_FOUND",
                    format!("Conector MCP não encontrado: {connector_id}"),
                ));
            };
            if !c.enabled {
                return Err(AppError::new(
                    "MCP_CONNECTOR_DISABLED",
                    format!("O conector `{}` está desativado.", c.name),
                ));
            }
            (c, secs.get(connector_id).cloned().unwrap_or_default())
        };
        let cached_tool = conn.tools.iter().find(|t| t.name == tool_name);
        let (risk_level, read_only) = if let Some(t) = cached_tool {
            let parsed = PermissionRiskLevel::parse_lossy(&t.risk_level)
                .unwrap_or(PermissionRiskLevel::LowRiskMutation);
            (parsed, t.read_only && parsed == PermissionRiskLevel::ReadOnly)
        } else {
            classify_mcp_tool_risk(tool_name, None)
        };
        self.execute_verified_tool_call(
            &conn,
            &secret,
            connector_id,
            tool_name,
            arguments,
            risk_level,
            read_only,
            permission_request_id,
        )
        .await
    }

    #[allow(clippy::too_many_arguments)]
    async fn execute_verified_tool_call(
        &self,
        conn: &McpConnectorStored,
        secret: &McpSecretEntry,
        connector_id: &str,
        tool_name: &str,
        arguments: Value,
        risk_level: PermissionRiskLevel,
        read_only: bool,
        permission_request_id: Option<&str>,
    ) -> Result<McpToolExecutionResponse, AppError> {
        let call_res: McpToolCallResult = match conn.transport {
            McpTransportKind::Stdio => {
                let cmd = conn.command.as_deref().unwrap_or("");
                call_stdio_tool(cmd, &conn.args, &secret.env_vars, tool_name, arguments).await?
            }
            McpTransportKind::Http => {
                let raw_url = conn.url.as_deref().unwrap_or("");
                let safe_url = validate_mcp_http_url(raw_url, conn.allow_local_loopback).await?;
                let headers = Self::build_http_headers(&conn, Some(&secret));
                let rpc_val = self
                    .workers
                    .call(
                        WorkerPoolRole::Ai,
                        "mcp.http_rpc",
                        json!({
                            "operation": "call_tool",
                            "url": safe_url,
                            "headers": headers,
                            "tool_name": tool_name,
                            "arguments": arguments,
                            "timeout_seconds": 30.0,
                        }),
                        std::time::Duration::from_secs(38),
                    )
                    .await
                    .map_err(|e| AppError::new("MCP_HTTP_RPC_FAILED", e.to_string()))?;
                McpToolCallResult {
                    ok: rpc_val.get("ok").and_then(Value::as_bool).unwrap_or(false),
                    is_error: rpc_val
                        .get("is_error")
                        .and_then(Value::as_bool)
                        .unwrap_or(false),
                    content: rpc_val
                        .get("content")
                        .and_then(Value::as_array)
                        .cloned()
                        .unwrap_or_default(),
                    structured_content: rpc_val.get("structured_content").cloned(),
                    latency_ms: rpc_val
                        .get("latency_ms")
                        .and_then(Value::as_u64)
                        .unwrap_or(0),
                }
            }
        };

        let _ = self
            .db
            .append_event_log(
                "mcp.tool_called",
                Some(format!(
                    "connector={connector_id} tool={tool_name} ok={} ms={}",
                    call_res.ok, call_res.latency_ms
                )),
            )
            .await;

        Ok(McpToolExecutionResponse {
            connector_id: connector_id.to_string(),
            tool_name: tool_name.to_string(),
            risk_level: risk_level.as_str().to_string(),
            read_only,
            awaiting_approval: false,
            permission_request_id: permission_request_id.map(String::from),
            result: Some(call_res),
            message: None,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use tempfile::tempdir;

    use crate::permissions::gateway::DEFAULT_PERMISSION_TTL;
    use crate::workers::supervisor::WorkerSupervisorConfig;

    fn build_test_hub(root: &std::path::Path) -> (Arc<McpHubState>, Arc<PermissionGateway>) {
        let db = Arc::new(SqliteDatabase::open(root.join("database.db")).expect("open sqlite"));
        let permissions = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));
        let workers = Arc::new(WorkerSupervisor::new(
            WorkerSupervisorConfig::for_workspace(root.to_path_buf()),
        ));
        let hub = McpHubState::open(db, Arc::clone(&permissions), workers);
        (hub, permissions)
    }

    #[tokio::test]
    async fn mcp_security_blocks_ssrf_and_shell_injection_and_redacts_tokens() {
        let dir = tempdir().expect("tempdir");
        let (hub, _) = build_test_hub(dir.path());

        // 1. SSRF metadata IP blocked fail-closed
        let ssrf_err = hub
            .upsert_connector(McpConnectorUpsertInput {
                id: "evil_meta".to_string(),
                preset_id: None,
                name: "Evil Metadata".to_string(),
                category: None,
                description: None,
                transport: McpTransportKind::Http,
                enabled: Some(true),
                url: Some("https://169.254.169.254/latest/meta-data".to_string()),
                allow_local_loopback: Some(false),
                auth_header_name: None,
                auth_token: None,
                clear_auth_token: None,
                command: None,
                args: None,
                env_vars: None,
            })
            .await;
        assert!(ssrf_err.is_err());

        // 2. Arbitrary shell binary & metacharacters rejected for stdio
        assert!(validate_stdio_command("cmd.exe", &["/c".to_string(), "whoami".to_string()]).is_err());
        assert!(validate_stdio_command("npx", &["-y".to_string(), "pkg && calc".to_string()]).is_err());

        // 3. Valid loopback connector stores secret without leaking it in list_connectors
        let saved = hub
            .upsert_connector(McpConnectorUpsertInput {
                id: "local_canva_gw".to_string(),
                preset_id: Some("canva".to_string()),
                name: "Canva Local Gateway".to_string(),
                category: Some("Design & Media".to_string()),
                description: Some("Gateway local".to_string()),
                transport: McpTransportKind::Http,
                enabled: Some(true),
                url: Some("http://127.0.0.1:8787/mcp".to_string()),
                allow_local_loopback: Some(true),
                auth_header_name: Some("Authorization".to_string()),
                auth_token: Some("super_secret_canva_tok_998877".to_string()),
                clear_auth_token: None,
                command: None,
                args: None,
                env_vars: None,
            })
            .await
            .expect("save loopback connector");
        assert!(saved.has_auth_token);
        let serialized = serde_json::to_string(&hub.list_connectors().await).unwrap();
        assert!(!serialized.contains("super_secret_canva_tok_998877"));
    }

    #[tokio::test]
    async fn mcp_stdio_real_server_handshake_discovery_and_hitl_permission_enforcement() {
        let dir = tempdir().expect("tempdir");
        let (hub, permissions) = build_test_hub(dir.path());

        // Write a tiny real MCP JSON-RPC 2.0 stdio server in Python
        let script_path = dir.path().join("mock_mcp_server.py");
        fs::write(
            &script_path,
            r#"
import json, sys

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    method = msg.get("method")
    req_id = msg.get("id")
    if method == "initialize":
        resp = {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "jarvis-test-canva-mcp", "version": "1.2.3"},
                "capabilities": {"tools": {}, "resources": {}}
            }
        }
    elif method == "tools/list":
        resp = {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": [
                    {
                        "name": "list_designs",
                        "description": "Lista designs do Canva",
                        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
                        "annotations": {"readOnlyHint": True}
                    },
                    {
                        "name": "create_design",
                        "description": "Cria um novo design editável",
                        "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}}}
                    }
                ]
            }
        }
    elif method == "resources/list":
        resp = {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"resources": [{"uri": "canva://brand-kit/main", "name": "Brand Kit Principal"}]}
        }
    elif method == "tools/call":
        params = msg.get("params") or {}
        tname = params.get("name")
        targs = params.get("arguments") or {}
        resp = {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "isError": False,
                "content": [{"type": "text", "text": json.dumps({"tool": tname, "args": targs, "status": "ok"})}]
            }
        }
    else:
        continue
    sys.stdout.write(json.dumps(resp) + "\n")
    sys.stdout.flush()
"#,
        )
        .expect("write mock mcp server");

        // Resolve repo venv python or system python
        let repo_root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .to_path_buf();
        let venv_py = repo_root.join("venv").join("Scripts").join("python.exe");
        let py_cmd = if venv_py.is_file() {
            venv_py.to_string_lossy().to_string()
        } else {
            "python".to_string()
        };

        hub.upsert_connector(McpConnectorUpsertInput {
            id: "test_canva_stdio".to_string(),
            preset_id: Some("canva".to_string()),
            name: "Canva Test Stdio".to_string(),
            category: Some("Design & Media".to_string()),
            description: Some("Teste real MCP stdio".to_string()),
            transport: McpTransportKind::Stdio,
            enabled: Some(true),
            url: None,
            allow_local_loopback: None,
            auth_header_name: None,
            auth_token: None,
            clear_auth_token: None,
            command: Some(py_cmd),
            args: Some(vec![script_path.to_string_lossy().to_string()]),
            env_vars: None,
        })
        .await
        .expect("register stdio mcp connector");

        // 1. Real MCP handshake + tools/list + resources/list
        let (summary, disc) = hub
            .test_and_discover("test_canva_stdio")
            .await
            .expect("discover stdio mcp");
        assert_eq!(summary.status, "connected");
        assert_eq!(disc.server_name.as_deref(), Some("jarvis-test-canva-mcp"));
        assert_eq!(disc.tools.len(), 2);
        assert_eq!(disc.resources.len(), 1);
        assert!(disc.tools.iter().any(|t| t.name == "list_designs" && t.read_only));
        assert!(disc.tools.iter().any(|t| t.name == "create_design" && !t.read_only));

        // 2. Read-only tool runs immediately without HITL block
        let ro_exec = hub
            .call_tool("test_canva_stdio", "list_designs", json!({"query": "flyer"}), None)
            .await
            .expect("read-only tool executes");
        assert!(!ro_exec.awaiting_approval);
        assert!(ro_exec.result.as_ref().unwrap().ok);

        // 3. Mutating tool MUST fail-closed into WAITING_APPROVAL in PermissionGateway!
        let mut_blocked = hub
            .call_tool("test_canva_stdio", "create_design", json!({"title": "Resumo IA"}), None)
            .await
            .expect("mutating tool returns waiting approval");
        assert!(mut_blocked.awaiting_approval);
        assert!(mut_blocked.result.is_none());
        let req_id = mut_blocked
            .permission_request_id
            .expect("permission_request_id issued");

        // 4. Approve in PermissionGateway -> executes real MCP tools/call once!
        permissions
            .approve_request(&req_id, "test_operator", "allow_once", None, None)
            .await
            .expect("approve hitl grant");

        let mut_ok = hub
            .call_tool(
                "test_canva_stdio",
                "create_design",
                json!({"title": "Resumo IA"}),
                Some(&req_id),
            )
            .await
            .expect("approved mutating tool executes");
        assert!(!mut_ok.awaiting_approval);
        assert!(mut_ok.result.as_ref().unwrap().ok);
    }
}
