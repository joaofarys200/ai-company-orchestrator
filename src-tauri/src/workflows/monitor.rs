//! Real-time Execution Monitor & Tauri event emitter for Workflow Studio.

use std::sync::Arc;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::workflows::persistence::WorkflowPersistence;
use crate::workflows::types::{RunStatus, WorkflowNotificationRecord, WorkflowRunRecord};

pub type UiEventEmitter = Arc<dyn Fn(Value) + Send + Sync>;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorkflowMetricsSnapshot {
    pub total_workflows: usize,
    pub active_workflows: usize,
    pub running_runs: usize,
    pub waiting_approval_runs: usize,
    pub completed_runs_recent: usize,
    pub failed_runs_recent: usize,
    pub unread_notifications: usize,
}

#[derive(Clone)]
pub struct WorkflowMonitor {
    persistence: WorkflowPersistence,
    ui_emitter: Arc<std::sync::RwLock<Option<UiEventEmitter>>>,
}

impl WorkflowMonitor {
    pub fn new(persistence: WorkflowPersistence) -> Self {
        Self {
            persistence,
            ui_emitter: Arc::new(std::sync::RwLock::new(None)),
        }
    }

    pub fn set_ui_emitter(&self, emitter: UiEventEmitter) {
        if let Ok(mut guard) = self.ui_emitter.write() {
            *guard = Some(emitter);
        }
    }

    pub fn emit_ui_event(&self, payload: Value) {
        if let Ok(guard) = self.ui_emitter.read() {
            if let Some(ref emit) = *guard {
                emit(payload);
            }
        }
    }

    pub fn emit_run_update(&self, run: &WorkflowRunRecord) {
        self.emit_ui_event(json!({
            "type": "workflow_run_updated",
            "run": run,
        }));
    }

    pub fn emit_step_update(&self, run_id: &str, node_key: &str, status: &str, detail: Value) {
        self.emit_ui_event(json!({
            "type": "workflow_step_updated",
            "run_id": run_id,
            "node_key": node_key,
            "status": status,
            "detail": detail,
        }));
    }

    pub fn emit_notification(&self, note: &WorkflowNotificationRecord) {
        self.emit_ui_event(json!({
            "type": "workflow_notification",
            "notification": note,
        }));
    }

    pub async fn metrics_snapshot(&self) -> Result<WorkflowMetricsSnapshot, String> {
        let workflows = self.persistence.list_workflows().await?;
        let runs = self.persistence.list_runs(None, 100).await?;
        let notifications = self.persistence.list_notifications(100).await?;

        Ok(WorkflowMetricsSnapshot {
            total_workflows: workflows.len(),
            active_workflows: workflows
                .iter()
                .filter(|w| matches!(w.status, crate::workflows::types::WorkflowStatus::Active))
                .count(),
            running_runs: runs
                .iter()
                .filter(|r| matches!(r.status, RunStatus::Running | RunStatus::Pending))
                .count(),
            waiting_approval_runs: runs
                .iter()
                .filter(|r| r.status == RunStatus::WaitingApproval)
                .count(),
            completed_runs_recent: runs
                .iter()
                .filter(|r| r.status == RunStatus::Completed)
                .count(),
            failed_runs_recent: runs
                .iter()
                .filter(|r| r.status == RunStatus::Failed)
                .count(),
            unread_notifications: notifications.iter().filter(|n| !n.read).count(),
        })
    }
}
