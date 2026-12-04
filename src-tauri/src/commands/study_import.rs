//! Explicit single-file validation and managed staging for JARVIS Study imports.
//!
//! Security boundary:
//! - Frontend JavaScript NEVER gains broad read access to `Desktop`, `Documents`,
//!   or arbitrary directories, and `_allowed_ingest_roots()` / `path_jail` remain intact.
//! - Native file selection (`study_pick_and_stage_document`) runs the OS file picker
//!   inside Rust for a single user-chosen file and stages a verified copy inside
//!   `<project_root>/data/study/imports/`.
//! - Native Drag & Drop (`study_stage_dropped_document`) only accepts paths genuinely
//!   recorded by Tauri's `WindowEvent::DragDrop(Drop)` on the `main` window.
//! - Every staged file receives an opaque, short-lived, single-use `import_token`
//!   consumed exclusively by `dispatch_client_message` when dispatching
//!   `study_upload_document` to `StudyWorker`.

use std::collections::{HashMap, HashSet};
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime};

use serde::{Deserialize, Serialize};
use serde_json::json;
use tauri::{AppHandle, State, Window};
use tauri_plugin_dialog::{DialogExt, FilePath};
use uuid::Uuid;

use crate::commands::media::RuntimeServices;
use crate::error::AppError;
use crate::logging::{resolve_logs_dir, RotatingFileLogger};
use crate::permissions::path_jail::{
    has_win32_reserved_name, is_blocked_system_path, resolve_confined_path,
    validate_syntactic_path_safety,
};

pub const STAGED_IMPORT_TTL: Duration = Duration::from_secs(30 * 60);
pub const AUTHORIZED_DROP_TTL: Duration = Duration::from_secs(5 * 60);
pub const STALE_IMPORT_FILE_MAX_AGE: Duration = Duration::from_secs(60 * 60);

const MAX_AUTHORIZED_DROPS: usize = 128;
const MAX_ACTIVE_TOKENS: usize = 64;
const MAX_DOC_BYTES: u64 = 100 * 1024 * 1024;
const MAX_MEDIA_BYTES: u64 = 512 * 1024 * 1024;
const HEADER_INSPECT_BYTES: usize = 8192;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StudyPickDialogFilter {
    pub name: String,
    pub extensions: Vec<String>,
}

#[derive(Debug, Clone, Deserialize, Default)]
pub struct StudyPickDocumentOptions {
    pub title: Option<String>,
    pub filters: Option<Vec<StudyPickDialogFilter>>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct StagedStudyImportResponse {
    pub import_token: String,
    pub filename: String,
    pub size_bytes: u64,
    pub source_type: String,
    pub extension: String,
}

#[derive(Debug, Clone)]
pub struct StagedImportEntry {
    pub staged_path: PathBuf,
    pub filename: String,
    pub size_bytes: u64,
    pub source_type: String,
    pub extension: String,
    pub created_at: Instant,
}

#[derive(Debug, Clone)]
struct AuthorizedDropEntry {
    recorded_at: Instant,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct StudyFileSpec {
    source_type: &'static str,
    max_bytes: u64,
}

pub struct StudyImportRegistry {
    project_root: PathBuf,
    log: RotatingFileLogger,
    state: Mutex<ImportRegistryState>,
}

#[derive(Default)]
struct ImportRegistryState {
    authorized_drops: HashMap<String, AuthorizedDropEntry>,
    staged_tokens: HashMap<String, StagedImportEntry>,
}

impl StudyImportRegistry {
    pub fn new(project_root: PathBuf) -> Self {
        let log = RotatingFileLogger::for_stream(&resolve_logs_dir(&project_root), "runtime.log");
        Self {
            project_root,
            log,
            state: Mutex::new(ImportRegistryState::default()),
        }
    }

    pub fn study_dir(&self) -> PathBuf {
        self.project_root.join("data").join("study")
    }

    /// Records file paths delivered directly by the native OS `WindowEvent::DragDrop::Drop` event.
    pub fn record_native_drop(&self, paths: &[PathBuf]) {
        let Ok(mut guard) = self.state.lock() else {
            return;
        };
        let now = Instant::now();
        purge_expired_drops(&mut guard.authorized_drops, now);

        for raw in paths {
            for key in drop_lookup_keys(raw) {
                guard
                    .authorized_drops
                    .insert(key, AuthorizedDropEntry { recorded_at: now });
            }
            if let Ok(meta) = fs::symlink_metadata(raw) {
                if !meta.file_type().is_symlink() && meta.is_file() {
                    if let Ok(canon) = dunce::canonicalize(raw) {
                        for key in drop_lookup_keys(&canon) {
                            guard
                                .authorized_drops
                                .insert(key, AuthorizedDropEntry { recorded_at: now });
                        }
                    }
                }
            }
        }

        if guard.authorized_drops.len() > MAX_AUTHORIZED_DROPS {
            let mut entries: Vec<(String, Instant)> = guard
                .authorized_drops
                .iter()
                .map(|(k, v)| (k.clone(), v.recorded_at))
                .collect();
            entries.sort_by_key(|(_, ts)| *ts);
            let remove_count = entries.len().saturating_sub(MAX_AUTHORIZED_DROPS);
            for (k, _) in entries.into_iter().take(remove_count) {
                guard.authorized_drops.remove(&k);
            }
        }
    }

