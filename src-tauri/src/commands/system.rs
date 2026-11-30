use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use serde::Serialize;
use tauri::{Emitter, State};
use tauri_plugin_opener::OpenerExt;

use crate::commands::media::RuntimeServices;
use crate::error::AppError;
use crate::permissions::path_jail::{
    default_open_roots, resolve_app_paths, resolve_project_root, validate_open_target,
    ValidatedOpenTarget,
};
use crate::process::ollama_manager::{
    OllamaDiagnosticSnapshot, OllamaPullStatus, PullProgressSink, OFFICIAL_OLLAMA_DOWNLOAD_URL,
};
use crate::{APP_DISPLAY_NAME, SHELL_NAME};

#[derive(Debug, Clone, Serialize)]
pub struct PingResponse {
    pub ok: bool,
    pub status: String,
    pub shell: String,
    pub runtime: String,
    pub app_version: String,
    pub timestamp_ms: u128,
}

#[derive(Debug, Clone, Serialize)]
pub struct SystemInfo {
    pub shell: String,
    pub app_name: String,
    pub app_version: String,
    pub os: String,
    pub arch: String,
    pub project_root: String,
    pub resource_root: String,
    pub is_packaged: bool,
    pub dialog_supported: bool,
    pub native_open_supported: bool,
}

pub fn build_ping_response(app_version: &str) -> PingResponse {
    let timestamp_ms = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0);
    PingResponse {
        ok: true,
        status: "ok".to_string(),
        shell: SHELL_NAME.to_string(),
        runtime: "tauri-rust".to_string(),
        app_version: app_version.to_string(),
        timestamp_ms,
    }
}

pub fn build_system_info(app_version: &str) -> SystemInfo {
    let paths = resolve_app_paths(None, None);
    SystemInfo {
        shell: SHELL_NAME.to_string(),
        app_name: APP_DISPLAY_NAME.to_string(),
        app_version: app_version.to_string(),
        os: std::env::consts::OS.to_string(),
        arch: std::env::consts::ARCH.to_string(),
        project_root: paths.data_root.to_string_lossy().to_string(),
        resource_root: paths.resource_root.to_string_lossy().to_string(),
        is_packaged: paths.is_packaged,
        dialog_supported: true,
        native_open_supported: true,
    }
}

#[tauri::command]
pub fn system_ping(app: tauri::AppHandle) -> PingResponse {
    let version = app.package_info().version.to_string();
    build_ping_response(&version)
}

#[tauri::command]
pub fn system_info(app: tauri::AppHandle) -> SystemInfo {
    let version = app.package_info().version.to_string();
    build_system_info(&version)
}

#[tauri::command]
pub fn system_open_path(app: tauri::AppHandle, target: String) -> Result<(), AppError> {
    let root = resolve_project_root();
    let allowed_roots = default_open_roots(&root);
    match validate_open_target(&allowed_roots, &target)? {
        ValidatedOpenTarget::Url(url) => app
            .opener()
            .open_url(url, None::<&str>)
            .map_err(|err| AppError::new("OPENER_URL_FAILED", err.to_string())),
        ValidatedOpenTarget::LocalPath(path) => app
            .opener()
            .open_path(path.to_string_lossy().to_string(), None::<&str>)
            .map_err(|err| AppError::new("OPENER_PATH_FAILED", err.to_string())),
    }
}

pub fn build_ollama_pull_progress_payload(status: &OllamaPullStatus) -> serde_json::Value {
    serde_json::json!({
        "type": "ollama_pull_progress",
        "pull": status,
    })
}

pub fn official_ollama_download_target() -> Result<&'static str, AppError> {
    let parsed = url::Url::parse(OFFICIAL_OLLAMA_DOWNLOAD_URL)
        .map_err(|err| AppError::new("OLLAMA_DOWNLOAD_URL_INVALID", err.to_string()))?;
    if parsed.scheme() != "https" || parsed.host_str() != Some("ollama.com") {
        return Err(AppError::new(
            "SECURITY_VIOLATION",
            "Official Ollama download URL must point to https://ollama.com.",
        ));
    }
    Ok(OFFICIAL_OLLAMA_DOWNLOAD_URL)
}

#[tauri::command]
pub async fn ollama_diagnose_status(
    services: State<'_, RuntimeServices>,
    verify_load: Option<bool>,
) -> Result<OllamaDiagnosticSnapshot, AppError> {
    Ok(services
        .ollama
        .diagnose(verify_load.unwrap_or(false))
        .await)
}

#[tauri::command]
pub async fn ollama_start_service(
    services: State<'_, RuntimeServices>,
) -> Result<OllamaDiagnosticSnapshot, AppError> {
    services
        .ollama
        .start_service()
        .await
        .map_err(|err| AppError::new("OLLAMA_START_FAILED", err))
}

#[tauri::command]
pub fn ollama_open_official_download(app: tauri::AppHandle) -> Result<String, AppError> {
    let target = official_ollama_download_target()?;
    app.opener()
        .open_url(target, None::<&str>)
        .map_err(|err| AppError::new("OLLAMA_DOWNLOAD_OPEN_FAILED", err.to_string()))?;
    Ok(target.to_string())
}

#[tauri::command]
pub async fn ollama_start_model_pull(
    app: tauri::AppHandle,
    services: State<'_, RuntimeServices>,
) -> Result<OllamaPullStatus, AppError> {
    let app_for_emit = app.clone();
    let sink: PullProgressSink = Arc::new(move |status| {
        let payload = build_ollama_pull_progress_payload(status);
        let _ = app_for_emit.emit(crate::commands::dispatch::JARVIS_EVENT_NAME, &payload);
    });
    services
        .ollama
        .start_model_pull(Some(sink))
        .await
        .map_err(|err| AppError::new("OLLAMA_PULL_START_FAILED", err))
}

#[tauri::command]
pub async fn ollama_cancel_model_pull(
    app: tauri::AppHandle,
    services: State<'_, RuntimeServices>,
) -> Result<OllamaPullStatus, AppError> {
    let status = services.ollama.cancel_model_pull().await;
    let payload = build_ollama_pull_progress_payload(&status);
    let _ = app.emit(crate::commands::dispatch::JARVIS_EVENT_NAME, &payload);
    Ok(status)
}

#[tauri::command]
pub async fn ollama_get_pull_status(
    services: State<'_, RuntimeServices>,
) -> Result<OllamaPullStatus, AppError> {
    Ok(services.ollama.pull_status().await)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn official_ollama_download_target_is_closed_https_url() {
        let url = official_ollama_download_target().expect("valid official download url");
        assert_eq!(url, "https://ollama.com/download");
    }

    #[test]
    fn pull_progress_payload_has_expected_event_envelope() {
        let idle = OllamaPullStatus::idle("qwen3.5:9b");
        let payload = build_ollama_pull_progress_payload(&idle);
        assert_eq!(payload["type"], "ollama_pull_progress");
        assert_eq!(payload["pull"]["model"], "qwen3.5:9b");
        assert_eq!(payload["pull"]["phase"], "idle");
    }
}
