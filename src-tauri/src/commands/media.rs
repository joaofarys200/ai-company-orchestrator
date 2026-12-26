use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::Arc;
use tauri::State;
use tokio::sync::Mutex;

use crate::error::AppError;
use crate::permissions::gateway::PermissionGateway;
use crate::process::preview_server::PreviewServerHandle;
use crate::protocol::loopback::{LoopbackConfig, LoopbackHandle, MediaTicketResponse};
use crate::sentinel::scheduler::SentinelScheduler;
use crate::sentinel::watchdog_store::SentinelWatchdog;
use crate::storage::sqlite::SqliteDatabase;
use crate::storage::study_store::StudyStore;
use crate::workers::supervisor::{WorkerPoolRole, WorkerSupervisor};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DispatchLifecycleState {
    Running,
    Cancelling,
    Committing,
    Completed,
}

#[derive(Debug, Clone)]
pub struct ActiveDispatch {
    pub role: Option<WorkerPoolRole>,
    pub worker_request_id: Arc<Mutex<Option<String>>>,
    pub cancel_tx: tokio::sync::watch::Sender<bool>,
    pub cancel_reason: Arc<Mutex<Option<String>>>,
    pub lifecycle: Arc<Mutex<DispatchLifecycleState>>,
}

impl ActiveDispatch {
    pub fn for_worker(
        role: WorkerPoolRole,
        worker_req_id: String,
    ) -> (Self, tokio::sync::watch::Receiver<bool>) {
        let (cancel_tx, cancel_rx) = tokio::sync::watch::channel(false);
        (
            Self {
                role: Some(role),
                worker_request_id: Arc::new(Mutex::new(Some(worker_req_id))),
                cancel_tx,
                cancel_reason: Arc::new(Mutex::new(None)),
                lifecycle: Arc::new(Mutex::new(DispatchLifecycleState::Running)),
            },
            cancel_rx,
        )
    }

    pub fn for_staged_operation(
        role: Option<WorkerPoolRole>,
    ) -> (Self, tokio::sync::watch::Receiver<bool>) {
        let (cancel_tx, cancel_rx) = tokio::sync::watch::channel(false);
        (
            Self {
                role,
                worker_request_id: Arc::new(Mutex::new(None)),
                cancel_tx,
                cancel_reason: Arc::new(Mutex::new(None)),
                lifecycle: Arc::new(Mutex::new(DispatchLifecycleState::Running)),
            },
            cancel_rx,
        )
    }

    pub async fn set_worker_request(&self, worker_req_id: Option<String>) {
        *self.worker_request_id.lock().await = worker_req_id;
    }

    pub async fn current_worker_target(&self) -> Option<(WorkerPoolRole, String)> {
        let role = self.role?;
        let req_id = self.worker_request_id.lock().await.clone()?;
        Some((role, req_id))
    }

    pub async fn cancellation_reason(&self) -> Option<String> {
        self.cancel_reason.lock().await.clone()
    }
}

/// Managed runtime services started during Tauri shell setup.
pub struct RuntimeServices {
    pub project_root: PathBuf,
    pub resource_root: PathBuf,
    pub db: Arc<SqliteDatabase>,
    pub study_store: Arc<StudyStore>,
    pub loopback: LoopbackHandle,
    pub preview: PreviewServerHandle,
    pub workers: Arc<WorkerSupervisor>,
    pub permissions: Arc<PermissionGateway>,
    pub sentinel: Arc<SentinelScheduler>,
    pub sentinel_watchdog: Arc<SentinelWatchdog>,
    pub workflows: Arc<crate::workflows::WorkflowEngine>,
    pub action_bus: Arc<crate::workers::action_bus::ActionBus>,
    pub study_imports: Arc<crate::commands::study_import::StudyImportRegistry>,
    pub ollama: Arc<crate::process::ollama_manager::OllamaManager>,
    pub proactive: Arc<crate::commands::proactive::ProactiveRuntimeState>,
    pub mcp: Arc<crate::mcp::registry::McpHubState>,
    pub mcp_oauth: Arc<crate::mcp::oauth::McpOAuthState>,
    pub active_dispatches: Arc<Mutex<HashMap<String, ActiveDispatch>>>,
}

#[tauri::command]
pub fn get_loopback_config(services: State<'_, RuntimeServices>) -> LoopbackConfig {
    services
        .loopback
        .config(Some(services.preview.base_url().to_string()))
}

#[tauri::command]
pub fn get_media_ticket(
    services: State<'_, RuntimeServices>,
    doc_id: String,
) -> Result<MediaTicketResponse, AppError> {
    services.loopback.issue_media_ticket(&doc_id, None)
}
