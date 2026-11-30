use std::collections::HashSet;
use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, State};

use crate::commands::media::{ActiveDispatch, DispatchLifecycleState, RuntimeServices};
use crate::commands::security::permission_record_to_frontend_json;
use crate::error::AppError;
use crate::permissions::gateway::PermissionGateway;
use crate::workers::rpc_client::WorkerStreamEvent;
use crate::workers::supervisor::WorkerPoolRole;

pub const JARVIS_EVENT_NAME: &str = "jarvis:event";
pub const JARVIS_WORKER_PROGRESS_EVENT: &str = "jarvis:worker_progress";

/// Maps each `CLIENT_MESSAGE_TYPES` message name to its owning domain worker pool role.
pub fn route_message_to_worker_role(msg_type: &str) -> Option<WorkerPoolRole> {
    if msg_type.starts_with("study_") {
        return Some(WorkerPoolRole::Study);
    }
    if matches!(
        msg_type,
        "start_lecture_recording"
            | "stop_lecture_recording"
            | "get_lecture_status"
            | "list_lecture_history"
            | "generate_lecture_lesson"
            | "submit_lecture_quiz"
    ) {
        return Some(WorkerPoolRole::Study);
    }

    if msg_type == "toggle_voice" || msg_type.starts_with("voice_") {
        return Some(WorkerPoolRole::Voice);
    }

    if msg_type.starts_with("mission_")
        || msg_type.starts_with("work_package_")
        || msg_type.starts_with("deliverable_")
        || msg_type.starts_with("criterion_")
        || msg_type.starts_with("evidence_")
        || msg_type.starts_with("permission_")
        || msg_type == "action_confirm_response"
    {
        return Some(WorkerPoolRole::Mission);
    }

    if matches!(
        msg_type,
        "directive"
            | "select_template"
            | "get_planner_state"
            | "get_ast_state"
            | "run_project"
            | "stop_project"
            | "list_projects"
            | "create_project"
            | "delete_project"
            | "open_project"
            | "save_project_file"
            | "create_project_file"
            | "rename_project_file"
            | "delete_project_file"
            | "index_project"
            | "find_references"
            | "semantic_search"
            | "create_coding_session"
            | "apply_coding_session"
            | "rollback_coding_session"
            | "get_coding_session"
            | "obsidian_rag_status"
            | "obsidian_rag_reindex"
            | "obsidian_rag_cancel"
            | "obsidian_rag_search"
            | "web_search_query"
            | "web_fetch_page"
            | "web_research_cancel"
    ) {
        return Some(WorkerPoolRole::Ai);
    }

    None
}

fn timeout_for_message(msg_type: &str) -> Duration {
    if msg_type == "directive"
        || msg_type.contains("_run")
        || msg_type.contains("_execute")
        || msg_type.contains("_generate")
        || msg_type.contains("_synthesize")
        || msg_type.contains("_ingest")
        || msg_type == "study_upload_document"
        || msg_type == "start_improvement_batch"
        || msg_type == "apply_coding_session"
        || msg_type == "obsidian_rag_reindex"
    {
        Duration::from_secs(900)
    } else {
        Duration::from_secs(120)
    }
}

fn attach_request_id(
    mut event: Value,
    client_request_id: Option<&str>,
    worker_req_id: &str,
) -> Value {
    if let (Some(obj), Some(cid)) = (event.as_object_mut(), client_request_id) {
        let should_replace = match obj.get("request_id").and_then(Value::as_str) {
            None => true,
            Some(existing) => existing.trim().is_empty() || existing == worker_req_id,
        };
        if should_replace {
            obj.insert("request_id".to_string(), Value::String(cid.to_string()));
        }
    }
    event
}

fn parse_worker_chunk_event(
    delta: &str,
    client_request_id: Option<&str>,
    worker_req_id: &str,
) -> Option<Value> {
    let parsed = serde_json::from_str::<Value>(delta).ok()?;
    let ev = parsed.get("event")?.clone();
    if !ev.is_object() {
        return None;
    }
    Some(attach_request_id(ev, client_request_id, worker_req_id))
}

fn emit_jarvis_event(app: &AppHandle, event: Value, client_request_id: Option<&str>) {
    let stamped = attach_request_id(event, client_request_id, "");
    let _ = app.emit(JARVIS_EVENT_NAME, &stamped);
}

fn build_error_event(msg_type: &str, err_text: &str, client_request_id: Option<&str>) -> Value {
    let mut ev = if msg_type.starts_with("study_") {
        json!({
            "type": "study_error",
            "error": err_text,
            "message": err_text,
        })
    } else {
        json!({
            "type": "system",
            "content": err_text,
        })
    };
    if let Some(cid) = client_request_id {
        if let Some(obj) = ev.as_object_mut() {
            obj.insert("request_id".to_string(), Value::String(cid.to_string()));
        }
    }
    ev
}

fn emit_fast_path_events(app: &AppHandle, events: Vec<Value>, client_request_id: Option<&str>) {
    for ev in events {
        emit_jarvis_event(app, ev, client_request_id);
    }
}

/// Executes minimal Rust-native fast-path control operations (`ping`).
async fn try_execute_native_fast_path_events(
    msg_type: &str,
) -> Result<Option<Vec<Value>>, AppError> {
    match msg_type {
        "ping" => Ok(Some(vec![json!({ "type": "pong" })])),
        _ => Ok(None),
    }
}

async fn merge_native_pending_permissions(
    mut event: Value,
    permissions: &PermissionGateway,
) -> Value {
    if event.get("type").and_then(Value::as_str) != Some("permission_pending_list") {
        return event;
    }
    let native_pending = permissions.pending_requests().await;
    if native_pending.is_empty() {
        return event;
    }
    if let Some(arr) = event.get_mut("data").and_then(Value::as_array_mut) {
        let mut seen: HashSet<String> = arr
            .iter()
            .filter_map(|item| {
                item.get("request_id")
                    .and_then(Value::as_str)
                    .map(String::from)
            })
            .collect();
        for rec in native_pending {
            if seen.insert(rec.request_id.clone()) {
                arr.push(permission_record_to_frontend_json(&rec));
            }
        }
    }
    event
}

fn prepare_study_upload_message(
    project_root: &std::path::Path,
    study_imports: &crate::commands::study_import::StudyImportRegistry,
    message: &mut Value,
) -> Result<(), AppError> {
    let Some(obj) = message.as_object_mut() else {
        return Err(AppError::new(
            "INVALID_MESSAGE",
            "Mensagem `study_upload_document` tem de ser um objeto JSON.",
        ));
    };

    let token_opt = obj
        .get("import_token")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(String::from);

    if let Some(token) = token_opt {
        let entry = study_imports.consume_staged_token(&token)?;
        obj.remove("import_token");
        obj.insert(
            "file_path".to_string(),
            Value::String(entry.staged_path.to_string_lossy().into_owned()),
        );
        if obj
            .get("filename")
            .and_then(Value::as_str)
            .map(str::trim)
            .unwrap_or("")
            .is_empty()
        {
            obj.insert("filename".to_string(), Value::String(entry.filename));
        }
        if obj
            .get("source_type")
            .and_then(Value::as_str)
            .map(str::trim)
            .unwrap_or("")
            .is_empty()
        {
            obj.insert("source_type".to_string(), Value::String(entry.source_type));
        }
        return Ok(());
    }

    if let Some(raw_fp) = obj
        .get("file_path")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(String::from)
    {
        let confined = crate::commands::study_import::verify_internal_study_ingest_path(
            project_root,
            &raw_fp,
        )?;
        obj.insert(
            "file_path".to_string(),
            Value::String(confined.to_string_lossy().into_owned()),
        );
    }

    Ok(())
}

struct StreamForwardMeta {
    correlation_key: String,
    client_request_id: Option<String>,
    worker_req_id: String,
    msg_type: String,
}

