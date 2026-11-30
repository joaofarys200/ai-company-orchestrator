//! Canonical SQLite persistence layer for JARVIS OS Workflows.
//!
//! All mutations serialize cleanly through `SqliteDatabase::write_with` (single-writer actor),
//! maintaining transactional integrity across definitions, immutable versions, triggers,
//! runs, steps, checkpoints, approvals, events, notifications, artifacts, and custom nodes.

use chrono::{Duration as ChronoDuration, SecondsFormat, Utc};
use rusqlite::{params, OptionalExtension};
use serde_json::{json, Value};
use uuid::Uuid;

use crate::storage::sqlite::SqliteDatabase;
use crate::workflows::cron::CronSchedule;
use crate::workflows::types::{
    InterviewSessionRecord, NodeTypeContract, RunStatus, StepStatus, TriggerKind,
    ValidationReport, WorkflowApprovalRecord, WorkflowArtifactRecord, WorkflowCheckpointRecord,
    WorkflowDefinition, WorkflowDetail, WorkflowEventRecord, WorkflowNotificationRecord,
    WorkflowRunDetail, WorkflowRunRecord, WorkflowStatus, WorkflowStepRunRecord, WorkflowSummary,
    WorkflowTriggerRecord, WorkflowVersionRecord,
};

pub fn now_iso() -> String {
    Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true)
}

#[derive(Clone)]
pub struct WorkflowPersistence {
    db: std::sync::Arc<SqliteDatabase>,
}

impl WorkflowPersistence {
    pub fn new(db: std::sync::Arc<SqliteDatabase>) -> Self {
        Self { db }
    }

    pub fn db(&self) -> &std::sync::Arc<SqliteDatabase> {
        &self.db
    }

    pub async fn create_workflow(
        &self,
        name: String,
        description: String,
        initial_def: Option<WorkflowDefinition>,
        validation: Option<ValidationReport>,
        created_by: String,
    ) -> Result<WorkflowDetail, String> {
        let trimmed_name = name.trim().to_string();
        if trimmed_name.is_empty() {
            return Err("O nome do workflow é obrigatório.".to_string());
        }
        let desc = description.trim().to_string();
        let def = initial_def.unwrap_or_default();
        let def_json = serde_json::to_string(&def).map_err(|e| e.to_string())?;
        let val_status = validation
            .as_ref()
            .map(|v| if v.valid { "valid" } else { "invalid" })
            .unwrap_or("invalid")
            .to_string();
        let val_json = validation
            .as_ref()
            .map(serde_json::to_string)
            .transpose()
            .map_err(|e| e.to_string())?;

        let wf_id = format!("wf_{}", Uuid::new_v4().simple());
        let ver_id = format!("wfv_{}", Uuid::new_v4().simple());
        let now = now_iso();

        let wf_id_clone = wf_id.clone();
        self.db
            .write_with(move |conn| {
                let tx = conn.transaction().map_err(|e| e.to_string())?;
                tx.execute(
                    "INSERT INTO workflows (id, name, description, status, active_version_id, current_draft_version_id, concurrency_limit, created_at, updated_at)
                     VALUES (?1, ?2, ?3, 'draft', NULL, ?4, 1, ?5, ?5)",
                    params![wf_id_clone, trimmed_name, desc, ver_id, now],
                )
                .map_err(|e| e.to_string())?;

                tx.execute(
                    "INSERT INTO workflow_versions (id, workflow_id, version_number, definition_json, validation_status, validation_report_json, change_summary, created_by, created_at)
                     VALUES (?1, ?2, 1, ?3, ?4, ?5, 'Versão inicial', ?6, ?7)",
                    params![ver_id, wf_id_clone, def_json, val_status, val_json, created_by, now],
                )
                .map_err(|e| e.to_string())?;

                sync_version_graph_tx(&tx, &wf_id_clone, &ver_id, &def, false, &now)?;
                tx.commit().map_err(|e| e.to_string())?;
                Ok(())
            })
            .await?;

        self.get_workflow_detail(&wf_id)
            .await?
            .ok_or_else(|| "Workflow criado mas não encontrado".to_string())
    }

    pub async fn save_new_version(
        &self,
        workflow_id: &str,
        def: WorkflowDefinition,
        validation: ValidationReport,
        change_summary: String,
        created_by: String,
        activate_immediately: bool,
    ) -> Result<WorkflowVersionRecord, String> {
        let wf_id = workflow_id.to_string();
        let def_json = serde_json::to_string(&def).map_err(|e| e.to_string())?;
        let val_status = if validation.valid { "valid" } else { "invalid" }.to_string();
        let val_json = Some(serde_json::to_string(&validation).map_err(|e| e.to_string())?);
        let ver_id = format!("wfv_{}", Uuid::new_v4().simple());
        let now = now_iso();

        let ver_id_ret = ver_id.clone();
        self.db
            .write_with(move |conn| {
                let tx = conn.transaction().map_err(|e| e.to_string())?;
                let row: Option<(String, Option<String>)> = tx
                    .query_row(
                        "SELECT status, active_version_id FROM workflows WHERE id = ?1 AND archived_at IS NULL",
                        params![wf_id],
                        |r| Ok((r.get(0)?, r.get(1)?)),
                    )
                    .optional()
                    .map_err(|e| e.to_string())?;

                let Some((cur_status, _)) = row else {
                    return Err(format!("Workflow não encontrado: `{wf_id}`."));
                };

                if activate_immediately && !validation.can_activate {
                    return Err("Não é possível ativar um workflow com erros de validação.".to_string());
                }

                let max_ver: i64 = tx
                    .query_row(
                        "SELECT COALESCE(MAX(version_number), 0) FROM workflow_versions WHERE workflow_id = ?1",
                        params![wf_id],
                        |r| r.get(0),
                    )
                    .map_err(|e| e.to_string())?;
                let next_ver = max_ver + 1;

                tx.execute(
                    "INSERT INTO workflow_versions (id, workflow_id, version_number, definition_json, validation_status, validation_report_json, change_summary, created_by, created_at)
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)",
                    params![ver_id, wf_id, next_ver, def_json, val_status, val_json, change_summary, created_by, now],
                )
                .map_err(|e| e.to_string())?;

                let triggers_enabled = if activate_immediately {
                    true
                } else {
                    cur_status == "active"
                };

                if activate_immediately || cur_status == "active" {
                    // Disable previous triggers before activating new version snapshot
                    tx.execute(
                        "UPDATE workflow_triggers SET enabled = 0, updated_at = ?2 WHERE workflow_id = ?1",
                        params![wf_id, now],
                    )
                    .map_err(|e| e.to_string())?;

                    let new_status = if activate_immediately { "active" } else { cur_status.as_str() };
                    let set_active = if activate_immediately || cur_status == "active" {
                        Some(ver_id.as_str())
                    } else {
                        None
                    };
                    tx.execute(
                        "UPDATE workflows SET status = ?2, active_version_id = COALESCE(?3, active_version_id), current_draft_version_id = ?4, updated_at = ?5 WHERE id = ?1",
                        params![wf_id, new_status, set_active, ver_id, now],
                    )
                    .map_err(|e| e.to_string())?;
                } else {
                    tx.execute(
                        "UPDATE workflows SET current_draft_version_id = ?2, updated_at = ?3 WHERE id = ?1",
                        params![wf_id, ver_id, now],
                    )
                    .map_err(|e| e.to_string())?;
                }

                sync_version_graph_tx(&tx, &wf_id, &ver_id, &def, triggers_enabled, &now)?;
                tx.commit().map_err(|e| e.to_string())?;
                Ok(())
            })
            .await?;