    /// Verifies that `raw_path` matches a recent native OS Drag & Drop event.
    pub fn verify_and_consume_native_drop(&self, raw_path: &str) -> Result<(), AppError> {
        let trimmed = raw_path.trim();
        let candidate = Path::new(trimmed);
        validate_syntactic_path_safety(trimmed, candidate)?;
        verify_no_symlinks_on_path(candidate)?;

        let mut lookup_keys = drop_lookup_keys(candidate);
        if let Ok(canon) = dunce::canonicalize(candidate) {
            lookup_keys.extend(drop_lookup_keys(&canon));
        }

        let Ok(mut guard) = self.state.lock() else {
            return Err(AppError::new(
                "STUDY_IMPORT_LOCK_FAILED",
                "Estado interno de importação indisponível.",
            ));
        };
        let now = Instant::now();
        purge_expired_drops(&mut guard.authorized_drops, now);

        let matched = lookup_keys
            .iter()
            .any(|key| guard.authorized_drops.contains_key(key));

        if !matched {
            self.log.log_event(
                "study.import_rejected",
                json!({
                    "reason": "drop_not_authorized",
                    "code": "SECURITY_VIOLATION",
                }),
            );
            return Err(AppError::new(
                "SECURITY_VIOLATION",
                format!(
                    "SECURITY_VIOLATION: O caminho '{trimmed}' não corresponde a nenhum ficheiro selecionado nem largado pelo utilizador."
                ),
            ));
        }

        for key in &lookup_keys {
            guard.authorized_drops.remove(key);
        }
        Ok(())
    }

    /// Validates, stages, and mints a single-use `import_token` for `source_path`.
    pub fn stage_authorized_file(
        &self,
        source_path: &Path,
        channel: &str,
    ) -> Result<StagedStudyImportResponse, AppError> {
        let study_dir = self.study_dir();
        let artifact = match stage_validated_study_import_file(source_path, &study_dir) {
            Ok(a) => a,
            Err(err) => {
                self.log.log_event(
                    "study.import_rejected",
                    json!({
                        "channel": channel,
                        "code": err.code,
                        "error": err.message,
                    }),
                );
                return Err(err);
            }
        };

        let token = format!("imp_{}", Uuid::new_v4().simple());
        let response = StagedStudyImportResponse {
            import_token: token.clone(),
            filename: artifact.filename.clone(),
            size_bytes: artifact.size_bytes,
            source_type: artifact.source_type.to_string(),
            extension: artifact.extension.clone(),
        };

        let entry = StagedImportEntry {
            staged_path: artifact.staged_path,
            filename: artifact.filename.clone(),
            size_bytes: artifact.size_bytes,
            source_type: artifact.source_type.to_string(),
            extension: artifact.extension,
            created_at: Instant::now(),
        };

        {
            let Ok(mut guard) = self.state.lock() else {
                let _ = fs::remove_file(&entry.staged_path);
                return Err(AppError::new(
                    "STUDY_IMPORT_LOCK_FAILED",
                    "Estado interno de importação indisponível.",
                ));
            };
            let now = Instant::now();
            purge_expired_tokens(&mut guard.staged_tokens, now);
            if guard.staged_tokens.len() >= MAX_ACTIVE_TOKENS {
                if let Some(oldest_key) = guard
                    .staged_tokens
                    .iter()
                    .min_by_key(|(_, v)| v.created_at)
                    .map(|(k, _)| k.clone())
                {
                    if let Some(removed) = guard.staged_tokens.remove(&oldest_key) {
                        let _ = fs::remove_file(&removed.staged_path);
                    }
                }
            }
            guard.staged_tokens.insert(token.clone(), entry);
        }

        self.log.log_event(
            "study.import_staged",
            json!({
                "channel": channel,
                "filename": response.filename,
                "source_type": response.source_type,
                "size_bytes": response.size_bytes,
            }),
        );

        Ok(response)
    }

