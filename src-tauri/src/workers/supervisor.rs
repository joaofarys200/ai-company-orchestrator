//! Supervised pool of specialized Python sidecar workers.
//!
//! Each worker role runs inside an isolated OS process assigned to a Windows Job Object,
//! boots `workers/worker_boot.py --worker <role>`, completes the `worker.ready` ->
//! `worker.init` handshake, maintains 5s/15s heartbeats, and auto-restarts with bounded
//! exponential backoff when crashed or unresponsive.

use std::collections::{BTreeMap, HashMap, HashSet, VecDeque};
use std::future::Future;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::pin::Pin;
use std::process::Stdio;
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use tokio::io::{AsyncBufReadExt, BufReader};
use tokio::process::{Child, Command};
use tokio::sync::{mpsc, Mutex, RwLock};
use tokio::task::JoinHandle;

use crate::logging::{redact_args, resolve_logs_dir, RotatingFileLogger};
use crate::process::job_object::{JobObject, WORKER_CREATION_FLAGS};
use crate::workers::rpc_client::{
    ReverseRpcHandler, RpcCallError, WorkerEventHandler, WorkerHealth, WorkerRpcClient,
    WorkerStreamEvent,
};

const MAX_STDERR_LINES: usize = 64;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WorkerPoolRole {
    Echo,
    Ai,
    Study,
    Mission,
    Voice,
}

impl WorkerPoolRole {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Echo => "echo",
            Self::Ai => "ai",
            Self::Study => "study",
            Self::Mission => "mission",
            Self::Voice => "voice",
        }
    }

    pub fn production_roles() -> &'static [WorkerPoolRole] {
        &[Self::Ai, Self::Study, Self::Mission, Self::Voice]
    }

    pub fn all_roles() -> &'static [WorkerPoolRole] {
        &[
            Self::Echo,
            Self::Ai,
            Self::Study,
            Self::Mission,
            Self::Voice,
        ]
    }
}

#[derive(Debug, Clone)]
pub struct WorkerSupervisorConfig {
    pub workspace_root: PathBuf,
    pub resource_root: Option<PathBuf>,
    pub canonical_db_path: Option<PathBuf>,
    pub python_executable: Option<PathBuf>,
    pub heartbeat_interval: Duration,
    pub heartbeat_timeout: Duration,
    pub ready_timeout: Duration,
    pub shutdown_timeout: Duration,
    pub max_memory_bytes: Option<usize>,
    pub max_restart_attempts: u32,
    pub base_backoff: Duration,
    pub init_params: Value,
}

impl WorkerSupervisorConfig {
    pub fn for_workspace(workspace_root: PathBuf) -> Self {
        Self {
            workspace_root,
            resource_root: None,
            canonical_db_path: None,
            python_executable: None,
            heartbeat_interval: Duration::from_secs(5),
            heartbeat_timeout: Duration::from_secs(15),
            ready_timeout: Duration::from_secs(45),
            shutdown_timeout: Duration::from_secs(2),
            max_memory_bytes: Some(JobObject::DEFAULT_WORKER_MEMORY_LIMIT_BYTES),
            max_restart_attempts: 5,
            base_backoff: Duration::from_secs(1),
            init_params: json!({}),
        }
    }

    pub fn with_resource_root(mut self, resource_root: PathBuf) -> Self {
        self.resource_root = Some(resource_root);
        self
    }

    pub fn with_canonical_db_path(mut self, db_path: PathBuf) -> Self {
        self.canonical_db_path = Some(db_path);
        self
    }
}

const CORE_WORKER_SAFE_ENV_KEYS: &[&str] = &[
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "SYSTEMDRIVE",
    "COMSPEC",
    "OS",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "TEMP",
    "TMP",
    "HOME",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
    "APPDATA",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "COMMONPROGRAMFILES",
    "COMMONPROGRAMFILES(X86)",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "VIRTUAL_ENV",
    "CONDA_PREFIX",
    "CUDA_VISIBLE_DEVICES",
    "NVIDIA_VISIBLE_DEVICES",
    "PYTEST_CURRENT_TEST",
];

const RUNTIME_WORKER_SAFE_ENV_KEYS: &[&str] = &[
    "ALLOW_EXTERNAL_FALLBACK",
    "CHAT_MAX_TOKENS",
    "CHAT_TIMEOUT_SECONDS",
    "CLOUD_FOR_COMPLEX",
    "CREWAI_TEMPERATURE",
    "FFMPEG_PATH",
    "FFPROBE_PATH",
    "GEMINI_CREW_MODEL",
    "GEMINI_FOR_COMPLEX",
    "GEMINI_LIVE_VOICE",
    "GEMINI_MODEL",
    "GEMINI_OPENAI_BASE_URL",
    "HF_HOME",
    "HUGGINGFACE_HUB_CACHE",
    "JARVIS_ALLOW_CLOUD_VAULT_RAG",
    "JARVIS_LOG_DIR",
    "JARVIS_MISSION_STALE_LOCK_SECONDS",
    "JARVIS_OBSIDIAN_USE_OLLAMA_EMBED",
    "JARVIS_STATE_DIR",
    "JARVIS_STORAGE_BACKEND",
    "MAX_BUDGET_USD",
    "MAX_DAILY_SPEND",
    "MAX_SINGLE_TRANSACTION",
    "OBSIDIAN_VAULT_PATH",
    "ORCHESTRATOR_MODE",
    "SEARXNG_URL",
];

const AI_WORKER_API_ENV_KEYS: &[&str] = &[
    "ANTHROPIC_API_KEY",
    "APIFY_API_TOKEN",
    "BRAVE_SEARCH_API_KEY",
    "BROWSERBASE_API_KEY",
    "COMPOSIO_API_KEY",
    "FIRECRAWL_API_KEY",
    "GEMINI_API_KEY",
    "SERPER_API_KEY",
    "TAVILY_API_KEY",
];

fn is_allowed_worker_env_key(role: WorkerPoolRole, upper_key: &str) -> bool {
    if CORE_WORKER_SAFE_ENV_KEYS.contains(&upper_key) {
        return true;
    }
    if role == WorkerPoolRole::Echo {
        return false;
    }
    if RUNTIME_WORKER_SAFE_ENV_KEYS.contains(&upper_key)
        || upper_key.starts_with("OLLAMA_")
        || upper_key.starts_with("VOICE_")
        || upper_key.starts_with("WHISPER_")
        || upper_key.starts_with("STUDY_")
        || upper_key.starts_with("AIRLLM_")
    {
        return true;
    }
    if matches!(
        role,
        WorkerPoolRole::Ai
            | WorkerPoolRole::Study
            | WorkerPoolRole::Voice
            | WorkerPoolRole::Mission
    ) && (AI_WORKER_API_ENV_KEYS.contains(&upper_key)
        || upper_key.starts_with("GEMINI_API_KEY_"))
    {
        return true;
    }
    false
}

/// Builds an explicitly allowlisted, role-scoped child environment (used with `cmd.env_clear()`).
pub fn build_worker_environment_from_iter<I, K, V>(
    role: WorkerPoolRole,
    workspace_root: &Path,
    canonical_db: &Path,
    parent_env: I,
) -> BTreeMap<String, String>
where
    I: IntoIterator<Item = (K, V)>,
    K: AsRef<str>,
    V: AsRef<str>,
{
    let mut env = BTreeMap::new();
    for (k, v) in parent_env {
        let key_str = k.as_ref();
        let upper = key_str.to_ascii_uppercase();
        if is_allowed_worker_env_key(role, &upper) {
            env.insert(key_str.to_string(), v.as_ref().to_string());
        }
    }

    env.insert("PYTHONUNBUFFERED".to_string(), "1".to_string());
    env.insert("PYTHONIOENCODING".to_string(), "utf-8".to_string());
    env.insert("PYTHONDONTWRITEBYTECODE".to_string(), "1".to_string());
    env.insert("JARVIS_DB_WRITE_OWNER".to_string(), "rust".to_string());
    env.insert(
        "JARVIS_CANONICAL_DB_PATH".to_string(),
        canonical_db.to_string_lossy().into_owned(),
    );
    env.insert(
        "JARVIS_PROJECT_ROOT".to_string(),
        workspace_root.to_string_lossy().into_owned(),
    );
    env.entry("JARVIS_LOG_DIR".to_string())
        .or_insert_with(|| workspace_root.join("logs").to_string_lossy().into_owned());
    env.insert(
        "JARVIS_SUPERVISOR_PID".to_string(),
        std::process::id().to_string(),
    );
    let has_env_vault = env
        .get("OBSIDIAN_VAULT_PATH")
        .map(|s| !s.trim().is_empty())
        .unwrap_or(false);
    let has_db_vault = crate::storage::sqlite::read_app_setting_sync(
        canonical_db,
        crate::storage::sqlite::OBSIDIAN_VAULT_PATH_SETTING_KEY,
    )
    .ok()
    .flatten()
    .map(|s| !s.trim().is_empty())
    .unwrap_or(false);
    if has_env_vault || has_db_vault {
        env.insert(
            "JARVIS_EXTERNAL_VAULT_READ_ONLY".to_string(),
            "1".to_string(),
        );
    }
    env
}

/// Parses `.env` key-value pairs cleanly without mutating the parent process environment.
fn parse_dotenv_entries(content: &str) -> Vec<(String, String)> {
    let mut entries = Vec::new();
    for raw_line in content.lines() {
        let mut line = raw_line.trim_start_matches('\u{feff}').trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if let Some(rest) = line.strip_prefix("export ") {
            line = rest.trim_start();
        }
        let Some((raw_key, raw_val)) = line.split_once('=') else {
            continue;
        };
        let key = raw_key.trim();
        if key.is_empty() || !key.chars().all(|c| c.is_ascii_alphanumeric() || c == '_') {
            continue;
        }
        let val_trimmed = raw_val.trim();
        let value = if val_trimmed.starts_with('"') || val_trimmed.starts_with('\'') {
            let quote = val_trimmed.chars().next().unwrap_or('"');
            let mut extracted = String::new();
            let mut escaped = false;
            let mut closed = false;
            for ch in val_trimmed[1..].chars() {
                if quote == '"' && escaped {
                    match ch {
                        'n' => extracted.push('\n'),
                        'r' => extracted.push('\r'),
                        't' => extracted.push('\t'),
                        _ => extracted.push(ch),
                    }
                    escaped = false;
                } else if quote == '"' && ch == '\\' {
                    escaped = true;
                } else if ch == quote {
                    closed = true;
                    break;
                } else {
                    extracted.push(ch);
                }
            }
            if closed {
                extracted
            } else {
                val_trimmed.to_string()
            }
        } else {
            let without_comment = val_trimmed
                .split(" #")
                .next()
                .unwrap_or(val_trimmed)
                .trim();
            without_comment.to_string()
        };
        entries.push((key.to_string(), value));
    }
    entries
}

fn load_workspace_dotenv(workspace_root: &Path) -> Vec<(String, String)> {
    let dotenv_path = workspace_root.join(".env");
    let Ok(content) = std::fs::read_to_string(dotenv_path) else {
        return Vec::new();
    };
    parse_dotenv_entries(&content)
}

pub fn build_worker_environment(
    role: WorkerPoolRole,
    workspace_root: &Path,
    canonical_db: &Path,
) -> BTreeMap<String, String> {
    let os_vars: Vec<(String, String)> = std::env::vars().collect();
    let os_upper: HashSet<String> = os_vars
        .iter()
        .map(|(k, _)| k.to_ascii_uppercase())
        .collect();
    let dotenv_vars = load_workspace_dotenv(workspace_root)
        .into_iter()
        .filter(|(k, _)| !os_upper.contains(&k.to_ascii_uppercase()));
    build_worker_environment_from_iter(
        role,
        workspace_root,
        canonical_db,
        dotenv_vars.chain(os_vars),
    )
}