        self.get_version(&ver_id_ret)
            .await?
            .ok_or_else(|| "Versão guardada mas não encontrada".to_string())
    }

    pub async fn update_workflow_metadata(
        &self,
        workflow_id: &str,
        name: Option<String>,
        description: Option<String>,
        concurrency_limit: Option<i64>,
    ) -> Result<(), String> {
        let wf_id = workflow_id.to_string();
        let now = now_iso();
        self.db
            .write_with(move |conn| {
                if let Some(n) = name {
                    let trimmed = n.trim();
                    if trimmed.is_empty() {
                        return Err("Nome não pode ser vazio".to_string());
                    }
                    conn.execute(
                        "UPDATE workflows SET name = ?2, updated_at = ?3 WHERE id = ?1",
                        params![wf_id, trimmed, now],
                    )
                    .map_err(|e| e.to_string())?;
                }
                if let Some(d) = description {
                    conn.execute(
                        "UPDATE workflows SET description = ?2, updated_at = ?3 WHERE id = ?1",
                        params![wf_id, d.trim(), now],
                    )
                    .map_err(|e| e.to_string())?;
                }
                if let Some(limit) = concurrency_limit {
                    let clamped = limit.clamp(1, 16);
                    conn.execute(
                        "UPDATE workflows SET concurrency_limit = ?2, updated_at = ?3 WHERE id = ?1",
                        params![wf_id, clamped, now],
                    )
                    .map_err(|e| e.to_string())?;
                }
                Ok(())
            })
            .await
    }

    pub async fn set_workflow_status(
        &self,
        workflow_id: &str,
        target_status: WorkflowStatus,
        version_id_override: Option<String>,
    ) -> Result<WorkflowSummary, String> {
        let wf_id = workflow_id.to_string();
        let now = now_iso();
        self.db
            .write_with(move |conn| {
                let tx = conn.transaction().map_err(|e| e.to_string())?;
                let row: Option<(Option<String>, Option<String>)> = tx
                    .query_row(
                        "SELECT active_version_id, current_draft_version_id FROM workflows WHERE id = ?1 AND archived_at IS NULL",
                        params![wf_id],
                        |r| Ok((r.get(0)?, r.get(1)?)),
                    )
                    .optional()
                    .map_err(|e| e.to_string())?;
                let Some((active_v, draft_v)) = row else {
                    return Err(format!("Workflow `{wf_id}` não encontrado."));
                };

                let chosen_ver = version_id_override.or(draft_v).or(active_v);
                if target_status == WorkflowStatus::Active {
                    let Some(ref v_id) = chosen_ver else {
                        return Err("Workflow sem versão gravada para ativação.".to_string());
                    };
                    let val_status: String = tx
                        .query_row(
                            "SELECT validation_status FROM workflow_versions WHERE id = ?1",
                            params![v_id],
                            |r| r.get(0),
                        )
                        .map_err(|e| e.to_string())?;
                    if val_status != "valid" {
                        return Err("Não é possível ativar workflow inválido. Corrige os erros primeiro.".to_string());
                    }

                    tx.execute(
                        "UPDATE workflows SET status = 'active', active_version_id = ?2, updated_at = ?3 WHERE id = ?1",
                        params![wf_id, v_id, now],
                    )
                    .map_err(|e| e.to_string())?;

                    tx.execute(
                        "UPDATE workflow_triggers SET enabled = CASE WHEN version_id = ?2 THEN 1 ELSE 0 END, updated_at = ?3 WHERE workflow_id = ?1",
                        params![wf_id, v_id, now],
                    )
                    .map_err(|e| e.to_string())?;
                } else {
                    tx.execute(
                        "UPDATE workflows SET status = ?2, updated_at = ?3 WHERE id = ?1",
                        params![wf_id, target_status.as_str(), now],
                    )
                    .map_err(|e| e.to_string())?;

                    tx.execute(
                        "UPDATE workflow_triggers SET enabled = 0, updated_at = ?2 WHERE workflow_id = ?1",
                        params![wf_id, now],
                    )
                    .map_err(|e| e.to_string())?;
                }

                tx.commit().map_err(|e| e.to_string())?;
                Ok(())
            })
            .await?;

        self.get_workflow_summary(workflow_id)
            .await?
            .ok_or_else(|| "Workflow não encontrado após atualização de estado".to_string())
    }

    pub async fn duplicate_workflow(&self, workflow_id: &str, new_name: Option<String>) -> Result<WorkflowDetail, String> {
        let detail = self
            .get_workflow_detail(workflow_id)
            .await?
            .ok_or_else(|| format!("Workflow `{workflow_id}` não encontrado"))?;
        let name = new_name
            .filter(|n| !n.trim().is_empty())
            .unwrap_or_else(|| format!("{} (Cópia)", detail.workflow.name));
        let ver = detail.current_version;
        let def = ver.as_ref().map(|v| v.definition.clone());
        let val = ver.and_then(|v| v.validation_report);
        self.create_workflow(name, detail.workflow.description, def, val, "duplicate".into())
            .await
    }

    pub async fn delete_workflow(&self, workflow_id: &str) -> Result<(), String> {
        let wf_id = workflow_id.to_string();
        self.db
            .write_with(move |conn| {
                let tx = conn.transaction().map_err(|e| e.to_string())?;
                let active_runs: i64 = tx
                    .query_row(
                        "SELECT COUNT(*) FROM workflow_runs WHERE workflow_id = ?1 AND status IN ('pending', 'running', 'waiting_approval', 'paused')",
                        params![wf_id],
                        |r| r.get(0),
                    )
                    .map_err(|e| e.to_string())?;
                if active_runs > 0 {
                    return Err(format!(
                        "Não é possível eliminar o workflow enquanto existem {active_runs} execuções ativas ou à espera de aprovação."
                    ));
                }
                let pending_approvals: i64 = tx
                    .query_row(
                        "SELECT COUNT(*) FROM workflow_approvals a JOIN workflow_runs r ON r.id = a.run_id WHERE r.workflow_id = ?1 AND a.status = 'pending'",
                        params![wf_id],
                        |r| r.get(0),
                    )
                    .map_err(|e| e.to_string())?;
                if pending_approvals > 0 {
                    return Err("Existem aprovações pendentes associadas a este workflow.".to_string());
                }

                tx.execute("DELETE FROM workflow_triggers WHERE workflow_id = ?1", params![wf_id])
                    .map_err(|e| e.to_string())?;
                let deleted = tx
                    .execute("DELETE FROM workflows WHERE id = ?1", params![wf_id])
                    .map_err(|e| e.to_string())?;
                if deleted == 0 {
                    return Err(format!("Workflow `{wf_id}` não encontrado."));
                }
                tx.commit().map_err(|e| e.to_string())?;
                Ok(())
            })
            .await
    }

    pub async fn list_workflows(&self) -> Result<Vec<WorkflowSummary>, String> {
        self.db
            .read_with(|conn| {
                let mut stmt = conn
                    .prepare(
                        "SELECT
                            w.id, w.name, w.description, w.status, w.active_version_id, w.current_draft_version_id,
                            w.concurrency_limit, w.created_at, w.updated_at,
                            COALESCE((SELECT MAX(version_number) FROM workflow_versions v WHERE v.workflow_id = w.id), 1) AS latest_ver,
                            (SELECT definition_json FROM workflow_versions v WHERE v.id = COALESCE(w.current_draft_version_id, w.active_version_id)) AS def_json,
                            (SELECT r.status FROM workflow_runs r WHERE r.workflow_id = w.id ORDER BY r.created_at DESC LIMIT 1) AS last_run_status,
                            (SELECT r.created_at FROM workflow_runs r WHERE r.workflow_id = w.id ORDER BY r.created_at DESC LIMIT 1) AS last_run_at
                         FROM workflows w
                         WHERE w.archived_at IS NULL
                         ORDER BY w.updated_at DESC",
                    )
                    .map_err(|e| e.to_string())?;

                let rows = stmt
                    .query_map([], |row| {
                        let def_json: Option<String> = row.get(10)?;
                        let (node_count, trigger_kinds) = extract_summary_stats(def_json.as_deref());
                        let last_status_raw: Option<String> = row.get(11)?;
                        Ok(WorkflowSummary {
                            id: row.get(0)?,
                            name: row.get(1)?,
                            description: row.get(2)?,
                            status: WorkflowStatus::parse(&row.get::<_, String>(3)?).unwrap_or(WorkflowStatus::Draft),
                            active_version_id: row.get(4)?,
                            current_draft_version_id: row.get(5)?,
                            concurrency_limit: row.get(6)?,
                            created_at: row.get(7)?,
                            updated_at: row.get(8)?,
                            latest_version_number: row.get(9)?,
                            node_count,
                            trigger_kinds,
                            last_run_status: last_status_raw.as_deref().and_then(RunStatus::parse),
                            last_run_at: row.get(12)?,
                        })
                    })
                    .map_err(|e| e.to_string())?;

                rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
            })
            .await
    }

    pub async fn get_workflow_summary(&self, workflow_id: &str) -> Result<Option<WorkflowSummary>, String> {
        let all = self.list_workflows().await?;
        Ok(all.into_iter().find(|w| w.id == workflow_id))
    }

    pub async fn get_version(&self, version_id: &str) -> Result<Option<WorkflowVersionRecord>, String> {
        let v_id = version_id.to_string();
        self.db
            .read_with(move |conn| {
                conn.query_row(
                    "SELECT id, workflow_id, version_number, definition_json, validation_status, validation_report_json, change_summary, created_by, created_at
                     FROM workflow_versions WHERE id = ?1",
                    params![v_id],
                    row_to_version,
                )
                .optional()
                .map_err(|e| e.to_string())
            })
            .await
    }

    pub async fn get_workflow_detail(&self, workflow_id: &str) -> Result<Option<WorkflowDetail>, String> {
        let Some(workflow) = self.get_workflow_summary(workflow_id).await? else {
            return Ok(None);
        };
        let wf_id = workflow_id.to_string();
        let cur_ver_id = workflow
            .current_draft_version_id
            .clone()
            .or_else(|| workflow.active_version_id.clone());

        let (versions, recent_runs) = self
            .db
            .read_with(move |conn| {
                let mut v_stmt = conn
                    .prepare(
                        "SELECT id, workflow_id, version_number, definition_json, validation_status, validation_report_json, change_summary, created_by, created_at
                         FROM workflow_versions WHERE workflow_id = ?1 ORDER BY version_number DESC LIMIT 25",
                    )
                    .map_err(|e| e.to_string())?;
                let versions = v_stmt
                    .query_map(params![wf_id], row_to_version)
                    .map_err(|e| e.to_string())?
                    .collect::<Result<Vec<_>, _>>()
                    .map_err(|e| e.to_string())?;

                let runs = query_runs_inner(conn, Some(&wf_id), 25)?;
                Ok((versions, runs))
            })
            .await?;

        let current_version = cur_ver_id
            .and_then(|cid| versions.iter().find(|v| v.id == cid).cloned())
            .or_else(|| versions.first().cloned());

        Ok(Some(WorkflowDetail {
            workflow,
            current_version,
            versions,
            recent_runs,
        }))
    }

    pub async fn create_run(
        &self,
        workflow_id: &str,
        version_id: &str,
        trigger_id: Option<String>,
        trigger_kind: &str,
        mode: &str,
        idempotency_key: Option<String>,
        initial_context: Value,
    ) -> Result<WorkflowRunRecord, String> {
        let wf_id = workflow_id.to_string();
        let ver_id = version_id.to_string();
        let trig_kind = trigger_kind.to_string();
        let run_mode = mode.to_string();
        let ctx_json = serde_json::to_string(&initial_context).map_err(|e| e.to_string())?;
        let run_id = format!("wfr_{}", Uuid::new_v4().simple());
        let now = now_iso();

        let run_id_ret = run_id.clone();
        self.db
            .write_with(move |conn| {
                let tx = conn.transaction().map_err(|e| e.to_string())?;

                if let Some(ref idem) = idempotency_key {
                    let existing: Option<String> = tx
                        .query_row(
                            "SELECT id FROM workflow_runs WHERE idempotency_key = ?1",
                            params![idem],
                            |r| r.get(0),
                        )
                        .optional()
                        .map_err(|e| e.to_string())?;
                    if let Some(ex_id) = existing {
                        return Err(format!("DUPLICATE_IDEMPOTENCY_KEY:{ex_id}"));
                    }
                }

                let conc_limit: i64 = tx
                    .query_row(
                        "SELECT concurrency_limit FROM workflows WHERE id = ?1",
                        params![wf_id],
                        |r| r.get(0),
                    )
                    .map_err(|e| e.to_string())?;

                let active_count: i64 = tx
                    .query_row(
                        "SELECT COUNT(*) FROM workflow_runs WHERE workflow_id = ?1 AND status IN ('pending', 'running', 'waiting_approval')",
                        params![wf_id],
                        |r| r.get(0),
                    )
                    .map_err(|e| e.to_string())?;

                if active_count >= conc_limit && run_mode != "test" {
                    return Err(format!(
                        "CONCURRENCY_LIMIT_REACHED: Workflow já tem {active_count}/{conc_limit} execuções ativas."
                    ));
                }

                tx.execute(
                    "INSERT INTO workflow_runs (id, workflow_id, version_id, trigger_id, trigger_kind, mode, idempotency_key, status, context_json, started_at, created_at, updated_at)
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, 'running', ?8, ?9, ?9, ?9)",
                    params![run_id, wf_id, ver_id, trigger_id, trig_kind, run_mode, idempotency_key, ctx_json, now],
                )
                .map_err(|e| e.to_string())?;

                tx.commit().map_err(|e| e.to_string())?;
                Ok(())
            })
            .await?;

        self.get_run(&run_id_ret)
            .await?
            .ok_or_else(|| "Run criada mas não encontrada".to_string())
    }

    pub async fn update_run_status(
        &self,
        run_id: &str,
        status: RunStatus,
        error_summary: Option<String>,
        context_update: Option<Value>,
    ) -> Result<(), String> {
        let r_id = run_id.to_string();
        let now = now_iso();
        let finished = if status.is_terminal() { Some(now.clone()) } else { None };
        let ctx_str = context_update
            .map(|v| serde_json::to_string(&v))
            .transpose()
            .map_err(|e| e.to_string())?;

        self.db
            .write_with(move |conn| {
                conn.execute(
                    "UPDATE workflow_runs
                     SET status = ?2,
                         error_summary = COALESCE(?3, error_summary),
                         finished_at = COALESCE(?4, finished_at),
                         context_json = COALESCE(?5, context_json),
                         updated_at = ?6
                     WHERE id = ?1",
                    params![r_id, status.as_str(), error_summary, finished, ctx_str, now],
                )
                .map_err(|e| e.to_string())?;
                Ok(())
            })
            .await
    }

    pub async fn upsert_step_run(
        &self,
        run_id: &str,
        node_key: &str,
        node_type: &str,
        status: StepStatus,
        attempt: u32,
        input: Option<&Value>,
        output: Option<&Value>,
        error_message: Option<&str>,
        logs: &[String],
        started_at: Option<&str>,
        finished_at: Option<&str>,
        duration_ms: Option<i64>,
    ) -> Result<String, String> {
        let r_id = run_id.to_string();
        let n_key = node_key.to_string();
        let n_type = node_type.to_string();
        let st_str = status.as_str().to_string();
        let in_json = input.map(serde_json::to_string).transpose().map_err(|e| e.to_string())?;
        let out_json = output.map(serde_json::to_string).transpose().map_err(|e| e.to_string())?;
        let err_str = error_message.map(|s| s.to_string());
        let logs_json = serde_json::to_string(logs).map_err(|e| e.to_string())?;
        let started = started_at.map(|s| s.to_string());
        let finished = finished_at.map(|s| s.to_string());

        self.db
            .write_with(move |conn| {
                let existing_id: Option<String> = conn
                    .query_row(
                        "SELECT id FROM workflow_step_runs WHERE run_id = ?1 AND node_key = ?2",
                        params![r_id, n_key],
                        |r| r.get(0),
                    )
                    .optional()
                    .map_err(|e| e.to_string())?;

                let step_id = existing_id.unwrap_or_else(|| format!("wfs_{}", Uuid::new_v4().simple()));
                conn.execute(
                    "INSERT INTO workflow_step_runs (id, run_id, node_key, node_type, status, attempt, input_json, output_json, error_message, logs_json, started_at, finished_at, duration_ms)
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13)
                     ON CONFLICT(run_id, node_key) DO UPDATE SET
                        status = excluded.status,
                        attempt = excluded.attempt,
                        input_json = COALESCE(excluded.input_json, workflow_step_runs.input_json),
                        output_json = COALESCE(excluded.output_json, workflow_step_runs.output_json),
                        error_message = excluded.error_message,
                        logs_json = excluded.logs_json,
                        started_at = COALESCE(excluded.started_at, workflow_step_runs.started_at),
                        finished_at = excluded.finished_at,
                        duration_ms = excluded.duration_ms",
                    params![
                        step_id, r_id, n_key, n_type, st_str, attempt as i64, in_json, out_json,
                        err_str, logs_json, started, finished, duration_ms
                    ],
                )
                .map_err(|e| e.to_string())?;
                Ok(step_id)
            })
            .await
    }

    pub async fn save_checkpoint(&self, run_id: &str, state: Value) -> Result<i64, String> {
        let r_id = run_id.to_string();
        let st_json = serde_json::to_string(&state).map_err(|e| e.to_string())?;
        let now = now_iso();
        self.db
            .write_with(move |conn| {
                let next_seq: i64 = conn
                    .query_row(
                        "SELECT COALESCE(MAX(seq), 0) + 1 FROM workflow_checkpoints WHERE run_id = ?1",
                        params![r_id],
                        |r| r.get(0),
                    )
                    .map_err(|e| e.to_string())?;
                conn.execute(
                    "INSERT INTO workflow_checkpoints (run_id, seq, state_json, created_at) VALUES (?1, ?2, ?3, ?4)",
                    params![r_id, next_seq, st_json, now],
                )
                .map_err(|e| e.to_string())?;
                Ok(next_seq)
            })
            .await
    }

    pub async fn load_latest_checkpoint(&self, run_id: &str) -> Result<Option<WorkflowCheckpointRecord>, String> {
        let r_id = run_id.to_string();
        self.db
            .read_with(move |conn| {
                conn.query_row(
                    "SELECT run_id, seq, state_json, created_at
                     FROM workflow_checkpoints WHERE run_id = ?1 ORDER BY seq DESC LIMIT 1",
                    params![r_id],
                    |r| {
                        let raw: String = r.get(2)?;
                        let state: Value = serde_json::from_str(&raw).unwrap_or(json!({}));
                        Ok(WorkflowCheckpointRecord {
                            run_id: r.get(0)?,
                            seq: r.get(1)?,
                            state,
                            created_at: r.get(3)?,
                        })
                    },
                )
                .optional()
                .map_err(|e| e.to_string())
            })
            .await
    }

    pub async fn get_run(&self, run_id: &str) -> Result<Option<WorkflowRunRecord>, String> {
        let r_id = run_id.to_string();
        self.db
            .read_with(move |conn| {
                conn.query_row(
                    "SELECT r.id, r.workflow_id, w.name, r.version_id, v.version_number, r.trigger_id, r.trigger_kind, r.mode, r.idempotency_key, r.status, r.context_json, r.started_at, r.finished_at, r.error_summary, r.created_at, r.updated_at
                     FROM workflow_runs r
                     JOIN workflows w ON w.id = r.workflow_id
                     JOIN workflow_versions v ON v.id = r.version_id
                     WHERE r.id = ?1",
                    params![r_id],
                    row_to_run,
                )
                .optional()
                .map_err(|e| e.to_string())
            })
            .await
    }

    pub async fn list_runs(&self, workflow_id: Option<&str>, limit: usize) -> Result<Vec<WorkflowRunRecord>, String> {
        let wf = workflow_id.map(|s| s.to_string());
        self.db
            .read_with(move |conn| query_runs_inner(conn, wf.as_deref(), limit))
            .await
    }

    pub async fn list_active_runs_for_workflow(&self, workflow_id: &str) -> Result<Vec<WorkflowRunRecord>, String> {
        let wf = workflow_id.to_string();
        self.db
            .read_with(move |conn| {
                let mut stmt = conn
                    .prepare(
                        "SELECT r.id, r.workflow_id, w.name, r.version_id, v.version_number, r.trigger_id, r.trigger_kind, r.mode, r.idempotency_key, r.status, r.context_json, r.started_at, r.finished_at, r.error_summary, r.created_at, r.updated_at
                         FROM workflow_runs r
                         JOIN workflows w ON w.id = r.workflow_id
                         JOIN workflow_versions v ON v.id = r.version_id
                         WHERE r.workflow_id = ?1
                           AND r.status IN ('pending', 'running', 'waiting_approval', 'paused')
                         ORDER BY r.created_at DESC",
                    )
                    .map_err(|e| e.to_string())?;
                let rows = stmt
                    .query_map(params![wf], row_to_run)
                    .map_err(|e| e.to_string())?
                    .collect::<Result<Vec<_>, _>>()
                    .map_err(|e| e.to_string());
                rows
            })
            .await
    }

    pub async fn find_run_by_idempotency_key(&self, idempotency_key: &str) -> Result<Option<WorkflowRunRecord>, String> {
        let idem = idempotency_key.to_string();
        self.db
            .read_with(move |conn| {
                conn.query_row(
                    "SELECT r.id, r.workflow_id, w.name, r.version_id, v.version_number, r.trigger_id, r.trigger_kind, r.mode, r.idempotency_key, r.status, r.context_json, r.started_at, r.finished_at, r.error_summary, r.created_at, r.updated_at
                     FROM workflow_runs r
                     JOIN workflows w ON w.id = r.workflow_id
                     JOIN workflow_versions v ON v.id = r.version_id
                     WHERE r.idempotency_key = ?1",
                    params![idem],
                    row_to_run,
                )
                .optional()
                .map_err(|e| e.to_string())
            })
            .await
    }

    pub async fn list_non_terminal_runs(&self) -> Result<Vec<WorkflowRunRecord>, String> {
        self.db
            .read_with(|conn| {
                let mut stmt = conn
                    .prepare(
                        "SELECT r.id, r.workflow_id, w.name, r.version_id, v.version_number, r.trigger_id, r.trigger_kind, r.mode, r.idempotency_key, r.status, r.context_json, r.started_at, r.finished_at, r.error_summary, r.created_at, r.updated_at
                         FROM workflow_runs r
                         JOIN workflows w ON w.id = r.workflow_id
                         JOIN workflow_versions v ON v.id = r.version_id
                         WHERE r.status IN ('pending', 'running', 'waiting_approval', 'paused')
                         ORDER BY r.created_at ASC",
                    )
                    .map_err(|e| e.to_string())?;
                let rows = stmt
                    .query_map([], row_to_run)
                    .map_err(|e| e.to_string())?
                    .collect::<Result<Vec<_>, _>>()
                    .map_err(|e| e.to_string());
                rows
            })
            .await
    }

    pub async fn get_run_detail(&self, run_id: &str) -> Result<Option<WorkflowRunDetail>, String> {
        let Some(run) = self.get_run(run_id).await? else {
            return Ok(None);
        };
        let Some(ver) = self.get_version(&run.version_id).await? else {
            return Err(format!("Versão `{}` não encontrada para run `{run_id}`", run.version_id));
        };
        let r_id = run_id.to_string();
        let (steps, approvals, artifacts) = self
            .db
            .read_with(move |conn| {
                let mut st = conn
                    .prepare(
                        "SELECT id, run_id, node_key, node_type, status, attempt, input_json, output_json, error_message, logs_json, started_at, finished_at, duration_ms
                         FROM workflow_step_runs WHERE run_id = ?1 ORDER BY started_at ASC, id ASC",
                    )
                    .map_err(|e| e.to_string())?;
                let steps = st
                    .query_map(params![r_id], row_to_step)
                    .map_err(|e| e.to_string())?
                    .collect::<Result<Vec<_>, _>>()
                    .map_err(|e| e.to_string())?;

                let mut ap = conn
                    .prepare(
                        "SELECT a.id, a.run_id, a.step_run_id, s.node_key, a.permission_request_id, a.tool_name, a.operation, a.risk_level, a.reason, a.status, a.decided_by, a.decision_note, a.expires_at, a.created_at, a.decided_at
                         FROM workflow_approvals a
                         JOIN workflow_step_runs s ON s.id = a.step_run_id
                         WHERE a.run_id = ?1 ORDER BY a.created_at DESC",
                    )
                    .map_err(|e| e.to_string())?;
                let approvals = ap
                    .query_map(params![r_id], row_to_approval)
                    .map_err(|e| e.to_string())?
                    .collect::<Result<Vec<_>, _>>()
                    .map_err(|e| e.to_string())?;

                let mut ar = conn
                    .prepare(
                        "SELECT id, run_id, node_key, artifact_kind, title, content, file_path, created_at
                         FROM workflow_artifacts WHERE run_id = ?1 ORDER BY created_at DESC",
                    )
                    .map_err(|e| e.to_string())?;
                let artifacts = ar
                    .query_map(params![r_id], |r| {
                        Ok(WorkflowArtifactRecord {
                            id: r.get(0)?,
                            run_id: r.get(1)?,
                            node_key: r.get(2)?,
                            artifact_kind: r.get(3)?,
                            title: r.get(4)?,
                            content: r.get(5)?,
                            file_path: r.get(6)?,
                            created_at: r.get(7)?,
                        })
                    })
                    .map_err(|e| e.to_string())?
                    .collect::<Result<Vec<_>, _>>()
                    .map_err(|e| e.to_string())?;

                Ok((steps, approvals, artifacts))
            })
            .await?;

        Ok(Some(WorkflowRunDetail {
            run,
            version_definition: ver.definition,
            steps,
            approvals,
            artifacts,
        }))
    }

    pub async fn create_approval(
        &self,
        run_id: &str,
        step_run_id: &str,
        permission_request_id: &str,
        tool_name: &str,
        operation: &str,
        risk_level: &str,
        reason: &str,
        expires_at: Option<String>,
    ) -> Result<WorkflowApprovalRecord, String> {
        let id = format!("wfa_{}", Uuid::new_v4().simple());
        let id_c = id.clone();
        let r_id = run_id.to_string();
        let s_id = step_run_id.to_string();
        let p_id = permission_request_id.to_string();
        let t_name = tool_name.to_string();
        let op = operation.to_string();
        let risk = risk_level.to_string();
        let rsn = reason.to_string();
        let now = now_iso();

        self.db
            .write_with(move |conn| {
                conn.execute(
                    "INSERT INTO workflow_approvals (id, run_id, step_run_id, permission_request_id, tool_name, operation, risk_level, reason, status, expires_at, created_at)
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, 'pending', ?9, ?10)",
                    params![id_c, r_id, s_id, p_id, t_name, op, risk, rsn, expires_at, now],
                )
                .map_err(|e| e.to_string())?;
                Ok(())
            })
            .await?;

        self.get_approval_by_id(&id)
            .await?
            .ok_or_else(|| "Approval criado mas não encontrado".to_string())
    }

    pub async fn resolve_approval(
        &self,
        permission_request_id: &str,
        approved: bool,
        decided_by: &str,
        decision_note: Option<String>,
    ) -> Result<Option<WorkflowApprovalRecord>, String> {
        let perm_id = permission_request_id.to_string();
        let status_str = if approved { "approved" } else { "denied" }.to_string();
        let decider = decided_by.to_string();
        let now = now_iso();

        let approval_id = self
            .db
            .write_with(move |conn| {
                let row: Option<(String, String)> = conn
                    .query_row(
                        "SELECT id, status FROM workflow_approvals WHERE permission_request_id = ?1 OR id = ?1",
                        params![perm_id],
                        |r| Ok((r.get(0)?, r.get(1)?)),
                    )
                    .optional()
                    .map_err(|e| e.to_string())?;
                let Some((app_id, cur_status)) = row else {
                    return Ok(None);
                };
                if cur_status != "pending" {
                    return Ok(Some(app_id));
                }
                conn.execute(
                    "UPDATE workflow_approvals SET status = ?2, decided_by = ?3, decision_note = ?4, decided_at = ?5 WHERE id = ?1",
                    params![app_id, status_str, decider, decision_note, now],
                )
                .map_err(|e| e.to_string())?;
                Ok(Some(app_id))
            })
            .await?;

        match approval_id {
            Some(id) => self.get_approval_by_id(&id).await,
            None => Ok(None),
        }
    }

    pub async fn get_approval_by_id(&self, id: &str) -> Result<Option<WorkflowApprovalRecord>, String> {
        let id_c = id.to_string();
        self.db
            .read_with(move |conn| {
                conn.query_row(
                    "SELECT a.id, a.run_id, a.step_run_id, s.node_key, a.permission_request_id, a.tool_name, a.operation, a.risk_level, a.reason, a.status, a.decided_by, a.decision_note, a.expires_at, a.created_at, a.decided_at
                     FROM workflow_approvals a
                     JOIN workflow_step_runs s ON s.id = a.step_run_id
                     WHERE a.id = ?1 OR a.permission_request_id = ?1",
                    params![id_c],
                    row_to_approval,
                )
                .optional()
                .map_err(|e| e.to_string())
            })
            .await
    }

    pub async fn list_pending_approvals(&self) -> Result<Vec<WorkflowApprovalRecord>, String> {
        self.db
            .read_with(|conn| {
                let mut stmt = conn
                    .prepare(
                        "SELECT a.id, a.run_id, a.step_run_id, s.node_key, a.permission_request_id, a.tool_name, a.operation, a.risk_level, a.reason, a.status, a.decided_by, a.decision_note, a.expires_at, a.created_at, a.decided_at
                         FROM workflow_approvals a
                         JOIN workflow_step_runs s ON s.id = a.step_run_id
                         WHERE a.status = 'pending'
                         ORDER BY a.created_at ASC",
                    )
                    .map_err(|e| e.to_string())?;
                let rows = stmt
                    .query_map([], row_to_approval)
                    .map_err(|e| e.to_string())?
                    .collect::<Result<Vec<_>, _>>()
                    .map_err(|e| e.to_string());
                rows
            })
            .await
    }

    pub async fn expire_stale_approvals(&self, now_rfc3339: &str) -> Result<Vec<WorkflowApprovalRecord>, String> {
        let cutoff = now_rfc3339.to_string();
        let expired_ids: Vec<String> = self
            .db
            .write_with(move |conn| {
                let mut stmt = conn
                    .prepare("SELECT id FROM workflow_approvals WHERE status = 'pending' AND expires_at IS NOT NULL AND expires_at < ?1")
                    .map_err(|e| e.to_string())?;
                let ids = stmt
                    .query_map(params![cutoff], |r| r.get::<_, String>(0))
                    .map_err(|e| e.to_string())?
                    .collect::<Result<Vec<_>, _>>()
                    .map_err(|e| e.to_string())?;
                for id in &ids {
                    conn.execute(
                        "UPDATE workflow_approvals SET status = 'expired', decision_note = 'Approval TTL expired', decided_at = ?2 WHERE id = ?1",
                        params![id, cutoff],
                    )
                    .map_err(|e| e.to_string())?;
                }
                Ok(ids)
            })
            .await?;

        let mut out = Vec::new();
        for id in expired_ids {
            if let Some(rec) = self.get_approval_by_id(&id).await? {
                out.push(rec);
            }
        }
        Ok(out)
    }

    pub async fn list_enabled_triggers(&self) -> Result<Vec<WorkflowTriggerRecord>, String> {
        self.db
            .read_with(|conn| {
                let mut stmt = conn
                    .prepare(
                        "SELECT t.id, t.workflow_id, t.version_id, t.node_key, t.trigger_kind, t.config_json, t.enabled, t.next_fire_at, t.last_fired_at, t.cursor_json, t.updated_at
                         FROM workflow_triggers t
                         JOIN workflows w ON w.id = t.workflow_id
                         WHERE t.enabled = 1 AND w.status = 'active' AND w.archived_at IS NULL",
                    )
                    .map_err(|e| e.to_string())?;
                let rows = stmt
                    .query_map([], row_to_trigger)
                    .map_err(|e| e.to_string())?
                    .collect::<Result<Vec<_>, _>>()
                    .map_err(|e| e.to_string());
                rows
            })
            .await
    }

    pub async fn update_trigger_fire_state(
        &self,
        trigger_id: &str,
        last_fired_at: Option<String>,
        next_fire_at: Option<String>,
        cursor: Option<Value>,
    ) -> Result<(), String> {
        let t_id = trigger_id.to_string();
        let now = now_iso();
        let cursor_json = cursor.map(|v| serde_json::to_string(&v)).transpose().map_err(|e| e.to_string())?;
        self.db
            .write_with(move |conn| {
                conn.execute(
                    "UPDATE workflow_triggers
                     SET last_fired_at = COALESCE(?2, last_fired_at),
                         next_fire_at = ?3,
                         cursor_json = COALESCE(?4, cursor_json),
                         updated_at = ?5
                     WHERE id = ?1",
                    params![t_id, last_fired_at, next_fire_at, cursor_json, now],
                )
                .map_err(|e| e.to_string())?;
                Ok(())
            })
            .await
    }

    pub async fn record_event_with_dedup(
        &self,
        event_type: &str,
        source: &str,
        dedup_key: Option<String>,
        payload: Value,
    ) -> Result<Option<WorkflowEventRecord>, String> {
        let id = format!("wfe_{}", Uuid::new_v4().simple());
        let id_c = id.clone();
        let et = event_type.to_string();
        let src = source.to_string();
        let payload_json = serde_json::to_string(&payload).map_err(|e| e.to_string())?;
        let now = now_iso();

        let inserted = self
            .db
            .write_with(move |conn| {
                if let Some(ref dk) = dedup_key {
                    let exists: Option<String> = conn
                        .query_row(
                            "SELECT id FROM workflow_events WHERE dedup_key = ?1",
                            params![dk],
                            |r| r.get(0),
                        )
                        .optional()
                        .map_err(|e| e.to_string())?;
                    if exists.is_some() {
                        return Ok(false);
                    }
                }
                conn.execute(
                    "INSERT INTO workflow_events (id, event_type, source, dedup_key, payload_json, processed, created_at)
                     VALUES (?1, ?2, ?3, ?4, ?5, 0, ?6)",
                    params![id_c, et, src, dedup_key, payload_json, now],
                )
                .map_err(|e| e.to_string())?;
                Ok(true)
            })
            .await?;

        if !inserted {
            return Ok(None);
        }
        Ok(Some(WorkflowEventRecord {
            id,
            event_type: event_type.to_string(),
            source: source.to_string(),
            dedup_key: None,
            payload,
            processed: false,
            created_at: now_iso(),
        }))
    }

    pub async fn mark_event_processed(&self, event_id: &str) -> Result<(), String> {
        let eid = event_id.to_string();
        self.db
            .write_with(move |conn| {
                conn.execute("UPDATE workflow_events SET processed = 1 WHERE id = ?1", params![eid])
                    .map_err(|e| e.to_string())?;
                Ok(())
            })
            .await
    }

    pub async fn insert_artifact(
        &self,
        run_id: &str,
        node_key: &str,
        artifact_kind: &str,
        title: &str,
        content: Option<String>,
        file_path: Option<String>,
    ) -> Result<WorkflowArtifactRecord, String> {
        let id = format!("wfar_{}", Uuid::new_v4().simple());
        let now = now_iso();
        let rec = WorkflowArtifactRecord {
            id: id.clone(),
            run_id: run_id.to_string(),
            node_key: node_key.to_string(),
            artifact_kind: artifact_kind.to_string(),
            title: title.to_string(),
            content,
            file_path,
            created_at: now,
        };
        let rec_c = rec.clone();
        self.db
            .write_with(move |conn| {
                conn.execute(
                    "INSERT INTO workflow_artifacts (id, run_id, node_key, artifact_kind, title, content, file_path, created_at)
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)",
                    params![rec_c.id, rec_c.run_id, rec_c.node_key, rec_c.artifact_kind, rec_c.title, rec_c.content, rec_c.file_path, rec_c.created_at],
                )
                .map_err(|e| e.to_string())?;
                Ok(())
            })
            .await?;
        Ok(rec)
    }

    pub async fn insert_notification(
        &self,
        run_id: Option<&str>,
        title: &str,
        body: &str,
        severity: &str,
    ) -> Result<WorkflowNotificationRecord, String> {
        let id = format!("wfn_{}", Uuid::new_v4().simple());
        let now = now_iso();
        let rec = WorkflowNotificationRecord {
            id,
            run_id: run_id.map(|s| s.to_string()),
            title: title.to_string(),
            body: body.to_string(),
            severity: severity.to_string(),
            read: false,
            created_at: now,
        };
        let rec_c = rec.clone();
        self.db
            .write_with(move |conn| {
                conn.execute(
                    "INSERT INTO workflow_notifications (id, run_id, title, body, severity, read_flag, created_at)
                     VALUES (?1, ?2, ?3, ?4, ?5, 0, ?6)",
                    params![rec_c.id, rec_c.run_id, rec_c.title, rec_c.body, rec_c.severity, rec_c.created_at],
                )
                .map_err(|e| e.to_string())?;
                Ok(())
            })
            .await?;
        Ok(rec)
    }

    pub async fn list_notifications(&self, limit: usize) -> Result<Vec<WorkflowNotificationRecord>, String> {
        let lim = limit.clamp(1, 200) as i64;
        self.db
            .read_with(move |conn| {
                let mut stmt = conn
                    .prepare(
                        "SELECT id, run_id, title, body, severity, read_flag, created_at
                         FROM workflow_notifications ORDER BY created_at DESC LIMIT ?1",
                    )
                    .map_err(|e| e.to_string())?;
                let rows = stmt
                    .query_map(params![lim], |r| {
                        Ok(WorkflowNotificationRecord {
                            id: r.get(0)?,
                            run_id: r.get(1)?,
                            title: r.get(2)?,
                            body: r.get(3)?,
                            severity: r.get(4)?,
                            read: r.get::<_, i64>(5)? != 0,
                            created_at: r.get(6)?,
                        })
                    })
                    .map_err(|e| e.to_string())?
                    .collect::<Result<Vec<_>, _>>()
                    .map_err(|e| e.to_string());
                rows
            })
            .await
    }

    pub async fn mark_notification_read(&self, notification_id: &str) -> Result<(), String> {
        let nid = notification_id.to_string();
        self.db
            .write_with(move |conn| {
                conn.execute("UPDATE workflow_notifications SET read_flag = 1 WHERE id = ?1", params![nid])
                    .map_err(|e| e.to_string())?;
                Ok(())
            })
            .await
    }

    pub async fn upsert_custom_node_type(&self, contract: NodeTypeContract, created_by: &str) -> Result<(), String> {
        let json_str = serde_json::to_string(&contract).map_err(|e| e.to_string())?;
        let now = now_iso();
        let cb = created_by.to_string();
        self.db
            .write_with(move |conn| {
                conn.execute(
                    "INSERT INTO custom_node_types (type_id, name, category, description, version, contract_json, created_by, created_at, updated_at)
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?8)
                     ON CONFLICT(type_id) DO UPDATE SET
                        name = excluded.name,
                        category = excluded.category,
                        description = excluded.description,
                        version = custom_node_types.version + 1,
                        contract_json = excluded.contract_json,
                        updated_at = excluded.updated_at",
                    params![contract.type_id, contract.name, contract.category.as_str(), contract.description, contract.version, json_str, cb, now],
                )
                .map_err(|e| e.to_string())?;
                Ok(())
            })
            .await
    }

    pub async fn list_custom_node_types(&self) -> Result<Vec<NodeTypeContract>, String> {
        self.db
            .read_with(|conn| {
                let mut stmt = conn
                    .prepare("SELECT contract_json FROM custom_node_types ORDER BY updated_at DESC")
                    .map_err(|e| e.to_string())?;
                let rows = stmt
                    .query_map([], |r| r.get::<_, String>(0))
                    .map_err(|e| e.to_string())?;
                let mut out = Vec::new();
                for row in rows {
                    let raw = row.map_err(|e| e.to_string())?;
                    if let Ok(c) = serde_json::from_str::<NodeTypeContract>(&raw) {
                        out.push(c);
                    }
                }
                Ok(out)
            })
            .await
    }

    pub async fn save_interview(&self, rec: &InterviewSessionRecord) -> Result<(), String> {
        let r = rec.clone();
        let hist = serde_json::to_string(&r.history).map_err(|e| e.to_string())?;
        let cq = r.current_question.as_ref().map(serde_json::to_string).transpose().map_err(|e| e.to_string())?;
        let sp = r.spec.as_ref().map(serde_json::to_string).transpose().map_err(|e| e.to_string())?;
        let cl = r
            .clarification_state
            .as_ref()
            .map(serde_json::to_string)
            .transpose()
            .map_err(|e| e.to_string())?;
        self.db
            .write_with(move |conn| {
                conn.execute(
                    "INSERT INTO workflow_interviews (id, workflow_id, name, objective, history_json, current_question_json, status, spec_json, clarification_json, created_at, updated_at)
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11)
                     ON CONFLICT(id) DO UPDATE SET
                        workflow_id = COALESCE(excluded.workflow_id, workflow_interviews.workflow_id),
                        history_json = excluded.history_json,
                        current_question_json = excluded.current_question_json,
                        status = excluded.status,
                        spec_json = excluded.spec_json,
                        clarification_json = excluded.clarification_json,
                        updated_at = excluded.updated_at",
                    params![
                        r.id, r.workflow_id, r.name, r.objective, hist, cq, r.status, sp, cl, r.created_at, r.updated_at
                    ],
                )
                .map_err(|e| e.to_string())?;
                Ok(())
            })
            .await
    }

    pub async fn get_interview(&self, interview_id: &str) -> Result<Option<InterviewSessionRecord>, String> {
        let id = interview_id.to_string();
        self.db
            .read_with(move |conn| {
                conn.query_row(
                    "SELECT id, workflow_id, name, objective, history_json, current_question_json, status, spec_json, clarification_json, created_at, updated_at
                     FROM workflow_interviews WHERE id = ?1",
                    params![id],
                    |r| {
                        let hist_s: String = r.get(4)?;
                        let cq_s: Option<String> = r.get(5)?;
                        let sp_s: Option<String> = r.get(7)?;
                        let cl_s: Option<String> = r.get(8)?;
                        Ok(InterviewSessionRecord {
                            id: r.get(0)?,
                            workflow_id: r.get(1)?,
                            name: r.get(2)?,
                            objective: r.get(3)?,
                            history: serde_json::from_str(&hist_s).unwrap_or_default(),
                            current_question: cq_s.and_then(|s| serde_json::from_str(&s).ok()),
                            status: r.get(6)?,
                            spec: sp_s.and_then(|s| serde_json::from_str(&s).ok()),
                            clarification_state: cl_s.and_then(|s| serde_json::from_str(&s).ok()),
                            created_at: r.get(9)?,
                            updated_at: r.get(10)?,
                        })
                    },
                )
                .optional()
                .map_err(|e| e.to_string())
            })
            .await
    }

    pub async fn list_active_interviews(&self, limit: usize) -> Result<Vec<InterviewSessionRecord>, String> {
        let lim = limit.clamp(1, 50) as i64;
        self.db
            .read_with(move |conn| {
                let mut stmt = conn
                    .prepare(
                        "SELECT id, workflow_id, name, objective, history_json, current_question_json, status, spec_json, clarification_json, created_at, updated_at
                         FROM workflow_interviews
                         WHERE status IN ('in_progress', 'ready')
                         ORDER BY updated_at DESC
                         LIMIT ?1",
                    )
                    .map_err(|e| e.to_string())?;
                let rows = stmt
                    .query_map(params![lim], |r| {
                        let hist_s: String = r.get(4)?;
                        let cq_s: Option<String> = r.get(5)?;
                        let sp_s: Option<String> = r.get(7)?;
                        let cl_s: Option<String> = r.get(8)?;
                        Ok(InterviewSessionRecord {
                            id: r.get(0)?,
                            workflow_id: r.get(1)?,
                            name: r.get(2)?,
                            objective: r.get(3)?,
                            history: serde_json::from_str(&hist_s).unwrap_or_default(),
                            current_question: cq_s.and_then(|s| serde_json::from_str(&s).ok()),
                            status: r.get(6)?,
                            spec: sp_s.and_then(|s| serde_json::from_str(&s).ok()),
                            clarification_state: cl_s.and_then(|s| serde_json::from_str(&s).ok()),
                            created_at: r.get(9)?,
                            updated_at: r.get(10)?,
                        })
                    })
                    .map_err(|e| e.to_string())?;
                rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
            })
            .await
    }
}