    /// Consumes a one-time `import_token`, returning its confined staged file path.
    pub fn consume_staged_token(&self, token: &str) -> Result<StagedImportEntry, AppError> {
        let clean = token.trim();
        if clean.is_empty() {
            return Err(AppError::new(
                "SECURITY_VIOLATION",
                "Token de importação inválido.",
            ));
        }

        let entry = {
            let Ok(mut guard) = self.state.lock() else {
                return Err(AppError::new(
                    "STUDY_IMPORT_LOCK_FAILED",
                    "Estado interno de importação indisponível.",
                ));
            };
            let now = Instant::now();
            purge_expired_tokens(&mut guard.staged_tokens, now);
            guard.staged_tokens.remove(clean)
        };

        let Some(entry) = entry else {
            self.log.log_event(
                "study.import_token_rejected",
                json!({ "reason": "missing_expired_or_replayed" }),
            );
            return Err(AppError::new(
                "SECURITY_VIOLATION",
                "SECURITY_VIOLATION: Token de importação inválido, expirado ou já utilizado.",
            ));
        };

        let imports_root = self.study_dir().join("imports");
        let canon = resolve_confined_path(&imports_root, &entry.staged_path)?;
        let meta = fs::symlink_metadata(&canon).map_err(|err| {
            AppError::new(
                "STUDY_IMPORT_MISSING",
                format!("Ficheiro preparado para importação já não está disponível: {err}"),
            )
        })?;
        if meta.file_type().is_symlink() || !meta.is_file() {
            return Err(AppError::new(
                "SECURITY_VIOLATION",
                "Ficheiro preparado para importação inválido.",
            ));
        }

        self.log.log_event(
            "study.import_dispatched",
            json!({
                "filename": entry.filename,
                "source_type": entry.source_type,
                "size_bytes": entry.size_bytes,
            }),
        );

        Ok(StagedImportEntry {
            staged_path: canon,
            ..entry
        })
    }
}

#[derive(Debug, Clone)]
pub struct StagedFileArtifact {
    pub staged_path: PathBuf,
    pub filename: String,
    pub size_bytes: u64,
    pub source_type: &'static str,
    pub extension: String,
}

/// Pure, standalone single-file validator + confined stager into `<study_dir>/imports/`.
pub fn stage_validated_study_import_file(
    source: &Path,
    study_dir: &Path,
) -> Result<StagedFileArtifact, AppError> {
    let raw_str = source.to_string_lossy();
    validate_syntactic_path_safety(&raw_str, source)?;
    if !source.is_absolute() {
        return Err(AppError::new(
            "SECURITY_VIOLATION",
            "SECURITY_VIOLATION: O ficheiro selecionado tem de usar um caminho absoluto.",
        ));
    }

    // Check target and every ancestor path segment for symlinks BEFORE canonicalization.
    verify_no_symlinks_on_path(source)?;

    let raw_meta = fs::symlink_metadata(source).map_err(|err| {
        AppError::new(
            "STUDY_FILE_NOT_FOUND",
            format!("Ficheiro de estudo não encontrado ou inacessível: {err}"),
        )
    })?;
    if raw_meta.file_type().is_symlink() {
        return Err(AppError::new(
            "SECURITY_VIOLATION",
            "SECURITY_VIOLATION: Atalhos simbólicos (symlinks) não são permitidos na importação.",
        ));
    }
    if !raw_meta.is_file() {
        return Err(AppError::new(
            "INVALID_STUDY_FILE",
            "O item selecionado não é um ficheiro regular.",
        ));
    }

    let canon = dunce::canonicalize(source).map_err(|err| {
        AppError::new(
            "STUDY_FILE_NOT_FOUND",
            format!("Falha ao resolver o caminho do ficheiro: {err}"),
        )
    })?;
    let canon_meta = fs::symlink_metadata(&canon).map_err(|err| {
        AppError::new(
            "STUDY_FILE_NOT_FOUND",
            format!("Falha ao inspecionar ficheiro canónico: {err}"),
        )
    })?;
    if canon_meta.file_type().is_symlink() || !canon_meta.is_file() {
        return Err(AppError::new(
            "SECURITY_VIOLATION",
            "SECURITY_VIOLATION: Ficheiro inválido após resolução canónica.",
        ));
    }
    if is_blocked_system_path(&canon) {
        return Err(AppError::new(
            "SECURITY_VIOLATION",
            "SECURITY_VIOLATION: Acesso bloqueado a diretórios protegidos do sistema operativo.",
        ));
    }

    let safe_name = sanitize_study_filename(&canon)?;
    let ext = Path::new(&safe_name)
        .extension()
        .and_then(|e| e.to_str())
        .map(|s| s.to_ascii_lowercase())
        .ok_or_else(|| {
            AppError::new(
                "INVALID_FILE_TYPE",
                format!("Extensão de ficheiro em falta para '{}'.", safe_name),
            )
        })?;
    let spec = classify_study_extension(&ext).ok_or_else(|| {
        AppError::new(
            "INVALID_FILE_TYPE",
            format!(
                "Formato '.{ext}' não suportado no Study. Formatos suportados: PDF, DOCX, PPTX, TXT, MD, imagens, áudio e vídeo."
            ),
        )
    })?;

    let size_bytes = canon_meta.len();
    if size_bytes == 0 {
        return Err(AppError::new(
            "INVALID_STUDY_FILE",
            format!("O ficheiro '{}' está vazio (0 bytes).", safe_name),
        ));
    }
    if size_bytes > spec.max_bytes {
        let max_mb = spec.max_bytes / (1024 * 1024);
        return Err(AppError::new(
            "FILE_TOO_LARGE",
            format!(
                "O ficheiro '{}' excede o limite máximo autorizado ({} MB).",
                safe_name, max_mb
            ),
        ));
    }

    let mut reader = File::open(&canon).map_err(|err| {
        AppError::new(
            "STUDY_READ_FAILED",
            format!("Não foi possível abrir '{}' para leitura: {err}", safe_name),
        )
    })?;
    let mut header = vec![0u8; HEADER_INSPECT_BYTES];
    let n = reader.read(&mut header).map_err(|err| {
        AppError::new(
            "STUDY_READ_FAILED",
            format!("Erro ao ler cabeçalho de '{}': {err}", safe_name),
        )
    })?;
    header.truncate(n);
    validate_magic_signature(&header, &ext, &safe_name, size_bytes as usize)?;

    // Ensure confined imports directory exists and is not a symlink.
    fs::create_dir_all(study_dir).map_err(|err| {
        AppError::new(
            "STUDY_STORAGE_INIT_FAILED",
            format!("Falha ao preparar armazenamento Study: {err}"),
        )
    })?;
    let imports_dir = study_dir.join("imports");
    if imports_dir.exists() {
        if fs::symlink_metadata(&imports_dir)
            .map(|m| m.file_type().is_symlink() || !m.is_dir())
            .unwrap_or(true)
        {
            return Err(AppError::new(
                "SECURITY_VIOLATION",
                "Diretoria interna `data/study/imports` inválida.",
            ));
        }
    } else {
        fs::create_dir_all(&imports_dir).map_err(|err| {
            AppError::new(
                "STUDY_STORAGE_INIT_FAILED",
                format!("Falha ao criar `data/study/imports`: {err}"),
            )
        })?;
    }

    let stage_id = Uuid::new_v4().simple().to_string();
    let staged_name = format!("{}_{}", &stage_id[..12], safe_name);
    let staged_target = resolve_confined_path(&imports_dir, Path::new(&staged_name))?;
    let part_path = staged_target.with_extension(format!("{ext}.part"));

    // Stream remaining bytes (reusing header bytes already read) with strict max_bytes guard.
    let copy_result: Result<u64, AppError> = (|| {
        let mut out = OpenOptions::new()
            .create_new(true)
            .write(true)
            .open(&part_path)
            .map_err(|err| {
                AppError::new(
                    "STUDY_STAGING_WRITE_FAILED",
                    format!("Falha ao criar cópia interna temporária: {err}"),
                )
            })?;
        out.write_all(&header).map_err(|err| {
            AppError::new(
                "STUDY_STAGING_WRITE_FAILED",
                format!("Falha ao gravar cabeçalho staged: {err}"),
            )
        })?;
        let mut total_written = header.len() as u64;
        let mut limited = reader.take((spec.max_bytes - total_written).saturating_add(1));
        let mut buf = [0u8; 64 * 1024];
        loop {
            let read_len = limited.read(&mut buf).map_err(|err| {
                AppError::new(
                    "STUDY_READ_FAILED",
                    format!("Falha ao copiar conteúdo de '{}': {err}", safe_name),
                )
            })?;
            if read_len == 0 {
                break;
            }
            total_written = total_written.saturating_add(read_len as u64);
            if total_written > spec.max_bytes {
                return Err(AppError::new(
                    "FILE_TOO_LARGE",
                    format!("O ficheiro '{}' excede o tamanho máximo durante a cópia.", safe_name),
                ));
            }
            out.write_all(&buf[..read_len]).map_err(|err| {
                AppError::new(
                    "STUDY_STAGING_WRITE_FAILED",
                    format!("Falha ao escrever ficheiro staged: {err}"),
                )
            })?;
        }
        out.flush().map_err(|err| {
            AppError::new(
                "STUDY_STAGING_WRITE_FAILED",
                format!("Falha ao sincronizar ficheiro staged: {err}"),
            )
        })?;
        drop(out);
        fs::rename(&part_path, &staged_target).map_err(|err| {
            AppError::new(
                "STUDY_STAGING_WRITE_FAILED",
                format!("Falha ao finalizar staging do ficheiro: {err}"),
            )
        })?;
        Ok(total_written)
    })();

    let final_size = match copy_result {
        Ok(sz) => sz,
        Err(err) => {
            let _ = fs::remove_file(&part_path);
            let _ = fs::remove_file(&staged_target);
            return Err(err);
        }
    };

    Ok(StagedFileArtifact {
        staged_path: staged_target,
        filename: safe_name,
        size_bytes: final_size,
        source_type: spec.source_type,
        extension: ext,
    })
}

/// Purges stale abandoned files in `<project_root>/data/study/imports/` older than `max_age`.
pub fn cleanup_stale_staged_imports(project_root: &Path, max_age: Duration) -> usize {
    let imports_dir = project_root.join("data").join("study").join("imports");
    let Ok(dir_meta) = fs::symlink_metadata(&imports_dir) else {
        return 0;
    };
    if dir_meta.file_type().is_symlink() || !dir_meta.is_dir() {
        return 0;
    }
    let now = SystemTime::now();
    let mut removed = 0usize;
    if let Ok(entries) = fs::read_dir(&imports_dir) {
        for entry in entries.flatten() {
            let path = entry.path();
            let Ok(meta) = fs::symlink_metadata(&path) else {
                continue;
            };
            if meta.file_type().is_symlink() || !meta.is_file() {
                continue;
            }
            let age_ok = meta
                .modified()
                .ok()
                .and_then(|m| now.duration_since(m).ok())
                .map(|age| age >= max_age)
                .unwrap_or(false);
            if age_ok && fs::remove_file(&path).is_ok() {
                removed += 1;
            }
        }
    }
    removed
}

/// Validates that an un-tokenized `study_upload_document` `file_path` resides strictly within
/// JARVIS OS managed internal directories (`data/study`, `workspace`, `sandbox_dir`, `data`).
pub fn verify_internal_study_ingest_path(
    project_root: &Path,
    raw_file_path: &str,
) -> Result<PathBuf, AppError> {
    let trimmed = raw_file_path.trim();
    let cand = Path::new(trimmed);
    validate_syntactic_path_safety(trimmed, cand)?;
    verify_no_symlinks_on_path(cand)?;

    let allowed_roots = [
        project_root.join("data").join("study"),
        project_root.join("workspace"),
        project_root.join("sandbox_dir"),
        project_root.join("data"),
    ];
    let probe = if cand.is_absolute() {
        cand.to_path_buf()
    } else {
        project_root.join(cand)
    };

    for root in &allowed_roots {
        if let Ok(confined) = resolve_confined_path(root, &probe) {
            if let Ok(meta) = fs::symlink_metadata(&confined) {
                if !meta.file_type().is_symlink() && meta.is_file() {
                    return Ok(confined);
                }
            }
        }
    }

    Err(AppError::new(
        "SECURITY_VIOLATION",
        format!(
            "SECURITY_VIOLATION: Caminho '{}' fora das pastas autorizadas para importação.",
            raw_file_path
        ),
    ))
}

#[tauri::command]
pub async fn study_pick_and_stage_document(
    app: AppHandle,
    window: Window,
    services: State<'_, RuntimeServices>,
    options: Option<StudyPickDocumentOptions>,
) -> Result<Option<StagedStudyImportResponse>, AppError> {
    if window.label() != "main" {
        return Err(AppError::new(
            "SECURITY_VIOLATION",
            "Operação bloqueada fora da janela principal do JARVIS OS.",
        ));
    }

    let opts = options.unwrap_or_default();
    let mut builder = app.dialog().file();
    if let Some(title) = opts.title.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        builder = builder.set_title(title);
    }
    if let Some(filters) = opts.filters {
        for f in filters {
            if !f.extensions.is_empty() {
                let ext_refs: Vec<&str> = f.extensions.iter().map(String::as_str).collect();
                builder = builder.add_filter(f.name, &ext_refs);
            }
        }
    }

