use std::fs;
use std::path::{Component, Path, PathBuf};

use crate::error::AppError;

const WIN32_RESERVED_NAMES: &[&str] = &[
    "con", "prn", "aux", "nul", "com1", "com2", "com3", "com4", "com5", "com6", "com7", "com8",
    "com9", "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7", "lpt8", "lpt9",
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ValidatedOpenTarget {
    Url(String),
    LocalPath(PathBuf),
}

/// Separation between mutable user/runtime state (`data_root`, e.g. `%LOCALAPPDATA%\JarvisOS`)
/// and immutable application resources (`resource_root`, e.g. `%ProgramFiles%\JARVIS OS`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AppPaths {
    pub data_root: PathBuf,
    pub resource_root: PathBuf,
    pub is_packaged: bool,
}

fn looks_like_project_root(dir: &Path) -> bool {
    dir.join("package.json").is_file()
        && (dir.join("src-tauri").is_dir() || dir.join("workers").join("worker_boot.py").is_file())
}

fn looks_like_resource_root(dir: &Path) -> bool {
    dir.join("workers").join("worker_boot.py").is_file()
        || dir
            .join("_up_")
            .join("workers")
            .join("worker_boot.py")
            .is_file()
}

fn normalize_or_create_dir(path: &Path, create: bool) -> PathBuf {
    if create {
        let _ = fs::create_dir_all(path);
    }
    dunce::canonicalize(path).unwrap_or_else(|_| path.to_path_buf())
}

/// Ensures standard writable subdirectories exist under `data_root`.
pub fn ensure_writable_data_subdirs(data_root: &Path) {
    let _ = fs::create_dir_all(data_root.join("data").join("study"));
    let _ = fs::create_dir_all(data_root.join("data").join("sentinel"));
    let _ = fs::create_dir_all(data_root.join("obsidian_vault"));
    let _ = fs::create_dir_all(data_root.join("workspace"));
    let _ = fs::create_dir_all(data_root.join(".jarvis"));
}

/// Detects whether the current executable is running directly inside a developer repository checkout.
/// Release builds intentionally ignore compile-time `CARGO_MANIFEST_DIR` so installed MSI/NSIS
/// binaries never resolve back to the build machine's checkout directory.
pub fn detect_dev_checkout_root() -> Option<PathBuf> {
    if let Ok(exe) = std::env::current_exe() {
        for ancestor in exe.ancestors() {
            if looks_like_project_root(ancestor) {
                if let Ok(canon) = dunce::canonicalize(ancestor) {
                    return Some(canon);
                }
            }
        }
    }

    #[cfg(debug_assertions)]
    if let Some(manifest_dir) = option_env!("CARGO_MANIFEST_DIR") {
        if let Some(parent) = Path::new(manifest_dir).parent() {
            if looks_like_project_root(parent) {
                if let Ok(canon) = dunce::canonicalize(parent) {
                    return Some(canon);
                }
            }
        }
    }

    None
}

