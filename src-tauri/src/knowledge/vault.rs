//! Confined Obsidian Vault note CRUD, external Vault association, & artifact-protection guards.

use std::fs;
use std::path::{Component, Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::error::AppError;
use crate::permissions::path_jail::{
    authorize_external_vault_root, ensure_confined_existing_file, is_symlink_or_junction,
    resolve_confined_path,
};
use crate::storage::atomic_fs::{atomic_write_string, read_bounded_bytes};
use crate::storage::sqlite::{
    read_app_setting_sync, SqliteDatabase, OBSIDIAN_VAULT_PATH_SETTING_KEY,
};

const MAX_NOTE_BYTES: usize = 8 * 1024 * 1024;
pub const VAULT_READ_ONLY_CODE: &str = "VAULT_READ_ONLY";

pub fn vault_read_only_error(operation: &str) -> AppError {
    AppError::new(
        VAULT_READ_ONLY_CODE,
        format!(
            "O Vault externo do Obsidian está associado em modo só de leitura; a operação '{operation}' foi rejeitada antes de qualquer alteração."
        ),
    )
}

/// Returns `true` when an external/persistent Obsidian Vault target is configured via SQLite or environment override.
pub fn has_configured_vault_target(configured_path: Option<&str>) -> bool {
    configured_path
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .is_some()
        || std::env::var("OBSIDIAN_VAULT_PATH")
            .ok()
            .map(|s| !s.trim().is_empty())
            .unwrap_or(false)
}

/// Rejects any Vault mutation operation with [`VAULT_READ_ONLY_CODE`] when a configured Vault is bound read-only.
pub fn ensure_vault_writable_with_configured(
    configured_path: Option<&str>,
    operation: &str,
) -> Result<(), AppError> {
    if has_configured_vault_target(configured_path) {
        return Err(vault_read_only_error(operation));
    }
    Ok(())
}

/// Async guard enforcing read-only Vault policy directly against persisted SQLite configuration.
pub async fn ensure_vault_writable(db: &SqliteDatabase, operation: &str) -> Result<(), AppError> {
    let configured = db
        .get_app_setting(OBSIDIAN_VAULT_PATH_SETTING_KEY)
        .await
        .map_err(|err| AppError::new("VAULT_CONFIG_READ_FAILED", err))?;
    ensure_vault_writable_with_configured(configured.as_deref(), operation)
}

fn read_configured_vault_fail_closed(project_root: &Path) -> Result<Option<String>, AppError> {
    read_app_setting_sync(
        &project_root.join("database.db"),
        OBSIDIAN_VAULT_PATH_SETTING_KEY,
    )
    .map_err(|err| AppError::new("VAULT_CONFIG_READ_FAILED", err))
}

/// Synchronous guard enforcing read-only Vault policy for project-scoped executors and study exports.
pub fn ensure_vault_writable_for_project(
    project_root: &Path,
    operation: &str,
) -> Result<(), AppError> {
    let configured = read_configured_vault_fail_closed(project_root)?;
    ensure_vault_writable_with_configured(configured.as_deref(), operation)
}

/// Ensures an arbitrary write target inside `project_root` does not overlap an associated read-only Vault folder.
pub fn ensure_path_outside_configured_vault(
    project_root: &Path,
    candidate: &Path,
    operation: &str,
) -> Result<(), AppError> {
    let configured = read_configured_vault_fail_closed(project_root)?;
    let raw_target = configured
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .or_else(|| {
            std::env::var("OBSIDIAN_VAULT_PATH")
                .ok()
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty())
        });
    let Some(raw_vault) = raw_target else {
        return Ok(());
    };
    let vault_path = PathBuf::from(&raw_vault);
    let canon_vault = dunce::canonicalize(&vault_path).unwrap_or(vault_path);

    let candidate_abs = if candidate.is_absolute() {
        candidate.to_path_buf()
    } else {
        project_root.join(candidate)
    };
    let mut probe = candidate_abs.as_path();
    let canon_cand = loop {
        if probe.exists() {
            let base = dunce::canonicalize(probe).unwrap_or_else(|_| probe.to_path_buf());
            if let Ok(rel) = candidate_abs.strip_prefix(probe) {
                break base.join(rel);
            }
            break base;
        }
        match probe.parent() {
            Some(p) => probe = p,
            None => break candidate_abs.clone(),
        }
    };
    if canon_cand.starts_with(&canon_vault) || canon_vault.starts_with(&canon_cand) {
        return Err(vault_read_only_error(operation));
    }
    Ok(())
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ObsidianVaultConnectionState {
    Unconfigured,
    Connected,
    Error,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ObsidianVaultStatus {
    pub state: ObsidianVaultConnectionState,
    pub configured: bool,
    pub source: String,
    pub vault_name: Option<String>,
    pub display_location: Option<String>,
    pub notes_count: usize,
    pub error_code: Option<String>,
    pub error_message: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ObsidianVaultSnapshot {
    pub status: ObsidianVaultStatus,
    pub notes: Vec<String>,
}

impl ObsidianVaultSnapshot {
    pub fn unconfigured() -> Self {
        Self {
            status: ObsidianVaultStatus {
                state: ObsidianVaultConnectionState::Unconfigured,
                configured: false,
                source: "none".to_string(),
                vault_name: None,
                display_location: None,
                notes_count: 0,
                error_code: None,
                error_message: None,
            },
            notes: Vec::new(),
        }
    }

    pub fn connected(
        vault_name: String,
        display_location: String,
        source: impl Into<String>,
        notes: Vec<String>,
    ) -> Self {
        let count = notes.len();
        Self {
            status: ObsidianVaultStatus {
                state: ObsidianVaultConnectionState::Connected,
                configured: true,
                source: source.into(),
                vault_name: Some(vault_name),
                display_location: Some(display_location),
                notes_count: count,
                error_code: None,
                error_message: None,
            },
            notes,
        }
    }

    pub fn error(
        vault_name: Option<String>,
        display_location: Option<String>,
        source: impl Into<String>,
        err: AppError,
    ) -> Self {
        Self {
            status: ObsidianVaultStatus {
                state: ObsidianVaultConnectionState::Error,
                configured: true,
                source: source.into(),
                vault_name,
                display_location,
                notes_count: 0,
                error_code: Some(err.code),
                error_message: Some(err.message),
            },
            notes: Vec::new(),
        }
    }
}

pub fn extract_vault_name(path: &Path) -> String {
    path.file_name()
        .and_then(|s| s.to_str())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(String::from)
        .unwrap_or_else(|| "Vault".to_string())
}

/// Formats a Vault location for safe UI display by collapsing the user's home prefix to `~`.
pub fn format_safe_display_location(path: &Path) -> String {
    let raw = path.to_string_lossy().to_string();
    let home_opt = std::env::var_os("USERPROFILE")
        .or_else(|| std::env::var_os("HOME"))
        .map(PathBuf::from);
    if let Some(home) = home_opt {
        let home_canon = dunce::canonicalize(&home).unwrap_or(home);
        let home_str = home_canon.to_string_lossy().trim_end_matches(['\\', '/']).to_string();
        if !home_str.is_empty() {
            #[cfg(windows)]
            let matches_home = raw.to_ascii_lowercase() == home_str.to_ascii_lowercase()
                || raw
                    .to_ascii_lowercase()
                    .starts_with(&format!("{}\\", home_str.to_ascii_lowercase()))
                || raw
                    .to_ascii_lowercase()
                    .starts_with(&format!("{}/", home_str.to_ascii_lowercase()));
            #[cfg(not(windows))]
            let matches_home = raw == home_str || raw.starts_with(&format!("{home_str}/"));

            if matches_home {
                let suffix = &raw[home_str.len()..];
                return if suffix.is_empty() {
                    "~".to_string()
                } else {
                    format!("~{suffix}")
                };
            }
        }
    }
    raw
}

const CODE_ARTIFACT_SUFFIXES: &[&str] = &[
    ".py", ".js", ".jsx", ".ts", ".tsx", ".css", ".html", ".htm", ".json", ".yaml", ".yml",
    ".toml", ".sql", ".sh", ".bat", ".ps1", ".env",
];

/// Resolves default internal fallback Vault root (honoring `OBSIDIAN_VAULT_PATH` if set).
pub fn resolve_vault_root_default(project_root: &Path) -> Result<PathBuf, AppError> {
    if let Ok(val) = std::env::var("OBSIDIAN_VAULT_PATH") {
        let trimmed = val.trim();
        if !trimmed.is_empty() {
            return authorize_external_vault_root(Path::new(trimmed));
        }
    }
    let raw = project_root.join("obsidian_vault");
    fs::create_dir_all(&raw).map_err(|err| {
        AppError::new(
            "VAULT_DIR_FAILED",
            format!("Failed to initialize obsidian_vault directory: {err}"),
        )
    })?;
    dunce::canonicalize(&raw).map_err(|err| {
        AppError::new(
            "VAULT_CANON_FAILED",
            format!("Failed to canonicalize obsidian_vault directory: {err}"),
        )
    })
}

/// Resolves the authorized Obsidian Vault root, preferring an explicitly configured persistent
/// path (never creating missing directories externally or falling back silently when broken).
pub fn resolve_vault_root_with_configured(
    project_root: &Path,
    configured_path: Option<&str>,
) -> Result<PathBuf, AppError> {
    if let Some(raw) = configured_path.map(str::trim).filter(|s| !s.is_empty()) {
        return authorize_external_vault_root(Path::new(raw));
    }
    resolve_vault_root_default(project_root)
}

/// Resolves the authorized Obsidian vault root (honoring persisted SQLite config, then `OBSIDIAN_VAULT_PATH`, then internal default).
pub fn resolve_vault_root(project_root: &Path) -> Result<PathBuf, AppError> {
    let configured = read_configured_vault_fail_closed(project_root)?;
    resolve_vault_root_with_configured(project_root, configured.as_deref())
}

/// Resolves the Obsidian vault root specifically for write operations, failing closed with `VAULT_READ_ONLY`
/// whenever an external/configured Vault is associated.
pub fn resolve_vault_root_for_write(
    project_root: &Path,
    operation: &str,
) -> Result<PathBuf, AppError> {
    ensure_vault_writable_for_project(project_root, operation)?;
    resolve_vault_root(project_root)
}

/// Inspects an explicit persistent or environment-configured Vault purely read-only without fallback creation.
pub fn inspect_configured_vault_state(
    configured_path: Option<&str>,
) -> (ObsidianVaultSnapshot, Option<PathBuf>) {
    let resolved_input: Option<(String, &str)> = configured_path
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(|s| (s.to_string(), "user_configured"))
        .or_else(|| {
            std::env::var("OBSIDIAN_VAULT_PATH")
                .ok()
                .map(|v| v.trim().to_string())
                .filter(|v| !v.is_empty())
                .map(|v| (v, "env_override"))
        });

    let Some((raw_path, source)) = resolved_input else {
        return (ObsidianVaultSnapshot::unconfigured(), None);
    };

    let candidate = PathBuf::from(&raw_path);
    let fallback_name = Some(extract_vault_name(&candidate));
    let fallback_loc = Some(format_safe_display_location(&candidate));

    match authorize_external_vault_root(&candidate) {
        Ok(canon) => {
            let name = extract_vault_name(&canon);
            let display_loc = format_safe_display_location(&canon);
            match list_notes(&canon) {
                Ok(notes) => (
                    ObsidianVaultSnapshot::connected(name, display_loc, source, notes),
                    Some(canon),
                ),
                Err(err) => (
                    ObsidianVaultSnapshot::error(Some(name), Some(display_loc), source, err),
                    None,
                ),
            }
        }
        Err(err) => (
            ObsidianVaultSnapshot::error(fallback_name, fallback_loc, source, err),
            None,
        ),
    }
}

/// Fetches the current Vault association status & Markdown note list read-only from persisted settings.
pub async fn get_obsidian_vault_snapshot(db: &SqliteDatabase) -> ObsidianVaultSnapshot {
    let configured = match db.get_app_setting(OBSIDIAN_VAULT_PATH_SETTING_KEY).await {
        Ok(val) => val,
        Err(err) => {
            return ObsidianVaultSnapshot::error(
                None,
                None,
                "user_configured",
                AppError::new(
                    "VAULT_CONFIG_READ_FAILED",
                    format!("Falha ao ler configuração do Vault: {err}"),
                ),
            );
        }
    };

    tokio::task::spawn_blocking(move || inspect_configured_vault_state(configured.as_deref()).0)
        .await
        .unwrap_or_else(|err| {
            ObsidianVaultSnapshot::error(
                None,
                None,
                "user_configured",
                AppError::new(
                    "VAULT_INSPECT_PANIC",
                    format!("Erro ao validar Vault do Obsidian: {err}"),
                ),
            )
        })
}

/// Validates an explicitly selected external directory, enumerates its Markdown notes read-only,
/// and persists its canonical path without copying, moving, or altering any file inside the Vault.
pub async fn associate_obsidian_vault(
    db: &SqliteDatabase,
    selected_dir: &Path,
) -> Result<ObsidianVaultSnapshot, AppError> {
    let dir_buf = selected_dir.to_path_buf();
    let (canon, snapshot) = tokio::task::spawn_blocking(move || {
        let canon = authorize_external_vault_root(&dir_buf)?;
        let notes = list_notes(&canon)?;
        let name = extract_vault_name(&canon);
        let display_loc = format_safe_display_location(&canon);
        let snap = ObsidianVaultSnapshot::connected(name, display_loc, "user_configured", notes);
        Ok::<(PathBuf, ObsidianVaultSnapshot), AppError>((canon, snap))
    })
    .await
    .map_err(|err| {
        AppError::new(
            "VAULT_ASSOCIATE_TASK_FAILED",
            format!("Falha ao associar Vault do Obsidian: {err}"),
        )
    })??;

    db.set_app_setting(
        OBSIDIAN_VAULT_PATH_SETTING_KEY,
        canon.to_string_lossy().as_ref(),
    )
    .await
    .map_err(|err| {
        AppError::new(
            "VAULT_PERSIST_FAILED",
            format!("Falha ao guardar associação do Vault: {err}"),
        )
    })?;

    Ok(snapshot)
}

/// Removes only the JARVIS association record, leaving the original Vault folder completely untouched.
pub async fn remove_obsidian_vault_association(
    db: &SqliteDatabase,
) -> Result<ObsidianVaultSnapshot, AppError> {
    db.delete_app_setting(OBSIDIAN_VAULT_PATH_SETTING_KEY)
        .await
        .map_err(|err| {
            AppError::new(
                "VAULT_REMOVE_FAILED",
                format!("Falha ao remover associação do Vault: {err}"),
            )
        })?;
    Ok(ObsidianVaultSnapshot::unconfigured())
}

/// Returns `true` when `filename` looks like source code / sandbox artifact rather than a Markdown note.
pub fn obsidian_path_looks_like_code_artifact(filename: &str) -> bool {
    let normalized = filename.trim().replace('\\', "/");
    let stripped = normalized.trim_start_matches('/').to_ascii_lowercase();
    if stripped.is_empty() {
        return false;
    }
    if stripped.starts_with("sandbox_dir/") || stripped.starts_with("sandbox/") {
        return true;
    }
    let leaf = stripped.rsplit('/').next().unwrap_or("");
    let stem_or_leaf = leaf.strip_suffix(".md").unwrap_or(leaf);
    CODE_ARTIFACT_SUFFIXES
        .iter()
        .any(|ext| stem_or_leaf.ends_with(ext))
}

/// Normalizes a relative Markdown note filename and rejects traversal or invalid segments.
pub fn normalize_note_rel_path(filename: &str, ensure_md: bool) -> Result<String, AppError> {
    if filename.contains('\0') {
        return Err(AppError::new(
            "INVALID_NOTE_PATH",
            "Caminho de nota inválido.",
        ));
    }
    let replaced = filename.trim().replace('\\', "/");
    let trimmed = replaced.trim_start_matches('/');
    if trimmed.is_empty() {
        return Err(AppError::new("INVALID_NOTE_PATH", "Nome da nota em falta."));
    }
    if trimmed.contains(':') {
        return Err(AppError::new(
            "VAULT_SECURITY_VIOLATION",
            "Acesso fora da pasta do Obsidian não permitido.",
        ));
    }
    let rel_path = Path::new(trimmed);
    for comp in rel_path.components() {
        if matches!(
            comp,
            Component::ParentDir | Component::RootDir | Component::Prefix(_)
        ) {
            return Err(AppError::new(
                "VAULT_SECURITY_VIOLATION",
                "Acesso fora da pasta do Obsidian não permitido.",
            ));
        }
    }
    let lower = trimmed.to_ascii_lowercase();
    let final_rel = if ensure_md && !lower.ends_with(".md") {
        format!("{trimmed}.md")
    } else {
        trimmed.to_string()
    };
    Ok(final_rel)
}

/// Lists all Markdown notes under `vault_root` (excluding `.obsidian` and `.history`), sorted cleanly.
/// Never follows symlinks or NTFS junctions and verifies canonical containment inside `vault_root`.
pub fn list_notes(vault_root: &Path) -> Result<Vec<String>, AppError> {
    if !vault_root.exists() {
        return Ok(Vec::new());
    }
    let canon_root = dunce::canonicalize(vault_root).map_err(|err| {
        AppError::new(
            "VAULT_CANON_FAILED",
            format!("Failed to canonicalize vault root: {err}"),
        )
    })?;

    let mut notes = Vec::new();
    let mut stack = vec![canon_root.clone()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            if is_symlink_or_junction(&path) {
                continue;
            }
            let Ok(meta) = fs::symlink_metadata(&path) else {
                continue;
            };
            if meta.file_type().is_symlink() {
                continue;
            }
            let name = entry.file_name().to_string_lossy().to_string();
            if meta.is_dir() {
                if name == ".obsidian" || name == ".history" {
                    continue;
                }
                if let Ok(canon_dir) = dunce::canonicalize(&path) {
                    if canon_dir.starts_with(&canon_root) {
                        stack.push(canon_dir);
                    }
                }
            } else if meta.is_file() && name.to_ascii_lowercase().ends_with(".md") {
                if let Ok(canon_file) = dunce::canonicalize(&path) {
                    if canon_file.starts_with(&canon_root) {
                        if let Ok(rel) = canon_file.strip_prefix(&canon_root) {
                            notes.push(rel.to_string_lossy().replace('\\', "/"));
                        }
                    }
                }
            }
        }
    }
    notes.sort();
    Ok(notes)
}

/// Reads a single Markdown note inside `vault_root` matching Python `read_note` semantics.
pub fn read_note_payload(vault_root: &Path, raw_filename: Option<&str>) -> Value {
    let filename = raw_filename.unwrap_or("");
    let content = match normalize_note_rel_path(filename, true) {
        Err(err) => format!("Erro ao ler nota: {}", err.message),
        Ok(rel) => match ensure_confined_existing_file(vault_root, Path::new(&rel)) {
            Err(err) => {
                if err.code == "NOT_FOUND" {
                    format!("Erro: A nota '{filename}' não existe no Obsidian.")
                } else {
                    format!("Erro ao ler nota: {}", err.message)
                }
            }
            Ok(canon) => match read_bounded_bytes(vault_root, &canon, MAX_NOTE_BYTES) {
                Ok(bytes) => String::from_utf8_lossy(&bytes).into_owned(),
                Err(err) => format!("Erro ao ler nota: {}", err.message),
            },
        },
    };
    json!({
        "type": "note_content",
        "filename": raw_filename.map(|s| json!(s)).unwrap_or(Value::Null),
        "content": content,
    })
}

/// Atomically writes a Markdown note inside `vault_root` and returns `[notes_list, note_saved]`.
pub fn save_note_events(
    vault_root: &Path,
    raw_filename: Option<&str>,
    raw_content: Option<&str>,
) -> Vec<Value> {
    let fname_display = raw_filename.map(|s| json!(s)).unwrap_or(Value::Null);
    let save_err = |msg: String| -> Value {
        json!({
            "type": "note_saved",
            "filename": fname_display.clone(),
            "result": msg,
        })
    };

    let result_msg = (|| -> Result<String, String> {
        let Some(fname) = raw_filename.map(str::trim).filter(|s| !s.is_empty()) else {
            return Err("Erro ao escrever nota: filename em falta.".to_string());
        };
        let Some(content) = raw_content else {
            return Err("Erro ao escrever nota: content em falta.".to_string());
        };
        if obsidian_path_looks_like_code_artifact(fname) {
            return Err(
                "Erro ao escrever nota: caminho parece artefacto de codigo/sandbox. \
                 Usa write_file para apps, frontend, backend e ficheiros da sandbox."
                    .to_string(),
            );
        }
        let rel = normalize_note_rel_path(fname, true)
            .map_err(|e| format!("Erro ao escrever nota: {}", e.message))?;
        let target = resolve_confined_path(vault_root, Path::new(&rel))
            .map_err(|e| format!("Erro ao escrever nota: {}", e.message))?;
        atomic_write_string(vault_root, &target, content)
            .map_err(|e| format!("Erro ao escrever nota: {}", e.message))?;
        Ok(format!(
            "Nota '{fname}' guardada com sucesso no Obsidian ({} bytes).",
            content.len()
        ))
    })();

    let msg = match result_msg {
        Ok(m) | Err(m) => m,
    };
    let notes = list_notes(vault_root).unwrap_or_default();
    vec![
        json!({
            "type": "notes_list",
            "notes": notes,
        }),
        save_err(msg),
    ]
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn vault_blocks_traversal_and_code_artifacts_while_supporting_roundtrip() {
        let dir = tempdir().unwrap();
        let vault = resolve_vault_root(dir.path()).unwrap();

        // Artifact rejection
        assert!(obsidian_path_looks_like_code_artifact("backend/server.py"));
        assert!(obsidian_path_looks_like_code_artifact(
            "sandbox/index.html.md"
        ));
        assert!(!obsidian_path_looks_like_code_artifact(
            "00 - Architecture/Rust Core.md"
        ));

        let blocked_save = save_note_events(&vault, Some("../escape.md"), Some("secret"));
        assert!(blocked_save[1]["result"]
            .as_str()
            .unwrap()
            .contains("fora da pasta"));
        assert!(!dir.path().join("escape.md").exists());

        let artifact_save = save_note_events(&vault, Some("app.tsx"), Some("code"));
        assert!(artifact_save[1]["result"]
            .as_str()
            .unwrap()
            .contains("artefacto de codigo"));

        // Valid write + read + list
        let ok_save = save_note_events(
            &vault,
            Some("Concepts/Rust Core"),
            Some("# Rust Core\nContent"),
        );
        assert!(ok_save[1]["result"]
            .as_str()
            .unwrap()
            .contains("guardada com sucesso"));
        assert_eq!(ok_save[0]["notes"], json!(["Concepts/Rust Core.md"]));

        let read = read_note_payload(&vault, Some("Concepts/Rust Core"));
        assert_eq!(read["content"], "# Rust Core\nContent");
    }

    #[tokio::test]
    async fn obsidian_vault_association_lifecycle_persistence_errors_and_readonly_integrity() {
        use sha2::{Digest, Sha256};

        let dir = tempdir().unwrap();
        let db_path = dir.path().join("database.db");
        let db = SqliteDatabase::open(&db_path).unwrap();

        // Prepare Vault A with nested notes + `.obsidian` metadata (never surfaced as notes)
        let vault_a = dir.path().join("PersonalObsidian");
        fs::create_dir_all(vault_a.join(".obsidian")).unwrap();
        fs::create_dir_all(vault_a.join("Projects")).unwrap();
        let note1 = vault_a.join("Welcome.md");
        let note2 = vault_a.join("Projects").join("Roadmap.md");
        let cfg_file = vault_a.join(".obsidian").join("app.json");
        fs::write(&note1, "# Welcome\nOriginal body [[Projects/Roadmap]]").unwrap();
        fs::write(&note2, "# Roadmap\nMilestone 1").unwrap();
        fs::write(&cfg_file, r#"{"vimMode":true}"#).unwrap();

        let hash_of = |p: &Path| -> String {
            let mut h = Sha256::new();
            h.update(fs::read(p).unwrap());
            hex::encode(h.finalize())
        };
        let orig_note1_hash = hash_of(&note1);
        let orig_note2_hash = hash_of(&note2);
        let orig_cfg_hash = hash_of(&cfg_file);

        // Initial state must be unconfigured (empty notes, even before associating)
        let initial = get_obsidian_vault_snapshot(&db).await;
        assert_eq!(initial.status.state, ObsidianVaultConnectionState::Unconfigured);
        assert!(!initial.status.configured);
        assert!(initial.notes.is_empty());

        // 1. Associate Vault A -> lists Markdown notes without copying/modifying Vault A
        let connected = associate_obsidian_vault(&db, &vault_a).await.unwrap();
        assert_eq!(connected.status.state, ObsidianVaultConnectionState::Connected);
        assert!(connected.status.configured);
        assert_eq!(connected.status.vault_name.as_deref(), Some("PersonalObsidian"));
        assert_eq!(connected.status.notes_count, 2);
        assert_eq!(
            connected.notes,
            vec!["Projects/Roadmap.md".to_string(), "Welcome.md".to_string()]
        );
        assert!(!vault_a.join(".history").exists(), "associating must not create .history in vault");
        assert_eq!(hash_of(&note1), orig_note1_hash);
        assert_eq!(hash_of(&note2), orig_note2_hash);
        assert_eq!(hash_of(&cfg_file), orig_cfg_hash);

        // 2. Recover association after full app/DB restart
        drop(db);
        let db_reopened = SqliteDatabase::open(&db_path).unwrap();
        let restored = get_obsidian_vault_snapshot(&db_reopened).await;
        assert_eq!(restored.status.state, ObsidianVaultConnectionState::Connected);
        assert_eq!(restored.status.vault_name.as_deref(), Some("PersonalObsidian"));
        assert_eq!(restored.notes, connected.notes);

        // 3. Confined note reading + traversal blocking
        let resolved_vault = resolve_vault_root(dir.path()).unwrap();
        let read_ok = read_note_payload(&resolved_vault, Some("Projects/Roadmap.md"));
        assert_eq!(read_ok["content"], "# Roadmap\nMilestone 1");

        let outside_secret = dir.path().join("outside_secret.md");
        fs::write(&outside_secret, "TOP SECRET").unwrap();
        let blocked_read = read_note_payload(&resolved_vault, Some("../outside_secret.md"));
        assert!(blocked_read["content"]
            .as_str()
            .unwrap()
            .contains("não permitido"));

        // 4. Switch to an empty Vault B
        let vault_b = dir.path().join("EmptyVault");
        fs::create_dir_all(&vault_b).unwrap();
        let switched_empty = associate_obsidian_vault(&db_reopened, &vault_b).await.unwrap();
        assert_eq!(
            switched_empty.status.state,
            ObsidianVaultConnectionState::Connected
        );
        assert_eq!(switched_empty.status.vault_name.as_deref(), Some("EmptyVault"));
        assert_eq!(switched_empty.status.notes_count, 0);
        assert!(switched_empty.notes.is_empty());

        // 5. Missing/deleted Vault produces explicit Error state (never recreated!)
        fs::remove_dir_all(&vault_b).unwrap();
        let broken = get_obsidian_vault_snapshot(&db_reopened).await;
        assert_eq!(broken.status.state, ObsidianVaultConnectionState::Error);
        assert!(broken.status.configured);
        assert_eq!(broken.status.error_code.as_deref(), Some("VAULT_NOT_FOUND"));
        assert!(!vault_b.exists(), "missing associated vault must never be recreated");
        assert!(
            resolve_vault_root(dir.path()).is_err(),
            "missing configured vault must fail closed without falling back"
        );

        // 6. Attempt invalid association while another vault is configured preserves safety
        assert_eq!(
            associate_obsidian_vault(&db_reopened, &dir.path().join("NonExistentDir"))
                .await
                .unwrap_err()
                .code,
            "VAULT_NOT_FOUND"
        );

        // 7. Re-associate back to Vault A and then remove association cleanly
        let back_to_a = associate_obsidian_vault(&db_reopened, &vault_a).await.unwrap();
        assert_eq!(back_to_a.status.notes_count, 2);

        let removed = remove_obsidian_vault_association(&db_reopened).await.unwrap();
        assert_eq!(removed.status.state, ObsidianVaultConnectionState::Unconfigured);
        assert!(!removed.status.configured);
        assert!(removed.notes.is_empty());
        assert_eq!(hash_of(&note1), orig_note1_hash);
        assert_eq!(hash_of(&note2), orig_note2_hash);
        assert_eq!(hash_of(&cfg_file), orig_cfg_hash);
    }
}