    let (tx, rx) = tokio::sync::oneshot::channel::<Option<FilePath>>();
    builder.pick_file(move |selected| {
        let _ = tx.send(selected);
    });

    let picked = rx.await.map_err(|_| {
        AppError::new(
            "DIALOG_INTERRUPTED",
            "A caixa de diálogo nativa de ficheiros foi interrompida.",
        )
    })?;

    let Some(file_path) = picked else {
        return Ok(None);
    };
    let os_path = file_path.into_path().map_err(|err| {
        AppError::new(
            "INVALID_STUDY_FILE",
            format!("O seletor devolveu uma referência sem caminho de ficheiro local: {err}"),
        )
    })?;

    let imports = std::sync::Arc::clone(&services.study_imports);
    let staged = tokio::task::spawn_blocking(move || {
        imports.stage_authorized_file(&os_path, "native_dialog")
    })
    .await
    .map_err(|err| {
        AppError::new(
            "STUDY_IMPORT_TASK_FAILED",
            format!("Falha ao preparar importação do ficheiro: {err}"),
        )
    })??;

    Ok(Some(staged))
}

#[tauri::command]
pub async fn study_stage_dropped_document(
    window: Window,
    services: State<'_, RuntimeServices>,
    path: String,
) -> Result<StagedStudyImportResponse, AppError> {
    if window.label() != "main" {
        return Err(AppError::new(
            "SECURITY_VIOLATION",
            "Operação bloqueada fora da janela principal do JARVIS OS.",
        ));
    }
    services.study_imports.verify_and_consume_native_drop(&path)?;

    let imports = std::sync::Arc::clone(&services.study_imports);
    let os_path = PathBuf::from(path);
    tokio::task::spawn_blocking(move || imports.stage_authorized_file(&os_path, "drag_drop"))
        .await
        .map_err(|err| {
            AppError::new(
                "STUDY_IMPORT_TASK_FAILED",
                format!("Falha ao preparar ficheiro largado: {err}"),
            )
        })?
}

fn verify_no_symlinks_on_path(path: &Path) -> Result<(), AppError> {
    let mut cursor = PathBuf::new();
    for comp in path.components() {
        match comp {
            Component::Prefix(p) => cursor.push(p.as_os_str()),
            Component::RootDir => cursor.push(comp.as_os_str()),
            Component::Normal(seg) => {
                cursor.push(seg);
                match fs::symlink_metadata(&cursor) {
                    Ok(meta) => {
                        if meta.file_type().is_symlink() {
                            return Err(AppError::new(
                                "SECURITY_VIOLATION",
                                format!(
                                    "SECURITY_VIOLATION: Componente '{}' é um symlink/junction bloqueado.",
                                    cursor.display()
                                ),
                            ));
                        }
                    }
                    Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
                        return Err(AppError::new(
                            "STUDY_FILE_NOT_FOUND",
                            format!("Caminho inexistente: '{}'.", cursor.display()),
                        ));
                    }
                    Err(err) => {
                        return Err(AppError::new(
                            "STUDY_READ_FAILED",
                            format!("Erro ao validar componente '{}': {err}", cursor.display()),
                        ));
                    }
                }
            }
            Component::CurDir | Component::ParentDir => {
                return Err(AppError::new(
                    "SECURITY_VIOLATION",
                    "SECURITY_VIOLATION: Travessia de diretório inválida no caminho.",
                ));
            }
        }
    }
    Ok(())
}