/// Pure, deterministic resolver for `data_root` vs `resource_root` across dev, CI override,
/// and installed Windows MSI/NSIS desktop environments.
pub fn resolve_app_paths_with_overrides(
    explicit_project_root: Option<&Path>,
    explicit_data_dir: Option<&Path>,
    explicit_resource_dir: Option<&Path>,
    dev_checkout_root: Option<&Path>,
    resource_dir_hint: Option<&Path>,
    local_app_data_base: Option<&Path>,
) -> AppPaths {
    let resolve_resource = |fallback: &Path| -> PathBuf {
        if let Some(exp_res) = explicit_resource_dir {
            if exp_res.is_dir() {
                return normalize_or_create_dir(exp_res, false);
            }
        }
        if let Some(hint) = resource_dir_hint {
            if hint.is_dir() && (looks_like_resource_root(hint) || dev_checkout_root.is_none()) {
                let candidate = if hint
                    .join("_up_")
                    .join("workers")
                    .join("worker_boot.py")
                    .is_file()
                {
                    hint.join("_up_")
                } else {
                    hint.to_path_buf()
                };
                return normalize_or_create_dir(&candidate, false);
            }
        }
        if looks_like_resource_root(fallback) {
            return normalize_or_create_dir(fallback, false);
        }
        if let Some(dev) = dev_checkout_root {
            if dev.is_dir() {
                return normalize_or_create_dir(dev, false);
            }
        }
        normalize_or_create_dir(fallback, false)
    };

    // 1. Explicit `JARVIS_PROJECT_ROOT` override (used by dev scripts and CI smoke tests).
    if let Some(proj) = explicit_project_root {
        let proj_norm = normalize_or_create_dir(proj, true);
        let data_root = match explicit_data_dir {
            Some(d) => normalize_or_create_dir(d, true),
            None => proj_norm.clone(),
        };
        let resource_root = resolve_resource(&proj_norm);
        return AppPaths {
            data_root,
            resource_root,
            is_packaged: false,
        };
    }

    // 2. Explicit `JARVIS_DATA_DIR` override without `JARVIS_PROJECT_ROOT` (packaged data override).
    if let Some(data_dir) = explicit_data_dir {
        let data_root = normalize_or_create_dir(data_dir, true);
        ensure_writable_data_subdirs(&data_root);
        let fallback_res = resource_dir_hint
            .or(dev_checkout_root)
            .unwrap_or(data_root.as_path());
        let resource_root = resolve_resource(fallback_res);
        return AppPaths {
            data_root,
            resource_root,
            is_packaged: true,
        };
    }

    // 3. Running inside a developer checkout (`package.json` + `src-tauri/` in exe ancestors).
    if let Some(dev_root) = dev_checkout_root {
        let canon_dev = normalize_or_create_dir(dev_root, false);
        let resource_root = match explicit_resource_dir {
            Some(r) if r.is_dir() => normalize_or_create_dir(r, false),
            _ => canon_dev.clone(),
        };
        return AppPaths {
            data_root: canon_dev,
            resource_root,
            is_packaged: false,
        };
    }

    // 4. Packaged installed desktop mode (MSI / NSIS): writable state lives in `%LOCALAPPDATA%\JarvisOS`.
    let raw_data_root = if let Some(local_base) = local_app_data_base {
        local_base.join("JarvisOS")
    } else if let Some(hint) = resource_dir_hint {
        hint.to_path_buf()
    } else {
        std::env::temp_dir().join("JarvisOS")
    };
    let data_root = normalize_or_create_dir(&raw_data_root, true);
    ensure_writable_data_subdirs(&data_root);

    let exe_dir_buf = std::env::current_exe()
        .ok()
        .and_then(|e| e.parent().map(|p| p.to_path_buf()));
    let fallback_res = resource_dir_hint
        .or(exe_dir_buf.as_deref())
        .unwrap_or(data_root.as_path());
    let resource_root = resolve_resource(fallback_res);

    AppPaths {
        data_root,
        resource_root,
        is_packaged: true,
    }
}

fn non_empty_env_path(var_name: &str) -> Option<PathBuf> {
    std::env::var_os(var_name)
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
}

/// Resolves application `data_root` and `resource_root` using environment overrides,
/// Tauri path hints (`resource_dir`, `app_local_data_dir`), and `%LOCALAPPDATA%\JarvisOS`.
pub fn resolve_app_paths(
    resource_dir_hint: Option<&Path>,
    app_local_data_hint: Option<&Path>,
) -> AppPaths {
    let explicit_project_root = non_empty_env_path("JARVIS_PROJECT_ROOT");
    let explicit_data_dir = non_empty_env_path("JARVIS_DATA_DIR");
    let explicit_resource_dir = non_empty_env_path("JARVIS_RESOURCE_ROOT");
    let dev_checkout = detect_dev_checkout_root();

    let env_local_appdata = non_empty_env_path("LOCALAPPDATA").or_else(|| {
        app_local_data_hint
            .and_then(|p| p.parent().map(|parent| parent.to_path_buf()))
            .or_else(|| app_local_data_hint.map(|p| p.to_path_buf()))
    });

    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|e| e.parent().map(|p| p.to_path_buf()));
    let effective_resource_hint = resource_dir_hint.or(exe_dir.as_deref());

    resolve_app_paths_with_overrides(
        explicit_project_root.as_deref(),
        explicit_data_dir.as_deref(),
        explicit_resource_dir.as_deref(),
        dev_checkout.as_deref(),
        effective_resource_hint,
        env_local_appdata.as_deref(),
    )
}

