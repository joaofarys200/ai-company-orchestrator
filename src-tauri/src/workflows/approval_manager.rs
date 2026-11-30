//! Durable Human Approval Manager bridging SQLite `workflow_approvals`,
//! `PermissionGateway`, and `.jarvis/permissions/requests/*.json`.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use chrono::{Duration as ChronoDuration, SecondsFormat, Utc};
use serde_json::{json, Value};

use crate::permissions::gateway::PermissionGateway;
use crate::permissions::path_jail::resolve_confined_path;
use crate::storage::atomic_fs::atomic_write_string;
use crate::workflows::persistence::WorkflowPersistence;
use crate::workflows::types::WorkflowApprovalRecord;

#[derive(Debug, Clone)]
pub struct PendingApprovalSpec {
    pub tool_name: String,
    pub operation: String,
    pub reason: String,
    pub risk_level: String,
    pub affected_resources: Vec<String>,
    pub ttl_seconds: Option<u64>,
    pub scoped_caller_role: Option<String>,
    pub scoped_bound_action: Option<String>,
    pub scoped_action_params: Option<Value>,
}

#[derive(Clone)]
pub struct WorkflowApprovalManager {
    project_root: PathBuf,
    persistence: WorkflowPersistence,
    permissions: Arc<PermissionGateway>,
}

impl WorkflowApprovalManager {
    pub fn new(
        project_root: PathBuf,
        persistence: WorkflowPersistence,
        permissions: Arc<PermissionGateway>,
    ) -> Self {
        Self {
            project_root,
            persistence,
            permissions,
        }
    }

    pub async fn request_approval(
        &self,
        run_id: &str,
        step_run_id: &str,
        spec: PendingApprovalSpec,
    ) -> Result<WorkflowApprovalRecord, String> {
        let ttl_override = spec.ttl_seconds.map(Duration::from_secs);
        let agent_tag = format!("workflow_run:{run_id}");
        let (perm_record, _rx) = if let Some(bound_act) = spec.scoped_bound_action.clone() {
            self.permissions
                .create_scoped_request(
                    spec.tool_name.clone(),
                    spec.operation.clone(),
                    spec.reason.clone(),
                    spec.risk_level.clone(),
                    spec.affected_resources.clone(),
                    None,
                    None,
                    Some(agent_tag),
                    spec.scoped_caller_role.clone(),
                    Some(bound_act),
                    None,
                    None,
                    spec.scoped_action_params.as_ref(),
                    ttl_override,
                )
                .await?
        } else {
            self.permissions
                .create_request(
                    spec.tool_name.clone(),
                    spec.operation.clone(),
                    spec.reason.clone(),
                    spec.risk_level.clone(),
                    spec.affected_resources.clone(),
                    None,
                    None,
                    Some(agent_tag),
                    ttl_override,
                )
                .await?
        };

        let expires_at = spec.ttl_seconds.map(|secs| {
            (Utc::now() + ChronoDuration::seconds(secs as i64))
                .to_rfc3339_opts(SecondsFormat::Millis, true)
        });

        let approval = self
            .persistence
            .create_approval(
                run_id,
                step_run_id,
                &perm_record.request_id,
                &spec.tool_name,
                &spec.operation,
                &spec.risk_level,
                &spec.reason,
                expires_at.clone(),
            )
            .await?;

        // Mirror durable request file in `.jarvis/permissions/requests/` so approvals
        // remain visible and resolvable via `PermissionApprovalModal` even after restarts.
        self.write_disk_request_mirror(
            &perm_record.request_id,
            &spec,
            run_id,
            expires_at.as_deref(),
            spec.ttl_seconds,
        )?;

        Ok(approval)
    }

