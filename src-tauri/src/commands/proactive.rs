//! Proactive Background Agents Engine (System Tray daemon + real local collectors).
//!
//! Runs lightweight scheduled & event-driven background automations discreetly inside the
//! Rust Tauri process without mutating host state or fabricating telemetry:
//! - `daily_briefing`: compiles real SQLite sessions/projects/events, Study catalog,
//!   Obsidian Vault state, and Sentinel shadow telemetry.
//! - `lecture_auto_synth`: monitors `data/study/imports`, `data/study/uploads`, and the
//!   Study catalog for newly added lectures/PDFs/recordings.
//! - `project_watcher`: confined watch over `workspace/projects` detecting created,
//!   modified, or removed source files.
//! - `sentinel_patrol`: executes read-only `SentinelScheduler::tick_once()` telemetry and
//!   surfaces memory pressure or security anomalies.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, UNIX_EPOCH};

use chrono::{DateTime, SecondsFormat, Utc};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, State};
use tokio::sync::{watch, Mutex};
use uuid::Uuid;

use crate::commands::media::RuntimeServices;
use crate::error::AppError;
use crate::knowledge::vault::{get_obsidian_vault_snapshot, ObsidianVaultConnectionState};
use crate::permissions::path_jail::resolve_confined_path;
use crate::sentinel::scheduler::SentinelScheduler;
use crate::sentinel::watchdog_store::SentinelWatchdog;
use crate::storage::sqlite::{read_app_setting_sync, ProactiveBriefingRecord, SqliteDatabase};
use crate::storage::study_store::StudyStore;

pub const JARVIS_PROACTIVE_BRIEFING_EVENT: &str = "jarvis:proactive_briefing";
pub const JARVIS_PROACTIVE_STATE_EVENT: &str = "jarvis:proactive_state";

const SETTING_CLOSE_TO_TRAY: &str = "proactive.close_to_tray";
const SETTING_PAUSED: &str = "proactive.paused";
const SETTING_AGENTS_CONFIG: &str = "proactive.agents_config";

const STUDY_WATCH_EXTENSIONS: &[&str] = &[
    "pdf", "mp4", "mp3", "wav", "m4a", "mkv", "webm", "pptx", "docx", "md", "txt",
];
const IGNORED_WATCH_DIRS: &[&str] = &[
    "node_modules",
    ".git",
    "target",
    "dist",
    "build",
    "__pycache__",
    ".venv",
    "venv",
    ".next",
];
const MAX_SCAN_ENTRIES: usize = 2000;

fn snapshot_setting_key(agent_id: &str) -> String {
    format!("proactive.snapshot.{agent_id}")
}