/// Resolves the canonical writable workspace/data root without relying on arbitrary CWD state.
pub fn resolve_project_root() -> PathBuf {
    resolve_app_paths(None, None).data_root
}

/// Resolves the canonical read-only resource/code root (`workers/`, bundled assets).
pub fn resolve_resource_root() -> PathBuf {
    resolve_app_paths(None, None).resource_root
}

/// Default local roots allowed for OS file/folder opening and confined shell operations.
pub fn default_open_roots(project_root: &Path) -> Vec<PathBuf> {
    let mut roots = vec![
        project_root.to_path_buf(),
        project_root.join("data"),
        project_root.join("obsidian_vault"),
        project_root.join("workspace"),
    ];
    let temp = std::env::temp_dir();
    roots.push(dunce::canonicalize(&temp).unwrap_or(temp));
    roots
}

/// Returns true if any path segment matches a Win32 reserved DOS device name.
pub fn has_win32_reserved_name(path: &Path) -> bool {
    for component in path.components() {
        if let Component::Normal(segment) = component {
            let text = segment.to_string_lossy();
            let trimmed = text.trim_end_matches(['.', ' ']);
            let stem = trimmed.split('.').next().unwrap_or("");
            let lower = stem.to_ascii_lowercase();
            if WIN32_RESERVED_NAMES.contains(&lower.as_str()) {
                return true;
            }
        }
    }
    false
}

/// Validates syntactic safety before canonical resolution (rejects null bytes, `..`, reserved device names).
pub fn validate_syntactic_path_safety(raw: &str, candidate: &Path) -> Result<(), AppError> {
    if raw.trim().is_empty() || raw.contains('\0') {
        return Err(AppError::new(
            "INVALID_PATH",
            "Path must not be empty or contain null bytes.",
        ));
    }

    for component in candidate.components() {
        if matches!(component, Component::ParentDir) {
            return Err(AppError::new(
                "PATH_TRAVERSAL_BLOCKED",
                "Parent directory traversal ('..') is forbidden.",
            ));
        }
    }

    if has_win32_reserved_name(candidate) {
        return Err(AppError::new(
            "WIN32_RESERVED_NAME",
            "Win32 reserved device names are forbidden.",
        ));
    }

    Ok(())
}

/// Returns true when `path` itself is an OS symbolic link or a redirected Windows NTFS junction/reparse point.
pub fn is_symlink_or_junction(path: &Path) -> bool {
    let Ok(meta) = fs::symlink_metadata(path) else {
        return false;
    };
    if meta.file_type().is_symlink() {
        return true;
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x0400;
        if (meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT) != 0 {
            let Some(parent) = path.parent() else {
                return true;
            };
            let Some(name) = path.file_name() else {
                return true;
            };
            let Ok(canon_self) = dunce::canonicalize(path) else {
                return true;
            };
            let Ok(canon_parent) = dunce::canonicalize(parent) else {
                return true;
            };
            let expected = canon_parent.join(name);
            if !canon_self
                .to_string_lossy()
                .eq_ignore_ascii_case(&expected.to_string_lossy())
            {
                return true;
            }
        }
    }
    false
}