fn sync_version_graph_tx(
    tx: &rusqlite::Transaction<'_>,
    workflow_id: &str,
    version_id: &str,
    def: &WorkflowDefinition,
    triggers_enabled: bool,
    now: &str,
) -> Result<(), String> {
    for n in &def.nodes {
        let n_id = format!("wfn_{}", Uuid::new_v4().simple());
        let cfg_json = serde_json::to_string(&n.config).map_err(|e| e.to_string())?;
        tx.execute(
            "INSERT INTO workflow_nodes (id, version_id, node_key, node_type, category, label, config_json, pos_x, pos_y, timeout_secs, retry_max, retry_backoff_ms)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)",
            params![
                n_id, version_id, n.node_key, n.node_type, n.category, n.label, cfg_json,
                n.pos_x, n.pos_y, n.timeout_secs.map(|v| v as i64), n.retry_max as i64, n.retry_backoff_ms as i64
            ],
        )
        .map_err(|e| e.to_string())?;

        if let Some(trig_kind) = trigger_kind_from_node_type(&n.node_type) {
            let t_id = format!("wft_{}", Uuid::new_v4().simple());
            let next_fire = compute_initial_next_fire(trig_kind, &n.config);
            tx.execute(
                "INSERT INTO workflow_triggers (id, workflow_id, version_id, node_key, trigger_kind, config_json, enabled, next_fire_at, updated_at)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)",
                params![
                    t_id,
                    workflow_id,
                    version_id,
                    n.node_key,
                    trig_kind.as_str(),
                    cfg_json,
                    if triggers_enabled { 1i64 } else { 0i64 },
                    next_fire,
                    now
                ],
            )
            .map_err(|e| e.to_string())?;
        }
    }

    for e in &def.edges {
        let e_id = format!("wfe_{}", Uuid::new_v4().simple());
        tx.execute(
            "INSERT INTO workflow_edges (id, version_id, source_node_key, source_port, target_node_key, target_port, condition_label)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            params![
                e_id, version_id, e.source_node_key, e.source_port, e.target_node_key, e.target_port, e.condition_label
            ],
        )
        .map_err(|e| e.to_string())?;
    }

    Ok(())
}

