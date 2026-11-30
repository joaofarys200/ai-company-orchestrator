//! Crash recovery & restart reconciliation for interrupted Workflow runs and approvals.

use crate::workflows::approval_manager::WorkflowApprovalManager;
use crate::workflows::monitor::WorkflowMonitor;
use crate::workflows::persistence::WorkflowPersistence;
use crate::workflows::types::{RunStatus, StepStatus};

#[derive(Debug, Clone, Default)]
pub struct RecoveryReport {
    pub expired_approvals: usize,
    pub active_approvals_rehydrated: usize,
    pub interrupted_runs_paused: usize,
}

#[derive(Clone)]
pub struct WorkflowRecoveryManager {
    persistence: WorkflowPersistence,
    approvals: WorkflowApprovalManager,
    monitor: WorkflowMonitor,
}

impl WorkflowRecoveryManager {
    pub fn new(
        persistence: WorkflowPersistence,
        approvals: WorkflowApprovalManager,
        monitor: WorkflowMonitor,
    ) -> Self {
        Self {
            persistence,
            approvals,
            monitor,
        }
    }

    /// Scans incomplete runs and pending approvals after application startup.
    ///
    /// - Expired approvals fail their blocked step & run deterministically (fail-closed).
    /// - Valid pending approvals remain `waiting_approval` and stay ready to resume upon decision.
    /// - Runs left in `running`/`pending` from an unexpected crash transition cleanly to `paused`
    ///   with their latest SQLite checkpoint intact so operators can resume cleanly without data loss.
    pub async fn recover_on_startup(&self) -> Result<RecoveryReport, String> {
        let mut report = RecoveryReport::default();

        let expired = self.approvals.expire_stale().await?;
        report.expired_approvals = expired.len();

        for app in expired {
            let _ = self
                .persistence
                .upsert_step_run(
                    &app.run_id,
                    &app.node_key,
                    "approval.gate",
                    StepStatus::Failed,
                    1,
                    None,
                    None,
                    Some("Tempo limite da aprovação humana expirado após reinício"),
                    &["Aprovação expirada antes de retomada.".to_string()],
                    None,
                    Some(&crate::workflows::persistence::now_iso()),
                    None,
                )
                .await;
            let _ = self
                .persistence
                .update_run_status(
                    &app.run_id,
                    RunStatus::Failed,
                    Some("Aprovação expirada durante indisponibilidade da aplicação".into()),
                    None,
                )
                .await;
            if let Some(run) = self.persistence.get_run(&app.run_id).await? {
                self.monitor.emit_run_update(&run);
            }
        }

        let still_pending = self.approvals.rehydrate_on_startup().await?;
        report.active_approvals_rehydrated = still_pending.len();

        let incomplete = self.persistence.list_non_terminal_runs().await?;
        for run in incomplete {
            match run.status {
                RunStatus::Running | RunStatus::Pending => {
                    if let Some(detail) = self.persistence.get_run_detail(&run.id).await? {
                        for step in detail.steps {
                            if step.status == StepStatus::Running {
                                let _ = self
                                    .persistence
                                    .upsert_step_run(
                                        &run.id,
                                        &step.node_key,
                                        &step.node_type,
                                        StepStatus::Paused,
                                        step.attempt,
                                        step.input.as_ref(),
                                        step.output.as_ref(),
                                        Some("Interrompido pelo encerramento da aplicação; pronto a retomar do último checkpoint."),
                                        &step.logs,
                                        step.started_at.as_deref(),
                                        None,
                                        step.duration_ms,
                                    )
                                    .await;
                            }
                        }
                    }

                    self.persistence
                        .update_run_status(
                            &run.id,
                            RunStatus::Paused,
                            Some("Execução interrompida por encerramento; retomável a partir do checkpoint.".into()),
                            None,
                        )
                        .await?;
                    report.interrupted_runs_paused += 1;
                    if let Some(updated) = self.persistence.get_run(&run.id).await? {
                        self.monitor.emit_run_update(&updated);
                    }
                }
                RunStatus::WaitingApproval | RunStatus::Paused => {}
                _ => {}
            }
        }

        Ok(report)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;
    use chrono::{Duration as ChronoDuration, SecondsFormat, Utc};
    use serde_json::json;
    use tempfile::tempdir;
    use crate::permissions::gateway::{DEFAULT_PERMISSION_TTL, PermissionGateway};
    use crate::storage::sqlite::SqliteDatabase;
    use crate::workflows::dag_executor::DagExecutor;
    use crate::workflows::event_bus::WorkflowEventBus;
    use crate::workflows::registry::NodeRegistry;
    use crate::workflows::step_adapters::{ApprovalDecisionInfo, DefaultStepExecutor};
    use crate::workflows::types::{WorkflowDefinition, WorkflowEdgeDef, WorkflowNodeDef};
    use crate::workflows::validator::validate_definition;

    #[tokio::test]
    async fn recovers_crashed_run_and_survives_restart_with_pending_approval() {
        let dir = tempdir().unwrap();
        let db_path = dir.path().join("recovery.db");

        let wf_id: String;
        let waiting_run_id: String;
        let crashed_run_id: String;
        let expired_run_id: String;

        // 1st lifecycle: simulate interrupted running job + durable approval + expired approval
        {
            let db = Arc::new(SqliteDatabase::open(&db_path).unwrap());
            let persistence = WorkflowPersistence::new(db);
            let perm = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));
            let approvals = WorkflowApprovalManager::new(dir.path().to_path_buf(), persistence.clone(), perm);
            let monitor = WorkflowMonitor::new(persistence.clone());

            let def = WorkflowDefinition {
                nodes: vec![
                    WorkflowNodeDef {
                        node_key: "t".into(),
                        node_type: "trigger.manual".into(),
                        category: "trigger".into(),
                        label: "Start".into(),
                        description: "".into(),
                        config: json!({}),
                        pos_x: 0.0,
                        pos_y: 0.0,
                        timeout_secs: None,
                        retry_max: 0,
                        retry_backoff_ms: 1000,
                    },
                    WorkflowNodeDef {
                        node_key: "gate".into(),
                        node_type: "approval.gate".into(),
                        category: "approval".into(),
                        label: "Gate".into(),
                        description: "".into(),
                        config: json!({"title": "Confirm", "reason": "Manual gate"}),
                        pos_x: 200.0,
                        pos_y: 0.0,
                        timeout_secs: None,
                        retry_max: 0,
                        retry_backoff_ms: 1000,
                    },
                    WorkflowNodeDef {
                        node_key: "done".into(),
                        node_type: "output.notify".into(),
                        category: "output".into(),
                        label: "Done".into(),
                        description: "".into(),
                        config: json!({"title": "OK", "body_template": "Completed after restart"}),
                        pos_x: 400.0,
                        pos_y: 0.0,
                        timeout_secs: None,
                        retry_max: 0,
                        retry_backoff_ms: 1000,
                    },
                ],
                edges: vec![
                    WorkflowEdgeDef {
                        source_node_key: "t".into(),
                        source_port: "out".into(),
                        target_node_key: "gate".into(),
                        target_port: "in".into(),
                        condition_label: None,
                    },
                    WorkflowEdgeDef {
                        source_node_key: "gate".into(),
                        source_port: "approved".into(),
                        target_node_key: "done".into(),
                        target_port: "in".into(),
                        condition_label: None,
                    },
                ],
                variables: json!({}),
                interview_summary: None,
            };
            let rep = validate_definition(&def, &NodeRegistry::new(), &[]);
            let wf = persistence
                .create_workflow("Recovery WF".into(), "".into(), Some(def), Some(rep), "test".into())
                .await
                .unwrap();
            persistence.update_workflow_metadata(&wf.workflow.id, None, None, Some(5)).await.unwrap();
            wf_id = wf.workflow.id.clone();
            let ver_id = wf.current_version.unwrap().id;

            // Crashed run left in running
            let r_crash = persistence
                .create_run(&wf_id, &ver_id, None, "manual", "live", None, json!({}))
                .await
                .unwrap();
            crashed_run_id = r_crash.id.clone();
            persistence
                .upsert_step_run(&crashed_run_id, "t", "trigger.manual", StepStatus::Running, 1, None, None, None, &[], None, None, None)
                .await
                .unwrap();

            // Waiting-approval run with durable (no-expiry) approval
            let r_wait = persistence
                .create_run(&wf_id, &ver_id, None, "manual", "live", None, json!({}))
                .await
                .unwrap();
            waiting_run_id = r_wait.id.clone();
            let step_id = persistence
                .upsert_step_run(&waiting_run_id, "gate", "approval.gate", StepStatus::WaitingApproval, 1, None, None, None, &[], None, None, None)
                .await
                .unwrap();
            persistence
                .upsert_step_run(&waiting_run_id, "t", "trigger.manual", StepStatus::Completed, 1, None, Some(&json!({"ok": true})), None, &[], None, None, None)
                .await
                .unwrap();
            persistence
                .save_checkpoint(&waiting_run_id, json!({"step_outputs": {"t": {"ok": true}}}))
                .await
                .unwrap();
            persistence
                .update_run_status(&waiting_run_id, RunStatus::WaitingApproval, None, None)
                .await
                .unwrap();
            approvals
                .request_approval(
                    &waiting_run_id,
                    &step_id,
                    crate::workflows::approval_manager::PendingApprovalSpec {
                        tool_name: "approval.gate".into(),
                        operation: "Deploy".into(),
                        reason: "Check".into(),
                        risk_level: "HIGH_RISK_MUTATION".into(),
                        affected_resources: vec![],
                        ttl_seconds: None,
                        scoped_caller_role: None,
                        scoped_bound_action: None,
                        scoped_action_params: None,
                    },
                )
                .await
                .unwrap();

            // Expired run with past expiry
            let r_exp = persistence
                .create_run(&wf_id, &ver_id, None, "manual", "live", None, json!({}))
                .await
                .unwrap();
            expired_run_id = r_exp.id.clone();
            let exp_step = persistence
                .upsert_step_run(&expired_run_id, "gate", "approval.gate", StepStatus::WaitingApproval, 1, None, None, None, &[], None, None, None)
                .await
                .unwrap();
            persistence
                .update_run_status(&expired_run_id, RunStatus::WaitingApproval, None, None)
                .await
                .unwrap();
            let past = (Utc::now() - ChronoDuration::seconds(60)).to_rfc3339_opts(SecondsFormat::Millis, true);
            persistence
                .create_approval(&expired_run_id, &exp_step, "perm-expired-test", "approval.gate", "Old", "HIGH_RISK_MUTATION", "Expired", Some(past))
                .await
                .unwrap();
            let _ = monitor;
        }