/// Verifies that no segment along `path` (or the leaf itself on POSIX) is a symlink or NTFS junction.
pub fn verify_no_symlinks_or_junctions_on_path(path: &Path) -> Result<(), AppError> {
    #[cfg(windows)]
    {
        let mut cursor = PathBuf::new();
        for comp in path.components() {
            match comp {
                Component::Prefix(p) => cursor.push(p.as_os_str()),
                Component::RootDir => cursor.push(comp.as_os_str()),
                Component::Normal(seg) => {
                    cursor.push(seg);
                    if cursor.exists() && is_symlink_or_junction(&cursor) {
                        return Err(AppError::new(
                            "SYMLINK_BLOCKED",
                            "Atalhos simbólicos e junctions não são permitidos.",
                        ));
                    }
                }
                Component::CurDir | Component::ParentDir => {
                    return Err(AppError::new(
                        "PATH_TRAVERSAL_BLOCKED",
                        "Travessia de diretório ('..') não permitida.",
                    ));
                }
            }
        }
        Ok(())
    }
    #[cfg(not(windows))]
    {
        if path.exists() && is_symlink_or_junction(path) {
            return Err(AppError::new(
                "SYMLINK_BLOCKED",
                "Atalhos simbólicos não são permitidos.",
            ));
        }
        Ok(())
    }
}

/// Validates and canonicalizes an explicitly user-authorized external Obsidian Vault directory
/// without creating missing directories, mutating files, or loosening general filesystem confinement.
pub fn authorize_external_vault_root(candidate: &Path) -> Result<PathBuf, AppError> {
    let raw_str = candidate.to_string_lossy();
    validate_syntactic_path_safety(&raw_str, candidate)?;
    if !candidate.is_absolute() {
        return Err(AppError::new(
            "VAULT_INVALID_PATH",
            "O caminho do Vault do Obsidian tem de ser absoluto.",
        ));
    }

    let raw_meta = fs::symlink_metadata(candidate).map_err(|err| {
        if err.kind() == std::io::ErrorKind::NotFound {
            AppError::new(
                "VAULT_NOT_FOUND",
                "A pasta do Vault associada não existe ou foi removida.",
            )
        } else {
            AppError::new(
                "VAULT_INACCESSIBLE",
                format!("Não foi possível aceder à pasta do Vault: {err}"),
            )
        }
    })?;

    if raw_meta.file_type().is_symlink() || is_symlink_or_junction(candidate) {
        return Err(AppError::new(
            "SYMLINK_BLOCKED",
            "A pasta selecionada usa um symlink ou junction e foi bloqueada por segurança.",
        ));
    }
    verify_no_symlinks_or_junctions_on_path(candidate)?;

    if !raw_meta.is_dir() {
        return Err(AppError::new(
            "VAULT_NOT_A_DIRECTORY",
            "O caminho selecionado não corresponde a uma pasta válida.",
        ));
    }

    let canon = dunce::canonicalize(candidate).map_err(|err| {
        AppError::new(
            "VAULT_INACCESSIBLE",
            format!("Falha ao resolver caminho canónico do Vault: {err}"),
        )
    })?;
    let canon_meta = fs::symlink_metadata(&canon).map_err(|err| {
        AppError::new(
            "VAULT_INACCESSIBLE",
            format!("Pasta canónica do Vault inacessível: {err}"),
        )
    })?;
    if !canon_meta.is_dir() || is_symlink_or_junction(&canon) {
        return Err(AppError::new(
            "SYMLINK_BLOCKED",
            "Destino canónico inválido ou simbólico bloqueado.",
        ));
    }

    if canon.parent().is_none() {
        return Err(AppError::new(
            "SECURITY_VIOLATION",
            "Não é permitido associar a raiz completa de uma unidade como Vault.",
        ));
    }
    if is_blocked_system_path(&canon) {
        return Err(AppError::new(
            "SECURITY_VIOLATION",
            "Não é permitido associar diretórios protegidos do sistema operativo como Vault.",
        ));
    }

    fs::read_dir(&canon).map_err(|err| {
        AppError::new(
            "VAULT_INACCESSIBLE",
            format!("Sem permissão de leitura na pasta do Vault selecionada: {err}"),
        )
    })?;

    Ok(canon)
}