    /// Marks any expired approvals on disk + SQLite and returns them so callers can fail blocked runs.
    pub async fn expire_stale(&self) -> Result<Vec<WorkflowApprovalRecord>, String> {
        let now = Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true);
        self.persistence.expire_stale_approvals(&now).await
    }

    /// Re-registers pending approvals on startup after a restart so `PermissionApprovalModal` shows them.
    pub async fn rehydrate_on_startup(&self) -> Result<Vec<WorkflowApprovalRecord>, String> {
        let _ = self.expire_stale().await?;
        self.persistence.list_pending_approvals().await
    }

    pub async fn resolve(
        &self,
        request_or_approval_id: &str,
        approved: bool,
        decided_by: &str,
        decision_note: Option<String>,
    ) -> Result<Option<WorkflowApprovalRecord>, String> {
        let rec_opt = self
            .persistence
            .resolve_approval(request_or_approval_id, approved, decided_by, decision_note.clone())
            .await?;

        if let Some(ref rec) = rec_opt {
            // Also resolve in-memory PermissionGateway if present (best effort).
            if approved {
                let _ = self
                    .permissions
                    .approve_request(&rec.permission_request_id, decided_by, "allow_once", None, None)
                    .await;
            } else {
                let _ = self
                    .permissions
                    .deny_request(
                        &rec.permission_request_id,
                        decided_by,
                        decision_note.as_deref().unwrap_or("Rejeitado pelo utilizador"),
                        None,
                        None,
                    )
                    .await;
            }
            let _ = self.update_disk_request_status(
                &rec.permission_request_id,
                if approved { "APPROVED" } else { "DENIED" },
                decided_by,
            );
        }

        Ok(rec_opt)
    }

    fn requests_dir(&self) -> PathBuf {
        self.project_root
            .join(".jarvis")
            .join("permissions")
            .join("requests")
    }

    fn write_disk_request_mirror(
        &self,
        request_id: &str,
        spec: &PendingApprovalSpec,
        run_id: &str,
        _expires_iso: Option<&str>,
        ttl_seconds: Option<u64>,
    ) -> Result<(), String> {
        let dir = self.requests_dir();
        fs::create_dir_all(&dir).map_err(|e| format!("Failed creating requests dir: {e}"))?;
        let now_secs = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0);
        // When `ttl_seconds` is omitted for a persistent workflow gate, set far-future expiry (30d)
        // on the mirror JSON so `permission_dispatch` does not prematurely expire multi-hour gates.
        let eff_ttl = ttl_seconds.unwrap_or(30 * 24 * 3600) as f64;
        let payload = json!({
            "request_id": request_id,
            "tool_name": spec.tool_name,
            "requested_operation": spec.operation,
            "reason": spec.reason,
            "risk_level": spec.risk_level,
            "required_privileges": "standard",
            "affected_resources": spec.affected_resources,
            "agent_id": format!("workflow_run:{run_id}"),
            "workflow_run_id": run_id,
            "created_at": now_secs,
            "expires_at": now_secs + eff_ttl,
            "status": "WAITING_FOR_USER",
            "policy_reason": "Aprovação humana solicitada pelo Workflow Engine",
        });
        let text = serde_json::to_string_pretty(&payload).map_err(|e| e.to_string())?;
        atomic_write_string(&dir, Path::new(&format!("{request_id}.json")), &text)
            .map_err(|e| e.to_string())?;
        Ok(())
    }

    fn update_disk_request_status(
        &self,
        request_id: &str,
        new_status: &str,
        decided_by: &str,
    ) -> Result<(), String> {
        let dir = self.requests_dir();
        if !dir.exists() {
            return Ok(());
        }
        let rel = format!("{request_id}.json");
        let path = resolve_confined_path(&dir, Path::new(&rel)).map_err(|e| e.to_string())?;
        if !path.exists() {
            return Ok(());
        }
        let raw = fs::read_to_string(&path).map_err(|e| e.to_string())?;
        let mut parsed: Value = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
        if let Some(obj) = parsed.as_object_mut() {
            obj.insert("status".to_string(), json!(new_status));
            obj.insert("decided_by".to_string(), json!(decided_by));
        }
        let updated = serde_json::to_string_pretty(&parsed).map_err(|e| e.to_string())?;
        atomic_write_string(&dir, Path::new(&rel), &updated).map_err(|e| e.to_string())?;
        Ok(())
    }
}