pub fn trigger_kind_from_node_type(node_type: &str) -> Option<TriggerKind> {
    match node_type {
        "trigger.manual" => Some(TriggerKind::Manual),
        "trigger.schedule" => Some(TriggerKind::Schedule),
        "trigger.internal_event" => Some(TriggerKind::InternalEvent),
        "trigger.file_watch" => Some(TriggerKind::FileWatch),
        "trigger.github_poll" => Some(TriggerKind::GithubPoll),
        "trigger.webhook" => Some(TriggerKind::Webhook),
        _ => None,
    }
}

pub fn compute_initial_next_fire(kind: TriggerKind, config: &Value) -> Option<String> {
    let now = Utc::now();
    match kind {
        TriggerKind::Schedule => {
            let mode = config
                .get("schedule_mode")
                .and_then(Value::as_str)
                .unwrap_or("cron");
            if mode == "cron" {
                let expr = config.get("cron_expr").and_then(Value::as_str)?;
                CronSchedule::parse(expr)
                    .ok()?
                    .next_after(now)
                    .map(|dt| dt.to_rfc3339_opts(SecondsFormat::Millis, true))
            } else {
                let secs = config
                    .get("every_seconds")
                    .and_then(Value::as_i64)
                    .unwrap_or(3600)
                    .max(10);
                Some((now + ChronoDuration::seconds(secs)).to_rfc3339_opts(SecondsFormat::Millis, true))
            }
        }
        TriggerKind::GithubPoll => {
            let secs = config
                .get("poll_interval_secs")
                .and_then(Value::as_i64)
                .unwrap_or(300)
                .max(30);
            Some((now + ChronoDuration::seconds(secs)).to_rfc3339_opts(SecondsFormat::Millis, true))
        }
        TriggerKind::FileWatch => {
            Some((now + ChronoDuration::seconds(10)).to_rfc3339_opts(SecondsFormat::Millis, true))
        }
        TriggerKind::Manual | TriggerKind::InternalEvent | TriggerKind::Webhook => None,
    }
}

