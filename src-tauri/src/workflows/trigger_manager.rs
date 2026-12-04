//! Background Scheduler & Trigger Manager for Cron, Interval, Internal Events,
//! Confined File Watching, GitHub REST Polling, and Authenticated Loopback Webhooks.

use std::collections::HashSet;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{Duration, UNIX_EPOCH};

use chrono::{DateTime, Duration as ChronoDuration, SecondsFormat, Utc};
use hmac::{Hmac, Mac};
use serde_json::{json, Value};
use sha2::Sha256;
use tokio::task::JoinHandle;

use crate::permissions::path_jail::resolve_confined_path;
use crate::protocol::ssrf_guard::validate_and_resolve_remote_url;
use crate::workers::supervisor::{WorkerPoolRole, WorkerSupervisor};
use crate::workflows::cron::CronSchedule;
use crate::workflows::dag_executor::DagExecutor;
use crate::workflows::event_bus::{InternalWorkflowEvent, WorkflowEventBus};
use crate::workflows::monitor::WorkflowMonitor;
use crate::workflows::persistence::{now_iso, WorkflowPersistence};
use crate::workflows::types::{TriggerKind, WorkflowRunRecord, WorkflowTriggerRecord};

type HmacSha256 = Hmac<Sha256>;

#[derive(Clone)]
pub struct TriggerManager {
    project_root: PathBuf,
    persistence: WorkflowPersistence,
    dag: DagExecutor,
    event_bus: WorkflowEventBus,
    monitor: WorkflowMonitor,
    workers: Option<Arc<WorkerSupervisor>>,
    shutdown_tx: tokio::sync::watch::Sender<bool>,
}

impl TriggerManager {
    pub fn new(
        project_root: PathBuf,
        persistence: WorkflowPersistence,
        dag: DagExecutor,
        event_bus: WorkflowEventBus,
        monitor: WorkflowMonitor,
        workers: Option<Arc<WorkerSupervisor>>,
    ) -> Self {
        let (shutdown_tx, _) = tokio::sync::watch::channel(false);
        Self {
            project_root,
            persistence,
            dag,
            event_bus,
            monitor,
            workers,
            shutdown_tx,
        }
    }

    /// Starts background scheduler tick loop and event bus subscription task cleanly.
    pub fn spawn_background(&self) -> (JoinHandle<()>, JoinHandle<()>) {
        let sched_mgr = self.clone();
        let mut sched_stop = self.shutdown_tx.subscribe();
        let sched_handle = tokio::spawn(async move {
            let mut ticker = tokio::time::interval(Duration::from_secs(5));
            ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
            loop {
                tokio::select! {
                    _ = ticker.tick() => {
                        if let Err(err) = sched_mgr.tick_due_triggers().await {
                            eprintln!("[WorkflowTriggerManager] tick error: {err}");
                        }
                    }
                    _ = sched_stop.changed() => break,
                }
            }
        });

        let ev_mgr = self.clone();
        let mut ev_rx = self.event_bus.subscribe();
        let mut ev_stop = self.shutdown_tx.subscribe();
        let ev_handle = tokio::spawn(async move {
            loop {
                tokio::select! {
                    recv_res = ev_rx.recv() => {
                        match recv_res {
                            Ok(event) => {
                                if let Err(err) = ev_mgr.handle_internal_event(&event).await {
                                    eprintln!("[WorkflowTriggerManager] event dispatch error: {err}");
                                }
                            }
                            Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => continue,
                            Err(_) => break,
                        }
                    }
                    _ = ev_stop.changed() => break,
                }
            }
        });

        (sched_handle, ev_handle)
    }

    pub fn signal_shutdown(&self) {
        let _ = self.shutdown_tx.send(true);
    }