/// Resolves the JARVIS OS workspace root containing `workers/worker_boot.py`.
pub fn resolve_workspace_root() -> PathBuf {
    if let Some(env_root) = std::env::var_os("JARVIS_WORKSPACE_ROOT") {
        let candidate = PathBuf::from(env_root);
        if candidate.join("workers").join("worker_boot.py").exists() {
            return dunce::canonicalize(&candidate).unwrap_or(candidate);
        }
    }

    let mut search_bases = Vec::new();
    if let Ok(cwd) = std::env::current_dir() {
        search_bases.push(cwd);
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            search_bases.push(parent.to_path_buf());
        }
    }

    for base in search_bases {
        let mut cursor = Some(base.as_path());
        for _ in 0..6 {
            let Some(dir) = cursor else {
                break;
            };
            if dir.join("workers").join("worker_boot.py").exists() {
                return dunce::canonicalize(dir).unwrap_or_else(|_| dir.to_path_buf());
            }
            cursor = dir.parent();
        }
    }

    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

/// Resolves the Python interpreter binary to use for sidecar workers.
pub fn resolve_python_executable(workspace_root: &Path, override_path: Option<&Path>) -> PathBuf {
    if let Some(explicit) = override_path {
        return explicit.to_path_buf();
    }
    if let Some(env_bin) = std::env::var_os("JARVIS_PYTHON_BIN") {
        if !env_bin.is_empty() {
            return PathBuf::from(env_bin);
        }
    }

    let venv_candidates = if cfg!(windows) {
        vec![
            workspace_root
                .join("venv")
                .join("Scripts")
                .join("python.exe"),
            workspace_root
                .join(".venv")
                .join("Scripts")
                .join("python.exe"),
        ]
    } else {
        vec![
            workspace_root.join("venv").join("bin").join("python"),
            workspace_root.join(".venv").join("bin").join("python"),
        ]
    };

    for candidate in venv_candidates {
        if candidate.is_file() {
            return candidate;
        }
    }

    PathBuf::from("python")
}

#[derive(Debug, Clone, Serialize)]
pub struct WorkerStatusSnapshot {
    pub role: WorkerPoolRole,
    pub running: bool,
    pub pid: Option<u32>,
    pub capabilities: Vec<String>,
    pub rss_memory_mb: f64,
    pub active_tasks: usize,
    pub health: String,
    pub restart_count: u32,
}

/// Active running worker instance bound to a Job Object and RPC client.
pub struct ManagedWorker {
    pub role: WorkerPoolRole,
    pub pid: u32,
    pub capabilities: Vec<String>,
    _job: JobObject,
    rpc: WorkerRpcClient,
    child: Mutex<Child>,
    stderr_lines: Arc<Mutex<VecDeque<String>>>,
    stderr_task: Mutex<Option<JoinHandle<()>>>,
    workers_log: RotatingFileLogger,
    role_log: RotatingFileLogger,
    target_bin: String,
    redacted_args: Vec<String>,
}

fn is_valid_sha256_hex(candidate: &str) -> bool {
    candidate.len() == 64 && candidate.bytes().all(|b| b.is_ascii_hexdigit())
}

fn compute_file_sha256_hex(path: &Path) -> std::io::Result<String> {
    let file = std::fs::File::open(path)?;
    let mut reader = std::io::BufReader::with_capacity(64 * 1024, file);
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 64 * 1024];
    loop {
        let n = reader.read(&mut buf)?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(hex::encode(hasher.finalize()))
}

fn read_manifest_sha256(manifest_path: &Path) -> Result<Option<String>, String> {
    if !manifest_path.is_file() {
        return Ok(None);
    }
    let text = std::fs::read_to_string(manifest_path)
        .map_err(|e| format!("Falha ao ler manifest.json: {e}"))?;
    let parsed: Value = serde_json::from_str(&text)
        .map_err(|e| format!("manifest.json inválido: {e}"))?;
    let raw = parsed
        .get("bundle_sha256")
        .and_then(|x| x.as_str())
        .map(str::trim)
        .ok_or_else(|| "manifest.json sem campo string `bundle_sha256`.".to_string())?;
    let normalized = raw.to_ascii_lowercase();
    if !is_valid_sha256_hex(&normalized) {
        return Err(format!("`bundle_sha256` inválido em manifest.json: `{raw}`"));
    }
    Ok(Some(normalized))
}

fn validate_zip_entry_name(name: &str) -> Result<(), String> {
    if name.is_empty() || name.contains('\0') {
        return Err("Entrada ZIP vazia ou com byte nulo.".to_string());
    }
    if name.starts_with('/') || name.starts_with('\\') {
        return Err(format!("Entrada ZIP com caminho absoluto proibida: `{name}`"));
    }
    if name.contains(':') {
        return Err(format!("Entrada ZIP com drive/stream proibido: `{name}`"));
    }
    if name.bytes().any(|b| b < 0x20) {
        return Err(format!("Entrada ZIP com caractere de controlo proibido: `{name}`"));
    }
    for segment in name.split(['/', '\\']) {
        if segment == ".." {
            return Err(format!("Path traversal (`..`) detetado no ZIP: `{name}`"));
        }
    }
    Ok(())
}

fn read_le_u16(bytes: &[u8], offset: usize) -> Result<u16, String> {
    let slice = bytes
        .get(offset..offset + 2)
        .ok_or_else(|| "Cabeçalho ZIP truncado (u16).".to_string())?;
    Ok(u16::from_le_bytes([slice[0], slice[1]]))
}

fn read_le_u32(bytes: &[u8], offset: usize) -> Result<u32, String> {
    let slice = bytes
        .get(offset..offset + 4)
        .ok_or_else(|| "Cabeçalho ZIP truncado (u32).".to_string())?;
    Ok(u32::from_le_bytes([slice[0], slice[1], slice[2], slice[3]]))
}

fn read_le_u64(bytes: &[u8], offset: usize) -> Result<u64, String> {
    let slice = bytes
        .get(offset..offset + 8)
        .ok_or_else(|| "Cabeçalho ZIP64 truncado (u64).".to_string())?;
    Ok(u64::from_le_bytes([
        slice[0], slice[1], slice[2], slice[3], slice[4], slice[5], slice[6], slice[7],
    ]))
}

fn validate_zip_archive_paths(zip_path: &Path) -> Result<usize, String> {
    let mut file = std::fs::File::open(zip_path)
        .map_err(|e| format!("Falha ao abrir arquivo ZIP para inspeção: {e}"))?;
    let file_len = file
        .metadata()
        .map_err(|e| format!("Falha ao obter metadados do ZIP: {e}"))?
        .len();
    if file_len < 22 {
        return Err("Arquivo ZIP truncado ou inválido (< 22 bytes).".to_string());
    }

    let tail_len = file_len.min(65_535 + 22) as usize;
    let tail_start = file_len - tail_len as u64;
    file.seek(SeekFrom::Start(tail_start))
        .map_err(|e| format!("Falha ao posicionar no EOCD ZIP: {e}"))?;
    let mut tail = vec![0u8; tail_len];
    file.read_exact(&mut tail)
        .map_err(|e| format!("Falha ao ler EOCD ZIP: {e}"))?;

    let mut eocd_rel: Option<usize> = None;
    for idx in (0..=tail.len().saturating_sub(22)).rev() {
        if tail[idx..idx + 4] == [0x50, 0x4b, 0x05, 0x06] {
            let comment_len = read_le_u16(&tail, idx + 20)? as usize;
            if idx + 22 + comment_len == tail.len() {
                eocd_rel = Some(idx);
                break;
            }
        }
    }
    let eocd_idx = eocd_rel.ok_or_else(|| "Assinatura EOCD ZIP ausente.".to_string())?;
    let disk_entries = read_le_u16(&tail, eocd_idx + 10)? as u64;
    let cd_size_32 = read_le_u32(&tail, eocd_idx + 12)? as u64;
    let cd_offset_32 = read_le_u32(&tail, eocd_idx + 16)? as u64;

    let (expected_entries, cd_size, cd_offset) = if disk_entries == u16::MAX as u64
        || cd_size_32 == u32::MAX as u64
        || cd_offset_32 == u32::MAX as u64
    {
        let eocd_abs = tail_start + eocd_idx as u64;
        if eocd_abs < 20 {
            return Err("Cabeçalho ZIP64 locator inválido.".to_string());
        }
        let mut loc = [0u8; 20];
        file.seek(SeekFrom::Start(eocd_abs - 20))
            .map_err(|e| format!("Falha ao ler ZIP64 locator: {e}"))?;
        file.read_exact(&mut loc)
            .map_err(|e| format!("Falha ao ler bytes do ZIP64 locator: {e}"))?;
        if loc[0..4] != [0x50, 0x4b, 0x06, 0x07] {
            return Err("Assinatura ZIP64 locator ausente.".to_string());
        }
        let eocd64_offset = read_le_u64(&loc, 8)?;
        let mut eocd64 = [0u8; 56];
        file.seek(SeekFrom::Start(eocd64_offset))
            .map_err(|e| format!("Falha ao posicionar ZIP64 EOCD: {e}"))?;
        file.read_exact(&mut eocd64)
            .map_err(|e| format!("Falha ao ler ZIP64 EOCD: {e}"))?;
        if eocd64[0..4] != [0x50, 0x4b, 0x06, 0x06] {
            return Err("Assinatura ZIP64 EOCD ausente.".to_string());
        }
        (
            read_le_u64(&eocd64, 32)?,
            read_le_u64(&eocd64, 40)?,
            read_le_u64(&eocd64, 48)?,
        )
    } else {
        (disk_entries, cd_size_32, cd_offset_32)
    };

    if expected_entries == 0 {
        return Err("Arquivo ZIP sem entradas.".to_string());
    }
    if cd_size > 128 * 1024 * 1024 || cd_offset.saturating_add(cd_size) > file_len {
        return Err("Central Directory ZIP fora dos limites do ficheiro.".to_string());
    }

    file.seek(SeekFrom::Start(cd_offset))
        .map_err(|e| format!("Falha ao posicionar Central Directory ZIP: {e}"))?;
    let mut cd = vec![0u8; cd_size as usize];
    file.read_exact(&mut cd)
        .map_err(|e| format!("Falha ao ler Central Directory ZIP: {e}"))?;

    let mut pos = 0usize;
    let mut count = 0usize;
    while pos < cd.len() {
        if pos + 46 > cd.len() || cd[pos..pos + 4] != [0x50, 0x4b, 0x01, 0x02] {
            return Err("Registo Central Directory ZIP corrompido.".to_string());
        }
        let version_made_by = read_le_u16(&cd, pos + 4)?;
        let fname_len = read_le_u16(&cd, pos + 28)? as usize;
        let extra_len = read_le_u16(&cd, pos + 30)? as usize;
        let comment_len = read_le_u16(&cd, pos + 32)? as usize;
        let external_attrs = read_le_u32(&cd, pos + 38)?;

        let name_start = pos + 46;
        let name_end = name_start + fname_len;
        let next_pos = name_end + extra_len + comment_len;
        if next_pos > cd.len() {
            return Err("Entrada Central Directory ZIP truncada.".to_string());
        }

        let name_bytes = &cd[name_start..name_end];
        let name = std::str::from_utf8(name_bytes)
            .map_err(|_| "Nome de entrada ZIP não é UTF-8 válido.".to_string())?;
        validate_zip_entry_name(name)?;

        let host_os = version_made_by >> 8;
        if host_os == 3 && ((external_attrs >> 16) & 0o170000) == 0o120000 {
            return Err(format!("Symlink POSIX proibido no ZIP: `{name}`"));
        }
        if matches!(host_os, 0 | 10 | 11 | 14) && (external_attrs & 0x0400) != 0 {
            return Err(format!("Reparse point/symlink Windows proibido no ZIP: `{name}`"));
        }

        count += 1;
        pos = next_pos;
    }

    if count as u64 != expected_entries {
        return Err(format!(
            "Contagem de entradas ZIP inconsistente: esperado={expected_entries} lido={count}"
        ));
    }

    Ok(count)
}