/// Confines a path strictly inside `root`, supporting existing and pre-creation targets and guarding against symlinks.
pub fn resolve_confined_path(root: &Path, target: &Path) -> Result<PathBuf, AppError> {
    let raw_display = target.to_string_lossy();
    validate_syntactic_path_safety(&raw_display, target)?;

    let canon_root = dunce::canonicalize(root).map_err(|err| {
        AppError::new(
            "ROOT_UNAVAILABLE",
            format!("Allowed root could not be canonicalized: {err}"),
        )
    })?;

    let joined = if target.is_absolute() {
        target.to_path_buf()
    } else {
        canon_root.join(target)
    };

    validate_syntactic_path_safety(&joined.to_string_lossy(), &joined)?;

    if let Ok(rel_sub) = joined.strip_prefix(&canon_root) {
        let mut seg_cursor = canon_root.clone();
        for comp in rel_sub.components() {
            if let Component::Normal(seg) = comp {
                seg_cursor.push(seg);
                if (seg_cursor.exists() || fs::symlink_metadata(&seg_cursor).is_ok())
                    && is_symlink_or_junction(&seg_cursor)
                {
                    return Err(AppError::new(
                        "SYMLINK_BLOCKED",
                        "Symlinks and NTFS junctions are not permitted.",
                    ));
                }
            }
        }
    } else if fs::symlink_metadata(&joined).is_ok() && is_symlink_or_junction(&joined) {
        return Err(AppError::new(
            "SYMLINK_BLOCKED",
            "Symlinks and NTFS junctions are not permitted.",
        ));
    }

    if fs::symlink_metadata(&joined).is_ok() && is_symlink_or_junction(&joined) {
        return Err(AppError::new(
            "SYMLINK_BLOCKED",
            "Symlinks and NTFS junctions are not permitted.",
        ));
    }

    if joined.exists() {
        if is_symlink_or_junction(&joined) {
            return Err(AppError::new(
                "SYMLINK_BLOCKED",
                "Symlinks and NTFS junctions are not permitted.",
            ));
        }
        let canon = dunce::canonicalize(&joined).map_err(|err| {
            AppError::new(
                "PATH_CANONICALIZATION_FAILED",
                format!("Failed to canonicalize target path: {err}"),
            )
        })?;
        if !canon.starts_with(&canon_root) {
            return Err(AppError::new(
                "PATH_JAIL_VIOLATION",
                "Target path resolves outside allowed root.",
            ));
        }
        return Ok(canon);
    }

    // Pre-creation verification: find deepest existing ancestor and verify confinement
    let mut suffix_segments: Vec<std::ffi::OsString> = Vec::new();
    let mut cursor = joined.as_path();
    while !cursor.exists() {
        let name = cursor.file_name().ok_or_else(|| {
            AppError::new(
                "PATH_JAIL_VIOLATION",
                "Non-existent path has no existing confined ancestor.",
            )
        })?;
        suffix_segments.push(name.to_os_string());
        cursor = cursor.parent().ok_or_else(|| {
            AppError::new(
                "PATH_JAIL_VIOLATION",
                "Non-existent path escaped root hierarchy.",
            )
        })?;
    }

    let canon_ancestor = dunce::canonicalize(cursor).map_err(|err| {
        AppError::new(
            "PATH_CANONICALIZATION_FAILED",
            format!("Failed to canonicalize existing ancestor: {err}"),
        )
    })?;
    if !canon_ancestor.starts_with(&canon_root) {
        return Err(AppError::new(
            "PATH_JAIL_VIOLATION",
            "Target ancestor resolves outside allowed root.",
        ));
    }

    let mut rebuilt = canon_ancestor;
    for seg in suffix_segments.into_iter().rev() {
        rebuilt.push(seg);
    }
    if has_win32_reserved_name(&rebuilt) || !rebuilt.starts_with(&canon_root) {
        return Err(AppError::new(
            "PATH_JAIL_VIOLATION",
            "Constructed target path failed confinement.",
        ));
    }
    Ok(rebuilt)
}