fn extract_summary_stats(def_json: Option<&str>) -> (usize, Vec<String>) {
    let Some(raw) = def_json else {
        return (0, Vec::new());
    };
    let Ok(def) = serde_json::from_str::<WorkflowDefinition>(raw) else {
        return (0, Vec::new());
    };
    let trigs = def
        .nodes
        .iter()
        .filter(|n| trigger_kind_from_node_type(&n.node_type).is_some())
        .map(|n| n.node_type.clone())
        .collect();
    (def.nodes.len(), trigs)
}

fn row_to_version(r: &rusqlite::Row<'_>) -> rusqlite::Result<WorkflowVersionRecord> {
    let def_raw: String = r.get(3)?;
    let val_rep_raw: Option<String> = r.get(5)?;
    let definition: WorkflowDefinition = serde_json::from_str(&def_raw).unwrap_or_default();
    let validation_report = val_rep_raw.and_then(|s| serde_json::from_str(&s).ok());
    Ok(WorkflowVersionRecord {
        id: r.get(0)?,
        workflow_id: r.get(1)?,
        version_number: r.get(2)?,
        definition,
        validation_status: r.get(4)?,
        validation_report,
        change_summary: r.get(6)?,
        created_by: r.get(7)?,
        created_at: r.get(8)?,
    })
}