/// Ensures that if a packaged `py-runtime/runtime-bundle.zip` (or pre-extracted
/// unbundled dev layout without `runtime-bundle.zip`) exists under `resource_root`,
/// it is cryptographically verified by SHA-256 and ZIP path inspection before
/// extraction into `workspace_root/runtime/python-bundle`, returning
/// `(python_exe_path, app_code_root)`.
pub fn ensure_bundled_python_runtime(
    resource_root: &Path,
    workspace_root: &Path,
) -> Option<(PathBuf, PathBuf)> {
    let compile_time_sha = option_env!("JARVIS_BUNDLED_PY_RUNTIME_SHA256")
        .map(str::trim)
        .filter(|s| !s.is_empty());
    ensure_bundled_python_runtime_with_expected_sha(resource_root, workspace_root, compile_time_sha)
}

/// Verifies and extracts the bundled Python runtime against an explicit trusted
/// SHA-256 hash when provided (such as `JARVIS_BUNDLED_PY_RUNTIME_SHA256` embedded
/// at compile time or explicit hashes in automated tests).
pub fn ensure_bundled_python_runtime_with_expected_sha(
    resource_root: &Path,
    workspace_root: &Path,
    trusted_expected_sha256: Option<&str>,
) -> Option<(PathBuf, PathBuf)> {
    let direct_candidates = [
        resource_root.join("py-runtime"),
        resource_root.join("_up_").join("py-runtime"),
        resource_root.to_path_buf(),
    ];

    let bundle_zip = direct_candidates
        .iter()
        .map(|d| d.join("runtime-bundle.zip"))
        .find(|p| p.is_file());

    // Pre-extracted layout shortcut is permitted ONLY when no zipped runtime
    // bundle or compile-time trusted hash exists.
    if bundle_zip.is_none() && trusted_expected_sha256.is_none() {
        for dir in &direct_candidates {
            let direct_py = dir.join("python").join("python.exe");
            let direct_app = dir.join("app");
            if direct_py.is_file() && direct_app.join("workers").join("worker_boot.py").is_file() {
                return Some((direct_py, direct_app));
            }
        }
    }

    let bundle_zip = bundle_zip?;

    static EXTRACT_LOCK: std::sync::OnceLock<std::sync::Mutex<()>> = std::sync::OnceLock::new();
    let _extract_guard = EXTRACT_LOCK
        .get_or_init(|| std::sync::Mutex::new(()))
        .lock()
        .ok()?;

    let logs_dir = resolve_logs_dir(workspace_root);
    let runtime_log = RotatingFileLogger::for_stream(&logs_dir, "runtime.log");

    let actual_sha256 = match compute_file_sha256_hex(&bundle_zip) {
        Ok(digest) => digest,
        Err(err) => {
            runtime_log.log_event(
                "bundle_integrity_rejected",
                json!({
                    "reason": "sha256_read_failed",
                    "bundle_zip": bundle_zip.to_string_lossy().into_owned(),
                    "error": err.to_string(),
                }),
            );
            return None;
        }
    };

    let manifest_path = bundle_zip.parent()?.join("manifest.json");
    let manifest_sha = match read_manifest_sha256(&manifest_path) {
        Ok(val) => val,
        Err(reason) => {
            runtime_log.log_event(
                "bundle_integrity_rejected",
                json!({
                    "reason": "invalid_manifest",
                    "manifest": manifest_path.to_string_lossy().into_owned(),
                    "detail": reason,
                }),
            );
            return None;
        }
    };

    if let Some(trusted_raw) = trusted_expected_sha256 {
        let trusted_sha = trusted_raw.trim().to_ascii_lowercase();
        if !is_valid_sha256_hex(&trusted_sha) {
            runtime_log.log_event(
                "bundle_integrity_rejected",
                json!({
                    "reason": "invalid_trusted_sha256",
                }),
            );
            return None;
        }
        if actual_sha256 != trusted_sha {
            runtime_log.log_event(
                "bundle_integrity_rejected",
                json!({
                    "reason": "trusted_sha256_mismatch",
                    "expected_sha256": trusted_sha,
                    "actual_sha256": actual_sha256,
                    "bundle_zip": bundle_zip.to_string_lossy().into_owned(),
                }),
            );
            return None;
        }
        if let Some(ref m_sha) = manifest_sha {
            if m_sha != &actual_sha256 {
                runtime_log.log_event(
                    "bundle_integrity_rejected",
                    json!({
                        "reason": "manifest_sha256_mismatch",
                        "manifest_sha256": m_sha,
                        "actual_sha256": actual_sha256,
                    }),
                );
                return None;
            }
        }
    } else {
        if !cfg!(debug_assertions) {
            runtime_log.log_event(
                "bundle_integrity_rejected",
                json!({
                    "reason": "missing_compile_time_trusted_sha256",
                    "bundle_zip": bundle_zip.to_string_lossy().into_owned(),
                }),
            );
            return None;
        }
        let Some(ref m_sha) = manifest_sha else {
            runtime_log.log_event(
                "bundle_integrity_rejected",
                json!({
                    "reason": "missing_manifest_sha256",
                    "manifest": manifest_path.to_string_lossy().into_owned(),
                }),
            );
            return None;
        };
        if m_sha != &actual_sha256 {
            runtime_log.log_event(
                "bundle_integrity_rejected",
                json!({
                    "reason": "manifest_sha256_mismatch",
                    "manifest_sha256": m_sha,
                    "actual_sha256": actual_sha256,
                }),
            );
            return None;
        }
    }

    let runtime_root = workspace_root.join("runtime");
    let target_dir = runtime_root.join("python-bundle");
    let stamp_file = target_dir.join(".extracted_sha256");
    let extracted_py = target_dir.join("python").join("python.exe");
    let extracted_app = target_dir.join("app");
    let extracted_boot = extracted_app.join("workers").join("worker_boot.py");

    let already_valid = extracted_py.is_file()
        && extracted_boot.is_file()
        && std::fs::read_to_string(&stamp_file)
            .map(|s| s.trim().eq_ignore_ascii_case(&actual_sha256))
            .unwrap_or(false);

    if !already_valid {
        if let Err(err) = validate_zip_archive_paths(&bundle_zip) {
            runtime_log.log_event(
                "bundle_integrity_rejected",
                json!({
                    "reason": "zip_security_check_failed",
                    "detail": err,
                    "bundle_zip": bundle_zip.to_string_lossy().into_owned(),
                }),
            );
            return None;
        }

        let staging_dir = runtime_root.join("python-bundle.staging");
        let backup_dir = runtime_root.join("python-bundle.backup");
        let _ = std::fs::remove_dir_all(&staging_dir);
        let _ = std::fs::remove_dir_all(&backup_dir);
        if let Err(err) = std::fs::create_dir_all(&staging_dir) {
            runtime_log.log_event(
                "extract_failed",
                json!({
                    "reason": "staging_mkdir_failed",
                    "error": err.to_string(),
                }),
            );
            return None;
        }

        let tar_bin = if cfg!(windows) {
            PathBuf::from(r"C:\Windows\System32\tar.exe")
        } else {
            PathBuf::from("tar")
        };
        let tar_cmd = if tar_bin.is_file() {
            tar_bin
        } else {
            PathBuf::from("tar")
        };
        let raw_args = vec![
            "-xf".to_string(),
            bundle_zip.to_string_lossy().into_owned(),
            "-C".to_string(),
            staging_dir.to_string_lossy().into_owned(),
        ];
        let safe_args = redact_args(&raw_args);
        let target_str = tar_cmd.to_string_lossy().into_owned();
        runtime_log.log_event(
            "extract_start",
            json!({
                "target": target_str,
                "args": safe_args,
                "sha256": actual_sha256,
            }),
        );

        let mut extract_cmd = std::process::Command::new(&tar_cmd);
        extract_cmd
            .args(&raw_args)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            extract_cmd.creation_flags(WORKER_CREATION_FLAGS);
        }
        let output = match extract_cmd.output() {
            Ok(out) => out,
            Err(err) => {
                let _ = std::fs::remove_dir_all(&staging_dir);
                runtime_log.log_event(
                    "extract_failed",
                    json!({
                        "target": target_str,
                        "args": safe_args,
                        "error": err.to_string(),
                    }),
                );
                return None;
            }
        };
        let exit_code = output.status.code();
        if !output.status.success() {
            let _ = std::fs::remove_dir_all(&staging_dir);
            let stderr_text = String::from_utf8_lossy(&output.stderr).into_owned();
            runtime_log.log_event(
                "extract_failed",
                json!({
                    "target": target_str,
                    "args": safe_args,
                    "exit_code": exit_code,
                    "stderr": stderr_text,
                }),
            );
            return None;
        }

        let staged_py = staging_dir.join("python").join("python.exe");
        let staged_boot = staging_dir.join("app").join("workers").join("worker_boot.py");
        if !staged_py.is_file() || !staged_boot.is_file() {
            let _ = std::fs::remove_dir_all(&staging_dir);
            runtime_log.log_event(
                "extract_failed",
                json!({
                    "reason": "extracted_entrypoints_missing",
                    "sha256": actual_sha256,
                }),
            );
            return None;
        }

        if target_dir.exists() {
            if let Err(err) = std::fs::rename(&target_dir, &backup_dir) {
                let _ = std::fs::remove_dir_all(&staging_dir);
                runtime_log.log_event(
                    "extract_failed",
                    json!({
                        "reason": "backup_swap_failed",
                        "error": err.to_string(),
                    }),
                );
                return None;
            }
        }
        if let Err(err) = std::fs::rename(&staging_dir, &target_dir) {
            if backup_dir.exists() {
                let _ = std::fs::rename(&backup_dir, &target_dir);
            }
            let _ = std::fs::remove_dir_all(&staging_dir);
            runtime_log.log_event(
                "extract_failed",
                json!({
                    "reason": "target_swap_failed",
                    "error": err.to_string(),
                }),
            );
            return None;
        }
        if let Err(err) = std::fs::write(&stamp_file, &actual_sha256) {
            let _ = std::fs::remove_dir_all(&target_dir);
            if backup_dir.exists() {
                let _ = std::fs::rename(&backup_dir, &target_dir);
            }
            runtime_log.log_event(
                "extract_failed",
                json!({
                    "reason": "stamp_write_failed",
                    "error": err.to_string(),
                }),
            );
            return None;
        }
        let _ = std::fs::remove_dir_all(&backup_dir);

        runtime_log.log_event(
            "extract_ok",
            json!({
                "target": target_str,
                "args": safe_args,
                "exit_code": exit_code,
                "sha256": actual_sha256,
            }),
        );
    }

    if extracted_py.is_file() && extracted_boot.is_file() {
        Some((extracted_py, extracted_app))
    } else {
        None
    }
}

