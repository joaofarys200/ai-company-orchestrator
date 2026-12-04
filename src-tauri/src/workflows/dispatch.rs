//! Native Rust fast-path dispatcher for all `workflow_*` client messages over Tauri IPC.

use std::path::PathBuf;
use std::sync::{Arc, Mutex as StdMutex};
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use uuid::Uuid;

use crate::commands::media::{ActiveDispatch, DispatchLifecycleState};
use crate::error::AppError;
use crate::knowledge::vault::{ensure_vault_writable_for_project, VAULT_READ_ONLY_CODE};
use crate::workers::rpc_client::{RpcCallError, WorkerStreamEvent};
use crate::workers::supervisor::WorkerPoolRole;
use crate::workflows::clarification::{
    apply_incremental_llm_response, apply_initial_plan, interpret_recorded_answer,
    merge_background_enrichment, prepare_and_record_raw_answer, rewind_last_question,
    ClarificationState, DeterministicStepResult, InitialPlanMetrics, InterviewStepMetrics,
    RecordAnswerResult,
};
use crate::workflows::persistence::now_iso;
use crate::workflows::types::{
    InterviewSessionRecord, NodeTypeContract, WorkflowDefinition, WorkflowDiffPreview,
    WorkflowStatus,
};
use crate::workflows::validator::{
    auto_layout_definition, compute_workflow_diff_with_project, validate_definition_with_project,
};
use crate::workflows::WorkflowEngine;

fn map_wf_err(code: &str, msg: impl Into<String>) -> AppError {
    AppError::new(code, msg.into())
}

pub type ProgressEventSink = Arc<dyn Fn(Value) + Send + Sync>;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GenerationStage {
    ContextPrep = 1,
    AiInference = 2,
    LayoutAndValidation = 3,
    Persistence = 4,
}

impl GenerationStage {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::ContextPrep => "context_prep",
            Self::AiInference => "ai_inference",
            Self::LayoutAndValidation => "layout_and_validation",
            Self::Persistence => "persistence",
        }
    }

    pub fn index(self) -> u8 {
        self as u8
    }
}

#[derive(Debug)]
struct ProgressTrackerState {
    next_seq: u64,
    highest_stage_seen: u8,
    terminal_emitted: bool,
    last_fingerprint: Option<String>,
}

/// Enforces monotonic stage ordering, deduplication, and honest indeterminate/quantifiable metrics.
pub struct WorkflowGenerateProgressTracker {
    request_id: String,
    state: StdMutex<ProgressTrackerState>,
    sink: Option<ProgressEventSink>,
}

impl WorkflowGenerateProgressTracker {
    pub fn new(request_id: String, sink: Option<ProgressEventSink>) -> Self {
        Self {
            request_id,
            state: StdMutex::new(ProgressTrackerState {
                next_seq: 1,
                highest_stage_seen: 0,
                terminal_emitted: false,
                last_fingerprint: None,
            }),
            sink,
        }
    }

    pub fn emit_stage(
        &self,
        stage: GenerationStage,
        status: &str,
        progress_kind: &str,
        completed_units: Option<u64>,
        total_units: Option<u64>,
        message: &str,
        metrics: Option<Value>,
    ) {
        let payload = {
            let mut st = match self.state.lock() {
                Ok(g) => g,
                Err(_) => return,
            };
            if st.terminal_emitted || stage.index() < st.highest_stage_seen {
                return;
            }
            st.highest_stage_seen = stage.index();

            let (kind, percent) = match (progress_kind, completed_units, total_units) {
                ("quantifiable", Some(done), Some(total)) if total > 0 => (
                    "quantifiable",
                    Some((((done as f64 / total as f64) * 100.0).clamp(0.0, 100.0) * 10.0).round() / 10.0),
                ),
                _ => ("indeterminate", None),
            };

            let fp = format!(
                "{}:{}:{}:{:?}:{:?}:{}:{}",
                stage.as_str(),
                status,
                kind,
                completed_units,
                total_units,
                message,
                metrics.as_ref().map(|m| m.to_string()).unwrap_or_default()
            );
            if st.last_fingerprint.as_deref() == Some(&fp) {
                return;
            }
            st.last_fingerprint = Some(fp);

            let seq = st.next_seq;
            st.next_seq += 1;
            if status == "cancelled"
                || status == "failed"
                || (stage == GenerationStage::Persistence && status == "completed")
            {
                st.terminal_emitted = true;
            }

            json!({
                "type": "workflow_ai_generate_progress",
                "request_id": self.request_id,
                "seq": seq,
                "stage": stage.as_str(),
                "stage_index": stage.index(),
                "total_stages": 4,
                "status": status,
                "progress_kind": kind,
                "completed_units": completed_units,
                "total_units": total_units,
                "percent": percent,
                "message": message,
                "metrics": metrics,
            })
        };

        if let Some(ref sink) = self.sink {
            sink(payload);
        }
    }
}

pub type AsyncLifecycleHook = Arc<
    dyn Fn() -> std::pin::Pin<Box<dyn std::future::Future<Output = ()> + Send>> + Send + Sync,
>;

pub struct WorkflowGenerateExecutionOptions {
    pub request_id: String,
    pub dispatch: ActiveDispatch,
    pub cancel_rx: tokio::sync::watch::Receiver<bool>,
    pub on_progress: Option<ProgressEventSink>,
    /// Optional async point called before persistence commit (for deterministic race testing).
    pub before_commit_hook: Option<AsyncLifecycleHook>,
}

#[derive(Debug, Clone)]
pub enum WorkflowGenerateResult {
    Completed(Vec<Value>),
    Cancelled {
        stage: &'static str,
        reason: String,
        events: Vec<Value>,
    },
}

pub async fn try_execute_workflow_fast_path(
    engine: &WorkflowEngine,
    msg_type: &str,
    message: &Value,
) -> Result<Option<Vec<Value>>, AppError> {
    if !msg_type.starts_with("workflow_") {
        return Ok(None);
    }

    let started = Instant::now();
    let wf_id_hint = message.get("workflow_id").and_then(Value::as_str);
    let interview_id_hint = message.get("interview_id").and_then(Value::as_str);
    engine.log.log_event(
        "workflow.ipc_dispatch_started",
        json!({
            "msg_type": msg_type,
            "workflow_id": wf_id_hint,
            "interview_id": interview_id_hint,
        }),
    );

    match execute_workflow_fast_path_inner(engine, msg_type, message).await {
        Ok(mut events) => {
            let elapsed_ms = started.elapsed().as_millis() as u64;
            if msg_type == "workflow_ai_interview_start" || msg_type == "workflow_ai_interview_answer" {
                for ev in &mut events {
                    if let Some(m) = ev.get_mut("metrics").and_then(Value::as_object_mut) {
                        m.insert("ipc_roundtrip_duration_ms".to_string(), json!(elapsed_ms));
                        m.insert("total_response_cycle_ms".to_string(), json!(elapsed_ms));
                    }
                }
            }
            engine.log.log_event(
                "workflow.ipc_dispatch_ok",
                json!({
                    "msg_type": msg_type,
                    "event_count": events.len(),
                    "elapsed_ms": elapsed_ms,
                }),
            );
            Ok(Some(events))
        }
        Err(err) => {
            engine.log.log_event(
                "workflow.ipc_dispatch_failed",
                json!({
                    "msg_type": msg_type,
                    "error_code": err.code,
                    "error": err.message,
                    "elapsed_ms": started.elapsed().as_millis() as u64,
                }),
            );
            Err(err)
        }
    }
}

