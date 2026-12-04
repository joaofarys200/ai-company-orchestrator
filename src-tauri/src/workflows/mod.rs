//! JARVIS OS Rust-Owned Workflow Engine.
//!
//! Coordinates SQLite persistence, Node Registry, DAG validation, safe Condition Engine,
//! bounded parallel DAG Execution, Trigger scheduling, Event Bus, Human Approvals,
//! Startup Recovery, Live Execution Monitoring, and Tauri IPC / AI Worker bridges.

pub mod approval_manager;
pub mod clarification;
pub mod condition_engine;
pub mod cron;
pub mod dag_executor;
pub mod dispatch;
pub mod event_bus;
pub mod monitor;
pub mod persistence;
pub mod recovery;
pub mod registry;
pub mod step_adapters;
pub mod trigger_manager;
pub mod types;
pub mod validator;

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::Arc;

use tokio::sync::Mutex;

use serde_json::{json, Value};

use crate::logging::{resolve_logs_dir, RotatingFileLogger};
use crate::permissions::gateway::PermissionGateway;
use crate::storage::sqlite::SqliteDatabase;
use crate::storage::study_store::StudyStore;
use crate::workers::supervisor::WorkerSupervisor;

use approval_manager::WorkflowApprovalManager;
use dag_executor::DagExecutor;
use event_bus::WorkflowEventBus;
use monitor::WorkflowMonitor;
use persistence::WorkflowPersistence;
use recovery::WorkflowRecoveryManager;
use registry::NodeRegistry;
use step_adapters::{ApprovalDecisionInfo, DefaultStepExecutor};
use trigger_manager::TriggerManager;
use types::WorkflowRunRecord;

/// Canonical runtime service owning all Workflow Engine components.
pub struct WorkflowEngine {
    pub persistence: WorkflowPersistence,
    pub registry: NodeRegistry,
    pub approvals: WorkflowApprovalManager,
    pub event_bus: WorkflowEventBus,
    pub monitor: WorkflowMonitor,
    pub dag: DagExecutor,
    pub triggers: TriggerManager,
    pub recovery: WorkflowRecoveryManager,
    pub workers: Option<Arc<WorkerSupervisor>>,
    pub project_root: PathBuf,
    pub log: RotatingFileLogger,
    interview_locks: Arc<Mutex<HashMap<String, Arc<Mutex<()>>>>>,
    bg_enrich_requests: Arc<Mutex<HashMap<String, String>>>,
}

impl WorkflowEngine {
    pub fn open(
        project_root: PathBuf,
        db: Arc<SqliteDatabase>,
        permissions: Arc<PermissionGateway>,
        workers: Option<Arc<WorkerSupervisor>>,
        study_store: Option<Arc<StudyStore>>,
    ) -> Arc<Self> {
        let log = RotatingFileLogger::for_stream(&resolve_logs_dir(&project_root), "runtime.log");
        let persistence = WorkflowPersistence::new(db);
        let registry = NodeRegistry::new();
        let approvals = WorkflowApprovalManager::new(
            project_root.clone(),
            persistence.clone(),
            Arc::clone(&permissions),
        );
        let event_bus = WorkflowEventBus::new(persistence.clone());
        let monitor = WorkflowMonitor::new(persistence.clone());
        let step_exec = Arc::new(DefaultStepExecutor {
            project_root: project_root.clone(),
            persistence: persistence.clone(),
            monitor: monitor.clone(),
            workers: workers.clone(),
            study_store,
            registry: registry.clone(),
        });
        let dag = DagExecutor::new(
            persistence.clone(),
            approvals.clone(),
            event_bus.clone(),
            monitor.clone(),
            step_exec,
        );
        let triggers = TriggerManager::new(
            project_root.clone(),
            persistence.clone(),
            dag.clone(),
            event_bus.clone(),
            monitor.clone(),
            workers.clone(),
        );
        let recovery = WorkflowRecoveryManager::new(
            persistence.clone(),
            approvals.clone(),
            monitor.clone(),
        );

        Arc::new(Self {
            persistence,
            registry,
            approvals,
            event_bus,
            monitor,
            dag,
            triggers,
            recovery,
            workers,
            project_root,
            log,
            interview_locks: Arc::new(Mutex::new(HashMap::new())),
            bg_enrich_requests: Arc::new(Mutex::new(HashMap::new())),
        })
    }

    pub fn interview_locks_handle(&self) -> Arc<Mutex<HashMap<String, Arc<Mutex<()>>>>> {
        Arc::clone(&self.interview_locks)
    }

    pub fn set_action_bus(&self, bus: &Arc<crate::workers::action_bus::ActionBus>) {
        self.dag.set_action_bus(bus);
    }

    pub fn bg_enrich_requests_handle(&self) -> Arc<Mutex<HashMap<String, String>>> {
        Arc::clone(&self.bg_enrich_requests)
    }

    /// Cooperatively cancels any in-flight `background_enrich` RPC task for `interview_id`
    /// so Ollama GPU / AI worker bandwidth is freed immediately for urgent user steps.
    pub async fn cancel_background_enrichment(&self, interview_id: &str, reason: &str) {
        let req_opt = {
            let mut map = self.bg_enrich_requests.lock().await;
            map.remove(interview_id)
        };
        if let (Some(req_id), Some(ref workers)) = (req_opt, &self.workers) {
            let _ = workers
                .cancel_task(
                    crate::workers::supervisor::WorkerPoolRole::Ai,
                    &req_id,
                    reason,
                )
                .await;
        }
    }