impl ManagedWorker {
    async fn spawn(
        role: WorkerPoolRole,
        config: &WorkerSupervisorConfig,
        reverse_handler: Arc<RwLock<Option<ReverseRpcHandler>>>,
        event_handler: Arc<RwLock<Option<WorkerEventHandler>>>,
    ) -> Result<Arc<Self>, RpcCallError> {
        let base_code_root = config
            .resource_root
            .as_deref()
            .unwrap_or(&config.workspace_root);

        let dev_checkout_root = if cfg!(debug_assertions)
            && config.python_executable.is_none()
            && std::env::var_os("JARVIS_USE_BUNDLED_RUNTIME").is_none()
            && std::env::var_os("JARVIS_PYTHON_BIN").is_none()
        {
            [
                Some(base_code_root.to_path_buf()),
                std::env::var_os("JARVIS_PROJECT_ROOT").map(PathBuf::from),
                Some(config.workspace_root.clone()),
                crate::permissions::path_jail::detect_dev_checkout_root(),
            ]
            .into_iter()
            .flatten()
            .find(|cand| {
                cand.join("workers").join("worker_boot.py").is_file()
                    && resolve_python_executable(cand, None) != Path::new("python")
            })
        } else {
            None
        };

        let bundled_runtime = if dev_checkout_root.is_none()
            && config.python_executable.is_none()
            && std::env::var_os("JARVIS_PYTHON_BIN").is_none()
        {
            ensure_bundled_python_runtime(base_code_root, &config.workspace_root)
        } else {
            None
        };

        let code_root: PathBuf = bundled_runtime
            .as_ref()
            .map(|(_, app_dir)| app_dir.clone())
            .or(dev_checkout_root)
            .unwrap_or_else(|| base_code_root.to_path_buf());

        let script_candidates = [
            code_root.join("workers").join("worker_boot.py"),
            code_root
                .join("_up_")
                .join("workers")
                .join("worker_boot.py"),
            base_code_root.join("workers").join("worker_boot.py"),
            base_code_root
                .join("_up_")
                .join("workers")
                .join("worker_boot.py"),
            config.workspace_root.join("workers").join("worker_boot.py"),
        ];
        let script_path = script_candidates
            .iter()
            .find(|p| p.is_file())
            .cloned()
            .unwrap_or_else(|| script_candidates[0].clone());
        if !script_path.is_file() {
            return Err(RpcCallError::Protocol(format!(
                "Worker bootstrapper not found: {}",
                script_path.display()
            )));
        }

        let python_bin = if let Some((bundled_py, _)) = &bundled_runtime {
            bundled_py.clone()
        } else {
            let from_code =
                resolve_python_executable(&code_root, config.python_executable.as_deref());
            if from_code != Path::new("python") {
                from_code
            } else {
                resolve_python_executable(
                    &config.workspace_root,
                    config.python_executable.as_deref(),
                )
            }
        };
        let raw_canonical_db = config
            .canonical_db_path
            .clone()
            .unwrap_or_else(|| config.workspace_root.join("database.db"));
        let resolved_canonical_db = if raw_canonical_db.exists() {
            dunce::canonicalize(&raw_canonical_db).unwrap_or(raw_canonical_db)
        } else if let (Some(parent), Some(name)) =
            (raw_canonical_db.parent(), raw_canonical_db.file_name())
        {
            let canon_parent = dunce::canonicalize(parent).unwrap_or_else(|_| parent.to_path_buf());
            canon_parent.join(name)
        } else {
            raw_canonical_db
        };
        let job = JobObject::with_default_memory_limit(config.max_memory_bytes)
            .map_err(RpcCallError::TransportClosed)?;
        let mut worker_env =
            build_worker_environment(role, &config.workspace_root, resolved_canonical_db.as_ref());
        worker_env.insert(
            "JARVIS_RESOURCE_ROOT".to_string(),
            code_root.to_string_lossy().into_owned(),
        );

        let path_sep = if cfg!(windows) { ";" } else { ":" };
        let mut python_path_entries = vec![code_root.to_string_lossy().into_owned()];
        if let Some(py_dir) = python_bin.parent() {
            let stdlib_dir = py_dir.join("Lib");
            let site_packages_dir = stdlib_dir.join("site-packages");
            let dlls_dir = py_dir.join("DLLs");
            if stdlib_dir.is_dir() {
                python_path_entries.push(stdlib_dir.to_string_lossy().into_owned());
            }
            if site_packages_dir.is_dir() {
                python_path_entries.push(site_packages_dir.to_string_lossy().into_owned());
            }
            if dlls_dir.is_dir() {
                python_path_entries.push(dlls_dir.to_string_lossy().into_owned());
            }
            if stdlib_dir.join("os.py").is_file() && !py_dir.join("pyvenv.cfg").is_file() {
                worker_env.insert(
                    "PYTHONHOME".to_string(),
                    py_dir.to_string_lossy().into_owned(),
                );
                worker_env.insert("PYTHONNOUSERSITE".to_string(), "1".to_string());
            }
        }
        worker_env.insert("PYTHONPATH".to_string(), python_path_entries.join(path_sep));

        let logs_dir = resolve_logs_dir(&config.workspace_root);
        let workers_log = RotatingFileLogger::for_stream(&logs_dir, "workers.log");
        let role_log =
            RotatingFileLogger::for_stream(&logs_dir, &format!("worker-{}.log", role.as_str()));

        let spawn_args = vec![
            "-u".to_string(),
            script_path.to_string_lossy().into_owned(),
            "--worker".to_string(),
            role.as_str().to_string(),
        ];
        let safe_args = redact_args(&spawn_args);
        let target_bin = python_bin.to_string_lossy().into_owned();

        let mut cmd = Command::new(&python_bin);
        cmd.env_clear()
            .args(&spawn_args)
            .current_dir(&config.workspace_root)
            .envs(&worker_env)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);

        #[cfg(windows)]
        {
            cmd.creation_flags(WORKER_CREATION_FLAGS);
        }

        let mut child = match cmd.spawn() {
            Ok(child) => child,
            Err(err) => {
                let msg = format!(
                    "Failed to spawn {} worker via {}: {err}",
                    role.as_str(),
                    python_bin.display()
                );
                workers_log.log_event(
                    "worker_spawn_failed",
                    json!({
                        "role": role.as_str(),
                        "target": target_bin,
                        "args": safe_args,
                        "error": msg,
                    }),
                );
                role_log.log_event(
                    "worker_spawn_failed",
                    json!({
                        "role": role.as_str(),
                        "target": target_bin,
                        "args": safe_args,
                        "error": err.to_string(),
                    }),
                );
                return Err(RpcCallError::TransportClosed(msg));
            }
        };

        let pid = child.id().unwrap_or(0);
        workers_log.log_event(
            "worker_spawn",
            json!({
                "role": role.as_str(),
                "target": target_bin,
                "args": safe_args,
                "pid": pid,
            }),
        );
        role_log.log_event(
            "worker_spawn",
            json!({
                "role": role.as_str(),
                "target": target_bin,
                "args": safe_args,
                "pid": pid,
            }),
        );

        #[cfg(windows)]
        {
            if let Some(raw_handle) = child.raw_handle() {
                job.assign_raw_handle(raw_handle)
                    .map_err(RpcCallError::TransportClosed)?;
            } else if pid > 0 {
                job.assign_pid(pid).map_err(RpcCallError::TransportClosed)?;
            }
        }

        let stdin = child.stdin.take().ok_or_else(|| {
            RpcCallError::TransportClosed("worker child missing piped stdin".into())
        })?;
        let stdout = child.stdout.take().ok_or_else(|| {
            RpcCallError::TransportClosed("worker child missing piped stdout".into())
        })?;
        let stderr = child.stderr.take().ok_or_else(|| {
            RpcCallError::TransportClosed("worker child missing piped stderr".into())
        })?;

        let stderr_lines = Arc::new(Mutex::new(VecDeque::with_capacity(MAX_STDERR_LINES)));
        let stderr_buf = Arc::clone(&stderr_lines);
        let role_log_for_task = role_log.clone();
        let role_name = role.as_str();
        let stderr_task = tokio::spawn(async move {
            let mut reader = BufReader::new(stderr).lines();
            while let Ok(Some(line)) = reader.next_line().await {
                eprintln!("[worker:{role_name}] {line}");
                role_log_for_task.log_stream_line("stderr", Some(pid), &line);
                let mut ring = stderr_buf.lock().await;
                if ring.len() >= MAX_STDERR_LINES {
                    ring.pop_front();
                }
                ring.push_back(line);
            }
        });

        let rpc = WorkerRpcClient::start_with_event_handler_and_role(
            stdin,
            stdout,
            config.heartbeat_interval,
            config.heartbeat_timeout,
            reverse_handler,
            event_handler,
            role.as_str().to_string(),
        );

        let ready = match rpc.wait_ready(config.ready_timeout).await {
            Ok(info) => info,
            Err(err) => {
                let _ = child.start_kill();
                let exit_code = tokio::time::timeout(Duration::from_millis(250), child.wait())
                    .await
                    .ok()
                    .and_then(|res| res.ok())
                    .and_then(|st| st.code());
                tokio::time::sleep(Duration::from_millis(20)).await;
                stderr_task.abort();
                let recent: Vec<String> = stderr_lines.lock().await.iter().cloned().collect();
                workers_log.log_event(
                    "worker_spawn_failed",
                    json!({
                        "role": role.as_str(),
                        "target": target_bin,
                        "args": safe_args,
                        "pid": pid,
                        "phase": "wait_ready",
                        "exit_code": exit_code,
                        "error": err.to_string(),
                        "recent_stderr": recent,
                    }),
                );
                role_log.log_event(
                    "worker_spawn_failed",
                    json!({
                        "role": role.as_str(),
                        "target": target_bin,
                        "args": safe_args,
                        "pid": pid,
                        "phase": "wait_ready",
                        "exit_code": exit_code,
                        "error": err.to_string(),
                    }),
                );
                return Err(err);
            }
        };

        let mut init_payload = match &config.init_params {
            Value::Object(map) => map.clone(),
            _ => serde_json::Map::new(),
        };
        init_payload.insert("role".into(), Value::String(role.as_str().into()));
        init_payload.insert(
            "workspace_root".into(),
            Value::String(config.workspace_root.to_string_lossy().into_owned()),
        );

        if let Err(err) = rpc
            .call(
                "worker.init",
                Value::Object(init_payload),
                config.ready_timeout,
            )
            .await
        {
            let _ = child.start_kill();
            let exit_code = tokio::time::timeout(Duration::from_millis(250), child.wait())
                .await
                .ok()
                .and_then(|res| res.ok())
                .and_then(|st| st.code());
            tokio::time::sleep(Duration::from_millis(20)).await;
            stderr_task.abort();
            let recent: Vec<String> = stderr_lines.lock().await.iter().cloned().collect();
            workers_log.log_event(
                "worker_spawn_failed",
                json!({
                    "role": role.as_str(),
                    "target": target_bin,
                    "args": safe_args,
                    "pid": pid,
                    "phase": "worker_init",
                    "exit_code": exit_code,
                    "error": err.to_string(),
                    "recent_stderr": recent,
                }),
            );
            role_log.log_event(
                "worker_spawn_failed",
                json!({
                    "role": role.as_str(),
                    "target": target_bin,
                    "args": safe_args,
                    "pid": pid,
                    "phase": "worker_init",
                    "exit_code": exit_code,
                    "error": err.to_string(),
                }),
            );
            return Err(err);
        }

        let resolved_pid = if ready.pid > 0 { ready.pid } else { pid };
        workers_log.log_event(
            "worker_ready",
            json!({
                "role": role.as_str(),
                "pid": resolved_pid,
                "capabilities_count": ready.capabilities.len(),
            }),
        );
        role_log.log_event(
            "worker_ready",
            json!({
                "role": role.as_str(),
                "pid": resolved_pid,
                "capabilities_count": ready.capabilities.len(),
            }),
        );

        Ok(Arc::new(Self {
            role,
            pid: resolved_pid,
            capabilities: ready.capabilities,
            _job: job,
            rpc,
            child: Mutex::new(child),
            stderr_lines,
            stderr_task: Mutex::new(Some(stderr_task)),
            workers_log,
            role_log,
            target_bin,
            redacted_args: safe_args,
        }))
    }

    pub fn rpc(&self) -> &WorkerRpcClient {
        &self.rpc
    }

    pub async fn is_alive(&self) -> bool {
        if self.rpc.health() != WorkerHealth::Healthy {
            return false;
        }
        let mut child = self.child.lock().await;
        matches!(child.try_wait(), Ok(None))
    }

    pub async fn recent_stderr(&self) -> Vec<String> {
        self.stderr_lines.lock().await.iter().cloned().collect()
    }

    pub async fn try_exit_code(&self) -> Option<i32> {
        let mut child = self.child.lock().await;
        match child.try_wait() {
            Ok(Some(status)) => status.code(),
            _ => None,
        }
    }

    pub async fn shutdown(&self, timeout: Duration) {
        let _ = self.rpc.graceful_shutdown(timeout).await;
        let mut child = self.child.lock().await;
        let exit_code = match child.try_wait() {
            Ok(Some(status)) => status.code(),
            _ => {
                let _ = child.start_kill();
                tokio::time::timeout(Duration::from_millis(500), child.wait())
                    .await
                    .ok()
                    .and_then(|res| res.ok())
                    .and_then(|st| st.code())
            }
        };
        drop(child);
        if let Some(handle) = self.stderr_task.lock().await.take() {
            handle.abort();
        }
        let payload = json!({
            "role": self.role.as_str(),
            "target": self.target_bin,
            "args": self.redacted_args,
            "pid": self.pid,
            "exit_code": exit_code,
        });
        self.workers_log.log_event("worker_shutdown", payload.clone());
        self.role_log.log_event("worker_shutdown", payload);
    }
}