        // 2nd lifecycle: fresh restart on same database.db
        let db2 = Arc::new(SqliteDatabase::open(&db_path).unwrap());
        let pers2 = WorkflowPersistence::new(db2);
        let perm2 = Arc::new(PermissionGateway::new(DEFAULT_PERMISSION_TTL));
        let app2 = WorkflowApprovalManager::new(dir.path().to_path_buf(), pers2.clone(), perm2);
        let mon2 = WorkflowMonitor::new(pers2.clone());
        let rec = WorkflowRecoveryManager::new(pers2.clone(), app2.clone(), mon2.clone());

        let rep = rec.recover_on_startup().await.unwrap();
        assert_eq!(rep.expired_approvals, 1);
        assert_eq!(rep.active_approvals_rehydrated, 1);
        assert_eq!(rep.interrupted_runs_paused, 1);

        assert_eq!(pers2.get_run(&expired_run_id).await.unwrap().unwrap().status, RunStatus::Failed);
        assert_eq!(pers2.get_run(&crashed_run_id).await.unwrap().unwrap().status, RunStatus::Paused);
        assert_eq!(pers2.get_run(&waiting_run_id).await.unwrap().unwrap().status, RunStatus::WaitingApproval);

        // Approve the surviving post-restart approval and resume DAG to completion!
        let pending = pers2.list_pending_approvals().await.unwrap();
        assert_eq!(pending.len(), 1);
        app2.resolve(&pending[0].permission_request_id, true, "operator", None).await.unwrap();

        let exec_adapter = Arc::new(DefaultStepExecutor {
            project_root: dir.path().to_path_buf(),
            persistence: pers2.clone(),
            monitor: mon2.clone(),
            workers: None,
            study_store: None,
            registry: NodeRegistry::new(),
        });
        let dag = DagExecutor::new(pers2.clone(), app2, WorkflowEventBus::new(pers2.clone()), mon2, exec_adapter);
        let final_st = dag
            .execute_run(
                &waiting_run_id,
                Some((
                    "gate".into(),
                    ApprovalDecisionInfo {
                        approved: true,
                        decided_by: "operator".into(),
                        note: None,
                        permission_request_id: None,
                    },
                )),
            )
            .await
            .unwrap();
        assert_eq!(final_st, RunStatus::Completed);
        assert_eq!(pers2.list_notifications(10).await.unwrap().len(), 1);
    }
}