fn query_runs_inner(
    conn: &rusqlite::Connection,
    workflow_id: Option<&str>,
    limit: usize,
) -> Result<Vec<WorkflowRunRecord>, String> {
    let lim = limit.clamp(1, 200) as i64;
    if let Some(wf_id) = workflow_id {
        let mut stmt = conn
            .prepare(
                "SELECT r.id, r.workflow_id, w.name, r.version_id, v.version_number, r.trigger_id, r.trigger_kind, r.mode, r.idempotency_key, r.status, r.context_json, r.started_at, r.finished_at, r.error_summary, r.created_at, r.updated_at
                 FROM workflow_runs r
                 JOIN workflows w ON w.id = r.workflow_id
                 JOIN workflow_versions v ON v.id = r.version_id
                 WHERE r.workflow_id = ?1
                 ORDER BY r.created_at DESC
                 LIMIT ?2",
            )
            .map_err(|e| e.to_string())?;
        let rows = stmt
            .query_map(params![wf_id, lim], row_to_run)
            .map_err(|e| e.to_string())?
            .collect::<Result<Vec<_>, _>>()
            .map_err(|e| e.to_string());
        rows
    } else {
        let mut stmt = conn
            .prepare(
                "SELECT r.id, r.workflow_id, w.name, r.version_id, v.version_number, r.trigger_id, r.trigger_kind, r.mode, r.idempotency_key, r.status, r.context_json, r.started_at, r.finished_at, r.error_summary, r.created_at, r.updated_at
                 FROM workflow_runs r
                 JOIN workflows w ON w.id = r.workflow_id
                 JOIN workflow_versions v ON v.id = r.version_id
                 ORDER BY r.created_at DESC
                 LIMIT ?1",
            )
            .map_err(|e| e.to_string())?;
        let rows = stmt
            .query_map(params![lim], row_to_run)
            .map_err(|e| e.to_string())?
            .collect::<Result<Vec<_>, _>>()
            .map_err(|e| e.to_string());
        rows
    }
}