    /// Evaluates all enabled scheduled/file-watch/GitHub-poll triggers due at current time.
    pub async fn tick_due_triggers(&self) -> Result<usize, String> {
        let triggers = self.persistence.list_enabled_triggers().await?;
        let now = Utc::now();
        let mut fired_count = 0usize;

        for trig in triggers {
            match trig.trigger_kind {
                TriggerKind::Schedule => {
                    if let Some(ref next_iso) = trig.next_fire_at {
                        if let Ok(due) = DateTime::parse_from_rfc3339(next_iso) {
                            if due.with_timezone(&Utc) <= now {
                                let bucket = next_iso.clone();
                                let next_after = compute_next_schedule_fire(&trig.config, now);
                                self.persistence
                                    .update_trigger_fire_state(
                                        &trig.id,
                                        Some(now_iso()),
                                        next_after,
                                        None,
                                    )
                                    .await?;

                                let idem = format!("sched:{}:{}", trig.id, bucket);
                                let ctx = json!({
                                    "trigger": {
                                        "kind": "schedule",
                                        "trigger_id": trig.id,
                                        "scheduled_for": bucket,
                                        "fired_at": now_iso(),
                                    }
                                });
                                if self
                                    .fire_trigger_run(&trig, "schedule", Some(idem), ctx)
                                    .await?
                                    .is_some()
                                {
                                    fired_count += 1;
                                }
                            }
                        }
                    }
                }
                TriggerKind::FileWatch => {
                    if is_due(&trig.next_fire_at, now) {
                        let next_check = (now + ChronoDuration::seconds(10))
                            .to_rfc3339_opts(SecondsFormat::Millis, true);
                        if self.poll_file_watch(&trig, &next_check).await? {
                            fired_count += 1;
                        }
                    }
                }
                TriggerKind::GithubPoll => {
                    if is_due(&trig.next_fire_at, now) {
                        let secs = trig
                            .config
                            .get("poll_interval_secs")
                            .and_then(Value::as_i64)
                            .unwrap_or(300)
                            .max(30);
                        let next_check = (now + ChronoDuration::seconds(secs))
                            .to_rfc3339_opts(SecondsFormat::Millis, true);
                        if self.poll_github_trigger(&trig, &next_check).await? {
                            fired_count += 1;
                        }
                    }
                }
                _ => {}
            }
        }
        Ok(fired_count)
    }

    pub async fn handle_internal_event(&self, event: &InternalWorkflowEvent) -> Result<usize, String> {
        let triggers = self.persistence.list_enabled_triggers().await?;
        let mut fired = 0usize;
        for trig in triggers {
            if trig.trigger_kind != TriggerKind::InternalEvent {
                continue;
            }
            let target_type = trig
                .config
                .get("event_type")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim();
            if target_type != event.event_type {
                continue;
            }
            if let Some(src_filter) = trig
                .config
                .get("source_filter")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
            {
                if event.source != src_filter {
                    continue;
                }
            }
            // Avoid infinite recursion if a workflow listens to its own completion event
            if event.event_type == "workflow.completed"
                && event.payload.get("workflow_id").and_then(Value::as_str) == Some(trig.workflow_id.as_str())
            {
                continue;
            }

            let idem = format!("ev:{}:{}", trig.id, event.id);
            let ctx = json!({
                "trigger": {
                    "kind": "internal_event",
                    "event_id": event.id,
                    "event_type": event.event_type,
                    "source": event.source,
                    "payload": event.payload,
                }
            });
            if self
                .fire_trigger_run(&trig, "internal_event", Some(idem), ctx)
                .await?
                .is_some()
            {
                fired += 1;
            }
        }
        let _ = self.persistence.mark_event_processed(&event.id).await;
        Ok(fired)
    }