fn spawn_worker_stream_forwarder(
    app: AppHandle,
    permissions: Arc<PermissionGateway>,
    study_store: Arc<crate::storage::study_store::StudyStore>,
    active_dispatches: Arc<tokio::sync::Mutex<std::collections::HashMap<String, ActiveDispatch>>>,
    meta: StreamForwardMeta,
    mut stream_rx: tokio::sync::mpsc::Receiver<WorkerStreamEvent>,
    response_fut: std::pin::Pin<
        Box<
            dyn std::future::Future<
                    Output = Result<Value, crate::workers::rpc_client::RpcCallError>,
                > + Send,
        >,
    >,
) {
    let StreamForwardMeta {
        correlation_key,
        client_request_id,
        worker_req_id,
        msg_type,
    } = meta;
    tauri::async_runtime::spawn(async move {
        let app_for_stream = app.clone();
        let req_id_for_stream = client_request_id.clone();
        let worker_id_for_stream = worker_req_id.clone();
        let perms_for_stream = Arc::clone(&permissions);
        let store_for_stream = Arc::clone(&study_store);

        let stream_task = tauri::async_runtime::spawn(async move {
            while let Some(item) = stream_rx.recv().await {
                match item {
                    WorkerStreamEvent::Chunk { delta, .. } => {
                        if let Some(ev) = parse_worker_chunk_event(
                            &delta,
                            req_id_for_stream.as_deref(),
                            &worker_id_for_stream,
                        ) {
                            let enriched =
                                merge_native_pending_permissions(ev, &perms_for_stream).await;
                            if enriched.get("type").and_then(Value::as_str)
                                == Some("study_document_ready")
                            {
                                let _ = store_for_stream.refresh().await;
                            }
                            let _ = app_for_stream.emit(JARVIS_EVENT_NAME, &enriched);
                        }
                    }
                    WorkerStreamEvent::Progress {
                        request_id,
                        stage,
                        progress,
                        message,
                        eta_seconds,
                        metadata,
                    } => {
                        let _ = app_for_stream.emit(
                            JARVIS_WORKER_PROGRESS_EVENT,
                            json!({
                                "request_id": req_id_for_stream.as_deref().unwrap_or(&request_id),
                                "stage": stage,
                                "progress": progress,
                                "message": message,
                                "eta_seconds": eta_seconds,
                                "metadata": metadata,
                            }),
                        );
                    }
                }
            }
        });

        let rpc_res = response_fut.await;
        let _ = stream_task.await;
        active_dispatches.lock().await.remove(&correlation_key);

        if let Err(err) = rpc_res {
            let err_event =
                build_error_event(&msg_type, &err.to_string(), client_request_id.as_deref());
            let _ = app.emit(JARVIS_EVENT_NAME, &err_event);
        }
    });
}

/// Cancels an active client dispatch (either staged workflow generation or worker RPC)
/// atomically respecting `Committing`/`Completed` transaction boundaries.
pub async fn cancel_active_dispatch_by_id(
    workers: &crate::workers::supervisor::WorkerSupervisor,
    active_dispatches: &Arc<tokio::sync::Mutex<std::collections::HashMap<String, ActiveDispatch>>>,
    request_id: &str,
    reason: &str,
) -> Result<bool, AppError> {
    let cleaned = request_id.trim();
    if cleaned.is_empty() {
        return Ok(false);
    }
    let entry = {
        let guard = active_dispatches.lock().await;
        guard.get(cleaned).cloned()
    };
    let Some(entry) = entry else {
        return Ok(false);
    };

    {
        let mut lifecycle = entry.lifecycle.lock().await;
        if matches!(
            *lifecycle,
            DispatchLifecycleState::Committing | DispatchLifecycleState::Completed
        ) {
            return Ok(false);
        }
        *lifecycle = DispatchLifecycleState::Cancelling;
    }

    {
        let mut rsn_guard = entry.cancel_reason.lock().await;
        *rsn_guard = Some(reason.to_string());
    }
    let _ = entry.cancel_tx.send(true);

    if let Some((role, worker_req_id)) = entry.current_worker_target().await {
        workers
            .cancel_task(role, &worker_req_id, reason)
            .await
            .map_err(|err| AppError::new("WORKER_CANCEL_FAILED", err.to_string()))?;
    }

    Ok(true)
}

/// Registers and executes `workflow_ai_generate` asynchronously with staged progress and
/// cooperative end-to-end cancellation while keeping `active_dispatches` clean on every outcome.
pub async fn dispatch_workflow_ai_generate_async(
    on_event: Option<crate::workflows::dispatch::ProgressEventSink>,
    workflows: Arc<crate::workflows::WorkflowEngine>,
    active_dispatches: Arc<tokio::sync::Mutex<std::collections::HashMap<String, ActiveDispatch>>>,
    message: Value,
    correlation_key: String,
    before_commit_hook: Option<crate::workflows::dispatch::AsyncLifecycleHook>,
    extra_progress_sink: Option<crate::workflows::dispatch::ProgressEventSink>,
) -> Result<tauri::async_runtime::JoinHandle<Result<crate::workflows::dispatch::WorkflowGenerateResult, AppError>>, AppError> {
    let (entry, cancel_rx) = ActiveDispatch::for_staged_operation(Some(WorkerPoolRole::Ai));
    {
        let mut active = active_dispatches.lock().await;
        if active.contains_key(&correlation_key) {
            return Err(AppError::new(
                "DUPLICATE_REQUEST_ID",
                format!("Pedido `{correlation_key}` já está em execução."),
            ));
        }
        active.insert(correlation_key.clone(), entry.clone());
    }

    let handle = tauri::async_runtime::spawn(async move {
        let ev_for_prog = on_event.clone();
        let on_progress: crate::workflows::dispatch::ProgressEventSink = Arc::new(move |ev| {
            if let Some(ref sink) = ev_for_prog {
                sink(ev.clone());
            }
            if let Some(ref extra) = extra_progress_sink {
                extra(ev);
            }
        });

        let opts = crate::workflows::dispatch::WorkflowGenerateExecutionOptions {
            request_id: correlation_key.clone(),
            dispatch: entry.clone(),
            cancel_rx,
            on_progress: Some(on_progress),
            before_commit_hook,
        };

        let result = crate::workflows::dispatch::execute_workflow_generate_with_lifecycle(
            &workflows,
            &message,
            opts,
        )
        .await;

        // Always remove active dispatch record before emitting terminal result across all paths.
        active_dispatches.lock().await.remove(&correlation_key);

        match &result {
            Ok(crate::workflows::dispatch::WorkflowGenerateResult::Completed(events))
            | Ok(crate::workflows::dispatch::WorkflowGenerateResult::Cancelled { events, .. }) => {
                if let Some(ref sink) = on_event {
                    for ev in events.iter().cloned() {
                        sink(attach_request_id(ev, Some(&correlation_key), ""));
                    }
                }
            }
            Err(err) => {
                if let Some(ref sink) = on_event {
                    sink(attach_request_id(
                        json!({
                            "type": "workflow_ai_generate_failed",
                            "code": err.code,
                            "message": err.message,
                            "content": err.message,
                        }),
                        Some(&correlation_key),
                        "",
                    ));
                }
            }
        }

        result
    });

    Ok(handle)
}

