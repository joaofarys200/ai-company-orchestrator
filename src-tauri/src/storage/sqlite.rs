//! Exclusive Rust single-writer SQLite actor for `database.db`.
//!
//! Architecture:
//! - One dedicated OS thread (`jarvis-sqlite-writer`) owns the single read-write handle
//!   configured in WAL mode (`busy_timeout=10000`, `foreign_keys=ON`, `synchronous=NORMAL`).
//! - Bounded `mpsc::Sender<WriteJob>(512)` serializes all mutations without `SQLITE_BUSY`.
//! - Concurrent readers open read-only WAL handles (`query_only=ON`) via `spawn_blocking`.

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use chrono::{SecondsFormat, Utc};
use rusqlite::{params, Connection, OpenFlags, OptionalExtension};
use serde::{Deserialize, Serialize};
use tokio::sync::{mpsc, oneshot};

use crate::storage::migrations::{
    apply_migrations, configure_reader_connection, configure_writer_connection,
};

const WRITER_QUEUE_CAPACITY: usize = 512;

pub const OBSIDIAN_VAULT_PATH_SETTING_KEY: &str = "obsidian.vault_path";

/// Synchronous read-only lookup of a persisted application setting from `database.db`.
pub fn read_app_setting_sync(db_path: &Path, key: &str) -> Result<Option<String>, String> {
    if !db_path.is_file() {
        return Ok(None);
    }
    let conn = Connection::open_with_flags(
        db_path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )
    .map_err(|e| format!("Failed to open SQLite reader connection for settings: {e}"))?;
    configure_reader_connection(&conn)?;

    let table_exists: i64 = conn
        .query_row(
            "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'app_settings'",
            [],
            |row| row.get(0),
        )
        .map_err(|e| format!("Failed checking app_settings table: {e}"))?;
    if table_exists == 0 {
        return Ok(None);
    }

    conn.query_row(
        "SELECT value FROM app_settings WHERE key = ?1",
        params![key],
        |row| row.get(0),
    )
    .optional()
    .map_err(|e| format!("read_app_setting_sync query failed: {e}"))
}