    /// Invoked by Loopback Axum HTTP webhook route `/workflows/hooks/{hook_name}`.
    pub async fn dispatch_webhook(
        &self,
        hook_name: &str,
        shared_hmac_key: &[u8; 32],
        signature_hex: Option<&str>,
        idempotency_hdr: Option<&str>,
        body: Value,
        raw_body: &[u8],
    ) -> Result<Vec<WorkflowRunRecord>, String> {
        let triggers = self.persistence.list_enabled_triggers().await?;
        let mut launched = Vec::new();
        for trig in triggers {
            if trig.trigger_kind != TriggerKind::Webhook {
                continue;
            }
            let configured_hook = trig
                .config
                .get("hook_name")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim();
            if configured_hook != hook_name {
                continue;
            }

            let require_hmac = trig
                .config
                .get("require_hmac")
                .and_then(Value::as_bool)
                .unwrap_or(true);
            if require_hmac {
                let sig_raw = signature_hex
                    .map(|s| s.strip_prefix("sha256=").unwrap_or(s))
                    .unwrap_or("");
                let sig_bytes = hex::decode(sig_raw)
                    .map_err(|_| "SECURITY_VIOLATION: Assinatura HMAC ausente ou malformada".to_string())?;
                let mut mac = <HmacSha256 as Mac>::new_from_slice(shared_hmac_key)
                    .map_err(|e| e.to_string())?;
                mac.update(raw_body);
                mac.verify_slice(&sig_bytes)
                    .map_err(|_| "SECURITY_VIOLATION: Assinatura HMAC inválida".to_string())?;
            }

            let idem = idempotency_hdr.map(|k| format!("wh:{}:{}", trig.id, k.trim()));
            let ctx = json!({
                "trigger": {
                    "kind": "webhook",
                    "hook_name": hook_name,
                    "payload": body,
                    "received_at": now_iso(),
                }
            });
            if let Some(run) = self
                .fire_trigger_run(&trig, "webhook", idem, ctx)
                .await?
            {
                launched.push(run);
            }
        }
        Ok(launched)
    }

    async fn poll_file_watch(
        &self,
        trig: &WorkflowTriggerRecord,
        next_check_iso: &str,
    ) -> Result<bool, String> {
        let subpath = trig
            .config
            .get("root_subpath")
            .and_then(Value::as_str)
            .unwrap_or("workspace");
        let suffix = trig
            .config
            .get("glob_suffix")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim();
        let Ok(base) = resolve_confined_path(&self.project_root, Path::new(subpath)) else {
            self.persistence
                .update_trigger_fire_state(&trig.id, None, Some(next_check_iso.to_string()), None)
                .await?;
            return Ok(false);
        };

        let snapshot = scan_dir_mtimes(&base, suffix);
        let prev_map = trig
            .cursor
            .as_ref()
            .and_then(|c| c.get("files"))
            .and_then(Value::as_object)
            .cloned();

        let new_cursor = json!({ "files": snapshot });
        if let Some(prev) = prev_map {
            let mut changed_files = Vec::new();
            for (k, v) in &snapshot {
                if prev.get(k) != Some(v) {
                    changed_files.push(k.clone());
                }
            }
            if !changed_files.is_empty() {
                changed_files.sort();
                let sig = changed_files.join("|");
                let digest_key = format!("fw:{}:{}", trig.id, crate::workflows::persistence::now_iso());
                self.persistence
                    .update_trigger_fire_state(
                        &trig.id,
                        Some(now_iso()),
                        Some(next_check_iso.to_string()),
                        Some(new_cursor),
                    )
                    .await?;
                let ctx = json!({
                    "trigger": {
                        "kind": "file_watch",
                        "root_subpath": subpath,
                        "changed_files": changed_files,
                        "signature": sig,
                    }
                });
                let fired = self
                    .fire_trigger_run(&trig, "file_watch", Some(digest_key), ctx)
                    .await?
                    .is_some();
                return Ok(fired);
            }
        }

        // First scan initializes baseline cursor without false-firing on old existing files
        self.persistence
            .update_trigger_fire_state(&trig.id, None, Some(next_check_iso.to_string()), Some(new_cursor))
            .await?;
        Ok(false)
    }