async fn execute_workflow_fast_path_inner(
    engine: &WorkflowEngine,
    msg_type: &str,
    message: &Value,
) -> Result<Vec<Value>, AppError> {
    let events = match msg_type {
        "workflow_list" => {
            let workflows = engine
                .persistence
                .list_workflows()
                .await
                .map_err(|e| map_wf_err("WORKFLOW_LIST_FAILED", e))?;
            let metrics = engine
                .monitor
                .metrics_snapshot()
                .await
                .map_err(|e| map_wf_err("WORKFLOW_METRICS_FAILED", e))?;
            let notifications = engine
                .persistence
                .list_notifications(50)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_NOTIFICATIONS_FAILED", e))?;
            vec![json!({
                "type": "workflow_list_result",
                "workflows": workflows,
                "metrics": metrics,
                "notifications": notifications,
            })]
        }

        "workflow_get" => {
            let wf_id = req_str(message, "workflow_id")?;
            let detail = engine
                .persistence
                .get_workflow_detail(&wf_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_GET_FAILED", e))?
                .ok_or_else(|| map_wf_err("WORKFLOW_NOT_FOUND", format!("Workflow `{wf_id}` não encontrado.")))?;
            vec![json!({
                "type": "workflow_detail_result",
                "detail": detail,
            })]
        }

        "workflow_node_library" => {
            let builtin = engine.registry.builtin_contracts();
            let custom = engine
                .persistence
                .list_custom_node_types()
                .await
                .map_err(|e| map_wf_err("WORKFLOW_CUSTOM_NODES_FAILED", e))?;
            vec![json!({
                "type": "workflow_node_library_result",
                "builtin_nodes": builtin,
                "custom_nodes": custom,
            })]
        }

        "workflow_create" => {
            let name = req_str(message, "name")?;
            let description = message
                .get("description")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let initial_def: Option<WorkflowDefinition> = message
                .get("definition")
                .cloned()
                .filter(|v| !v.is_null())
                .map(serde_json::from_value)
                .transpose()
                .map_err(|e| map_wf_err("WORKFLOW_INVALID_DEF", e.to_string()))?;

            let custom = engine
                .persistence
                .list_custom_node_types()
                .await
                .unwrap_or_default();
            let validation = initial_def.as_ref().map(|d| {
                validate_definition_with_project(
                    d,
                    &engine.registry,
                    &custom,
                    Some(&engine.project_root),
                )
            });

            let detail = engine
                .persistence
                .create_workflow(name, description, initial_def, validation, "user".into())
                .await
                .map_err(|e| map_wf_err("WORKFLOW_CREATE_FAILED", e))?;
            vec![json!({
                "type": "workflow_created",
                "detail": detail,
            })]
        }

        "workflow_save_version" => {
            let wf_id = req_str(message, "workflow_id")?;
            let mut def: WorkflowDefinition = serde_json::from_value(
                message
                    .get("definition")
                    .cloned()
                    .ok_or_else(|| map_wf_err("WORKFLOW_MISSING_DEF", "Campo `definition` em falta."))?,
            )
            .map_err(|e| map_wf_err("WORKFLOW_INVALID_DEF", e.to_string()))?;

            if message
                .get("auto_layout")
                .and_then(Value::as_bool)
                .unwrap_or(false)
            {
                auto_layout_definition(&mut def);
            }

            let custom = engine
                .persistence
                .list_custom_node_types()
                .await
                .unwrap_or_default();
            let validation = validate_definition_with_project(
                &def,
                &engine.registry,
                &custom,
                Some(&engine.project_root),
            );
            let change_summary = message
                .get("change_summary")
                .and_then(Value::as_str)
                .unwrap_or("Atualização manual no editor")
                .to_string();
            let created_by = message
                .get("created_by")
                .and_then(Value::as_str)
                .unwrap_or("user")
                .to_string();
            let activate = message
                .get("activate")
                .and_then(Value::as_bool)
                .unwrap_or(false);

            let version = engine
                .persistence
                .save_new_version(&wf_id, def, validation.clone(), change_summary, created_by, activate)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_SAVE_FAILED", e))?;
            let detail = engine
                .persistence
                .get_workflow_detail(&wf_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_GET_FAILED", e))?;

            vec![json!({
                "type": "workflow_version_saved",
                "version": version,
                "validation": validation,
                "detail": detail,
            })]
        }

        "workflow_validate" => {
            let def: WorkflowDefinition = serde_json::from_value(
                message
                    .get("definition")
                    .cloned()
                    .ok_or_else(|| map_wf_err("WORKFLOW_MISSING_DEF", "Campo `definition` em falta."))?,
            )
            .map_err(|e| map_wf_err("WORKFLOW_INVALID_DEF", e.to_string()))?;
            let custom = engine
                .persistence
                .list_custom_node_types()
                .await
                .unwrap_or_default();
            let validation = validate_definition_with_project(
                &def,
                &engine.registry,
                &custom,
                Some(&engine.project_root),
            );
            vec![json!({
                "type": "workflow_validation_result",
                "validation": validation,
            })]
        }

        "workflow_auto_layout" => {
            let mut def: WorkflowDefinition = serde_json::from_value(
                message
                    .get("definition")
                    .cloned()
                    .ok_or_else(|| map_wf_err("WORKFLOW_MISSING_DEF", "Campo `definition` em falta."))?,
            )
            .map_err(|e| map_wf_err("WORKFLOW_INVALID_DEF", e.to_string()))?;
            auto_layout_definition(&mut def);
            let custom = engine
                .persistence
                .list_custom_node_types()
                .await
                .unwrap_or_default();
            let validation = validate_definition_with_project(
                &def,
                &engine.registry,
                &custom,
                Some(&engine.project_root),
            );
            vec![json!({
                "type": "workflow_auto_layout_result",
                "definition": def,
                "validation": validation,
            })]
        }

        "workflow_update_meta" => {
            let wf_id = req_str(message, "workflow_id")?;
            let name = message.get("name").and_then(Value::as_str).map(String::from);
            let description = message.get("description").and_then(Value::as_str).map(String::from);
            let concurrency = message.get("concurrency_limit").and_then(Value::as_i64);
            engine
                .persistence
                .update_workflow_metadata(&wf_id, name, description, concurrency)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_META_FAILED", e))?;
            let detail = engine
                .persistence
                .get_workflow_detail(&wf_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_GET_FAILED", e))?;
            vec![json!({
                "type": "workflow_detail_result",
                "detail": detail,
            })]
        }

        "workflow_set_status" => {
            let wf_id = req_str(message, "workflow_id")?;
            let raw_status = req_str(message, "status")?;
            let status = WorkflowStatus::parse(&raw_status)
                .ok_or_else(|| map_wf_err("WORKFLOW_INVALID_STATUS", format!("Estado inválido: `{raw_status}`.")))?;
            let ver_override = message.get("version_id").and_then(Value::as_str).map(String::from);
            let summary = engine
                .persistence
                .set_workflow_status(&wf_id, status, ver_override)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_STATUS_FAILED", e))?;
            let detail = engine
                .persistence
                .get_workflow_detail(&wf_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_GET_FAILED", e))?;
            vec![json!({
                "type": "workflow_status_updated",
                "workflow": summary,
                "detail": detail,
            })]
        }

        "workflow_duplicate" => {
            let wf_id = req_str(message, "workflow_id")?;
            let new_name = message.get("new_name").and_then(Value::as_str).map(String::from);
            let detail = engine
                .persistence
                .duplicate_workflow(&wf_id, new_name)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_DUPLICATE_FAILED", e))?;
            vec![json!({
                "type": "workflow_created",
                "detail": detail,
            })]
        }

        "workflow_delete" => {
            let wf_id = req_str(message, "workflow_id")?;
            engine
                .persistence
                .delete_workflow(&wf_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_DELETE_FAILED", e))?;
            vec![json!({
                "type": "workflow_deleted",
                "workflow_id": wf_id,
            })]
        }

        "workflow_run_start" => {
            let wf_id = req_str(message, "workflow_id")?;
            let mode = message
                .get("mode")
                .and_then(Value::as_str)
                .unwrap_or("live");
            let payload = message.get("payload").cloned().unwrap_or(json!({}));
            let run = engine
                .start_manual_or_test_run(&wf_id, mode, payload)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_RUN_START_FAILED", e))?;
            vec![json!({
                "type": "workflow_run_started",
                "run": run,
            })]
        }

        "workflow_run_pause" => {
            let run_id = req_str(message, "run_id")?;
            engine
                .dag
                .pause_run(&run_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_RUN_PAUSE_FAILED", e))?;
            let detail = engine
                .persistence
                .get_run_detail(&run_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_RUN_GET_FAILED", e))?;
            vec![json!({
                "type": "workflow_run_detail_result",
                "detail": detail,
            })]
        }

        "workflow_run_resume" => {
            let run_id = req_str(message, "run_id")?;
            let run = engine
                .resume_run(&run_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_RUN_RESUME_FAILED", e))?;
            vec![json!({
                "type": "workflow_run_started",
                "run": run,
            })]
        }

        "workflow_run_cancel" => {
            let run_id = req_str(message, "run_id")?;
            engine
                .dag
                .cancel_run(&run_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_RUN_CANCEL_FAILED", e))?;
            let detail = engine
                .persistence
                .get_run_detail(&run_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_RUN_GET_FAILED", e))?;
            vec![json!({
                "type": "workflow_run_detail_result",
                "detail": detail,
            })]
        }

        "workflow_run_list" => {
            let wf_id = message.get("workflow_id").and_then(Value::as_str);
            let limit = message.get("limit").and_then(Value::as_u64).unwrap_or(50) as usize;
            let runs = engine
                .persistence
                .list_runs(wf_id, limit)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_RUN_LIST_FAILED", e))?;
            vec![json!({
                "type": "workflow_run_list_result",
                "runs": runs,
            })]
        }

        "workflow_run_get" => {
            let run_id = req_str(message, "run_id")?;
            let detail = engine
                .persistence
                .get_run_detail(&run_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_RUN_GET_FAILED", e))?;
            vec![json!({
                "type": "workflow_run_detail_result",
                "detail": detail,
            })]
        }

        "workflow_approval_list" => {
            let approvals = engine
                .persistence
                .list_pending_approvals()
                .await
                .map_err(|e| map_wf_err("WORKFLOW_APPROVAL_LIST_FAILED", e))?;
            vec![json!({
                "type": "workflow_approval_list_result",
                "approvals": approvals,
            })]
        }

        "workflow_approval_resolve" => {
            let perm_or_id = message
                .get("permission_request_id")
                .or_else(|| message.get("approval_id"))
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .ok_or_else(|| map_wf_err("WORKFLOW_INVALID_PARAM", "Identificador de aprovação em falta."))?;
            let approved = message
                .get("approved")
                .and_then(Value::as_bool)
                .unwrap_or(false);
            let note = message.get("note").and_then(Value::as_str).map(String::from);
            let decided_by = message
                .get("decided_by")
                .and_then(Value::as_str)
                .unwrap_or("operator");
            let rec = engine
                .resolve_approval_and_resume(perm_or_id, approved, decided_by, note)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_APPROVAL_RESOLVE_FAILED", e))?;
            vec![json!({
                "type": "workflow_approval_resolved",
                "approval": rec,
            })]
        }

        "workflow_notification_list" => {
            let notifications = engine
                .persistence
                .list_notifications(50)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_NOTIF_FAILED", e))?;
            vec![json!({
                "type": "workflow_notification_list_result",
                "notifications": notifications,
            })]
        }

        "workflow_notification_read" => {
            let nid = req_str(message, "notification_id")?;
            engine
                .persistence
                .mark_notification_read(&nid)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_NOTIF_FAILED", e))?;
            let notifications = engine
                .persistence
                .list_notifications(50)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_NOTIF_FAILED", e))?;
            vec![json!({
                "type": "workflow_notification_list_result",
                "notifications": notifications,
            })]
        }

        // ── AI INTERVIEW, GENERATION, NL DIFF PREVIEW, CUSTOM NODE PROPOSAL ──
        "workflow_ai_interview_start" => {
            let plan_started = Instant::now();
            let initial_plan_received_at = now_iso();
            let name = req_str(message, "name")?;
            let objective = req_str(message, "description")?;
            let interview_id = format!("wfi_{}", Uuid::new_v4().simple());
            let correlation_id = format!("wfi_plan_{}", Uuid::new_v4().simple());
            let mut session = InterviewSessionRecord {
                id: interview_id,
                workflow_id: message.get("workflow_id").and_then(Value::as_str).map(String::from),
                name,
                objective: objective.clone(),
                history: Vec::new(),
                current_question: None,
                status: "in_progress".to_string(),
                spec: None,
                clarification_state: None,
                created_at: initial_plan_received_at.clone(),
                updated_at: initial_plan_received_at.clone(),
            };

            let (ai_res, ctx_build_ms, rpc_llm_ms) = call_ai_interview_fast_start(engine, &session).await?;
            let telem = ai_res.get("_telemetry");
            let initial_prompt_tokens = telem
                .and_then(|t| t.get("prompt_tokens"))
                .and_then(Value::as_u64);
            let initial_output_tokens = telem
                .and_then(|t| t.get("output_tokens"))
                .and_then(Value::as_u64);
            let initial_llm_duration_ms = telem
                .and_then(|t| t.get("llm_duration_ms"))
                .and_then(Value::as_f64)
                .map(|v| v.round() as u64)
                .unwrap_or(rpc_llm_ms);
            let initial_json_validation_duration_ms = telem
                .and_then(|t| t.get("json_validation_duration_ms"))
                .and_then(Value::as_f64)
                .map(|v| v.round() as u64)
                .unwrap_or(0);

            let next_q_started = Instant::now();
            apply_initial_plan(&mut session, &ai_res, &objective);
            let next_q_ms = next_q_started.elapsed().as_millis() as u64;

            let persist_started = Instant::now();
            // Save once with provisional metrics, then finalize metrics cleanly
            let first_q_ready_ms = plan_started.elapsed().as_millis() as u64;
            let mut init_metrics = InitialPlanMetrics {
                initial_plan_received_at: initial_plan_received_at.clone(),
                initial_context_build_duration_ms: ctx_build_ms,
                initial_prompt_tokens,
                initial_output_tokens,
                initial_llm_duration_ms,
                initial_json_validation_duration_ms,
                initial_persistence_duration_ms: 0,
                first_question_ready_duration_ms: first_q_ready_ms,
                initial_total_duration_ms: first_q_ready_ms,
            };
            let metrics = InterviewStepMetrics {
                correlation_id: correlation_id.clone(),
                interview_id: session.id.clone(),
                question_id: session
                    .current_question
                    .as_ref()
                    .and_then(|q| q.get("id"))
                    .and_then(Value::as_str)
                    .map(String::from),
                answer_received_at: initial_plan_received_at,
                answer_persisted_at: now_iso(),
                context_update_duration_ms: ctx_build_ms,
                answer_interpretation_duration_ms: 0,
                llm_call_count: 1,
                llm_total_duration_ms: initial_llm_duration_ms,
                planning_duration_ms: initial_llm_duration_ms,
                next_question_generation_duration_ms: next_q_ms,
                ipc_roundtrip_duration_ms: first_q_ready_ms,
                total_response_cycle_ms: first_q_ready_ms,
                resolution_path: "early_first_question".to_string(),
                duplicate_ignored: false,
                interpretation_strategy: "early_first_question".to_string(),
                deterministic_attempt_duration_ms: 0,
                contextual_attempt_duration_ms: 0,
                fallback_llm_duration_ms: 0,
                fallback_llm_call_count: 0,
                incremental_context_size: 0,
                prompt_tokens: initial_prompt_tokens,
                output_tokens: initial_output_tokens,
            };
            if let Some(ref mut cl) = session.clarification_state {
                cl.initial_metrics = Some(init_metrics.clone());
                cl.last_metrics = Some(metrics.clone());
            }

            engine
                .persistence
                .save_interview(&session)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_INTERVIEW_SAVE_FAILED", e))?;
            let persist_ms = persist_started.elapsed().as_millis() as u64;
            let total_initial_ms = plan_started.elapsed().as_millis() as u64;
            init_metrics.initial_persistence_duration_ms = persist_ms;
            init_metrics.first_question_ready_duration_ms = total_initial_ms;
            init_metrics.initial_total_duration_ms = total_initial_ms;

            if let Some(ref cl) = session.clarification_state {
                if cl.background_enrichment_status == "pending" && !cl.pending_slot_hints.is_empty() {
                    spawn_background_enrichment_if_needed(engine, &session, cl).await;
                }
            }

            engine.log.log_event(
                "workflow.ai_interview_initial_metrics",
                json!({
                    "correlation_id": &correlation_id,
                    "interview_id": &session.id,
                    "initial_plan_received_at": &init_metrics.initial_plan_received_at,
                    "initial_context_build_duration_ms": init_metrics.initial_context_build_duration_ms,
                    "initial_prompt_tokens": init_metrics.initial_prompt_tokens,
                    "initial_output_tokens": init_metrics.initial_output_tokens,
                    "initial_llm_duration_ms": init_metrics.initial_llm_duration_ms,
                    "initial_json_validation_duration_ms": init_metrics.initial_json_validation_duration_ms,
                    "initial_persistence_duration_ms": init_metrics.initial_persistence_duration_ms,
                    "first_question_ready_duration_ms": init_metrics.first_question_ready_duration_ms,
                    "initial_total_duration_ms": init_metrics.initial_total_duration_ms,
                    "status": &session.status,
                    "pending_slot_hints": session.clarification_state.as_ref().map(|c| c.pending_slot_hints.len()).unwrap_or(0),
                }),
            );

            vec![json!({
                "type": "workflow_ai_interview_state",
                "interview": session,
                "metrics": metrics,
                "initial_metrics": init_metrics,
            })]
        }

        "workflow_ai_interview_answer" => {
            let cycle_started = Instant::now();
            let answer_received_at = now_iso();
            let correlation_id = format!("wfi_step_{}", Uuid::new_v4().simple());
            let interview_id = req_str(message, "interview_id")?;
            let expected_question_id = message
                .get("question_id")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty());
            let idempotency_key = message
                .get("idempotency_key")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty());
            let answer = message.get("answer").cloned().unwrap_or(Value::Null);

            // Serialize all mutations for this interview_id to eliminate double-click / concurrency races.
            let iv_lock = engine.interview_lock(&interview_id).await;
            let _guard = iv_lock.lock().await;

            let ctx_started = Instant::now();
            let mut session = engine
                .persistence
                .get_interview(&interview_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_INTERVIEW_GET_FAILED", e))?
                .ok_or_else(|| {
                    map_wf_err(
                        "WORKFLOW_INTERVIEW_NOT_FOUND",
                        "Sessão de entrevista não encontrada.",
                    )
                })?;
            let mut cl_state = ClarificationState::ensure_hydrated_from_session(&mut session);

            let rec_res = prepare_and_record_raw_answer(
                &mut session,
                &mut cl_state,
                expected_question_id,
                idempotency_key,
                &answer,
            );

            match rec_res {
                RecordAnswerResult::IdempotentReplay => {
                    let metrics = InterviewStepMetrics {
                        correlation_id: correlation_id.clone(),
                        interview_id: session.id.clone(),
                        question_id: expected_question_id.map(String::from),
                        answer_received_at: answer_received_at.clone(),
                        answer_persisted_at: answer_received_at,
                        context_update_duration_ms: ctx_started.elapsed().as_millis() as u64,
                        answer_interpretation_duration_ms: 0,
                        llm_call_count: 0,
                        llm_total_duration_ms: 0,
                        planning_duration_ms: 0,
                        next_question_generation_duration_ms: 0,
                        ipc_roundtrip_duration_ms: cycle_started.elapsed().as_millis() as u64,
                        total_response_cycle_ms: cycle_started.elapsed().as_millis() as u64,
                        resolution_path: "idempotent_replay".to_string(),
                        duplicate_ignored: true,
                        interpretation_strategy: "idempotent_replay".to_string(),
                        ..Default::default()
                    };
                    engine.log.log_event(
                        "workflow.ai_interview_step_metrics",
                        json!({
                            "correlation_id": &metrics.correlation_id,
                            "interview_id": &metrics.interview_id,
                            "resolution_path": "idempotent_replay",
                            "duplicate_ignored": true,
                            "llm_call_count": 0,
                            "total_response_cycle_ms": metrics.total_response_cycle_ms,
                        }),
                    );
                    return Ok(vec![json!({
                        "type": "workflow_ai_interview_state",
                        "interview": session,
                        "metrics": metrics,
                        "duplicate_ignored": true,
                    })]);
                }
                RecordAnswerResult::OutOfOrderQuestion { active_question_id } => {
                    return Err(map_wf_err(
                        "WORKFLOW_STALE_QUESTION",
                        format!(
                            "A pergunta enviada já não está ativa (pergunta atual: `{}`).",
                            active_question_id.as_deref().unwrap_or("nenhuma")
                        ),
                    ));
                }
                RecordAnswerResult::EmptyRequiredAnswer => {
                    return Err(map_wf_err(
                        "WORKFLOW_INVALID_PARAM",
                        "Esta pergunta é obrigatória. Indica uma resposta ou escreve 'Não sei, escolhe tu'.",
                    ));
                }
                RecordAnswerResult::NoPendingQuestion => {
                    session.clarification_state = Some(cl_state);
                    engine
                        .persistence
                        .save_interview(&session)
                        .await
                        .map_err(|e| map_wf_err("WORKFLOW_INTERVIEW_SAVE_FAILED", e))?;
                    let metrics = InterviewStepMetrics {
                        correlation_id,
                        interview_id: session.id.clone(),
                        question_id: None,
                        answer_received_at,
                        answer_persisted_at: now_iso(),
                        context_update_duration_ms: ctx_started.elapsed().as_millis() as u64,
                        answer_interpretation_duration_ms: 0,
                        llm_call_count: 0,
                        llm_total_duration_ms: 0,
                        planning_duration_ms: 0,
                        next_question_generation_duration_ms: 0,
                        ipc_roundtrip_duration_ms: cycle_started.elapsed().as_millis() as u64,
                        total_response_cycle_ms: cycle_started.elapsed().as_millis() as u64,
                        resolution_path: "already_ready".to_string(),
                        duplicate_ignored: false,
                        interpretation_strategy: "level1_deterministic".to_string(),
                        ..Default::default()
                    };
                    return Ok(vec![json!({
                        "type": "workflow_ai_interview_state",
                        "interview": session,
                        "metrics": metrics,
                    })]);
                }
                RecordAnswerResult::Recorded { q_idx, q_id } => {
                    // Persist raw answer IMMEDIATELY before interpreting / calling LLM.
                    session.clarification_state = Some(cl_state.clone());
                    engine
                        .persistence
                        .save_interview(&session)
                        .await
                        .map_err(|e| map_wf_err("WORKFLOW_INTERVIEW_SAVE_FAILED", e))?;
                    let answer_persisted_at = now_iso();
                    let context_update_duration_ms = ctx_started.elapsed().as_millis() as u64;

                    let interp_started = Instant::now();
                    let step_decision =
                        interpret_recorded_answer(&mut session, &mut cl_state, q_idx, &answer);
                    let interp_elapsed_ms = interp_started.elapsed().as_millis() as u64;

                    let mut llm_call_count = 0u32;
                    let mut llm_total_duration_ms = 0u64;
                    let mut planning_duration_ms = 0u64;
                    let mut next_q_duration_ms = interp_elapsed_ms;
                    let det_attempt_ms: u64;
                    let ctx_attempt_ms: u64;
                    let mut fallback_llm_duration_ms = 0u64;
                    let mut fallback_llm_call_count = 0u32;
                    let mut incremental_context_size = 0usize;
                    let mut prompt_tokens = None;
                    let mut output_tokens = None;
                    let interpretation_strategy;
                    let resolution_path;

                    match step_decision {
                        DeterministicStepResult::HandledWithoutLlm {
                            resolution_path: path,
                            interpretation_strategy: strat,
                            deterministic_attempt_duration_ms,
                            contextual_attempt_duration_ms,
                        } => {
                            resolution_path = path;
                            interpretation_strategy = strat;
                            det_attempt_ms = deterministic_attempt_duration_ms;
                            ctx_attempt_ms = contextual_attempt_duration_ms;
                        }
                        DeterministicStepResult::NeedsSemanticLlm {
                            reason,
                            deterministic_attempt_duration_ms,
                            contextual_attempt_duration_ms,
                            ..
                        } => {
                            det_attempt_ms = deterministic_attempt_duration_ms;
                            ctx_attempt_ms = contextual_attempt_duration_ms;
                            interpretation_strategy = "level3_llm_fallback".to_string();
                            resolution_path = format!("level3_delta_compact:{reason}");
                            engine
                                .cancel_background_enrichment(&interview_id, "superseded_by_level3")
                                .await;
                            let (ai_res, ctx_bytes, rpc_ms) = call_ai_interview_incremental(
                                engine,
                                &session,
                                &cl_state,
                                &q_id,
                                &answer,
                                &reason,
                            )
                            .await?;
                            incremental_context_size = ctx_bytes;
                            let telem = ai_res.get("_telemetry");
                            prompt_tokens = telem.and_then(|t| t.get("prompt_tokens")).and_then(Value::as_u64);
                            output_tokens = telem.and_then(|t| t.get("output_tokens")).and_then(Value::as_u64);
                            llm_call_count = 1;
                            fallback_llm_call_count = 1;
                            llm_total_duration_ms = telem
                                .and_then(|t| t.get("llm_duration_ms"))
                                .and_then(Value::as_f64)
                                .map(|v| v.round() as u64)
                                .unwrap_or(rpc_ms);
                            fallback_llm_duration_ms = llm_total_duration_ms;
                            planning_duration_ms = llm_total_duration_ms;

                            let nq_started = Instant::now();
                            apply_incremental_llm_response(&mut session, &mut cl_state, &ai_res);
                            next_q_duration_ms = nq_started.elapsed().as_millis() as u64;
                        }
                    }

                    if session.status == "ready" {
                        engine
                            .cancel_background_enrichment(&interview_id, "interview_ready")
                            .await;
                    }

                    let total_ms = cycle_started.elapsed().as_millis() as u64;
                    let metrics = InterviewStepMetrics {
                        correlation_id: correlation_id.clone(),
                        interview_id: session.id.clone(),
                        question_id: Some(q_id),
                        answer_received_at,
                        answer_persisted_at,
                        context_update_duration_ms,
                        answer_interpretation_duration_ms: interp_elapsed_ms,
                        llm_call_count,
                        llm_total_duration_ms,
                        planning_duration_ms,
                        next_question_generation_duration_ms: next_q_duration_ms,
                        ipc_roundtrip_duration_ms: total_ms,
                        total_response_cycle_ms: total_ms,
                        resolution_path: resolution_path.clone(),
                        duplicate_ignored: false,
                        interpretation_strategy: interpretation_strategy.clone(),
                        deterministic_attempt_duration_ms: det_attempt_ms,
                        contextual_attempt_duration_ms: ctx_attempt_ms,
                        fallback_llm_duration_ms,
                        fallback_llm_call_count,
                        incremental_context_size,
                        prompt_tokens,
                        output_tokens,
                    };
                    cl_state.last_metrics = Some(metrics.clone());
                    session.clarification_state = Some(cl_state);

                    engine
                        .persistence
                        .save_interview(&session)
                        .await
                        .map_err(|e| map_wf_err("WORKFLOW_INTERVIEW_SAVE_FAILED", e))?;

                    // Log metrics strictly without sensitive user raw answer content.
                    engine.log.log_event(
                        "workflow.ai_interview_step_metrics",
                        json!({
                            "correlation_id": &metrics.correlation_id,
                            "interview_id": &metrics.interview_id,
                            "question_id": &metrics.question_id,
                            "answer_received_at": &metrics.answer_received_at,
                            "answer_persisted_at": &metrics.answer_persisted_at,
                            "context_update_duration_ms": metrics.context_update_duration_ms,
                            "answer_interpretation_duration_ms": metrics.answer_interpretation_duration_ms,
                            "interpretation_strategy": &metrics.interpretation_strategy,
                            "deterministic_attempt_duration_ms": metrics.deterministic_attempt_duration_ms,
                            "contextual_attempt_duration_ms": metrics.contextual_attempt_duration_ms,
                            "fallback_llm_duration_ms": metrics.fallback_llm_duration_ms,
                            "fallback_llm_call_count": metrics.fallback_llm_call_count,
                            "incremental_context_size": metrics.incremental_context_size,
                            "prompt_tokens": metrics.prompt_tokens,
                            "output_tokens": metrics.output_tokens,
                            "llm_call_count": metrics.llm_call_count,
                            "llm_total_duration_ms": metrics.llm_total_duration_ms,
                            "planning_duration_ms": metrics.planning_duration_ms,
                            "next_question_generation_duration_ms": metrics.next_question_generation_duration_ms,
                            "total_response_cycle_ms": metrics.total_response_cycle_ms,
                            "resolution_path": &metrics.resolution_path,
                            "status": &session.status,
                            "answer_char_len": answer.as_str().map(|s| s.chars().count()).unwrap_or(0),
                        }),
                    );

                    vec![json!({
                        "type": "workflow_ai_interview_state",
                        "interview": session,
                        "metrics": metrics,
                    })]
                }
            }
        }

        "workflow_ai_interview_back" => {
            let interview_id = req_str(message, "interview_id")?;
            let iv_lock = engine.interview_lock(&interview_id).await;
            let _guard = iv_lock.lock().await;

            let mut session = engine
                .persistence
                .get_interview(&interview_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_INTERVIEW_GET_FAILED", e))?
                .ok_or_else(|| map_wf_err("WORKFLOW_INTERVIEW_NOT_FOUND", "Sessão de entrevista não encontrada."))?;

            let mut cl_state = ClarificationState::ensure_hydrated_from_session(&mut session);
            rewind_last_question(&mut session, &mut cl_state);
            session.clarification_state = Some(cl_state);
            engine
                .persistence
                .save_interview(&session)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_INTERVIEW_SAVE_FAILED", e))?;

            vec![json!({
                "type": "workflow_ai_interview_state",
                "interview": session,
            })]
        }

        "workflow_ai_interview_get" => {
            let interview_id = req_str(message, "interview_id")?;
            let session = engine
                .persistence
                .get_interview(&interview_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_INTERVIEW_GET_FAILED", e))?
                .ok_or_else(|| map_wf_err("WORKFLOW_INTERVIEW_NOT_FOUND", "Sessão de entrevista não encontrada."))?;
            vec![json!({
                "type": "workflow_ai_interview_state",
                "interview": session,
            })]
        }

        "workflow_ai_interview_list" => {
            let limit = message.get("limit").and_then(Value::as_u64).unwrap_or(10) as usize;
            let interviews = engine
                .persistence
                .list_active_interviews(limit)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_INTERVIEW_LIST_FAILED", e))?;
            vec![json!({
                "type": "workflow_ai_interview_list_result",
                "interviews": interviews,
            })]
        }

        "workflow_ai_generate" => {
            let req_id = message
                .get("request_id")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(String::from)
                .unwrap_or_else(|| format!("wfgen-{}", Uuid::new_v4()));
            let (dispatch, cancel_rx) = ActiveDispatch::for_staged_operation(Some(WorkerPoolRole::Ai));
            let opts = WorkflowGenerateExecutionOptions {
                request_id: req_id,
                dispatch,
                cancel_rx,
                on_progress: None,
                before_commit_hook: None,
            };
            match execute_workflow_generate_with_lifecycle(engine, message, opts).await? {
                WorkflowGenerateResult::Completed(events) => events,
                WorkflowGenerateResult::Cancelled { events, .. } => events,
            }
        }

        "workflow_ai_modify_preview" => {
            let wf_id = req_str(message, "workflow_id")?;
            let instruction = req_str(message, "instruction")?;
            let detail = engine
                .persistence
                .get_workflow_detail(&wf_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_GET_FAILED", e))?
                .ok_or_else(|| map_wf_err("WORKFLOW_NOT_FOUND", format!("Workflow `{wf_id}` não encontrado.")))?;

            let current_def = message
                .get("current_definition")
                .cloned()
                .and_then(|v| serde_json::from_value::<WorkflowDefinition>(v).ok())
                .or_else(|| detail.current_version.map(|v| v.definition))
                .unwrap_or_default();

            let workers = engine.workers.as_ref().ok_or_else(|| {
                map_wf_err("WORKFLOW_WORKER_UNAVAILABLE", "Worker AI indisponível.")
            })?;
            let library = build_node_library_context(engine).await;
            let repo_ctx = gather_safe_repo_context(&engine.project_root);
            let custom = engine.persistence.list_custom_node_types().await.unwrap_or_default();

            let mut preview = request_ai_modify_preview_pass(
                workers,
                &detail.workflow.name,
                &detail.workflow.description,
                &instruction,
                &current_def,
                &library,
                &repo_ctx,
                &engine.registry,
                &custom,
                &engine.project_root,
                None,
            )
            .await?;

            if !preview.validation.valid {
                let repaired = request_ai_modify_preview_pass(
                    workers,
                    &detail.workflow.name,
                    &detail.workflow.description,
                    &instruction,
                    &current_def,
                    &library,
                    &repo_ctx,
                    &engine.registry,
                    &custom,
                    &engine.project_root,
                    Some(&preview),
                )
                .await?;
                if repaired.validation.valid
                    || repaired.validation.errors.len() <= preview.validation.errors.len()
                {
                    preview = repaired;
                }
            }

            vec![json!({
                "type": "workflow_ai_modify_preview_result",
                "workflow_id": wf_id,
                "preview": preview,
            })]
        }

        "workflow_ai_modify_apply" => {
            let wf_id = req_str(message, "workflow_id")?;
            let def: WorkflowDefinition = serde_json::from_value(
                message
                    .get("proposed_definition")
                    .cloned()
                    .ok_or_else(|| map_wf_err("WORKFLOW_MISSING_DEF", "`proposed_definition` em falta."))?,
            )
            .map_err(|e| map_wf_err("WORKFLOW_INVALID_DEF", e.to_string()))?;
            let change_summary = message
                .get("change_summary")
                .and_then(Value::as_str)
                .unwrap_or("Alteração aplicada por linguagem natural")
                .to_string();

            let custom = engine.persistence.list_custom_node_types().await.unwrap_or_default();
            let validation = validate_definition_with_project(
                &def,
                &engine.registry,
                &custom,
                Some(&engine.project_root),
            );
            let version = engine
                .persistence
                .save_new_version(&wf_id, def, validation.clone(), change_summary, "jarvis_ai".into(), false)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_SAVE_FAILED", e))?;
            let detail = engine
                .persistence
                .get_workflow_detail(&wf_id)
                .await
                .map_err(|e| map_wf_err("WORKFLOW_GET_FAILED", e))?;
            vec![json!({
                "type": "workflow_version_saved",
                "version": version,
                "validation": validation,
                "detail": detail,
            })]
        }

        "workflow_ai_propose_node" => {
            let capability_request = req_str(message, "capability_description")?;
            let custom = engine.persistence.list_custom_node_types().await.unwrap_or_default();
            let similar = engine.registry.find_similar_nodes(&capability_request, &custom, 5);
            let similar_summary: Vec<Value> = similar
                .iter()
                .map(|(c, score)| {
                    json!({
                        "type_id": c.type_id,
                        "name": c.name,
                        "category": c.category,
                        "description": c.description,
                        "params": c.params,
                        "score": score,
                    })
                })
                .collect();

            let workers = engine.workers.as_ref().ok_or_else(|| {
                map_wf_err("WORKFLOW_WORKER_UNAVAILABLE", "Worker AI indisponível.")
            })?;
            let library = build_node_library_context(engine).await;
            let proposal = workers
                .call(
                    WorkerPoolRole::Ai,
                    "workflow.ai_propose_node",
                    json!({
                        "capability_description": capability_request,
                        "similar_candidates": similar_summary,
                        "node_library": library,
                        "allowed_primitives": crate::workflows::registry::ALLOWED_CUSTOM_PRIMITIVES,
                    }),
                    Duration::from_secs(120),
                )
                .await
                .map_err(|e| map_wf_err("WORKFLOW_AI_PROPOSE_FAILED", e.to_string()))?;

            vec![json!({
                "type": "workflow_ai_node_proposal_result",
                "proposal": proposal,
                "similar_candidates": similar_summary,
            })]
        }

        "workflow_custom_node_register" => {
            let contract: NodeTypeContract = serde_json::from_value(
                message
                    .get("contract")
                    .cloned()
                    .ok_or_else(|| map_wf_err("WORKFLOW_INVALID_CONTRACT", "`contract` em falta."))?,
            )
            .map_err(|e| map_wf_err("WORKFLOW_INVALID_CONTRACT", e.to_string()))?;
            engine
                .registry
                .validate_custom_node_contract(&contract)
                .map_err(|e| map_wf_err("WORKFLOW_CUSTOM_NODE_REJECTED", e))?;
            engine
                .persistence
                .upsert_custom_node_type(contract.clone(), "jarvis_ai_approved")
                .await
                .map_err(|e| map_wf_err("WORKFLOW_CUSTOM_NODE_SAVE_FAILED", e))?;
            let builtin = engine.registry.builtin_contracts();
            let custom = engine
                .persistence
                .list_custom_node_types()
                .await
                .map_err(|e| map_wf_err("WORKFLOW_CUSTOM_NODES_FAILED", e))?;
            vec![json!({
                "type": "workflow_node_library_result",
                "builtin_nodes": builtin,
                "custom_nodes": custom,
                "registered_type_id": contract.type_id,
            })]
        }

        other => {
            return Err(map_wf_err(
                "UNKNOWN_WORKFLOW_MESSAGE",
                format!("Operação workflow desconhecida: `{other}`"),
            ));
        }
    };

    Ok(events)
}

async fn call_ai_interview_fast_start(
    engine: &WorkflowEngine,
    session: &InterviewSessionRecord,
) -> Result<(Value, u64, u64), AppError> {
    let ctx_started = Instant::now();
    let workers = match engine.workers.as_ref() {
        Some(w) => w,
        None => {
            engine.log.log_event(
                "workflow.ai_interview_unavailable",
                json!({
                    "interview_id": session.id,
                    "history_len": session.history.len(),
                }),
            );
            return Err(map_wf_err(
                "WORKFLOW_WORKER_UNAVAILABLE",
                "Worker AI indisponível para entrevista.",
            ));
        }
    };
    let mut init_state = ClarificationState::default();
    init_state.seed_objective_hints(&session.objective);
    let payload = json!({
        "mode": "first_question",
        "name": session.name,
        "objective": session.objective,
        "known_requirements": init_state.requirements,
    });
    let ctx_build_ms = ctx_started.elapsed().as_millis() as u64;

    let started = Instant::now();
    engine.log.log_event(
        "workflow.ai_interview_rpc_started",
        json!({
            "interview_id": session.id,
            "mode": "first_question",
            "ctx_build_ms": ctx_build_ms,
            "has_workflow_id": session.workflow_id.is_some(),
        }),
    );

    match workers
        .call(
            WorkerPoolRole::Ai,
            "workflow.ai_interview",
            payload,
            Duration::from_secs(60),
        )
        .await
    {
        Ok(res) => {
            let rpc_ms = started.elapsed().as_millis() as u64;
            engine.log.log_event(
                "workflow.ai_interview_rpc_ok",
                json!({
                    "interview_id": session.id,
                    "mode": "first_question",
                    "ai_status": res.get("status").and_then(Value::as_str).unwrap_or("unknown"),
                    "elapsed_ms": rpc_ms,
                }),
            );
            Ok((res, ctx_build_ms, rpc_ms))
        }
        Err(err) => {
            engine.log.log_event(
                "workflow.ai_interview_rpc_failed",
                json!({
                    "interview_id": session.id,
                    "mode": "first_question",
                    "error": err.to_string(),
                    "elapsed_ms": started.elapsed().as_millis() as u64,
                }),
            );
            Err(map_wf_err("WORKFLOW_AI_INTERVIEW_FAILED", err.to_string()))
        }
    }
}

async fn spawn_background_enrichment_if_needed(
    engine: &WorkflowEngine,
    session: &InterviewSessionRecord,
    cl: &ClarificationState,
) {
    let Some(ref workers) = engine.workers else {
        return;
    };
    let w = std::sync::Arc::clone(workers);
    let persistence = engine.persistence.clone();
    let log = engine.log.clone();
    let locks = engine.interview_locks_handle();
    let bg_reqs = engine.bg_enrich_requests_handle();
    let interview_id = session.id.clone();
    let name = session.name.clone();
    let objective = session.objective.clone();
    let expected_gen = cl.plan_generation;
    let known_reqs = cl.requirements.clone();
    let tech_decisions = cl.technical_decisions.clone();
    let rem_slots = cl.pending_slot_hints.clone();
    let asked_ids: Vec<String> = cl.questions.iter().map(|q| q.id.clone()).collect();
    let asked_prompts: Vec<String> = cl.questions.iter().map(|q| q.prompt.clone()).collect();

    tokio::spawn(async move {
        let started = Instant::now();
        let Ok((req_id, mut stream_rx, resp_fut)) = w
            .start_streaming(
                WorkerPoolRole::Ai,
                "workflow.ai_interview",
                json!({
                    "mode": "background_enrich",
                    "name": name,
                    "objective": objective,
                    "known_requirements": known_reqs,
                    "technical_decisions": tech_decisions,
                    "remaining_slots": rem_slots,
                    "already_asked_ids": asked_ids,
                    "already_asked_prompts": asked_prompts,
                }),
                Duration::from_secs(30),
            )
            .await
        else {
            return;
        };

        {
            let mut map = bg_reqs.lock().await;
            map.insert(interview_id.clone(), req_id.clone());
        }
        let drain_handle = tokio::spawn(async move {
            while stream_rx.recv().await.is_some() {}
        });

        let rpc_res = resp_fut.await;
        let _ = drain_handle.await;
        {
            let mut map = bg_reqs.lock().await;
            if map.get(&interview_id).map(String::as_str) == Some(req_id.as_str()) {
                map.remove(&interview_id);
            }
        }

        let Ok(enrich) = rpc_res else {
            return;
        };
        if enrich.get("status").and_then(Value::as_str) == Some("cancelled") {
            return;
        }

        let iv_lock = WorkflowEngine::acquire_interview_lock_from(&locks, &interview_id).await;
        let _guard = iv_lock.lock().await;
        if let Ok(Some(mut latest)) = persistence.get_interview(&interview_id).await {
            let mut latest_cl = ClarificationState::ensure_hydrated_from_session(&mut latest);
            if merge_background_enrichment(&mut latest, &mut latest_cl, expected_gen, &enrich) {
                latest.clarification_state = Some(latest_cl);
                let _ = persistence.save_interview(&latest).await;
                log.log_event(
                    "workflow.ai_interview_bg_enrich_ok",
                    json!({
                        "interview_id": interview_id,
                        "elapsed_ms": started.elapsed().as_millis() as u64,
                    }),
                );
            }
        }
    });
}

async fn call_ai_interview_incremental(
    engine: &WorkflowEngine,
    session: &InterviewSessionRecord,
    state: &ClarificationState,
    active_question_id: &str,
    user_answer: &Value,
    reason: &str,
) -> Result<(Value, usize, u64), AppError> {
    let started = Instant::now();
    let workers = match engine.workers.as_ref() {
        Some(w) => w,
        None => {
            return Err(map_wf_err(
                "WORKFLOW_WORKER_UNAVAILABLE",
                "Worker AI indisponível para esclarecimento incremental.",
            ));
        }
    };

    let already_asked_ids: Vec<&str> = state.questions.iter().map(|q| q.id.as_str()).collect();
    let already_asked_prompts: Vec<&str> = state.questions.iter().map(|q| q.prompt.as_str()).collect();

    let payload = json!({
        "mode": "delta_compact",
        "name": session.name,
        "objective": session.objective,
        "active_question_id": active_question_id,
        "active_question": session.current_question,
        "user_answer": user_answer,
        "reason": reason,
        "known_requirements": state.requirements,
        "already_asked_ids": already_asked_ids,
        "already_asked_prompts": already_asked_prompts,
    });
    let ctx_bytes = serde_json::to_vec(&payload).map(|b| b.len()).unwrap_or(0);

    engine.log.log_event(
        "workflow.ai_interview_rpc_started",
        json!({
            "interview_id": session.id,
            "mode": "delta_compact",
            "reason": reason,
            "active_question_id": active_question_id,
            "incremental_context_size": ctx_bytes,
        }),
    );

    match workers
        .call(
            WorkerPoolRole::Ai,
            "workflow.ai_interview",
            payload,
            Duration::from_secs(35),
        )
        .await
    {
        Ok(res) => {
            let rpc_ms = started.elapsed().as_millis() as u64;
            engine.log.log_event(
                "workflow.ai_interview_rpc_ok",
                json!({
                    "interview_id": session.id,
                    "mode": "delta_compact",
                    "ai_status": res.get("status").and_then(Value::as_str).unwrap_or("unknown"),
                    "elapsed_ms": rpc_ms,
                }),
            );
            Ok((res, ctx_bytes, rpc_ms))
        }
        Err(err) => {
            engine.log.log_event(
                "workflow.ai_interview_rpc_failed",
                json!({
                    "interview_id": session.id,
                    "mode": "delta_compact",
                    "error": err.to_string(),
                    "elapsed_ms": started.elapsed().as_millis() as u64,
                }),
            );
            Err(map_wf_err("WORKFLOW_AI_INTERVIEW_FAILED", err.to_string()))
        }
    }
}

async fn build_node_library_context(engine: &WorkflowEngine) -> Vec<Value> {
    let custom = engine.persistence.list_custom_node_types().await.unwrap_or_default();
    let mut items: Vec<Value> = engine
        .registry
        .builtin_contracts()
        .into_iter()
        .chain(custom)
        .map(|c| {
            let param_options: serde_json::Map<String, Value> = c
                .params
                .iter()
                .filter(|p| !p.options.is_empty())
                .map(|p| (p.key.clone(), json!(p.options)))
                .collect();
            json!({
                "type_id": c.type_id,
                "name": c.name,
                "category": c.category,
                "description": c.description,
                "output_ports": c.output_ports.iter().map(|p| &p.name).collect::<Vec<_>>(),
                "required_params": c.params.iter().filter(|p| p.required).map(|p| &p.key).collect::<Vec<_>>(),
                "param_keys": c.params.iter().map(|p| &p.key).collect::<Vec<_>>(),
                "param_options": Value::Object(param_options),
            })
        })
        .collect();
    items.sort_by(|a, b| a["type_id"].as_str().cmp(&b["type_id"].as_str()));
    items
}

#[allow(clippy::too_many_arguments)]
async fn request_ai_modify_preview_pass(
    workers: &crate::workers::supervisor::WorkerSupervisor,
    workflow_name: &str,
    workflow_description: &str,
    instruction: &str,
    current_def: &WorkflowDefinition,
    library: &[Value],
    repo_ctx: &Value,
    registry: &crate::workflows::registry::NodeRegistry,
    custom: &[NodeTypeContract],
    project_root: &PathBuf,
    prior_invalid: Option<&WorkflowDiffPreview>,
) -> Result<WorkflowDiffPreview, AppError> {
    let mut rpc_payload = json!({
        "workflow_name": workflow_name,
        "workflow_description": workflow_description,
        "instruction": instruction,
        "current_definition": current_def,
        "node_library": library,
        "repo_context": repo_ctx,
    });
    if let Some(prev) = prior_invalid {
        if let Some(obj) = rpc_payload.as_object_mut() {
            obj.insert(
                "previous_proposed_definition".to_string(),
                serde_json::to_value(&prev.proposed_definition).unwrap_or(Value::Null),
            );
            obj.insert(
                "validation_feedback".to_string(),
                serde_json::to_value(&prev.validation.errors).unwrap_or_else(|_| json!([])),
            );
        }
    }

    let ai_res = workers
        .call(
            WorkerPoolRole::Ai,
            "workflow.ai_modify",
            rpc_payload,
            Duration::from_secs(160),
        )
        .await
        .map_err(|e| map_wf_err("WORKFLOW_AI_MODIFY_FAILED", e.to_string()))?;

    let mut proposed_def: WorkflowDefinition = serde_json::from_value(
        ai_res
            .get("proposed_definition")
            .cloned()
            .ok_or_else(|| {
                map_wf_err(
                    "WORKFLOW_AI_INVALID_OUTPUT",
                    "IA não devolveu `proposed_definition`.",
                )
            })?,
    )
    .map_err(|e| map_wf_err("WORKFLOW_AI_INVALID_DEF", e.to_string()))?;
    auto_layout_definition(&mut proposed_def);

    let change_summary = ai_res
        .get("change_summary")
        .and_then(Value::as_str)
        .unwrap_or("Proposta de alteração ao Workflow")
        .to_string();
    let rationale = ai_res
        .get("rationale")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();

    Ok(compute_workflow_diff_with_project(
        current_def,
        &proposed_def,
        change_summary,
        rationale,
        registry,
        custom,
        Some(project_root.as_path()),
    ))
}

fn gather_safe_repo_context(project_root: &PathBuf) -> Value {
    let ws = project_root.join("workspace").join("projects");
    let mut projects = Vec::new();
    if let Ok(rd) = std::fs::read_dir(ws) {
        for entry in rd.flatten().take(20) {
            if entry.path().is_dir() {
                projects.push(entry.file_name().to_string_lossy().into_owned());
            }
        }
    }
    let obsidian_read_only = matches!(
        ensure_vault_writable_for_project(project_root, "workflow_ai_context"),
        Err(ref err) if err.code == VAULT_READ_ONLY_CODE
    );
    let has_obsidian = obsidian_read_only || project_root.join("obsidian_vault").is_dir();
    let obsidian_allowed_operations = if obsidian_read_only {
        json!(["search", "read"])
    } else {
        json!(["search", "read", "create_note", "append"])
    };
    json!({
        "available_projects": projects,
        "has_obsidian_vault": has_obsidian,
        "obsidian_vault_read_only": obsidian_read_only,
        "obsidian_allowed_operations": obsidian_allowed_operations,
        "available_agents": ["alex", "clara", "devon", "quinn"],
        "github_rest_available": true,
    })
}

fn req_str(val: &Value, key: &str) -> Result<String, AppError> {
    val.get(key)
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(String::from)
        .ok_or_else(|| map_wf_err("WORKFLOW_INVALID_PARAM", format!("Campo obrigatório `{key}` em falta.")))
}

fn cancelled_generate_result(
    tracker: &WorkflowGenerateProgressTracker,
    stage: GenerationStage,
    reason: &str,
    request_id: &str,
) -> WorkflowGenerateResult {
    tracker.emit_stage(
        stage,
        "cancelled",
        "indeterminate",
        None,
        None,
        "Geração do workflow cancelada pelo utilizador.",
        None,
    );
    WorkflowGenerateResult::Cancelled {
        stage: stage.as_str(),
        reason: reason.to_string(),
        events: vec![json!({
            "type": "workflow_ai_generate_cancelled",
            "request_id": request_id,
            "stage": stage.as_str(),
            "reason": reason,
            "cancelled": true,
        })],
    }
}

async fn dispatch_is_cancelled(
    dispatch: &ActiveDispatch,
    cancel_rx: &tokio::sync::watch::Receiver<bool>,
) -> bool {
    if *cancel_rx.borrow() {
        return true;
    }
    matches!(*dispatch.lifecycle.lock().await, DispatchLifecycleState::Cancelling)
}

/// Executes staged, cooperatively-cancellable atomic workflow generation across the 4 Tier A phases:
/// 1) context_prep -> 2) ai_inference -> 3) layout_and_validation -> 4) persistence.
pub async fn execute_workflow_generate_with_lifecycle(
    engine: &WorkflowEngine,
    message: &Value,
    mut opts: WorkflowGenerateExecutionOptions,
) -> Result<WorkflowGenerateResult, AppError> {
    let total_t0 = Instant::now();
    let tracker = Arc::new(WorkflowGenerateProgressTracker::new(
        opts.request_id.clone(),
        opts.on_progress.clone(),
    ));

    let emit_stage_fail = |stage: GenerationStage, err: AppError| -> AppError {
        tracker.emit_stage(
            stage,
            "failed",
            "indeterminate",
            None,
            None,
            &err.message,
            Some(json!({ "error_code": err.code })),
        );
        err
    };

    if dispatch_is_cancelled(&opts.dispatch, &opts.cancel_rx).await {
        let rsn = opts
            .dispatch
            .cancellation_reason()
            .await
            .unwrap_or_else(|| "user_cancelled".to_string());
        return Ok(cancelled_generate_result(
            &tracker,
            GenerationStage::ContextPrep,
            &rsn,
            &opts.request_id,
        ));
    }

    // ── STAGE 1: Context Preparation ──────────────────────────────────────────
    tracker.emit_stage(
        GenerationStage::ContextPrep,
        "active",
        "indeterminate",
        None,
        None,
        "A preparar entrevista, biblioteca de nós e contexto do projeto...",
        None,
    );

    let interview_id = message.get("interview_id").and_then(Value::as_str);
    let ctx_t0 = Instant::now();
    let (name, description, history, spec, workflow_id_opt) = if let Some(iid) = interview_id {
        let s = match engine.persistence.get_interview(iid).await {
            Ok(Some(found)) => found,
            Ok(None) => {
                return Err(emit_stage_fail(
                    GenerationStage::ContextPrep,
                    map_wf_err("WORKFLOW_INTERVIEW_NOT_FOUND", "Entrevista não encontrada."),
                ));
            }
            Err(e) => {
                return Err(emit_stage_fail(
                    GenerationStage::ContextPrep,
                    map_wf_err("WORKFLOW_INTERVIEW_GET_FAILED", e),
                ));
            }
        };
        (s.name, s.objective, s.history, s.spec, s.workflow_id)
    } else {
        let name = match req_str(message, "name") {
            Ok(v) => v,
            Err(e) => return Err(emit_stage_fail(GenerationStage::ContextPrep, e)),
        };
        let desc = match req_str(message, "description") {
            Ok(v) => v,
            Err(e) => return Err(emit_stage_fail(GenerationStage::ContextPrep, e)),
        };
        (
            name,
            desc,
            message
                .get("history")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default(),
            message.get("spec").cloned(),
            message
                .get("workflow_id")
                .and_then(Value::as_str)
                .map(String::from),
        )
    };

    if dispatch_is_cancelled(&opts.dispatch, &opts.cancel_rx).await {
        let rsn = opts
            .dispatch
            .cancellation_reason()
            .await
            .unwrap_or_else(|| "user_cancelled".to_string());
        return Ok(cancelled_generate_result(
            &tracker,
            GenerationStage::ContextPrep,
            &rsn,
            &opts.request_id,
        ));
    }

    let workers = match engine.workers.as_ref() {
        Some(w) => w,
        None => {
            return Err(emit_stage_fail(
                GenerationStage::ContextPrep,
                map_wf_err("WORKFLOW_WORKER_UNAVAILABLE", "Worker AI indisponível."),
            ));
        }
    };
    if let Some(iid) = interview_id {
        engine
            .cancel_background_enrichment(iid, "superseded_by_generate")
            .await;
    }
    let library = build_node_library_context(engine).await;
    let repo_ctx = gather_safe_repo_context(&engine.project_root);
    let context_build_ms = ctx_t0.elapsed().as_secs_f64() * 1000.0;

    if dispatch_is_cancelled(&opts.dispatch, &opts.cancel_rx).await {
        let rsn = opts
            .dispatch
            .cancellation_reason()
            .await
            .unwrap_or_else(|| "user_cancelled".to_string());
        return Ok(cancelled_generate_result(
            &tracker,
            GenerationStage::ContextPrep,
            &rsn,
            &opts.request_id,
        ));
    }

    tracker.emit_stage(
        GenerationStage::ContextPrep,
        "completed",
        "quantifiable",
        Some(library.len() as u64),
        Some(library.len() as u64),
        "Contexto e catálogo de nós preparados.",
        Some(json!({ "node_library_count": library.len() })),
    );

    // ── STAGE 2: AI Inference (Worker Python + Ollama Streaming) ─────────────
    tracker.emit_stage(
        GenerationStage::AiInference,
        "active",
        "indeterminate",
        None,
        None,
        "A iniciar inferência no worker IA (qwen3.5:9b)...",
        Some(json!({ "quantifiable": false, "nodes_detected": 0 })),
    );

    let rpc_t0 = Instant::now();
    let (worker_req_id, mut stream_rx, mut response_fut) = match workers
        .start_streaming(
            WorkerPoolRole::Ai,
            "workflow.ai_generate",
            json!({
                "name": name,
                "objective": description,
                "history": history,
                "spec": spec,
                "node_library": library,
                "repo_context": repo_ctx,
            }),
            Duration::from_secs(160),
        )
        .await
    {
        Ok(tuple) => tuple,
        Err(err) => {
            return Err(emit_stage_fail(
                GenerationStage::AiInference,
                map_wf_err("WORKFLOW_AI_GENERATE_FAILED", err.to_string()),
            ));
        }
    };

    opts.dispatch.set_worker_request(Some(worker_req_id.clone())).await;

    // Close the micro-race if cancellation arrived while start_streaming registered the call.
    if dispatch_is_cancelled(&opts.dispatch, &opts.cancel_rx).await {
        let rsn = opts
            .dispatch
            .cancellation_reason()
            .await
            .unwrap_or_else(|| "user_cancelled".to_string());
        let _ = workers
            .cancel_task(WorkerPoolRole::Ai, &worker_req_id, &rsn)
            .await;
        let _ = tokio::time::timeout(Duration::from_secs(2), &mut response_fut).await;
        opts.dispatch.set_worker_request(None).await;
        return Ok(cancelled_generate_result(
            &tracker,
            GenerationStage::AiInference,
            &rsn,
            &opts.request_id,
        ));
    }

    let tracker_for_stream = Arc::clone(&tracker);
    let mut stream_forward_handle = tokio::spawn(async move {
        while let Some(item) = stream_rx.recv().await {
            if let WorkerStreamEvent::Progress {
                message,
                metadata,
                ..
            } = item
            {
                let msg = if message.trim().is_empty() {
                    "Modelo a gerar a estrutura do workflow..."
                } else {
                    message.as_str()
                };
                tracker_for_stream.emit_stage(
                    GenerationStage::AiInference,
                    "active",
                    "indeterminate",
                    None,
                    None,
                    msg,
                    metadata,
                );
            }
        }
    });

    let rpc_res = tokio::select! {
        biased;
        _ = opts.cancel_rx.changed(), if !*opts.cancel_rx.borrow() => {
            let rsn = opts
                .dispatch
                .cancellation_reason()
                .await
                .unwrap_or_else(|| "user_cancelled".to_string());
            let _ = workers
                .cancel_task(WorkerPoolRole::Ai, &worker_req_id, &rsn)
                .await;
            let _ = tokio::time::timeout(Duration::from_secs(2), &mut response_fut).await;
            opts.dispatch.set_worker_request(None).await;
            stream_forward_handle.abort();
            let _ = stream_forward_handle.await;
            return Ok(cancelled_generate_result(
                &tracker,
                GenerationStage::AiInference,
                &rsn,
                &opts.request_id,
            ));
        }
        res = &mut response_fut => res,
    };

    opts.dispatch.set_worker_request(None).await;
    let _ = tokio::time::timeout(Duration::from_millis(250), &mut stream_forward_handle).await;

    if dispatch_is_cancelled(&opts.dispatch, &opts.cancel_rx).await {
        let rsn = opts
            .dispatch
            .cancellation_reason()
            .await
            .unwrap_or_else(|| "user_cancelled".to_string());
        return Ok(cancelled_generate_result(
            &tracker,
            GenerationStage::AiInference,
            &rsn,
            &opts.request_id,
        ));
    }

    let ai_res = match rpc_res {
        Ok(val) => {
            if val.get("status").and_then(Value::as_str) == Some("cancelled") {
                return Ok(cancelled_generate_result(
                    &tracker,
                    GenerationStage::AiInference,
                    "worker_cancelled",
                    &opts.request_id,
                ));
            }
            val
        }
        Err(RpcCallError::Remote(ref r)) if r.code == -32000 => {
            return Ok(cancelled_generate_result(
                &tracker,
                GenerationStage::AiInference,
                &r.message,
                &opts.request_id,
            ));
        }
        Err(e) => {
            return Err(emit_stage_fail(
                GenerationStage::AiInference,
                map_wf_err("WORKFLOW_AI_GENERATE_FAILED", e.to_string()),
            ));
        }
    };
    let worker_rpc_ms = rpc_t0.elapsed().as_secs_f64() * 1000.0;

    let parse_t0 = Instant::now();
    let ai_telemetry = ai_res.get("_telemetry").cloned().unwrap_or(Value::Null);
    let raw_def = match ai_res.get("definition").cloned() {
        Some(v) => v,
        None => {
            return Err(emit_stage_fail(
                GenerationStage::AiInference,
                map_wf_err("WORKFLOW_AI_INVALID_OUTPUT", "IA não devolveu `definition`."),
            ));
        }
    };
    let mut def: WorkflowDefinition = match serde_json::from_value(raw_def) {
        Ok(d) => d,
        Err(e) => {
            return Err(emit_stage_fail(
                GenerationStage::AiInference,
                map_wf_err("WORKFLOW_AI_INVALID_DEF", e.to_string()),
            ));
        }
    };
    let parse_ms = parse_t0.elapsed().as_secs_f64() * 1000.0;
    let node_count = def.nodes.len() as u64;

    tracker.emit_stage(
        GenerationStage::AiInference,
        "completed",
        "quantifiable",
        Some(node_count),
        Some(node_count.max(1)),
        &format!("Definição gerada com {node_count} nó(s)."),
        Some(json!({ "nodes_detected": node_count })),
    );

    // ── STAGE 3: Auto-Layout & Full Graph Validation (SSRF, Ports, Gate) ────
    if dispatch_is_cancelled(&opts.dispatch, &opts.cancel_rx).await {
        let rsn = opts
            .dispatch
            .cancellation_reason()
            .await
            .unwrap_or_else(|| "user_cancelled".to_string());
        return Ok(cancelled_generate_result(
            &tracker,
            GenerationStage::LayoutAndValidation,
            &rsn,
            &opts.request_id,
        ));
    }

    tracker.emit_stage(
        GenerationStage::LayoutAndValidation,
        "active",
        if node_count > 0 { "quantifiable" } else { "indeterminate" },
        if node_count > 0 { Some(0) } else { None },
        if node_count > 0 { Some(node_count) } else { None },
        "A calcular disposição visual e validar portas, SSRF e aprovações...",
        None,
    );

    let layout_t0 = Instant::now();
    auto_layout_definition(&mut def);
    let layout_ms = layout_t0.elapsed().as_secs_f64() * 1000.0;

    let val_t0 = Instant::now();
    let custom = engine.persistence.list_custom_node_types().await.unwrap_or_default();
    let validation = validate_definition_with_project(
        &def,
        &engine.registry,
        &custom,
        Some(&engine.project_root),
    );
    let validation_ms = val_t0.elapsed().as_secs_f64() * 1000.0;
    let summary = ai_res
        .get("summary")
        .and_then(Value::as_str)
        .unwrap_or("Workflow gerado pelo JARVIS")
        .to_string();

    if dispatch_is_cancelled(&opts.dispatch, &opts.cancel_rx).await {
        let rsn = opts
            .dispatch
            .cancellation_reason()
            .await
            .unwrap_or_else(|| "user_cancelled".to_string());
        return Ok(cancelled_generate_result(
            &tracker,
            GenerationStage::LayoutAndValidation,
            &rsn,
            &opts.request_id,
        ));
    }

    tracker.emit_stage(
        GenerationStage::LayoutAndValidation,
        "completed",
        if node_count > 0 { "quantifiable" } else { "indeterminate" },
        if node_count > 0 { Some(node_count) } else { None },
        if node_count > 0 { Some(node_count) } else { None },
        if validation.valid {
            "Layout e validação concluídos sem erros críticos."
        } else {
            "Layout e validação concluídos com avisos/erros de configuração."
        },
        Some(json!({
            "valid": validation.valid,
            "error_count": validation.errors.len(),
            "warning_count": validation.warnings.len(),
        })),
    );

    if let Some(ref hook) = opts.before_commit_hook {
        hook().await;
    }

    // ── STAGE 4: Atomic Commit Gate & SQLite Persistence ──────────────────────
    {
        let mut lifecycle_guard = opts.dispatch.lifecycle.lock().await;
        if *lifecycle_guard == DispatchLifecycleState::Cancelling || *opts.cancel_rx.borrow() {
            drop(lifecycle_guard);
            let rsn = opts
                .dispatch
                .cancellation_reason()
                .await
                .unwrap_or_else(|| "user_cancelled".to_string());
            return Ok(cancelled_generate_result(
                &tracker,
                GenerationStage::Persistence,
                &rsn,
                &opts.request_id,
            ));
        }
        *lifecycle_guard = DispatchLifecycleState::Committing;
    }

    tracker.emit_stage(
        GenerationStage::Persistence,
        "active",
        "indeterminate",
        None,
        None,
        "A guardar workflow validado em SQLite...",
        None,
    );

    let db_t0 = Instant::now();
    let detail = if let Some(wf_id) = workflow_id_opt {
        if let Err(e) = engine
            .persistence
            .save_new_version(&wf_id, def, validation.clone(), summary, "jarvis_ai".into(), false)
            .await
        {
            return Err(emit_stage_fail(
                GenerationStage::Persistence,
                map_wf_err("WORKFLOW_SAVE_FAILED", e),
            ));
        }
        match engine.persistence.get_workflow_detail(&wf_id).await {
            Ok(Some(d)) => d,
            Ok(None) => {
                return Err(emit_stage_fail(
                    GenerationStage::Persistence,
                    map_wf_err("WORKFLOW_NOT_FOUND", "Workflow não encontrado."),
                ));
            }
            Err(e) => {
                return Err(emit_stage_fail(
                    GenerationStage::Persistence,
                    map_wf_err("WORKFLOW_GET_FAILED", e),
                ));
            }
        }
    } else {
        match engine
            .persistence
            .create_workflow(
                name,
                description,
                Some(def),
                Some(validation.clone()),
                "jarvis_ai".into(),
            )
            .await
        {
            Ok(d) => d,
            Err(e) => {
                return Err(emit_stage_fail(
                    GenerationStage::Persistence,
                    map_wf_err("WORKFLOW_CREATE_FAILED", e),
                ));
            }
        }
    };

    if let Some(iid) = interview_id {
        if let Ok(Some(mut sess)) = engine.persistence.get_interview(iid).await {
            sess.workflow_id = Some(detail.workflow.id.clone());
            sess.status = "completed".to_string();
            sess.updated_at = now_iso();
            let _ = engine.persistence.save_interview(&sess).await;
        }
    }

    {
        let mut lifecycle_guard = opts.dispatch.lifecycle.lock().await;
        *lifecycle_guard = DispatchLifecycleState::Completed;
    }

    let persistence_ms = db_t0.elapsed().as_secs_f64() * 1000.0;
    let total_rust_ms = total_t0.elapsed().as_secs_f64() * 1000.0;
    let telemetry = json!({
        "context_build_ms": (context_build_ms * 100.0).round() / 100.0,
        "worker_rpc_ms": (worker_rpc_ms * 100.0).round() / 100.0,
        "parse_ms": (parse_ms * 100.0).round() / 100.0,
        "layout_ms": (layout_ms * 100.0).round() / 100.0,
        "validation_ms": (validation_ms * 100.0).round() / 100.0,
        "persistence_ms": (persistence_ms * 100.0).round() / 100.0,
        "total_rust_ms": (total_rust_ms * 100.0).round() / 100.0,
        "ai": ai_telemetry,
    });
    eprintln!("[WorkflowEngine] workflow_ai_generate_perf telemetry={telemetry}");

    tracker.emit_stage(
        GenerationStage::Persistence,
        "completed",
        "quantifiable",
        Some(1),
        Some(1),
        "Workflow gravado e pronto no Studio.",
        None,
    );

    Ok(WorkflowGenerateResult::Completed(vec![json!({
        "type": "workflow_ai_generated",
        "detail": detail,
        "validation": validation,
        "telemetry": telemetry,
    })]))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;
    use tempfile::tempdir;

    use crate::permissions::gateway::PermissionGateway;
    use crate::storage::sqlite::SqliteDatabase;

    #[tokio::test]
    async fn workflow_ai_interview_start_validates_params_and_preserves_worker_error() {
        let dir = tempdir().unwrap();
        let db = Arc::new(SqliteDatabase::open(dir.path().join("dispatch_test.db")).unwrap());
        let perms = Arc::new(PermissionGateway::new(Duration::from_secs(30)));
        let engine = WorkflowEngine::open(dir.path().to_path_buf(), db, perms, None, None);

        // Missing description -> WORKFLOW_INVALID_PARAM
        let missing_err = try_execute_workflow_fast_path(
            &engine,
            "workflow_ai_interview_start",
            &json!({ "type": "workflow_ai_interview_start", "name": "Test WF" }),
        )
        .await
        .expect_err("Missing description must fail validation");
        assert_eq!(missing_err.code, "WORKFLOW_INVALID_PARAM");
        assert!(missing_err.message.contains("description"));

        // Valid params without AI worker -> WORKFLOW_WORKER_UNAVAILABLE
        let worker_err = try_execute_workflow_fast_path(
            &engine,
            "workflow_ai_interview_start",
            &json!({
                "type": "workflow_ai_interview_start",
                "name": "Test WF",
                "description": "Resumo diário de notícias",
            }),
        )
        .await
        .expect_err("Missing AI worker must return explicit AppError");
        assert_eq!(worker_err.code, "WORKFLOW_WORKER_UNAVAILABLE");
    }

    #[tokio::test]
    async fn workflow_ai_interview_start_roundtrips_worker_success_and_error_over_stdio_rpc() {
        use crate::workers::supervisor::{WorkerSupervisor, WorkerSupervisorConfig};

        let dir = tempdir().unwrap();
        let ws_root = dir.path().join("ws");
        let stub_res = dir.path().join("res");
        let workers_dir = stub_res.join("workers");
        std::fs::create_dir_all(&ws_root).unwrap();
        std::fs::create_dir_all(&workers_dir).unwrap();

        let stub_worker = r#"import json, os, sys
sys.stdout.write(json.dumps({
    "jsonrpc": "2.0",
    "method": "worker.ready",
    "params": {
        "worker_type": "ai",
        "pid": os.getpid(),
        "version": "1.0.0",
        "capabilities": ["workflow.ai_interview"]
    }
}) + "\n")
sys.stdout.flush()

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}
    if method == "system.ping":
        pong = {
            "jsonrpc": "2.0",
            "method": "system.pong",
            "params": {
                "sequence": int(params.get("sequence") or 0),
                "rss_memory_mb": 16.0,
                "active_tasks": 0,
            },
        }
        sys.stdout.write(json.dumps(pong) + "\n")
        sys.stdout.flush()
        continue
    if req_id is None:
        continue
    if method == "worker.init":
        resp = {"jsonrpc": "2.0", "id": req_id, "result": {"role": "ai", "ready": True, "pid": os.getpid()}}
    elif method == "worker.shutdown":
        resp = {"jsonrpc": "2.0", "id": req_id, "result": {"closing": True}}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
        break
    elif method == "workflow.ai_interview":
        objective = str(params.get("objective") or "")
        if "FAIL_SYNTHETIC" in objective:
            resp = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": "Synthetic worker error: model unavailable"}}
        else:
            resp = {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "status": "needs_info",
                    "question": {"id": "q1", "prompt": "Qual é o canal de saída?", "kind": "text", "required": True},
                    "intent_spec": None
                }
            }
    else:
        resp = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown method {method}"}}
    sys.stdout.write(json.dumps(resp) + "\n")
    sys.stdout.flush()
"#;
        std::fs::write(workers_dir.join("worker_boot.py"), stub_worker).unwrap();

        let repo_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .expect("repo root")
            .to_path_buf();
        let venv_py = repo_root.join("venv").join("Scripts").join("python.exe");
        let py_bin = if venv_py.is_file() {
            venv_py
        } else {
            PathBuf::from("python")
        };

        let mut sup_cfg =
            WorkerSupervisorConfig::for_workspace(ws_root.clone()).with_resource_root(stub_res);
        sup_cfg.python_executable = Some(py_bin);
        sup_cfg.ready_timeout = Duration::from_secs(10);
        let workers = Arc::new(WorkerSupervisor::new(sup_cfg));

        let db = Arc::new(SqliteDatabase::open(ws_root.join("dispatch_rpc.db")).unwrap());
        let perms = Arc::new(PermissionGateway::new(Duration::from_secs(30)));
        let engine = WorkflowEngine::open(
            ws_root.clone(),
            db,
            perms,
            Some(Arc::clone(&workers)),
            None,
        );

        let ok_events = try_execute_workflow_fast_path(
            &engine,
            "workflow_ai_interview_start",
            &json!({
                "type": "workflow_ai_interview_start",
                "name": "Monitor PRs",
                "description": "Verificar pull requests diários",
            }),
        )
        .await
        .expect("interview start should succeed over stdio RPC")
        .expect("fast path should handle workflow_ai_interview_start");

        assert_eq!(ok_events.len(), 1);
        assert_eq!(ok_events[0]["type"], "workflow_ai_interview_state");
        assert_eq!(ok_events[0]["interview"]["status"], "in_progress");
        assert_eq!(ok_events[0]["interview"]["current_question"]["id"], "q1");

        let rpc_err = try_execute_workflow_fast_path(
            &engine,
            "workflow_ai_interview_start",
            &json!({
                "type": "workflow_ai_interview_start",
                "name": "Fail WF",
                "description": "FAIL_SYNTHETIC trigger",
            }),
        )
        .await
        .expect_err("worker RPC error must return AppError instead of succeeding");
        assert_eq!(rpc_err.code, "WORKFLOW_AI_INTERVIEW_FAILED");
        assert!(
            rpc_err.message.contains("Synthetic worker error: model unavailable"),
            "Expected underlying RPC error message preserved, got: {}",
            rpc_err.message
        );

        let log_contents = std::fs::read_to_string(ws_root.join("logs").join("runtime.log"))
            .expect("workflow dispatch diagnostics must be written to runtime.log");
        assert!(log_contents.contains("workflow.ipc_dispatch_started"));
        assert!(log_contents.contains("workflow.ai_interview_rpc_ok"));
        assert!(log_contents.contains("workflow.ai_interview_rpc_failed"));
        assert!(log_contents.contains("workflow_ai_interview_start"));

        workers.shutdown_all().await;
    }

    #[tokio::test]
    async fn workflow_crud_validation_execution_and_persistence_survive_restart() {
        let dir = tempdir().unwrap();
        let db_path = dir.path().join("wf_persist_test.db");

        let workflow_id = {
            let db = Arc::new(SqliteDatabase::open(&db_path).unwrap());
            let perms = Arc::new(PermissionGateway::new(Duration::from_secs(30)));
            let engine = WorkflowEngine::open(dir.path().to_path_buf(), db, perms, None, None);

            let created = try_execute_workflow_fast_path(
                &engine,
                "workflow_create",
                &json!({
                    "type": "workflow_create",
                    "name": "PipelinePersistido",
                    "description": "Fluxo simples de teste E2E",
                    "definition": {
                        "nodes": [
                            {
                                "node_key": "trig_1",
                                "node_type": "trigger.manual",
                                "category": "trigger",
                                "label": "Manual",
                                "config": {},
                                "pos_x": 0.0,
                                "pos_y": 0.0
                            },
                            {
                                "node_key": "t_1",
                                "node_type": "data.transform",
                                "category": "data",
                                "label": "Formatar",
                                "config": {"mapping": {"ok": true, "src": "{{trigger.item}}"}},
                                "pos_x": 240.0,
                                "pos_y": 0.0
                            }
                        ],
                        "edges": [
                            {
                                "source_node_key": "trig_1",
                                "source_port": "out",
                                "target_node_key": "t_1",
                                "target_port": "in"
                            }
                        ],
                        "variables": {}
                    }
                }),
            )
            .await
            .unwrap()
            .unwrap();
            assert_eq!(created[0]["type"], "workflow_created");
            let wf_id = created[0]["detail"]["workflow"]["id"]
                .as_str()
                .unwrap()
                .to_string();

            let def_val = created[0]["detail"]["current_version"]["definition"].clone();
            let validated = try_execute_workflow_fast_path(
                &engine,
                "workflow_validate",
                &json!({ "type": "workflow_validate", "definition": def_val }),
            )
            .await
            .unwrap()
            .unwrap();
            assert_eq!(validated[0]["type"], "workflow_validation_result");
            assert_eq!(validated[0]["validation"]["valid"], true);

            let run_started = try_execute_workflow_fast_path(
                &engine,
                "workflow_run_start",
                &json!({
                    "type": "workflow_run_start",
                    "workflow_id": &wf_id,
                    "mode": "test",
                    "payload": { "item": "ok" }
                }),
            )
            .await
            .unwrap()
            .unwrap();
            assert_eq!(run_started[0]["type"], "workflow_run_started");
            wf_id
        };

        // Reopen fresh SQLite handle and confirm workflow survived restart
        let db2 = Arc::new(SqliteDatabase::open(&db_path).unwrap());
        let perms2 = Arc::new(PermissionGateway::new(Duration::from_secs(30)));
        let engine2 = WorkflowEngine::open(dir.path().to_path_buf(), db2, perms2, None, None);

        let listed = try_execute_workflow_fast_path(
            &engine2,
            "workflow_list",
            &json!({ "type": "workflow_list" }),
        )
        .await
        .unwrap()
        .unwrap();
        let workflows = listed[0]["workflows"].as_array().unwrap();
        assert!(workflows.iter().any(|w| w["id"] == workflow_id && w["name"] == "PipelinePersistido"));
    }

    #[tokio::test]
    async fn scenarios_1_to_8_end_to_end_ipc_stdio_worker_concurrency_and_restart_persistence() {
        use crate::workers::supervisor::{WorkerSupervisor, WorkerSupervisorConfig};

        let dir = tempdir().unwrap();
        let ws_root = dir.path().join("ws_e2e");
        let stub_res = dir.path().join("res_e2e");
        let workers_dir = stub_res.join("workers");
        std::fs::create_dir_all(&ws_root).unwrap();
        std::fs::create_dir_all(&workers_dir).unwrap();

        let call_log_path = dir.path().join("rpc_calls.jsonl");
        let call_log_esc = call_log_path.to_string_lossy().replace('\\', "\\\\");

        let stub_worker = format!(
            r#"import json, os, sys
CALL_LOG = "{call_log_esc}"
sys.stdout.write(json.dumps({{
    "jsonrpc": "2.0",
    "method": "worker.ready",
    "params": {{
        "worker_type": "ai",
        "pid": os.getpid(),
        "version": "1.0.0",
        "capabilities": ["workflow.ai_interview"]
    }}
}}) + "\n")
sys.stdout.flush()

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {{}}
    if method == "system.ping":
        sys.stdout.write(json.dumps({{
            "jsonrpc": "2.0",
            "method": "system.pong",
            "params": {{"sequence": int(params.get("sequence") or 0), "rss_memory_mb": 16.0, "active_tasks": 0}}
        }}) + "\n")
        sys.stdout.flush()
        continue
    if req_id is None:
        continue
    if method == "worker.init":
        resp = {{"jsonrpc": "2.0", "id": req_id, "result": {{"role": "ai", "ready": True, "pid": os.getpid()}}}}
    elif method == "worker.shutdown":
        sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{"closing": True}}}}) + "\n")
        sys.stdout.flush()
        break
    elif method == "workflow.ai_interview":
        with open(CALL_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({{"mode": params.get("mode"), "has_library": "node_library" in params}}, ensure_ascii=False) + "\n")
        mode = params.get("mode")
        if mode in ("plan", "first_question"):
            resp = {{
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {{
                    "status": "needs_info",
                    "question": {{
                        "id": "q_cli_agent",
                        "slot_key": "exec_backend",
                        "category": "functional",
                        "prompt": "Para descarregar os vídeos, queres CLI (yt-dlp) ou Agente Playwright?",
                        "field_type": "single_choice",
                        "required": True,
                        "options": [{{"value": "cli", "label": "CLI"}}, {{"value": "agent", "label": "Agente"}}]
                    }},
                    "queued_questions": [
                        {{
                            "id": "q_cli_cmd",
                            "slot_key": "cli_command",
                            "category": "functional",
                            "prompt": "Qual é o comando exato da ferramenta CLI?",
                            "field_type": "text",
                            "required": True
                        }},
                        {{
                            "id": "q_excel_path",
                            "slot_key": "input_excel_path",
                            "category": "indispensable",
                            "prompt": "Qual é o ficheiro Excel que contém os links?",
                            "field_type": "text",
                            "required": True
                        }},
                        {{
                            "id": "q_folder",
                            "slot_key": "output_folder",
                            "category": "functional",
                            "prompt": "Em que pasta queres guardar os vídeos?",
                            "field_type": "text",
                            "required": True,
                            "default_value": "Downloads/GTA6"
                        }}
                    ],
                    "technical_decisions": [],
                    "intent_spec": None
                }}
            }}
        else:
            # Incremental mode returning a forbidden repeat (which Rust MUST block!)
            resp = {{
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {{
                    "status": "needs_info",
                    "resolution_status": "answered",
                    "question": {{
                        "id": "q_excel_path",
                        "slot_key": "input_excel_path",
                        "category": "indispensable",
                        "prompt": "Qual é o ficheiro Excel que contém os links?",
                        "field_type": "text",
                        "required": True
                    }},
                    "technical_decisions": [],
                    "intent_spec": None
                }}
            }}
    else:
        resp = {{"jsonrpc": "2.0", "id": req_id, "error": {{"code": -32601, "message": f"Unknown method {{method}}"}}}}
    sys.stdout.write(json.dumps(resp) + "\n")
    sys.stdout.flush()
"#
        );
        std::fs::write(workers_dir.join("worker_boot.py"), stub_worker).unwrap();

        let repo_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .expect("repo root")
            .to_path_buf();
        let venv_py = repo_root.join("venv").join("Scripts").join("python.exe");
        let py_bin = if venv_py.is_file() {
            venv_py
        } else {
            PathBuf::from("python")
        };

        let mut sup_cfg =
            WorkerSupervisorConfig::for_workspace(ws_root.clone()).with_resource_root(stub_res);
        sup_cfg.python_executable = Some(py_bin);
        sup_cfg.ready_timeout = Duration::from_secs(10);
        let workers = Arc::new(WorkerSupervisor::new(sup_cfg));

        let db_path = ws_root.join("e2e_interview.db");
        let interview_id = {
            let db = Arc::new(SqliteDatabase::open(&db_path).unwrap());
            let perms = Arc::new(PermissionGateway::new(Duration::from_secs(30)));
            let engine = WorkflowEngine::open(
                ws_root.clone(),
                db,
                perms,
                Some(Arc::clone(&workers)),
                None,
            );

            // Start interview -> 1 compact planning RPC; technical CLI questions MUST be filtered autonomously!
            let start_ev = try_execute_workflow_fast_path(
                &engine,
                "workflow_ai_interview_start",
                &json!({
                    "type": "workflow_ai_interview_start",
                    "name": "Download GTA6",
                    "description": "Ler links de vídeos do GTA6 num ficheiro Excel e descarregar todos os vídeos",
                }),
            )
            .await
            .unwrap()
            .unwrap();
            let iv = &start_ev[0]["interview"];
            let iid = iv["id"].as_str().unwrap().to_string();
        assert_eq!(iv["status"], "in_progress");
        assert_eq!(iv["current_question"]["id"], "q_excel_path");
        assert_eq!(start_ev[0]["metrics"]["llm_call_count"], 1);
        assert!(start_ev[0].get("initial_metrics").is_some());

            // Scenario 4: Rapid concurrent duplicate answers with identical idempotency key serialize cleanly
            let msg_a = json!({
                "type": "workflow_ai_interview_answer",
                "interview_id": &iid,
                "question_id": "q_excel_path",
                "idempotency_key": "idem_concurrent_1",
                "answer": "C:\\Dados\\gta6_secret_links.xlsx",
            });
            let msg_b = msg_a.clone();
            let fut_a = try_execute_workflow_fast_path(
                &engine,
                "workflow_ai_interview_answer",
                &msg_a,
            );
            let fut_b = try_execute_workflow_fast_path(
                &engine,
                "workflow_ai_interview_answer",
                &msg_b,
            );
            let (ra, rb) = tokio::join!(fut_a, fut_b);
            let ea = ra.unwrap().unwrap();
            let eb = rb.unwrap().unwrap();
            assert_eq!(ea[0]["interview"]["history"].as_array().unwrap().len(), 1);
            assert_eq!(eb[0]["interview"]["history"].as_array().unwrap().len(), 1);
            assert_eq!(ea[0]["interview"]["current_question"]["id"], "q_folder");
            assert_eq!(ea[0]["metrics"]["llm_call_count"], 0);
            assert!(ea[0]["metrics"]["total_response_cycle_ms"].as_u64().unwrap() < 1000);
            let dup_count = [ea[0].get("duplicate_ignored"), eb[0].get("duplicate_ignored")]
                .iter()
                .filter(|v| v.and_then(Value::as_bool) == Some(true))
                .count();
            assert_eq!(dup_count, 1);

            // Scenario 5: Delegation "Não sei, escolhe tu" finishes with 0 LLM calls -> status="ready"!
            let deleg_ev = try_execute_workflow_fast_path(
                &engine,
                "workflow_ai_interview_answer",
                &json!({
                    "type": "workflow_ai_interview_answer",
                    "interview_id": &iid,
                    "question_id": "q_folder",
                    "idempotency_key": "idem_deleg_2",
                    "answer": "Não sei, escolhe tu",
                }),
            )
            .await
            .unwrap()
            .unwrap();
            assert_eq!(deleg_ev[0]["interview"]["status"], "ready");
            assert!(deleg_ev[0]["interview"]["current_question"].is_null());
            assert_eq!(deleg_ev[0]["metrics"]["llm_call_count"], 0);
            assert_eq!(deleg_ev[0]["metrics"]["resolution_path"], "deterministic_delegation");
            assert!(deleg_ev[0]["metrics"]["total_response_cycle_ms"].as_u64().unwrap() < 1000);

            iid
        };

        workers.shutdown_all().await;

        // Confirm ONLY ONE total AI worker RPC call occurred across start + 2 answers (+1 duplicate)!
        let rpc_lines: Vec<String> = std::fs::read_to_string(&call_log_path)
            .unwrap()
            .lines()
            .map(String::from)
            .collect();
        assert_eq!(rpc_lines.len(), 1, "Expected 1 total LLM call (initial plan), got: {rpc_lines:?}");

        // Scenario 7: Reopen fresh SQLite & WorkflowEngine across restart and confirm complete state + migration v3
        let db2 = Arc::new(SqliteDatabase::open(&db_path).unwrap());
        let perms2 = Arc::new(PermissionGateway::new(Duration::from_secs(30)));
        let engine2 = WorkflowEngine::open(ws_root.clone(), db2, perms2, None, None);

        let listed = try_execute_workflow_fast_path(
            &engine2,
            "workflow_ai_interview_list",
            &json!({ "type": "workflow_ai_interview_list", "limit": 5 }),
        )
        .await
        .unwrap()
        .unwrap();
        assert!(listed[0]["interviews"]
            .as_array()
            .unwrap()
            .iter()
            .any(|x| x["id"] == interview_id && x["status"] == "ready"));

        let loaded = try_execute_workflow_fast_path(
            &engine2,
            "workflow_ai_interview_get",
            &json!({ "type": "workflow_ai_interview_get", "interview_id": &interview_id }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(loaded[0]["interview"]["history"].as_array().unwrap().len(), 2);
        assert!(loaded[0]["interview"]["clarification_state"]["technical_decisions"]
            .as_array()
            .unwrap()
            .len()
            >= 2);

        // Scenario 8: Verify logs record telemetry without leaking user's raw sensitive answer text
        let logs = std::fs::read_to_string(ws_root.join("logs").join("runtime.log")).unwrap();
        assert!(logs.contains("workflow.ai_interview_step_metrics"));
        assert!(logs.contains("answer_persisted_at"));
        assert!(logs.contains("total_response_cycle_ms"));
        assert!(
            !logs.contains("gta6_secret_links.xlsx"),
            "Sensitive raw user answer MUST NEVER be logged in runtime.log"
        );
    }

    #[tokio::test]
    async fn fast_first_question_background_enrich_level2_and_level3_compact_fallback_ipc() {
        use crate::workers::supervisor::{WorkerSupervisor, WorkerSupervisorConfig};

        let dir = tempdir().unwrap();
        let ws_root = dir.path().join("ws_fast");
        let stub_res = dir.path().join("res_fast");
        let workers_dir = stub_res.join("workers");
        std::fs::create_dir_all(&ws_root).unwrap();
        std::fs::create_dir_all(&workers_dir).unwrap();

        let rpc_log = dir.path().join("fast_rpc_log.jsonl");
        let rpc_log_esc = rpc_log.to_string_lossy().replace('\\', "\\\\");

        let stub_worker = format!(
            r#"import json, os, sys, time
RPC_LOG = "{rpc_log_esc}"
sys.stdout.write(json.dumps({{
    "jsonrpc": "2.0",
    "method": "worker.ready",
    "params": {{
        "worker_type": "ai",
        "pid": os.getpid(),
        "version": "1.0.0",
        "capabilities": ["workflow.ai_interview", "workflow.warmup"]
    }}
}}) + "\n")
sys.stdout.flush()

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {{}}
    if method == "system.ping":
        sys.stdout.write(json.dumps({{
            "jsonrpc": "2.0",
            "method": "system.pong",
            "params": {{"sequence": int(params.get("sequence") or 0), "rss_memory_mb": 16.0, "active_tasks": 0}}
        }}) + "\n")
        sys.stdout.flush()
        continue
    if req_id is None:
        continue
    if method == "worker.init":
        resp = {{"jsonrpc": "2.0", "id": req_id, "result": {{"role": "ai", "ready": True, "pid": os.getpid()}}}}
    elif method == "worker.shutdown":
        sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{"closing": True}}}}) + "\n")
        sys.stdout.flush()
        break
    elif method == "workflow.warmup":
        resp = {{"jsonrpc": "2.0", "id": req_id, "result": {{"warmed": True, "elapsed_ms": 1.0}}}}
    elif method == "workflow.ai_interview":
        mode = params.get("mode")
        with open(RPC_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({{"mode": mode, "keys": sorted(list(params.keys()))}}, ensure_ascii=False) + "\n")
        if mode == "first_question":
            resp = {{
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {{
                    "status": "needs_info",
                    "question": {{
                        "id": "q_fast_1",
                        "slot_key": "input_excel_path",
                        "category": "indispensable",
                        "prompt": "Qual o caminho do ficheiro Excel com os links?",
                        "field_type": "text",
                        "options": None,
                        "placeholder": "C:\\Dados\\links.xlsx",
                        "safe_default": None
                    }},
                    "remaining_slots": ["output_folder", "trigger_mode"],
                    "technical_summary": "yt-dlp + leitura Excel nativa",
                    "intent_summary": "Descarregar vídeos de links Excel",
                    "_telemetry": {{
                        "prompt_tokens": 95,
                        "output_tokens": 68,
                        "llm_duration_ms": 140.0,
                        "json_validation_duration_ms": 1.2
                    }}
                }}
            }}
        elif mode == "background_enrich":
            time.sleep(0.12)
            resp = {{
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {{
                    "queued_questions": [
                        {{
                            "id": "q_bg_trigger",
                            "slot_key": "trigger_mode",
                            "category": "functional",
                            "prompt": "Como deve arrancar o workflow?",
                            "field_type": "single_choice",
                            "options": ["Manual", "Diário às 09:00"],
                            "required": True
                        }}
                    ],
                    "technical_decisions": [
                        {{"topic": "video_cli", "decision": "yt-dlp seguro", "rationale": "Autónomo"}}
                    ],
                    "intent_spec": None
                }}
            }}
        else:
            # Compact delta_compact Level 3 fallback
            assert mode == "delta_compact", f"Unexpected mode: {{mode}}"
            assert "node_library" not in params, "Level 3 fallback MUST NOT send node_library!"
            resp = {{
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {{
                    "status": "ready",
                    "resolution_status": "ready",
                    "question": None,
                    "extracted_value": "auditoria faturas PDF",
                    "updated_slot_key": "scope_override",
                    "technical_decisions": [],
                    "intent_spec": None,
                    "_telemetry": {{
                        "prompt_tokens": 80,
                        "output_tokens": 35,
                        "llm_duration_ms": 95.0,
                        "json_validation_duration_ms": 0.9
                    }}
                }}
            }}
    else:
        resp = {{"jsonrpc": "2.0", "id": req_id, "error": {{"code": -32601, "message": f"Unknown method {{method}}"}}}}
    sys.stdout.write(json.dumps(resp) + "\n")
    sys.stdout.flush()
"#
        );
        std::fs::write(workers_dir.join("worker_boot.py"), stub_worker).unwrap();

        let repo_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .expect("repo root")
            .to_path_buf();
        let venv_py = repo_root.join("venv").join("Scripts").join("python.exe");
        let py_bin = if venv_py.is_file() { venv_py } else { PathBuf::from("python") };

        let mut sup_cfg =
            WorkerSupervisorConfig::for_workspace(ws_root.clone()).with_resource_root(stub_res);
        sup_cfg.python_executable = Some(py_bin);
        sup_cfg.ready_timeout = Duration::from_secs(10);
        let workers = Arc::new(WorkerSupervisor::new(sup_cfg));

        let db_path = ws_root.join("fast_e2e.db");
        let db = Arc::new(SqliteDatabase::open(&db_path).unwrap());
        let perms = Arc::new(PermissionGateway::new(Duration::from_secs(30)));
        let engine = WorkflowEngine::open(ws_root.clone(), db, perms, Some(Arc::clone(&workers)), None);

        // 1. Start returns Q1 immediately via `first_question` + populates InitialPlanMetrics
        let start_ev = try_execute_workflow_fast_path(
            &engine,
            "workflow_ai_interview_start",
            &json!({
                "type": "workflow_ai_interview_start",
                "name": "Fast GTA6",
                "description": "Ler links Excel e baixar vídeos"
            }),
        )
        .await
        .unwrap()
        .unwrap();
        let iid = start_ev[0]["interview"]["id"].as_str().unwrap().to_string();
        assert_eq!(start_ev[0]["interview"]["current_question"]["id"], "q_fast_1");
        assert_eq!(start_ev[0]["initial_metrics"]["initial_prompt_tokens"], 95);
        assert_eq!(start_ev[0]["initial_metrics"]["initial_output_tokens"], 68);

        // 2. Answer immediately via Level 2 contextual ("Na verdade Downloads/links.xlsx e resumo Markdown") BEFORE background sleeps finish!
        let l2_ev = try_execute_workflow_fast_path(
            &engine,
            "workflow_ai_interview_answer",
            &json!({
                "type": "workflow_ai_interview_answer",
                "interview_id": &iid,
                "question_id": "q_fast_1",
                "idempotency_key": "k_l2",
                "answer": "Na verdade o ficheiro está em Downloads/links.xlsx mas também quero resumo em Markdown",
            }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(l2_ev[0]["metrics"]["llm_call_count"], 0);
        assert_eq!(l2_ev[0]["metrics"]["interpretation_strategy"], "level2_contextual");

        // Wait for async background enrichment to complete & verify consistency didn't clobber Q1 answer
        tokio::time::sleep(Duration::from_millis(260)).await;
        let get_ev = try_execute_workflow_fast_path(
            &engine,
            "workflow_ai_interview_get",
            &json!({ "type": "workflow_ai_interview_get", "interview_id": &iid }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(get_ev[0]["interview"]["history"].as_array().unwrap().len(), 1);
        assert_eq!(
            get_ev[0]["interview"]["clarification_state"]["background_enrichment_status"],
            "completed"
        );

        // 3. Semantic pivot triggers compact Level 3 `delta_compact` with small context & complete metrics
        let cur_qid = get_ev[0]["interview"]["current_question"]["id"].as_str().unwrap().to_string();
        let l3_ev = try_execute_workflow_fast_path(
            &engine,
            "workflow_ai_interview_answer",
            &json!({
                "type": "workflow_ai_interview_answer",
                "interview_id": &iid,
                "question_id": cur_qid,
                "idempotency_key": "k_l3",
                "answer": "Afinal não quero nada disso, mudei de ideias e quero auditoria de faturas",
            }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(l3_ev[0]["interview"]["status"], "ready");
        assert_eq!(l3_ev[0]["metrics"]["interpretation_strategy"], "level3_llm_fallback");
        assert_eq!(l3_ev[0]["metrics"]["fallback_llm_call_count"], 1);
        assert!(l3_ev[0]["metrics"]["incremental_context_size"].as_u64().unwrap() < 1200);
        assert_eq!(l3_ev[0]["metrics"]["prompt_tokens"], 80);
        assert_eq!(l3_ev[0]["metrics"]["output_tokens"], 35);

        let rpc_calls: Vec<String> = std::fs::read_to_string(&rpc_log)
            .unwrap()
            .lines()
            .map(String::from)
            .collect();
        assert!(rpc_calls.iter().any(|l| l.contains("\"first_question\"")));
        assert!(rpc_calls.iter().any(|l| l.contains("\"background_enrich\"")));
        assert!(rpc_calls.iter().any(|l| l.contains("\"delta_compact\"")));

        workers.shutdown_all().await;
    }

    #[tokio::test]
    async fn workflow_ai_modify_preview_repairs_dag_violations_and_exposes_vault_readonly_context() {
        use crate::workers::supervisor::{WorkerSupervisor, WorkerSupervisorConfig};

        let dir = tempdir().unwrap();
        let ws_root = dir.path().join("ws");
        let ext_vault = dir.path().join("ext_obsidian_vault");
        let stub_res = dir.path().join("res");
        let workers_dir = stub_res.join("workers");
        std::fs::create_dir_all(&ws_root).unwrap();
        std::fs::create_dir_all(&ext_vault).unwrap();
        std::fs::create_dir_all(&workers_dir).unwrap();

        let rpc_log = ws_root.join("modify_rpc_calls.jsonl");
        let stub_worker = format!(
            r#"import json, os, sys
RPC_LOG = r"{log}"
sys.stdout.write(json.dumps({{
    "jsonrpc": "2.0",
    "method": "worker.ready",
    "params": {{"worker_type": "ai", "pid": os.getpid(), "version": "1.0.0", "capabilities": ["workflow.ai_modify"]}}
}}) + "\n")
sys.stdout.flush()

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {{}}
    if method == "system.ping":
        sys.stdout.write(json.dumps({{
            "jsonrpc": "2.0",
            "method": "system.pong",
            "params": {{"sequence": int(params.get("sequence") or 0), "rss_memory_mb": 16.0, "active_tasks": 0}}
        }}) + "\n")
        sys.stdout.flush()
        continue
    if req_id is None:
        continue
    if method == "worker.init":
        resp = {{"jsonrpc": "2.0", "id": req_id, "result": {{"role": "ai", "ready": True, "pid": os.getpid()}}}}
    elif method == "worker.shutdown":
        sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{"closing": True}}}}) + "\n")
        sys.stdout.flush()
        break
    elif method == "workflow.ai_modify":
        with open(RPC_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(params, ensure_ascii=False) + "\n")
        feedback = params.get("validation_feedback") or []
        if not feedback:
            # Pass 1 deliberately proposes broken EDGE_INTO_TRIGGER (d1 -> t_loop)
            proposed = {{
                "nodes": [
                    {{"node_key": "t1", "node_type": "trigger.manual", "category": "trigger", "label": "Start", "description": "", "config": {{}}, "pos_x": 0.0, "pos_y": 0.0, "timeout_secs": None, "retry_max": 0, "retry_backoff_ms": 0}},
                    {{"node_key": "a1", "node_type": "agent.devon", "category": "ai_agent", "label": "Analyze", "description": "", "config": {{"prompt": "Inspect"}}, "pos_x": 0.0, "pos_y": 0.0, "timeout_secs": None, "retry_max": 0, "retry_backoff_ms": 0}},
                    {{"node_key": "t_loop", "node_type": "trigger.manual", "category": "trigger", "label": "Re-run Trigger", "description": "", "config": {{}}, "pos_x": 0.0, "pos_y": 0.0, "timeout_secs": None, "retry_max": 0, "retry_backoff_ms": 0}}
                ],
                "edges": [
                    {{"source_node_key": "t1", "source_port": "out", "target_node_key": "a1", "target_port": "in", "condition_label": None}},
                    {{"source_node_key": "a1", "source_port": "out", "target_node_key": "t_loop", "target_port": "in", "condition_label": None}}
                ],
                "variables": {{}}
            }}
        else:
            # Pass 2 honors validation_feedback and repairs into acyclic bounded DAG
            proposed = {{
                "nodes": [
                    {{"node_key": "t1", "node_type": "trigger.manual", "category": "trigger", "label": "Start", "description": "", "config": {{}}, "pos_x": 0.0, "pos_y": 0.0, "timeout_secs": None, "retry_max": 0, "retry_backoff_ms": 0}},
                    {{"node_key": "a1", "node_type": "agent.devon", "category": "ai_agent", "label": "Analyze", "description": "", "config": {{"prompt": "Inspect"}}, "pos_x": 0.0, "pos_y": 0.0, "timeout_secs": None, "retry_max": 1, "retry_backoff_ms": 0}},
                    {{"node_key": "o1", "node_type": "output.notify", "category": "output", "label": "Notify", "description": "", "config": {{"title": "OK", "body_template": "Done"}}, "pos_x": 0.0, "pos_y": 0.0, "timeout_secs": None, "retry_max": 0, "retry_backoff_ms": 0}}
                ],
                "edges": [
                    {{"source_node_key": "t1", "source_port": "out", "target_node_key": "a1", "target_port": "in", "condition_label": None}},
                    {{"source_node_key": "a1", "source_port": "out", "target_node_key": "o1", "target_port": "in", "condition_label": None}}
                ],
                "variables": {{}}
            }}
        resp = {{"jsonrpc": "2.0", "id": req_id, "result": {{"change_summary": "DAG corrigido", "rationale": "Sem ligação para Trigger", "proposed_definition": proposed}}}}
    else:
        resp = {{"jsonrpc": "2.0", "id": req_id, "error": {{"code": -32601, "message": f"Unknown {{method}}"}}}}
    sys.stdout.write(json.dumps(resp) + "\n")
    sys.stdout.flush()
"#,
            log = rpc_log.to_string_lossy()
        );
        std::fs::write(workers_dir.join("worker_boot.py"), stub_worker).unwrap();

        let repo_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .expect("repo root")
            .to_path_buf();
        let venv_py = repo_root.join("venv").join("Scripts").join("python.exe");
        let py_bin = if venv_py.is_file() { venv_py } else { PathBuf::from("python") };

        let mut sup_cfg =
            WorkerSupervisorConfig::for_workspace(ws_root.clone()).with_resource_root(stub_res);
        sup_cfg.python_executable = Some(py_bin);
        sup_cfg.ready_timeout = Duration::from_secs(10);
        let workers = Arc::new(WorkerSupervisor::new(sup_cfg));

        // Bind external Obsidian Vault read-only in project database.db
        let db = Arc::new(SqliteDatabase::open(ws_root.join("database.db")).unwrap());
        db.set_app_setting(
            crate::storage::sqlite::OBSIDIAN_VAULT_PATH_SETTING_KEY,
            ext_vault.to_str().unwrap(),
        )
        .await
        .unwrap();

        let perms = Arc::new(PermissionGateway::new(Duration::from_secs(30)));
        let engine = WorkflowEngine::open(
            ws_root.clone(),
            db,
            perms,
            Some(Arc::clone(&workers)),
            None,
        );

        let created = try_execute_workflow_fast_path(
            &engine,
            "workflow_create",
            &json!({
                "type": "workflow_create",
                "name": "Vault Workflow",
                "description": "Workflow de teste",
                "definition": {
                    "nodes": [
                        {"node_key": "t1", "node_type": "trigger.manual", "category": "trigger", "label": "Start", "config": {}, "pos_x": 0.0, "pos_y": 0.0}
                    ],
                    "edges": [],
                    "variables": {}
                }
            }),
        )
        .await
        .unwrap()
        .unwrap();
        let wf_id = created[0]["detail"]["workflow"]["id"].as_str().unwrap().to_string();

        let preview_ev = try_execute_workflow_fast_path(
            &engine,
            "workflow_ai_modify_preview",
            &json!({
                "type": "workflow_ai_modify_preview",
                "workflow_id": wf_id,
                "instruction": "Executa análise, aplica patch e notifica."
            }),
        )
        .await
        .unwrap()
        .unwrap();

        assert_eq!(preview_ev[0]["type"], "workflow_ai_modify_preview_result");
        assert_eq!(preview_ev[0]["preview"]["validation"]["valid"], true);

        let logged: Vec<Value> = std::fs::read_to_string(&rpc_log)
            .unwrap()
            .lines()
            .map(|l| serde_json::from_str::<Value>(l).unwrap())
            .collect();
        assert_eq!(logged.len(), 2, "Expected initial pass + bounded repair pass");
        assert_eq!(logged[0]["repo_context"]["obsidian_vault_read_only"], true);
        assert_eq!(
            logged[0]["repo_context"]["obsidian_allowed_operations"],
            json!(["search", "read"])
        );
        let fb = logged[1]["validation_feedback"].as_array().unwrap();
        assert!(fb.iter().any(|e| e["code"] == "EDGE_INTO_TRIGGER"));

        workers.shutdown_all().await;
    }
}
