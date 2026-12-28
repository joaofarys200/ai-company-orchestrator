//! Native Tauri IPC commands for JARVIS OS Continuous Personal Memory.
//!
//! All personal memories persist exclusively in local SQLite (`personal_memories`)
//! under user control (view, search, edit, pin, delete, clear, and privacy toggles).

use serde::Deserialize;
use tauri::State;

use crate::commands::media::RuntimeServices;
use crate::error::AppError;
use crate::storage::sqlite::{
    PersonalMemoryRecord, PersonalMemorySettings, PersonalMemoryUpsert,
};

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct MemoryUpsertPayload {
    #[serde(default)]
    pub id: Option<String>,
    #[serde(default)]
    pub category: Option<String>,
    pub title: String,
    pub content: String,
    #[serde(default)]
    pub tags: Vec<String>,
    #[serde(default)]
    pub source: Option<String>,
    #[serde(default)]
    pub importance: Option<i64>,
    #[serde(default)]
    pub pinned: Option<bool>,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct MemorySettingsPayload {
    pub auto_recall_enabled: bool,
    pub auto_capture_enabled: bool,
    pub allow_cloud_context: bool,
}

#[tauri::command]
pub async fn memory_list(
    services: State<'_, RuntimeServices>,
    category: Option<String>,
    query: Option<String>,
    limit: Option<i64>,
) -> Result<Vec<PersonalMemoryRecord>, AppError> {
    services
        .db
        .list_personal_memories(category, query, limit.unwrap_or(150))
        .await
        .map_err(|e| AppError::new("MEMORY_LIST_FAILED", e))
}

#[tauri::command]
pub async fn memory_upsert(
    services: State<'_, RuntimeServices>,
    input: MemoryUpsertPayload,
) -> Result<PersonalMemoryRecord, AppError> {
    services
        .db
        .upsert_personal_memory(PersonalMemoryUpsert {
            id: input.id,
            category: input.category,
            title: input.title,
            content: input.content,
            tags: input.tags,
            source: input.source.or_else(|| Some("manual".to_string())),
            importance: input.importance,
            pinned: input.pinned,
        })
        .await
        .map_err(|e| AppError::new("MEMORY_UPSERT_FAILED", e))
}

#[tauri::command]
pub async fn memory_delete(
    services: State<'_, RuntimeServices>,
    memory_id: String,
) -> Result<bool, AppError> {
    services
        .db
        .delete_personal_memory(memory_id)
        .await
        .map_err(|e| AppError::new("MEMORY_DELETE_FAILED", e))
}

#[tauri::command]
pub async fn memory_toggle_pin(
    services: State<'_, RuntimeServices>,
    memory_id: String,
    pinned: bool,
) -> Result<Option<PersonalMemoryRecord>, AppError> {
    services
        .db
        .toggle_personal_memory_pin(memory_id, pinned)
        .await
        .map_err(|e| AppError::new("MEMORY_PIN_FAILED", e))
}

#[tauri::command]
pub async fn memory_recall(
    services: State<'_, RuntimeServices>,
    query: String,
    limit: Option<usize>,
) -> Result<Vec<PersonalMemoryRecord>, AppError> {
    services
        .db
        .recall_personal_memories(query, limit.unwrap_or(6), false)
        .await
        .map_err(|e| AppError::new("MEMORY_RECALL_FAILED", e))
}

#[tauri::command]
pub async fn memory_get_settings(
    services: State<'_, RuntimeServices>,
) -> Result<PersonalMemorySettings, AppError> {
    services
        .db
        .get_personal_memory_settings()
        .await
        .map_err(|e| AppError::new("MEMORY_SETTINGS_FAILED", e))
}

#[tauri::command]
pub async fn memory_set_settings(
    services: State<'_, RuntimeServices>,
    settings: MemorySettingsPayload,
) -> Result<PersonalMemorySettings, AppError> {
    services
        .db
        .set_personal_memory_settings(PersonalMemorySettings {
            auto_recall_enabled: settings.auto_recall_enabled,
            auto_capture_enabled: settings.auto_capture_enabled,
            allow_cloud_context: settings.allow_cloud_context,
        })
        .await
        .map_err(|e| AppError::new("MEMORY_SETTINGS_FAILED", e))
}

#[tauri::command]
pub async fn memory_clear_all(services: State<'_, RuntimeServices>) -> Result<usize, AppError> {
    services
        .db
        .clear_personal_memories()
        .await
        .map_err(|e| AppError::new("MEMORY_CLEAR_FAILED", e))
}