    pub async fn acquire_interview_lock_from(
        locks: &Arc<Mutex<HashMap<String, Arc<Mutex<()>>>>>,
        interview_id: &str,
    ) -> Arc<Mutex<()>> {
        let mut map = locks.lock().await;
        if map.len() > 256 {
            map.retain(|_, v| Arc::strong_count(v) > 1);
        }
        Arc::clone(
            map.entry(interview_id.to_string())
                .or_insert_with(|| Arc::new(Mutex::new(()))),
        )
    }

    /// Acquires a per-interview lock so concurrent answer submissions serialize cleanly.
    pub async fn interview_lock(&self, interview_id: &str) -> Arc<Mutex<()>> {
        Self::acquire_interview_lock_from(&self.interview_locks, interview_id).await
    }

    pub async fn start_background(&self) {
        let _ = self.recovery.recover_on_startup().await;
        let _ = self.triggers.spawn_background();
        if let Some(ref workers) = self.workers {
            let skip_warmup = std::env::var("JARVIS_DISABLE_AI_WARMUP")
                .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes"))
                .unwrap_or(false);
            if !skip_warmup {
                let w = Arc::clone(workers);
                let log = self.log.clone();
                tokio::spawn(async move {
                    let res = w
                        .call(
                            crate::workers::supervisor::WorkerPoolRole::Ai,
                            "workflow.warmup",
                            json!({}),
                            std::time::Duration::from_secs(30),
                        )
                        .await;
                    match res {
                        Ok(v) => log.log_event("workflow.ai_warmup", v),
                        Err(e) => log.log_event(
                            "workflow.ai_warmup_error",
                            json!({ "error": e.to_string() }),
                        ),
                    }
                });
            }
        }
    }

    pub fn shutdown(&self) {
        self.triggers.signal_shutdown();
    }

    /// Triggers a manual (`live`) or `test` execution against the latest valid or draft version.
    pub async fn start_manual_or_test_run(
        &self,
        workflow_id: &str,
        mode: &str,
        payload: Value,
    ) -> Result<WorkflowRunRecord, String> {
        let detail = self
            .persistence
            .get_workflow_detail(workflow_id)
            .await?
            .ok_or_else(|| format!("Workflow `{workflow_id}` não encontrado."))?;

        let target_ver = if mode == "live" {
            let v_id = detail
                .workflow
                .active_version_id
                .or(detail.workflow.current_draft_version_id)
                .ok_or_else(|| "Workflow sem versão gravada.".to_string())?;
            self.persistence
                .get_version(&v_id)
                .await?
                .ok_or_else(|| "Versão não encontrada".to_string())?
        } else {
            detail
                .current_version
                .ok_or_else(|| "Workflow sem versão de rascunho para testar.".to_string())?
        };

        let custom = self.persistence.list_custom_node_types().await?;
        let val_rep = validator::validate_definition(&target_ver.definition, &self.registry, &custom);
        if !val_rep.valid {
            return Err(format!(
                "Workflow inválido ({} erro(s)): {}",
                val_rep.errors.len(),
                val_rep
                    .errors
                    .iter()
                    .map(|e| e.message.as_str())
                    .collect::<Vec<_>>()
                    .join("; ")
            ));
        }

        let initial_ctx = json!({
            "trigger": {
                "kind": "manual",
                "mode": mode,
                "payload": payload,
            }
        });
        let run = self
            .persistence
            .create_run(
                workflow_id,
                &target_ver.id,
                None,
                "manual",
                mode,
                None,
                initial_ctx,
            )
            .await?;

        self.monitor.emit_run_update(&run);
        let dag = self.dag.clone();
        let run_id = run.id.clone();
        tokio::spawn(async move {
            let _ = dag.execute_run(&run_id, None).await;
        });

        Ok(run)
    }

    /// Resumes a `paused` run from its last checkpoint.
    pub async fn resume_run(&self, run_id: &str) -> Result<WorkflowRunRecord, String> {
        let run = self
            .persistence
            .get_run(run_id)
            .await?
            .ok_or_else(|| format!("Execução `{run_id}` não encontrada."))?;
        if run.status != types::RunStatus::Paused {
            return Err(format!(
                "Apenas execuções em pausa podem ser retomadas (estado atual: {}).",
                run.status.as_str()
            ));
        }
        let dag = self.dag.clone();
        let rid = run_id.to_string();
        tokio::spawn(async move {
            let _ = dag.execute_run(&rid, None).await;
        });
        Ok(run)
    }

    /// Resolves a durable workflow approval (from `PermissionApprovalModal` or Workflow Studio)
    /// and asynchronously wakes the waiting DAG execution cleanly.
    pub async fn resolve_approval_and_resume(
        &self,
        request_or_approval_id: &str,
        approved: bool,
        decided_by: &str,
        note: Option<String>,
    ) -> Result<Option<types::WorkflowApprovalRecord>, String> {
        let rec_opt = self
            .approvals
            .resolve(request_or_approval_id, approved, decided_by, note.clone())
            .await?;
        if let Some(ref rec) = rec_opt {
            self.monitor.emit_ui_event(json!({
                "type": "workflow_approval_resolved",
                "approval": rec,
            }));
            let dag = self.dag.clone();
            let run_id = rec.run_id.clone();
            let node_key = rec.node_key.clone();
            let dec = ApprovalDecisionInfo {
                approved,
                decided_by: decided_by.to_string(),
                note,
                permission_request_id: Some(rec.permission_request_id.clone()),
            };
            tokio::spawn(async move {
                let _ = dag.execute_run(&run_id, Some((node_key, dec))).await;
            });
        }
        Ok(rec_opt)
    }
}