#[tauri::command]
pub async fn dispatch_client_message(
    app: AppHandle,
    services: State<'_, RuntimeServices>,
    message: Value,
) -> Result<Value, AppError> {
    let msg_type = message
        .get("type")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| {
            AppError::new(
                "INVALID_MESSAGE",
                "ClientMessage must include a non-empty `type` field",
            )
        })?
        .to_string();

    let client_request_id = message
        .get("request_id")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(String::from);

    if msg_type == "cancel_task" {
        let target_id = message
            .get("target_request_id")
            .or_else(|| message.get("request_id"))
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty());
        if let Some(tid) = target_id {
            let reason = message
                .get("reason")
                .and_then(Value::as_str)
                .unwrap_or("user_cancelled");
            let _ = cancel_active_dispatch_by_id(
                &services.workers,
                &services.active_dispatches,
                tid,
                reason,
            )
            .await;
        }
        return Ok(Value::Null);
    }

    if msg_type == "action_get_operations" {
        let ops = services.action_bus.list_operations_snapshot().await;
        emit_jarvis_event(
            &app,
            json!({
                "type": "action_operations_list",
                "operations": ops,
            }),
            client_request_id.as_deref(),
        );
        return Ok(Value::Null);
    }

    if msg_type == "action_cancel" {
        let op_id = message
            .get("operation_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| {
                AppError::new(
                    "INVALID_MESSAGE",
                    "Mensagem `action_cancel` exige `operation_id` não vazio.",
                )
            })?;
        let reason = message
            .get("reason")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or("user_cancelled");

        match services
            .action_bus
            .cancel_operation_from_ui(op_id, reason)
            .await
        {
            Ok(snapshot) => {
                emit_jarvis_event(
                    &app,
                    json!({
                        "type": "action_cancel_result",
                        "success": true,
                        "operation_id": snapshot.operation_id,
                        "operation": snapshot,
                    }),
                    client_request_id.as_deref(),
                );
            }
            Err(err) => {
                emit_jarvis_event(
                    &app,
                    json!({
                        "type": "action_cancel_result",
                        "success": false,
                        "operation_id": op_id,
                        "error": err.message,
                    }),
                    client_request_id.as_deref(),
                );
            }
        }
        return Ok(Value::Null);
    }

    if matches!(
        msg_type.as_str(),
        "orchestration_plan"
            | "orchestration_query"
            | "orchestration_execute"
            | "orchestration_cancel"
            | "computer_perceive"
    ) {
        let action_name = match msg_type.as_str() {
            "orchestration_plan" => "orchestration.plan",
            "orchestration_query" => "orchestration.query",
            "orchestration_execute" => "orchestration.execute",
            "orchestration_cancel" => "orchestration.cancel",
            "computer_perceive" => "computer.perceive",
            _ => unreachable!(),
        };
        let mut action_params = message
            .get("params")
            .and_then(Value::as_object)
            .map(|m| Value::Object(m.clone()))
            .unwrap_or_else(|| {
                let mut map = message.as_object().cloned().unwrap_or_default();
                map.remove("type");
                map.remove("request_id");
                map.remove("permission_request_id");
                map.remove("async");
                Value::Object(map)
            });
        if action_params.is_null() {
            action_params = json!({});
        }
        let permission_request_id = message
            .get("permission_request_id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty());
        let async_mode = message
            .get("async")
            .and_then(Value::as_bool)
            .unwrap_or(false);

        let res = services
            .action_bus
            .dispatch_from_ui(
                action_name,
                action_params,
                permission_request_id,
                client_request_id.as_deref(),
                async_mode,
            )
            .await;

        if action_name == "computer.perceive" {
            if let Some(ctx_val) = res.result.as_ref().and_then(|r| r.get("context")) {
                emit_jarvis_event(
                    &app,
                    json!({
                        "type": "computer_context_updated",
                        "context": ctx_val,
                    }),
                    client_request_id.as_deref(),
                );
            }
        } else if let Some(run_val) = res
            .result
            .as_ref()
            .and_then(|r| r.get("run").or_else(|| Some(r)))
        {
            if run_val.get("run_id").is_some() {
                emit_jarvis_event(
                    &app,
                    json!({
                        "type": "orchestration_status",
                        "run_id": run_val.get("run_id"),
                        "operation_id": res.operation_id,
                        "status": run_val.get("status").unwrap_or(&json!(res.state.as_str())),
                        "run": run_val,
                    }),
                    client_request_id.as_deref(),
                );
            }
        }
        return Ok(serde_json::to_value(res).unwrap_or(Value::Null));
    }

    if let Some(events) = try_execute_native_fast_path_events(&msg_type).await? {
        emit_fast_path_events(&app, events, client_request_id.as_deref());
        return Ok(Value::Null);
    }

    if let Some(events) = crate::knowledge::dispatch::try_execute_knowledge_fast_path(
        &services.project_root,
        &services.db,
        &msg_type,
        &message,
    )
    .await?
    {
        emit_fast_path_events(&app, events, client_request_id.as_deref());
        return Ok(Value::Null);
    }

    if let Some(events) = crate::commands::permission_dispatch::try_execute_permission_fast_path(
        &services.project_root,
        &services.permissions,
        &msg_type,
        &message,
    )
    .await?
    {
        for ev in &events {
            let ev_type = ev.get("type").and_then(Value::as_str).unwrap_or("");
            let success = ev.get("success").and_then(Value::as_bool).unwrap_or(false);
            if success && (ev_type == "permission_request_approved" || ev_type == "permission_request_denied") {
                if let Some(req_id) = ev.get("request_id").and_then(Value::as_str) {
                    let approved = ev_type == "permission_request_approved";
                    let decider = ev.get("user").and_then(Value::as_str).unwrap_or("operator");
                    let note = ev.get("reason").and_then(Value::as_str).map(String::from);
                    let _ = services
                        .workflows
                        .resolve_approval_and_resume(req_id, approved, decider, note)
                        .await;
                }
            }
        }
        emit_fast_path_events(&app, events, client_request_id.as_deref());
        return Ok(Value::Null);
    }

    if msg_type == "workflow_ai_generate" {
        let correlation_key = client_request_id
            .clone()
            .unwrap_or_else(|| format!("wfgen-{}", uuid::Uuid::new_v4()));
        let app_for_ev = app.clone();
        let on_event: crate::workflows::dispatch::ProgressEventSink = Arc::new(move |ev| {
            let _ = app_for_ev.emit(JARVIS_EVENT_NAME, &ev);
        });
        let _handle = dispatch_workflow_ai_generate_async(
            Some(on_event),
            Arc::clone(&services.workflows),
            Arc::clone(&services.active_dispatches),
            message,
            correlation_key,
            None,
            None,
        )
        .await?;
        return Ok(Value::Null);
    }

    if let Some(events) = crate::workflows::dispatch::try_execute_workflow_fast_path(
        &services.workflows,
        &msg_type,
        &message,
    )
    .await?
    {
        emit_fast_path_events(&app, events, client_request_id.as_deref());
        return Ok(Value::Null);
    }

    if let Some(events) = crate::storage::study_catalog_ops::try_execute_study_fast_path(
        &services.project_root,
        &services.study_store,
        &msg_type,
        &message,
    )
    .await?
    {
        emit_fast_path_events(&app, events, client_request_id.as_deref());
        return Ok(Value::Null);
    }

    if let Some(events) = crate::storage::study_modes_ops::try_execute_study_modes_fast_path(
        &services.project_root,
        &msg_type,
        &message,
    )
    .await?
    {
        emit_fast_path_events(&app, events, client_request_id.as_deref());
        return Ok(Value::Null);
    }

    if let Some(events) = crate::commands::project_dispatch::try_execute_project_fast_path(
        &app, &services, &msg_type, &message,
    )
    .await?
    {
        emit_fast_path_events(&app, events, client_request_id.as_deref());
        return Ok(Value::Null);
    }

    if let Some(events) = crate::commands::mission_dispatch::try_execute_mission_fast_path(
        &services.project_root,
        &msg_type,
        &message,
    )
    .await?
    {
        emit_fast_path_events(&app, events, client_request_id.as_deref());
        return Ok(Value::Null);
    }

    if let Some(events) = crate::sentinel::dispatch::try_execute_sentinel_fast_path(
        &services.sentinel_watchdog,
        &msg_type,
        &message,
    )
    .await?
    {
        emit_fast_path_events(&app, events, client_request_id.as_deref());
        return Ok(Value::Null);
    }

    let role = route_message_to_worker_role(&msg_type).ok_or_else(|| {
        AppError::new(
            "UNKNOWN_MESSAGE_TYPE",
            format!("Unsupported client message type `{msg_type}`"),
        )
    })?;

    let mut message = message;
    if msg_type == "study_save_to_vault" {
        crate::knowledge::vault::ensure_vault_writable(&services.db, "study_save_to_vault")
            .await?;
    }
    if msg_type == "study_upload_document" {
        prepare_study_upload_message(&services.project_root, &services.study_imports, &mut message)?;
    }

    let timeout = timeout_for_message(&msg_type);
    let (worker_req_id, stream_rx, response_fut) = services
        .workers
        .start_streaming(
            role,
            "domain.dispatch",
            json!({ "message": message }),
            timeout,
        )
        .await
        .map_err(|err| AppError::new("WORKER_DISPATCH_FAILED", err.to_string()))?;

    let correlation_key = client_request_id
        .clone()
        .unwrap_or_else(|| worker_req_id.clone());

    let (active_entry, _cancel_rx) = ActiveDispatch::for_worker(role, worker_req_id.clone());
    services
        .active_dispatches
        .lock()
        .await
        .insert(correlation_key.clone(), active_entry);

    spawn_worker_stream_forwarder(
        app,
        Arc::clone(&services.permissions),
        Arc::clone(&services.study_store),
        Arc::clone(&services.active_dispatches),
        StreamForwardMeta {
            correlation_key,
            client_request_id,
            worker_req_id,
            msg_type,
        },
        stream_rx,
        response_fut,
    );

    Ok(Value::Null)
}