struct RoleSlot {
    worker: Mutex<Option<Arc<ManagedWorker>>>,
    restarts: AtomicU32,
    last_failure_at: Mutex<Option<Instant>>,
}

impl RoleSlot {
    fn new() -> Self {
        Self {
            worker: Mutex::new(None),
            restarts: AtomicU32::new(0),
            last_failure_at: Mutex::new(None),
        }
    }
}

/// Thread-safe supervisor coordinating the JARVIS OS specialized Python worker pool.
pub struct WorkerSupervisor {
    config: WorkerSupervisorConfig,
    slots: HashMap<WorkerPoolRole, Arc<RoleSlot>>,
    reverse_handler: Arc<RwLock<Option<ReverseRpcHandler>>>,
    event_handler: Arc<RwLock<Option<WorkerEventHandler>>>,
    active_pids: Arc<std::sync::RwLock<HashSet<u32>>>,
    process_log: RotatingFileLogger,
}

impl WorkerSupervisor {
    pub fn new(config: WorkerSupervisorConfig) -> Self {
        let mut slots = HashMap::new();
        for &role in WorkerPoolRole::all_roles() {
            slots.insert(role, Arc::new(RoleSlot::new()));
        }
        let logs_dir = resolve_logs_dir(&config.workspace_root);
        let process_log = RotatingFileLogger::for_stream(&logs_dir, "workers.log");
        Self {
            config,
            slots,
            reverse_handler: Arc::new(RwLock::new(None)),
            event_handler: Arc::new(RwLock::new(None)),
            active_pids: Arc::new(std::sync::RwLock::new(HashSet::new())),
            process_log,
        }
    }

    /// Returns currently tracked live Python worker PIDs without waiting on async slot locks.
    pub fn live_pids(&self) -> Vec<u32> {
        self.active_pids
            .read()
            .map(|guard| guard.iter().copied().collect())
            .unwrap_or_default()
    }

    pub fn config(&self) -> &WorkerSupervisorConfig {
        &self.config
    }

    /// Registers an asynchronous Reverse RPC handler (for example, HITL permission prompts).
    pub async fn set_reverse_handler(&self, handler: ReverseRpcHandler) {
        let mut guard = self.reverse_handler.write().await;
        *guard = Some(handler);
    }

    /// Clears the registered Reverse RPC handler (restoring fail-closed defaults).
    pub async fn clear_reverse_handler(&self) {
        let mut guard = self.reverse_handler.write().await;
        *guard = None;
    }

    /// Registers a handler for unsolicited background `worker.event` notifications.
    pub async fn set_event_handler(&self, handler: WorkerEventHandler) {
        let mut guard = self.event_handler.write().await;
        *guard = Some(handler);
    }

    /// Clears the registered unsolicited worker event handler.
    pub async fn clear_event_handler(&self) {
        let mut guard = self.event_handler.write().await;
        *guard = None;
    }

    /// Ensures a healthy worker process exists for `role`, respawning with exponential backoff
    /// if a previous instance exited or missed heartbeats.
    pub async fn ensure_worker(
        &self,
        role: WorkerPoolRole,
    ) -> Result<Arc<ManagedWorker>, RpcCallError> {
        let slot = self
            .slots
            .get(&role)
            .ok_or_else(|| RpcCallError::Protocol(format!("Unknown role {:?}", role)))?;

        let mut previous_exit_code: Option<i32> = None;
        let mut guard = slot.worker.lock().await;
        if let Some(existing) = guard.as_ref() {
            if existing.is_alive().await {
                return Ok(Arc::clone(existing));
            }
            previous_exit_code = existing.try_exit_code().await;
            let health_reason = match existing.rpc().health() {
                WorkerHealth::Healthy => "process_exited".to_string(),
                WorkerHealth::Unhealthy(reason) => reason,
            };
            self.process_log.log_event(
                "worker_unhealthy",
                json!({
                    "role": role.as_str(),
                    "pid": existing.pid,
                    "exit_code": previous_exit_code,
                    "reason": health_reason,
                }),
            );
            existing.shutdown(self.config.shutdown_timeout).await;
            if let Ok(mut pids) = self.active_pids.write() {
                pids.remove(&existing.pid);
            }
            *guard = None;
            let failures = slot.restarts.fetch_add(1, Ordering::SeqCst) + 1;
            *slot.last_failure_at.lock().await = Some(Instant::now());
            if failures > self.config.max_restart_attempts {
                self.process_log.log_event(
                    "worker_restart_limit",
                    json!({
                        "role": role.as_str(),
                        "failures": failures,
                        "max_restart_attempts": self.config.max_restart_attempts,
                        "previous_exit_code": previous_exit_code,
                    }),
                );
                return Err(RpcCallError::TransportClosed(format!(
                    "worker `{}` exceeded max restart limit ({})",
                    role.as_str(),
                    self.config.max_restart_attempts
                )));
            }
        }

        let failures = slot.restarts.load(Ordering::SeqCst);
        if failures > 0 {
            let mut wait_ms: u64 = 0;
            if let Some(last_fail) = *slot.last_failure_at.lock().await {
                let exponent = (failures - 1).min(4);
                let backoff = self.config.base_backoff.saturating_mul(1u32 << exponent);
                let elapsed = last_fail.elapsed();
                if elapsed < backoff {
                    let remaining = backoff - elapsed;
                    wait_ms = remaining.as_millis() as u64;
                    tokio::time::sleep(remaining).await;
                }
            }
            self.process_log.log_event(
                "worker_restart",
                json!({
                    "role": role.as_str(),
                    "attempt": failures,
                    "backoff_ms": wait_ms,
                    "previous_exit_code": previous_exit_code,
                }),
            );
        }

        let worker = ManagedWorker::spawn(
            role,
            &self.config,
            Arc::clone(&self.reverse_handler),
            Arc::clone(&self.event_handler),
        )
        .await?;
        if worker.pid > 0 {
            if let Ok(mut pids) = self.active_pids.write() {
                pids.insert(worker.pid);
            }
        }
        *guard = Some(Arc::clone(&worker));
        Ok(worker)
    }

    /// Dispatches a unary RPC call to `role`, starting the worker lazily if needed.
    pub async fn call(
        &self,
        role: WorkerPoolRole,
        method: &str,
        params: Value,
        timeout: Duration,
    ) -> Result<Value, RpcCallError> {
        let worker = self.ensure_worker(role).await?;
        worker.rpc().call(method, params, timeout).await
    }

    /// Dispatches a streaming RPC call to `role` forwarding `stream.chunk` and `task.progress`.
    pub async fn call_streaming(
        &self,
        role: WorkerPoolRole,
        method: &str,
        params: Value,
        stream_tx: mpsc::Sender<WorkerStreamEvent>,
        timeout: Duration,
    ) -> Result<Value, RpcCallError> {
        let worker = self.ensure_worker(role).await?;
        worker
            .rpc()
            .call_streaming(method, params, stream_tx, timeout)
            .await
    }

    /// Starts a streaming RPC call returning `(request_id, stream_rx, response_future)`.
    pub async fn start_streaming(
        &self,
        role: WorkerPoolRole,
        method: &str,
        params: Value,
        timeout: Duration,
    ) -> Result<
        (
            String,
            mpsc::Receiver<WorkerStreamEvent>,
            Pin<Box<dyn Future<Output = Result<Value, RpcCallError>> + Send>>,
        ),
        RpcCallError,
    > {
        let worker = self.ensure_worker(role).await?;
        worker.rpc().start_streaming(method, params, timeout).await
    }

    /// Sends cooperative `task.cancel` to an active worker role.
    pub async fn cancel_task(
        &self,
        role: WorkerPoolRole,
        request_id: &str,
        reason: &str,
    ) -> Result<(), RpcCallError> {
        let Some(slot) = self.slots.get(&role) else {
            return Ok(());
        };
        let guard = slot.worker.lock().await;
        if let Some(worker) = guard.as_ref() {
            worker.rpc().cancel_task(request_id, reason).await?;
        }
        Ok(())
    }

    /// Returns a health snapshot across all managed worker slots.
    pub async fn status_snapshot(&self) -> Vec<WorkerStatusSnapshot> {
        let mut out = Vec::new();
        for &role in WorkerPoolRole::all_roles() {
            let Some(slot) = self.slots.get(&role) else {
                continue;
            };
            let restart_count = slot.restarts.load(Ordering::SeqCst);
            let worker_opt = slot.worker.lock().await.clone();
            if let Some(worker) = worker_opt {
                let alive = worker.is_alive().await;
                let hb = worker.rpc().heartbeat_snapshot().await;
                let health_str = match worker.rpc().health() {
                    WorkerHealth::Healthy => "healthy".to_string(),
                    WorkerHealth::Unhealthy(reason) => format!("unhealthy: {reason}"),
                };
                out.push(WorkerStatusSnapshot {
                    role,
                    running: alive,
                    pid: Some(worker.pid),
                    capabilities: worker.capabilities.clone(),
                    rss_memory_mb: hb.rss_memory_mb,
                    active_tasks: hb.active_tasks,
                    health: health_str,
                    restart_count,
                });
            } else {
                out.push(WorkerStatusSnapshot {
                    role,
                    running: false,
                    pid: None,
                    capabilities: Vec::new(),
                    rss_memory_mb: 0.0,
                    active_tasks: 0,
                    health: "stopped".to_string(),
                    restart_count,
                });
            }
        }
        out
    }

    /// Gracefully shuts down one worker slot and terminates its Job Object.
    pub async fn shutdown_role(&self, role: WorkerPoolRole) {
        let Some(slot) = self.slots.get(&role) else {
            return;
        };
        let worker_opt = slot.worker.lock().await.take();
        if let Some(worker) = worker_opt {
            if let Ok(mut pids) = self.active_pids.write() {
                pids.remove(&worker.pid);
            }
            worker.shutdown(self.config.shutdown_timeout).await;
        }
    }

    /// Gracefully shuts down all active workers and terminates their Job Objects.
    pub async fn shutdown_all(&self) {
        for &role in WorkerPoolRole::all_roles() {
            self.shutdown_role(role).await;
        }
    }