fn sanitize_study_filename(path: &Path) -> Result<String, AppError> {
    let raw_name = path
        .file_name()
        .and_then(|s| s.to_str())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| {
            AppError::new("INVALID_STUDY_FILE", "Nome do ficheiro selecionado inválido.")
        })?;

    let cleaned: String = raw_name
        .chars()
        .filter(|&c| c >= ' ' && c != '\x7f' && !matches!(c, '/' | '\\' | ':' | '*' | '?' | '"' | '<' | '>' | '|'))
        .collect();
    let trimmed = cleaned.trim().to_string();
    if trimmed.is_empty() || trimmed == "." || trimmed == ".." {
        return Err(AppError::new(
            "INVALID_STUDY_FILE",
            "Nome do ficheiro selecionado é inválido após sanitização.",
        ));
    }
    if has_win32_reserved_name(Path::new(&trimmed)) {
        return Err(AppError::new(
            "SECURITY_VIOLATION",
            format!("SECURITY_VIOLATION: Nome reservado do sistema não permitido ('{trimmed}')."),
        ));
    }
    if trimmed.len() > 180 {
        return Err(AppError::new(
            "INVALID_STUDY_FILE",
            "Nome do ficheiro excede o limite de 180 caracteres.",
        ));
    }
    Ok(trimmed)
}