#[tauri::command]
pub async fn cancel_client_request(
    services: State<'_, RuntimeServices>,
    request_id: String,
    reason: Option<String>,
) -> Result<bool, AppError> {
    cancel_active_dispatch_by_id(
        &services.workers,
        &services.active_dispatches,
        &request_id,
        reason.as_deref().unwrap_or("user_cancelled"),
    )
    .await
}

#[tauri::command]
pub async fn trigger_initial_sync(
    app: AppHandle,
    services: State<'_, RuntimeServices>,
    project_id: Option<String>,
) -> Result<Value, AppError> {
    // Emit Rust-owned Knowledge snapshots (`rules_list` + `obsidian_vault_status` + `notes_list`) immediately without a worker.
    for init_msg in ["get_rules", "obsidian_get_vault_status"] {
        if let Some(events) = crate::knowledge::dispatch::try_execute_knowledge_fast_path(
            &services.project_root,
            &services.db,
            init_msg,
            &json!({}),
        )
        .await?
        {
            emit_fast_path_events(&app, events, None);
        }
    }

    // Emit any already-pending Rust HITL permission requests immediately.
    let native_pending: Vec<Value> = services
        .permissions
        .pending_requests()
        .await
        .iter()
        .map(permission_record_to_frontend_json)
        .collect();
    if !native_pending.is_empty() {
        emit_jarvis_event(
            &app,
            json!({
                "type": "permission_pending_list",
                "data": native_pending,
            }),
            None,
        );
    }

    let active_ops = services.action_bus.list_operations_snapshot().await;
    emit_jarvis_event(
        &app,
        json!({
            "type": "action_operations_list",
            "operations": active_ops,
        }),
        None,
    );

    let proj = project_id.unwrap_or_else(|| "ALL".to_string());
    for role in [
        WorkerPoolRole::Ai,
        WorkerPoolRole::Study,
        WorkerPoolRole::Mission,
    ] {
        let params = if role == WorkerPoolRole::Mission {
            json!({ "project_id": proj })
        } else {
            json!({})
        };
        if let Ok((worker_req_id, stream_rx, response_fut)) = services
            .workers
            .start_streaming(role, "domain.initial_sync", params, Duration::from_secs(60))
            .await
        {
            spawn_worker_stream_forwarder(
                app.clone(),
                Arc::clone(&services.permissions),
                Arc::clone(&services.study_store),
                Arc::clone(&services.active_dispatches),
                StreamForwardMeta {
                    correlation_key: worker_req_id.clone(),
                    client_request_id: None,
                    worker_req_id,
                    msg_type: "initial_sync".to_string(),
                },
                stream_rx,
                response_fut,
            );
        }
    }

    Ok(json!({ "status": "ok" }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::storage::sqlite::SqliteDatabase;
    use tempfile::TempDir;

    #[test]
    fn route_message_covers_all_production_domains() {
        assert_eq!(
            route_message_to_worker_role("directive"),
            Some(WorkerPoolRole::Ai)
        );
        assert_eq!(
            route_message_to_worker_role("select_template"),
            Some(WorkerPoolRole::Ai)
        );
        assert_eq!(
            route_message_to_worker_role("get_planner_state"),
            Some(WorkerPoolRole::Ai)
        );
        assert_eq!(
            route_message_to_worker_role("list_projects"),
            Some(WorkerPoolRole::Ai)
        );
        assert_eq!(
            route_message_to_worker_role("save_project_file"),
            Some(WorkerPoolRole::Ai)
        );
        assert_eq!(
            route_message_to_worker_role("create_coding_session"),
            Some(WorkerPoolRole::Ai)
        );

        assert_eq!(
            route_message_to_worker_role("study_list_documents"),
            Some(WorkerPoolRole::Study)
        );
        assert_eq!(
            route_message_to_worker_role("study_mode_get_flashcards"),
            Some(WorkerPoolRole::Study)
        );
        assert_eq!(
            route_message_to_worker_role("start_lecture_recording"),
            Some(WorkerPoolRole::Study)
        );
        assert_eq!(
            route_message_to_worker_role("submit_lecture_quiz"),
            Some(WorkerPoolRole::Study)
        );

        for retired_knowledge_msg in [
            "obsidian_get_vault_status",
            "obsidian_remove_vault",
            "get_notes",
            "read_note",
            "save_note",
            "get_rules",
            "delete_rule",
            "delete_architecture",
            "delete_decision",
            "get_vault_diagnostics",
            "audit_note_quality",
            "enrich_note",
            "rollback_note",
            "get_queue_status",
            "pause_queue_worker",
            "resume_queue_worker",
            "start_improvement_batch",
        ] {
            assert_eq!(
                route_message_to_worker_role(retired_knowledge_msg),
                None,
                "Knowledge route {retired_knowledge_msg} must stay native in Rust and never route to a Python worker"
            );
        }
        assert_eq!(
            WorkerPoolRole::production_roles(),
            &[
                WorkerPoolRole::Ai,
                WorkerPoolRole::Study,
                WorkerPoolRole::Mission,
                WorkerPoolRole::Voice,
            ],
            "Only ai, study, mission, and voice may remain active production roles"
        );

        for obsidian_rag_msg in [
            "obsidian_rag_status",
            "obsidian_rag_reindex",
            "obsidian_rag_cancel",
            "obsidian_rag_search",
            "web_search_query",
            "web_fetch_page",
            "web_research_cancel",
        ] {
            assert_eq!(
                route_message_to_worker_role(obsidian_rag_msg),
                Some(WorkerPoolRole::Ai),
                "AI route {obsidian_rag_msg} must route to WorkerPoolRole::Ai"
            );
        }

        assert_eq!(
            route_message_to_worker_role("mission_list"),
            Some(WorkerPoolRole::Mission)
        );
        assert_eq!(
            route_message_to_worker_role("work_package_create"),
            Some(WorkerPoolRole::Mission)
        );
        // B3: sentinel_* is natively consolidated in Rust and retired from Python MissionWorker routing.
        assert_eq!(route_message_to_worker_role("sentinel_get_status"), None);
        assert_eq!(
            route_message_to_worker_role("permission_approve"),
            Some(WorkerPoolRole::Mission)
        );
        assert_eq!(
            route_message_to_worker_role("action_confirm_response"),
            Some(WorkerPoolRole::Mission)
        );

        assert_eq!(
            route_message_to_worker_role("toggle_voice"),
            Some(WorkerPoolRole::Voice)
        );
        assert_eq!(route_message_to_worker_role("nonexistent_command"), None);
    }

    #[test]
    fn parse_worker_stream_chunk_preserves_client_request_id() {
        let delta = r#"{"event":{"type":"study_documents_list","documents":[],"request_id":"req-worker-internal"}}"#;
        let parsed = parse_worker_chunk_event(delta, Some("corr-client-99"), "req-worker-internal")
            .expect("chunk must parse");
        assert_eq!(parsed["type"], "study_documents_list");
        assert_eq!(parsed["request_id"], "corr-client-99");

        let delta_missing = r#"{"event":{"type":"rules_list","rules":[]}}"#;
        let parsed2 = parse_worker_chunk_event(delta_missing, Some("corr-client-100"), "req-w2")
            .expect("chunk must backfill request_id");
        assert_eq!(parsed2["request_id"], "corr-client-100");
    }

    #[tokio::test]
    async fn native_fast_path_executes_sqlite_rule_architecture_and_decision_flows() {
        let dir = TempDir::new().unwrap();
        let db = SqliteDatabase::open(dir.path().join("database.db")).unwrap();

        let ping_ev = try_execute_native_fast_path_events("ping")
            .await
            .unwrap()
            .expect("ping handled natively");
        assert_eq!(ping_ev, vec![json!({ "type": "pong" })]);

        db.add_compounding_rule("k1", "desc", "corr").await.unwrap();
        db.add_architecture_memory("mod_a", "purpose", "dep", "cons")
            .await
            .unwrap();
        db.add_engineering_decision("dec_1", "reason", "high")
            .await
            .unwrap();

        let rules_ev = crate::knowledge::dispatch::try_execute_knowledge_fast_path(
            dir.path(),
            &db,
            "get_rules",
            &json!({ "type": "get_rules" }),
        )
        .await
        .unwrap()
        .expect("get_rules handled natively");
        assert_eq!(rules_ev.len(), 1);
        assert_eq!(rules_ev[0]["type"], "rules_list");
        assert_eq!(rules_ev[0]["rules"][0]["rule_key"], "k1");

        let del_rule = crate::knowledge::dispatch::try_execute_knowledge_fast_path(
            dir.path(),
            &db,
            "delete_rule",
            &json!({ "type": "delete_rule", "key": "k1" }),
        )
        .await
        .unwrap()
        .expect("delete_rule handled natively");
        assert_eq!(del_rule.len(), 2);
        assert_eq!(del_rule[0]["type"], "rules_list");
        assert_eq!(del_rule[1]["type"], "rules_updated");
        assert!(del_rule[1]["rules"].as_array().unwrap().is_empty());

        let del_arch = crate::knowledge::dispatch::try_execute_knowledge_fast_path(
            dir.path(),
            &db,
            "delete_architecture",
            &json!({ "type": "delete_architecture", "module": "mod_a" }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(del_arch[0]["type"], "architecture_updated");
        assert!(del_arch[0]["architecture"].as_array().unwrap().is_empty());

        let del_dec = crate::knowledge::dispatch::try_execute_knowledge_fast_path(
            dir.path(),
            &db,
            "delete_decision",
            &json!({ "type": "delete_decision", "decision": "dec_1" }),
        )
        .await
        .unwrap()
        .unwrap();
        assert_eq!(del_dec[0]["type"], "decisions_updated");
        assert!(del_dec[0]["decisions"].as_array().unwrap().is_empty());
    }

    #[test]
    fn study_upload_dispatch_consumes_import_token_and_rejects_raw_external_paths() {
        let project_dir = tempfile::tempdir().unwrap();
        let desktop_sim = tempfile::tempdir().unwrap();
        let ext_pdf = desktop_sim.path().join("IT Consumerization.pdf");
        std::fs::write(&ext_pdf, b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n").unwrap();

        let registry =
            crate::commands::study_import::StudyImportRegistry::new(project_dir.path().to_path_buf());
        let staged = registry
            .stage_authorized_file(&ext_pdf, "native_dialog")
            .unwrap();

        let mut token_msg = json!({
            "type": "study_upload_document",
            "filename": "IT Consumerization.pdf",
            "subject": "Investigação",
            "import_token": staged.import_token,
        });
        prepare_study_upload_message(project_dir.path(), &registry, &mut token_msg)
            .expect("valid import_token should resolve to confined staged path");
        assert!(token_msg.get("import_token").is_none());
        let resolved_fp = token_msg["file_path"].as_str().unwrap();
        assert!(resolved_fp.contains("imports"));
        assert!(std::path::Path::new(resolved_fp).is_file());

        // Replaying the same import_token fails closed
        let mut replay_msg = json!({
            "type": "study_upload_document",
            "filename": "IT Consumerization.pdf",
            "import_token": staged.import_token,
        });
        let err = prepare_study_upload_message(project_dir.path(), &registry, &mut replay_msg)
            .expect_err("token replay must fail");
        assert_eq!(err.code, "SECURITY_VIOLATION");

        // Passing an arbitrary external Desktop path without import_token fails closed
        let mut raw_ext_msg = json!({
            "type": "study_upload_document",
            "filename": "IT Consumerization.pdf",
            "file_path": ext_pdf.to_string_lossy().to_string(),
        });
        let raw_err = prepare_study_upload_message(project_dir.path(), &registry, &mut raw_ext_msg)
            .expect_err("external path without token must raise SECURITY_VIOLATION");
        assert_eq!(raw_err.code, "SECURITY_VIOLATION");
    }

    #[tokio::test]
    async fn simultaneous_workflow_interview_and_study_import_flows_cooperate_cleanly() {
        use crate::permissions::gateway::PermissionGateway;
        use crate::storage::sqlite::SqliteDatabase;
        use crate::workers::supervisor::{WorkerPoolRole, WorkerSupervisor, WorkerSupervisorConfig};
        use crate::workflows::dispatch::try_execute_workflow_fast_path;
        use crate::workflows::WorkflowEngine;
        use serde_json::json;

        let dir = tempfile::tempdir().unwrap();
        let ws_root = dir.path().join("ws");
        let stub_res = dir.path().join("res");
        let workers_dir = stub_res.join("workers");
        let ext_desktop = dir.path().join("Desktop").join("mestrado 2 ano");
        std::fs::create_dir_all(&ws_root).unwrap();
        std::fs::create_dir_all(&workers_dir).unwrap();
        std::fs::create_dir_all(&ext_desktop).unwrap();

        let ext_pdf = ext_desktop.join("IT Consumerization.pdf");
        std::fs::write(&ext_pdf, b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n").unwrap();

        let stub_worker = r#"import json, os, sys
from pathlib import Path

role_hint = os.environ.get("JARVIS_WORKER_ROLE", "ai")
sys.stdout.write(json.dumps({
    "jsonrpc": "2.0",
    "method": "worker.ready",
    "params": {"worker_type": role_hint, "pid": os.getpid(), "version": "1.0.0", "capabilities": []}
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
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "method": "system.pong", "params": {"sequence": int(params.get("sequence") or 0), "rss_memory_mb": 16.0, "active_tasks": 0}}) + "\n")
        sys.stdout.flush()
        continue
    if req_id is None:
        continue
    if method == "worker.init":
        resp = {"jsonrpc": "2.0", "id": req_id, "result": {"role": role_hint, "ready": True, "pid": os.getpid()}}
    elif method == "worker.shutdown":
        resp = {"jsonrpc": "2.0", "id": req_id, "result": {"closing": True}}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
        break
    elif method == "workflow.ai_interview":
        resp = {"jsonrpc": "2.0", "id": req_id, "result": {"status": "needs_info", "question": {"id": "q1", "prompt": "Qual o destino?", "field_type": "text", "required": True}, "intent_spec": None}}
    elif method == "domain.dispatch":
        inner = params.get("message") or {}
        fp = inner.get("file_path") or ""
        assert Path(fp).is_file(), f"missing staged file {fp}"
        resp = {"jsonrpc": "2.0", "id": req_id, "result": {"dispatched": True, "file_path": fp}}
    else:
        resp = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown {method}"}}
    sys.stdout.write(json.dumps(resp) + "\n")
    sys.stdout.flush()
"#;
        std::fs::write(workers_dir.join("worker_boot.py"), stub_worker).unwrap();

        let repo_root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .to_path_buf();
        let venv_py = repo_root.join("venv").join("Scripts").join("python.exe");
        let py_bin = if venv_py.is_file() {
            venv_py
        } else {
            std::path::PathBuf::from("python")
        };

        let mut cfg = WorkerSupervisorConfig::for_workspace(ws_root.clone()).with_resource_root(stub_res);
        cfg.python_executable = Some(py_bin);
        cfg.ready_timeout = Duration::from_secs(10);
        let workers = Arc::new(WorkerSupervisor::new(cfg));
        let db = Arc::new(SqliteDatabase::open(ws_root.join("sim.db")).unwrap());
        let perms = Arc::new(PermissionGateway::new(Duration::from_secs(30)));
        let engine = WorkflowEngine::open(ws_root.clone(), db, perms, Some(Arc::clone(&workers)), None);
        let registry = crate::commands::study_import::StudyImportRegistry::new(ws_root.clone());

        let staged = registry
            .stage_authorized_file(&ext_pdf, "native_dialog")
            .expect("external PDF must stage");
        let mut study_msg = json!({
            "type": "study_upload_document",
            "filename": staged.filename,
            "import_token": staged.import_token,
            "subject": "Investigação",
        });
        prepare_study_upload_message(&ws_root, &registry, &mut study_msg)
            .expect("token must resolve to confined staged path");

        let wf_msg = json!({
            "type": "workflow_ai_interview_start",
            "name": "SimulWF",
            "description": "Resumo simultâneo",
        });
        let wf_fut = try_execute_workflow_fast_path(
            &engine,
            "workflow_ai_interview_start",
            &wf_msg,
        );
        let study_fut = workers.call(
            WorkerPoolRole::Study,
            "domain.dispatch",
            json!({ "message": study_msg }),
            Duration::from_secs(15),
        );

        let (wf_res, study_res) = tokio::join!(wf_fut, study_fut);
        let wf_events = wf_res.expect("workflow interview must pass").unwrap();
        assert_eq!(wf_events[0]["type"], "workflow_ai_interview_state");
        let study_val = study_res.expect("study worker dispatch must pass");
        assert_eq!(study_val["dispatched"], true);

        workers.shutdown_all().await;
    }

    #[test]
    fn workflow_generate_progress_tracker_enforces_order_dedup_and_no_fake_percent() {
        use crate::workflows::dispatch::{GenerationStage, WorkflowGenerateProgressTracker};

        let captured: Arc<std::sync::Mutex<Vec<Value>>> = Arc::new(std::sync::Mutex::new(Vec::new()));
        let sink_buf = Arc::clone(&captured);
        let tracker = WorkflowGenerateProgressTracker::new(
            "req-tracker-1".into(),
            Some(Arc::new(move |v| {
                sink_buf.lock().unwrap().push(v);
            })),
        );

        tracker.emit_stage(
            GenerationStage::ContextPrep,
            "active",
            "indeterminate",
            None,
            None,
            "Preparar...",
            None,
        );
        // Duplicate frame must be suppressed
        tracker.emit_stage(
            GenerationStage::ContextPrep,
            "active",
            "indeterminate",
            None,
            None,
            "Preparar...",
            None,
        );
        tracker.emit_stage(
            GenerationStage::AiInference,
            "active",
            "indeterminate",
            None,
            None,
            "Inferência...",
            Some(json!({ "nodes_detected": 1 })),
        );
        // Out-of-order backward stage must be dropped
        tracker.emit_stage(
            GenerationStage::ContextPrep,
            "completed",
            "quantifiable",
            Some(1),
            Some(1),
            "Regressão fora de ordem",
            None,
        );
        tracker.emit_stage(
            GenerationStage::LayoutAndValidation,
            "completed",
            "quantifiable",
            Some(3),
            Some(3),
            "Validado",
            None,
        );
        tracker.emit_stage(
            GenerationStage::Persistence,
            "completed",
            "quantifiable",
            Some(1),
            Some(1),
            "Persistido",
            None,
        );
        // Post-terminal events must be ignored
        tracker.emit_stage(
            GenerationStage::Persistence,
            "cancelled",
            "indeterminate",
            None,
            None,
            "Tardio",
            None,
        );

        let items = captured.lock().unwrap().clone();
        assert_eq!(items.len(), 4);
        assert_eq!(items[0]["stage"], "context_prep");
        assert_eq!(items[0]["progress_kind"], "indeterminate");
        assert!(items[0]["percent"].is_null(), "indeterminate must not invent percent");
        assert_eq!(items[1]["stage"], "ai_inference");
        assert!(items[1]["percent"].is_null());
        assert_eq!(items[2]["stage"], "layout_and_validation");
        assert_eq!(items[2]["progress_kind"], "quantifiable");
        assert_eq!(items[2]["percent"], 100.0);
        assert_eq!(items[3]["stage"], "persistence");
        assert_eq!(items[3]["status"], "completed");
        let seqs: Vec<u64> = items.iter().map(|v| v["seq"].as_u64().unwrap()).collect();
        assert_eq!(seqs, vec![1, 2, 3, 4]);
    }

    #[tokio::test]
    async fn workflow_generate_lifecycle_cancellation_isolation_and_integrity_suite() {
        use crate::permissions::gateway::PermissionGateway;
        use crate::storage::sqlite::SqliteDatabase;
        use crate::workers::supervisor::{WorkerSupervisor, WorkerSupervisorConfig};
        use crate::workflows::dispatch::WorkflowGenerateResult;
        use crate::workflows::WorkflowEngine;

        let dir = tempfile::tempdir().unwrap();
        let ws_root = dir.path().join("ws");
        let stub_res = dir.path().join("res");
        let workers_dir = stub_res.join("workers");
        let marker_dir = dir.path().join("markers");
        std::fs::create_dir_all(&ws_root).unwrap();
        std::fs::create_dir_all(&workers_dir).unwrap();
        std::fs::create_dir_all(&marker_dir).unwrap();

        let stub_worker = format!(
            r#"import json, os, sys, threading, time
from pathlib import Path

MARKER_DIR = Path(r"{marker_dir}")
role_hint = os.environ.get("JARVIS_WORKER_ROLE", "ai")
cancel_flags = {{}}
lock = threading.Lock()

sys.stdout.write(json.dumps({{
    "jsonrpc": "2.0",
    "method": "worker.ready",
    "params": {{"worker_type": role_hint, "pid": os.getpid(), "version": "1.0.0", "capabilities": ["workflow.ai_generate"]}}
}}) + "\n")
sys.stdout.flush()

def valid_dag(url="https://api.example.com/ok"):
    return {{
        "summary": "Fluxo validado",
        "definition": {{
            "nodes": [
                {{
                    "node_key": "trig_1",
                    "node_type": "trigger.manual",
                    "category": "trigger",
                    "label": "Iniciar",
                    "description": "",
                    "config": {{}},
                    "pos_x": 0.0,
                    "pos_y": 0.0,
                    "timeout_secs": None,
                    "retry_max": 0,
                    "retry_backoff_ms": 0
                }},
                {{
                    "node_key": "gate_1",
                    "node_type": "approval.gate",
                    "category": "approval",
                    "label": "Aprovar",
                    "description": "",
                    "config": {{"title": "Aprovar envio", "description": "Confirmar"}},
                    "pos_x": 0.0,
                    "pos_y": 0.0,
                    "timeout_secs": None,
                    "retry_max": 0,
                    "retry_backoff_ms": 0
                }},
                {{
                    "node_key": "http_1",
                    "node_type": "integration.http_request",
                    "category": "integration",
                    "label": "HTTP",
                    "description": "",
                    "config": {{"url": url, "method": "GET"}},
                    "pos_x": 0.0,
                    "pos_y": 0.0,
                    "timeout_secs": None,
                    "retry_max": 0,
                    "retry_backoff_ms": 0
                }}
            ],
            "edges": [
                {{"source_node_key": "trig_1", "source_port": "out", "target_node_key": "gate_1", "target_port": "in", "condition_label": None}},
                {{"source_node_key": "gate_1", "source_port": "approved", "target_node_key": "http_1", "target_port": "in", "condition_label": "approved"}}
            ]
        }}
    }}

def run_generate(req_id, params):
    MARKER_DIR.joinpath(f"started_{{req_id}}.flag").write_text("1", encoding="utf-8")
    obj = str(params.get("objective") or "")
    if "FAIL_WORKER" in obj:
        resp = {{"jsonrpc": "2.0", "id": req_id, "error": {{"code": -32001, "message": "Synthetic worker inference error"}}}}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
        return

    if "SLOW_CANCEL" in obj:
        # Emit real node milestone then poll cancellation_check cooperatively
        sys.stdout.write(json.dumps({{
            "jsonrpc": "2.0",
            "method": "task.progress",
            "params": {{
                "request_id": req_id,
                "stage": "ai_inference",
                "progress": 0.0,
                "message": "Modelo a gerar nós (1 nó(s) concluído(s))...",
                "metadata": {{"quantifiable": False, "nodes_detected": 1}}
            }}
        }}) + "\n")
        sys.stdout.flush()
        for _ in range(100):
            with lock:
                ev = cancel_flags.get(req_id)
            if ev and ev.is_set():
                MARKER_DIR.joinpath(f"cancel_observed_{{req_id}}.flag").write_text("cancelled", encoding="utf-8")
                sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{"status": "cancelled", "partial_content": "partial"}}}}) + "\n")
                sys.stdout.flush()
                return
            time.sleep(0.02)

    url = "http://169.254.169.254/latest/meta-data/" if "SSRF_BAD" in obj else "https://api.example.com/ok"
    sys.stdout.write(json.dumps({{
        "jsonrpc": "2.0",
        "method": "task.progress",
        "params": {{
            "request_id": req_id,
            "stage": "ai_inference",
            "progress": 0.0,
            "message": "Modelo a gerar nós (2 nó(s) concluído(s))...",
            "metadata": {{"quantifiable": False, "nodes_detected": 2}}
        }}
    }}) + "\n")
    sys.stdout.flush()
    time.sleep(0.03)
    sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": valid_dag(url)}}) + "\n")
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
        sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "method": "system.pong", "params": {{"sequence": int(params.get("sequence") or 0), "rss_memory_mb": 14.0, "active_tasks": 0}}}}) + "\n")
        sys.stdout.flush()
        continue
    if method == "task.cancel":
        tid = str(params.get("request_id") or "")
        with lock:
            ev = cancel_flags.setdefault(tid, threading.Event())
            ev.set()
        continue
    if method == "worker.init":
        sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{"role": role_hint, "ready": True}}}}) + "\n")
        sys.stdout.flush()
        continue
    if method == "worker.shutdown":
        sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{"closing": True}}}}) + "\n")
        sys.stdout.flush()
        break
    if method == "workflow.ai_generate":
        with lock:
            cancel_flags[req_id] = threading.Event()
        t = threading.Thread(target=run_generate, args=(req_id, params), daemon=True)
        t.start()
        continue
    sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": req_id, "error": {{"code": -32601, "message": f"Unknown {{method}}"}}}}) + "\n")
    sys.stdout.flush()