type WriteJob = Box<dyn FnOnce(&mut Connection) + Send + 'static>;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct SessionRecord {
    pub id: i64,
    pub name: String,
    pub status: String,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct MessageRecord {
    pub id: i64,
    pub session_id: i64,
    pub sender: String,
    pub role: String,
    pub content: String,
    pub timestamp: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ProjectRecord {
    pub id: i64,
    pub session_id: i64,
    pub name: String,
    pub description: Option<String>,
    pub html_content: Option<String>,
    pub css_content: Option<String>,
    pub js_content: Option<String>,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CompoundingRuleRecord {
    pub id: i64,
    pub rule_key: String,
    pub description: Option<String>,
    pub correction: Option<String>,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ArchitectureMemoryRecord {
    pub id: i64,
    pub module: String,
    pub purpose: Option<String>,
    pub dependencies: Option<String>,
    pub constraints: Option<String>,
    pub updated_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct EngineeringDecisionRecord {
    pub id: i64,
    pub decision: String,
    pub reason: String,
    pub impact: Option<String>,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct StrategicGoalRecord {
    pub id: i64,
    pub goal: String,
    pub criteria: Option<String>,
    pub status: String,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct EventLogRecord {
    pub id: i64,
    pub event_type: String,
    pub details: Option<String>,
    pub timestamp: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ProactiveBriefingRecord {
    pub id: String,
    pub agent_id: String,
    pub title: String,
    pub summary: String,
    pub details_json: String,
    pub severity: String,
    pub read: bool,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct PersonalMemoryRecord {
    pub id: String,
    pub category: String,
    pub title: String,
    pub content: String,
    pub tags: Vec<String>,
    pub source: String,
    pub importance: i64,
    pub pinned: bool,
    pub recall_count: i64,
    pub last_recalled_at: Option<String>,
    pub created_at: String,
    pub updated_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PersonalMemoryUpsert {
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

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct PersonalMemorySettings {
    pub auto_recall_enabled: bool,
    pub auto_capture_enabled: bool,
    pub allow_cloud_context: bool,
}

impl Default for PersonalMemorySettings {
    fn default() -> Self {
        Self {
            auto_recall_enabled: true,
            auto_capture_enabled: true,
            allow_cloud_context: false,
        }
    }
}

pub const SETTING_MEMORY_AUTO_RECALL: &str = "memory.auto_recall_enabled";
pub const SETTING_MEMORY_AUTO_CAPTURE: &str = "memory.auto_capture_enabled";
pub const SETTING_MEMORY_ALLOW_CLOUD: &str = "memory.allow_cloud_context";

fn normalize_memory_category(raw: Option<&str>) -> String {
    match raw
        .unwrap_or("fact")
        .trim()
        .to_ascii_lowercase()
        .as_str()
    {
        "preference" | "preferencia" | "preferência" => "preference".to_string(),
        "project" | "projeto" | "codigo" | "código" => "project".to_string(),
        "study" | "estudo" | "estudos" | "exame" | "cadeira" => "study".to_string(),
        "workflow" | "rotina" | "ferramenta" => "workflow".to_string(),
        _ => "fact".to_string(),
    }
}

fn fold_pt_diacritics(input: &str) -> String {
    input
        .to_lowercase()
        .chars()
        .map(|ch| match ch {
            'á' | 'à' | 'â' | 'ã' | 'ä' => 'a',
            'é' | 'è' | 'ê' | 'ë' => 'e',
            'í' | 'ì' | 'î' | 'ï' => 'i',
            'ó' | 'ò' | 'ô' | 'õ' | 'ö' => 'o',
            'ú' | 'ù' | 'û' | 'ü' => 'u',
            'ç' => 'c',
            'ñ' => 'n',
            other => other,
        })
        .collect()
}

fn tokenize_memory_text(input: &str) -> BTreeSet<String> {
    const STOPWORDS: &[&str] = &[
        "para", "como", "esta", "este", "isso", "aqui", "onde", "sobre", "mais", "muito",
        "com", "sem", "das", "dos", "que", "uma", "uns", "umas", "pelo", "pela", "the",
        "and", "for", "with", "that", "this", "from", "have", "what", "when", "your",
    ];
    let folded = fold_pt_diacritics(input);
    folded
        .split(|c: char| !c.is_ascii_alphanumeric())
        .filter(|tok| tok.len() >= 3 && !STOPWORDS.contains(tok))
        .map(ToOwned::to_owned)
        .collect()
}

fn parse_tags_json(raw: &str) -> Vec<String> {
    serde_json::from_str::<Vec<String>>(raw).unwrap_or_default()
}

fn sanitize_memory_tags(tags: Vec<String>) -> Vec<String> {
    let mut seen = BTreeSet::new();
    let mut out = Vec::new();
    for raw in tags {
        let clean = raw
            .trim()
            .trim_start_matches('#')
            .chars()
            .take(32)
            .collect::<String>()
            .trim()
            .to_lowercase();
        if !clean.is_empty() && seen.insert(clean.clone()) {
            out.push(clean);
            if out.len() >= 8 {
                break;
            }
        }
    }
    out
}

/// Normalizes sender aliases identically to `backend/message_protocol.py`.
pub fn normalize_canonical_sender(sender: &str) -> String {
    let trimmed = sender.trim();
    if trimmed.is_empty() {
        return "SISTEMA".to_string();
    }
    match trimmed.to_ascii_uppercase().as_str() {
        "OPENCLAW" | "OPEN_CLAW" | "JARVIS" | "ASSISTANT" | "AI" | "ORCHESTRATOR"
        | "ORQUESTRADOR" => "JARVIS".to_string(),
        "CLIENTE" | "USER" | "UTILIZADOR" | "CEO" => "CLIENTE".to_string(),
        "SISTEMA" | "SYSTEM" => "SISTEMA".to_string(),
        _ => trimmed.to_string(),
    }
}

fn utc_now_iso() -> String {
    Utc::now().to_rfc3339_opts(SecondsFormat::Micros, true)
}

fn unix_now_seconds_f64() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct RhoTrajectoryOutcome {
    pub trajectory_id: i64,
    pub failure_count: i64,
    pub synthesized_rule: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct RuntimeDbMetrics {
    pub sqlite_online: bool,
    pub total_sessions: i64,
    pub total_events_in_log: i64,
}

fn find_longest_match(
    a: &[char],
    b: &[char],
    alo: usize,
    ahi: usize,
    blo: usize,
    bhi: usize,
) -> (usize, usize, usize) {
    let mut besti = alo;
    let mut bestj = blo;
    let mut bestsize = 0usize;
    let mut j2len: std::collections::HashMap<usize, usize> = std::collections::HashMap::new();
    for (i_off, &ch_a) in a[alo..ahi].iter().enumerate() {
        let i = alo + i_off;
        let mut newj2len: std::collections::HashMap<usize, usize> =
            std::collections::HashMap::new();
        for (j_off, &ch_b) in b[blo..bhi].iter().enumerate() {
            if ch_a != ch_b {
                continue;
            }
            let j = blo + j_off;
            let prev = j
                .checked_sub(1)
                .and_then(|p| j2len.get(&p).copied())
                .unwrap_or(0);
            let k = prev + 1;
            newj2len.insert(j, k);
            if k > bestsize {
                besti = i + 1 - k;
                bestj = j + 1 - k;
                bestsize = k;
            }
        }
        j2len = newj2len;
    }
    (besti, bestj, bestsize)
}

fn matching_character_count(a: &[char], b: &[char]) -> usize {
    let mut queue = vec![(0usize, a.len(), 0usize, b.len())];
    let mut total = 0usize;
    while let Some((alo, ahi, blo, bhi)) = queue.pop() {
        let (i, j, k) = find_longest_match(a, b, alo, ahi, blo, bhi);
        if k > 0 {
            total += k;
            if alo < i && blo < j {
                queue.push((alo, i, blo, j));
            }
            if i + k < ahi && j + k < bhi {
                queue.push((i + k, ahi, j + k, bhi));
            }
        }
    }
    total
}

/// Computes normalized alphanumeric + Latin-1 similarity identical to Python `database.get_similarity`.
pub fn normalized_similarity(s1: &str, s2: &str) -> f64 {
    fn clean(s: &str) -> Vec<char> {
        s.to_lowercase()
            .chars()
            .filter(|ch| matches!(ch, 'a'..='z' | '0'..='9' | '\u{00C0}'..='\u{00FF}'))
            .collect()
    }
    let c1 = clean(s1);
    let c2 = clean(s2);
    if c1.is_empty() || c2.is_empty() {
        return 0.0;
    }
    let matches = matching_character_count(&c1, &c2);
    (2.0 * matches as f64) / ((c1.len() + c2.len()) as f64)
}

fn ensure_rho_schema_on_conn(conn: &Connection) -> Result<(), String> {
    conn.execute_batch(
        "
        CREATE TABLE IF NOT EXISTS model_trajectories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id TEXT NOT NULL,
            task_profile TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            status TEXT NOT NULL,
            attempts_count INTEGER NOT NULL,
            failure_reason TEXT,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS rho_compounding_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_profile TEXT NOT NULL,
            rule_text TEXT NOT NULL,
            failure_trigger TEXT NOT NULL,
            occurrences INTEGER DEFAULT 1,
            created_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_model_trajectories_pattern
        ON model_trajectories (task_profile, failure_reason, created_at);
        CREATE INDEX IF NOT EXISTS idx_rho_rules_task_profile_id
        ON rho_compounding_rules (task_profile, id DESC);
        ",
    )
    .map_err(|e| format!("ensure_rho_schema failed: {e}"))
}

#[derive(Clone)]
pub struct SqliteDatabase {
    db_path: Arc<PathBuf>,
    write_tx: mpsc::Sender<WriteJob>,
}

impl std::fmt::Debug for SqliteDatabase {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SqliteDatabase")
            .field("db_path", &self.db_path)
            .finish()
    }
}

impl SqliteDatabase {
    /// Opens or initializes `db_path` using an exclusive WAL single-writer OS thread.
    pub fn open(db_path: impl AsRef<Path>) -> Result<Self, String> {
        let path = db_path.as_ref().to_path_buf();
        if let Some(parent) = path.parent() {
            if !parent.as_os_str().is_empty() {
                std::fs::create_dir_all(parent).map_err(|e| {
                    format!(
                        "Failed to create SQLite parent directory {}: {e}",
                        parent.display()
                    )
                })?;
            }
        }

        let (write_tx, mut write_rx) = mpsc::channel::<WriteJob>(WRITER_QUEUE_CAPACITY);
        let (init_tx, init_rx) = std::sync::mpsc::channel::<Result<(), String>>();
        let thread_path = path.clone();

        std::thread::Builder::new()
            .name("jarvis-sqlite-writer".to_string())
            .spawn(move || {
                let open_res = Connection::open_with_flags(
                    &thread_path,
                    OpenFlags::SQLITE_OPEN_READ_WRITE
                        | OpenFlags::SQLITE_OPEN_CREATE
                        | OpenFlags::SQLITE_OPEN_NO_MUTEX,
                )
                .map_err(|e| {
                    format!(
                        "Failed to open SQLite writer connection at {}: {e}",
                        thread_path.display()
                    )
                });

                let mut conn = match open_res {
                    Ok(mut c) => {
                        if let Err(err) = configure_writer_connection(&c)
                            .and_then(|_| apply_migrations(&mut c).map(|_| ()))
                        {
                            let _ = init_tx.send(Err(err));
                            return;
                        }
                        let _ = init_tx.send(Ok(()));
                        c
                    }
                    Err(err) => {
                        let _ = init_tx.send(Err(err));
                        return;
                    }
                };

                while let Some(job) = write_rx.blocking_recv() {
                    job(&mut conn);
                }
            })
            .map_err(|e| format!("Failed to spawn SQLite writer thread: {e}"))?;

        init_rx
            .recv()
            .map_err(|e| format!("SQLite writer thread aborted during startup: {e}"))??;

        Ok(Self {
            db_path: Arc::new(path),
            write_tx,
        })
    }

    pub fn database_path(&self) -> &Path {
        self.db_path.as_path()
    }

    /// Executes an exclusive write closure on the single-writer thread.
    pub async fn write_with<T, F>(&self, op: F) -> Result<T, String>
    where
        T: Send + 'static,
        F: FnOnce(&mut Connection) -> Result<T, String> + Send + 'static,
    {
        let (tx, rx) = oneshot::channel();
        let job: WriteJob = Box::new(move |conn| {
            let _ = tx.send(op(conn));
        });
        self.write_tx
            .send(job)
            .await
            .map_err(|_| "SQLite writer channel closed".to_string())?;
        rx.await
            .map_err(|_| "SQLite writer task dropped response".to_string())?
    }

    /// Executes a concurrent read-only WAL query via `tokio::task::spawn_blocking`.
    pub async fn read_with<T, F>(&self, op: F) -> Result<T, String>
    where
        T: Send + 'static,
        F: FnOnce(&Connection) -> Result<T, String> + Send + 'static,
    {
        let path = Arc::clone(&self.db_path);
        tokio::task::spawn_blocking(move || {
            let conn = Connection::open_with_flags(
                path.as_path(),
                OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
            )
            .map_err(|e| format!("Failed to open SQLite reader connection: {e}"))?;
            configure_reader_connection(&conn)?;
            op(&conn)
        })
        .await
        .map_err(|e| format!("SQLite reader task failed: {e}"))?
    }

    pub async fn schema_version(&self) -> Result<i64, String> {
        self.read_with(|conn| {
            conn.query_row("PRAGMA user_version", [], |row| row.get(0))
                .map_err(|e| e.to_string())
        })
        .await
    }

    pub async fn journal_mode(&self) -> Result<String, String> {
        self.read_with(|conn| {
            conn.query_row("PRAGMA journal_mode", [], |row| row.get(0))
                .map_err(|e| e.to_string())
        })
        .await
    }

    pub async fn integrity_check(&self) -> Result<String, String> {
        self.read_with(|conn| {
            conn.query_row("PRAGMA integrity_check", [], |row| row.get(0))
                .map_err(|e| e.to_string())
        })
        .await
    }

    pub async fn create_session(&self, name: impl Into<String>) -> Result<SessionRecord, String> {
        let name = name.into();
        let created_at = utc_now_iso();
        self.write_with(move |conn| {
            conn.execute(
                "INSERT INTO sessions (name, status, created_at) VALUES (?1, 'idle', ?2)",
                params![name, created_at],
            )
            .map_err(|e| format!("create_session failed: {e}"))?;
            let id = conn.last_insert_rowid();
            Ok(SessionRecord {
                id,
                name,
                status: "idle".to_string(),
                created_at,
            })
        })
        .await
    }

    pub async fn get_session(&self, session_id: i64) -> Result<Option<SessionRecord>, String> {
        self.read_with(move |conn| {
            conn.query_row(
                "SELECT id, name, COALESCE(status, 'idle'), created_at FROM sessions WHERE id = ?1",
                params![session_id],
                |row| {
                    Ok(SessionRecord {
                        id: row.get(0)?,
                        name: row.get(1)?,
                        status: row.get(2)?,
                        created_at: row.get(3)?,
                    })
                },
            )
            .optional()
            .map_err(|e| format!("get_session failed: {e}"))
        })
        .await
    }

    pub async fn list_sessions(&self, limit: i64) -> Result<Vec<SessionRecord>, String> {
        let clamped = limit.clamp(1, 500);
        self.read_with(move |conn| {
            let mut stmt = conn
                .prepare(
                    "SELECT id, name, COALESCE(status, 'idle'), created_at
                     FROM sessions ORDER BY id DESC LIMIT ?1",
                )
                .map_err(|e| format!("list_sessions prepare failed: {e}"))?;
            let rows = stmt
                .query_map(params![clamped], |row| {
                    Ok(SessionRecord {
                        id: row.get(0)?,
                        name: row.get(1)?,
                        status: row.get(2)?,
                        created_at: row.get(3)?,
                    })
                })
                .map_err(|e| format!("list_sessions query failed: {e}"))?;
            rows.collect::<Result<Vec<_>, _>>()
                .map_err(|e| format!("list_sessions collect failed: {e}"))
        })
        .await
    }

    pub async fn update_session_status(
        &self,
        session_id: i64,
        status: impl Into<String>,
    ) -> Result<bool, String> {
        let status = status.into();
        self.write_with(move |conn| {
            let changed = conn
                .execute(
                    "UPDATE sessions SET status = ?1 WHERE id = ?2",
                    params![status, session_id],
                )
                .map_err(|e| format!("update_session_status failed: {e}"))?;
            Ok(changed > 0)
        })
        .await
    }

    pub async fn add_message(
        &self,
        session_id: i64,
        sender: &str,
        role: impl Into<String>,
        content: impl Into<String>,
    ) -> Result<MessageRecord, String> {
        let canonical_sender = normalize_canonical_sender(sender);
        let role = role.into();
        let content = content.into();
        let timestamp = utc_now_iso();

        self.write_with(move |conn| {
            conn.execute(
                "INSERT INTO messages (session_id, sender, role, content, timestamp)
                 VALUES (?1, ?2, ?3, ?4, ?5)",
                params![session_id, canonical_sender, role, content, timestamp],
            )
            .map_err(|e| format!("add_message failed: {e}"))?;
            let id = conn.last_insert_rowid();
            Ok(MessageRecord {
                id,
                session_id,
                sender: canonical_sender,
                role,
                content,
                timestamp,
            })
        })
        .await
    }

    pub async fn list_messages(
        &self,
        session_id: i64,
        limit: i64,
    ) -> Result<Vec<MessageRecord>, String> {
        let clamped = limit.clamp(1, 2000);
        self.read_with(move |conn| {
            let mut stmt = conn
                .prepare(
                    "SELECT id, session_id, sender, role, content, timestamp
                     FROM messages WHERE session_id = ?1 ORDER BY id ASC LIMIT ?2",
                )
                .map_err(|e| format!("list_messages prepare failed: {e}"))?;
            let rows = stmt
                .query_map(params![session_id, clamped], |row| {
                    Ok(MessageRecord {
                        id: row.get(0)?,
                        session_id: row.get(1)?,
                        sender: row.get(2)?,
                        role: row.get(3)?,
                        content: row.get(4)?,
                        timestamp: row.get(5)?,
                    })
                })
                .map_err(|e| format!("list_messages query failed: {e}"))?;
            rows.collect::<Result<Vec<_>, _>>()
                .map_err(|e| format!("list_messages collect failed: {e}"))
        })
        .await
    }

    pub async fn save_project(
        &self,
        session_id: i64,
        name: impl Into<String>,
        description: Option<String>,
        html: Option<String>,
        css: Option<String>,
        js: Option<String>,
    ) -> Result<ProjectRecord, String> {
        let name = name.into();
        self.write_with(move |conn| {
            let existing_id: Option<i64> = conn
                .query_row(
                    "SELECT id FROM projects WHERE session_id = ?1 ORDER BY id DESC LIMIT 1",
                    params![session_id],
                    |row| row.get(0),
                )
                .optional()
                .map_err(|e| format!("save_project lookup failed: {e}"))?;

            if let Some(id) = existing_id {
                conn.execute(
                    "UPDATE projects
                     SET name = ?1, description = ?2, html_content = ?3, css_content = ?4, js_content = ?5
                     WHERE session_id = ?6",
                    params![name, description, html, css, js, session_id],
                )
                .map_err(|e| format!("save_project update failed: {e}"))?;

                let created_at: String = conn
                    .query_row(
                        "SELECT created_at FROM projects WHERE id = ?1",
                        params![id],
                        |row| row.get(0),
                    )
                    .map_err(|e| format!("save_project fetch created_at failed: {e}"))?;

                Ok(ProjectRecord {
                    id,
                    session_id,
                    name,
                    description,
                    html_content: html,
                    css_content: css,
                    js_content: js,
                    created_at,
                })
            } else {
                let created_at = utc_now_iso();
                conn.execute(
                    "INSERT INTO projects
                     (session_id, name, description, html_content, css_content, js_content, created_at)
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
                    params![session_id, name, description, html, css, js, created_at],
                )
                .map_err(|e| format!("save_project insert failed: {e}"))?;
                let id = conn.last_insert_rowid();
                Ok(ProjectRecord {
                    id,
                    session_id,
                    name,
                    description,
                    html_content: html,
                    css_content: css,
                    js_content: js,
                    created_at,
                })
            }
        })
        .await
    }

    pub async fn get_project_by_session(
        &self,
        session_id: i64,
    ) -> Result<Option<ProjectRecord>, String> {
        self.read_with(move |conn| {
            conn.query_row(
                "SELECT id, session_id, name, description, html_content, css_content, js_content, created_at
                 FROM projects WHERE session_id = ?1 ORDER BY id DESC LIMIT 1",
                params![session_id],
                |row| {
                    Ok(ProjectRecord {
                        id: row.get(0)?,
                        session_id: row.get(1)?,
                        name: row.get(2)?,
                        description: row.get(3)?,
                        html_content: row.get(4)?,
                        css_content: row.get(5)?,
                        js_content: row.get(6)?,
                        created_at: row.get(7)?,
                    })
                },
            )
            .optional()
            .map_err(|e| format!("get_project_by_session failed: {e}"))
        })
        .await
    }

    pub async fn list_projects(&self, limit: i64) -> Result<Vec<ProjectRecord>, String> {
        let clamped = limit.clamp(1, 200);
        self.read_with(move |conn| {
            let mut stmt = conn
                .prepare(
                    "SELECT id, session_id, name, description, html_content, css_content, js_content, created_at
                     FROM projects ORDER BY id DESC LIMIT ?1",
                )
                .map_err(|e| format!("list_projects prepare failed: {e}"))?;
            let rows = stmt
                .query_map(params![clamped], |row| {
                    Ok(ProjectRecord {
                        id: row.get(0)?,
                        session_id: row.get(1)?,
                        name: row.get(2)?,
                        description: row.get(3)?,
                        html_content: row.get(4)?,
                        css_content: row.get(5)?,
                        js_content: row.get(6)?,
                        created_at: row.get(7)?,
                    })
                })
                .map_err(|e| format!("list_projects query failed: {e}"))?;
            rows.collect::<Result<Vec<_>, _>>()
                .map_err(|e| format!("list_projects collect failed: {e}"))
        })
        .await
    }

    pub async fn add_compounding_rule(
        &self,
        rule_key: impl Into<String>,
        description: impl Into<String>,
        correction: impl Into<String>,
    ) -> Result<(), String> {
        let rule_key = rule_key.into();
        let description = description.into();
        let correction = correction.into();
        let created_at = utc_now_iso();
        self.write_with(move |conn| {
            let existing: Vec<(Option<String>, Option<String>)> = {
                let mut stmt = conn
                    .prepare("SELECT rule_key, correction FROM compounding_memory ORDER BY id ASC")
                    .map_err(|e| format!("add_compounding_rule scan failed: {e}"))?;
                let rows = stmt
                    .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))
                    .map_err(|e| format!("add_compounding_rule query failed: {e}"))?;
                rows.collect::<Result<Vec<_>, _>>()
                    .map_err(|e| format!("add_compounding_rule collect failed: {e}"))?
            };

            let target_key_lower = rule_key.to_lowercase();
            for (ext_key_opt, ext_corr_opt) in existing {
                let Some(ext_key) = ext_key_opt else {
                    continue;
                };
                let ext_corr = ext_corr_opt.unwrap_or_default();
                if target_key_lower == ext_key.to_lowercase()
                    || normalized_similarity(&correction, &ext_corr) > 0.75
                    || normalized_similarity(&rule_key, &ext_key) > 0.85
                {
                    conn.execute(
                        "UPDATE compounding_memory
                         SET description = ?1, correction = ?2, created_at = ?3
                         WHERE rule_key = ?4",
                        params![description, correction, created_at, ext_key],
                    )
                    .map_err(|e| format!("add_compounding_rule update failed: {e}"))?;
                    return Ok(());
                }
            }

            conn.execute(
                "INSERT INTO compounding_memory (rule_key, description, correction, created_at)
                 VALUES (?1, ?2, ?3, ?4)",
                params![rule_key, description, correction, created_at],
            )
            .map_err(|e| format!("add_compounding_rule failed: {e}"))?;
            Ok(())
        })
        .await
    }

    pub async fn get_compounding_rules(&self) -> Result<Vec<CompoundingRuleRecord>, String> {
        self.read_with(|conn| {
            let mut stmt = conn
                .prepare(
                    "SELECT id, COALESCE(rule_key, ''), description, correction, created_at
                     FROM compounding_memory ORDER BY id DESC",
                )
                .map_err(|e| format!("get_compounding_rules prepare failed: {e}"))?;
            let rows = stmt
                .query_map([], |row| {
                    Ok(CompoundingRuleRecord {
                        id: row.get(0)?,
                        rule_key: row.get(1)?,
                        description: row.get(2)?,
                        correction: row.get(3)?,
                        created_at: row.get(4)?,
                    })
                })
                .map_err(|e| format!("get_compounding_rules query failed: {e}"))?;
            rows.collect::<Result<Vec<_>, _>>()
                .map_err(|e| format!("get_compounding_rules collect failed: {e}"))
        })
        .await
    }

    pub async fn delete_compounding_rule(
        &self,
        rule_key: impl Into<String>,
    ) -> Result<bool, String> {
        let rule_key = rule_key.into();
        self.write_with(move |conn| {
            let deleted = conn
                .execute(
                    "DELETE FROM compounding_memory WHERE rule_key = ?1",
                    params![rule_key],
                )
                .map_err(|e| format!("delete_compounding_rule failed: {e}"))?;
            Ok(deleted > 0)
        })
        .await
    }

    pub async fn add_architecture_memory(
        &self,
        module: impl Into<String>,
        purpose: impl Into<String>,
        dependencies: impl Into<String>,
        constraints: impl Into<String>,
    ) -> Result<(), String> {
        let module = module.into();
        let purpose = purpose.into();
        let dependencies = dependencies.into();
        let constraints = constraints.into();
        let updated_at = utc_now_iso();

        self.write_with(move |conn| {
            let existing: Option<(Option<String>, Option<String>, Option<String>)> = conn
                .query_row(
                    "SELECT purpose, dependencies, constraints FROM architecture_memory WHERE module = ?1",
                    params![module],
                    |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
                )
                .optional()
                .map_err(|e| format!("add_architecture_memory lookup failed: {e}"))?;

            if let Some((ext_purpose, ext_deps, ext_const)) = existing {
                let merged_purpose = if purpose.trim().is_empty() {
                    ext_purpose.unwrap_or_default()
                } else {
                    purpose
                };

                let mut deps_set = BTreeSet::new();
                for raw in ext_deps.unwrap_or_default().split(',') {
                    let s = raw.trim();
                    if !s.is_empty() {
                        deps_set.insert(s.to_string());
                    }
                }
                for raw in dependencies.split(',') {
                    let s = raw.trim();
                    if !s.is_empty() {
                        deps_set.insert(s.to_string());
                    }
                }
                let merged_deps = deps_set.into_iter().collect::<Vec<_>>().join(", ");

                let mut merged_const = ext_const.unwrap_or_default();
                if !constraints.trim().is_empty() && !merged_const.contains(constraints.trim()) {
                    if !merged_const.is_empty() {
                        merged_const.push_str("; ");
                    }
                    merged_const.push_str(constraints.trim());
                }

                conn.execute(
                    "UPDATE architecture_memory
                     SET purpose = ?1, dependencies = ?2, constraints = ?3, updated_at = ?4
                     WHERE module = ?5",
                    params![merged_purpose, merged_deps, merged_const, updated_at, module],
                )
                .map_err(|e| format!("add_architecture_memory update failed: {e}"))?;
            } else {
                conn.execute(
                    "INSERT INTO architecture_memory
                     (module, purpose, dependencies, constraints, updated_at)
                     VALUES (?1, ?2, ?3, ?4, ?5)",
                    params![module, purpose, dependencies, constraints, updated_at],
                )
                .map_err(|e| format!("add_architecture_memory insert failed: {e}"))?;
            }
            Ok(())
        })
        .await
    }

    pub async fn get_architecture_memory(&self) -> Result<Vec<ArchitectureMemoryRecord>, String> {
        self.read_with(|conn| {
            let mut stmt = conn
                .prepare(
                    "SELECT id, module, purpose, dependencies, constraints, updated_at
                     FROM architecture_memory ORDER BY module ASC",
                )
                .map_err(|e| format!("get_architecture_memory prepare failed: {e}"))?;
            let rows = stmt
                .query_map([], |row| {
                    Ok(ArchitectureMemoryRecord {
                        id: row.get(0)?,
                        module: row.get(1)?,
                        purpose: row.get(2)?,
                        dependencies: row.get(3)?,
                        constraints: row.get(4)?,
                        updated_at: row.get(5)?,
                    })
                })
                .map_err(|e| format!("get_architecture_memory query failed: {e}"))?;
            rows.collect::<Result<Vec<_>, _>>()
                .map_err(|e| format!("get_architecture_memory collect failed: {e}"))
        })
        .await
    }

    pub async fn delete_architecture_memory(
        &self,
        module: impl Into<String>,
    ) -> Result<bool, String> {
        let module = module.into();
        self.write_with(move |conn| {
            let deleted = conn
                .execute(
                    "DELETE FROM architecture_memory WHERE module = ?1",
                    params![module],
                )
                .map_err(|e| format!("delete_architecture_memory failed: {e}"))?;
            Ok(deleted > 0)
        })
        .await
    }

    pub async fn add_engineering_decision(
        &self,
        decision: impl Into<String>,
        reason: impl Into<String>,
        impact: impl Into<String>,
    ) -> Result<EngineeringDecisionRecord, String> {
        let decision = decision.into();
        let reason = reason.into();
        let impact_str = impact.into();
        let created_at = utc_now_iso();

        self.write_with(move |conn| {
            let existing: Vec<(i64, String, String, Option<String>)> = {
                let mut stmt = conn
                    .prepare(
                        "SELECT id, decision, reason, impact
                         FROM engineering_decisions ORDER BY id ASC",
                    )
                    .map_err(|e| format!("add_engineering_decision scan failed: {e}"))?;
                let rows = stmt
                    .query_map([], |row| {
                        Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?))
                    })
                    .map_err(|e| format!("add_engineering_decision query failed: {e}"))?;
                rows.collect::<Result<Vec<_>, _>>()
                    .map_err(|e| format!("add_engineering_decision collect failed: {e}"))?
            };

            for (existing_id, ext_dec, ext_reason, ext_impact) in existing {
                if normalized_similarity(&decision, &ext_dec) > 0.8 {
                    let mut merged_reason = ext_reason.clone();
                    if !reason.is_empty() && !ext_reason.contains(&reason) {
                        merged_reason.push_str(" | ");
                        merged_reason.push_str(&reason);
                    }
                    let mut merged_impact = ext_impact.unwrap_or_default();
                    if !impact_str.is_empty() && !merged_impact.contains(&impact_str) {
                        if !merged_impact.is_empty() {
                            merged_impact.push_str(" | ");
                        }
                        merged_impact.push_str(&impact_str);
                    }
                    let impact_for_db = if merged_impact.is_empty() {
                        None
                    } else {
                        Some(merged_impact)
                    };
                    conn.execute(
                        "UPDATE engineering_decisions
                         SET reason = ?1, impact = ?2, created_at = ?3
                         WHERE decision = ?4",
                        params![merged_reason, impact_for_db, created_at, ext_dec],
                    )
                    .map_err(|e| format!("add_engineering_decision update failed: {e}"))?;
                    return Ok(EngineeringDecisionRecord {
                        id: existing_id,
                        decision: ext_dec,
                        reason: merged_reason,
                        impact: impact_for_db,
                        created_at,
                    });
                }
            }

            let impact_opt = if impact_str.is_empty() {
                None
            } else {
                Some(impact_str)
            };
            conn.execute(
                "INSERT INTO engineering_decisions (decision, reason, impact, created_at)
                 VALUES (?1, ?2, ?3, ?4)",
                params![decision, reason, impact_opt, created_at],
            )
            .map_err(|e| format!("add_engineering_decision failed: {e}"))?;
            let id = conn.last_insert_rowid();
            Ok(EngineeringDecisionRecord {
                id,
                decision,
                reason,
                impact: impact_opt,
                created_at,
            })
        })
        .await
    }

    pub async fn get_engineering_decisions(
        &self,
    ) -> Result<Vec<EngineeringDecisionRecord>, String> {
        self.read_with(|conn| {
            let mut stmt = conn
                .prepare(
                    "SELECT id, decision, reason, impact, created_at
                     FROM engineering_decisions ORDER BY id DESC",
                )
                .map_err(|e| format!("get_engineering_decisions prepare failed: {e}"))?;
            let rows = stmt
                .query_map([], |row| {
                    Ok(EngineeringDecisionRecord {
                        id: row.get(0)?,
                        decision: row.get(1)?,
                        reason: row.get(2)?,
                        impact: row.get(3)?,
                        created_at: row.get(4)?,
                    })
                })
                .map_err(|e| format!("get_engineering_decisions query failed: {e}"))?;
            rows.collect::<Result<Vec<_>, _>>()
                .map_err(|e| format!("get_engineering_decisions collect failed: {e}"))
        })
        .await
    }

    pub async fn delete_engineering_decision(
        &self,
        decision: impl Into<String>,
    ) -> Result<bool, String> {
        let decision = decision.into();
        self.write_with(move |conn| {
            let deleted = conn
                .execute(
                    "DELETE FROM engineering_decisions WHERE decision = ?1",
                    params![decision],
                )
                .map_err(|e| format!("delete_engineering_decision failed: {e}"))?;
            Ok(deleted > 0)
        })
        .await
    }

    pub async fn add_strategic_goal(
        &self,
        goal: impl Into<String>,
        criteria: Option<String>,
        status: Option<String>,
    ) -> Result<StrategicGoalRecord, String> {
        let goal = goal.into();
        let status = status.unwrap_or_else(|| "active".to_string());
        let created_at = utc_now_iso();
        self.write_with(move |conn| {
            conn.execute(
                "INSERT INTO strategic_goals (goal, criteria, status, created_at)
                 VALUES (?1, ?2, ?3, ?4)",
                params![goal, criteria, status, created_at],
            )
            .map_err(|e| format!("add_strategic_goal failed: {e}"))?;
            let id = conn.last_insert_rowid();
            Ok(StrategicGoalRecord {
                id,
                goal,
                criteria,
                status,
                created_at,
            })
        })
        .await
    }

    pub async fn list_strategic_goals(&self) -> Result<Vec<StrategicGoalRecord>, String> {
        self.read_with(|conn| {
            let mut stmt = conn
                .prepare(
                    "SELECT id, goal, criteria, COALESCE(status, 'active'), created_at
                     FROM strategic_goals ORDER BY id DESC",
                )
                .map_err(|e| format!("list_strategic_goals prepare failed: {e}"))?;
            let rows = stmt
                .query_map([], |row| {
                    Ok(StrategicGoalRecord {
                        id: row.get(0)?,
                        goal: row.get(1)?,
                        criteria: row.get(2)?,
                        status: row.get(3)?,
                        created_at: row.get(4)?,
                    })
                })
                .map_err(|e| format!("list_strategic_goals query failed: {e}"))?;
            rows.collect::<Result<Vec<_>, _>>()
                .map_err(|e| format!("list_strategic_goals collect failed: {e}"))
        })
        .await
    }

    pub async fn append_event_log(
        &self,
        event_type: impl Into<String>,
        details: Option<String>,
    ) -> Result<EventLogRecord, String> {
        let event_type = event_type.into();
        let timestamp = utc_now_iso();
        self.write_with(move |conn| {
            conn.execute(
                "INSERT INTO event_sourcing_log (event_type, details, timestamp)
                 VALUES (?1, ?2, ?3)",
                params![event_type, details, timestamp],
            )
            .map_err(|e| format!("append_event_log failed: {e}"))?;
            let id = conn.last_insert_rowid();
            Ok(EventLogRecord {
                id,
                event_type,
                details,
                timestamp,
            })
        })
        .await
    }

    pub async fn list_event_logs(&self, limit: i64) -> Result<Vec<EventLogRecord>, String> {
        let clamped = limit.clamp(1, 1000);
        self.read_with(move |conn| {
            let mut stmt = conn
                .prepare(
                    "SELECT id, event_type, details, timestamp
                     FROM event_sourcing_log ORDER BY id DESC LIMIT ?1",
                )
                .map_err(|e| format!("list_event_logs prepare failed: {e}"))?;
            let rows = stmt
                .query_map(params![clamped], |row| {
                    Ok(EventLogRecord {
                        id: row.get(0)?,
                        event_type: row.get(1)?,
                        details: row.get(2)?,
                        timestamp: row.get(3)?,
                    })
                })
                .map_err(|e| format!("list_event_logs query failed: {e}"))?;
            rows.collect::<Result<Vec<_>, _>>()
                .map_err(|e| format!("list_event_logs collect failed: {e}"))
        })
        .await
    }

    pub async fn rho_ensure_schema(&self) -> Result<(), String> {
        self.write_with(|conn| ensure_rho_schema_on_conn(conn))
            .await
    }

    pub async fn rho_record_trajectory(
        &self,
        request_id: impl Into<String>,
        task_profile: impl Into<String>,
        fingerprint: impl Into<String>,
        status: impl Into<String>,
        attempts_count: i64,
        failure_reason: impl Into<String>,
        created_at: Option<f64>,
    ) -> Result<RhoTrajectoryOutcome, String> {
        let request_id = request_id.into();
        let task_profile = task_profile.into();
        let fingerprint = fingerprint.into();
        let status = status.into();
        let failure_reason = failure_reason.into();
        let now_ts = created_at.unwrap_or_else(unix_now_seconds_f64);

        self.write_with(move |conn| {
            let tx = conn
                .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
                .map_err(|e| format!("rho_record_trajectory begin immediate failed: {e}"))?;
            ensure_rho_schema_on_conn(&tx)?;

            tx.execute(
                "INSERT INTO model_trajectories
                 (request_id, task_profile, fingerprint, status, attempts_count, failure_reason, created_at)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
                params![
                    request_id,
                    task_profile,
                    fingerprint,
                    status,
                    attempts_count,
                    failure_reason,
                    now_ts
                ],
            )
            .map_err(|e| format!("rho_record_trajectory insert failed: {e}"))?;
            let trajectory_id = tx.last_insert_rowid();

            let mut failure_count = 0_i64;
            let mut synthesized_rule = None;
            if !status.eq_ignore_ascii_case("succeeded") && !failure_reason.trim().is_empty() {
                let cutoff = now_ts - 3600.0;
                failure_count = tx
                    .query_row(
                        "SELECT COUNT(*) FROM model_trajectories
                         WHERE task_profile = ?1 AND failure_reason = ?2 AND created_at > ?3",
                        params![task_profile, failure_reason, cutoff],
                        |row| row.get(0),
                    )
                    .map_err(|e| format!("rho_record_trajectory failure count failed: {e}"))?;

                if failure_count >= 2 {
                    let rule_text = format!(
                        "AUTO-RULE [RHO-{task_profile}]: Evita falha {failure_reason}. Garanta estrita conformidade com argumentos de ferramentas e formatos JSON."
                    );
                    tx.execute(
                        "INSERT INTO rho_compounding_rules (task_profile, rule_text, failure_trigger, created_at)
                         VALUES (?1, ?2, ?3, ?4)",
                        params![task_profile, rule_text, failure_reason, now_ts],
                    )
                    .map_err(|e| format!("rho_record_trajectory rule insert failed: {e}"))?;
                    synthesized_rule = Some(rule_text);
                }
            }

            tx.commit()
                .map_err(|e| format!("rho_record_trajectory commit failed: {e}"))?;

            Ok(RhoTrajectoryOutcome {
                trajectory_id,
                failure_count,
                synthesized_rule,
            })
        })
        .await
    }

    pub async fn rho_get_compounding_rules(
        &self,
        task_profile: impl Into<String>,
        limit: i64,
    ) -> Result<Vec<String>, String> {
        let task_profile = task_profile.into();
        let clamped = limit.clamp(1, 100);
        self.read_with(move |conn| {
            let table_exists: i64 = conn
                .query_row(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'rho_compounding_rules'",
                    [],
                    |row| row.get(0),
                )
                .map_err(|e| format!("rho_get_compounding_rules table check failed: {e}"))?;
            if table_exists == 0 {
                return Ok(Vec::new());
            }

            let mut stmt = conn
                .prepare(
                    "SELECT rule_text FROM rho_compounding_rules
                     WHERE task_profile = ?1
                     ORDER BY id DESC LIMIT ?2",
                )
                .map_err(|e| format!("rho_get_compounding_rules prepare failed: {e}"))?;
            let rows = stmt
                .query_map(params![task_profile, clamped], |row| row.get(0))
                .map_err(|e| format!("rho_get_compounding_rules query failed: {e}"))?;
            rows.collect::<Result<Vec<String>, _>>()
                .map_err(|e| format!("rho_get_compounding_rules collect failed: {e}"))
        })
        .await
    }

    pub async fn runtime_db_metrics(&self) -> Result<RuntimeDbMetrics, String> {
        self.read_with(|conn| {
            let total_sessions: i64 = conn
                .query_row("SELECT COUNT(*) FROM sessions", [], |row| row.get(0))
                .map_err(|e| format!("runtime_db_metrics sessions count failed: {e}"))?;
            let total_events_in_log: i64 = conn
                .query_row("SELECT COUNT(*) FROM event_sourcing_log", [], |row| {
                    row.get(0)
                })
                .map_err(|e| format!("runtime_db_metrics events count failed: {e}"))?;
            Ok(RuntimeDbMetrics {
                sqlite_online: true,
                total_sessions,
                total_events_in_log,
            })
        })
        .await
    }

    pub async fn get_app_setting(&self, key: impl Into<String>) -> Result<Option<String>, String> {
        let key = key.into();
        self.read_with(move |conn| {
            conn.query_row(
                "SELECT value FROM app_settings WHERE key = ?1",
                params![key],
                |row| row.get(0),
            )
            .optional()
            .map_err(|e| format!("get_app_setting failed: {e}"))
        })
        .await
    }

    pub async fn set_app_setting(
        &self,
        key: impl Into<String>,
        value: impl Into<String>,
    ) -> Result<(), String> {
        let key = key.into();
        let value = value.into();
        let updated_at = utc_now_iso();
        self.write_with(move |conn| {
            conn.execute(
                "INSERT INTO app_settings (key, value, updated_at)
                 VALUES (?1, ?2, ?3)
                 ON CONFLICT(key) DO UPDATE SET
                   value = excluded.value,
                   updated_at = excluded.updated_at",
                params![key, value, updated_at],
            )
            .map_err(|e| format!("set_app_setting failed: {e}"))?;
            Ok(())
        })
        .await
    }

    pub async fn delete_app_setting(&self, key: impl Into<String>) -> Result<bool, String> {
        let key = key.into();
        self.write_with(move |conn| {
            let changed = conn
                .execute("DELETE FROM app_settings WHERE key = ?1", params![key])
                .map_err(|e| format!("delete_app_setting failed: {e}"))?;
            Ok(changed > 0)
        })
        .await
    }

    pub async fn insert_proactive_briefing(
        &self,
        id: impl Into<String>,
        agent_id: impl Into<String>,
        title: impl Into<String>,
        summary: impl Into<String>,
        details_json: impl Into<String>,
        severity: impl Into<String>,
    ) -> Result<ProactiveBriefingRecord, String> {
        let id = id.into();
        let agent_id = agent_id.into();
        let title = title.into();
        let summary = summary.into();
        let details_json = details_json.into();
        let severity = severity.into();
        let created_at = utc_now_iso();
        let record = ProactiveBriefingRecord {
            id: id.clone(),
            agent_id: agent_id.clone(),
            title: title.clone(),
            summary: summary.clone(),
            details_json: details_json.clone(),
            severity: severity.clone(),
            read: false,
            created_at: created_at.clone(),
        };
        self.write_with(move |conn| {
            conn.execute(
                "INSERT INTO proactive_briefings (id, agent_id, title, summary, details_json, severity, read, created_at)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, 0, ?7)",
                params![id, agent_id, title, summary, details_json, severity, created_at],
            )
            .map_err(|e| format!("insert_proactive_briefing failed: {e}"))?;
            Ok(())
        })
        .await?;
        Ok(record)
    }

    pub async fn list_proactive_briefings(
        &self,
        limit: i64,
        unread_only: bool,
    ) -> Result<Vec<ProactiveBriefingRecord>, String> {
        let clamped = limit.clamp(1, 200);
        self.read_with(move |conn| {
            let sql = if unread_only {
                "SELECT id, agent_id, title, summary, details_json, severity, read, created_at
                 FROM proactive_briefings WHERE read = 0 ORDER BY created_at DESC LIMIT ?1"
            } else {
                "SELECT id, agent_id, title, summary, details_json, severity, read, created_at
                 FROM proactive_briefings ORDER BY created_at DESC LIMIT ?1"
            };
            let mut stmt = conn
                .prepare(sql)
                .map_err(|e| format!("list_proactive_briefings prepare failed: {e}"))?;
            let rows = stmt
                .query_map(params![clamped], |row| {
                    let read_int: i64 = row.get(6)?;
                    Ok(ProactiveBriefingRecord {
                        id: row.get(0)?,
                        agent_id: row.get(1)?,
                        title: row.get(2)?,
                        summary: row.get(3)?,
                        details_json: row.get(4)?,
                        severity: row.get(5)?,
                        read: read_int != 0,
                        created_at: row.get(7)?,
                    })
                })
                .map_err(|e| format!("list_proactive_briefings query failed: {e}"))?;
            rows.collect::<Result<Vec<_>, _>>()
                .map_err(|e| format!("list_proactive_briefings collect failed: {e}"))
        })
        .await
    }

    pub async fn count_unread_proactive_briefings(&self) -> Result<i64, String> {
        self.read_with(|conn| {
            conn.query_row(
                "SELECT COUNT(*) FROM proactive_briefings WHERE read = 0",
                [],
                |row| row.get(0),
            )
            .map_err(|e| format!("count_unread_proactive_briefings failed: {e}"))
        })
        .await
    }

    pub async fn mark_proactive_briefing_read(
        &self,
        briefing_id: impl Into<String>,
    ) -> Result<bool, String> {
        let briefing_id = briefing_id.into();
        self.write_with(move |conn| {
            let updated = conn
                .execute(
                    "UPDATE proactive_briefings SET read = 1 WHERE id = ?1",
                    params![briefing_id],
                )
                .map_err(|e| format!("mark_proactive_briefing_read failed: {e}"))?;
            Ok(updated > 0)
        })
        .await
    }

    pub async fn mark_all_proactive_briefings_read(&self) -> Result<usize, String> {
        self.write_with(|conn| {
            let updated = conn
                .execute("UPDATE proactive_briefings SET read = 1 WHERE read = 0", [])
                .map_err(|e| format!("mark_all_proactive_briefings_read failed: {e}"))?;
            Ok(updated)
        })
        .await
    }

    pub async fn upsert_personal_memory(
        &self,
        input: PersonalMemoryUpsert,
    ) -> Result<PersonalMemoryRecord, String> {
        let title = input.title.trim().chars().take(160).collect::<String>();
        let content = input.content.trim().chars().take(2000).collect::<String>();
        if title.is_empty() || content.is_empty() {
            return Err("Título e conteúdo da memória pessoal são obrigatórios.".to_string());
        }
        let category = normalize_memory_category(input.category.as_deref());
        let tags = sanitize_memory_tags(input.tags);
        let tags_json = serde_json::to_string(&tags).unwrap_or_else(|_| "[]".to_string());
        let source = input
            .source
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or("manual")
            .chars()
            .take(48)
            .collect::<String>();
        let importance = input.importance.unwrap_or(3).clamp(1, 5);
        let pinned_opt = input.pinned;
        let explicit_id = input
            .id
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);

        self.write_with(move |conn| {
            let now = utc_now_iso();
            let existing_id: Option<String> = if let Some(ref eid) = explicit_id {
                conn.query_row(
                    "SELECT id FROM personal_memories WHERE id = ?1",
                    params![eid],
                    |row| row.get(0),
                )
                .optional()
                .map_err(|e| format!("upsert_personal_memory lookup id failed: {e}"))?
            } else {
                conn.query_row(
                    "SELECT id FROM personal_memories WHERE category = ?1 AND lower(title) = lower(?2) LIMIT 1",
                    params![&category, &title],
                    |row| row.get(0),
                )
                .optional()
                .map_err(|e| format!("upsert_personal_memory dedup lookup failed: {e}"))?
            };

            let target_id = if let Some(eid) = existing_id {
                let current_pinned: i64 = conn
                    .query_row(
                        "SELECT pinned FROM personal_memories WHERE id = ?1",
                        params![&eid],
                        |row| row.get(0),
                    )
                    .unwrap_or(0);
                let next_pinned = pinned_opt
                    .map(|b| if b { 1i64 } else { 0i64 })
                    .unwrap_or(current_pinned);
                conn.execute(
                    "UPDATE personal_memories
                     SET category = ?1, title = ?2, content = ?3, tags_json = ?4,
                         source = ?5, importance = ?6, pinned = ?7, updated_at = ?8
                     WHERE id = ?9",
                    params![
                        &category,
                        &title,
                        &content,
                        &tags_json,
                        &source,
                        importance,
                        next_pinned,
                        &now,
                        &eid
                    ],
                )
                .map_err(|e| format!("upsert_personal_memory update failed: {e}"))?;
                eid
            } else {
                let new_id = explicit_id
                    .unwrap_or_else(|| format!("mem_{}", &uuid::Uuid::new_v4().simple().to_string()[..12]));
                let pin_val = if pinned_opt.unwrap_or(false) { 1i64 } else { 0i64 };
                conn.execute(
                    "INSERT INTO personal_memories
                     (id, category, title, content, tags_json, source, importance, pinned, recall_count, last_recalled_at, created_at, updated_at)
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, 0, NULL, ?9, ?9)",
                    params![
                        &new_id,
                        &category,
                        &title,
                        &content,
                        &tags_json,
                        &source,
                        importance,
                        pin_val,
                        &now
                    ],
                )
                .map_err(|e| format!("upsert_personal_memory insert failed: {e}"))?;
                new_id
            };

            conn.query_row(
                "SELECT id, category, title, content, tags_json, source, importance, pinned, recall_count, last_recalled_at, created_at, updated_at
                 FROM personal_memories WHERE id = ?1",
                params![&target_id],
                |row| {
                    let tags_raw: String = row.get(4)?;
                    let pinned_int: i64 = row.get(7)?;
                    Ok(PersonalMemoryRecord {
                        id: row.get(0)?,
                        category: row.get(1)?,
                        title: row.get(2)?,
                        content: row.get(3)?,
                        tags: parse_tags_json(&tags_raw),
                        source: row.get(5)?,
                        importance: row.get(6)?,
                        pinned: pinned_int != 0,
                        recall_count: row.get(8)?,
                        last_recalled_at: row.get(9)?,
                        created_at: row.get(10)?,
                        updated_at: row.get(11)?,
                    })
                },
            )
            .map_err(|e| format!("upsert_personal_memory fetch failed: {e}"))
        })
        .await
    }

    pub async fn list_personal_memories(
        &self,
        category: Option<String>,
        query: Option<String>,
        limit: i64,
    ) -> Result<Vec<PersonalMemoryRecord>, String> {
        let clamped = limit.clamp(1, 300);
        let category_filter = category
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty() && !s.eq_ignore_ascii_case("all"))
            .map(|c| normalize_memory_category(Some(c)));
        let query_folded = query
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(fold_pt_diacritics);

        self.read_with(move |conn| {
            let mut stmt = conn
                .prepare(
                    "SELECT id, category, title, content, tags_json, source, importance, pinned, recall_count, last_recalled_at, created_at, updated_at
                     FROM personal_memories
                     ORDER BY pinned DESC, importance DESC, updated_at DESC
                     LIMIT 500",
                )
                .map_err(|e| format!("list_personal_memories prepare failed: {e}"))?;
            let rows = stmt
                .query_map([], |row| {
                    let tags_raw: String = row.get(4)?;
                    let pinned_int: i64 = row.get(7)?;
                    Ok(PersonalMemoryRecord {
                        id: row.get(0)?,
                        category: row.get(1)?,
                        title: row.get(2)?,
                        content: row.get(3)?,
                        tags: parse_tags_json(&tags_raw),
                        source: row.get(5)?,
                        importance: row.get(6)?,
                        pinned: pinned_int != 0,
                        recall_count: row.get(8)?,
                        last_recalled_at: row.get(9)?,
                        created_at: row.get(10)?,
                        updated_at: row.get(11)?,
                    })
                })
                .map_err(|e| format!("list_personal_memories query failed: {e}"))?;
            let mut out = Vec::new();
            for item in rows {
                let rec = item.map_err(|e| format!("list_personal_memories row failed: {e}"))?;
                if let Some(ref cat) = category_filter {
                    if rec.category != *cat {
                        continue;
                    }
                }
                if let Some(ref qf) = query_folded {
                    let hay = fold_pt_diacritics(&format!(
                        "{} {} {} {}",
                        rec.title,
                        rec.content,
                        rec.category,
                        rec.tags.join(" ")
                    ));
                    if !hay.contains(qf) {
                        continue;
                    }
                }
                out.push(rec);
                if out.len() >= clamped as usize {
                    break;
                }
            }
            Ok(out)
        })
        .await
    }

    pub async fn recall_personal_memories(
        &self,
        query: impl Into<String>,
        limit: usize,
        record_hits: bool,
    ) -> Result<Vec<PersonalMemoryRecord>, String> {
        let query_str = query.into();
        let clamped = limit.clamp(1, 12);
        let all = self.list_personal_memories(None, None, 300).await?;
        if all.is_empty() {
            return Ok(Vec::new());
        }

        let q_tokens = tokenize_memory_text(&query_str);
        let q_folded = fold_pt_diacritics(&query_str);

        let mut scored: Vec<(f64, usize, PersonalMemoryRecord)> = Vec::new();
        for (idx, rec) in all.into_iter().enumerate() {
            let title_tokens = tokenize_memory_text(&rec.title);
            let body_tokens = tokenize_memory_text(&rec.content);
            let tag_tokens: BTreeSet<String> = rec
                .tags
                .iter()
                .flat_map(|t| tokenize_memory_text(t))
                .collect();

            let mut relevance = 0.0f64;
            for qt in &q_tokens {
                if title_tokens.contains(qt) {
                    relevance += 4.5;
                } else if title_tokens.iter().any(|t| t.starts_with(qt) || qt.starts_with(t)) {
                    relevance += 2.5;
                }
                if tag_tokens.contains(qt) {
                    relevance += 3.5;
                }
                if body_tokens.contains(qt) {
                    relevance += 2.0;
                }
            }
            if !q_folded.is_empty() && q_folded.len() >= 4 {
                let title_folded = fold_pt_diacritics(&rec.title);
                if title_folded.contains(&q_folded) || q_folded.contains(&title_folded) {
                    relevance += 4.0;
                }
            }

            // Always allow pinned or high-importance (4-5) preference/project memories as background context.
            let pinned_bonus = if rec.pinned { 6.0 } else { 0.0 };
            let importance_bonus = (rec.importance as f64) * 0.45;
            let include = if q_tokens.is_empty() {
                rec.pinned || rec.importance >= 3
            } else {
                relevance > 0.0 || rec.pinned
            };
            if include {
                scored.push((relevance + pinned_bonus + importance_bonus, idx, rec));
            }
        }

        scored.sort_by(|a, b| {
            b.0.partial_cmp(&a.0)
                .unwrap_or(std::cmp::Ordering::Equal)
                .then_with(|| a.1.cmp(&b.1))
        });

        let selected: Vec<PersonalMemoryRecord> = scored
            .into_iter()
            .take(clamped)
            .map(|(_, _, rec)| rec)
            .collect();

        if record_hits && !selected.is_empty() {
            let hit_ids: Vec<String> = selected.iter().map(|m| m.id.clone()).collect();
            let _ = self
                .write_with(move |conn| {
                    let now = utc_now_iso();
                    for id in hit_ids {
                        let _ = conn.execute(
                            "UPDATE personal_memories SET recall_count = recall_count + 1, last_recalled_at = ?1 WHERE id = ?2",
                            params![&now, &id],
                        );
                    }
                    Ok(())
                })
                .await;
        }

        Ok(selected)
    }

    pub async fn delete_personal_memory(&self, id: impl Into<String>) -> Result<bool, String> {
        let id = id.into();
        self.write_with(move |conn| {
            let removed = conn
                .execute("DELETE FROM personal_memories WHERE id = ?1", params![id])
                .map_err(|e| format!("delete_personal_memory failed: {e}"))?;
            Ok(removed > 0)
        })
        .await
    }

    pub async fn toggle_personal_memory_pin(
        &self,
        id: impl Into<String>,
        pinned: bool,
    ) -> Result<Option<PersonalMemoryRecord>, String> {
        let id = id.into();
        self.write_with(move |conn| {
            let now = utc_now_iso();
            let pin_int = if pinned { 1i64 } else { 0i64 };
            let updated = conn
                .execute(
                    "UPDATE personal_memories SET pinned = ?1, updated_at = ?2 WHERE id = ?3",
                    params![pin_int, &now, &id],
                )
                .map_err(|e| format!("toggle_personal_memory_pin failed: {e}"))?;
            if updated == 0 {
                return Ok(None);
            }
            conn.query_row(
                "SELECT id, category, title, content, tags_json, source, importance, pinned, recall_count, last_recalled_at, created_at, updated_at
                 FROM personal_memories WHERE id = ?1",
                params![&id],
                |row| {
                    let tags_raw: String = row.get(4)?;
                    let pinned_val: i64 = row.get(7)?;
                    Ok(PersonalMemoryRecord {
                        id: row.get(0)?,
                        category: row.get(1)?,
                        title: row.get(2)?,
                        content: row.get(3)?,
                        tags: parse_tags_json(&tags_raw),
                        source: row.get(5)?,
                        importance: row.get(6)?,
                        pinned: pinned_val != 0,
                        recall_count: row.get(8)?,
                        last_recalled_at: row.get(9)?,
                        created_at: row.get(10)?,
                        updated_at: row.get(11)?,
                    })
                },
            )
            .optional()
            .map_err(|e| format!("toggle_personal_memory_pin fetch failed: {e}"))
        })
        .await
    }

    pub async fn clear_personal_memories(&self) -> Result<usize, String> {
        self.write_with(|conn| {
            let removed = conn
                .execute("DELETE FROM personal_memories", [])
                .map_err(|e| format!("clear_personal_memories failed: {e}"))?;
            Ok(removed)
        })
        .await
    }

    pub async fn get_personal_memory_settings(&self) -> Result<PersonalMemorySettings, String> {
        let auto_recall = self
            .get_app_setting(SETTING_MEMORY_AUTO_RECALL)
            .await?
            .map(|v| v.trim().eq_ignore_ascii_case("true"))
            .unwrap_or(true);
        let auto_capture = self
            .get_app_setting(SETTING_MEMORY_AUTO_CAPTURE)
            .await?
            .map(|v| v.trim().eq_ignore_ascii_case("true"))
            .unwrap_or(true);
        let allow_cloud = self
            .get_app_setting(SETTING_MEMORY_ALLOW_CLOUD)
            .await?
            .map(|v| v.trim().eq_ignore_ascii_case("true"))
            .unwrap_or(false);
        Ok(PersonalMemorySettings {
            auto_recall_enabled: auto_recall,
            auto_capture_enabled: auto_capture,
            allow_cloud_context: allow_cloud,
        })
    }

    pub async fn set_personal_memory_settings(
        &self,
        settings: PersonalMemorySettings,
    ) -> Result<PersonalMemorySettings, String> {
        self.set_app_setting(
            SETTING_MEMORY_AUTO_RECALL,
            if settings.auto_recall_enabled { "true" } else { "false" },
        )
        .await?;
        self.set_app_setting(
            SETTING_MEMORY_AUTO_CAPTURE,
            if settings.auto_capture_enabled { "true" } else { "false" },
        )
        .await?;
        self.set_app_setting(
            SETTING_MEMORY_ALLOW_CLOUD,
            if settings.allow_cloud_context { "true" } else { "false" },
        )
        .await?;
        Ok(settings)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[tokio::test]
    async fn migrations_preserve_existing_rows_and_legacy_rho_tables() {
        let dir = tempdir().expect("create tempdir");
        let db_path = dir.path().join("legacy_copy.db");

        // Pre-populate disposable database matching legacy Python database.py (`user_version=0`).
        {
            let conn = Connection::open(&db_path).expect("create seed sqlite");
            conn.execute_batch(
                "
                CREATE TABLE sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, status TEXT DEFAULT 'idle', created_at TEXT NOT NULL);
                CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER NOT NULL, sender TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, timestamp TEXT NOT NULL, FOREIGN KEY (session_id) REFERENCES sessions (id));
                CREATE TABLE projects (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER NOT NULL, name TEXT NOT NULL, description TEXT, html_content TEXT, css_content TEXT, js_content TEXT, created_at TEXT NOT NULL, FOREIGN KEY (session_id) REFERENCES sessions (id));
                CREATE TABLE model_trajectories (id INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL, task_profile TEXT NOT NULL, fingerprint TEXT NOT NULL, status TEXT NOT NULL, attempts_count INTEGER NOT NULL, failure_reason TEXT, created_at REAL NOT NULL);

                INSERT INTO sessions (id, name, status, created_at) VALUES (7, 'ExistingSession', 'active', '2026-01-01T00:00:00Z');
                INSERT INTO messages (session_id, sender, role, content, timestamp) VALUES (7, 'OPENCLAW', 'assistant', 'Legacy hello', '2026-01-01T00:00:01Z');
                INSERT INTO projects (session_id, name, description, html_content, css_content, js_content, created_at) VALUES (7, 'DemoApp', 'desc', '<h1>Hi</h1>', '', '', '2026-01-01T00:00:02Z');
                INSERT INTO model_trajectories (request_id, task_profile, fingerprint, status, attempts_count, failure_reason, created_at) VALUES ('r1', 'coding', 'fp1', 'failed', 1, 'none', 123.0);
                ",
            )
            .expect("seed legacy schema");
        }

        // Open twice to confirm migration + idempotency.
        for _ in 0..2 {
            let db = SqliteDatabase::open(&db_path).expect("open migrated db");
            assert_eq!(
                db.schema_version().await.unwrap(),
                crate::storage::migrations::CURRENT_SCHEMA_VERSION
            );
            assert_eq!(db.journal_mode().await.unwrap().to_ascii_lowercase(), "wal");
            assert_eq!(db.integrity_check().await.unwrap(), "ok");

            let session = db.get_session(7).await.unwrap().expect("session preserved");
            assert_eq!(session.name, "ExistingSession");

            let msgs = db.list_messages(7, 50).await.unwrap();
            assert_eq!(msgs.len(), 1);
            assert_eq!(msgs[0].sender, "JARVIS");
            assert_eq!(msgs[0].content, "Legacy hello");

            let proj = db
                .get_project_by_session(7)
                .await
                .unwrap()
                .expect("project preserved");
            assert_eq!(proj.name, "DemoApp");

            // Legacy non-core RHO table untouched and preserved
            let rho_count: i64 = db
                .read_with(|conn| {
                    conn.query_row("SELECT COUNT(*) FROM model_trajectories", [], |r| r.get(0))
                        .map_err(|e| e.to_string())
                })
                .await
                .unwrap();
            assert_eq!(rho_count, 1);
        }
    }

    #[tokio::test]
    async fn single_writer_handles_concurrent_writes_and_reads_without_busy_errors() {
        let dir = tempdir().expect("create tempdir");
        let db = SqliteDatabase::open(dir.path().join("concurrent.db")).expect("open sqlite");

        let session = db
            .create_session("Concurrency")
            .await
            .expect("create session");
        let mut handles = Vec::new();

        for writer_idx in 0..16 {
            let db_clone = db.clone();
            handles.push(tokio::spawn(async move {
                for msg_idx in 0..5 {
                    db_clone
                        .add_message(
                            session.id,
                            if msg_idx % 2 == 0 { "USER" } else { "AI" },
                            "user",
                            format!("w{writer_idx}-m{msg_idx}"),
                        )
                        .await
                        .expect("concurrent add_message");
                }
            }));
        }

        for _ in 0..16 {
            let db_clone = db.clone();
            handles.push(tokio::spawn(async move {
                let _ = db_clone.list_messages(session.id, 100).await.unwrap();
            }));
        }

        for h in handles {
            h.await.expect("task panicked");
        }

        let all_msgs = db.list_messages(session.id, 500).await.unwrap();
        assert_eq!(all_msgs.len(), 80);
        assert!(all_msgs
            .iter()
            .all(|m| m.sender == "CLIENTE" || m.sender == "JARVIS"));
    }

    #[tokio::test]
    async fn crud_repositories_match_python_semantics() {
        let dir = tempdir().expect("create tempdir");
        let db = SqliteDatabase::open(dir.path().join("crud.db")).expect("open sqlite");

        let s = db.create_session("RepoParity").await.unwrap();
        assert!(db.update_session_status(s.id, "running").await.unwrap());
        assert_eq!(
            db.get_session(s.id).await.unwrap().unwrap().status,
            "running"
        );

        // Project upsert on session_id
        let p1 = db
            .save_project(s.id, "V1", Some("d1".into()), Some("h1".into()), None, None)
            .await
            .unwrap();
        let p2 = db
            .save_project(s.id, "V2", Some("d2".into()), Some("h2".into()), None, None)
            .await
            .unwrap();
        assert_eq!(p1.id, p2.id);
        assert_eq!(db.list_projects(10).await.unwrap().len(), 1);

        // Architecture memory merges dependencies and constraints
        db.add_architecture_memory("core.rpc", "Transport", "tokio, serde", "no panic")
            .await
            .unwrap();
        db.add_architecture_memory("core.rpc", "", "axum, tokio", "16MiB max")
            .await
            .unwrap();
        let arch = db.get_architecture_memory().await.unwrap();
        assert_eq!(arch.len(), 1);
        assert_eq!(arch[0].purpose.as_deref(), Some("Transport"));
        assert_eq!(arch[0].dependencies.as_deref(), Some("axum, serde, tokio"));
        assert_eq!(arch[0].constraints.as_deref(), Some("no panic; 16MiB max"));
        assert!(db.delete_architecture_memory("core.rpc").await.unwrap());

        // Compounding rules, engineering decisions, strategic goals, event log
        db.add_compounding_rule("r1", "desc", "fix").await.unwrap();
        assert_eq!(db.get_compounding_rules().await.unwrap().len(), 1);
        assert!(db.delete_compounding_rule("r1").await.unwrap());

        db.add_engineering_decision("Use WAL", "Single writer", "High")
            .await
            .unwrap();
        assert_eq!(db.get_engineering_decisions().await.unwrap().len(), 1);
        assert!(db.delete_engineering_decision("Use WAL").await.unwrap());

        let goal = db
            .add_strategic_goal("Migrate to Rust", Some("100% pass".into()), None)
            .await
            .unwrap();
        assert_eq!(goal.status, "active");
        assert_eq!(db.list_strategic_goals().await.unwrap().len(), 1);

        db.append_event_log("PHASE_3", Some("ok".into()))
            .await
            .unwrap();
        assert_eq!(db.list_event_logs(10).await.unwrap().len(), 1);
    }

    #[tokio::test]
    async fn fuzzy_dedup_matches_python_similarity_semantics() {
        let dir = tempdir().expect("create tempdir");
        let db = SqliteDatabase::open(dir.path().join("similarity.db")).expect("open sqlite");

        // Case-insensitive rule_key and >0.75 correction similarity deduplicate in place.
        db.add_compounding_rule("StrictJSON", "v1", "Always emit valid JSON output strictly")
            .await
            .unwrap();
        db.add_compounding_rule("strictjson", "v2", "Replaced via case-insensitive match")
            .await
            .unwrap();
        db.add_compounding_rule(
            "DifferentKeyName",
            "v3",
            "Replaced via case-insensitive match!",
        )
        .await
        .unwrap();
        let rules = db.get_compounding_rules().await.unwrap();
        assert_eq!(rules.len(), 1);
        assert_eq!(rules[0].rule_key, "StrictJSON");
        assert_eq!(rules[0].description.as_deref(), Some("v3"));

        // >0.80 engineering decision similarity merges reason & impact with " | ".
        db.add_engineering_decision(
            "Adopt Tauri IPC transport layer",
            "Lower latency",
            "Safer boundary",
        )
        .await
        .unwrap();
        db.add_engineering_decision(
            "Adopt Tauri IPC transport layers",
            "Single writer owner",
            "Cleaner packaging",
        )
        .await
        .unwrap();
        let decisions = db.get_engineering_decisions().await.unwrap();
        assert_eq!(decisions.len(), 1);
        assert_eq!(decisions[0].reason, "Lower latency | Single writer owner");
        assert_eq!(
            decisions[0].impact.as_deref(),
            Some("Safer boundary | Cleaner packaging")
        );

        let metrics = db.runtime_db_metrics().await.unwrap();
        assert!(metrics.sqlite_online);
        assert_eq!(metrics.total_sessions, 0);
        assert_eq!(metrics.total_events_in_log, 0);
    }

    #[tokio::test]
    async fn personal_memory_upsert_recall_pin_and_settings_lifecycle() {
        let dir = tempdir().expect("create tempdir");
        let db = SqliteDatabase::open(dir.path().join("memory.db")).expect("open sqlite");

        let defaults = db.get_personal_memory_settings().await.unwrap();
        assert!(defaults.auto_recall_enabled);
        assert!(defaults.auto_capture_enabled);
        assert!(!defaults.allow_cloud_context);

        let m1 = db
            .upsert_personal_memory(PersonalMemoryUpsert {
                id: None,
                category: Some("study".to_string()),
                title: "Exame de Sistemas Distribuídos".to_string(),
                content: "O exame final é no dia 14 de janeiro e foca consenso Raft e Paxos."
                    .to_string(),
                tags: vec!["#Exame".to_string(), "raft".to_string()],
                source: Some("chat".to_string()),
                importance: Some(5),
                pinned: Some(false),
            })
            .await
            .unwrap();
        assert_eq!(m1.category, "study");
        assert_eq!(m1.tags, vec!["exame".to_string(), "raft".to_string()]);

        // Upsert with same category + title deduplicates cleanly in place.
        let m1_updated = db
            .upsert_personal_memory(PersonalMemoryUpsert {
                id: None,
                category: Some("study".to_string()),
                title: "exame de sistemas distribuídos".to_string(),
                content: "Exame dia 14 de janeiro — Raft, Paxos e replicação.".to_string(),
                tags: vec!["exame".to_string(), "raft".to_string()],
                source: Some("chat".to_string()),
                importance: Some(5),
                pinned: None,
            })
            .await
            .unwrap();
        assert_eq!(m1_updated.id, m1.id);

        let m2 = db
            .upsert_personal_memory(PersonalMemoryUpsert {
                id: None,
                category: Some("preference".to_string()),
                title: "Idioma preferido".to_string(),
                content: "Responder sempre em Português de Portugal direto e conciso.".to_string(),
                tags: vec!["estilo".to_string()],
                source: Some("manual".to_string()),
                importance: Some(4),
                pinned: Some(true),
            })
            .await
            .unwrap();
        assert!(m2.pinned);

        // Accent-insensitive Portuguese recall matches "sistemas distribuidos" AND surfaces pinned memory.
        let recalled = db
            .recall_personal_memories("como preparo o exame de sistemas distribuidos?", 4, true)
            .await
            .unwrap();
        assert_eq!(recalled.len(), 2);
        assert!(recalled.iter().any(|r| r.id == m1.id));
        assert!(recalled.iter().any(|r| r.id == m2.id));

        // Verify recall_count incremented.
        let listed = db.list_personal_memories(Some("study".into()), None, 10).await.unwrap();
        assert_eq!(listed.len(), 1);
        assert_eq!(listed[0].recall_count, 1);

        // Settings update & delete work cleanly.
        let next_settings = db
            .set_personal_memory_settings(PersonalMemorySettings {
                auto_recall_enabled: true,
                auto_capture_enabled: false,
                allow_cloud_context: true,
            })
            .await
            .unwrap();
        assert!(!next_settings.auto_capture_enabled);
        assert!(next_settings.allow_cloud_context);
        assert!(db.delete_personal_memory(&m1.id).await.unwrap());
        assert_eq!(db.list_personal_memories(None, None, 10).await.unwrap().len(), 1);
    }

    #[tokio::test]
    async fn rho_records_trajectories_and_synthesizes_compounding_rules_transactionally() {
        let dir = tempdir().expect("create tempdir");
        let db = SqliteDatabase::open(dir.path().join("rho.db")).expect("open sqlite");
        db.rho_ensure_schema().await.unwrap();

        let base_ts = 10_000.0;
        // Stale failure older than 3600s does not count toward repeating pattern.
        let old = db
            .rho_record_trajectory(
                "req-0",
                "coder",
                "fp0",
                "VALIDATION_FAILED",
                1,
                "SCHEMA:missing_path",
                Some(base_ts - 4000.0),
            )
            .await
            .unwrap();
        assert_eq!(old.failure_count, 1);
        assert!(old.synthesized_rule.is_none());

        // First recent failure still < 2 within 3600s window.
        let first_recent = db
            .rho_record_trajectory(
                "req-1",
                "coder",
                "fp1",
                "VALIDATION_FAILED",
                2,
                "SCHEMA:missing_path",
                Some(base_ts),
            )
            .await
            .unwrap();
        assert_eq!(first_recent.failure_count, 1);
        assert!(first_recent.synthesized_rule.is_none());

        // Second recent failure within 3600s synthesizes an AUTO-RULE atomically.
        let second_recent = db
            .rho_record_trajectory(
                "req-2",
                "coder",
                "fp2",
                "PROVIDER_FAILED",
                1,
                "SCHEMA:missing_path",
                Some(base_ts + 30.0),
            )
            .await
            .unwrap();
        assert_eq!(second_recent.failure_count, 2);
        let rule = second_recent
            .synthesized_rule
            .expect("rule synthesized at 2+ recent failures");
        assert!(rule.contains("AUTO-RULE [RHO-coder]: Evita falha SCHEMA:missing_path."));

        // Concurrent RHO trajectory writes complete cleanly on single-writer actor.
        let mut tasks = Vec::new();
        for idx in 0..8 {
            let db_clone = db.clone();
            tasks.push(tokio::spawn(async move {
                db_clone
                    .rho_record_trajectory(
                        format!("req-conc-{idx}"),
                        "planner",
                        format!("fp-{idx}"),
                        "SUCCEEDED",
                        1,
                        "",
                        Some(10_500.0 + idx as f64),
                    )
                    .await
                    .unwrap()
            }));
        }
        for t in tasks {
            t.await.unwrap();
        }

        let coder_rules = db.rho_get_compounding_rules("coder", 5).await.unwrap();
        assert_eq!(coder_rules.len(), 1);
        assert_eq!(coder_rules[0], rule);
        assert!(db
            .rho_get_compounding_rules("planner", 5)
            .await
            .unwrap()
            .is_empty());
    }

    #[tokio::test]
    async fn app_settings_persist_and_remove_across_reopen() {
        let dir = tempdir().expect("create tempdir");
        let db_path = dir.path().join("settings.db");

        {
            let db = SqliteDatabase::open(&db_path).expect("open sqlite");
            assert_eq!(db.get_app_setting(OBSIDIAN_VAULT_PATH_SETTING_KEY).await.unwrap(), None);

            db.set_app_setting(OBSIDIAN_VAULT_PATH_SETTING_KEY, r"C:\Users\Demo\NotesVault")
                .await
                .unwrap();
            assert_eq!(
                db.get_app_setting(OBSIDIAN_VAULT_PATH_SETTING_KEY).await.unwrap().as_deref(),
                Some(r"C:\Users\Demo\NotesVault")
            );

            // Overwrite setting cleanly
            db.set_app_setting(OBSIDIAN_VAULT_PATH_SETTING_KEY, r"D:\Vaults\WorkVault")
                .await
                .unwrap();
        }

        // Reopen fresh instance simulating app restart
        let db2 = SqliteDatabase::open(&db_path).expect("reopen sqlite");
        assert_eq!(
            db2.get_app_setting(OBSIDIAN_VAULT_PATH_SETTING_KEY).await.unwrap().as_deref(),
            Some(r"D:\Vaults\WorkVault")
        );
        assert_eq!(
            read_app_setting_sync(&db_path, OBSIDIAN_VAULT_PATH_SETTING_KEY)
                .unwrap()
                .as_deref(),
            Some(r"D:\Vaults\WorkVault")
        );

        assert!(db2.delete_app_setting(OBSIDIAN_VAULT_PATH_SETTING_KEY).await.unwrap());
        assert!(!db2.delete_app_setting(OBSIDIAN_VAULT_PATH_SETTING_KEY).await.unwrap());
        drop(db2);

        let db3 = SqliteDatabase::open(&db_path).expect("reopen after delete");
        assert_eq!(db3.get_app_setting(OBSIDIAN_VAULT_PATH_SETTING_KEY).await.unwrap(), None);
    }
}