fn classify_study_extension(ext: &str) -> Option<StudyFileSpec> {
    match ext {
        "pdf" => Some(StudyFileSpec { source_type: "PDF", max_bytes: MAX_DOC_BYTES }),
        "docx" => Some(StudyFileSpec { source_type: "DOCX", max_bytes: MAX_DOC_BYTES }),
        "pptx" | "ppt" => Some(StudyFileSpec { source_type: "PPTX", max_bytes: MAX_DOC_BYTES }),
        "txt" | "text" => Some(StudyFileSpec { source_type: "TXT", max_bytes: MAX_DOC_BYTES }),
        "md" | "markdown" => Some(StudyFileSpec { source_type: "MARKDOWN", max_bytes: MAX_DOC_BYTES }),
        "png" | "jpg" | "jpeg" | "webp" => {
            Some(StudyFileSpec { source_type: "IMAGE", max_bytes: MAX_DOC_BYTES })
        }
        "mp3" | "wav" | "m4a" | "ogg" | "flac" | "aac" | "wma" => {
            Some(StudyFileSpec { source_type: "AUDIO", max_bytes: MAX_MEDIA_BYTES })
        }
        "mp4" | "webm" | "mkv" | "mov" | "avi" | "wmv" | "m4v" => {
            Some(StudyFileSpec { source_type: "VIDEO", max_bytes: MAX_MEDIA_BYTES })
        }
        _ => None,
    }
}