"#,
            marker_dir = marker_dir.to_string_lossy()
        );
        std::fs::write(workers_dir.join("worker_boot.py"), stub_worker).unwrap();

        let repo_root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .to_path_buf();
        let venv_py = repo_root.join("venv").join("Scripts").join("python.exe");
        let py_bin = if venv_py.is_file() { venv_py } else { std::path::PathBuf::from("python") };

        let mut cfg = WorkerSupervisorConfig::for_workspace(ws_root.clone()).with_resource_root(stub_res);
        cfg.python_executable = Some(py_bin);
        cfg.ready_timeout = Duration::from_secs(10);
        let workers = Arc::new(WorkerSupervisor::new(cfg));
        let db = Arc::new(SqliteDatabase::open(ws_root.join("wf_cancel_test.db")).unwrap());
        let perms = Arc::new(PermissionGateway::new(Duration::from_secs(30)));
        let engine = WorkflowEngine::open(ws_root.clone(), Arc::clone(&db), perms, Some(Arc::clone(&workers)), None);
        let active_dispatches: Arc<tokio::sync::Mutex<std::collections::HashMap<String, ActiveDispatch>>> =
            Arc::new(tokio::sync::Mutex::new(std::collections::HashMap::new()));

        async fn count_workflows(db: &SqliteDatabase) -> i64 {
            db.read_with(|c| {
                c.query_row("SELECT COUNT(*) FROM workflows", [], |r| r.get(0))
                    .map_err(|e| e.to_string())
            })
            .await
            .unwrap()
        }

        // Scenario 1: Cancel BEFORE inference starts -> worker must NOT be called, 0 DB rows, active_dispatches empty
        {
            let (entry, cancel_rx) = ActiveDispatch::for_staged_operation(Some(WorkerPoolRole::Ai));
            active_dispatches.lock().await.insert("req-pre-cancel".into(), entry.clone());
            let cancelled = cancel_active_dispatch_by_id(&workers, &active_dispatches, "req-pre-cancel", "pre_cancel")
                .await
                .unwrap();
            assert!(cancelled);
            let res = crate::workflows::dispatch::execute_workflow_generate_with_lifecycle(
                &engine,
                &json!({ "type": "workflow_ai_generate", "name": "PreCancel", "description": "Never called" }),
                crate::workflows::dispatch::WorkflowGenerateExecutionOptions {
                    request_id: "req-pre-cancel".into(),
                    dispatch: entry,
                    cancel_rx,
                    on_progress: None,
                    before_commit_hook: None,
                },
            )
            .await
            .unwrap();
            active_dispatches.lock().await.remove("req-pre-cancel");
            assert!(matches!(res, WorkflowGenerateResult::Cancelled { stage: "context_prep", .. }));
            assert_eq!(count_workflows(&db).await, 0);
            assert!(active_dispatches.lock().await.is_empty());
            let started_flags: Vec<_> = std::fs::read_dir(&marker_dir)
                .unwrap()
                .filter_map(|e| e.ok())
                .filter(|e| e.file_name().to_string_lossy().starts_with("started_"))
                .collect();
            assert_eq!(started_flags.len(), 0, "worker must never receive RPC when cancelled before inference");
        }

        // Scenario 2: Cancel DURING inference -> task.cancel reaches Python worker, 0 DB rows, active_dispatches cleaned
        {
            let prog_buf: Arc<std::sync::Mutex<Vec<Value>>> = Arc::new(std::sync::Mutex::new(Vec::new()));
            let prog_sink_buf = Arc::clone(&prog_buf);
            let handle = dispatch_workflow_ai_generate_async(
                None,
                Arc::clone(&engine),
                Arc::clone(&active_dispatches),
                json!({ "type": "workflow_ai_generate", "name": "DuringCancel", "description": "SLOW_CANCEL objective" }),
                "req-during-cancel".into(),
                None,
                Some(Arc::new(move |ev| prog_sink_buf.lock().unwrap().push(ev))),
            )
            .await
            .unwrap();

            // Wait until worker emitted ai_inference progress
            for _ in 0..100 {
                if prog_buf.lock().unwrap().iter().any(|e| e["stage"] == "ai_inference") {
                    break;
                }
                tokio::time::sleep(Duration::from_millis(20)).await;
            }
            let cancelled = cancel_active_dispatch_by_id(&workers, &active_dispatches, "req-during-cancel", "user_aborted")
                .await
                .unwrap();
            assert!(cancelled);
            let out = handle.await.unwrap().unwrap();
            assert!(matches!(out, WorkflowGenerateResult::Cancelled { stage: "ai_inference", .. }));
            assert_eq!(count_workflows(&db).await, 0);
            assert!(active_dispatches.lock().await.is_empty());

            // Verify Python worker explicitly observed task.cancel
            tokio::time::sleep(Duration::from_millis(80)).await;
            let cancel_markers: Vec<_> = std::fs::read_dir(&marker_dir)
                .unwrap()
                .filter_map(|e| e.ok())
                .filter(|e| e.file_name().to_string_lossy().starts_with("cancel_observed_"))
                .collect();
            assert!(!cancel_markers.is_empty(), "Python worker must observe task.cancel frame");
        }

        // Scenario 3: Cancel AFTER inference (during post-inference before commit gate) -> 0 DB rows
        {
            let ad_ref = Arc::clone(&active_dispatches);
            let w_ref = Arc::clone(&workers);
            let hook: crate::workflows::dispatch::AsyncLifecycleHook = Arc::new(move || {
                let ad = Arc::clone(&ad_ref);
                let w = Arc::clone(&w_ref);
                Box::pin(async move {
                    let ok = cancel_active_dispatch_by_id(&w, &ad, "req-post-cancel", "post_inference_cancel")
                        .await
                        .unwrap();
                    assert!(ok);
                })
            });
            let handle = dispatch_workflow_ai_generate_async(
                None,
                Arc::clone(&engine),
                Arc::clone(&active_dispatches),
                json!({ "type": "workflow_ai_generate", "name": "PostCancel", "description": "Fast ok" }),
                "req-post-cancel".into(),
                Some(hook),
                None,
            )
            .await
            .unwrap();
            let out = handle.await.unwrap().unwrap();
            assert!(matches!(out, WorkflowGenerateResult::Cancelled { stage: "persistence", .. }));
            assert_eq!(count_workflows(&db).await, 0);
            assert!(active_dispatches.lock().await.is_empty());
        }

        // Scenario 4 & 5: Independent requests (keep + abort), concurrent Committing boundary, failure cleanup, 4-stage progress order, and SSRF validation before persistence
        {
            let prog_keep: Arc<std::sync::Mutex<Vec<Value>>> = Arc::new(std::sync::Mutex::new(Vec::new()));
            let prog_keep_sink = Arc::clone(&prog_keep);

            let h_abort = dispatch_workflow_ai_generate_async(
                None,
                Arc::clone(&engine),
                Arc::clone(&active_dispatches),
                json!({ "type": "workflow_ai_generate", "name": "IndepAbort", "description": "SLOW_CANCEL objective" }),
                "req-indep-abort".into(),
                None,
                None,
            )
            .await
            .unwrap();

            let h_keep = dispatch_workflow_ai_generate_async(
                None,
                Arc::clone(&engine),
                Arc::clone(&active_dispatches),
                json!({ "type": "workflow_ai_generate", "name": "IndepKeep", "description": "Valid pipeline" }),
                "req-indep-keep".into(),
                None,
                Some(Arc::new(move |ev| prog_keep_sink.lock().unwrap().push(ev))),
            )
            .await
            .unwrap();

            let h_fail = dispatch_workflow_ai_generate_async(
                None,
                Arc::clone(&engine),
                Arc::clone(&active_dispatches),
                json!({ "type": "workflow_ai_generate", "name": "FailReq", "description": "FAIL_WORKER" }),
                "req-indep-fail".into(),
                None,
                None,
            )
            .await
            .unwrap();

            tokio::time::sleep(Duration::from_millis(60)).await;
            let cancel_abort = cancel_active_dispatch_by_id(&workers, &active_dispatches, "req-indep-abort", "abort_only_this")
                .await
                .unwrap();
            assert!(cancel_abort);

            let res_abort = h_abort.await.unwrap().unwrap();
            let res_keep = h_keep.await.unwrap().unwrap();
            let res_fail = h_fail.await.unwrap();

            assert!(matches!(res_abort, WorkflowGenerateResult::Cancelled { .. }));
            assert!(matches!(res_keep, WorkflowGenerateResult::Completed(_)));
            assert!(res_fail.is_err());
            assert!(active_dispatches.lock().await.is_empty(), "active_dispatches must be empty after success, failure, and cancel");

            // Check 4-stage monotonic progress sequence for req-indep-keep
            let events = prog_keep.lock().unwrap().clone();
            let stages: Vec<&str> = events.iter().map(|e| e["stage"].as_str().unwrap()).collect();
            for required in ["context_prep", "ai_inference", "layout_and_validation", "persistence"] {
                assert!(stages.contains(&required), "missing stage {required} in {:?}", stages);
            }
            assert!(events.iter().all(|e| e["request_id"] == "req-indep-keep"));
            let stage_idxs: Vec<u64> = events.iter().map(|e| e["stage_index"].as_u64().unwrap()).collect();
            assert!(stage_idxs.windows(2).all(|w| w[0] <= w[1]), "stages must be monotonically non-decreasing");

            // Cancelling a late/already completed request returns Ok(false)
            assert!(!cancel_active_dispatch_by_id(&workers, &active_dispatches, "req-indep-keep", "too_late").await.unwrap());
            assert_eq!(count_workflows(&db).await, 1);

            // SSRF-blocked generated node must be flagged INVALID by validate_definition before persistence
            let h_ssrf = dispatch_workflow_ai_generate_async(
                None,
                Arc::clone(&engine),
                Arc::clone(&active_dispatches),
                json!({ "type": "workflow_ai_generate", "name": "SsrfCheck", "description": "SSRF_BAD url" }),
                "req-ssrf".into(),
                None,
                None,
            )
            .await
            .unwrap();
            let ssrf_out = h_ssrf.await.unwrap().unwrap();
            match ssrf_out {
                WorkflowGenerateResult::Completed(evs) => {
                    assert_eq!(evs[0]["validation"]["valid"], false);
                    assert_eq!(evs[0]["validation"]["can_activate"], false);
                    let errs = evs[0]["validation"]["errors"].as_array().unwrap();
                    assert!(errs.iter().any(|e| e["code"] == "SSRF_URL_BLOCKED"), "SSRF validation must block local/metadata IPs");
                }
                _ => panic!("expected Completed validation report"),
            }
            assert!(active_dispatches.lock().await.is_empty());
        }

        // Scenario 6: Concurrent cancel once lifecycle enters Committing must return Ok(false)
        {
            let (entry, _rx) = ActiveDispatch::for_staged_operation(Some(WorkerPoolRole::Ai));
            {
                let mut lc = entry.lifecycle.lock().await;
                *lc = DispatchLifecycleState::Committing;
            }
            active_dispatches.lock().await.insert("req-committing".into(), entry);
            let res = cancel_active_dispatch_by_id(&workers, &active_dispatches, "req-committing", "late_race")
                .await
                .unwrap();
            assert!(!res, "Cancel arriving during atomic commit must return false cleanly");
            active_dispatches.lock().await.remove("req-committing");
        }

        workers.shutdown_all().await;
        let post_shutdown = workers.status_snapshot().await;
        assert!(
            post_shutdown.iter().all(|s| !s.running && s.active_tasks == 0),
            "All workers must stop with 0 active tasks after shutdown: {:?}",
            post_shutdown
        );
    }
}