/// Validates a URI or local filesystem path before invoking OS `opener`.
pub fn validate_open_target(
    allowed_roots: &[PathBuf],
    raw_target: &str,
) -> Result<ValidatedOpenTarget, AppError> {
    let trimmed = raw_target.trim();
    if trimmed.is_empty()
        || trimmed.contains('\0')
        || trimmed.contains('\r')
        || trimmed.contains('\n')
    {
        return Err(AppError::new(
            "INVALID_OPEN_TARGET",
            "Open target must not be empty or contain control characters.",
        ));
    }

    // Detect Windows drive letter path (e.g. C:\foo or C:/foo) before URL scheme check
    let bytes = trimmed.as_bytes();
    let is_windows_drive_path =
        bytes.len() >= 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':';

    if !is_windows_drive_path {
        if let Some(colon_idx) = trimmed.find(':') {
            let scheme = trimmed[..colon_idx].to_ascii_lowercase();
            let valid_scheme_chars = !scheme.is_empty()
                && scheme
                    .chars()
                    .all(|ch| ch.is_ascii_alphanumeric() || matches!(ch, '+' | '-' | '.'));
            if valid_scheme_chars {
                if (scheme == "http" || scheme == "https") && !trimmed.contains('\\') {
                    let prefix = format!("{scheme}://");
                    if trimmed.to_ascii_lowercase().starts_with(&prefix)
                        && trimmed.len() > prefix.len()
                    {
                        return Ok(ValidatedOpenTarget::Url(trimmed.to_string()));
                    }
                }
                return Err(AppError::new(
                    "DISALLOWED_URL_SCHEME",
                    format!("URI scheme '{scheme}' is not permitted."),
                ));
            }
        }
    }

    let candidate = Path::new(trimmed);
    for root in allowed_roots {
        if !root.exists() {
            continue;
        }
        if let Ok(resolved) = resolve_confined_path(root, candidate) {
            if resolved.exists() {
                return Ok(ValidatedOpenTarget::LocalPath(resolved));
            }
        }
    }

    Err(AppError::new(
        "PATH_JAIL_VIOLATION",
        "Target path is outside allowed roots or does not exist.",
    ))
}

/// Validates a path identifier (`doc_id`, `frame_id`, etc.) against traversal, separators, and reserved names.
pub fn is_safe_identifier(value: &str) -> bool {
    if value.is_empty()
        || value.len() > 128
        || value == "."
        || value == ".."
        || value.contains("..")
    {
        return false;
    }
    if !value
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '-' | '.'))
    {
        return false;
    }
    !has_win32_reserved_name(Path::new(value))
}

/// Returns true if a canonical path points inside OS-protected system directories.
pub fn is_blocked_system_path(canon: &Path) -> bool {
    let lower = canon
        .to_string_lossy()
        .replace('\\', "/")
        .to_ascii_lowercase();
    #[cfg(windows)]
    {
        for prefix in [
            "c:/windows",
            "c:/program files",
            "c:/program files (x86)",
            "c:/programdata",
        ] {
            if lower == prefix || lower.starts_with(&format!("{prefix}/")) {
                return true;
            }
        }
    }
    #[cfg(not(windows))]
    {
        for prefix in ["/etc", "/bin", "/sbin", "/usr", "/proc", "/sys", "/dev"] {
            if lower == prefix || lower.starts_with(&format!("{prefix}/")) {
                return true;
            }
        }
    }
    let _ = lower;
    false
}