    async fn poll_github_trigger(
        &self,
        trig: &WorkflowTriggerRecord,
        next_check_iso: &str,
    ) -> Result<bool, String> {
        let Some(ref workers) = self.workers else {
            self.persistence
                .update_trigger_fire_state(&trig.id, None, Some(next_check_iso.to_string()), None)
                .await?;
            return Ok(false);
        };
        let owner = trig.config.get("owner").and_then(Value::as_str).unwrap_or("").trim();
        let repo = trig.config.get("repo").and_then(Value::as_str).unwrap_or("").trim();
        let resource = trig.config.get("resource").and_then(Value::as_str).unwrap_or("pulls");
        let state = trig.config.get("state_filter").and_then(Value::as_str).unwrap_or("open");
        let is_valid_slug = |s: &str| {
            !s.is_empty()
                && s != "."
                && s != ".."
                && !s.contains("..")
                && s.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'))
        };
        if !is_valid_slug(owner) || !is_valid_slug(repo) || !matches!(state, "open" | "closed" | "all") {
            return Ok(false);
        }

        let endpoint = match resource {
            "pulls" => format!("https://api.github.com/repos/{owner}/{repo}/pulls?state={state}&per_page=10"),
            "issues" => format!("https://api.github.com/repos/{owner}/{repo}/issues?state={state}&per_page=10"),
            "commits" => format!("https://api.github.com/repos/{owner}/{repo}/commits?per_page=10"),
            _ => format!("https://api.github.com/repos/{owner}/{repo}/events?per_page=10"),
        };

        let Ok(validated) = validate_and_resolve_remote_url(&endpoint).await else {
            self.persistence
                .update_trigger_fire_state(&trig.id, None, Some(next_check_iso.to_string()), None)
                .await?;
            return Ok(false);
        };

        let mut headers = json!({
            "Accept": "application/vnd.github+json",
            "User-Agent": "JARVIS-OS-WorkflowEngine/1.0",
        });
        if let Ok(tok) = std::env::var("GITHUB_TOKEN") {
            if !tok.trim().is_empty() {
                headers["Authorization"] = json!(format!("Bearer {}", tok.trim()));
            }
        }

        let Ok(res) = workers
            .call(
                WorkerPoolRole::Ai,
                "workflow.http_request",
                json!({
                    "url": validated.normalized_url,
                    "method": "GET",
                    "headers": headers,
                    "pinned_ips": validated.resolved_addrs.iter().map(|a| a.ip().to_string()).collect::<Vec<_>>(),
                    "normalize_github": true,
                    "timeout_seconds": 15.0,
                }),
                Duration::from_secs(20),
            )
            .await
        else {
            self.persistence
                .update_trigger_fire_state(&trig.id, None, Some(next_check_iso.to_string()), None)
                .await?;
            return Ok(false);
        };

        let items = res
            .get("items")
            .or_else(|| res.get("json"))
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let current_ids: Vec<String> = items
            .iter()
            .filter_map(|it| {
                it.get("id")
                    .or_else(|| it.get("sha"))
                    .and_then(|v| if let Some(s) = v.as_str() { Some(s.to_string()) } else { Some(v.to_string()) })
            })
            .collect();

        let prev_seen: Option<HashSet<String>> = trig
            .cursor
            .as_ref()
            .and_then(|c| c.get("seen_ids"))
            .and_then(Value::as_array)
            .map(|a| a.iter().filter_map(Value::as_str).map(String::from).collect());

        let new_cursor = json!({ "seen_ids": current_ids });
        if let Some(prev) = prev_seen {
            let unseen_items: Vec<Value> = items
                .into_iter()
                .filter(|it| {
                    let k = it
                        .get("id")
                        .or_else(|| it.get("sha"))
                        .map(|v| if let Some(s) = v.as_str() { s.to_string() } else { v.to_string() })
                        .unwrap_or_default();
                    !k.is_empty() && !prev.contains(&k)
                })
                .collect();

            if !unseen_items.is_empty() {
                let first_id = unseen_items[0]
                    .get("id")
                    .or_else(|| unseen_items[0].get("sha"))
                    .map(|v| v.to_string())
                    .unwrap_or_default();
                let idem = format!("gh:{}:{}:{}", trig.id, resource, first_id);
                self.persistence
                    .update_trigger_fire_state(
                        &trig.id,
                        Some(now_iso()),
                        Some(next_check_iso.to_string()),
                        Some(new_cursor),
                    )
                    .await?;
                let ctx = json!({
                    "trigger": {
                        "kind": "github_poll",
                        "repository": format!("{owner}/{repo}"),
                        "resource": resource,
                        "items": unseen_items,
                        "new_count": current_ids.len(),
                    }
                });
                let fired = self
                    .fire_trigger_run(&trig, "github_poll", Some(idem), ctx)
                    .await?
                    .is_some();
                return Ok(fired);
            }
        }

        self.persistence
            .update_trigger_fire_state(&trig.id, None, Some(next_check_iso.to_string()), Some(new_cursor))
            .await?;
        Ok(false)
    }