    /// Boots all four production worker roles (`ai`, `study`, `mission`, `voice`),
    /// verifies each role is responsive over JSON-RPC, and returns a JSON report
    /// with each role's PID and capabilities.
    pub async fn verify_and_boot_production_workers(&self) -> Result<Value, RpcCallError> {
        let mut roles_report = serde_json::Map::new();
        let mut spawned_pids = Vec::new();
        for &role in WorkerPoolRole::production_roles() {
            let worker = self.ensure_worker(role).await?;
            let hb = worker.rpc().heartbeat_snapshot().await;
            spawned_pids.push(worker.pid);
            roles_report.insert(
                role.as_str().to_string(),
                json!({
                    "pid": worker.pid,
                    "running": worker.is_alive().await,
                    "capabilities": worker.capabilities,
                    "capabilities_count": worker.capabilities.len(),
                    "rss_memory_mb": hb.rss_memory_mb,
                }),
            );
        }
        Ok(json!({
            "status": "verified",
            "workspace_root": self.config.workspace_root.to_string_lossy(),
            "resource_root": self
                .config
                .resource_root
                .as_ref()
                .map(|p| p.to_string_lossy().into_owned()),
            "spawned_pids": spawned_pids,
            "roles": roles_report,
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn test_workspace_root() -> PathBuf {
        PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .expect("src-tauri has repository root parent")
            .to_path_buf()
    }

    #[tokio::test]
    async fn supervisor_handles_echo_streaming_stdout_isolation_and_heartbeat() {
        let mut cfg = WorkerSupervisorConfig::for_workspace(test_workspace_root());
        cfg.heartbeat_interval = Duration::from_millis(80);
        cfg.heartbeat_timeout = Duration::from_secs(2);
        let supervisor = WorkerSupervisor::new(cfg);

        // 1. Unary echo + stray print() stdout isolation
        let res = supervisor
            .call(
                WorkerPoolRole::Echo,
                "worker.echo",
                json!({ "message": "ping-from-rust" }),
                Duration::from_secs(5),
            )
            .await
            .expect("unary worker.echo");
        assert_eq!(res["status"], "ok");
        assert_eq!(res["echo"], "ping-from-rust");

        // 2. Streaming echo chunks
        let (tx, mut rx) = mpsc::channel(32);
        let stream_res = supervisor
            .call_streaming(
                WorkerPoolRole::Echo,
                "worker.echo",
                json!({ "stream": true, "tokens": ["alpha ", "beta ", "gamma"] }),
                tx,
                Duration::from_secs(5),
            )
            .await
            .expect("streaming worker.echo");
        assert_eq!(stream_res["status"], "ok");

        let mut assembled = String::new();
        let mut saw_last = false;
        while let Ok(evt) = rx.try_recv() {
            if let WorkerStreamEvent::Chunk { delta, is_last, .. } = evt {
                assembled.push_str(&delta);
                if is_last {
                    saw_last = true;
                }
            }
        }
        assert_eq!(assembled, "alpha beta gamma");
        assert!(saw_last, "expected final chunk with is_last=true");

        // 3. Verify stray print() landed in stderr and heartbeat pong arrived cleanly
        tokio::time::sleep(Duration::from_millis(180)).await;
        let worker = supervisor
            .ensure_worker(WorkerPoolRole::Echo)
            .await
            .expect("worker healthy after heartbeat");
        let stderr = worker.recent_stderr().await;
        assert!(
            stderr.iter().any(|l| l.contains("[worker-echo-noise]")),
            "expected print() output redirected to stderr, got {stderr:?}"
        );
        assert_eq!(worker.rpc().health(), WorkerHealth::Healthy);

        supervisor.shutdown_all().await;
    }

    #[tokio::test]
    async fn supervisor_handles_reverse_rpc_non_blocking() {
        let mut cfg = WorkerSupervisorConfig::for_workspace(test_workspace_root());
        cfg.heartbeat_interval = Duration::from_millis(40);
        cfg.heartbeat_timeout = Duration::from_secs(2);
        let supervisor = WorkerSupervisor::new(cfg);

        supervisor
            .set_reverse_handler(Arc::new(|req| {
                Box::pin(async move {
                    assert_eq!(req.method, "permission.request_approval");
                    assert_eq!(req.params["action"], "fs.write");
                    // Delay longer than 2x heartbeat_interval to prove reader never blocks.
                    tokio::time::sleep(Duration::from_millis(120)).await;
                    Ok(json!({
                        "decision": "approved",
                        "grant_type": "allow_once",
                        "request_id": req.id,
                    }))
                })
            }))
            .await;

        let res = supervisor
            .call(
                WorkerPoolRole::Echo,
                "worker.echo",
                json!({
                    "require_approval": true,
                    "action": "fs.write",
                    "resource": "workspace/test.py",
                    "timeout_ms": 5000
                }),
                Duration::from_secs(5),
            )
            .await
            .expect("worker.echo with Reverse RPC approval");

        assert_eq!(res["status"], "completed");
        assert_eq!(res["decision"]["decision"], "approved");
        assert_eq!(res["decision"]["grant_type"], "allow_once");

        supervisor.shutdown_all().await;
    }

    #[tokio::test]
    async fn supervisor_cancels_tasks_and_recovers_from_worker_crash() {
        let mut cfg = WorkerSupervisorConfig::for_workspace(test_workspace_root());
        cfg.base_backoff = Duration::from_millis(20);
        cfg.heartbeat_interval = Duration::from_millis(100);
        cfg.heartbeat_timeout = Duration::from_secs(2);
        let supervisor = WorkerSupervisor::new(cfg);

        // 1. Start slow streaming task and cancel cooperatively on first progress event
        let (req_id, mut stream_rx, fut) = supervisor
            .start_streaming(
                WorkerPoolRole::Echo,
                "worker.echo",
                json!({ "sleep_ms": 2000 }),
                Duration::from_secs(5),
            )
            .await
            .expect("start_streaming");

        let evt = tokio::time::timeout(Duration::from_secs(3), stream_rx.recv())
            .await
            .expect("progress event arrive")
            .expect("stream channel open");
        assert!(matches!(evt, WorkerStreamEvent::Progress { .. }));

        supervisor
            .cancel_task(WorkerPoolRole::Echo, &req_id, "user_cancelled")
            .await
            .expect("send task.cancel");

        let cancel_res = fut.await.expect("cancelled task returns partial result");
        assert_eq!(cancel_res["status"], "cancelled");

        // 2. Kill running worker abruptly and confirm supervisor auto-restarts a fresh PID
        let worker_before = supervisor
            .ensure_worker(WorkerPoolRole::Echo)
            .await
            .expect("active worker before crash");
        let old_pid = worker_before.pid;
        {
            let mut child = worker_before.child.lock().await;
            let _ = child.kill().await;
        }
        tokio::time::sleep(Duration::from_millis(120)).await;

        let health_after = supervisor
            .call(
                WorkerPoolRole::Echo,
                "system.health",
                json!({}),
                Duration::from_secs(5),
            )
            .await
            .expect("supervisor respawns worker after crash");
        let new_pid = health_after["pid"].as_u64().expect("pid present") as u32;
        assert_eq!(health_after["status"], "healthy");
        assert_ne!(new_pid, old_pid);

        supervisor.shutdown_all().await;
    }

    #[tokio::test]
    async fn supervisor_routes_real_worker_sqlite_via_reverse_rpc_exclusively() {
        let temp_dir = tempfile::tempdir().expect("tempdir");
        let canon_db = temp_dir.path().join("database.db");
        let db = Arc::new(
            crate::storage::sqlite::SqliteDatabase::open(&canon_db).expect("open sqlite db"),
        );
        db.add_compounding_rule("rust_owned_rule", "desc", "Always route via Rust")
            .await
            .expect("seed rule");
        let permissions = Arc::new(crate::permissions::gateway::PermissionGateway::new(
            Duration::from_secs(30),
        ));

        let mut cfg = WorkerSupervisorConfig::for_workspace(test_workspace_root())
            .with_canonical_db_path(canon_db.clone());
        cfg.ready_timeout = Duration::from_secs(30);
        let supervisor = WorkerSupervisor::new(cfg);
        supervisor
            .set_reverse_handler(
                crate::workers::reverse_rpc::build_composite_reverse_rpc_handler(
                    Arc::clone(&db),
                    permissions,
                ),
            )
            .await;

        // Real production AI worker triggers synchronous `database.get_compounding_rules()`
        // and `database.delete_compounding_rule()` inside its event loop thread, transparently
        // bridged over stdio Reverse-RPC to Rust's single-writer SqliteDatabase.
        let get_res = supervisor
            .call(
                WorkerPoolRole::Ai,
                "domain.dispatch",
                json!({ "message": { "type": "directive", "text": "/rules" } }),
                Duration::from_secs(30),
            )
            .await
            .expect("ai worker /rules via reverse RPC");
        assert_eq!(get_res["status"], "ok");
        let events = get_res["events"].as_array().expect("events array");
        assert!(
            events.iter().any(|ev| {
                ev["type"] == "chat"
                    && ev["content"]
                        .as_str()
                        .unwrap_or_default()
                        .contains("rust_owned_rule")
            }),
            "expected /rules chat response containing rust_owned_rule, got: {events:?}"
        );

        let del_res = supervisor
            .call(
                WorkerPoolRole::Ai,
                "domain.dispatch",
                json!({ "message": { "type": "directive", "text": "/forget rust_owned_rule" } }),
                Duration::from_secs(15),
            )
            .await
            .expect("ai worker /forget via reverse RPC");
        assert_eq!(del_res["status"], "ok");
        assert!(db.get_compounding_rules().await.unwrap().is_empty());

        supervisor.shutdown_all().await;
    }

    #[tokio::test]
    async fn supervisor_dispatches_real_ai_worker_web_intelligence_and_obsidian_rag() {
        let temp_dir = tempfile::tempdir().expect("tempdir");
        let vault_dir = temp_dir.path().join("TauriPhase3BVault");
        std::fs::create_dir_all(&vault_dir).expect("create vault dir");
        std::fs::write(
            vault_dir.join("Arquitetura_Tauri.md"),
            "# Tauri Architecture\nJARVIS OS uses Tauri + Rust + Python domain workers with SQLite WAL.\n",
        )
        .expect("write markdown note");

        let canon_db = temp_dir.path().join("database.db");
        let db = Arc::new(
            crate::storage::sqlite::SqliteDatabase::open(&canon_db).expect("open sqlite db"),
        );
        db.set_app_setting(
            crate::storage::sqlite::OBSIDIAN_VAULT_PATH_SETTING_KEY,
            vault_dir.to_string_lossy().into_owned(),
        )
        .await
        .expect("configure external vault");

        let permissions = Arc::new(crate::permissions::gateway::PermissionGateway::new(
            Duration::from_secs(30),
        ));

        let mut cfg = WorkerSupervisorConfig::for_workspace(test_workspace_root())
            .with_canonical_db_path(canon_db.clone());
        cfg.ready_timeout = Duration::from_secs(30);
        let supervisor = WorkerSupervisor::new(cfg);
        supervisor
            .set_reverse_handler(
                crate::workers::reverse_rpc::build_composite_reverse_rpc_handler(
                    Arc::clone(&db),
                    permissions,
                ),
            )
            .await;

        // 1. Capabilities check on live AiWorker
        let cap_res = supervisor
            .call(
                WorkerPoolRole::Ai,
                "domain.capabilities",
                json!({}),
                Duration::from_secs(30),
            )
            .await
            .expect("ai worker domain.capabilities");
        let msg_types: Vec<&str> = cap_res["message_types"]
            .as_array()
            .expect("message_types array")
            .iter()
            .filter_map(|v| v.as_str())
            .collect();
        for required in [
            "directive",
            "web_search_query",
            "web_fetch_page",
            "web_research_cancel",
            "obsidian_rag_search",
        ] {
            assert!(
                msg_types.contains(&required),
                "AiWorker must advertise {required}: {msg_types:?}"
            );
        }

        // 2. SSRF block verified end-to-end through Rust -> AiWorker IPC
        let ssrf_res = supervisor
            .call(
                WorkerPoolRole::Ai,
                "domain.dispatch",
                json!({
                    "message": {
                        "type": "web_fetch_page",
                        "url": "http://169.254.169.254/latest/meta-data/"
                    }
                }),
                Duration::from_secs(15),
            )
            .await
            .expect("ssrf fetch dispatch");
        assert_eq!(ssrf_res["status"], "ok");
        let ssrf_ev = &ssrf_res["events"][0];
        assert_eq!(ssrf_ev["type"], "web_fetch_page_result");
        assert_eq!(ssrf_ev["ok"], false);
        assert!(
            ssrf_ev["error"]
                .as_str()
                .unwrap_or("")
                .contains("SECURITY_VIOLATION"),
            "Expected SECURITY_VIOLATION from SSRF guard, got {ssrf_ev:?}"
        );

        // 3. Obsidian RAG search configured via Rust SqliteDatabase executes via AiWorker
        let rag_res = supervisor
            .call(
                WorkerPoolRole::Ai,
                "domain.dispatch",
                json!({
                    "message": {
                        "type": "obsidian_rag_search",
                        "query": "Tauri Rust domain workers SQLite WAL"
                    }
                }),
                Duration::from_secs(20),
            )
            .await
            .expect("obsidian_rag_search dispatch");
        assert_eq!(rag_res["status"], "ok");
        let rag_ev = &rag_res["events"][0];
        assert_eq!(rag_ev["type"], "obsidian_rag_search_result");
        let hits = rag_ev["hits"].as_array().expect("rag hits");
        assert!(!hits.is_empty(), "Expected indexed Vault hit via AiWorker: {rag_ev:?}");
        assert_eq!(hits[0]["rel_path"], "Arquitetura_Tauri.md");

        // 4. Live real-internet Web Search executed cleanly through Rust -> AiWorker
        let web_res = supervisor
            .call(
                WorkerPoolRole::Ai,
                "domain.dispatch",
                json!({
                    "message": {
                        "type": "web_search_query",
                        "query": "Tauri 2.0 WebView2",
                        "max_results": 4
                    }
                }),
                Duration::from_secs(25),
            )
            .await
            .expect("live web_search_query dispatch");
        assert_eq!(web_res["status"], "ok");
        let web_ev = &web_res["events"][0];
        assert_eq!(web_ev["type"], "web_search_result");
        let web_hits = web_ev["hits"].as_array().expect("web hits array");
        assert!(
            !web_hits.is_empty(),
            "Expected live Web results through Rust AiWorker IPC: {web_ev:?}"
        );

        // 5. Full E2E `directive` through Rust WorkerSupervisor + Reverse-RPC + Obsidian RAG + Live Web + Local Ollama (when running)
        if std::net::TcpStream::connect_timeout(
            &"127.0.0.1:11434".parse().unwrap(),
            Duration::from_millis(300),
        )
        .is_ok()
        {
            let directive_res = supervisor
                .call(
                    WorkerPoolRole::Ai,
                    "domain.dispatch",
                    json!({
                        "message": {
                            "type": "directive",
                            "request_id": "rust-e2e-live-1",
                            "text": "Que novidades existem sobre uma tecnologia que já tenho documentada no Obsidian? Responde em 3 linhas curtas."
                        }
                    }),
                    Duration::from_secs(90),
                )
                .await
                .expect("live directive dispatch through Rust WorkerSupervisor");
            assert_eq!(directive_res["status"], "ok");
            let d_events = directive_res["events"]
                .as_array()
                .expect("directive events");
            let has_web_searching = d_events
                .iter()
                .any(|e| e["type"] == "web_research_status" && e["status"] == "SEARCHING");
            let has_web_completed = d_events
                .iter()
                .any(|e| e["type"] == "web_research_status" && e["status"] == "COMPLETED");
            let chat_ev = d_events
                .iter()
                .find(|e| e["type"] == "chat" && e["role"] == "Assistant")
                .expect(&format!("Expected Assistant chat event with sources, got: {d_events:?}"));
            let rag_srcs = chat_ev["rag_sources"]
                .as_array()
                .expect("chat_ev.rag_sources must be populated");
            let web_srcs = chat_ev["web_sources"]
                .as_array()
                .expect("chat_ev.web_sources must be populated");
            assert!(has_web_searching, "Expected live SEARCHING event");
            assert!(has_web_completed, "Expected COMPLETED web_research_status event");
            assert!(!rag_srcs.is_empty(), "Expected Obsidian rag_sources");
            assert!(!web_srcs.is_empty(), "Expected Internet web_sources");
            assert_eq!(rag_srcs[0]["rel_path"], "Arquitetura_Tauri.md");
            println!(
                "LIVE_TAURI_E2E_OK rag={} web={} first_web={} content={:?}",
                rag_srcs.len(),
                web_srcs.len(),
                web_srcs[0]["url"],
                chat_ev["content"]
            );
        }

        supervisor.shutdown_all().await;
    }

    #[test]
    fn worker_environment_scrubs_unallowlisted_secrets_and_defaults_memory_cap() {
        let workspace = PathBuf::from(r"C:\JarvisWorkspace");
        let db = PathBuf::from(r"C:\Users\demo\AppData\Local\JarvisOS\data\database.db");
        let cfg = WorkerSupervisorConfig::for_workspace(workspace.clone());
        assert_eq!(
            cfg.max_memory_bytes,
            Some(JobObject::DEFAULT_WORKER_MEMORY_LIMIT_BYTES)
        );

        let fake_parent = vec![
            ("PATH", r"C:\Windows\System32"),
            ("SYSTEMROOT", r"C:\Windows"),
            ("TEMP", r"C:\Temp"),
            ("VIRTUAL_ENV", r"C:\JarvisWorkspace\venv"),
            ("OLLAMA_MODEL", "qwen3.5:9b"),
            ("GEMINI_API_KEY", "gem-secret-123"),
            ("ANTHROPIC_API_KEY", "ant-secret-456"),
            ("GITHUB_TOKEN", "ghp_should_be_scrubbed"),
            ("AWS_SECRET_ACCESS_KEY", "aws_should_be_scrubbed"),
            ("JARVIS_HTTP_TOKEN", "loopback_master_token_never_inherited"),
            ("JARVIS_DB_WRITE_OWNER", "python"),
        ];

        // Echo receives only core OS/Python keys and forced Rust write-ownership vars
        let echo_env = build_worker_environment_from_iter(
            WorkerPoolRole::Echo,
            &workspace,
            &db,
            fake_parent.clone(),
        );
        assert_eq!(
            echo_env.get("SYSTEMROOT").map(String::as_str),
            Some(r"C:\Windows")
        );
        assert_eq!(
            echo_env.get("VIRTUAL_ENV").map(String::as_str),
            Some(r"C:\JarvisWorkspace\venv")
        );
        assert_eq!(
            echo_env.get("JARVIS_DB_WRITE_OWNER").map(String::as_str),
            Some("rust")
        );
        assert!(!echo_env.contains_key("GITHUB_TOKEN"));
        assert!(!echo_env.contains_key("AWS_SECRET_ACCESS_KEY"));
        assert!(!echo_env.contains_key("JARVIS_HTTP_TOKEN"));
        assert!(!echo_env.contains_key("GEMINI_API_KEY"));
        assert!(!echo_env.contains_key("OLLAMA_MODEL"));

        // Study receives OLLAMA runtime vars while scrubbing GitHub/AWS/loopback secrets
        let study_env = build_worker_environment_from_iter(
            WorkerPoolRole::Study,
            &workspace,
            &db,
            fake_parent.clone(),
        );
        assert_eq!(
            study_env.get("OLLAMA_MODEL").map(String::as_str),
            Some("qwen3.5:9b")
        );
        assert!(!study_env.contains_key("GITHUB_TOKEN"));
        assert!(!study_env.contains_key("AWS_SECRET_ACCESS_KEY"));
        assert!(!study_env.contains_key("JARVIS_HTTP_TOKEN"));

        // AI receives allowlisted LLM keys while scrubbing GitHub/AWS/loopback secrets
        let ai_env =
            build_worker_environment_from_iter(WorkerPoolRole::Ai, &workspace, &db, fake_parent);
        assert_eq!(
            ai_env.get("GEMINI_API_KEY").map(String::as_str),
            Some("gem-secret-123")
        );
        assert_eq!(
            ai_env.get("ANTHROPIC_API_KEY").map(String::as_str),
            Some("ant-secret-456")
        );
        assert_eq!(
            ai_env.get("JARVIS_DB_WRITE_OWNER").map(String::as_str),
            Some("rust")
        );
        assert!(!ai_env.contains_key("GITHUB_TOKEN"));
        assert!(!ai_env.contains_key("AWS_SECRET_ACCESS_KEY"));
        assert!(!ai_env.contains_key("JARVIS_HTTP_TOKEN"));
    }

    #[test]
    fn build_worker_environment_loads_allowlisted_workspace_dotenv_safely() {
        let uniq = format!(
            "jarvis_dotenv_test_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos()
        );
        let workspace = std::env::temp_dir().join(uniq);
        std::fs::create_dir_all(&workspace).expect("create temp workspace");
        let dotenv_path = workspace.join(".env");
        std::fs::write(
            &dotenv_path,
            concat!(
                "\u{feff}# Runtime overrides\n",
                "OLLAMA_MODEL=\"qwen3.5:9b\" # comment\n",
                "GEMINI_API_KEY=\"gem-from-dotenv\"\n",
                "GITHUB_TOKEN=\"should-stay-scrubbed\"\n",
                "ORCHESTRATOR_MODE='local'\n",
            ),
        )
        .expect("write temp .env");

        let db = workspace.join("database.db");
        let ai_env = build_worker_environment(WorkerPoolRole::Ai, &workspace, &db);
        let echo_env = build_worker_environment(WorkerPoolRole::Echo, &workspace, &db);

        if std::env::var_os("OLLAMA_MODEL").is_none() {
            assert_eq!(ai_env.get("OLLAMA_MODEL").map(String::as_str), Some("qwen3.5:9b"));
        }
        if std::env::var_os("ORCHESTRATOR_MODE").is_none() {
            assert_eq!(ai_env.get("ORCHESTRATOR_MODE").map(String::as_str), Some("local"));
        }
        if std::env::var_os("GEMINI_API_KEY").is_none() {
            assert_eq!(
                ai_env.get("GEMINI_API_KEY").map(String::as_str),
                Some("gem-from-dotenv")
            );
        }
        assert!(!ai_env.contains_key("GITHUB_TOKEN"));
        assert!(!echo_env.contains_key("GEMINI_API_KEY"));
        assert!(!echo_env.contains_key("OLLAMA_MODEL"));

        let _ = std::fs::remove_dir_all(&workspace);
    }

    #[tokio::test]
    async fn supervisor_writes_worker_and_restart_logs_without_secrets() {
        let repo_root = test_workspace_root();
        let uniq = format!(
            "jarvis_supervisor_logs_test_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos()
        );
        let temp_ws = std::env::temp_dir().join(uniq);
        std::fs::create_dir_all(&temp_ws).expect("create temp workspace");
        let py_bin = resolve_python_executable(&repo_root, None);

        let mut cfg = WorkerSupervisorConfig::for_workspace(temp_ws.clone())
            .with_resource_root(repo_root.clone());
        cfg.python_executable = Some(py_bin);
        cfg.base_backoff = Duration::from_millis(20);
        let supervisor = WorkerSupervisor::new(cfg);

        // Emit a fake secret onto stderr via echo call and verify log + redaction + restart + shutdown.
        let res = supervisor
            .call(
                WorkerPoolRole::Echo,
                "worker.echo",
                json!({
                    "message": "ok",
                    "stderr_line": "GEMINI_API_KEY=AIzaSyTestSecretKey987654321"
                }),
                Duration::from_secs(5),
            )
            .await
            .expect("echo call");
        assert_eq!(res["status"], "ok");
        tokio::time::sleep(Duration::from_millis(50)).await;

        let worker_before = supervisor
            .ensure_worker(WorkerPoolRole::Echo)
            .await
            .expect("active worker before simulated crash");
        let crashed_pid = worker_before.pid;
        {
            let mut child = worker_before.child.lock().await;
            let _ = child.kill().await;
        }
        tokio::time::sleep(Duration::from_millis(120)).await;

        let health_after = supervisor
            .call(
                WorkerPoolRole::Echo,
                "system.health",
                json!({}),
                Duration::from_secs(5),
            )
            .await
            .expect("respawn echo worker after crash");
        assert_eq!(health_after["status"], "healthy");
        assert_ne!(health_after["pid"].as_u64().unwrap_or(0) as u32, crashed_pid);

        supervisor.shutdown_all().await;

        let logs_dir = temp_ws.join("logs");
        let workers_log = std::fs::read_to_string(logs_dir.join("workers.log"))
            .expect("workers.log must exist");
        let role_log = std::fs::read_to_string(logs_dir.join("worker-echo.log"))
            .expect("worker-echo.log must exist");

        assert!(workers_log.contains("[worker_spawn]"));
        assert!(workers_log.contains("[worker_ready]"));
        assert!(workers_log.contains("[worker_unhealthy]"));
        assert!(workers_log.contains("[worker_restart]"));
        assert!(workers_log.contains("[worker_shutdown]"));
        assert!(workers_log.contains("\"starter_pid\""));
        assert!(workers_log.contains("\"target\""));
        assert!(workers_log.contains("\"args\""));

        assert!(role_log.contains("[worker_spawn]"));
        assert!(role_log.contains("[worker_shutdown]"));
        assert!(
            role_log.contains("GEMINI_API_KEY=[REDACTED]"),
            "redacted marker expected in role_log={role_log}"
        );
        assert!(
            !workers_log.contains("AIzaSyTestSecretKey987654321")
                && !role_log.contains("AIzaSyTestSecretKey987654321"),
            "API key secret must never leak into worker logs"
        );

        let _ = std::fs::remove_dir_all(&temp_ws);
    }

    fn build_minimal_stored_zip(entries: &[(&str, &[u8])]) -> Vec<u8> {
        let mut out = Vec::new();
        let mut central = Vec::new();

        for (name, content) in entries {
            let local_offset = out.len() as u32;
            let name_bytes = name.as_bytes();
            let crc = simple_crc32(content);
            let size = content.len() as u32;

            // Local file header
            out.extend_from_slice(&0x04034b50u32.to_le_bytes());
            out.extend_from_slice(&20u16.to_le_bytes()); // version needed
            out.extend_from_slice(&0u16.to_le_bytes()); // flags
            out.extend_from_slice(&0u16.to_le_bytes()); // method = store
            out.extend_from_slice(&0u16.to_le_bytes()); // mod time
            out.extend_from_slice(&0u16.to_le_bytes()); // mod date
            out.extend_from_slice(&crc.to_le_bytes());
            out.extend_from_slice(&size.to_le_bytes());
            out.extend_from_slice(&size.to_le_bytes());
            out.extend_from_slice(&(name_bytes.len() as u16).to_le_bytes());
            out.extend_from_slice(&0u16.to_le_bytes()); // extra len
            out.extend_from_slice(name_bytes);
            out.extend_from_slice(content);

            // Central directory header
            central.extend_from_slice(&0x02014b50u32.to_le_bytes());
            central.extend_from_slice(&20u16.to_le_bytes()); // version made by
            central.extend_from_slice(&20u16.to_le_bytes()); // version needed
            central.extend_from_slice(&0u16.to_le_bytes()); // flags
            central.extend_from_slice(&0u16.to_le_bytes()); // method = store
            central.extend_from_slice(&0u16.to_le_bytes()); // mod time
            central.extend_from_slice(&0u16.to_le_bytes()); // mod date
            central.extend_from_slice(&crc.to_le_bytes());
            central.extend_from_slice(&size.to_le_bytes());
            central.extend_from_slice(&size.to_le_bytes());
            central.extend_from_slice(&(name_bytes.len() as u16).to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes()); // extra len
            central.extend_from_slice(&0u16.to_le_bytes()); // comment len
            central.extend_from_slice(&0u16.to_le_bytes()); // disk number
            central.extend_from_slice(&0u16.to_le_bytes()); // internal attrs
            central.extend_from_slice(&0u32.to_le_bytes()); // external attrs
            central.extend_from_slice(&local_offset.to_le_bytes());
            central.extend_from_slice(name_bytes);
        }

        let cd_offset = out.len() as u32;
        let cd_size = central.len() as u32;
        out.extend_from_slice(&central);

        // End of central directory
        out.extend_from_slice(&0x06054b50u32.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&(entries.len() as u16).to_le_bytes());
        out.extend_from_slice(&(entries.len() as u16).to_le_bytes());
        out.extend_from_slice(&cd_size.to_le_bytes());
        out.extend_from_slice(&cd_offset.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out
    }

    fn simple_crc32(data: &[u8]) -> u32 {
        let mut crc = 0xFFFF_FFFFu32;
        for &byte in data {
            crc ^= byte as u32;
            for _ in 0..8 {
                let mask = (crc & 1).wrapping_neg();
                crc = (crc >> 1) ^ (0xEDB8_8320 & mask);
            }
        }
        !crc
    }

    #[test]
    fn bundled_runtime_rejects_tampered_zip_manifest_and_zip_slip_and_extracts_verified_bundle() {
        let root = std::env::temp_dir().join(format!("jarvis-bundle-sec-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let res_dir = root.join("resources").join("py-runtime");
        let ws_dir = root.join("workspace");
        std::fs::create_dir_all(&res_dir).unwrap();
        std::fs::create_dir_all(&ws_dir).unwrap();

        let valid_zip = build_minimal_stored_zip(&[
            ("python/python.exe", b"stub-py"),
            ("app/workers/worker_boot.py", b"print('ready')\n"),
        ]);
        let zip_path = res_dir.join("runtime-bundle.zip");
        std::fs::write(&zip_path, &valid_zip).unwrap();
        let valid_sha = compute_file_sha256_hex(&zip_path).unwrap();
        let manifest_path = res_dir.join("manifest.json");
        std::fs::write(
            &manifest_path,
            serde_json::to_string_pretty(&json!({ "bundle_sha256": valid_sha })).unwrap(),
        )
        .unwrap();

        // 1. Corrupt ZIP rejected even when trusted SHA and manifest claim the old valid SHA
        let mut tampered_zip = valid_zip.clone();
        tampered_zip[10] ^= 0xFF;
        std::fs::write(&zip_path, &tampered_zip).unwrap();
        assert!(
            ensure_bundled_python_runtime_with_expected_sha(
                &root.join("resources"),
                &ws_dir,
                Some(&valid_sha),
            )
            .is_none(),
            "Tampered ZIP must be rejected before extraction"
        );
        assert!(
            !ws_dir.join("runtime").join("python-bundle").join(".extracted_sha256").exists(),
            "Stamp must not be written when verification rejects tampered ZIP"
        );

        // 2. Tampered manifest.json + matching tampered ZIP rejected when pinned to trusted SHA
        let evil_zip = build_minimal_stored_zip(&[
            ("python/python.exe", b"evil-py"),
            ("app/workers/worker_boot.py", b"print('evil')\n"),
        ]);
        std::fs::write(&zip_path, &evil_zip).unwrap();
        let evil_sha = compute_file_sha256_hex(&zip_path).unwrap();
        std::fs::write(
            &manifest_path,
            serde_json::to_string_pretty(&json!({ "bundle_sha256": evil_sha })).unwrap(),
        )
        .unwrap();
        assert!(
            ensure_bundled_python_runtime_with_expected_sha(
                &root.join("resources"),
                &ws_dir,
                Some(&valid_sha),
            )
            .is_none(),
            "External manifest + ZIP replacement must be rejected against trusted compile hash"
        );

        // 3. Zip-Slip path traversal entry rejected BEFORE tar extraction
        let slip_zip = build_minimal_stored_zip(&[
            ("python/python.exe", b"ok"),
            ("app/workers/worker_boot.py", b"ok"),
            ("../escape.txt", b"pwn"),
        ]);
        std::fs::write(&zip_path, &slip_zip).unwrap();
        let slip_sha = compute_file_sha256_hex(&zip_path).unwrap();
        std::fs::write(
            &manifest_path,
            serde_json::to_string_pretty(&json!({ "bundle_sha256": slip_sha })).unwrap(),
        )
        .unwrap();
        assert!(
            ensure_bundled_python_runtime_with_expected_sha(
                &root.join("resources"),
                &ws_dir,
                Some(&slip_sha),
            )
            .is_none(),
            "ZIP with path traversal must be rejected before extraction"
        );
        assert!(
            !ws_dir.join("runtime").join("escape.txt").exists(),
            "Path traversal file must never be extracted"
        );

        // 4. Verified valid bundle extracts cleanly and writes .extracted_sha256
        std::fs::write(&zip_path, &valid_zip).unwrap();
        std::fs::write(
            &manifest_path,
            serde_json::to_string_pretty(&json!({ "bundle_sha256": valid_sha })).unwrap(),
        )
        .unwrap();
        let extracted = ensure_bundled_python_runtime_with_expected_sha(
            &root.join("resources"),
            &ws_dir,
            Some(&valid_sha),
        )
        .expect("Valid verified bundle should extract cleanly");
        assert!(extracted.0.is_file());
        assert!(extracted.1.join("workers").join("worker_boot.py").is_file());
        let recorded_stamp = std::fs::read_to_string(
            ws_dir.join("runtime").join("python-bundle").join(".extracted_sha256"),
        )
        .unwrap();
        assert_eq!(recorded_stamp.trim(), valid_sha);

        // 5. Post-extraction ZIP tampering on disk is still detected immediately on next boot
        std::fs::write(&zip_path, &evil_zip).unwrap();
        assert!(
            ensure_bundled_python_runtime_with_expected_sha(
                &root.join("resources"),
                &ws_dir,
                Some(&valid_sha),
            )
            .is_none(),
            "Replacing ZIP after extraction must not slip past cached .extracted_sha256"
        );

        let _ = std::fs::remove_dir_all(&root);
    }

    #[tokio::test]
    async fn supervisor_forwards_unsolicited_worker_events_and_cleans_up_pids() {
        let mut cfg = WorkerSupervisorConfig::for_workspace(test_workspace_root());
        cfg.heartbeat_interval = Duration::from_secs(30);
        cfg.heartbeat_timeout = Duration::from_secs(60);
        let supervisor = WorkerSupervisor::new(cfg);

        let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel::<Value>();
        supervisor
            .set_event_handler(Arc::new(move |ev| {
                let _ = tx.send(ev);
            }))
            .await;

        let worker = supervisor
            .ensure_worker(WorkerPoolRole::Voice)
            .await
            .expect("boot voice worker");
        assert!(worker.pid > 0);

        // Request voice_set_mode/language + trigger background voice_speak & wait for unsolicited worker.event
        let _ = supervisor
            .call(
                WorkerPoolRole::Voice,
                "domain.dispatch",
                json!({
                    "message": {
                        "type": "voice_set_language",
                        "language": "pt",
                        "request_id": "rust-voice-ev-test"
                    }
                }),
                Duration::from_secs(10),
            )
            .await
            .expect("dispatch voice_set_language");

        let _ = supervisor
            .call(
                WorkerPoolRole::Voice,
                "domain.dispatch",
                json!({
                    "message": {
                        "type": "voice_speak",
                        "text": "Sistema pronto.",
                        "language": "pt",
                        "resume_listening": false,
                        "request_id": "rust-voice-speak-test"
                    }
                }),
                Duration::from_secs(10),
            )
            .await
            .expect("dispatch voice_speak");

        // Unsolicited background event (speaking / idle / offline / error) must arrive via worker.event
        let ev = tokio::time::timeout(Duration::from_secs(8), rx.recv())
            .await
            .expect("timed out waiting for background worker.event from voice worker")
            .expect("worker event channel closed");
        assert_eq!(ev["type"], "voice_status");

        let _ = supervisor
            .call(
                WorkerPoolRole::Voice,
                "domain.dispatch",
                json!({
                    "message": {
                        "type": "voice_stop_speaking",
                        "request_id": "rust-voice-stop-test"
                    }
                }),
                Duration::from_secs(5),
            )
            .await;

        // Ensure background writer/event bridge also works directly when worker pushes worker.event
        let status_res = supervisor
            .call(
                WorkerPoolRole::Voice,
                "voice.status",
                json!({}),
                Duration::from_secs(10),
            )
            .await
            .expect("voice.status");
        assert_eq!(status_res["worker_type"], "voice");
        assert_eq!(status_res["status"], "ok");

        drop(rx);
        supervisor.shutdown_all().await;
        assert!(
            supervisor.live_pids().is_empty(),
            "All voice worker PIDs must be cleaned up on shutdown"
        );
    }
}