fn validate_magic_signature(
    header: &[u8],
    ext: &str,
    filename: &str,
    observed_prefix_cap: usize,
) -> Result<(), AppError> {
    if header.starts_with(b"MZ") || header.starts_with(b"\x7fELF") {
        return Err(AppError::new(
            "INVALID_FILE_TYPE",
            format!(
                "O ficheiro '{}' tem assinatura executável incompatível com o formato '.{ext}'.",
                filename
            ),
        ));
    }

    let ok = match ext {
        "pdf" => {
            let probe_len = header.len().min(1024);
            header[..probe_len].windows(5).any(|w| w == b"%PDF-")
        }
        "docx" | "pptx" => header.starts_with(b"PK\x03\x04") || header.starts_with(b"PK\x05\x06"),
        "ppt" => header.starts_with(b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"),
        "png" => header.starts_with(b"\x89PNG\r\n\x1a\n"),
        "jpg" | "jpeg" => header.len() >= 3 && header[0] == 0xFF && header[1] == 0xD8 && header[2] == 0xFF,
        "webp" => header.len() >= 12 && &header[..4] == b"RIFF" && &header[8..12] == b"WEBP",
        "wav" => header.len() >= 12 && &header[..4] == b"RIFF" && &header[8..12] == b"WAVE",
        "avi" => header.len() >= 12 && &header[..4] == b"RIFF" && &header[8..12] == b"AVI ",
        "ogg" => header.starts_with(b"OggS"),
        "flac" => header.starts_with(b"fLaC"),
        "mp3" => {
            header.starts_with(b"ID3")
                || (header.len() >= 2 && header[0] == 0xFF && (header[1] & 0xE0) == 0xE0)
        }
        "aac" => {
            header.starts_with(b"ID3")
                || (header.len() >= 2 && header[0] == 0xFF && (header[1] & 0xF0) == 0xF0)
        }
        "mp4" | "m4v" | "m4a" | "mov" => {
            header.len() >= 12
                && (header[4..8] == *b"ftyp"
                    || header[4..8] == *b"moov"
                    || header[4..8] == *b"mdat"
                    || header[4..8] == *b"free"
                    || header[4..8] == *b"wide")
        }
        "webm" | "mkv" => header.starts_with(&[0x1A, 0x45, 0xDF, 0xA3]),
        "wma" | "wmv" => header.starts_with(&[0x30, 0x26, 0xB2, 0x75, 0x8E, 0x66, 0xCF, 0x11]),
        "txt" | "text" | "md" | "markdown" => {
            if header.contains(&0) {
                false
            } else {
                match std::str::from_utf8(header) {
                    Ok(_) => true,
                    Err(e) => e.error_len().is_none() && observed_prefix_cap >= HEADER_INSPECT_BYTES,
                }
            }
        }
        _ => false,
    };

    if !ok {
        return Err(AppError::new(
            "INVALID_FILE_TYPE",
            format!(
                "O conteúdo de '{}' não corresponde a um ficheiro '.{ext}' válido.",
                filename
            ),
        ));
    }
    Ok(())
}

fn drop_lookup_keys(path: &Path) -> HashSet<String> {
    let mut keys = HashSet::new();
    let normalized = path
        .to_string_lossy()
        .trim()
        .replace('/', "\\")
        .trim_end_matches('\\')
        .to_string();
    if !normalized.is_empty() {
        keys.insert(normalized.clone());
        #[cfg(windows)]
        {
            keys.insert(normalized.to_ascii_lowercase());
        }
    }
    keys
}

fn purge_expired_drops(map: &mut HashMap<String, AuthorizedDropEntry>, now: Instant) {
    map.retain(|_, v| now.duration_since(v.recorded_at) <= AUTHORIZED_DROP_TTL);
}

fn purge_expired_tokens(map: &mut HashMap<String, StagedImportEntry>, now: Instant) {
    let expired: Vec<String> = map
        .iter()
        .filter(|(_, v)| now.duration_since(v.created_at) > STAGED_IMPORT_TTL)
        .map(|(k, _)| k.clone())
        .collect();
    for key in expired {
        if let Some(entry) = map.remove(&key) {
            let _ = fs::remove_file(&entry.staged_path);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn stages_external_pdf_with_spaces_and_accents_into_internal_study_imports() {
        let project_dir = tempdir().unwrap();
        let desktop_sim = tempdir().unwrap();
        let nested_dir = desktop_sim
            .path()
            .join("mestrado 2 ano")
            .join("Investigação")
            .join("2 artigo");
        fs::create_dir_all(&nested_dir).unwrap();
        let pdf_path = nested_dir.join("IT Consumerization.pdf");
        let pdf_bytes = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n";
        fs::write(&pdf_path, pdf_bytes).unwrap();

        let registry = StudyImportRegistry::new(project_dir.path().to_path_buf());
        let staged = registry
            .stage_authorized_file(&pdf_path, "native_dialog")
            .expect("valid external PDF should stage cleanly into Study imports");

        assert_eq!(staged.filename, "IT Consumerization.pdf");
        assert_eq!(staged.source_type, "PDF");
        assert_eq!(staged.extension, "pdf");
        assert_eq!(staged.size_bytes, pdf_bytes.len() as u64);
        assert!(staged.import_token.starts_with("imp_"));

        let consumed = registry
            .consume_staged_token(&staged.import_token)
            .expect("first token consumption must succeed");
        assert!(consumed.staged_path.starts_with(
            dunce::canonicalize(project_dir.path().join("data").join("study").join("imports")).unwrap()
        ));
        assert_eq!(fs::read(&consumed.staged_path).unwrap(), pdf_bytes);

        // Token replay must fail closed with SECURITY_VIOLATION
        let replay_err = registry
            .consume_staged_token(&staged.import_token)
            .expect_err("replayed import_token must fail");
        assert_eq!(replay_err.code, "SECURITY_VIOLATION");

        // Arbitrary un-staged Desktop path must STILL fail internal ingest verification
        let un_staged_err = verify_internal_study_ingest_path(
            project_dir.path(),
            &pdf_path.to_string_lossy(),
        )
        .expect_err("arbitrary external path without token must still raise SECURITY_VIOLATION");
        assert_eq!(un_staged_err.code, "SECURITY_VIOLATION");
    }

    #[test]
    fn drag_drop_requires_native_drop_registration_and_rejects_unregistered_paths() {
        let project_dir = tempdir().unwrap();
        let ext_dir = tempdir().unwrap();
        let doc_a = ext_dir.path().join("Dropped.pdf");
        let doc_b = ext_dir.path().join("SecretOther.pdf");
        fs::write(&doc_a, b"%PDF-1.7\n%%EOF\n").unwrap();
        fs::write(&doc_b, b"%PDF-1.7\n%%EOF\n").unwrap();

        let registry = StudyImportRegistry::new(project_dir.path().to_path_buf());
        registry.record_native_drop(std::slice::from_ref(&doc_a));

        // Unregistered file fails closed with SECURITY_VIOLATION
        let err = registry
            .verify_and_consume_native_drop(&doc_b.to_string_lossy())
            .expect_err("unregistered path must be denied");
        assert_eq!(err.code, "SECURITY_VIOLATION");

        // Registered native drop passes once, then cannot be replayed
        registry
            .verify_and_consume_native_drop(&doc_a.to_string_lossy())
            .expect("registered drop should pass");
        let replay = registry
            .verify_and_consume_native_drop(&doc_a.to_string_lossy())
            .expect_err("drop authorization must be single-use");
        assert_eq!(replay.code, "SECURITY_VIOLATION");
    }

    #[test]
    fn rejects_invalid_extensions_fake_pdf_traversal_empty_and_reserved_names() {
        let project_dir = tempdir().unwrap();
        let ext_dir = tempdir().unwrap();
        let study_dir = project_dir.path().join("data").join("study");

        // Executable masquerading as PDF (MZ header)
        let fake_pdf = ext_dir.path().join("malware.pdf");
        fs::write(&fake_pdf, b"MZ\x90\x00ThisIsAnExecutableNotAPdf").unwrap();
        let fake_err = stage_validated_study_import_file(&fake_pdf, &study_dir)
            .expect_err("MZ disguised as .pdf must be rejected");
        assert_eq!(fake_err.code, "INVALID_FILE_TYPE");

        // Unsupported extension
        let exe_path = ext_dir.path().join("script.ps1");
        fs::write(&exe_path, b"Write-Host 'hi'").unwrap();
        let ext_err = stage_validated_study_import_file(&exe_path, &study_dir)
            .expect_err(".ps1 must be rejected");
        assert_eq!(ext_err.code, "INVALID_FILE_TYPE");

        // Empty file
        let empty_pdf = ext_dir.path().join("empty.pdf");
        fs::write(&empty_pdf, b"").unwrap();
        let empty_err = stage_validated_study_import_file(&empty_pdf, &study_dir)
            .expect_err("0-byte file must be rejected");
        assert_eq!(empty_err.code, "INVALID_STUDY_FILE");

        // Path traversal / relative path / directory
        let trav = PathBuf::from("../outside.pdf");
        assert!(stage_validated_study_import_file(&trav, &study_dir).is_err());
        assert!(stage_validated_study_import_file(ext_dir.path(), &study_dir).is_err());

        // Binary nulls in .txt
        let bin_txt = ext_dir.path().join("notes.txt");
        fs::write(&bin_txt, b"hello\x00world").unwrap();
        assert_eq!(
            stage_validated_study_import_file(&bin_txt, &study_dir)
                .unwrap_err()
                .code,
            "INVALID_FILE_TYPE"
        );
    }

    #[test]
    fn validates_and_stages_docx_png_and_utf8_markdown() {
        let project_dir = tempdir().unwrap();
        let ext_dir = tempdir().unwrap();
        let study_dir = project_dir.path().join("data").join("study");

        let docx = ext_dir.path().join("Aula_01.docx");
        fs::write(&docx, b"PK\x03\x04dummy-ooxml-content").unwrap();
        assert_eq!(
            stage_validated_study_import_file(&docx, &study_dir)
                .unwrap()
                .source_type,
            "DOCX"
        );

        let png = ext_dir.path().join("diagram.png");
        fs::write(&png, b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR").unwrap();
        assert_eq!(
            stage_validated_study_import_file(&png, &study_dir)
                .unwrap()
                .source_type,
            "IMAGE"
        );

        let md = ext_dir.path().join("Resumo_Revisão.md");
        fs::write(&md, "# Revisão\nConteúdo de mestrado em português.\n".as_bytes()).unwrap();
        assert_eq!(
            stage_validated_study_import_file(&md, &study_dir)
                .unwrap()
                .source_type,
            "MARKDOWN"
        );
    }

    #[test]
    fn cleanup_stale_staged_imports_only_removes_aged_files() {
        let dir = tempdir().unwrap();
        let imports = dir.path().join("data").join("study").join("imports");
        fs::create_dir_all(&imports).unwrap();
        let fresh = imports.join("fresh.pdf");
        fs::write(&fresh, b"%PDF-1.4").unwrap();
        assert_eq!(cleanup_stale_staged_imports(dir.path(), Duration::from_secs(3600)), 0);
        assert!(fresh.exists());
        assert_eq!(cleanup_stale_staged_imports(dir.path(), Duration::ZERO), 1);
        assert!(!fresh.exists());
    }
}