    async fn fire_trigger_run(
        &self,
        trig: &WorkflowTriggerRecord,
        trigger_kind: &str,
        idempotency_key: Option<String>,
        context: Value,
    ) -> Result<Option<WorkflowRunRecord>, String> {
        let run = match self
            .persistence
            .create_run(
                &trig.workflow_id,
                &trig.version_id,
                Some(trig.id.clone()),
                trigger_kind,
                "live",
                idempotency_key,
                context,
            )
            .await
        {
            Ok(r) => r,
            Err(err)
                if err.starts_with("DUPLICATE_IDEMPOTENCY_KEY")
                    || err.starts_with("CONCURRENCY_LIMIT_REACHED") =>
            {
                return Ok(None);
            }
            Err(err) => return Err(err),
        };

        self.monitor.emit_run_update(&run);
        let dag = self.dag.clone();
        let run_id = run.id.clone();
        tokio::spawn(async move {
            let _ = dag.execute_run(&run_id, None).await;
        });
        Ok(Some(run))
    }
}

fn is_due(next_fire_at: &Option<String>, now: DateTime<Utc>) -> bool {
    let Some(raw) = next_fire_at else {
        return true;
    };
    DateTime::parse_from_rfc3339(raw)
        .map(|dt| dt.with_timezone(&Utc) <= now)
        .unwrap_or(true)
}

fn compute_next_schedule_fire(config: &Value, from: DateTime<Utc>) -> Option<String> {
    let mode = config
        .get("schedule_mode")
        .and_then(Value::as_str)
        .unwrap_or("cron");
    if mode == "cron" {
        let expr = config.get("cron_expr").and_then(Value::as_str)?;
        CronSchedule::parse(expr)
            .ok()?
            .next_after(from)
            .map(|dt| dt.to_rfc3339_opts(SecondsFormat::Millis, true))
    } else {
        let secs = config
            .get("every_seconds")
            .and_then(Value::as_i64)
            .unwrap_or(3600)
            .max(10);
        Some((from + ChronoDuration::seconds(secs)).to_rfc3339_opts(SecondsFormat::Millis, true))
    }
}