fn row_to_run(r: &rusqlite::Row<'_>) -> rusqlite::Result<WorkflowRunRecord> {
    let ctx_s: String = r.get(10)?;
    Ok(WorkflowRunRecord {
        id: r.get(0)?,
        workflow_id: r.get(1)?,
        workflow_name: r.get(2)?,
        version_id: r.get(3)?,
        version_number: r.get(4)?,
        trigger_id: r.get(5)?,
        trigger_kind: r.get(6)?,
        mode: r.get(7)?,
        idempotency_key: r.get(8)?,
        status: RunStatus::parse(&r.get::<_, String>(9)?).unwrap_or(RunStatus::Failed),
        context: serde_json::from_str(&ctx_s).unwrap_or(json!({})),
        started_at: r.get(11)?,
        finished_at: r.get(12)?,
        error_summary: r.get(13)?,
        created_at: r.get(14)?,
        updated_at: r.get(15)?,
    })
}

fn row_to_step(r: &rusqlite::Row<'_>) -> rusqlite::Result<WorkflowStepRunRecord> {
    let in_s: Option<String> = r.get(6)?;
    let out_s: Option<String> = r.get(7)?;
    let logs_s: String = r.get(9)?;
    Ok(WorkflowStepRunRecord {
        id: r.get(0)?,
        run_id: r.get(1)?,
        node_key: r.get(2)?,
        node_type: r.get(3)?,
        status: StepStatus::parse(&r.get::<_, String>(4)?).unwrap_or(StepStatus::Pending),
        attempt: r.get::<_, i64>(5)?.max(1) as u32,
        input: in_s.and_then(|s| serde_json::from_str(&s).ok()),
        output: out_s.and_then(|s| serde_json::from_str(&s).ok()),
        error_message: r.get(8)?,
        logs: serde_json::from_str(&logs_s).unwrap_or_default(),
        started_at: r.get(10)?,
        finished_at: r.get(11)?,
        duration_ms: r.get(12)?,
    })
}