/// Resolves an existing regular file strictly confined inside `root`, rejecting any symlink along the relative path.
pub fn ensure_confined_existing_file(root: &Path, target: &Path) -> Result<PathBuf, AppError> {
    let canon_root = dunce::canonicalize(root).map_err(|err| {
        AppError::new(
            "ROOT_UNAVAILABLE",
            format!("Allowed root could not be canonicalized: {err}"),
        )
    })?;
    let canon_target = resolve_confined_path(&canon_root, target)?;

    // Reject symlinks on the target or any intermediate directory below canon_root.
    let rel = canon_target.strip_prefix(&canon_root).map_err(|_| {
        AppError::new(
            "PATH_JAIL_VIOLATION",
            "Target path resolves outside allowed root.",
        )
    })?;

    let raw_rel_opt = if target.is_absolute() {
        target
            .strip_prefix(&canon_root)
            .ok()
            .or_else(|| target.strip_prefix(root).ok())
    } else {
        Some(target)
    };

    if let Some(raw_rel) = raw_rel_opt {
        let mut raw_cursor = canon_root.clone();
        for comp in raw_rel.components() {
            if let Component::Normal(seg) = comp {
                raw_cursor.push(seg);
                if !raw_cursor.exists() && fs::symlink_metadata(&raw_cursor).is_err() {
                    return Err(AppError::new("NOT_FOUND", "Target path does not exist."));
                }
                if is_symlink_or_junction(&raw_cursor) {
                    return Err(AppError::new(
                        "SYMLINK_BLOCKED",
                        "Symbolic links and junctions are not permitted.",
                    ));
                }
            }
        }
    }

    let mut cursor = canon_root;
    for comp in rel.components() {
        cursor.push(comp);
        if !cursor.exists() && fs::symlink_metadata(&cursor).is_err() {
            return Err(AppError::new("NOT_FOUND", "Target path does not exist."));
        }
        if is_symlink_or_junction(&cursor) {
            return Err(AppError::new(
                "SYMLINK_BLOCKED",
                "Symbolic links and junctions are not permitted.",
            ));
        }
    }

    let meta = fs::symlink_metadata(&canon_target)
        .map_err(|_| AppError::new("NOT_FOUND", "Target file does not exist."))?;
    if is_symlink_or_junction(&canon_target) || !meta.is_file() {
        return Err(AppError::new(
            "NOT_A_REGULAR_FILE",
            "Target must be a regular non-symlink file.",
        ));
    }

    Ok(canon_target)
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn packaged_mode_separates_localappdata_from_readonly_resource_dir() {
        let dir = tempdir().unwrap();
        let resource_dir = dir.path().join("ProgramFiles").join("JARVIS OS");
        fs::create_dir_all(resource_dir.join("workers")).unwrap();
        fs::write(
            resource_dir.join("workers").join("worker_boot.py"),
            b"# boot",
        )
        .unwrap();

        let local_app_data = dir.path().join("AppData").join("Local");
        fs::create_dir_all(&local_app_data).unwrap();

        let paths = resolve_app_paths_with_overrides(
            None,
            None,
            None,
            None,
            Some(&resource_dir),
            Some(&local_app_data),
        );

        assert!(paths.is_packaged);
        assert_eq!(
            paths.resource_root,
            dunce::canonicalize(&resource_dir).unwrap()
        );
        let expected_data = dunce::canonicalize(local_app_data.join("JarvisOS")).unwrap();
        assert_eq!(paths.data_root, expected_data);
        assert!(paths.data_root.join("data").join("study").is_dir());
        assert!(paths.data_root.join("data").join("sentinel").is_dir());
        assert!(paths.data_root.join("obsidian_vault").is_dir());
        assert!(paths.data_root.join("workspace").is_dir());
        assert!(!resource_dir.join("data").exists());
        assert!(!resource_dir.join("database.db").exists());
    }

    #[test]
    fn dev_checkout_and_explicit_override_resolve_deterministically() {
        let dir = tempdir().unwrap();
        let dev_root = dir.path().join("repo");
        fs::create_dir_all(dev_root.join("src-tauri")).unwrap();
        fs::create_dir_all(dev_root.join("workers")).unwrap();
        fs::write(dev_root.join("package.json"), b"{}").unwrap();
        fs::write(dev_root.join("workers").join("worker_boot.py"), b"# boot").unwrap();

        let dev_paths =
            resolve_app_paths_with_overrides(None, None, None, Some(&dev_root), None, None);
        let canon_dev = dunce::canonicalize(&dev_root).unwrap();
        assert!(!dev_paths.is_packaged);
        assert_eq!(dev_paths.data_root, canon_dev);
        assert_eq!(dev_paths.resource_root, canon_dev);

        let smoke_root = dir.path().join("smoke_state");
        let override_paths = resolve_app_paths_with_overrides(
            Some(&smoke_root),
            None,
            None,
            Some(&dev_root),
            Some(&dev_root),
            None,
        );
        assert!(!override_paths.is_packaged);
        assert_eq!(
            override_paths.data_root,
            dunce::canonicalize(&smoke_root).unwrap()
        );
        assert_eq!(override_paths.resource_root, canon_dev);
    }

    #[test]
    fn external_vault_root_validation_blocks_invalid_system_traversal_and_junctions() {
        let dir = tempdir().unwrap();
        let valid_vault = dir.path().join("MyExternalVault");
        fs::create_dir_all(&valid_vault).unwrap();
        let file_not_dir = dir.path().join("note.md");
        fs::write(&file_not_dir, b"# note").unwrap();

        // Valid external directory authorizes cleanly
        let canon = authorize_external_vault_root(&valid_vault).unwrap();
        assert_eq!(canon, dunce::canonicalize(&valid_vault).unwrap());

        // Missing path
        let missing = dir.path().join("MissingVault");
        assert_eq!(
            authorize_external_vault_root(&missing).unwrap_err().code,
            "VAULT_NOT_FOUND"
        );
        assert!(!missing.exists(), "must never auto-create missing external vault");

        // Regular file instead of directory
        assert_eq!(
            authorize_external_vault_root(&file_not_dir).unwrap_err().code,
            "VAULT_NOT_A_DIRECTORY"
        );

        // Relative / traversal / reserved names
        assert_eq!(
            authorize_external_vault_root(Path::new("relative_vault"))
                .unwrap_err()
                .code,
            "VAULT_INVALID_PATH"
        );
        assert_eq!(
            authorize_external_vault_root(&valid_vault.join("..").join("MyExternalVault"))
                .unwrap_err()
                .code,
            "PATH_TRAVERSAL_BLOCKED"
        );

        #[cfg(windows)]
        {
            assert_eq!(
                authorize_external_vault_root(Path::new(r"C:\"))
                    .unwrap_err()
                    .code,
                "SECURITY_VIOLATION"
            );
            assert_eq!(
                authorize_external_vault_root(Path::new(r"C:\Windows"))
                    .unwrap_err()
                    .code,
                "SECURITY_VIOLATION"
            );

            // NTFS directory junction as vault root AND inside vault pointing outside must be blocked
            let outside_secret = dir.path().join("OutsideSecret");
            fs::create_dir_all(&outside_secret).unwrap();
            fs::write(outside_secret.join("secret.md"), b"top secret").unwrap();

            let junc_root = dir.path().join("JunctionVault");
            let status = std::process::Command::new("cmd")
                .args([
                    "/c",
                    "mklink",
                    "/J",
                    &junc_root.to_string_lossy(),
                    &outside_secret.to_string_lossy(),
                ])
                .status()
                .expect("spawn mklink");
            if status.success() {
                assert_eq!(
                    authorize_external_vault_root(&junc_root).unwrap_err().code,
                    "SYMLINK_BLOCKED"
                );

                let inner_junc = valid_vault.join("linked_escape");
                let status2 = std::process::Command::new("cmd")
                    .args([
                        "/c",
                        "mklink",
                        "/J",
                        &inner_junc.to_string_lossy(),
                        &outside_secret.to_string_lossy(),
                    ])
                    .status()
                    .expect("spawn inner mklink");
                if status2.success() {
                    let confined_err = ensure_confined_existing_file(
                        &canon,
                        Path::new("linked_escape/secret.md"),
                    )
                    .unwrap_err();
                    assert_eq!(confined_err.code, "SYMLINK_BLOCKED");
                    let _ = fs::remove_dir(&inner_junc);
                }
                let _ = fs::remove_dir(&junc_root);
            }
        }
    }
}