fn utc_now_iso() -> String {
    Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true)
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProactiveAgentConfig {
    pub id: String,
    pub name: String,
    pub description: String,
    pub trigger_kind: String,
    pub enabled: bool,
    pub interval_minutes: u64,
    pub schedule_cron: Option<String>,
    pub watch_target: Option<String>,
    pub last_run_at: Option<String>,
    pub last_status: String,
    pub runs_count: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct PersistedAgentOverride {
    enabled: bool,
    interval_minutes: u64,
    schedule_cron: Option<String>,
    last_run_at: Option<String>,
    last_status: String,
    runs_count: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProactiveBriefingItem {
    pub id: String,
    pub agent_id: String,
    pub agent_name: String,
    pub title: String,
    pub summary: String,
    pub details: Value,
    pub severity: String,
    pub read: bool,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProactiveStatePayload {
    pub close_to_tray: bool,
    pub paused: bool,
    pub global_shortcut: String,
    pub active_agents_count: usize,
    pub unread_briefings_count: usize,
    pub agents: Vec<ProactiveAgentConfig>,
    pub briefings: Vec<ProactiveBriefingItem>,
}

fn default_proactive_agents() -> Vec<ProactiveAgentConfig> {
    vec![
        ProactiveAgentConfig {
            id: "daily_briefing".to_string(),
            name: "Briefing Diário Matinal".to_string(),
            description: "Compila sessões, projetos, documentos de estudo, estado do Vault Obsidian e alertas do Sentinel.".to_string(),
            trigger_kind: "schedule".to_string(),
            enabled: true,
            interval_minutes: 360,
            schedule_cron: Some("30 8 * * *".to_string()),
            watch_target: Some("database.db + Obsidian Vault".to_string()),
            last_run_at: None,
            last_status: "idle".to_string(),
            runs_count: 0,
        },
        ProactiveAgentConfig {
            id: "lecture_auto_synth".to_string(),
            name: "Síntese Automática de Aulas".to_string(),
            description: "Monitoriza novas aulas gravadas, PDFs e apontamentos em data/study para preparar síntese imediata.".to_string(),
            trigger_kind: "file_watch".to_string(),
            enabled: true,
            interval_minutes: 5,
            schedule_cron: None,
            watch_target: Some("data/study".to_string()),
            last_run_at: None,
            last_status: "idle".to_string(),
            runs_count: 0,
        },
        ProactiveAgentConfig {
            id: "project_watcher".to_string(),
            name: "Monitor de Alterações em Projetos".to_string(),
            description: "Acompanha discretamente ficheiros criados ou editados em workspace/projects dentro da path jail.".to_string(),
            trigger_kind: "file_watch".to_string(),
            enabled: true,
            interval_minutes: 3,
            schedule_cron: None,
            watch_target: Some("workspace/projects".to_string()),
            last_run_at: None,
            last_status: "idle".to_string(),
            runs_count: 0,
        },
        ProactiveAgentConfig {
            id: "sentinel_patrol".to_string(),
            name: "Patrulha Discreta Sentinel".to_string(),
            description: "Recolhe telemetria read-only (ShadowMode) de memória, processos protegidos e eventos de segurança.".to_string(),
            trigger_kind: "interval".to_string(),
            enabled: true,
            interval_minutes: 30,
            schedule_cron: None,
            watch_target: Some("Sentinel ShadowMode (read-only)".to_string()),
            last_run_at: None,
            last_status: "idle".to_string(),
            runs_count: 0,
        },
    ]
}

fn agent_display_name(agent_id: &str, agents: &[ProactiveAgentConfig]) -> String {
    agents
        .iter()
        .find(|a| a.id == agent_id)
        .map(|a| a.name.clone())
        .unwrap_or_else(|| agent_id.to_string())
}

fn parse_bool_setting(raw: Option<String>, default_val: bool) -> bool {
    match raw.as_deref().map(str::trim) {
        Some("true" | "1" | "yes") => true,
        Some("false" | "0" | "no") => false,
        _ => default_val,
    }
}

fn record_to_item(
    rec: ProactiveBriefingRecord,
    agents: &[ProactiveAgentConfig],
) -> ProactiveBriefingItem {
    let details = serde_json::from_str::<Value>(&rec.details_json).unwrap_or_else(|_| json!({}));
    let agent_name = agent_display_name(&rec.agent_id, agents);
    ProactiveBriefingItem {
        id: rec.id,
        agent_id: rec.agent_id,
        agent_name,
        title: rec.title,
        summary: rec.summary,
        details,
        severity: rec.severity,
        read: rec.read,
        created_at: rec.created_at,
    }
}

fn scan_directory_fingerprints(
    base_dir: &Path,
    allowed_extensions: Option<&[&str]>,
    max_depth: usize,
) -> BTreeMap<String, String> {
    let mut out = BTreeMap::new();
    if !base_dir.is_dir() {
        return out;
    }

    fn walk(
        root: &Path,
        current: &Path,
        depth: usize,
        max_depth: usize,
        allowed_ext: Option<&[&str]>,
        out: &mut BTreeMap<String, String>,
    ) {
        if depth > max_depth || out.len() >= MAX_SCAN_ENTRIES {
            return;
        }
        let Ok(entries) = fs::read_dir(current) else {
            return;
        };
        for entry in entries.flatten() {
            if out.len() >= MAX_SCAN_ENTRIES {
                break;
            }
            let path = entry.path();
            let file_name = entry.file_name().to_string_lossy().to_string();
            if file_name.starts_with('.') {
                continue;
            }
            let Ok(meta) = entry.metadata() else {
                continue;
            };
            if meta.is_dir() {
                if IGNORED_WATCH_DIRS
                    .iter()
                    .any(|ignored| ignored.eq_ignore_ascii_case(&file_name))
                {
                    continue;
                }
                walk(root, &path, depth + 1, max_depth, allowed_ext, out);
            } else if meta.is_file() {
                if let Some(exts) = allowed_ext {
                    let ext = path
                        .extension()
                        .and_then(|e| e.to_str())
                        .map(|s| s.to_ascii_lowercase())
                        .unwrap_or_default();
                    if !exts.iter().any(|allowed| *allowed == ext) {
                        continue;
                    }
                }
                let rel = path
                    .strip_prefix(root)
                    .unwrap_or(&path)
                    .to_string_lossy()
                    .replace('\\', "/");
                let mtime_secs = meta
                    .modified()
                    .ok()
                    .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                    .map(|d| d.as_secs())
                    .unwrap_or(0);
                out.insert(rel, format!("{}:{mtime_secs}", meta.len()));
            }
        }
    }

    walk(base_dir, base_dir, 0, max_depth, allowed_extensions, &mut out);
    out
}

pub struct ProactiveRuntimeState {
    project_root: PathBuf,
    db: Arc<SqliteDatabase>,
    study_store: Arc<StudyStore>,
    sentinel: Arc<SentinelScheduler>,
    sentinel_watchdog: Arc<SentinelWatchdog>,
    close_to_tray: AtomicBool,
    paused: AtomicBool,
    agents: Mutex<Vec<ProactiveAgentConfig>>,
    shutdown_tx: watch::Sender<bool>,
}

impl ProactiveRuntimeState {
    pub fn open(
        project_root: PathBuf,
        db: Arc<SqliteDatabase>,
        study_store: Arc<StudyStore>,
        sentinel: Arc<SentinelScheduler>,
        sentinel_watchdog: Arc<SentinelWatchdog>,
    ) -> Arc<Self> {
        let db_path = db.database_path();
        let close_to_tray = parse_bool_setting(
            read_app_setting_sync(db_path, SETTING_CLOSE_TO_TRAY).ok().flatten(),
            true,
        );
        let paused = parse_bool_setting(
            read_app_setting_sync(db_path, SETTING_PAUSED).ok().flatten(),
            false,
        );

        let mut agents = default_proactive_agents();
        if let Ok(Some(raw_cfg)) = read_app_setting_sync(db_path, SETTING_AGENTS_CONFIG) {
            if let Ok(overrides) =
                serde_json::from_str::<BTreeMap<String, PersistedAgentOverride>>(&raw_cfg)
            {
                for agent in &mut agents {
                    if let Some(ov) = overrides.get(&agent.id) {
                        agent.enabled = ov.enabled;
                        agent.interval_minutes = ov.interval_minutes.clamp(1, 1440);
                        agent.schedule_cron = ov.schedule_cron.clone();
                        agent.last_run_at = ov.last_run_at.clone();
                        agent.last_status = ov.last_status.clone();
                        agent.runs_count = ov.runs_count;
                    }
                }
            }
        }

        let (shutdown_tx, _rx) = watch::channel(false);
        Arc::new(Self {
            project_root,
            db,
            study_store,
            sentinel,
            sentinel_watchdog,
            close_to_tray: AtomicBool::new(close_to_tray),
            paused: AtomicBool::new(paused),
            agents: Mutex::new(agents),
            shutdown_tx,
        })
    }

    pub fn is_close_to_tray(&self) -> bool {
        self.close_to_tray.load(Ordering::Relaxed)
    }

    pub fn is_paused(&self) -> bool {
        self.paused.load(Ordering::Relaxed)
    }

    pub fn shutdown(&self) {
        let _ = self.shutdown_tx.send(true);
    }

    pub async fn set_settings(
        &self,
        close_to_tray: Option<bool>,
        paused: Option<bool>,
    ) -> Result<(bool, bool), AppError> {
        if let Some(val) = close_to_tray {
            self.close_to_tray.store(val, Ordering::Relaxed);
            self.db
                .set_app_setting(SETTING_CLOSE_TO_TRAY, if val { "true" } else { "false" })
                .await
                .map_err(|e| AppError::new("PROACTIVE_SETTINGS_ERROR", e))?;
        }
        if let Some(val) = paused {
            self.paused.store(val, Ordering::Relaxed);
            self.db
                .set_app_setting(SETTING_PAUSED, if val { "true" } else { "false" })
                .await
                .map_err(|e| AppError::new("PROACTIVE_SETTINGS_ERROR", e))?;
        }
        Ok((self.is_close_to_tray(), self.is_paused()))
    }

    pub async fn toggle_pause(&self) -> Result<bool, AppError> {
        let next = !self.is_paused();
        self.set_settings(None, Some(next)).await?;
        Ok(next)
    }

    async fn persist_agents_locked(&self, agents: &[ProactiveAgentConfig]) {
        let mut map = BTreeMap::new();
        for a in agents {
            map.insert(
                a.id.clone(),
                PersistedAgentOverride {
                    enabled: a.enabled,
                    interval_minutes: a.interval_minutes,
                    schedule_cron: a.schedule_cron.clone(),
                    last_run_at: a.last_run_at.clone(),
                    last_status: a.last_status.clone(),
                    runs_count: a.runs_count,
                },
            );
        }
        if let Ok(serialized) = serde_json::to_string(&map) {
            let _ = self
                .db
                .set_app_setting(SETTING_AGENTS_CONFIG, serialized)
                .await;
        }
    }

    pub async fn toggle_agent(
        &self,
        agent_id: &str,
        enabled: bool,
        interval_minutes: Option<u64>,
        schedule_cron: Option<String>,
    ) -> Result<ProactiveAgentConfig, AppError> {
        let mut guard = self.agents.lock().await;
        let Some(agent) = guard.iter_mut().find(|a| a.id == agent_id) else {
            return Err(AppError::new(
                "PROACTIVE_AGENT_NOT_FOUND",
                format!("Agente proativo desconhecido: {agent_id}"),
            ));
        };
        agent.enabled = enabled;
        if let Some(mins) = interval_minutes {
            agent.interval_minutes = mins.clamp(1, 1440);
        }
        if let Some(cron) = schedule_cron {
            let trimmed = cron.trim().to_string();
            agent.schedule_cron = if trimmed.is_empty() {
                None
            } else {
                Some(trimmed)
            };
        }
        let cloned = agent.clone();
        self.persist_agents_locked(&guard).await;
        Ok(cloned)
    }

    pub async fn active_agents_count(&self) -> usize {
        self.agents
            .lock()
            .await
            .iter()
            .filter(|a| a.enabled)
            .count()
    }

    pub async fn get_state_payload(&self, limit: i64) -> Result<ProactiveStatePayload, AppError> {
        let agents = self.agents.lock().await.clone();
        let active_agents_count = agents.iter().filter(|a| a.enabled).count();
        let unread_count = self
            .db
            .count_unread_proactive_briefings()
            .await
            .map_err(|e| AppError::new("PROACTIVE_DB_ERROR", e))?
            .max(0) as usize;
        let records = self
            .db
            .list_proactive_briefings(limit, false)
            .await
            .map_err(|e| AppError::new("PROACTIVE_DB_ERROR", e))?;
        let briefings = records
            .into_iter()
            .map(|r| record_to_item(r, &agents))
            .collect();

        Ok(ProactiveStatePayload {
            close_to_tray: self.is_close_to_tray(),
            paused: self.is_paused(),
            global_shortcut: "Alt+Space".to_string(),
            active_agents_count,
            unread_briefings_count: unread_count,
            agents,
            briefings,
        })
    }

    pub async fn list_briefings(
        &self,
        limit: i64,
        unread_only: bool,
    ) -> Result<Vec<ProactiveBriefingItem>, AppError> {
        let agents = self.agents.lock().await.clone();
        let records = self
            .db
            .list_proactive_briefings(limit, unread_only)
            .await
            .map_err(|e| AppError::new("PROACTIVE_DB_ERROR", e))?;
        Ok(records
            .into_iter()
            .map(|r| record_to_item(r, &agents))
            .collect())
    }

    async fn load_snapshot_map(&self, agent_id: &str) -> Option<BTreeMap<String, String>> {
        let key = snapshot_setting_key(agent_id);
        let raw = self.db.get_app_setting(key).await.ok().flatten()?;
        serde_json::from_str::<BTreeMap<String, String>>(&raw).ok()
    }

    async fn save_snapshot_map(&self, agent_id: &str, snap: &BTreeMap<String, String>) {
        let key = snapshot_setting_key(agent_id);
        if let Ok(serialized) = serde_json::to_string(snap) {
            let _ = self.db.set_app_setting(key, serialized).await;
        }
    }

    async fn record_agent_execution(&self, agent_id: &str, status: &str) {
        let mut guard = self.agents.lock().await;
        if let Some(agent) = guard.iter_mut().find(|a| a.id == agent_id) {
            agent.last_run_at = Some(utc_now_iso());
            agent.last_status = status.to_string();
            agent.runs_count = agent.runs_count.saturating_add(1);
        }
        self.persist_agents_locked(&guard).await;
    }

    /// Runs a real local collector for `agent_id`.
    /// When `manual == false` (background tick), watch agents only emit a briefing when real changes
    /// or anomalies occur, avoiding notification noise.
    pub async fn run_agent(
        &self,
        agent_id: &str,
        manual: bool,
    ) -> Result<Option<ProactiveBriefingItem>, AppError> {
        let agent_exists = {
            let guard = self.agents.lock().await;
            guard.iter().any(|a| a.id == agent_id)
        };
        if !agent_exists {
            return Err(AppError::new(
                "PROACTIVE_AGENT_NOT_FOUND",
                format!("Agente proativo desconhecido: {agent_id}"),
            ));
        }

        let produced: Option<(String, String, Value, String, String)> = match agent_id {
            "daily_briefing" => Some(self.collect_daily_briefing().await?),
            "lecture_auto_synth" => self.collect_lecture_auto_synth(manual).await?,
            "project_watcher" => self.collect_project_watcher(manual).await?,
            "sentinel_patrol" => self.collect_sentinel_patrol(manual).await?,
            _ => None,
        };

        let Some((title, summary, details, severity, status_label)) = produced else {
            self.record_agent_execution(agent_id, "ok").await;
            return Ok(None);
        };

        let briefing_id = format!("brf_{}", Uuid::new_v4().simple());
        let details_str = serde_json::to_string(&details).unwrap_or_else(|_| "{}".to_string());
        let rec = self
            .db
            .insert_proactive_briefing(
                &briefing_id,
                agent_id,
                &title,
                &summary,
                &details_str,
                &severity,
            )
            .await
            .map_err(|e| AppError::new("PROACTIVE_BRIEFING_SAVE_ERROR", e))?;

        let _ = self
            .db
            .append_event_log(
                "proactive.briefing_created",
                Some(format!("{agent_id}: {title}")),
            )
            .await;

        self.record_agent_execution(agent_id, &status_label).await;
        let agents = self.agents.lock().await.clone();
        Ok(Some(record_to_item(rec, &agents)))
    }

    async fn collect_daily_briefing(&self) -> Result<(String, String, Value, String, String), AppError> {
        let sessions = self.db.list_sessions(25).await.unwrap_or_default();
        let projects = self.db.list_projects(25).await.unwrap_or_default();
        let recent_events = self.db.list_event_logs(15).await.unwrap_or_default();
        let _ = self.study_store.refresh().await;
        let study_docs = self.study_store.list_documents().await;
        let obsidian = get_obsidian_vault_snapshot(&self.db).await;
        let sentinel_payload = self.sentinel_watchdog.shadow_telemetry_payload().await;

        let open_events = sentinel_payload
            .get("open_events_count")
            .and_then(Value::as_u64)
            .unwrap_or(0);
        let high_risk = sentinel_payload
            .get("high_risk_events_count")
            .and_then(Value::as_u64)
            .unwrap_or(0);
        let mem_pct = sentinel_payload
            .get("memory_load_pct")
            .and_then(Value::as_u64)
            .unwrap_or(0);
        let proc_count = sentinel_payload
            .get("process_count")
            .and_then(Value::as_u64)
            .unwrap_or(0);

        let vault_label = match obsidian.status.state {
            ObsidianVaultConnectionState::Connected => format!(
                "Vault Obsidian ligado ({} notas)",
                obsidian.notes.len()
            ),
            ObsidianVaultConnectionState::Unconfigured => "Vault Obsidian por configurar".to_string(),
            ObsidianVaultConnectionState::Error => "Vault Obsidian com erro de acesso".to_string(),
        };

        let latest_session = sessions
            .first()
            .map(|s| s.name.clone())
            .unwrap_or_else(|| "nenhuma".to_string());

        let summary = format!(
            "{} sessões (mais recente: {}), {} projetos, {} documentos de estudo, {}. Sentinel ShadowMode: {} eventos abertos ({} risco alto).",
            sessions.len(),
            latest_session,
            projects.len(),
            study_docs.len(),
            vault_label,
            open_events,
            high_risk,
        );

        let severity = if high_risk > 0 || mem_pct >= 90 {
            "warning"
        } else {
            "info"
        };

        let details = json!({
            "sessions_count": sessions.len(),
            "latest_session": latest_session,
            "projects_count": projects.len(),
            "study_documents_count": study_docs.len(),
            "obsidian_state": obsidian.status.state,
            "obsidian_notes_count": obsidian.notes.len(),
            "sentinel_open_events": open_events,
            "sentinel_high_risk_events": high_risk,
            "sentinel_memory_load_pct": mem_pct,
            "sentinel_process_count": proc_count,
            "recent_events_count": recent_events.len(),
        });

        Ok((
            "Briefing Diário do JARVIS OS".to_string(),
            summary,
            details,
            severity.to_string(),
            "ok".to_string(),
        ))
    }

    async fn collect_lecture_auto_synth(
        &self,
        manual: bool,
    ) -> Result<Option<(String, String, Value, String, String)>, AppError> {
        let _ = self.study_store.refresh().await;
        let study_docs = self.study_store.list_documents().await;

        let study_root = self.project_root.join("data").join("study");
        let mut current = BTreeMap::new();
        for sub in ["imports", "uploads"] {
            let dir = study_root.join(sub);
            for (rel, sig) in scan_directory_fingerprints(&dir, Some(STUDY_WATCH_EXTENSIONS), 2) {
                current.insert(format!("{sub}/{rel}"), sig);
            }
        }
        for doc in &study_docs {
            if let Some(id) = doc.get("id").and_then(Value::as_str) {
                let title = doc
                    .get("title")
                    .and_then(Value::as_str)
                    .unwrap_or(id);
                let updated = doc
                    .get("updated_at")
                    .or_else(|| doc.get("created_at"))
                    .and_then(Value::as_str)
                    .unwrap_or("");
                current.insert(format!("catalog:{id}"), format!("{title}|{updated}"));
            }
        }

        let previous = self.load_snapshot_map("lecture_auto_synth").await;
        self.save_snapshot_map("lecture_auto_synth", &current).await;

        let mut added = Vec::new();
        let mut updated = Vec::new();
        if let Some(prev) = previous {
            for (k, v) in &current {
                match prev.get(k) {
                    None => added.push(k.clone()),
                    Some(old) if old != v => updated.push(k.clone()),
                    _ => {}
                }
            }
        } else if !manual {
            // Baseline seeded cleanly on first background tick.
            return Ok(None);
        }

        let has_changes = !added.is_empty() || !updated.is_empty();
        if !manual && !has_changes {
            return Ok(None);
        }

        let summary = if has_changes {
            format!(
                "Detetados {} novos ficheiros/aulas e {} atualizações em data/study (catálogo total: {} documentos prontos para síntese).",
                added.len(),
                updated.len(),
                study_docs.len(),
            )
        } else {
            format!(
                "Biblioteca de estudos verificada: {} documentos indexados e {} ficheiros monitorizados em data/study sem novas alterações.",
                study_docs.len(),
                current.len().saturating_sub(study_docs.len()),
            )
        };

        let details = json!({
            "study_documents_count": study_docs.len(),
            "watched_files_count": current.len().saturating_sub(study_docs.len()),
            "added": added.iter().take(15).cloned().collect::<Vec<_>>(),
            "updated": updated.iter().take(15).cloned().collect::<Vec<_>>(),
        });

        Ok(Some((
            if has_changes {
                "Novas Aulas / Documentos Detetados".to_string()
            } else {
                "Estado da Biblioteca de Aulas & Estudos".to_string()
            },
            summary,
            details,
            "info".to_string(),
            if has_changes { "changed" } else { "ok" }.to_string(),
        )))
    }

    async fn collect_project_watcher(
        &self,
        manual: bool,
    ) -> Result<Option<(String, String, Value, String, String)>, AppError> {
        let projects_dir = resolve_confined_path(&self.project_root, Path::new("workspace/projects"))
            .unwrap_or_else(|_| self.project_root.join("workspace").join("projects"));

        let current = scan_directory_fingerprints(&projects_dir, None, 4);
        let previous = self.load_snapshot_map("project_watcher").await;
        self.save_snapshot_map("project_watcher", &current).await;

        let mut added = Vec::new();
        let mut modified = Vec::new();
        let mut removed = Vec::new();
        if let Some(prev) = previous {
            for (k, v) in &current {
                match prev.get(k) {
                    None => added.push(k.clone()),
                    Some(old) if old != v => modified.push(k.clone()),
                    _ => {}
                }
            }
            for k in prev.keys() {
                if !current.contains_key(k) {
                    removed.push(k.clone());
                }
            }
        } else if !manual {
            // First scan establishes baseline without noise.
            return Ok(None);
        }

        let has_changes = !added.is_empty() || !modified.is_empty() || !removed.is_empty();
        if !manual && !has_changes {
            return Ok(None);
        }

        let mut impacted_projects = BTreeSet::new();
        for rel in added.iter().chain(modified.iter()).chain(removed.iter()) {
            if let Some(first_seg) = rel.split('/').next() {
                if !first_seg.is_empty() {
                    impacted_projects.insert(first_seg.to_string());
                }
            }
        }

        let mut total_projects = BTreeSet::new();
        for rel in current.keys() {
            if let Some(first_seg) = rel.split('/').next() {
                if !first_seg.is_empty() {
                    total_projects.insert(first_seg.to_string());
                }
            }
        }

        let summary = if has_changes {
            format!(
                "Alterações detetadas em workspace/projects: +{} criados, ~{} modificados, -{} removidos ({} projetos afetados).",
                added.len(),
                modified.len(),
                removed.len(),
                impacted_projects.len().max(1),
            )
        } else {
            format!(
                "Monitorização ativa sobre {} ficheiros em {} projetos dentro de workspace/projects — sem alterações desde a última verificação.",
                current.len(),
                total_projects.len(),
            )
        };

        let details = json!({
            "monitored_files_count": current.len(),
            "monitored_projects_count": total_projects.len(),
            "impacted_projects": impacted_projects.into_iter().collect::<Vec<_>>(),
            "added": added.iter().take(15).cloned().collect::<Vec<_>>(),
            "modified": modified.iter().take(15).cloned().collect::<Vec<_>>(),
            "removed": removed.iter().take(15).cloned().collect::<Vec<_>>(),
        });

        Ok(Some((
            if has_changes {
                "Alterações Detetadas nos Projetos".to_string()
            } else {
                "Estado do Monitor de Projetos".to_string()
            },
            summary,
            details,
            "info".to_string(),
            if has_changes { "changed" } else { "ok" }.to_string(),
        )))
    }

    async fn collect_sentinel_patrol(
        &self,
        manual: bool,
    ) -> Result<Option<(String, String, Value, String, String)>, AppError> {
        let obs = self
            .sentinel
            .tick_once()
            .await
            .map_err(|e| AppError::new("SENTINEL_PATROL_FAILED", e))?;
        let shadow = self.sentinel_watchdog.shadow_telemetry_payload().await;
        let open_events = shadow
            .get("open_events_count")
            .and_then(Value::as_u64)
            .unwrap_or(0);
        let high_risk = shadow
            .get("high_risk_events_count")
            .and_then(Value::as_u64)
            .unwrap_or(0);

        let has_alert = obs.high_memory_pressure || !obs.alerts.is_empty() || high_risk > 0;
        if !manual && !has_alert && obs.process_count == 0 {
            return Ok(None);
        }

        let severity = if has_alert { "warning" } else { "info" };
        let summary = format!(
            "ShadowMode ({}): {} processos ativos, memória a {}%, {} PIDs protegidos, {} eventos abertos ({} risco alto).",
            if obs.shadow_mode { "read-only" } else { "active" },
            obs.process_count,
            obs.memory.memory_load_pct,
            obs.protected_pid_count,
            open_events,
            high_risk,
        );

        let details = json!({
            "timestamp": obs.timestamp,
            "shadow_mode": obs.shadow_mode,
            "process_count": obs.process_count,
            "memory_load_pct": obs.memory.memory_load_pct,
            "high_memory_pressure": obs.high_memory_pressure,
            "protected_pid_count": obs.protected_pid_count,
            "alerts": obs.alerts,
            "open_events_count": open_events,
            "high_risk_events_count": high_risk,
        });

        Ok(Some((
            if has_alert {
                "Alerta da Patrulha Sentinel".to_string()
            } else {
                "Relatório da Patrulha Sentinel".to_string()
            },
            summary,
            details,
            severity.to_string(),
            if has_alert { "alert" } else { "ok" }.to_string(),
        )))
    }

    /// Evaluates enabled agents whose interval has elapsed and runs their real collectors.
    pub async fn tick_due_agents(&self) -> Vec<ProactiveBriefingItem> {
        if self.is_paused() {
            return Vec::new();
        }
        let now = Utc::now();
        let due_ids: Vec<String> = {
            let guard = self.agents.lock().await;
            guard
                .iter()
                .filter(|a| a.enabled)
                .filter(|a| match &a.last_run_at {
                    None => true,
                    Some(ts) => DateTime::parse_from_rfc3339(ts)
                        .map(|parsed| {
                            let elapsed = now.signed_duration_since(parsed.with_timezone(&Utc));
                            elapsed.num_seconds() >= (a.interval_minutes.max(1) as i64) * 60
                        })
                        .unwrap_or(true),
                })
                .map(|a| a.id.clone())
                .collect()
        };

        let mut emitted = Vec::new();
        for agent_id in due_ids {
            if let Ok(Some(item)) = self.run_agent(&agent_id, false).await {
                emitted.push(item);
            }
        }
        emitted
    }
}

pub fn spawn_proactive_scheduler(state: Arc<ProactiveRuntimeState>, app_handle: AppHandle) {
    let mut shutdown_rx = state.shutdown_tx.subscribe();
    tauri::async_runtime::spawn(async move {
        // Initial delay so window render & worker boot take priority.
        tokio::select! {
            _ = tokio::time::sleep(Duration::from_secs(6)) => {}
            _ = shutdown_rx.changed() => { return; }
        }

        // Refresh tray tooltip with initial persisted state.
        if let Ok(initial_state) = state.get_state_payload(25).await {
            crate::refresh_tray_tooltip(
                &app_handle,
                initial_state.active_agents_count,
                initial_state.unread_briefings_count,
                initial_state.paused,
            );
        }

        let mut interval = tokio::time::interval(Duration::from_secs(20));
        loop {
            tokio::select! {
                _ = shutdown_rx.changed() => {
                    break;
                }
                _ = interval.tick() => {
                    let briefings = state.tick_due_agents().await;
                    if !briefings.is_empty() {
                        for b in &briefings {
                            let _ = app_handle.emit(JARVIS_PROACTIVE_BRIEFING_EVENT, b);
                        }
                        if let Ok(payload) = state.get_state_payload(30).await {
                            crate::refresh_tray_tooltip(
                                &app_handle,
                                payload.active_agents_count,
                                payload.unread_briefings_count,
                                payload.paused,
                            );
                            let _ = app_handle.emit(JARVIS_PROACTIVE_STATE_EVENT, &payload);
                        }
                    }
                }
            }
        }
    });
}

async fn emit_state_and_refresh_tray(
    app: &AppHandle,
    state: &ProactiveRuntimeState,
) -> Result<ProactiveStatePayload, AppError> {
    let payload = state.get_state_payload(40).await?;
    crate::refresh_tray_tooltip(
        app,
        payload.active_agents_count,
        payload.unread_briefings_count,
        payload.paused,
    );
    let _ = app.emit(JARVIS_PROACTIVE_STATE_EVENT, &payload);
    Ok(payload)
}

#[tauri::command]
pub async fn proactive_get_state(
    services: State<'_, RuntimeServices>,
    limit: Option<i64>,
) -> Result<ProactiveStatePayload, AppError> {
    services
        .proactive
        .get_state_payload(limit.unwrap_or(40))
        .await
}

#[tauri::command]
pub async fn proactive_toggle_agent(
    app: AppHandle,
    services: State<'_, RuntimeServices>,
    agent_id: String,
    enabled: bool,
    interval_minutes: Option<u64>,
    schedule_cron: Option<String>,
) -> Result<ProactiveStatePayload, AppError> {
    services
        .proactive
        .toggle_agent(&agent_id, enabled, interval_minutes, schedule_cron)
        .await?;
    emit_state_and_refresh_tray(&app, &services.proactive).await
}

#[tauri::command]
pub async fn proactive_run_agent_now(
    app: AppHandle,
    services: State<'_, RuntimeServices>,
    agent_id: String,
) -> Result<Option<ProactiveBriefingItem>, AppError> {
    let briefing = services.proactive.run_agent(&agent_id, true).await?;
    if let Some(ref item) = briefing {
        let _ = app.emit(JARVIS_PROACTIVE_BRIEFING_EVENT, item);
    }
    let _ = emit_state_and_refresh_tray(&app, &services.proactive).await;
    Ok(briefing)
}

#[tauri::command]
pub async fn proactive_list_briefings(
    services: State<'_, RuntimeServices>,
    limit: Option<i64>,
    unread_only: Option<bool>,
) -> Result<Vec<ProactiveBriefingItem>, AppError> {
    services
        .proactive
        .list_briefings(limit.unwrap_or(40), unread_only.unwrap_or(false))
        .await
}

#[tauri::command]
pub async fn proactive_mark_briefing_read(
    app: AppHandle,
    services: State<'_, RuntimeServices>,
    briefing_id: String,
) -> Result<ProactiveStatePayload, AppError> {
    services
        .db
        .mark_proactive_briefing_read(&briefing_id)
        .await
        .map_err(|e| AppError::new("PROACTIVE_DB_ERROR", e))?;
    emit_state_and_refresh_tray(&app, &services.proactive).await
}

#[tauri::command]
pub async fn proactive_mark_all_briefings_read(
    app: AppHandle,
    services: State<'_, RuntimeServices>,
) -> Result<ProactiveStatePayload, AppError> {
    services
        .db
        .mark_all_proactive_briefings_read()
        .await
        .map_err(|e| AppError::new("PROACTIVE_DB_ERROR", e))?;
    emit_state_and_refresh_tray(&app, &services.proactive).await
}

#[tauri::command]
pub async fn proactive_set_settings(
    app: AppHandle,
    services: State<'_, RuntimeServices>,
    close_to_tray: Option<bool>,
    paused: Option<bool>,
) -> Result<ProactiveStatePayload, AppError> {
    services
        .proactive
        .set_settings(close_to_tray, paused)
        .await?;
    emit_state_and_refresh_tray(&app, &services.proactive).await
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    fn build_test_proactive(root: &Path) -> Arc<ProactiveRuntimeState> {
        let db = Arc::new(
            SqliteDatabase::open(root.join("database.db")).expect("open test sqlite db"),
        );
        let study_store = Arc::new(
            StudyStore::open(root.join("data").join("study")).expect("open test study store"),
        );
        let sentinel = Arc::new(SentinelScheduler::with_default_read_only(Arc::new(Vec::new)));
        let watchdog = SentinelWatchdog::open(root, Arc::clone(&sentinel));
        ProactiveRuntimeState::open(root.to_path_buf(), db, study_store, sentinel, watchdog)
    }

    #[tokio::test]
    async fn proactive_engine_persists_briefings_and_detects_real_project_changes() {
        let dir = tempdir().expect("create tempdir");
        let root = dir.path();
        let proj_dir = root.join("workspace").join("projects").join("demo-app");
        fs::create_dir_all(&proj_dir).expect("create project dir");
        fs::write(proj_dir.join("index.ts"), "export const v = 1;").expect("seed file");

        let engine = build_test_proactive(root);
        let initial = engine.get_state_payload(20).await.expect("initial state");
        assert!(initial.close_to_tray);
        assert!(!initial.paused);
        assert_eq!(initial.agents.len(), 4);
        assert_eq!(initial.unread_briefings_count, 0);

        // 1. Run daily_briefing manually -> persists real SQLite briefing
        let daily = engine
            .run_agent("daily_briefing", true)
            .await
            .expect("run daily_briefing")
            .expect("daily briefing emitted");
        assert_eq!(daily.agent_id, "daily_briefing");
        assert!(!daily.read);
        assert!(daily.details.get("sessions_count").is_some());

        // 2. First automatic project_watcher scan seeds baseline cleanly (no false noise)
        let first_watch = engine
            .run_agent("project_watcher", false)
            .await
            .expect("baseline scan");
        assert!(first_watch.is_none());

        // 3. Create a new file in workspace/projects -> automatic watcher detects real delta!
        fs::write(proj_dir.join("swarm.ts"), "export const parallel = true;")
            .expect("write new project file");
        let delta_briefing = engine
            .run_agent("project_watcher", false)
            .await
            .expect("delta scan")
            .expect("delta briefing emitted");
        assert_eq!(delta_briefing.agent_id, "project_watcher");
        let added = delta_briefing
            .details
            .get("added")
            .and_then(Value::as_array)
            .expect("added array");
        assert!(added
            .iter()
            .any(|v| v.as_str().unwrap_or("").contains("demo-app/swarm.ts")));

        // 4. Mark single & all read + verify settings persistence across re-open
        let state_before = engine.get_state_payload(20).await.unwrap();
        assert_eq!(state_before.unread_briefings_count, 2);

        engine
            .db
            .mark_proactive_briefing_read(&daily.id)
            .await
            .unwrap();
        assert_eq!(
            engine.db.count_unread_proactive_briefings().await.unwrap(),
            1
        );

        engine.db.mark_all_proactive_briefings_read().await.unwrap();
        assert_eq!(
            engine.db.count_unread_proactive_briefings().await.unwrap(),
            0
        );

        engine
            .set_settings(Some(false), Some(true))
            .await
            .expect("persist settings");
        engine
            .toggle_agent("sentinel_patrol", false, Some(15), None)
            .await
            .expect("toggle sentinel_patrol");

        // Re-open on same database to prove full SQLite persistence
        let reopened = build_test_proactive(root);
        assert!(!reopened.is_close_to_tray());
        assert!(reopened.is_paused());
        let reopened_state = reopened.get_state_payload(20).await.unwrap();
        let patrol = reopened_state
            .agents
            .iter()
            .find(|a| a.id == "sentinel_patrol")
            .expect("sentinel_patrol exists");
        assert!(!patrol.enabled);
        assert_eq!(patrol.interval_minutes, 15);
        assert_eq!(reopened_state.briefings.len(), 2);
    }

    #[tokio::test]
    async fn proactive_sentinel_patrol_collects_real_shadow_telemetry() {
        let dir = tempdir().expect("create tempdir");
        let engine = build_test_proactive(dir.path());
        let briefing = engine
            .run_agent("sentinel_patrol", true)
            .await
            .expect("sentinel_patrol succeeds")
            .expect("sentinel briefing emitted");
        assert_eq!(briefing.agent_id, "sentinel_patrol");
        assert_eq!(
            briefing.details.get("shadow_mode").and_then(Value::as_bool),
            Some(true)
        );
        assert!(
            briefing
                .details
                .get("protected_pid_count")
                .and_then(Value::as_u64)
                .unwrap_or(0)
                >= 3
        );
    }
}