fn row_to_approval(r: &rusqlite::Row<'_>) -> rusqlite::Result<WorkflowApprovalRecord> {
    Ok(WorkflowApprovalRecord {
        id: r.get(0)?,
        run_id: r.get(1)?,
        step_run_id: r.get(2)?,
        node_key: r.get(3)?,
        permission_request_id: r.get(4)?,
        tool_name: r.get(5)?,
        operation: r.get(6)?,
        risk_level: r.get(7)?,
        reason: r.get(8)?,
        status: r.get(9)?,
        decided_by: r.get(10)?,
        decision_note: r.get(11)?,
        expires_at: r.get(12)?,
        created_at: r.get(13)?,
        decided_at: r.get(14)?,
    })
}

fn row_to_trigger(r: &rusqlite::Row<'_>) -> rusqlite::Result<WorkflowTriggerRecord> {
    let cfg_s: String = r.get(5)?;
    let cur_s: Option<String> = r.get(9)?;
    Ok(WorkflowTriggerRecord {
        id: r.get(0)?,
        workflow_id: r.get(1)?,
        version_id: r.get(2)?,
        node_key: r.get(3)?,
        trigger_kind: TriggerKind::parse(&r.get::<_, String>(4)?).unwrap_or(TriggerKind::Manual),
        config: serde_json::from_str(&cfg_s).unwrap_or(json!({})),
        enabled: r.get::<_, i64>(6)? != 0,
        next_fire_at: r.get(7)?,
        last_fired_at: r.get(8)?,
        cursor: cur_s.and_then(|s| serde_json::from_str(&s).ok()),
        updated_at: r.get(10)?,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;
    use tempfile::tempdir;
    use crate::workflows::registry::NodeRegistry;
    use crate::workflows::types::{WorkflowEdgeDef, WorkflowNodeDef};
    use crate::workflows::validator::validate_definition;

    #[tokio::test]
    async fn pins_run_to_immutable_version_across_subsequent_edits() {
        let dir = tempdir().unwrap();
        let db = Arc::new(SqliteDatabase::open(dir.path().join("wf_test.db")).unwrap());
        let store = WorkflowPersistence::new(db);
        let reg = NodeRegistry::new();

        let def_v1 = WorkflowDefinition {
            nodes: vec![
                WorkflowNodeDef {
                    node_key: "t".into(),
                    node_type: "trigger.manual".into(),
                    category: "trigger".into(),
                    label: "Start V1".into(),
                    description: "".into(),
                    config: json!({}),
                    pos_x: 0.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 1000,
                },
                WorkflowNodeDef {
                    node_key: "n".into(),
                    node_type: "output.notify".into(),
                    category: "output".into(),
                    label: "Notify V1".into(),
                    description: "".into(),
                    config: json!({"title": "V1", "body_template": "hello v1"}),
                    pos_x: 200.0,
                    pos_y: 0.0,
                    timeout_secs: None,
                    retry_max: 0,
                    retry_backoff_ms: 1000,
                },
            ],
            edges: vec![WorkflowEdgeDef {
                source_node_key: "t".into(),
                source_port: "out".into(),
                target_node_key: "n".into(),
                target_port: "in".into(),
                condition_label: None,
            }],
            variables: json!({}),
            interview_summary: None,
        };
        let rep1 = validate_definition(&def_v1, &reg, &[]);
        let detail = store
            .create_workflow("Immutable Test".into(), "desc".into(), Some(def_v1.clone()), Some(rep1), "user".into())
            .await
            .unwrap();
        let v1 = detail.current_version.unwrap();

        let run = store
            .create_run(&detail.workflow.id, &v1.id, None, "manual", "live", Some("idem-1".into()), json!({}))
            .await
            .unwrap();
        assert_eq!(run.version_number, 1);

        // Saving v2 changes label to Notify V2
        let mut def_v2 = def_v1.clone();
        def_v2.nodes[1].label = "Notify V2".into();
        let rep2 = validate_definition(&def_v2, &reg, &[]);
        let v2 = store
            .save_new_version(&detail.workflow.id, def_v2, rep2, "update label".into(), "user".into(), false)
            .await
            .unwrap();
        assert_eq!(v2.version_number, 2);

        // Run detail MUST still reference immutable v1 snapshot
        let run_detail = store.get_run_detail(&run.id).await.unwrap().unwrap();
        assert_eq!(run_detail.version_definition.nodes[1].label, "Notify V1");

        // Deleting workflow with active run MUST fail
        assert!(store.delete_workflow(&detail.workflow.id).await.is_err());

        // Finishing run allows deletion
        store.update_run_status(&run.id, RunStatus::Completed, None, None).await.unwrap();
        store.delete_workflow(&detail.workflow.id).await.unwrap();
    }
}
