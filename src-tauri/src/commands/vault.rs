//! Native Tauri commands for Obsidian Vault association, validation, and unlinking.
//!
//! Security & privacy guarantees (Phase 2A):
//! - Uses the OS native folder picker (`tauri-plugin-dialog`) inside Rust (`main` window only).
//! - Validates external folders strictly via `authorize_external_vault_root` without loosening
//!   general filesystem confinement (`path_jail`).
//! - Never copies, moves, edits, or changes permissions on original Vault files.
//! - Persists only the validated folder path in SQLite `app_settings` (`database.db`),
//!   never storing credentials or logging full user paths unnecessarily.

use std::path::PathBuf;

use serde_json::json;
use tauri::{AppHandle, Emitter, State, Window};
use tauri_plugin_dialog::{DialogExt, FilePath};

use crate::commands::dispatch::JARVIS_EVENT_NAME;
use crate::commands::media::RuntimeServices;
use crate::error::AppError;
use crate::knowledge::vault::{
    associate_obsidian_vault, get_obsidian_vault_snapshot, remove_obsidian_vault_association,
    ObsidianVaultSnapshot,
};
use crate::logging::{resolve_logs_dir, RotatingFileLogger};
use crate::permissions::path_jail::authorize_external_vault_root;
use crate::storage::sqlite::OBSIDIAN_VAULT_PATH_SETTING_KEY;

fn emit_vault_snapshot(app: &AppHandle, snapshot: &ObsidianVaultSnapshot) {
    let _ = app.emit(
        JARVIS_EVENT_NAME,
        json!({
            "type": "obsidian_vault_status",
            "status": snapshot.status,
            "notes": snapshot.notes,
        }),
    );
    let _ = app.emit(
        JARVIS_EVENT_NAME,
        json!({
            "type": "notes_list",
            "notes": snapshot.notes,
            "vault_state": snapshot.status.state,
        }),
    );
}

#[tauri::command]
pub async fn obsidian_get_vault_status(
    app: AppHandle,
    services: State<'_, RuntimeServices>,
) -> Result<ObsidianVaultSnapshot, AppError> {
    let snapshot = get_obsidian_vault_snapshot(&services.db).await;
    emit_vault_snapshot(&app, &snapshot);
    Ok(snapshot)
}

#[tauri::command]
pub async fn obsidian_pick_and_associate_vault(
    app: AppHandle,
    window: Window,
    services: State<'_, RuntimeServices>,
) -> Result<Option<ObsidianVaultSnapshot>, AppError> {
    if window.label() != "main" {
        return Err(AppError::new(
            "SECURITY_VIOLATION",
            "Operação bloqueada fora da janela principal do JARVIS OS.",
        ));
    }

    let existing_hint = services
        .db
        .get_app_setting(OBSIDIAN_VAULT_PATH_SETTING_KEY)
        .await
        .ok()
        .flatten()
        .and_then(|raw| authorize_external_vault_root(PathBuf::from(raw).as_path()).ok());

    let mut builder = app
        .dialog()
        .file()
        .set_title("Selecionar pasta do Vault do Obsidian");
    if let Some(dir) = existing_hint {
        builder = builder.set_directory(dir);
    }

    let (tx, rx) = tokio::sync::oneshot::channel::<Option<FilePath>>();
    builder.pick_folder(move |selected| {
        let _ = tx.send(selected);
    });

    let picked = rx.await.map_err(|_| {
        AppError::new(
            "DIALOG_INTERRUPTED",
            "A seleção da pasta do Vault foi interrompida.",
        )
    })?;

    let Some(folder_path) = picked else {
        return Ok(None);
    };

    let os_path = folder_path.into_path().map_err(|err| {
        AppError::new(
            "VAULT_INVALID_PATH",
            format!("O seletor nativo devolveu uma referência inválida: {err}"),
        )
    })?;

    let log = RotatingFileLogger::for_stream(&resolve_logs_dir(&services.project_root), "runtime.log");
    match associate_obsidian_vault(&services.db, &os_path).await {
        Ok(snapshot) => {
            log.log_event(
                "obsidian.vault_associated",
                json!({
                    "state": snapshot.status.state,
                    "vault_name": snapshot.status.vault_name,
                    "notes_count": snapshot.notes.len(),
                }),
            );
            emit_vault_snapshot(&app, &snapshot);
            Ok(Some(snapshot))
        }
        Err(err) => {
            log.log_event(
                "obsidian.vault_association_rejected",
                json!({
                    "code": err.code,
                }),
            );
            Err(err)
        }
    }
}

#[tauri::command]
pub async fn obsidian_remove_vault(
    app: AppHandle,
    window: Window,
    services: State<'_, RuntimeServices>,
) -> Result<ObsidianVaultSnapshot, AppError> {
    if window.label() != "main" {
        return Err(AppError::new(
            "SECURITY_VIOLATION",
            "Operação bloqueada fora da janela principal do JARVIS OS.",
        ));
    }

    let snapshot = remove_obsidian_vault_association(&services.db).await?;
    let log = RotatingFileLogger::for_stream(&resolve_logs_dir(&services.project_root), "runtime.log");
    log.log_event(
        "obsidian.vault_removed",
        json!({
            "state": snapshot.status.state,
        }),
    );
    emit_vault_snapshot(&app, &snapshot);
    Ok(snapshot)
}