fn scan_dir_mtimes(base: &Path, suffix: &str) -> serde_json::Map<String, Value> {
    let mut out = serde_json::Map::new();
    let mut stack = vec![base.to_path_buf()];
    let mut visited = 0usize;
    while let Some(dir) = stack.pop() {
        let Ok(rd) = std::fs::read_dir(&dir) else {
            continue;
        };
        for entry in rd.flatten() {
            visited += 1;
            if visited > 500 {
                return out;
            }
            let path = entry.path();
            if path.is_dir() {
                if path
                    .file_name()
                    .and_then(|n| n.to_str())
                    .map(|s| s.starts_with('.') || s == "node_modules" || s == "target")
                    .unwrap_or(false)
                {
                    continue;
                }
                stack.push(path);
            } else if path.is_file() {
                let rel = path
                    .strip_prefix(base)
                    .unwrap_or(&path)
                    .to_string_lossy()
                    .replace('\\', "/");
                if !suffix.is_empty() && !rel.ends_with(suffix) {
                    continue;
                }
                let mtime = entry
                    .metadata()
                    .ok()
                    .and_then(|m| m.modified().ok())
                    .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                    .map(|d| d.as_secs())
                    .unwrap_or(0);
                out.insert(rel, json!(mtime));
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;
    use crate::permissions::gateway::{DEFAULT_PERMISSION_TTL, PermissionGateway};
    use crate::storage::sqlite::SqliteDatabase;
    use crate::workflows::approval_manager::WorkflowApprovalManager;
    use crate::workflows::registry::NodeRegistry;
    use crate::workflows::step_adapters::DefaultStepExecutor;
    use crate::workflows::types::{WorkflowDefinition, WorkflowEdgeDef, WorkflowNodeDef, WorkflowStatus};
    use crate::workflows::validator::validate_definition;

    async fn wait_for_runs(
        persistence: &WorkflowPersistence,
        workflow_id: &str,
        expected_len: usize,
        require_completed: bool,
    ) -> Vec<crate::workflows::types::WorkflowRunRecord> {
        let deadline = tokio::time::Instant::now() + Duration::from_secs(5);
        loop {
            let runs = persistence.list_runs(Some(workflow_id), 10).await.unwrap();
            let ready = runs.len() == expected_len
                && (!require_completed
                    || runs
                        .iter()
                        .all(|r| r.status == crate::workflows::types::RunStatus::Completed));
            if ready || tokio::time::Instant::now() >= deadline {
                return runs;
            }
            tokio::time::sleep(Duration::from_millis(25)).await;
        }
    }

    #[tokio::test]
    async fn scheduled_trigger_dedups_and_internal_event_launches_workflow() {
        let dir = tempdir().unwrap();
        let db = Arc::new(SqliteDatabase::open(dir.path().join("trig_test.db")).unwrap());
        let persistence = WorkflowPersistence::new(db.clone());
        let perm = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));
        let approvals = WorkflowApprovalManager::new(dir.path().to_path_buf(), persistence.clone(), perm);
        let bus = WorkflowEventBus::new(persistence.clone());
        let monitor = WorkflowMonitor::new(persistence.clone());
        let exec = Arc::new(DefaultStepExecutor {
            project_root: dir.path().to_path_buf(),
            persistence: persistence.clone(),
            monitor: monitor.clone(),
            workers: None,
            study_store: None,
            registry: NodeRegistry::new(),
        });
        let dag = DagExecutor::new(persistence.clone(), approvals, bus.clone(), monitor.clone(), exec);
        let tm = TriggerManager::new(dir.path().to_path_buf(), persistence.clone(), dag, bus.clone(), monitor, None);

        let def = WorkflowDefinition {
            nodes: vec![
                WorkflowNodeDef {
                    node_key: "ev".into(),
                    node_type: "trigger.internal_event".into(),
                    category: "trigger".into(),
                    label: "On Mission Done".into(),
                    description: "".into(),
                    config: json!({"event_type": "mission.completed"}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 500,
                },
                WorkflowNodeDef {
                    node_key: "out".into(),
                    node_type: "output.notify".into(),
                    category: "output".into(),
                    label: "Notify".into(),
                    description: "".into(),
                    config: json!({"title": "Mission Finished", "body_template": "Done!"}),
                    pos_x: 200.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 500,
                },
            ],
            edges: vec![WorkflowEdgeDef {
                source_node_key: "ev".into(),
                source_port: "out".into(),
                target_node_key: "out".into(),
                target_port: "in".into(),
                condition_label: None,
            }],
            variables: json!({}),
            interview_summary: None,
        };

        let rep = validate_definition(&def, &NodeRegistry::new(), &[]);
        let wf = persistence
            .create_workflow("Event WF".into(), "".into(), Some(def), Some(rep), "test".into())
            .await
            .unwrap();
        persistence
            .set_workflow_status(&wf.workflow.id, WorkflowStatus::Active, None)
            .await
            .unwrap();

        // Publish matching internal event directly through EventBus + handle
        let ev = bus
            .publish("mission.completed", "mission_worker", Some("m1-done".into()), json!({"mission_id": "m1"}))
            .await
            .unwrap()
            .unwrap();
        let ev_internal = InternalWorkflowEvent {
            id: ev.id,
            event_type: ev.event_type,
            source: ev.source,
            payload: ev.payload,
            created_at: ev.created_at,
        };
        let launched = tm.handle_internal_event(&ev_internal).await.unwrap();
        assert_eq!(launched, 1);

        // Poll cleanly until the spawned workflow run finishes persistence & notification
        let runs = wait_for_runs(&persistence, &wf.workflow.id, 1, true).await;
        assert_eq!(runs.len(), 1);
        assert_eq!(runs[0].status, crate::workflows::types::RunStatus::Completed);
        assert_eq!(persistence.list_notifications(10).await.unwrap().len(), 1);
    }

    #[tokio::test]
    async fn webhook_trigger_verifies_hmac_and_deduplicates_idempotency() {
        let dir = tempdir().unwrap();
        let db = Arc::new(SqliteDatabase::open(dir.path().join("wh_test.db")).unwrap());
        let persistence = WorkflowPersistence::new(db.clone());
        let perm = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));
        let approvals = WorkflowApprovalManager::new(dir.path().to_path_buf(), persistence.clone(), perm);
        let bus = WorkflowEventBus::new(persistence.clone());
        let monitor = WorkflowMonitor::new(persistence.clone());
        let exec = Arc::new(DefaultStepExecutor {
            project_root: dir.path().to_path_buf(),
            persistence: persistence.clone(),
            monitor: monitor.clone(),
            workers: None,
            study_store: None,
            registry: NodeRegistry::new(),
        });
        let dag = DagExecutor::new(persistence.clone(), approvals, bus.clone(), monitor.clone(), exec);
        let tm = TriggerManager::new(dir.path().to_path_buf(), persistence.clone(), dag, bus, monitor, None);

        let def = WorkflowDefinition {
            nodes: vec![
                WorkflowNodeDef {
                    node_key: "wh".into(),
                    node_type: "trigger.webhook".into(),
                    category: "trigger".into(),
                    label: "Git Hook".into(),
                    description: "".into(),
                    config: json!({"hook_name": "deploy_hook", "require_hmac": true}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 500,
                },
                WorkflowNodeDef {
                    node_key: "out".into(),
                    node_type: "output.notify".into(),
                    category: "output".into(),
                    label: "Notify".into(),
                    description: "".into(),
                    config: json!({"title": "WH", "body_template": "Hook {{trigger.hook_name}}"}),
                    pos_x: 200.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 500,
                },
            ],
            edges: vec![WorkflowEdgeDef {
                source_node_key: "wh".into(),
                source_port: "out".into(),
                target_node_key: "out".into(),
                target_port: "in".into(),
                condition_label: None,
            }],
            variables: json!({}),
            interview_summary: None,
        };

        let rep = validate_definition(&def, &NodeRegistry::new(), &[]);
        let wf = persistence
            .create_workflow("Webhook WF".into(), "".into(), Some(def), Some(rep), "test".into())
            .await
            .unwrap();
        persistence
            .set_workflow_status(&wf.workflow.id, WorkflowStatus::Active, None)
            .await
            .unwrap();

        let secret = [7u8; 32];
        let raw_body = br#"{"ref":"main"}"#;
        let body_val = serde_json::from_slice::<Value>(raw_body).unwrap();

        // Invalid signature rejected
        let bad = tm
            .dispatch_webhook("deploy_hook", &secret, Some("sha256=0000"), Some("k1"), body_val.clone(), raw_body)
            .await;
        assert!(bad.unwrap_err().starts_with("SECURITY_VIOLATION"));

        // Valid signature fires once
        let mut mac = <HmacSha256 as Mac>::new_from_slice(&secret).unwrap();
        mac.update(raw_body);
        let sig = format!("sha256={}", hex::encode(mac.finalize().into_bytes()));
        let launched1 = tm
            .dispatch_webhook("deploy_hook", &secret, Some(&sig), Some("k1"), body_val.clone(), raw_body)
            .await
            .unwrap();
        assert_eq!(launched1.len(), 1);

        // Identical idempotency key deduplicates
        let launched2 = tm
            .dispatch_webhook("deploy_hook", &secret, Some(&sig), Some("k1"), body_val, raw_body)
            .await
            .unwrap();
        assert_eq!(launched2.len(), 0);

        let runs = wait_for_runs(&persistence, &wf.workflow.id, 1, false).await;
        assert_eq!(runs.len(), 1);
    }

    #[tokio::test]
    async fn scheduled_trigger_tick_fires_when_due_and_advances_next_fire() {
        let dir = tempdir().unwrap();
        let db = Arc::new(SqliteDatabase::open(dir.path().join("sched_test.db")).unwrap());
        let persistence = WorkflowPersistence::new(db.clone());
        let perm = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));
        let approvals = WorkflowApprovalManager::new(dir.path().to_path_buf(), persistence.clone(), perm);
        let bus = WorkflowEventBus::new(persistence.clone());
        let monitor = WorkflowMonitor::new(persistence.clone());
        let exec = Arc::new(DefaultStepExecutor {
            project_root: dir.path().to_path_buf(),
            persistence: persistence.clone(),
            monitor: monitor.clone(),
            workers: None,
            study_store: None,
            registry: NodeRegistry::new(),
        });
        let dag = DagExecutor::new(persistence.clone(), approvals, bus.clone(), monitor.clone(), exec);
        let tm = TriggerManager::new(dir.path().to_path_buf(), persistence.clone(), dag, bus, monitor, None);

        let def = WorkflowDefinition {
            nodes: vec![
                WorkflowNodeDef {
                    node_key: "sched".into(),
                    node_type: "trigger.schedule".into(),
                    category: "trigger".into(),
                    label: "Every Min".into(),
                    description: "".into(),
                    config: json!({"schedule_mode": "interval", "every_seconds": 60}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 500,
                },
                WorkflowNodeDef {
                    node_key: "out".into(),
                    node_type: "output.notify".into(),
                    category: "output".into(),
                    label: "Notify".into(),
                    description: "".into(),
                    config: json!({"title": "Tick", "body_template": "Scheduled tick"}),
                    pos_x: 200.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 500,
                },
            ],
            edges: vec![WorkflowEdgeDef {
                source_node_key: "sched".into(),
                source_port: "out".into(),
                target_node_key: "out".into(),
                target_port: "in".into(),
                condition_label: None,
            }],
            variables: json!({}),
            interview_summary: None,
        };

        let rep = validate_definition(&def, &NodeRegistry::new(), &[]);
        let wf = persistence
            .create_workflow("Sched WF".into(), "".into(), Some(def), Some(rep), "test".into())
            .await
            .unwrap();
        persistence
            .set_workflow_status(&wf.workflow.id, WorkflowStatus::Active, None)
            .await
            .unwrap();

        let triggers = persistence.list_enabled_triggers().await.unwrap();
        assert_eq!(triggers.len(), 1);
        let past_due = (Utc::now() - ChronoDuration::seconds(5)).to_rfc3339_opts(SecondsFormat::Millis, true);
        persistence
            .update_trigger_fire_state(&triggers[0].id, None, Some(past_due), None)
            .await
            .unwrap();

        let fired = tm.tick_due_triggers().await.unwrap();
        assert_eq!(fired, 1);

        // Immediate second tick must not fire again because next_fire_at moved ~60s ahead
        let fired_again = tm.tick_due_triggers().await.unwrap();
        assert_eq!(fired_again, 0);

        let runs = wait_for_runs(&persistence, &wf.workflow.id, 1, true).await;
        assert_eq!(runs.len(), 1);
        assert_eq!(runs[0].status, crate::workflows::types::RunStatus::Completed);
    }
}
