//! Native Tauri IPC commands for the Model Context Protocol (MCP) Hub & Connector Ecosystem.

use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, State};

use crate::commands::media::RuntimeServices;
use crate::error::AppError;
use crate::mcp::oauth::{McpOAuthStartResponse, McpOAuthState};
use crate::mcp::registry::{
    McpConnectorSummary, McpConnectorUpsertInput, McpToolExecutionResponse, McpUnifiedToolItem,
};
use crate::mcp::{McpCatalogPreset, McpDiscoveryResult};

pub const JARVIS_MCP_STATE_EVENT: &str = "jarvis:mcp_state";
pub const JARVIS_MCP_OAUTH_EVENT: &str = "jarvis:mcp_oauth_completed";

async fn emit_mcp_state(app: &AppHandle, services: &RuntimeServices) {
    let connectors = services.mcp.list_connectors().await;
    let _ = app.emit(
        JARVIS_MCP_STATE_EVENT,
        json!({ "connectors": connectors }),
    );
}

#[tauri::command]
pub async fn mcp_list_catalog(
    services: State<'_, RuntimeServices>,
) -> Result<Vec<McpCatalogPreset>, AppError> {
    Ok(services.mcp.catalog())
}

#[tauri::command]
pub async fn mcp_list_connectors(
    services: State<'_, RuntimeServices>,
) -> Result<Vec<McpConnectorSummary>, AppError> {
    Ok(services.mcp.list_connectors().await)
}

#[tauri::command]
pub async fn mcp_upsert_connector(
    app: AppHandle,
    services: State<'_, RuntimeServices>,
    payload: McpConnectorUpsertInput,
) -> Result<McpConnectorSummary, AppError> {
    let saved = services.mcp.upsert_connector(payload).await?;
    emit_mcp_state(&app, &services).await;
    Ok(saved)
}

#[tauri::command]
pub async fn mcp_remove_connector(
    app: AppHandle,
    services: State<'_, RuntimeServices>,
    connector_id: String,
) -> Result<bool, AppError> {
    let removed = services.mcp.remove_connector(&connector_id).await?;
    emit_mcp_state(&app, &services).await;
    Ok(removed)
}

#[tauri::command]
pub async fn mcp_toggle_connector(
    app: AppHandle,
    services: State<'_, RuntimeServices>,
    connector_id: String,
    enabled: bool,
) -> Result<McpConnectorSummary, AppError> {
    let updated = services.mcp.toggle_connector(&connector_id, enabled).await?;
    emit_mcp_state(&app, &services).await;
    Ok(updated)
}

#[tauri::command]
pub async fn mcp_test_and_discover(
    app: AppHandle,
    services: State<'_, RuntimeServices>,
    connector_id: String,
) -> Result<Value, AppError> {
    let result: Result<(McpConnectorSummary, McpDiscoveryResult), AppError> =
        services.mcp.test_and_discover(&connector_id).await;
    emit_mcp_state(&app, &services).await;
    let (connector, discovery) = result?;
    Ok(json!({
        "connector": connector,
        "discovery": discovery,
    }))
}

#[tauri::command]
pub async fn mcp_call_tool(
    services: State<'_, RuntimeServices>,
    connector_id: String,
    tool_name: String,
    arguments: Option<Value>,
    permission_request_id: Option<String>,
) -> Result<McpToolExecutionResponse, AppError> {
    services
        .mcp
        .call_tool(
            &connector_id,
            &tool_name,
            arguments.unwrap_or_else(|| json!({})),
            permission_request_id.as_deref(),
        )
        .await
}

#[tauri::command]
pub async fn mcp_list_all_tools(
    services: State<'_, RuntimeServices>,
) -> Result<Vec<McpUnifiedToolItem>, AppError> {
    Ok(services.mcp.list_all_enabled_tools().await)
}

#[tauri::command]
pub async fn mcp_oauth_redirect_uri(
    services: State<'_, RuntimeServices>,
) -> Result<String, AppError> {
    Ok(McpOAuthState::redirect_uri(services.loopback.base_url()))
}

#[tauri::command]
pub async fn mcp_oauth_start(
    app: AppHandle,
    services: State<'_, RuntimeServices>,
    connector_id: String,
    client_id: Option<String>,
    client_secret: Option<String>,
    scopes: Option<String>,
    open_browser: Option<bool>,
) -> Result<McpOAuthStartResponse, AppError> {
    let resp = services
        .mcp_oauth
        .start_oauth(
            &connector_id,
            services.loopback.base_url(),
            client_id,
            client_secret,
            scopes,
        )
        .await?;

    if resp.status == "ready" && open_browser.unwrap_or(true) {
        if let Some(ref url) = resp.auth_url {
            use tauri_plugin_opener::OpenerExt;
            let _ = app.opener().open_url(url, None::<&str>);
        }
    }

    Ok(resp)
}
